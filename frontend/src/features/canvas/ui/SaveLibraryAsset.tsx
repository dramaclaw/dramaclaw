// SPDX-License-Identifier: Elastic-2.0
import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { BookmarkPlus, Loader2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import { fetchCatalog, uploadLibraryAsset } from '@/api/library';
import { UiChipButton } from '@/components/ui';
import { queryKeys } from '@/lib/query-keys';
import { libraryOssEnabled } from '@/lib/runtime-config';
import { readUrl } from '@/lib/url-params';
import { AssetLibraryUploadDialog, type AssetLibraryUploadPick } from './AssetLibraryUploadDialog';
import { LIBRARY_TAGS, mediaOfFile } from './assetLibraryItems';
import { TOOLBAR_TEXT_BUTTON_CLASS } from './nodeToolbarStyles';

type Props = { url: string; label: string; className?: string; toolbar?: boolean };

export function SaveLibraryAsset(props: Props) {
  return libraryOssEnabled() && props.url ? <SaveButton {...props} /> : null;
}

function SaveButton({ url, label, className, toolbar }: Props) {
  const { t } = useTranslation();
  const Button = toolbar ? UiChipButton : 'button';
  const action = t('canvas.assetLibrary.save');
  const cache = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [source, setSource] = useState<{ project: string; pick: AssetLibraryUploadPick; organization: boolean }>();
  const open = async () => {
    const { project } = readUrl();
    if (!project || busy) return;
    setBusy(true);
    try {
      const [response, catalog] = await Promise.all([
        fetch(url), fetchCatalog(project, { scope: 'personal', size: 1 }),
      ]);
      if (!response.ok || !catalog) throw new Error(t('otherCanvas.unavailable'));
      const blob = await response.blob();
      const ext = ({ 'audio/mpeg': 'mp3', 'audio/x-wav': 'wav', 'video/quicktime': 'mov' } as Record<string,string>)[blob.type]
        ?? blob.type.split('/')[1];
      const filename = url.split(/[?#]/)[0].split('/').pop() ?? '';
      const file = new File([blob], /\.\w{2,5}$/.test(filename) ? filename : `${label}.${ext}`, { type: blob.type });
      const media = mediaOfFile(file);
      if (!media) throw new Error(t('canvas.assetLibrary.unsupported'));
      if (readUrl().project === project) setSource({ project, organization: catalog.organization,
        pick: { file, media, name: label.slice(0, 60) } });
    } catch (err) {
      toast.error(String(err));
    } finally {
      setBusy(false);
    }
  };
  return <span className="inline-flex" onClick={event => event.stopPropagation()}>
    <Button type="button" className={toolbar ? `${TOOLBAR_TEXT_BUTTON_CLASS} whitespace-nowrap` : className} disabled={busy}
      aria-label={action} title={action} onClick={open}>
      {busy ? <Loader2 className="size-4 animate-spin" /> : <BookmarkPlus className="size-4" />}
      {toolbar && action}
    </Button>
    {source && <AssetLibraryUploadDialog open nodeAsset={source.pick} destination="personal"
      organization={source.organization} folders={[]} categories={LIBRARY_TAGS}
      onClose={() => setSource(undefined)}
      onSubmit={async ([pick], folder, category, target) => {
        if (!target || target === 'project' || !pick?.name) return;
        const saved = await uploadLibraryAsset(source.project, source.pick.file, pick.name.trim(), category ?? 'other', folder, target);
        if (!saved) return;
        toast.success(t('canvas.assetLibrary.saved'));
        await cache.invalidateQueries({ queryKey: queryKeys.freezoneAssetLibrary(source.project) });
      }} />}
  </span>;
}

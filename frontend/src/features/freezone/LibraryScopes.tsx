// SPDX-License-Identifier: Elastic-2.0
import { lazy, Suspense, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { canImportFromCatalog, fetchCatalog, type AssetDestination } from '@/api/library';
import { queryKeys } from '@/lib/query-keys';
import { CANVAS_ASSET_DRAG_MIME } from '../canvas/domain/assetDrag';
import { AssetLibraryItemMedia } from '../canvas/ui/AssetLibraryItemMedia';
import { MediaHoverPreview, type MediaHoverPreviewSource } from '../canvas/ui/MediaHoverPreview';
import { LIBRARY_TAGS, normalizeLibraryList } from '../canvas/ui/assetLibraryItems';
import { resolveImageDisplayUrl } from '../canvas/application/imageData';

const CanvasList = lazy(() => import('./OtherCanvasAssets').then(m => ({ default: m.OtherCanvasAssets })));
export function OtherCanvasAssets(props: { project: string; onClose?: () => void }) {
  return <Suspense fallback={null}><CanvasList {...props} /></Suspense>;
}

type Scope = AssetDestination | 'otherCanvases';

export function LibraryScopes({ value, organization, other, onChange }: {
  value: Scope;
  organization?: boolean;
  other: boolean;
  onChange: (scope: Scope) => void;
}) {
  const { t } = useTranslation();
  return <div className="flex shrink-0 gap-1 p-2">
    {(['personal', 'org', 'otherCanvases'] as const).map(key =>
      (key !== 'org' || organization) && (key !== 'otherCanvases' || other) && (
        <button key={key} type="button" aria-pressed={key === value} onClick={() => onChange(key)}
          className="min-w-0 flex-1 rounded-md px-1 py-2 text-xs font-medium text-muted-foreground hover:bg-accent aria-pressed:bg-secondary aria-pressed:text-primary">
          {t(`canvas.assetLibrary.${key}`)}
        </button>
      ))}
  </div>;
}

export function LibrarySidebar({ project }: { project: string }) {
  const { t } = useTranslation();
  const [scope, setScope] = useState<AssetDestination>('personal');
  const [other, setOther] = useState(false);
  const [category, setCategory] = useState('');
  const [page, setPage] = useState(1);
  const [preview, setPreview] = useState<MediaHoverPreviewSource | null>(null);
  const query = useQuery({
    queryKey: [...queryKeys.freezoneAssetLibrary(project), scope, category, page],
    queryFn: () => fetchCatalog(project, { scope, page, size: 20, ...(category && { category }) }),
    enabled: !other,
  });
  const canImport = canImportFromCatalog(query.data);
  const items = query.isError ? [] : normalizeLibraryList(query.data?.items);
  return <>
    <LibraryScopes value={other ? 'otherCanvases' : scope} organization={scope === 'org' || query.data?.organization}
      other onChange={next => {
        setPreview(null);
        setOther(next === 'otherCanvases');
        if (next !== 'otherCanvases') { setScope(next); setCategory(''); setPage(1); }
      }} />
    {other ? <OtherCanvasAssets project={project} /> : <>
      <div className="flex flex-wrap gap-1 px-2 pb-2">
        {[{ key: '', labelKey: 'canvas.assetLibrary.shared.all' }, ...LIBRARY_TAGS].map(tag =>
          <button key={tag.key} type="button" aria-pressed={category === tag.key}
            className="rounded px-1.5 py-1 text-xs text-muted-foreground hover:text-foreground aria-pressed:bg-accent aria-pressed:text-foreground"
            onClick={() => { setCategory(tag.key); setPage(1); }}>{t(tag.labelKey)}</button>)}
      </div>
      {scope === 'org' && query.data?.editable && !canImport && (
        <p className="px-3 pb-2 text-xs text-muted-foreground">{t('canvas.assetLibrary.personalCopyHint')}</p>
      )}
      <div className="ui-scrollbar min-h-0 flex-1 overflow-y-auto px-2" onScroll={() => setPreview(null)}>
        {!items.length && <p className="p-3 text-center text-xs text-muted-foreground">{query.isError
          ? t('freezone.assetBrowser.loadFailed', { detail: query.error.message })
          : t(query.isPending ? 'freezone.assetBrowser.loading' : 'canvas.assetLibrary.emptyAllTitle')}</p>}
        {items.map(item => <div key={item.url} draggable={canImport}
          onDragStart={event => {
            if (!canImport) return event.preventDefault();
            setPreview(null);
            event.dataTransfer.effectAllowed = 'copy';
            event.dataTransfer.setData(CANVAS_ASSET_DRAG_MIME, JSON.stringify({
              kind: item.media, label: item.name, url: item.url,
              source: { origin: 'asset_library', libraryId: item.id, fileIndex: item.fileIndex, project },
            }));
          }}
          onMouseEnter={event => {
            if (item.media !== 'audio') setPreview({ rect: event.currentTarget.getBoundingClientRect(),
              placement: 'side', [item.media + 'Url']: resolveImageDisplayUrl(item.url) });
          }}
          onMouseLeave={() => setPreview(null)}
          className={`flex items-center gap-2 rounded-lg p-1.5 hover:bg-accent ${canImport ? 'cursor-grab' : ''}`}>
          <div className="size-14 shrink-0 overflow-hidden rounded-md bg-muted/30"><AssetLibraryItemMedia entry={item} /></div>
          <div className="min-w-0 text-xs"><div className="truncate" title={item.name}>{item.name}</div>
            <div className="mt-1 text-muted-foreground">{t(`canvas.assetLibrary.category.${item.category}`)} · {t(`canvas.assetLibrary.media.${item.media}`)}</div>
          </div>
        </div>)}
        <MediaHoverPreview source={preview} />
      </div>
      {(page > 1 || (query.data?.total ?? 0) > 20) && <div className="flex items-center justify-center gap-4 p-2 text-xs">
        <button aria-label={t('canvas.assetLibrary.prevPage')} disabled={page === 1} onClick={() => setPage(page - 1)}><ChevronLeft size={16} /></button>
        {page}
        <button aria-label={t('canvas.assetLibrary.nextPage')} disabled={page * 20 >= (query.data?.total ?? 0)} onClick={() => setPage(page + 1)}><ChevronRight size={16} /></button>
      </div>}
    </>}
  </>;
}

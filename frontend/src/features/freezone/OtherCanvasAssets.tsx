// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useContext, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ChevronDown, ChevronRight, Download, Eye, FileText, Folder, Music, Video } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import { getFreezoneCanvas, listFreezoneCanvases, type FreezoneCanvasSummary } from '@/api/canvas';
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';
import { displayNameForCanvasSummary } from '@/features/canvas/core/canvasCreation';
import { resolveNodeAssets } from '@/features/canvas/domain/canvasAssets';
import type { CanvasNode } from '@/features/canvas/domain/canvasNodes';
import { downloadUrlAsFile } from '@/lib/browserDownload';
import { resolveMediaUrl } from '@/lib/media-url';
import { queryKeys } from '@/lib/query-keys';
import { buildCanvasOutline, flattenCanvasOutline, type CanvasOutlineItem } from './CanvasOutlineList';
import { captureFreezoneCanvasScope, flushFreezoneCanvasRuntime } from './canvasSyncRuntime';
import { isCanvasNode, OTHER_CANVAS_MIME, OtherCanvasContext } from './otherCanvas';

interface Props {
  project: string;
  onClose?: () => void;
}

export function OtherCanvasAssets({ project, onClose }: Props) {
  const { t } = useTranslation();
  const context = useContext(OtherCanvasContext);
  const visible = context && (onClose || !context.collapsed);
  const list = useQuery({
    queryKey: queryKeys.freezoneCanvases(project),
    queryFn: ({ signal }) => listFreezoneCanvases(project, { signal }),
    enabled: Boolean(visible),
    refetchOnMount: 'always',
    refetchInterval: 5000,
    retry: false,
  });
  if (!visible) return null;
  const others = list.data?.filter((item) => item.id !== context.current);
  return (
    <div className="ui-scrollbar min-h-0 flex-1 overflow-y-auto p-2 text-xs text-muted-foreground">
      {list.isError ? <button type="button" onClick={() => list.refetch()}>{t('common.retry')}</button>
        : !others?.length ? <p className="p-3 text-center">{t(list.isPending ? 'common.loading' : 'otherCanvas.empty')}</p>
        : <TooltipProvider delay={350}>
          {others.map((canvas, index) => (
            <CanvasGroup key={canvas.id} project={project} canvas={canvas} initialOpen={index === 0} onClose={onClose} />
          ))}
        </TooltipProvider>}
    </div>
  );
}

function CanvasGroup({ project, canvas, initialOpen, onClose }: Props & {
  canvas: FreezoneCanvasSummary;
  initialOpen: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(initialOpen);
  // 只轮询轻量清单。组展开且版本变化时才重新加载画布。
  const query = useQuery({
    queryKey: [...queryKeys.freezoneCanvases(project), canvas.id, canvas.revision, canvas.modified_at, canvas.size],
    queryFn: ({ signal }) => getFreezoneCanvas(project, canvas.id, { signal }),
    enabled: open,
    gcTime: 0,
    retry: false,
  });
  const nodes = query.data?.nodes.filter(isCanvasNode) ?? [];
  const byId = new Map(nodes.map((node) => [node.id, node]));
  return (
    <section>
      <button type="button" className="flex w-full items-center gap-1 py-2 font-medium text-foreground"
        aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        <span className="truncate">{displayNameForCanvasSummary(canvas, t)}</span>
      </button>
      {open && (query.isError ? <button type="button" onClick={() => query.refetch()}>{t('common.retry')}</button>
        : !nodes.length ? <p className="p-2">{t(query.isPending ? 'common.loading' : 'freezone.canvasOutline.empty')}</p>
        : flattenCanvasOutline(buildCanvasOutline(nodes, t), new Set()).map(({ item, depth }) => (
          <div key={item.id} style={{ paddingLeft: Math.min(depth, 4) * 12 }}>
            <AssetRow project={project} canvas={canvas.id} revision={query.data?.revision}
              item={item} node={byId.get(item.id)!} onClose={onClose} />
          </div>
        )))}
    </section>
  );
}

function AssetRow({ project, canvas, revision, node, item, onClose }: Props & {
  canvas: string;
  revision?: number | null;
  node: CanvasNode;
  item: CanvasOutlineItem;
}) {
  const { t } = useTranslation();
  const context = useContext(OtherCanvasContext)!;
  const [preview, setPreview] = useState(false);
  const assets = resolveNodeAssets(node);
  const kind = assets[0]?.kind;
  const src = resolveMediaUrl(item.mediaUrl);
  const thumb = resolveMediaUrl(item.thumbUrl, { variant: 'thumb' });
  const data = node.data as Record<string, unknown>;
  const content = [data.text, data.content, data.prompt].find((s) => typeof s === 'string' && s);
  const Icon = item.kind === 'group' ? Folder : kind === 'audio' ? Music : kind === 'video' ? Video : FileText;

  async function locate() {
    const valid = captureFreezoneCanvasScope(project, context.current);
    const flushed = await flushFreezoneCanvasRuntime(project, context.current).catch(() => false);
    if (!valid()) return;
    if (!flushed) return toast.error(t('otherCanvas.unavailable'));
    onClose?.();
    context.locate(canvas, item.id);
  }

  const media = (large: boolean) => {
    if (kind === 'video' && src) return <video controls={large} muted={!large} autoPlay playsInline src={src} className="max-h-[55vh] w-full" />;
    if (kind === 'audio' && src) return <audio controls preload="none" src={src} className="max-w-full" />;
    const image = kind === 'image' ? src : resolveMediaUrl(item.thumbUrl);
    return image ? <img src={image} alt={item.name} className="max-h-[55vh] max-w-full object-contain" />
      : <p className="max-h-[55vh] overflow-y-auto whitespace-pre-wrap break-words">{typeof content === 'string' ? content : item.name}</p>;
  };

  return (
    <div className="flex items-center gap-1 rounded-lg p-1.5 hover:bg-accent">
      <Tooltip>
        <TooltipTrigger render={<button type="button" />} draggable={!onClose}
          className="flex min-w-0 flex-1 items-center gap-2 text-left text-foreground"
          onClick={locate} onDragStart={(event) => {
            event.dataTransfer.effectAllowed = 'copy';
            event.dataTransfer.setData(OTHER_CANVAS_MIME, JSON.stringify({ project, canvas, revision, node: item.id }));
          }}>
          <span className="flex size-12 shrink-0 items-center justify-center overflow-hidden rounded-md bg-muted/30">
            {thumb ? <img loading="lazy" src={thumb} alt="" draggable={false} className="size-full object-cover" /> : <Icon size={18} />}
          </span>
          <span className="min-w-0">
            <span className="block truncate">{item.name}</span>
            {item.meta && <span className="mt-1 block truncate text-muted-foreground">{item.meta}</span>}
          </span>
        </TooltipTrigger>
        {!onClose && <TooltipContent side="right" showArrow={false} className="max-w-72 border border-border bg-popover p-2 text-popover-foreground">{media(false)}</TooltipContent>}
      </Tooltip>
      {onClose && <>
        <button type="button" className="rounded p-2 hover:text-foreground" aria-label={t('canvas.reference.preview')} onClick={() => setPreview(true)}><Eye size={16} /></button>
        {assets.length > 0 && <button type="button" className="rounded p-2 hover:text-foreground" aria-label={t('common.download')}
          onClick={() => assets.forEach(({ url }) => {
            const original = resolveMediaUrl(url);
            if (original) void downloadUrlAsFile(original);
          })}><Download size={16} /></button>}
        {preview && <Dialog open onOpenChange={setPreview}>
          <DialogContent overlayClassName="z-[310]" className="z-[311] sm:max-w-2xl">
            <DialogTitle>{item.name}</DialogTitle>
            {media(true)}
          </DialogContent>
        </Dialog>}
      </>}
    </div>
  );
}

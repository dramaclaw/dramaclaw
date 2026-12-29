// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  Check,
  ChevronLeft,
  ChevronRight,
  ChevronsUpDown,
  History,
  Images,
  LayoutGrid,
  ListChecks,
  Folder,
  FolderPlus,
  Loader2,
  Maximize2,
  MoreHorizontal,
  Music,
  RefreshCw,
  Search,
  Send,
  Upload,
  Video as VideoIcon,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import { LibraryScopes, OtherCanvasAssets } from '@/features/freezone/LibraryScopes';
import { readUrl } from '@/lib/url-params';
import { libraryOssEnabled } from '@/lib/runtime-config';
import { ApiError, BackendStatusError } from '@/features/canvas/domain/backendErrors';
import {
  canImportFromCatalog, fetchCatalog, orgFolder, forProject, publishAsset, removeLibraryAsset, updateLibraryAsset, uploadLibraryAsset,
  type AssetDestination, type Catalog, type LibraryScope,
} from '@/api/library';

import {
  createFreezoneAssetLibraryFolder,
  deleteFreezoneAssetLibraryFolder,
  fetchFreezoneAssetLibraryFolders,
  fetchFreezoneVideoCharacterLibrary,
  submitFreezoneAddVideoCharacterLibraryItem,
  syncFreezoneAssetLibraryFromMainline,
  updateFreezoneAssetLibraryFolder,
  uploadFreezoneImage,
  uploadFreezoneVideo,
  type FreezoneAssetLibraryFolder,
} from '@/api/ops';
import { withMediaVariant } from '@/lib/media-url';
import { resolveImageDisplayUrl } from '@/features/canvas/application/imageData';
import { downloadUrlAsFile } from '@/lib/browserDownload';
import { VoiceDesignHistoryPanel } from '@/components/assets/voice-design-history';
import type { VoiceDesignReady } from '@/types/voice-design';
import { AssetLibraryItemMedia } from './AssetLibraryItemMedia';
import { AssetLibraryPreviewDialog } from './AssetLibraryPreviewDialog';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { confirmDialog } from '@/components/confirm-dialog-host';
import { AssetLibraryFolderCoverDialog } from './AssetLibraryFolderCoverDialog';
import { AssetLibraryNewFolderDialog } from './AssetLibraryNewFolderDialog';
import {
  AssetLibraryUploadDialog,
  type AssetLibraryUploadPick,
} from './AssetLibraryUploadDialog';
// 条目模型与类目定义和左侧面板的「资产库」tab 共用，见 ./assetLibraryItems
import {
  ALL_CATEGORY_KEY,
  ASSET_CATEGORIES, LIBRARY_TAGS,
  ASSET_LIBRARY_CARD_CLASS,
  ASSET_LIBRARY_CARD_HOVER_CLASS,
  SOURCE_LABEL_KEYS,
  buildAssetFolders,
  folderCoverUrl,
  formatFolderDate,
  libraryItemDownloadFilename,
  normalizeLibraryList,
  systemFolderLabelKey,
  type AssetCategory,
  type AssetFolder,
  type AssetFolderKey,
  type AssetLibraryCategoryFilterKey,
  type AssetLibraryMedia,
  type LibraryItem,
} from './assetLibraryItems';

/** 每页条数可选档位，第一个是默认值。 */
const ASSET_LIBRARY_PAGE_SIZES = [20, 40, 80, 100] as const;

const ASSET_LIBRARY_MODAL_CLASS =
  'z-[300] flex h-[min(82vh,760px)] max-w-[calc(100%-2rem)] flex-col gap-0 overflow-hidden rounded-lg border border-border bg-black p-0 ring-0 sm:max-w-[1120px]';

const navigationClass = 'flex min-h-10 shrink-0 items-center gap-2 rounded-md px-3 text-left text-sm font-medium text-muted-foreground transition-colors hover:bg-white/[0.05] hover:text-foreground aria-pressed:bg-white/[0.09] aria-pressed:text-foreground';

export type { AssetLibraryMedia };

interface PendingUpload {
  id: string;
  fileName: string;
  scope: 'project' | AssetDestination;
  file: File;
  name: string;
  previewUrl: string;
  media: AssetLibraryMedia;
  /** 标签可以不选，后端会按媒介兜底推一个。 */
  category: AssetCategory | null;
  folder: AssetFolderKey;
  status: 'uploading' | 'failed';
  error?: string;
}

export interface AssetLibrarySelection {
  media: AssetLibraryMedia;
  url: string;
  name: string;
}

export interface LibraryVoiceSelection {
  id: string;
  name: string;
  importToProject?: () => Promise<string | null>;
}

export interface AssetLibraryModalProps {
  /** 管理态负责查看/维护资产；选材态只负责把素材交给节点。 */
  mode: 'manage' | 'pick';
  projectOnly?: boolean;
  /** Browse shared assets while opening and uploading in the project library. */
  projectUploadsOnly?: boolean;
  initialView?: 'assets' | 'recent';
  onSelectCandidate?: (candidate: VoiceDesignReady) => void;
  onSelectVoiceAsset?: (asset: LibraryVoiceSelection) => void;
  selectionDisabled?: boolean;
  open: boolean;
  project: string | null;
  onClose: () => void;
  onSuccess?: () => void;
  onConfirm?: (selections: AssetLibrarySelection[]) => void;
  /** 管理态下把单条素材发送到当前画布。 */
  onSendItemToCanvas?: (entry: LibraryItem) => void;
  maxSelectable?: number;
  /** 允许的媒介类型；缺省三类都开。生图/图片编辑节点只传 ['image']。 */
  allowedMedia?: AssetLibraryMedia[];
  /**
   * 把整个文件夹的素材发到画布并编成一组（组名 = 文件夹名）。不传时文件夹卡片上
   * 不出现「发送到画布」——节点里打开的选素材弹窗没有「发到画布」这个语义。
   */
  onSendFolderToCanvas?: (folder: AssetFolder) => void;
}

function makeId(): string {
  return `al_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

function stripExtension(name: string): string {
  const dot = name.lastIndexOf('.');
  return dot > 0 ? name.slice(0, dot) : name;
}

export function AssetLibraryModal({
  mode,
  open,
  project,
  onClose,
  onSuccess,
  onConfirm,
  onSendItemToCanvas,
  maxSelectable = 9,
  allowedMedia,
  onSendFolderToCanvas,
  projectOnly = false,
  projectUploadsOnly = false,
  initialView = 'assets',
  onSelectCandidate,
  onSelectVoiceAsset,
  selectionDisabled = false,
}: AssetLibraryModalProps) {
  const { t } = useTranslation();
  const [view, setView] = useState(initialView);
  useEffect(() => { if (open) setView(initialView); }, [open, project, initialView]);
  const restrictUploads = projectOnly || projectUploadsOnly;
  const accountLibrary = !restrictUploads && libraryOssEnabled() && initialView !== 'recent';
  const showRecent = !accountLibrary && (!allowedMedia || allowedMedia.includes('audio'));
  const [otherCanvases, setOtherCanvases] = useState(false);
  const [format, setFormat] = useState('');
  const [revision, setRevision] = useState(0);
  // 类目（标签）按用途分，不按媒介分；allowedMedia 只在两个地方起作用：整类都装
  // 不下的类目（如只收音频的「音效」在只要图片的节点里）不出现在筛选条上，条目
  // 本身再过滤一遍。
  const categories = useMemo(
    () =>
      accountLibrary ? LIBRARY_TAGS : ASSET_CATEGORIES.filter(
        (category) =>
          !allowedMedia || category.media.some((m) => allowedMedia.includes(m)),
      ),
    [allowedMedia, accountLibrary],
  );
  // 回调不参与初始化依赖，避免父组件渲染导致重复加载。
  const onSuccessRef = useRef(onSuccess);
  onSuccessRef.current = onSuccess;
  const [scope, setScope] = useState<LibraryScope>(accountLibrary ? 'personal' : 'project');
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [renameEntry, setRenameEntry] = useState<LibraryItem | null>(null);
  const [library, setLibrary] = useState<LibraryItem[]>([]);
  const [customFolders, setCustomFolders] = useState<FreezoneAssetLibraryFolder[]>([]);
  const [isLoadingLibrary, setIsLoadingLibrary] = useState(false);
  const [libraryError, setLibraryError] = useState<string | null>(null);
  const [isSyncing, setIsSyncing] = useState(false);
  const [pendingUploads, setPendingUploads] = useState<PendingUpload[]>([]);
  const pendingRef = useRef<PendingUpload[]>([]);
  pendingRef.current = pendingUploads;
  const [isDragging, setIsDragging] = useState(false);
  const [selectedKeys, setSelectedKeys] = useState<string[]>([]);
  const [previewEntry, setPreviewEntry] = useState<LibraryItem | null>(null);
  // 文件夹是资产的存放范围，类目是当前范围内的筛选条件：两个维度分别存状态，
  // 避免把「全部资产」和「人物 / 场景」伪装成同级 Tab。
  const [activeCategoryKey, setActiveCategoryKey] =
    useState<AssetLibraryCategoryFilterKey>(ALL_CATEGORY_KEY);
  // null 表示真正的全部资产；有值表示只浏览该文件夹。
  const [activeFolderKey, setActiveFolderKey] =
    useState<AssetFolderKey | null>(null);
  const [newFolderOpen, setNewFolderOpen] = useState(false);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [droppedFiles, setDroppedFiles] = useState<AssetLibraryUploadPick[]>();
  // 批量删除只属于管理态；选材态的选择只服务于节点确认，两种任务不复用状态。
  const [bulkMode, setBulkMode] = useState(false);
  const [bulkIds, setBulkIds] = useState<string[]>([]);
  const [isBulkDeleting, setIsBulkDeleting] = useState(false);
  // 文件夹卡片上的「…」菜单与它派生的两个弹窗。都按 key 存而不是存整个 folder
  // 对象——folders 每次刷新都是新对象，存 key 才能跟着最新数据走。
  // 菜单项在打开弹窗时卸载，关闭后返回仍保留的菜单触发按钮。
  const libraryPopupRef = useRef<HTMLDivElement>(null);
  const folderMenuTriggerRef = useRef<HTMLButtonElement>(null);
  const folderDialogFinalFocus = () =>
    folderMenuTriggerRef.current?.isConnected
      ? folderMenuTriggerRef.current
      : libraryPopupRef.current;
  const [folderMenuKey, setFolderMenuKey] = useState<AssetFolderKey | null>(null);
  const [renameFolderKey, setRenameFolderKey] = useState<AssetFolderKey | null>(
    null,
  );
  const [coverFolderKey, setCoverFolderKey] = useState<AssetFolderKey | null>(
    null,
  );
  // 分页只管当前资产网格。切换文件夹 / 类目或改每页条数都回到第一页——留在
  // 第 3 页看一个只有 2 页的结果集没有意义。
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState<number>(ASSET_LIBRARY_PAGE_SIZES[0]);
  const [assetQuery, setAssetQuery] = useState('');


  useEffect(() => {
    setPage(1);
  }, [activeCategoryKey, activeFolderKey, assetQuery, format, pageSize]);

  // allowedMedia 变了(不同节点复用同一弹窗)时，把类目筛选收敛回允许集合。
  useEffect(() => {
    if (
      activeCategoryKey !== ALL_CATEGORY_KEY &&
      !categories.some((category) => category.key === activeCategoryKey)
    ) {
      setActiveCategoryKey(ALL_CATEGORY_KEY);
    }
  }, [categories, activeCategoryKey]);

  // 只读加载已有库；失败显示错误，避免把加载失败误当成空库。
  const refreshLibrary = useCallback(async (): Promise<LibraryItem[]> => {
    if (!project) return [];
    if (accountLibrary) {
      setRevision(n => n + 1);
      return [];
    }
    try {
      const [payload, shared] = await Promise.all([
        fetchFreezoneVideoCharacterLibrary(project),
        projectOnly ? null : fetchCatalog(project).catch(error => {
          toast.error(String(error));
          setScope('project');
          return null;
        }),
      ]);
      setCatalog(shared);
      const mine = new Set(shared?.mine);
      const items: LibraryItem[] = normalizeLibraryList(payload).map(entry => ({
        ...entry, raw: { ...entry.raw, scope: 'project', mine: mine.has(entry.url), ...shared?.permissions?.[entry.id ?? ''] },
      }));
      if (shared?.total == null) items.push(...normalizeLibraryList(shared?.items));
      setLibrary(items);
      return items;
    } catch (err) {
      console.warn('[asset-library] load failed', err);
      setLibraryError(err instanceof Error ? err.message : String(err));
      setLibrary([]);
      setCatalog(null);
      setScope('project');
      return [];
    }
  }, [project, projectOnly, accountLibrary]);

  // 自建文件夹是后加的路由，老后端会 404；当成「还没有自建文件夹」处理，系统
  // 文件夹照常可用，不要因此整个弹窗报错。
  const refreshFolders = useCallback(async () => {
    if (!project) return;
    try {
      const folders = await fetchFreezoneAssetLibraryFolders(project);
      setCustomFolders(Array.isArray(folders) ? folders : []);
    } catch (err) {
      console.warn('[asset-library] load folders failed, treat as empty', err);
      setCustomFolders([]);
    }
  }, [project]);

  const initialScope = useRef<string | null>(null);
  useEffect(() => {
    if (!open) initialScope.current = null;
    else if (!accountLibrary && catalog?.organization && initialScope.current !== project && !restrictUploads) {
      initialScope.current = project ?? null;
      setScope('org');
    }
  }, [catalog, open, project, restrictUploads, accountLibrary]);

  const initializeLibrary = useCallback(
    async (isCancelled?: () => boolean) => {
      if (!project) return;
      setIsLoadingLibrary(true);
      setLibraryError(null);
      await Promise.all([refreshLibrary(), refreshFolders()]);
      if (!isCancelled?.()) setIsLoadingLibrary(false);
    },
    [project, refreshLibrary, refreshFolders],
  );

  useEffect(() => {
    if (!open || !project || accountLibrary) return;
    // 关闭后不再更新加载状态。
    let cancelled = false;
    void initializeLibrary(() => cancelled);
    return () => {
      cancelled = true;
    };
  }, [open, project, initializeLibrary, accountLibrary]);

  useEffect(() => {
    if (open) return;
    const timer = window.setTimeout(() => {
      pendingRef.current.forEach((p) => URL.revokeObjectURL(p.previewUrl));
      setPendingUploads([]);
      setLibrary([]);
      setCatalog(null);
      setScope(accountLibrary ? 'personal' : 'project');
      setOtherCanvases(false);
      setFormat('');
      setCustomFolders([]);
      setLibraryError(null);
      setIsDragging(false);
      setIsSyncing(false);
      setSelectedKeys([]);
      setPreviewEntry(null);
      setActiveCategoryKey(ALL_CATEGORY_KEY);
      setActiveFolderKey(null);
      setNewFolderOpen(false);
      setUploadOpen(false);
      setDroppedFiles(undefined);
      setBulkMode(false);
      setBulkIds([]);
      setAssetQuery('');
    }, 240);
    return () => window.clearTimeout(timer);
  }, [open, accountLibrary]);

  useEffect(() => {
    if (mode === 'manage') {
      setSelectedKeys([]);
      return;
    }
    setBulkMode(false);
    setBulkIds([]);
  }, [mode]);

  useEffect(() => {
    return () => {
      pendingRef.current.forEach((p) => URL.revokeObjectURL(p.previewUrl));
    };
  }, []);

  const handleSyncFromMainline = useCallback(async () => {
    if (!project || isSyncing) return;
    setIsSyncing(true);
    setLibraryError(null);
    try {
      const items = await syncFreezoneAssetLibraryFromMainline(project);
      if (libraryOssEnabled()) await refreshLibrary();
      else setLibrary(normalizeLibraryList(items));
      onSuccess?.();
    } catch (err) {
      console.error('[asset-library] sync failed', err);
      setLibraryError(err instanceof Error ? err.message : String(err));
    } finally {
      setIsSyncing(false);
    }
  }, [project, isSyncing, onSuccess, refreshLibrary]);

  const handleCreateFolder = useCallback(
    async (name: string): Promise<AssetFolderKey> => {
      if (!project) throw new Error(t('canvas.assetLibrary.projectNotReady'));
      if (scope === 'org') {
        const folder = await orgFolder('POST', undefined, name);
        await refreshLibrary();
        return folder.id;
      }
      const folder = await createFreezoneAssetLibraryFolder(project, name);
      await refreshFolders();
      return folder.id;
    },
    [project, refreshFolders, scope, refreshLibrary, t],
  );

  const removePending = useCallback((id: string) => {
    setPendingUploads((prev) => {
      const target = prev.find((p) => p.id === id);
      if (target) URL.revokeObjectURL(target.previewUrl);
      return prev.filter((p) => p.id !== id);
    });
  }, []);

  const uploadOne = useCallback(
    async (entry: PendingUpload) => {
      const { file } = entry;
      if (!project) return;
      try {
        if (!restrictUploads && libraryOssEnabled()) {
          const saved = await uploadLibraryAsset(project, file, entry.name, entry.category ?? 'other', entry.folder, entry.scope);
          if (!saved) return removePending(entry.id);
        } else {
          const uploaded =
            entry.media === 'image'
              ? await uploadFreezoneImage(project, file, file.name)
              : await uploadFreezoneVideo(project, file, file.name);
          const cleanUrl = uploaded.url.split('?')[0];
          await submitFreezoneAddVideoCharacterLibraryItem(project, {
            name: stripExtension(file.name),
            media: entry.media,
            category: entry.category ?? undefined,
            folder: entry.folder,
            imageUrls: entry.media === 'image' ? [cleanUrl] : undefined,
            videoUrl: entry.media === 'video' ? cleanUrl : undefined,
            audioUrl: entry.media === 'audio' ? cleanUrl : undefined,
          });
        }
        URL.revokeObjectURL(entry.previewUrl);
        setPendingUploads((prev) => prev.filter((p) => p.id !== entry.id));
        await refreshLibrary();
        onSuccess?.();
      } catch (err) {
        console.error('[asset-library] upload failed', err);
        const message = err instanceof Error ? err.message : String(err);
        setPendingUploads((prev) =>
          prev.map((p) =>
            p.id === entry.id ? { ...p, status: 'failed', error: message } : p,
          ),
        );
      }
    },
    [project, refreshLibrary, onSuccess, restrictUploads, removePending],
  );

  const openUpload = useCallback(() => {
    if (projectUploadsOnly) {
      if (catalog?.editable === false) return;
      if (scope !== 'project') {
        setScope('project');
        setActiveFolderKey(null);
      }
    }
    setUploadOpen(true);
  }, [projectUploadsOnly, catalog, scope]);

  const startUploads = useCallback(
    (
      picks: AssetLibraryUploadPick[],
      folder: AssetFolderKey,
      category: AssetCategory | null,
      target: 'project' | AssetDestination = 'project',
    ) => {
      if (!project || picks.length === 0) return;
      const accepted = picks.map(({ file, media, name }): PendingUpload => ({
        file, name: name?.trim() || stripExtension(file.name).slice(0, 60),
        id: makeId(), fileName: file.name, scope: target, previewUrl: URL.createObjectURL(file),
        media, category, folder, status: 'uploading',
      }));
      setPendingUploads((prev) => [...prev, ...accepted]);
      // 把范围切到目标文件夹，并保留本次指定的类目，确保上传进度立刻可见。
      setActiveCategoryKey(category ?? ALL_CATEGORY_KEY);
      setScope(target);
      setBulkIds([]);
      setBulkMode(false);
      setActiveFolderKey(accountLibrary || (target === 'org' && folder === 'other') ? null : folder);
      setFormat('');
      setAssetQuery('');
      setPage(1);
      if (accountLibrary) {
        // 共用确认框一次只能确认一个重复文件。
        void (async () => { for (const entry of accepted) await uploadOne(entry); })();
      } else {
        accepted.forEach(entry => void uploadOne(entry));
      }
    },
    [project, uploadOne, accountLibrary],
  );

  const handleDeleteEntry = useCallback(
    async (entry: LibraryItem) => {
      if (!project || !entry.id) return;
      const confirmed = await confirmDialog({
        title: t('canvas.assetLibrary.deleteEntryTitle'),
        description: t('canvas.assetLibrary.deleteEntryDescription', {
          name: entry.name || entry.id,
        }),
        confirmText: t('canvas.assetLibrary.delete'),
        confirmVariant: 'destructive',
      });
      if (!confirmed) return;
      try {
        await removeLibraryAsset(project, entry.id);
        await refreshLibrary();
      } catch (err) {
        console.error('[asset-library] delete failed', err);
        setLibraryError(err instanceof Error ? err.message : String(err));
      }
    },
    [project, refreshLibrary],
  );

  const handleDownloadEntry = useCallback(async (entry: LibraryItem) => {
    try {
      await downloadUrlAsFile(
        resolveImageDisplayUrl(entry.url),
        libraryItemDownloadFilename(entry),
      );
    } catch (err) {
      toast.error(
        t('canvas.assetLibrary.downloadFailed', {
          detail: err instanceof Error ? err.message : String(err),
        }),
      );
    }
  }, []);

  const handleBulkDelete = useCallback(async () => {
    if (!project || bulkIds.length === 0 || isBulkDeleting) return;
    const confirmed = await confirmDialog({
      title: t('canvas.assetLibrary.bulkDeleteTitle'),
      description: t('canvas.assetLibrary.bulkDeleteDescription', {
        count: bulkIds.length,
      }),
      confirmText: t('canvas.assetLibrary.delete'),
      confirmVariant: 'destructive',
    });
    if (!confirmed) return;
    setIsBulkDeleting(true);
    setLibraryError(null);
    // 一条失败不能把剩下的也拦住——最常见的是这个 id 已经被别处删掉了，为它把
    // 另外几十项的删除全放弃说不过去。逐条来，记下失败的，成功的照删。
    const failed = new Map<string, unknown>();
    let lastError: unknown = null;
    try {
      for (const id of bulkIds) {
        try {
          await removeLibraryAsset(project, id);
        } catch (err) {
          console.error('[asset-library] bulk delete failed', id, err);
          failed.set(id, err);
          lastError = err;
        }
      }
      // 已删掉的那些要从视图里消失，所以失败了照样刷一次。
      const remaining = await refreshLibrary();
      // 组织素材单独分页，不能用当前项目列表或某一页判断它是否仍存在。
      const alive = new Set(remaining.map((entry) => entry.id));
      const retryIds: string[] = [];
      for (const [id, error] of failed) {
        if (id.startsWith('org:') || id.startsWith('personal:')) {
          if ((error instanceof ApiError || error instanceof BackendStatusError) && [403, 404, 410].includes(error.status)) continue;
          retryIds.push(id);
        } else if (alive.has(id)) {
          retryIds.push(id);
        }
      }
      setBulkIds(retryIds);
      if (lastError) {
        const message =
          lastError instanceof Error ? lastError.message : String(lastError);
        setLibraryError(
          t('canvas.assetLibrary.bulkDeleteFailed', {
            count: failed.size,
            detail: message,
          }),
        );
      }
    } finally {
      setIsBulkDeleting(false);
    }
  }, [project, bulkIds, isBulkDeleting, refreshLibrary]);

  // 调用方（生图/图片编辑节点只要图片）不要的媒介，在任何视图里都不出现。
  const scopedLibrary = useMemo(() => library.filter(entry =>
    scope === 'all' || (scope === 'mine' ? entry.raw.mine : (entry.raw.scope ?? 'project') === scope)
  ), [scope, library]);
  const canManage = (entry: LibraryItem) => accountLibrary || entry.raw.scope === 'org' || entry.id?.startsWith('oss:')
    ? entry.raw.can_manage === true : catalog?.editable !== false && (!catalog?.organization || catalog.admin);
  const allowedItems = useMemo(
    () =>
      allowedMedia
        ? scopedLibrary.filter((entry) => allowedMedia.includes(entry.media))
        : scopedLibrary,
    [scopedLibrary, allowedMedia],
  );

  // 左侧文件夹导航与常驻面板「资产库」tab 共用同一套分法（见 buildAssetFolders）。
  const folders = useMemo(
    () => scope === 'org'
      ? buildAssetFolders(allowedItems, t, catalog?.folders, catalog?.counts).filter(folder => folder.key !== 'mainline')
        .map(folder => ({...folder, system: folder.system || !catalog?.admin}))
      : buildAssetFolders(allowedItems, t, scope === 'project' ? customFolders : [], scope === 'project' ? undefined : catalog?.counts),
    [allowedItems, t, customFolders, scope, catalog],
  );
  const uploadableFolders = useMemo(
    () => folders.filter((folder) => folder.uploadable),
    [folders],
  );

  const activeFolder = useMemo(() => {
    if (!activeFolderKey) return null;
    const found = folders.find((folder) => folder.key === activeFolderKey);
    if (found) return found;
    // 空的系统类目文件夹是「有内容才出现」的（见 buildAssetFolders），所以往一个
    // 还没有素材的类目里传第一个文件时，它并不在 folders 里。这时若照常回落到
    // 文件夹网格，上传中的卡片就没地方落——进度看不见，失败了连「移除」也点不到。
    // 给个同 key 的空壳兜住。只在确实有上传要落进来时才造，免得把刚删掉的文件夹
    // 又变出来。
    if (!pendingUploads.some((p) => p.folder === activeFolderKey)) return null;
    const placeholder: AssetFolder = {
      key: activeFolderKey,
      label: systemFolderLabelKey(activeFolderKey)
        ? t(systemFolderLabelKey(activeFolderKey) as string)
        : activeFolderKey,
      items: [],
      system: true,
      uploadable: true,
    };
    return placeholder;
  }, [folders, activeFolderKey, pendingUploads]);
  const renameFolder = useMemo(
    () => folders.find((folder) => folder.key === renameFolderKey) ?? null,
    [folders, renameFolderKey],
  );
  const coverFolder = useMemo(
    () => folders.find((folder) => folder.key === coverFolderKey) ?? null,
    [folders, coverFolderKey],
  );

  const handleDeleteFolder = useCallback(
    async (folder: AssetFolder) => {
      if (!project || folder.system) return;
      const moved = scope === 'org' ? catalog?.counts?.[folder.key] ?? 0
        : library.filter(entry => entry.folder === folder.key).length;
      const confirmed = await confirmDialog({
        title: t('canvas.assetLibrary.deleteFolderTitle'),
        description:
          moved > 0
            ? t('canvas.assetLibrary.deleteFolderDescriptionWithItems', {
                name: folder.label,
                count: moved,
              })
            : t('canvas.assetLibrary.deleteFolderDescription', { name: folder.label }),
        confirmText: t('canvas.assetLibrary.delete'),
        confirmVariant: 'destructive',
      });
      if (!confirmed) return;
      try {
        if (scope === 'org') await orgFolder('DELETE', folder.key);
        else await deleteFreezoneAssetLibraryFolder(project, folder.key);
      } catch (err) {
        console.error('[asset-library] delete folder failed', err);
        setLibraryError(err instanceof Error ? err.message : String(err));
      }
      if (activeFolderKey === folder.key) setActiveFolderKey(null);
      await Promise.all([refreshLibrary(), refreshFolders()]);
    },
    [catalog, scope, project, library, activeFolderKey, refreshLibrary, refreshFolders],
  );
  // 直接拖文件时，文件夹决定保存位置，类目筛选决定标签。全部资产 + 全部类别时
  // 默认落到「待分类资产」，避免一个没有存放位置的上传入口。
  const dropTarget = useMemo<
    { folder: AssetFolderKey; category: AssetCategory | null; label: string } | null
  >(() => {
    const category =
      activeCategoryKey === ALL_CATEGORY_KEY
        ? null
        : categories.find((entry) => entry.key === activeCategoryKey) ?? null;
    if (activeFolder?.uploadable) {
      return {
        folder: activeFolder.key,
        category: category?.key ?? null,
        label: activeFolder.label,
      };
    }
    if (activeFolder) return null;
    if (category) {
      return { folder: category.key, category: category.key, label: t(category.labelKey) };
    }
    return {
      folder: 'other',
      category: 'other',
      label: t('canvas.assetLibrary.uncategorized'),
    };
  }, [activeCategoryKey, activeFolder, categories]);

  const handleDrop = useCallback(
    (event: React.DragEvent<HTMLDivElement>) => {
      event.preventDefault();
      setIsDragging(false);
      const files = event.dataTransfer?.files;
      if (!files?.length || !dropTarget) return;
      const picks: AssetLibraryUploadPick[] = [];
      Array.from(files).forEach((file) => {
        const media = file.type.startsWith('image/')
          ? ('image' as const)
          : file.type.startsWith('video/')
            ? ('video' as const)
            : file.type.startsWith('audio/')
              ? ('audio' as const)
              : null;
        if (!media) return;
        if (allowedMedia && !allowedMedia.includes(media)) return;
        picks.push({ file, media, name: stripExtension(file.name).slice(0, 60) });
      });
      if (accountLibrary) {
        if (!picks.length) return toast.error(t('canvas.assetLibrary.unsupported'));
        setDroppedFiles(picks);
        openUpload();
        return;
      }
      if (scope === 'org' || catalog?.editable === false) {
        if (!projectUploadsOnly) toast.info(t('canvas.assetLibrary.shared.explicit'));
        openUpload();
        return;
      }
      startUploads(picks, dropTarget.folder, dropTarget.category);
    },
    [dropTarget, allowedMedia, startUploads, scope, catalog, t, openUpload, projectUploadsOnly, accountLibrary],
  );

  const visibleItems = useMemo(() => {
    const scopedItems = activeFolder ? activeFolder.items : allowedItems;
    const categorizedItems =
      activeCategoryKey === ALL_CATEGORY_KEY
        ? scopedItems
        : scopedItems.filter((entry) => entry.category === activeCategoryKey);
    const normalizedQuery = assetQuery.trim().toLowerCase();
    if (!normalizedQuery) return categorizedItems;
    return categorizedItems.filter((entry) =>
      [entry.name, entry.raw.uploader].some(value =>
        typeof value === 'string' && value.toLowerCase().includes(normalizedQuery)),
    );
  }, [activeCategoryKey, activeFolder, allowedItems, assetQuery]);

  // 暂存已选项目，跨页选择仍按确认时的服务端权限导入。
  const selectedRefs = useRef(new Map<string, LibraryItem>());
  useEffect(() => { selectedRefs.current.clear(); }, [project, open]);
  const [remote, setRemote] = useState<Catalog | null>(null);
  const [fetching, setFetching] = useState(false);
  const [remoteError, setRemoteError] = useState('');
  const legacyPaging = accountLibrary ? null : catalog;
  const paginated = open && !otherCanvases && (accountLibrary || (!projectOnly && catalog?.organization && catalog.total != null && scope !== 'project'));
  const mediaFilter = format || allowedMedia?.join(',') || '';
  const localTotal = visibleItems.length;
  useEffect(() => {
    setRemote(null);
    setRemoteError('');
    setFetching(false);
    if (!project || !paginated) return;
    let current = true;
    setFetching(true);
    const timer = window.setTimeout(() => {
      void fetchCatalog(project, {
        ...(accountLibrary ? { scope, page } : { start: Math.max(0, (page - 1) * pageSize - localTotal), mine: scope === 'mine' }),
        size: pageSize, q: assetQuery.trim(), media: mediaFilter,
        ...(activeFolderKey ? { folder: activeFolderKey } : {}),
        ...(activeCategoryKey !== ALL_CATEGORY_KEY ? { category: activeCategoryKey } : {}),
      }).then(data => {
        if (!current) return;
        if (accountLibrary) {
          setCatalog(data);
          if (!data?.can_manage) { setBulkMode(false); setBulkIds([]); }
        }
        const last = Math.max(1, Math.ceil(((data?.total ?? 0) + localTotal) / pageSize));
        if (page > last) setPage(last);
        else setRemote(data);
      }).catch(err => { if (current) setRemoteError(String(err)); })
        .finally(() => { if (current) setFetching(false); });
    }, assetQuery ? 180 : 0);
    return () => { current = false; window.clearTimeout(timer); };
  }, [project, paginated, legacyPaging, accountLibrary, revision, page, pageSize, assetQuery, mediaFilter, scope,
    activeFolderKey, activeCategoryKey, localTotal]);

  const visiblePending = useMemo(() => {
    const scopedPending = pendingUploads.filter(entry =>
      (scope === 'all' || scope === 'mine' || scope === entry.scope)
      && (!activeFolder || entry.folder === activeFolder.key)
    );
    const categorizedPending =
      activeCategoryKey === ALL_CATEGORY_KEY
        ? scopedPending
        : scopedPending.filter((entry) => entry.category === activeCategoryKey);
    const normalizedQuery = assetQuery.trim().toLowerCase();
    if (!normalizedQuery) return categorizedPending;
    return categorizedPending.filter((entry) =>
      entry.fileName.toLowerCase().includes(normalizedQuery),
    );
  }, [activeCategoryKey, activeFolder, assetQuery, pendingUploads, scope]);

  const isSelected = useCallback(
    (key: string) => selectedKeys.includes(key),
    [selectedKeys],
  );

  const selectionKey = useCallback(
    (entry: LibraryItem) =>
      `${entry.media}:${entry.id ?? entry.url}:${entry.fileIndex ?? 0}`,
    [],
  );

  const toggleSelect = useCallback(
    (key: string, entry: LibraryItem) => {
      selectedRefs.current.set(key, entry);
      setSelectedKeys((prev) => {
        if (prev.includes(key)) return prev.filter((k) => k !== key);
        // 每种媒介各自独立的选择配额：切筛选时不会被别的媒介占满 maxSelectable
        // 而卡住当前媒介的勾选（selectionKey 前缀即 media）。
        const media = key.split(':', 1)[0];
        const sameMediaCount = prev.filter((k) =>
          k.startsWith(`${media}:`),
        ).length;
        if (sameMediaCount >= maxSelectable) return prev;
        return [...prev, key];
      });
    },
    [maxSelectable],
  );

  const toggleBulk = useCallback((id: string) => {
    setBulkIds((prev) =>
      prev.includes(id) ? prev.filter((k) => k !== id) : [...prev, id],
    );
  }, []);

  const handleConfirm = useCallback(async () => {
    if (!project) return;
    if (selectedKeys.length === 0) {
      onClose();
      return;
    }
    if (onConfirm) {
      const target = readUrl();
      const byKey = new Map(selectedRefs.current);
      for (const entry of library) byKey.set(selectionKey(entry), entry);
      const selections: AssetLibrarySelection[] = [];
      for (const key of selectedKeys) {
        const entry = byKey.get(key);
        if (entry && entry.url) {
          try {
            const ref = entry.raw.scope === 'org' || entry.raw.scope === 'personal' ? await forProject(project, entry) : entry;
            selections.push({ media: ref.media, url: ref.url, name: ref.name });
          } catch (err) {
            toast.error(String(err));
            return;
          }
        }
      }
      if (readUrl().project !== target.project || readUrl().canvas !== target.canvas) return;
      onConfirm(selections);
    }
    onClose();
  }, [project, library, onClose, onConfirm, selectedKeys, selectionKey]);

  if (typeof document === 'undefined' || !open) return null;

  // 分页只作用在当前范围和类目过滤后的资产。上传中的占位卡不参与分页——它们
  // 几秒后就变成正式条目，被翻到后面反而看不到进度。
  const pagedTotal = localTotal + (paginated ? remote?.total ?? 0 : 0);
  const counts = paginated ? remote?.counts ?? catalog?.counts : undefined;
  const pageCount = Math.max(1, Math.ceil(pagedTotal / pageSize));
  // 删素材会让总页数缩水，停在已经不存在的页上就成空白了，这里兜一下。
  const safePage = paginated ? page : Math.min(page, pageCount);
  const pageStart = (safePage - 1) * pageSize;
  const pagedItems = visibleItems.slice(pageStart, pageStart + pageSize);
  // 按资产分页。一个旧条目可能含多张图，在分页后展开才不会截掉最后几张。
  if (paginated) pagedItems.push(...normalizeLibraryList(remote?.items.slice(0, pageSize - pagedItems.length)));
  const hasFilters = accountLibrary && (assetQuery || format || activeCategoryKey !== ALL_CATEGORY_KEY);
  const clearFilters = () => {
    setAssetQuery('');
    setActiveCategoryKey(ALL_CATEGORY_KEY);
    setFormat('');
    setPage(1);
  };
  const selectedCount = selectedKeys.length;
  // 配额按媒介算（selectionKey 前缀即 media），所以「选满禁选」也得按条目自己的
  // 媒介判断——文件夹里图片和视频是混着的。
  const selectedCountOf = (media: AssetLibraryMedia) =>
    selectedKeys.filter((k) => k.startsWith(`${media}:`)).length;
  const hasSelection = selectedCount > 0;
  const categoryFilters: Array<{
    key: AssetLibraryCategoryFilterKey;
    label: string;
  }> = [
    { key: ALL_CATEGORY_KEY, label: t('canvas.assetLibrary.allCategories') },
    ...categories.map((category) => ({
      key: category.key,
      label: t(category.labelKey),
    })),
  ];
  const canImportEntry = (entry: LibraryItem) =>
    (entry.raw.scope !== 'org' && entry.raw.scope !== 'personal') || canImportFromCatalog(catalog);
  const needsPersonalCopy = scope === 'org' && catalog?.editable && !canImportFromCatalog(catalog);
  const voiceAction = (entry: LibraryItem) => {
    if (!onSelectVoiceAsset || entry.media !== 'audio' || !canImportEntry(entry)) return null;
    const { id, name } = entry;
    // Shared preview URLs may omit the extension.
    const extension = entry.url.split(/[?#]/)[0]?.match(/\.([^./]+)$/)?.[1]
      ?? (typeof entry.raw.ext === 'string' ? entry.raw.ext.trim().replace(/^\./, '') : undefined);
    const unsupported = extension
      ? !/^(mp3|wav|m4a|aac|ogg)$/i.test(extension)
      : entry.raw.scope !== 'org';
    const reason = !id || !project
      ? t('voiceDesign.libraryUnavailable')
      : unsupported
        ? t('voiceDesign.libraryUnsupported')
        : undefined;
    return (
      <span title={reason} className="pointer-events-auto">
        <Button size="xs" variant="outline" title={reason}
          disabled={selectionDisabled || !!reason}
          className="rounded-full"
          onClick={event => {
            event.stopPropagation();
            if (!id || !project) return;
            setPreviewEntry(null);
            onSelectVoiceAsset({
              id, name,
              importToProject: entry.raw.scope === 'org'
                ? async () => (await forProject(project, entry)).id
                : undefined,
            });
          }}>
          {t('voiceDesign.chooseProjectVoice')}
        </Button>
      </span>
    );
  };

  const activeScopeLabel = accountLibrary ? t(scope === 'org' ? 'canvas.assetLibrary.org' : 'canvas.assetLibrary.personal') : activeFolder?.label ?? (catalog?.organization
    ? t(`canvas.assetLibrary.shared.${scope}`)
    : t('voiceDesign.projectAssets'));

  return (
    <Dialog open={open} onOpenChange={next => { if (!next) onClose(); }}>
      <DialogContent
        ref={libraryPopupRef}
        className={ASSET_LIBRARY_MODAL_CLASS}
        overlayClassName="z-[300] bg-black/55"
        aria-label={t('canvas.assetLibrary.title')}
        onClick={(event) => event.stopPropagation()}
        onDragOver={(event) => {
          if (view !== 'assets' || otherCanvases) return;
          event.preventDefault();
          setIsDragging(true);
        }}
        onDragLeave={(event) => {
          if (event.currentTarget === event.target) setIsDragging(false);
        }}
        onDrop={view === 'assets' && !otherCanvases ? handleDrop : undefined}
      >
        <DialogHeader className="border-b border-border px-5 py-4">
          <DialogTitle>{t('canvas.assetLibrary.title')}</DialogTitle>
        </DialogHeader>
        {accountLibrary && <LibraryScopes value={otherCanvases ? 'otherCanvases' : scope === 'org' ? 'org' : 'personal'}
          organization={catalog?.organization} other={mode === 'manage'} onChange={next => {
            setOtherCanvases(next === 'otherCanvases');
            if (next !== 'otherCanvases') setScope(next);
            clearFilters();
            setBulkMode(false);
            setBulkIds([]);
            setLibraryError(null);
          }} />}
        <div className="flex min-h-0 flex-1">
          {!accountLibrary && <aside className="ui-scrollbar flex w-40 shrink-0 flex-col gap-1 overflow-y-auto border-r border-border px-2 py-4 max-sm:w-14 sm:px-3 md:w-52">
            <button
              type="button"
              title={t('canvas.assetLibrary.allAssets')}
              onClick={() => {
                setView('assets');
                setActiveFolderKey(null);
                setActiveCategoryKey(ALL_CATEGORY_KEY);
              }}
              aria-label={t('canvas.assetLibrary.allAssets')}
              aria-pressed={view === 'assets' && !activeFolder}
              className={navigationClass}
            >
              <LayoutGrid className="size-4 shrink-0" />
              <span className="min-w-0 flex-1 truncate max-sm:hidden">{t('canvas.assetLibrary.allAssets')}</span>
              <span className="text-xs font-normal tabular-nums opacity-60 max-sm:hidden">{allowedItems.length + Object.values(counts ?? {}).reduce((total, n) => total + n, 0)}</span>
            </button>
            {showRecent && (
              <button
                type="button"
                className={navigationClass}
                title={t('voiceDesign.recentGenerations')}
                aria-label={t('voiceDesign.recentGenerations')}
                aria-pressed={view === 'recent'}
                onClick={() => setView('recent')}
              >
                <History className="size-4 shrink-0" />
                <span className="truncate max-sm:hidden">{t('voiceDesign.recentGenerations')}</span>
              </button>
            )}
            <div className="mt-3 border-t border-border px-3 pt-4 text-xs text-muted-foreground">
              <span className="max-sm:hidden">{t('canvas.assetLibrary.folders')}</span>
            </div>
            <div className="space-y-1">
              {folders.map((folder) => (
                <FolderCard
                  key={folder.key}
                  folder={folder}
                  extraCount={counts?.[folder.key] ?? 0}
                  active={view === 'assets' && activeFolder?.key === folder.key}
                  menuOpen={folderMenuKey === folder.key}
                  onToggleMenu={(trigger) => {
                    if (trigger) folderMenuTriggerRef.current = trigger;
                    setFolderMenuKey((prev) =>
                      prev === folder.key ? null : folder.key,
                    );
                  }}
                  onOpen={() => {
                    setView('assets');
                    setActiveFolderKey(folder.key);
                    setActiveCategoryKey(ALL_CATEGORY_KEY);
                  }}
                  onSend={
                    onSendFolderToCanvas && !paginated
                      ? async () => {
                          if (!project) return;
                          try {
                            const items = folder.items.some(entry => entry.raw.scope === 'org')
                              ? await Promise.all(folder.items.map(entry => forProject(project, entry)))
                              : folder.items;
                            onSendFolderToCanvas({ ...folder, items });
                          } catch (err) {
                            toast.error(String(err));
                            return;
                          }
                          onClose();
                        }
                      : undefined
                  }
                  onEditCover={scope === 'org' ? undefined : () => {
                    setFolderMenuKey(null);
                    setCoverFolderKey(folder.key);
                  }}
                  onRename={() => {
                    setFolderMenuKey(null);
                    setRenameFolderKey(folder.key);
                  }}
                  onDelete={() => {
                    setFolderMenuKey(null);
                    void handleDeleteFolder(folder);
                  }}
                />
              ))}
            </div>
          </aside>}

          {otherCanvases && project ? (
            <div className="flex min-w-0 flex-1 flex-col"><OtherCanvasAssets project={project} onClose={onClose} /></div>
          ) : view === 'recent' && showRecent && project ? (
            <VoiceDesignHistoryPanel
              key={project}
              project={project}
              selectionDisabled={selectionDisabled}
              onSelect={onSelectCandidate ? candidate => {
                onSelectCandidate(candidate);
                onClose();
              } : undefined}
              onSaved={() => {
                void refreshLibrary();
                onSuccessRef.current?.();
              }}
            />
          ) : (
            <section className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto">
              <div className="shrink-0 p-3 pb-2 sm:p-5 sm:pb-2">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <h3 className="truncate font-heading text-sm font-medium">{activeScopeLabel}</h3>
                    {(!accountLibrary || scope === 'org') && (
                      <p className="mt-1.5 text-xs text-muted-foreground">
                        {t(needsPersonalCopy ? 'canvas.assetLibrary.personalCopyHint'
                          : scope === 'org' ? 'canvas.assetLibrary.shared.notice' : 'canvas.assetLibrary.subtitle')}
                      </p>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {!accountLibrary && scope !== 'org' && (
                      <Button size="sm" variant="outline"
                        type="button"
                        onClick={() => void handleSyncFromMainline()}
                        disabled={!project || isSyncing || catalog?.editable === false}
                        title={t('canvas.assetLibrary.resyncTitle')}
                      >
                        {isSyncing ? (
                          <Loader2 className="size-3.5 animate-spin" />
                        ) : (
                          <RefreshCw className="size-3.5" />
                        )}
                        {t('canvas.assetLibrary.syncMainline')}
                      </Button>
                    )}
                    {mode === 'manage' && (!accountLibrary || remote?.can_manage) && (
                      <Button size="sm" variant="outline"
                        type="button"
                        onClick={() => {
                          setBulkMode((prev) => !prev);
                          setBulkIds([]);
                        }}
                        aria-pressed={bulkMode}
                        className="aria-pressed:bg-muted"
                        title={t(
                          bulkMode
                            ? 'canvas.assetLibrary.exitBulkDelete'
                            : 'canvas.assetLibrary.bulkDeleteHint',
                        )}
                      >
                        <ListChecks className="size-3.5" />
                        {t(
                          bulkMode
                            ? 'canvas.assetLibrary.exitBulkDelete'
                            : 'canvas.assetLibrary.bulkDeleteTitle',
                        )}
                      </Button>
                    )}
                    {!accountLibrary && <Button size="sm" variant="outline"
                      type="button"
                      onClick={() => setNewFolderOpen(true)}
                      disabled={!project || (scope === 'org' ? !catalog?.admin : scope !== 'project' || catalog?.editable === false)}
                    >
                      <FolderPlus className="size-3.5" />
                      {t('canvas.assetLibrary.newFolder')}
                    </Button>}
                    <Button size="sm"
                      type="button"
                      onClick={openUpload}
                      disabled={!project || isLoadingLibrary || ((projectUploadsOnly || scope === 'project') && catalog?.editable === false)}
                    >
                      <Upload className="size-3.5" />
                      {catalog?.organization && (scope === 'project' || scope === 'org')
                        ? t(scope === 'org' && !projectUploadsOnly ? 'canvas.assetLibrary.shared.uploadOrg' : 'canvas.assetLibrary.shared.uploadProject')
                        : t('canvas.assetLibrary.uploadAssets')}
                    </Button>
                  </div>
                </div>
                {!accountLibrary && catalog?.organization && (
                  <div className="flex shrink-0 gap-1 overflow-x-auto mt-3">
                    {(['all', 'project', 'org', 'mine'] as const).map(key => (
                      <button key={key} type="button" aria-pressed={scope === key}
                        className={`whitespace-nowrap rounded-md px-3 py-1.5 text-xs ${scope === key
                          ? 'bg-white/[0.09] text-foreground' : 'text-muted-foreground hover:bg-accent'}`}
                        onClick={() => {
                          setScope(key);
                          setActiveFolderKey(null);
                          setBulkIds([]);
                          setPage(1);
                        }}>
                        {t(`canvas.assetLibrary.shared.${key}`)}
                      </button>
                    ))}
                  </div>
                )}
                <div className="mt-4 flex items-center gap-3">
                  {accountLibrary && mode === 'manage' && (
                    <select aria-label={t('canvas.assetLibrary.formats')} value={format} onChange={event => setFormat(event.target.value)}
                      className="h-9 rounded-md border border-border bg-background px-2 text-xs">
                      <option value="">{t('canvas.assetLibrary.formats')}</option>
                      {['video', 'image', 'audio'].map(key => <option key={key} value={key}>{t(`canvas.assetLibrary.media.${key}`)}</option>)}
                    </select>
                  )}
                  <div className="relative min-w-0 flex-1">
                    <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
                    <Input
                        type="search"
                        value={assetQuery}
                        onChange={(event) => setAssetQuery(event.target.value)}
                        aria-label={t('canvas.assetLibrary.searchAssets')}
                        placeholder={t('canvas.assetLibrary.searchPlaceholder')}
                      className="h-9 rounded-md border-input/80 pl-9 pr-8 focus-visible:border-ring/70 focus-visible:ring-1 focus-visible:ring-ring/30 [&::-webkit-search-cancel-button]:appearance-none"
                    />
                    {assetQuery && (
                      <button
                        type="button"
                        onClick={() => setAssetQuery('')}
                        aria-label={t('canvas.assetLibrary.clearSearch')}
                        className="absolute right-2 top-1/2 flex h-4 w-4 -translate-y-1/2 items-center justify-center rounded-full text-muted-foreground transition-colors hover:bg-white/10 hover:text-foreground"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    )}
                  </div>
                  {hasFilters && (
                    <Button size="sm" variant="ghost" onClick={clearFilters}>
                      {t('canvas.assetLibrary.clearFilters')}
                    </Button>
                  )}
                  {(isLoadingLibrary || fetching) && (
                    <Loader2 className="h-3.5 w-3.5 animate-spin text-text-muted" />
                  )}
                  <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
                    {t('canvas.assetLibrary.itemCount', { count: pagedTotal })}
                  </span>
                </div>
                <div
                  className="ui-scrollbar-hidden mt-3 flex min-w-0 items-center gap-1 overflow-x-auto rounded-md border border-border/70 p-1"
                  aria-label={t('canvas.assetLibrary.categories')}
                >
                  {categoryFilters.map((filter) => (
                    <button
                      key={filter.key}
                      type="button"
                      onClick={() => setActiveCategoryKey(filter.key)}
                      aria-label={t('canvas.assetLibrary.categoryAria', { label: filter.label })}
                      aria-pressed={filter.key === activeCategoryKey}
                      className={`shrink-0 rounded-sm px-3 py-1.5 text-xs font-medium transition-colors ${
                        filter.key === activeCategoryKey
                          ? 'bg-white/[0.09] text-foreground'
                          : 'text-muted-foreground hover:bg-white/[0.05] hover:text-foreground'
                      }`}
                    >
                      {filter.label}
                    </button>
                  ))}
                </div>
              </div>

              {/* 当前范围内的资产网格 */}
              <div className="ui-scrollbar relative min-h-44 flex-1 overflow-y-auto px-3 pb-4 sm:px-5">
                {isDragging && dropTarget && (
                  <div className="pointer-events-none absolute inset-x-5 inset-y-0 z-10 flex items-center justify-center rounded-sm border border-dashed border-primary/60 bg-primary/10 text-sm text-foreground">
                    {t('canvas.assetLibrary.dropToUpload', { label: dropTarget.label })}
                  </div>
                )}
                {remoteError && <p role="alert" className="text-sm text-destructive">{remoteError}</p>}
                {libraryError && (
                  <div className="mb-3 rounded-md bg-red-500/10 px-3 py-2 text-[12px] text-red-400">
                    {t('canvas.assetLibrary.loadFailed', { detail: libraryError })}
                  </div>
                )}
                <div
                  className="grid gap-3.5"
                  style={{
                    gridTemplateColumns: 'repeat(auto-fill, minmax(min(100%, 154px), 1fr))',
                  }}
                >
                  {/* In-flight uploads */}
                  {visiblePending.map((p) => (
                    <div
                      key={p.id}
                      className={`group relative aspect-square ${ASSET_LIBRARY_CARD_CLASS}`}
                    >
                      {p.media === 'image' ? (
                        <img
                          src={p.previewUrl}
                          alt=""
                          className="h-full w-full object-cover opacity-70"
                          draggable={false}
                        />
                      ) : (
                        <div className="flex h-full w-full items-center justify-center bg-white/[0.03] text-text-muted/50">
                          {p.media === 'video' ? (
                            <VideoIcon className="h-8 w-8" />
                          ) : (
                            <Music className="h-8 w-8" />
                          )}
                        </div>
                      )}
                      <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 bg-black/45">
                        {p.status === 'uploading' ? (
                          <>
                            <Loader2 className="h-5 w-5 animate-spin text-white" />
                            <div className="text-[11px] text-white/90">{t('canvas.assetLibrary.uploading')}</div>
                          </>
                        ) : (
                          <>
                            <div className="text-[11px] text-red-300">{t('canvas.assetLibrary.uploadFailed')}</div>
                            {p.error && (
                              <div className="px-2 text-[10px] text-red-200/80 line-clamp-2 text-center">
                                {p.error}
                              </div>
                            )}
                          </>
                        )}
                      </div>
                      {p.status === 'failed' && accountLibrary && (
                        <Button size="xs" className="absolute bottom-2 left-2" onClick={() => {
                          setPendingUploads(rows => rows.map(row => row.id === p.id ? { ...row, status: 'uploading' } : row));
                          void uploadOne(p);
                        }}>{t('common.retry')}</Button>
                      )}
                      {p.status === 'failed' && (
                        <button
                          type="button"
                          onClick={() => removePending(p.id)}
                          className="absolute right-2 bottom-2 inline-flex h-7 w-7 items-center justify-center rounded-md bg-black/55 text-white transition-colors hover:bg-black/75"
                          title={t('canvas.assetLibrary.remove')}
                        >
                          <X className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </div>
                  ))}

                  {/* Existing items */}
                  {pagedItems.map((entry, idx) => {
                    const key = selectionKey(entry);
                    const pickMode = mode === 'pick';
                    // 批量删除只给本地上传资产显示复选框；主线资产仍保持可查看，不伪装成
                    // 一张“坏掉、点不了”的卡片。
                    const bulkEligible =
                      mode === 'manage' && bulkMode && canManage(entry) && entry.source === 'upload' && !!entry.id;
                    const selected = pickMode
                      ? isSelected(key)
                      : Boolean(bulkEligible && entry.id && bulkIds.includes(entry.id));
                    const blocked = pickMode && !canImportEntry(entry);
                    const disabledPick =
                      pickMode && !selected && (blocked || selectedCountOf(entry.media) >= maxSelectable);
                    const openDetails = () => setPreviewEntry(entry);
                    const activateCard = () => {
                      if (pickMode) {
                        if (!disabledPick) toggleSelect(key, entry);
                        return;
                      }
                      openDetails();
                    };
                    return (
                      <div
                        key={entry.id ? key : `idx-${idx}`}
                        className={`group relative aspect-square ${ASSET_LIBRARY_CARD_CLASS} ${
                          selected
                            ? bulkMode
                              ? 'border-red-400/70 ring-1 ring-red-400/45'
                              : 'border-primary/70 ring-1 ring-primary/45'
                            : ASSET_LIBRARY_CARD_HOVER_CLASS
                        } ${disabledPick ? 'cursor-default' : 'cursor-pointer'}`}
                        onClick={activateCard}
                        title={pickMode ? undefined : t('canvas.assetLibrary.openDetails')}
                      >
                        <AssetLibraryItemMedia entry={entry} />

                        {(pickMode || bulkEligible) && (
                          <button
                            type="button"
                            onClick={(event) => {
                              event.stopPropagation();
                              if (bulkEligible && entry.id) {
                                toggleBulk(entry.id);
                              } else if (pickMode && !disabledPick) {
                                toggleSelect(key, entry);
                              }
                            }}
                            disabled={disabledPick}
                            title={
                              bulkEligible
                                ? t(
                                    selected
                                      ? 'canvas.assetLibrary.deselect'
                                      : 'canvas.assetLibrary.markForDelete',
                                  )
                                : blocked ? undefined
                                : disabledPick
                                  ? t('canvas.assetLibrary.maxSelectable', {
                                      count: maxSelectable,
                                    })
                                  : t(
                                      selected
                                        ? 'canvas.assetLibrary.deselect'
                                        : 'canvas.assetLibrary.select',
                                    )
                            }
                            className={`absolute left-2 top-2 z-10 inline-flex h-5 w-5 items-center justify-center rounded-full border transition-colors ${
                              selected
                                ? bulkMode
                                  ? 'border-red-400 bg-red-500 text-white'
                                  : 'border-primary bg-primary text-primary-foreground'
                                : 'border-white/70 bg-black/35 text-transparent hover:border-white'
                            } ${disabledPick ? 'cursor-not-allowed opacity-40' : ''}`}
                          >
                            <Check className="h-3 w-3" strokeWidth={3} />
                          </button>
                        )}

                        {mode === 'manage' && (
                          <button
                            type="button"
                            onClick={(event) => {
                              event.stopPropagation();
                              openDetails();
                            }}
                            className={`absolute top-2 z-10 inline-flex h-6 w-6 items-center justify-center rounded-md border border-white/15 bg-black/45 text-white/80 transition-colors hover:bg-black/65 hover:text-white ${
                              bulkEligible ? 'right-2' : 'left-2'
                            }`}
                            title={t('canvas.assetLibrary.viewDetails')}
                            aria-label={t('canvas.assetLibrary.viewDetailsAria', {
                              name: entry.name || t('canvas.assetLibrary.assetFallbackName'),
                            })}
                          >
                            <Maximize2 className="h-3.5 w-3.5" />
                          </button>
                        )}

                        {/* Source badge top-right */}
                        {entry.source !== 'upload' && (
                          <span className="pointer-events-none absolute right-2 top-2 rounded bg-black/55 px-1.5 py-0.5 text-[10px] text-white/90">
                            {t(SOURCE_LABEL_KEYS[entry.source])}
                          </span>
                        )}

                        <div className="pointer-events-none absolute inset-x-0 bottom-0 flex items-center gap-2 bg-gradient-to-t from-black/80 to-transparent px-3 py-2 text-xs text-white">
                          <div className="min-w-0 flex-1 truncate" title={entry.name}>
                            {entry.name || t('canvas.assetLibrary.unnamed')}
                          </div>
                          {entry.raw.scope === 'org' && (
                            <span className="max-w-[55%] truncate rounded bg-black/60 px-1.5 py-0.5 text-[10px]">
                              {t('canvas.assetLibrary.shared.org')} · {String(entry.raw.uploader ?? '')}
                            </span>
                          )}
                          {voiceAction(entry)}
                        </div>
                      </div>
                    );
                  })}
                </div>

                {!isLoadingLibrary &&
                  !fetching && !remoteError && pagedTotal === 0 &&
                  visiblePending.length === 0 &&
                  !libraryError && (
                    <div className="absolute inset-x-3 bottom-4 top-0 flex flex-col items-center justify-center gap-3 rounded-md border border-dashed border-border/70 bg-white/[0.015] px-3 text-center sm:inset-x-5">
                      {assetQuery ? <Search className="size-7 text-muted-foreground" /> : (
                        <Images className="size-8 text-muted-foreground" strokeWidth={1.5} />
                      )}
                      <div>
                        <p className="text-sm font-medium text-foreground">
                          {t(
                            assetQuery
                              ? 'canvas.assetLibrary.emptySearchTitle'
                              : !format && activeCategoryKey === ALL_CATEGORY_KEY
                                ? 'canvas.assetLibrary.emptyAllTitle'
                                : 'canvas.assetLibrary.emptyCategoryTitle',
                          )}
                        </p>
                        <p className="mt-1 text-xs text-muted-foreground">
                          {t(
                            assetQuery
                              ? 'canvas.assetLibrary.emptySearchHint'
                              : !format && activeCategoryKey === ALL_CATEGORY_KEY
                                ? scope === 'org' && !projectUploadsOnly ? 'canvas.assetLibrary.shared.uploadOrg' : 'canvas.assetLibrary.emptyAllHint'
                                : 'canvas.assetLibrary.emptyCategoryHint',
                          )}
                        </p>
                      </div>
                      {!accountLibrary && assetQuery && (
                        <Button size="sm" variant="outline" onClick={() => setAssetQuery('')}>
                          {t('canvas.assetLibrary.clearSearch')}
                        </Button>
                      )}
                    </div>
                  )}
              </div>
            </section>
          )}
        </div>

        <div className="flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-border px-5 py-3.5">
          {view === 'assets' && bulkMode ? (
            <>
              <span className="mr-auto text-xs text-text-muted/85">
                {t('canvas.assetLibrary.bulkSelected', { count: bulkIds.length })}
              </span>
              <Button
                size="sm"
                variant="ghost"
                className="px-4 text-text-muted hover:text-text-dark"
                onClick={() => {
                  setBulkMode(false);
                  setBulkIds([]);
                }}
              >
                {t('canvas.assetLibrary.exitBulkDelete')}
              </Button>
              <Button
                size="sm"
                className="bg-red-500 px-4 text-white hover:bg-red-500/90"
                disabled={bulkIds.length === 0 || isBulkDeleting}
                onClick={() => void handleBulkDelete()}
              >
                {isBulkDeleting && (
                  <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                )}
                {t('canvas.assetLibrary.deleteSelected')}
              </Button>
            </>
          ) : (
            <>
              {view === 'assets' && pagedTotal > ASSET_LIBRARY_PAGE_SIZES[0] && (
                <AssetLibraryPagination
                  page={safePage}
                  pageCount={pageCount}
                  pageSize={pageSize}
                  onPageChange={setPage}
                  onPageSizeChange={setPageSize}
                />
              )}
              <Button variant="outline" size="sm" onClick={onClose}>{t('settings.close')}</Button>
              {view === 'assets' && mode === 'pick' && onConfirm && (
                <Button
                  size="sm"
                  disabled={!hasSelection}
                  onClick={handleConfirm}
                >
                  {t('canvas.assetLibrary.confirm')}
                </Button>
              )}
            </>
          )}
        </div>

      {previewEntry && (
        <AssetLibraryPreviewDialog
          entry={previewEntry}
          extraAction={voiceAction(previewEntry)}
          onCategory={accountLibrary && canManage(previewEntry) ? async category => {
            if (!project || !previewEntry.id) return;
            try {
              await updateLibraryAsset(project, previewEntry.id, { category });
              setPreviewEntry({ ...previewEntry, category });
              await refreshLibrary();
            } catch (err) { toast.error(String(err)); }
          } : undefined}
          onRename={(accountLibrary || previewEntry.raw.scope === 'org') && canManage(previewEntry)
            ? () => { setRenameEntry(previewEntry); setPreviewEntry(null); } : undefined}
          onShare={!accountLibrary && catalog?.organization && previewEntry.id && (previewEntry.raw.scope === 'org'
            ? canImportEntry(previewEntry) : previewEntry.raw.can_publish === true) ? async () => {
            if (!project || !previewEntry.id) return;
            const shared = previewEntry.raw.scope === 'org';
            if (!shared && !await confirmDialog({
              title: t('canvas.assetLibrary.shared.publish'),
              description: t('canvas.assetLibrary.shared.notice'),
              confirmText: t('canvas.assetLibrary.shared.publish'),
            })) return;
            try {
              if (shared) await forProject(project, previewEntry);
              else await publishAsset(project, previewEntry.id);
              setPreviewEntry(null);
              setScope(shared ? 'project' : 'org');
              setActiveFolderKey(null);
              setActiveCategoryKey(ALL_CATEGORY_KEY);
              setAssetQuery('');
              await refreshLibrary();
              onSuccess?.();
            } catch (err) { toast.error(String(err)); }
          } : undefined}
          onClose={() => setPreviewEntry(null)}
          onDownload={() => void handleDownloadEntry(previewEntry)}
          onSend={
            onSendItemToCanvas && canImportEntry(previewEntry)
              ? async () => {
                  if (!project) return;
                  try {
                    const target = readUrl();
                    const entry = previewEntry.raw.scope === 'org' || previewEntry.raw.scope === 'personal'
                      ? await forProject(project, previewEntry) : previewEntry;
                    if (target.canvas !== readUrl().canvas || target.project !== readUrl().project) return;
                    onSendItemToCanvas(entry);
                  } catch (err) {
                    toast.error(String(err));
                    return;
                  }
                  setPreviewEntry(null);
                  onClose();
                }
              : undefined
          }
          onDelete={
            canManage(previewEntry) && previewEntry.source === 'upload' && previewEntry.id
              ? () => {
                  const entry = previewEntry;
                  setPreviewEntry(null);
                  void handleDeleteEntry(entry);
                }
              : undefined
          }
        />
      )}

      <AssetLibraryNewFolderDialog
        open={newFolderOpen}
        onClose={() => setNewFolderOpen(false)}
        onSubmit={async (name) => {
          const key = await handleCreateFolder(name);
          setNewFolderOpen(false);
          // 建完直接把左侧范围切到新文件夹，省得用户回头再找。
          setActiveCategoryKey(ALL_CATEGORY_KEY);
          setActiveFolderKey(key);
        }}
      />

      <AssetLibraryNewFolderDialog
        open={!!renameEntry}
        mode="rename"
        maxLength={60}
        initialName={renameEntry?.name}
        title={t('canvas.assetLibrary.rename')}
        fieldLabel={t('canvas.assetLibrary.shared.name')}
        onClose={() => setRenameEntry(null)}
        onSubmit={async name => {
          if (!project || !renameEntry?.id) return;
          await updateLibraryAsset(project, renameEntry.id, { name });
          setRenameEntry(null);
          await refreshLibrary();
        }}
      />
      <AssetLibraryUploadDialog
        destination={accountLibrary ? (scope === 'org' ? 'org' : 'personal') : undefined}
        organization={!restrictUploads && catalog?.organization}
        orgOnly={!restrictUploads && (catalog?.editable === false || scope === 'org')}
        orgFolder={scope === 'org' ? catalog?.folders?.find(f => f.id === activeFolderKey)?.id : undefined}
        open={uploadOpen}
        initialFiles={droppedFiles}
        folders={uploadableFolders}
        defaultFolderKey={activeFolder?.uploadable ? activeFolder.key : null}
        categories={categories}
        allowedMedia={allowedMedia}
        onCreateFolder={handleCreateFolder}
        onSubmit={startUploads}
        onClose={() => { setUploadOpen(false); setDroppedFiles(undefined); }}
      />

      <AssetLibraryNewFolderDialog
        open={Boolean(renameFolder)}
        finalFocus={folderDialogFinalFocus}
        title={t('canvas.assetLibrary.rename')}
        mode="rename"
        initialName={renameFolder?.label ?? ''}
        onClose={() => setRenameFolderKey(null)}
        onSubmit={async (name) => {
          if (!renameFolder || !project) return;
          if (scope === 'org') {
            await orgFolder('PATCH', renameFolder.key, name);
            await refreshLibrary();
          } else await updateFreezoneAssetLibraryFolder(project, renameFolder.key, { name });
          setRenameFolderKey(null);
          await refreshFolders();
        }}
      />

      <AssetLibraryFolderCoverDialog
        open={Boolean(coverFolder)}
        finalFocus={folderDialogFinalFocus}
        folder={coverFolder}
        onClose={() => setCoverFolderKey(null)}
        onSubmit={async (cover) => {
          if (!coverFolder || !project) return;
          await updateFreezoneAssetLibraryFolder(project, coverFolder.key, {
            cover,
          });
          setCoverFolderKey(null);
          await refreshFolders();
        }}
      />
      </DialogContent>
    </Dialog>
  );
}

/** 左侧文件夹导航项：位置入口、数量与文件夹操作保持在同一行。 */
function FolderCard({
  folder,
  extraCount,
  active,
  menuOpen,
  onToggleMenu,
  onOpen,
  onSend,
  onEditCover,
  onRename,
  onDelete,
}: {
  folder: AssetFolder;
  extraCount: number;
  active: boolean;
  menuOpen: boolean;
  onToggleMenu: (trigger?: HTMLButtonElement) => void;
  onOpen: () => void;
  /** 不传表示当前场景没有画布可发（如节点里打开的选素材弹窗）。 */
  onSend?: () => void;
  onEditCover?: () => void;
  onRename: () => void;
  onDelete: () => void;
}) {
  const { t } = useTranslation();
  const cover = folderCoverUrl(folder);
  const created = formatFolderDate(folder.createdAt);
  return (
    <div className="group relative">
      <button
        type="button"
        onClick={onOpen}
        aria-label={t('canvas.assetLibrary.folderAria', { label: folder.label })}
        aria-pressed={active}
        title={folder.label}
        className={`${navigationClass} w-full py-1.5 sm:group-hover:pr-14 sm:group-focus-within:pr-14`}
      >
        <span className="flex size-4 shrink-0 items-center justify-center overflow-hidden rounded-sm">
          {cover ? (
            <img
              src={withMediaVariant(resolveImageDisplayUrl(cover), 'thumb')}
              alt=""
              className="h-full w-full object-cover"
              draggable={false}
            />
          ) : (
            <Folder className="h-4 w-4" />
          )}
        </span>
        <span className="min-w-0 flex-1 max-sm:hidden">
          <span
            className="block truncate text-sm font-medium"
            title={folder.label}
          >
            {folder.label}
          </span>
          {created && (
            <span className="mt-0.5 block text-xs font-normal opacity-60">
              {created}
            </span>
          )}
        </span>
        <span className="text-xs font-normal tabular-nums opacity-60 group-focus-within:hidden group-hover:hidden max-sm:hidden">
          {folder.items.length + extraCount}
        </span>
      </button>

      <div className="absolute right-1 top-1/2 flex -translate-y-1/2 items-center">
        {onSend && folder.items.length > 0 && (
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation();
              onSend();
            }}
            aria-label={t('canvas.assetLibrary.sendToCanvas')}
            title={t('canvas.assetLibrary.sendToCanvas')}
            className="inline-flex h-7 w-7 items-center justify-center rounded-sm text-muted-foreground opacity-0 transition-[opacity,background-color,color] hover:bg-accent hover:text-foreground focus-visible:opacity-100 group-hover:opacity-100"
          >
            <Send className="h-3.5 w-3.5" />
          </button>
        )}
        {!folder.system && (
          <div className="relative">
            <button
              type="button"
              onClick={(event) => {
                event.stopPropagation();
                onToggleMenu(event.currentTarget);
              }}
              aria-label={t('canvas.assetLibrary.folderMoreAria', { label: folder.label })}
              className="inline-flex h-7 w-7 items-center justify-center rounded-sm text-muted-foreground opacity-0 transition-[opacity,background-color,color] hover:bg-accent hover:text-foreground focus-visible:opacity-100 group-hover:opacity-100"
            >
              <MoreHorizontal className="h-3.5 w-3.5" />
            </button>
            {menuOpen && (
              <>
                <div className="fixed inset-0 z-10" onClick={() => onToggleMenu()} />
                <div className="absolute right-0 top-8 z-20 w-28 overflow-hidden rounded-sm border border-border bg-popover py-1 text-popover-foreground shadow-[0_12px_28px_rgba(0,0,0,0.45)]">
                  {onEditCover && <button
                    type="button"
                    onClick={onEditCover}
                    className="block w-full px-3 py-1.5 text-left text-xs transition-colors hover:bg-accent"
                  >
                    {t('canvas.assetLibrary.changeCover')}
                  </button>}
                  <button
                    type="button"
                    onClick={onRename}
                    className="block w-full px-3 py-1.5 text-left text-xs transition-colors hover:bg-accent"
                  >
                    {t('canvas.assetLibrary.rename')}
                  </button>
                  <button
                    type="button"
                    onClick={onDelete}
                    className="block w-full px-3 py-1.5 text-left text-xs text-destructive transition-colors hover:bg-accent"
                  >
                    {t('canvas.assetLibrary.delete')}
                  </button>
                </div>
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

/**
 * 底部分页。页码窗口最多 7 格、两端省略，够用又不会把 footer 撑开。
 *
 * 每页条数的下拉往上开：它贴着弹窗底边，往下开会被 overflow-hidden 裁掉。
 */
function AssetLibraryPagination({
  page,
  pageCount,
  pageSize,
  onPageChange,
  onPageSizeChange,
}: {
  page: number;
  pageCount: number;
  pageSize: number;
  onPageChange: (page: number) => void;
  onPageSizeChange: (size: number) => void;
}) {
  const { t } = useTranslation();
  const [sizeMenuOpen, setSizeMenuOpen] = useState(false);
  const stepClass =
    'inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-text-muted/85 transition-colors hover:bg-white/[0.08] hover:text-text-dark disabled:cursor-not-allowed disabled:opacity-35 disabled:hover:bg-transparent';

  return (
    <div className="mr-auto flex items-center gap-1.5">
      <button
        type="button"
        aria-label={t('canvas.assetLibrary.prevPage')}
        disabled={page <= 1}
        onClick={() => onPageChange(page - 1)}
        className={stepClass}
      >
        <ChevronLeft className="h-4 w-4" />
      </button>
      {pageWindow(page, pageCount).map((slot, idx) =>
        slot === '...' ? (
          <span
            key={`gap-${idx}`}
            className="px-1 text-xs text-text-muted/60"
            aria-hidden
          >
            …
          </span>
        ) : (
          <button
            key={slot}
            type="button"
            aria-label={t('canvas.assetLibrary.pageAria', { page: slot })}
            aria-current={slot === page ? 'page' : undefined}
            onClick={() => onPageChange(slot)}
            className={`inline-flex h-7 min-w-7 items-center justify-center rounded-[6px] px-1.5 text-xs transition-colors ${
              slot === page
                ? 'bg-white/[0.12] text-text-dark'
                : 'text-text-muted/85 hover:bg-white/[0.08] hover:text-text-dark'
            }`}
          >
            {slot}
          </button>
        ),
      )}
      <button
        type="button"
        aria-label={t('canvas.assetLibrary.nextPage')}
        disabled={page >= pageCount}
        onClick={() => onPageChange(page + 1)}
        className={stepClass}
      >
        <ChevronRight className="h-4 w-4" />
      </button>

      <div className="relative ml-1">
        <button
          type="button"
          aria-label={t('canvas.assetLibrary.pageSize')}
          onClick={() => setSizeMenuOpen((prev) => !prev)}
          className="inline-flex h-7 items-center gap-1.5 rounded-[6px] border border-white/[0.10] bg-white/[0.04] px-2.5 text-xs text-text-muted/85 transition-colors hover:border-white/[0.20] hover:text-text-dark"
        >
          {t('canvas.assetLibrary.perPage', { size: pageSize })}
          <ChevronsUpDown className="h-3 w-3 opacity-60" />
        </button>
        {sizeMenuOpen && (
          <>
            <div
              className="fixed inset-0 z-10"
              onClick={() => setSizeMenuOpen(false)}
            />
            <div className="absolute bottom-9 right-0 z-20 w-[92px] overflow-hidden rounded-[6px] border border-white/[0.12] bg-[#232429] py-1 shadow-[0_12px_28px_rgba(0,0,0,0.45)]">
              {ASSET_LIBRARY_PAGE_SIZES.map((size) => (
                <button
                  key={size}
                  type="button"
                  onClick={() => {
                    setSizeMenuOpen(false);
                    onPageSizeChange(size);
                  }}
                  className={`block w-full px-3 py-1.5 text-left text-xs transition-colors hover:bg-white/[0.08] ${
                    size === pageSize ? 'text-text-dark' : 'text-text-muted/85'
                  }`}
                >
                  {t('canvas.assetLibrary.perPage', { size })}
                </button>
              ))}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

/** 页码窗口：总页数 ≤7 全列，否则首尾常驻、当前页两侧各留一格，中间省略。 */
function pageWindow(page: number, pageCount: number): Array<number | '...'> {
  if (pageCount <= 7) {
    return Array.from({ length: pageCount }, (_, i) => i + 1);
  }
  const slots: Array<number | '...'> = [1];
  const start = Math.max(2, Math.min(page - 1, pageCount - 4));
  const end = Math.min(pageCount - 1, Math.max(page + 1, 5));
  if (start > 2) slots.push('...');
  for (let p = start; p <= end; p += 1) slots.push(p);
  if (end < pageCount - 1) slots.push('...');
  slots.push(pageCount);
  return slots;
}

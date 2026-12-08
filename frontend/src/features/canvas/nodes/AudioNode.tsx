// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useState,
} from 'react';
import {
  Handle,
  Position,
  useUpdateNodeInternals,
  type NodeProps,
} from '@xyflow/react';
import { AlertTriangle, Music2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';

import {
  CANVAS_NODE_TYPES,
  hasInlineMediaReplaceButton,
  type AudioNodeData,
  type AudioVoiceRef,
} from '@/features/canvas/domain/canvasNodes';
import { resolveImageDisplayUrl } from '@/features/canvas/application/imageData';
import { useExternalFileHandoff } from '@/features/canvas/hooks/useExternalFileHandoff';
import { localizeNodeDisplayName } from '@/features/canvas/domain/nodeDisplay';
import {
  NodeHeader,
  NODE_HEADER_FLOATING_POSITION_CLASS,
} from '@/features/canvas/ui/NodeHeader';
import { AddNodeToChatButton } from '@/features/canvas/ui/AddNodeToChatButton';
import { NodeResizeHandle } from '@/features/canvas/ui/NodeResizeHandle';
import { NodeGenerationOverlay } from '@/features/canvas/ui/NodeGenerationOverlay';
import { AudioWaveformPlayer } from '@/features/canvas/ui/AudioWaveformPlayer';
import { NodeMediaReplaceButton } from '@/features/canvas/ui/NodeMediaReplaceButton';
import {
  useAssetCommitDragById,
} from '@/features/canvas/ui/useAssetCommitDrag';
import { setNodeMediaActive } from '@/features/canvas/application/canvasLod';
import { useNodeGenerationTaskState } from '@/features/canvas/application/useNodeGenerationTaskState';
import { CANVAS_NODE_PANEL_SURFACE_CLASS, canvasNodeFrameClass } from '@/features/canvas/ui/nodeFrameStyles';
import { useCanvasStore, useIsBoxSelecting } from '@/stores/canvasStore';
import { AudioOperationsPanel } from '@/features/canvas/nodes/AudioOperationsPanel';
import { useAudioGeneration } from '@/features/canvas/nodes/useAudioGeneration';
import { createInFlightRequestCache } from '@/features/canvas/nodes/inFlightRequestCache';
import { awaitTranslatedText } from '@/features/canvas/application/translateText';
import { buildAudioTranslateRequest, audioTranslateResultPatch } from '@/features/canvas/application/generationRequests/audioTranslateRequest';
import { workflowProductOperation } from '@/features/canvas/application/workflowExecutionActivity';
import {
  publishNodeActionAccepted,
  publishNodeActionError,
  publishNodeActionSuccess,
  subscribeNodeAction,
} from '@/features/canvas/application/nodeActionResult';
import { RegenerateButton } from '@/features/canvas/ui/RegenerateButton';
import {
  hasMainlineContexts,
  NodeContextBadges,
} from '@/features/freezone/context/NodeContextBadges';
import { fetchFreezoneAudioReferences, uploadFreezoneImage, sendGenerationWireRequest, type FreezoneJobRef } from '@/api/ops';
import { readUrl } from '@/lib/url-params';
import { VoiceSelectionModal } from './VoiceSelectionModal';
import { audioGenerationActionResult, audioGenerationHookError, audioGenerationOutcomePatch } from '@/features/canvas/application/generationRequests/audioGenerationResult';

type AudioNodeProps = NodeProps & {
  id: string;
  data: AudioNodeData;
  selected?: boolean;
};

const DEFAULT_WIDTH = 480;
const DEFAULT_HEIGHT = 210;
const MIN_WIDTH = 360;
const MIN_HEIGHT = 190;
const MAX_WIDTH = 900;
const MAX_HEIGHT = 360;

// 仅允许音频文件。`accept="audio/*"` 只是选择器提示，用户选「所有文件」或拖拽
// 仍能塞进 mp4 等非音频；这里按 mime + 扩展名硬校验（mp4 等视频被拒，m4a 等
// 仍放行——含 mime 为空/异常的音频用扩展名兜底）。
const AUDIO_UPLOAD_EXTENSIONS = new Set([
  'mp3', 'wav', 'm4a', 'aac', 'ogg', 'oga', 'opus', 'flac', 'weba', 'wma',
  'aiff', 'aif', 'caf', 'amr',
]);

function isAudioFile(file: File): boolean {
  if (file.type.startsWith('audio/')) return true;
  const ext = file.name.split('.').pop()?.toLowerCase() ?? '';
  return AUDIO_UPLOAD_EXTENSIONS.has(ext);
}

// 只合并同时发生的请求；settled 后立即失效，避免空结果在上传声线后仍被复用。
const getCachedAudioReferences = createInFlightRequestCache(
  fetchFreezoneAudioReferences,
);

export const AudioNode = memo(({ id, data, selected, width, height }: AudioNodeProps) => {
  const { t } = useTranslation();
  const updateNodeInternals = useUpdateNodeInternals();
  const isBoxSelecting = useIsBoxSelecting();
  const updateNodeData = useCanvasStore((state) => state.updateNodeData);
  const { isGenerating, task } = useNodeGenerationTaskState(data);
  const [voicePickerOpen, setVoicePickerOpen] = useState(false);
  // 面板「声线生成」页签进行中时，卡片同样显示进度（声线任务不写节点数据）。
  const [voiceDesignStartedAt, setVoiceDesignStartedAt] = useState<number | null>(null);
  const handleVoiceDesignGenerating = useCallback((generating: boolean) => {
    setVoiceDesignStartedAt((prev) => (generating ? prev ?? Date.now() : null));
  }, []);
  const [voicePickerInitialTab, setVoicePickerInitialTab] = useState<'library' | 'mine'>('library');
  // 重试用与面板提交同一套生成逻辑（hook）。
  const { generate } = useAudioGeneration(id, data);
  useEffect(() => {
    return subscribeNodeAction(({ nodeId, action, parameters, requestId }) => {
      if (nodeId !== id) return;
      if (action === 'generate_audio') {
        publishNodeActionAccepted(requestId, id, action);
        void generate()
          .then((output) => {
            const latest = useCanvasStore.getState().nodes.find((node) => node.id === id);
            const result = audioGenerationActionResult({ hookOutput: output,
              latestNodeData: latest?.type === CANVAS_NODE_TYPES.audio ? latest.data : undefined });
            if (result.status === 'success') publishNodeActionSuccess(requestId, id, action, result.output);
          })
          .catch((error) => {
            const hookError = audioGenerationHookError(error);
            for (const patch of audioGenerationOutcomePatch({
              outcome: { kind: 'failed', ...hookError }, translate: t,
            }).patches.slice(1)) updateNodeData(id, patch);
            const result = audioGenerationActionResult({ hookError, latestNodeData: undefined });
            if (result.status === 'success') publishNodeActionSuccess(requestId, id, action, result.output);
            else publishNodeActionError(requestId, id, action, result.error);
          });
        return;
      }
      if (action === 'translate_text') {
        publishNodeActionAccepted(requestId, id, action);
        void (async () => {
          const project = readUrl().project;
          const decision = buildAudioTranslateRequest({
            nodes: useCanvasStore.getState().nodes,
            nodeId: id,
            projectId: project,
            canvasId: readUrl().canvas ?? 'default',
            productOperation: workflowProductOperation(id) ?? null,
          });
          if (!decision.ok) throw new Error(decision.message);
          const ref = await sendGenerationWireRequest<FreezoneJobRef>(decision.request);
          const translated = await awaitTranslatedText(project ?? '', ref);
          updateNodeData(id, audioTranslateResultPatch(translated));
          publishNodeActionSuccess(requestId, id, action, { text: translated });
        })().catch((error) => publishNodeActionError(requestId, id, action, error));
        return;
      }
      if (action === 'open_voice_picker') {
        publishNodeActionAccepted(requestId, id, action);
        setVoicePickerInitialTab(parameters?.initialTab === 'mine' ? 'mine' : 'library');
        setVoicePickerOpen(true);
        publishNodeActionSuccess(requestId, id, action, { openedUiAction: true });
      }
    });
  }, [generate, id, t, updateNodeData]);


  // 任务流(SSE)回报失败时把错误持久化进节点数据 + 清 isGenerating——覆盖刷新后、
  // 节点未选中、handleSubmit promise 已随旧页面销毁等 catch 没跑到的情况。
  useEffect(() => {
    if (task && task.status === 'failed' && task.error) {
      if (data.generationError !== task.error || data.isGenerating) {
        updateNodeData(id, {
          generationError: task.error,
          isGenerating: false,
        });
      }
    }
  }, [task, data.generationError, data.isGenerating, id, updateNodeData]);

  const generationError =
    typeof data.generationError === 'string' ? data.generationError.trim() : '';
  // 仅在「未生成 + 无音频 + 有错误」时作为失败态展示，避免遮住成功结果。
  const hasGenerationError =
    !isGenerating && !data.audioUrl && generationError.length > 0;

  const resolvedTitle = useMemo(
    () => localizeNodeDisplayName(CANVAS_NODE_TYPES.audio, data, t),
    [data, t],
  );
  const resolvedWidth = Math.max(MIN_WIDTH, Math.round(width ?? DEFAULT_WIDTH));
  const resolvedHeight = Math.max(MIN_HEIGHT, Math.round(height ?? DEFAULT_HEIGHT));

  const audioSource = useMemo(() => {
    if (!data.audioUrl) return null;
    return resolveImageDisplayUrl(data.audioUrl);
  }, [data.audioUrl]);
  const hasMainlineContext = hasMainlineContexts(
    (data as { mainline_context?: unknown }).mainline_context,
  );
  const currentVoiceRef: AudioVoiceRef = data.voiceRef ?? { scope: 'project_narrator' };
  const speechMode = data.speechMode ?? 'clone';

  // 卡片内那颗替换按钮同时兼「按住拖到左侧素材库」（原 AssetCommitHandle 的手势）。
  const { canCommit: canCommitAsset, startDrag: startAssetCommitDrag } =
    useAssetCommitDragById(id);

  // 上传一份本地音频到后端 freezone — 复用通用 upload 端点（后端不区分 mime）。
  // 上传成功后落 audioUrl/sourceFileName 进 store，AudioOperationsPanel 那边
  // 也会自动 pick 到这份音频做后续处理。
  const processFile = useCallback(
    async (file: File) => {
      if (!isAudioFile(file)) {
        toast.error(t('node.audio.uploadTypeError'));
        return;
      }
      const projectId = readUrl().project;
      if (!projectId) {
        console.error('[audio-node] no project in URL — cannot upload');
        return;
      }
      updateNodeData(id, { isUploading: true });
      try {
        const uploaded = await uploadFreezoneImage(projectId, file, file.name);
        updateNodeData(id, {
          audioUrl: uploaded.url,
          sourceFileName: file.name,
          // 重置 duration —— 让 <audio onLoadedMetadata> 在新文件加载时重新写入。
          durationMs: null,
          isUploading: false,
        });
      } catch (error) {
        console.error('[audio-node] upload failed', error);
        updateNodeData(id, { isUploading: false });
      }
    },
    [id, t, updateNodeData],
  );

  // 「上传资源」菜单上传音频时，UploadNode 会先把自己转成音频节点，再把 File 投递
  // 过来。File 本体走 pendingExternalFiles 暂存、挂载时补投 —— 低缩放档下本节点先
  // 以 LOD shell 挂载，只订阅事件会漏掉投递（见 useExternalFileHandoff）。
  const consumeExternalFile = useCallback(
    (file: File) => {
      // 类型校验统一交给 processFile（含非音频拒绝 + toast 提示）。
      void processFile(file);
    },
    [processFile],
  );
  useExternalFileHandoff('audio-node/external-file', id, consumeExternalFile);

  useEffect(() => {
    updateNodeInternals(id);
  }, [id, resolvedHeight, resolvedWidth, updateNodeInternals]);

  // 节点挂载后若没有显式音色，则拉一次音色库 references 并落到第一条。
  // 放在 AudioNode 而非 AudioOperationsPanel 里，是因为 panel 只在
  // `selected && !audioUrl` 才挂载——新建后若没立刻被点中，panel 不会渲染，
  // 初始化 effect 永远跑不到。AudioNode 一进画布就 mount，能稳定触发。
  //
  // "没有显式音色" = voiceRef 缺失 *或* 仍是历史工厂兜底（纯
  // `{ scope: 'project_narrator' }`，无 characterName/identityId/slot/voiceId），
  // 兼容 2026-05-19 之前持久化的旧节点。
  //
  // 不要在外面拿 useRef 守"只跑一次"——StrictMode 下第一遍 effect 起 fetch、
  // cleanup 把 cancelled 翻 true，第二遍 effect 见 ref 已置位直接 bail，第一遍
  // 闭包等回来又被 cancelled 挡住，结果谁都写不进 store。请求级去重交给
  // `getCachedAudioReferences` 的 promise cache。
  useEffect(() => {
    if (data.audioKind === 'music' || speechMode !== 'clone') return;
    const v = data.voiceRef;
    const isFactoryFallback =
      v != null &&
      v.scope === 'project_narrator' &&
      !v.characterName &&
      !v.identityId &&
      !v.slot &&
      !v.voiceId;
    if (v != null && !isFactoryFallback) return;
    const project = readUrl().project;
    if (!project) return;
    let cancelled = false;
    void (async () => {
      try {
        const res = await getCachedAudioReferences(project);
        if (cancelled) return;
        const first = (res.available ?? [])[0];
        if (!first) {
          updateNodeData(id, {
            voiceAvailable: false,
            voiceLabel: t('node.audioNode.noVoiceConfigured'),
          });
          return;
        }
        const fresh = useCanvasStore.getState().nodes.find((n) => n.id === id);
        if (!fresh) return;
        const freshData = fresh.data as AudioNodeData;
        const cur = freshData.voiceRef;
        const curIsFactory =
          cur != null &&
          cur.scope === 'project_narrator' &&
          !cur.characterName &&
          !cur.identityId &&
          !cur.slot &&
          !cur.voiceId;
        if (cur != null && !curIsFactory) return;
        const ref: AudioVoiceRef = {
          scope: first.scope,
          characterName: first.character_name ?? undefined,
          identityId: first.identity_id ?? undefined,
          slot: first.slot ?? undefined,
          voiceId: first.voice_id ?? undefined,
        };
        const nextLabel = first.label ?? '';
        const nextLanguage = first.language ?? '';
        // 若算出来的默认音色跟当前已经一致就跳过：当首条 reference 本身就是裸
        // project_narrator（与"工厂兜底"同形）时，写入会再次触发本 effect，而两道
        // 守卫都把这种形状当成"仍需初始化"，于是每次渲染都写一个新对象 →
        // 无限重渲染把浏览器卡死。这道相等性判断是断开死循环的关键。
        if (
          cur != null &&
          cur.scope === ref.scope &&
          cur.characterName === ref.characterName &&
          cur.identityId === ref.identityId &&
          cur.slot === ref.slot &&
          cur.voiceId === ref.voiceId &&
          freshData.voiceLabel === nextLabel &&
          freshData.voiceLanguage === nextLanguage
        ) {
          return;
        }
        updateNodeData(id, {
          voiceRef: ref,
          voiceAvailable: true,
          voiceLabel: nextLabel,
          voiceLanguage: nextLanguage,
        });
      } catch (err) {
        console.warn('[audio-node] init default voice failed', err);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [data.audioKind, data.voiceRef, id, speechMode, updateNodeData]);
  const cardToneClass = canvasNodeFrameClass({
    selected,
    mainline: hasMainlineContext,
  });

  return (
    <div
      className="group relative h-full w-full overflow-visible"
      style={{ width: resolvedWidth, height: resolvedHeight }}
    >
      <Handle
        type="target"
        position={Position.Left}
        id="target"
        className="!h-2 !w-2 !border-0 !bg-[rgb(148,163,184)]"
      />
      <Handle
        type="source"
        position={Position.Right}
        id="source"
        className="!h-2 !w-2 !border-0 !bg-[rgb(148,163,184)]"
      />

      <NodeHeader
        className={NODE_HEADER_FLOATING_POSITION_CLASS}
        icon={<Music2 className="h-4 w-4" />}
        titleText={resolvedTitle}
        editable
        onTitleChange={(nextTitle) => updateNodeData(id, { displayName: nextTitle })}
      />
      <AddNodeToChatButton nodeId={id} />
      <NodeContextBadges
        contexts={(data as { mainline_context?: unknown }).mainline_context}
      />

      <NodeResizeHandle
        minWidth={MIN_WIDTH}
        minHeight={MIN_HEIGHT}
        maxWidth={MAX_WIDTH}
        maxHeight={MAX_HEIGHT}
      />

      {/* 音频节点不再作为上传入口（空状态/替换均移除）：上传音频请通过「上传节点」
          或把音频文件拖入画布；外部投递仍走 canvasEventBus 'audio-node/external-file'。
          唯一例外是 allowLocalReplace（逐帧拉片产出的 BGM 参考）—— 那是一条参考
          素材，用户换成自己的曲子是正常用法，见下方右上角的替换按钮。 */}

      <div
        className={`relative flex h-full w-full items-center justify-center ${audioSource ? 'overflow-hidden' : 'overflow-visible'} rounded-[var(--node-radius)] border ${CANVAS_NODE_PANEL_SURFACE_CLASS} transition-colors ${cardToneClass}`}
      >
        {isGenerating || voiceDesignStartedAt !== null ? (
          <NodeGenerationOverlay
            startedAt={isGenerating ? data.generationStartedAt ?? null : voiceDesignStartedAt}
            hasBackground={false}
          />
        ) : audioSource ? (
          <AudioWaveformPlayer
            src={audioSource}
            durationMs={data.durationMs}
            onLoadedDuration={(ms) => {
              if (data.durationMs !== ms) {
                updateNodeData(id, { durationMs: ms });
              }
            }}
            onPlayingChange={(playing) => setNodeMediaActive(id, playing)}
          />
        ) : hasGenerationError ? (
          // 失败态：与 ImageGenNode/VideoNode 一致（headline + 可滚动错误文本 + 共用重试按钮）。
          <div className="nodrag flex flex-col items-center px-5 text-center">
            <div className="inline-flex items-center gap-1.5 text-[12px] font-semibold text-red-200">
              <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-red-300/90" />
              <span>{t('node.audioNode.generateFailed')}</span>
            </div>
            <div
              className="mt-1 max-h-12 max-w-full overflow-y-auto break-words text-[11px] leading-4 text-red-100/76 [overflow-wrap:anywhere]"
              title={generationError}
            >
              {generationError}
            </div>
            <div className="mt-2 flex justify-center">
              <RegenerateButton
                onClick={() => void generate()}
                busy={isGenerating}
                label={t('common.retry')}
              />
            </div>
          </div>
        ) : (
          <div className="flex flex-col items-center gap-2 text-text-muted/70">
            <Music2 className="h-7 w-7 opacity-60" />
            <span className="text-[12px]">{t('node.audioNode.empty')}</span>
          </div>
        )}

        {/* 卡片内右上角的「替换」入口：点击换本地文件，按住拖则丢进左侧素材库。
            只给 allowLocalReplace 的卡片（逐帧拉片产出的 BGM 参考）—— 其余音频节点
            本来就不是上传入口（见上），替换手势走浮在节点外侧的 AssetCommitHandle，
            见 SelectedNodeOverlay。 */}
        {canCommitAsset &&
          !isGenerating &&
          hasInlineMediaReplaceButton(data) && (
            <NodeMediaReplaceButton
              accept="audio/*"
              busy={Boolean(data.isUploading)}
              title={t('node.audio.replaceAudioTitle')}
              onPick={processFile}
              onCommitDragStart={startAssetCommitDrag}
            />
          )}
      </div>

      {/* 节点一旦有音频内容（手动上传 or TTS 合成），就不再展示底部操作区 ——
          这条规则覆盖手动上传 / TTS 合成完成两种情况。
          想要重新合成只能先清掉音频（暂时通过删节点重建）。 */}
      {/* 声线生成进行中时取消选中也保留面板（隐藏），让它继续轮询任务、卡片继续显示进度。 */}
      {!data.audioUrl && (voiceDesignStartedAt !== null || (selected && !isBoxSelecting)) && (
        <div className={selected && !isBoxSelecting ? 'contents' : 'hidden'}>
          <AudioOperationsPanel
            nodeId={id}
            data={data}
            onVoiceDesignGeneratingChange={handleVoiceDesignGenerating}
          />
        </div>
      )}
      {data.audioKind !== 'music' && (
        <VoiceSelectionModal
          open={voicePickerOpen}
          onClose={() => setVoicePickerOpen(false)}
          currentRef={currentVoiceRef}
          initialTab={voicePickerInitialTab}
          draftScope={id}
          onPick={({ ref, label, language }) => {
            updateNodeData(id, {
              speechMode: 'clone',
              voiceRef: ref,
              voiceAvailable: true,
              voiceLabel: label,
              voiceLanguage: language ?? '',
              generationError: null,
            });
            setVoicePickerOpen(false);
          }}
        />
      )}
    </div>
  );
});

AudioNode.displayName = 'AudioNode';

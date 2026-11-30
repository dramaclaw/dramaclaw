// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { usesLegacySpeechVoice } from './audioVoicePolicy';
import { useTranslation } from 'react-i18next';
import {
  ArrowLeft,
  ArrowUp,
  AudioLines,
  ChevronDown,
  CircleHelp,
  Languages,
  Library,
  Loader2,
  Mic,
  Settings2,
  Upload,
} from 'lucide-react';

import { type AudioNodeData } from '@/features/canvas/domain/canvasNodes';
import { useCanvasStore } from '@/stores/canvasStore';
import { useUpstreamContents } from '@/features/canvas/application/useUpstreamGraph';
import { ReferenceTextChip } from '@/features/canvas/nodes/shared/ReferenceTextChip';
import { useDetachUpstream } from '@/features/canvas/hooks/useDetachUpstream';
import {
  fetchFreezoneTextTranslateResult,
  fetchAudioCloneModels,
  submitFreezoneTextTranslate,
} from '@/api/ops';
import { awaitTaskCompletion, isTaskPollTimeoutError } from '@/api/tasks';
import { notifyTaskStillRunning } from '@/features/canvas/application/errorDialog';
import { deriveAudioText, useAudioGeneration } from '@/features/canvas/nodes/useAudioGeneration';
import { readUrl } from '@/lib/url-params';
import { PanelExpandButton } from '@/features/canvas/ui/PanelExpandButton';
import { OperationPanelShell } from '@/features/canvas/ui/OperationPanelShell';
import { ProviderModelPicker } from '@/features/canvas/ui/ProviderModelPicker';
import { CANVAS_NODE_OPS_PANEL_CLASS } from '@/features/canvas/ui/nodeFrameStyles';
import {
  NODE_CREDIT_PILL_FLAT_CLASS,
  NODE_GENERATE_BUTTON_BASE_CLASS,
  NODE_GENERATE_BUTTON_DISABLED_CLASS,
  NODE_GENERATE_BUTTON_ENABLED_CLASS,
  NODE_INLINE_ICON_BUTTON_ACTIVE_CLASS,
  NODE_INLINE_ICON_BUTTON_CLASS,
} from '@/features/canvas/ui/nodeControlStyles';
import { CreditCostPill } from '@/components/credits/credit-visual';
import { UiSelect } from '@/components/ui';
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip';
import { useGenerationCreditCost } from '@/lib/queries/generation-credit-cost';
import { BillingRuleNotConfiguredError } from '@/lib/api-errors';
import { VoiceSelectionModal, type VoicePickResult } from './VoiceSelectionModal';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/shadcn/dropdown-menu';
import { saveGeneratedFreezoneAudioVoice } from '@/api/ops';
import { VoiceDesignDialog } from '@/components/assets/voice-design-dialog';
import { toast } from 'sonner';
import { requiresCustomVoiceSelection } from './audioVoicePolicy';

const PANEL_GAP_PX = 12;
const PANEL_OVERHANG_PX = 60;
// 「放大」后用居中弹窗展示，弹窗宽度（高度随内容，文本框更高见下方 textarea）。
const PANEL_EXPANDED_WIDTH_PX = 760;
const AUDIO_INPUT_LABEL_CLASS = 'text-[12px] font-medium text-text-muted/90';
const AUDIO_INPUT_FIELD_CLASS =
  'nodrag nowheel w-full rounded-[10px] border border-white/[0.08] bg-transparent px-3 text-[13px] text-text-dark outline-none transition-colors placeholder:text-text-muted/70 hover:border-white/[0.12] focus:border-white/20';

// music 模式时长默认 30s（对齐后端 music_length_ms 默认 30000）。
export const DEFAULT_MUSIC_LENGTH_MS = 30000;
const AUDIO_SPEECH_FEATURE_KEY = 'freezone.audio_speech';
const AUDIO_MUSIC_FEATURE_KEY = 'freezone.audio_music';
// 音乐时长下拉样式：暗色画布风格 + min-width 兜底,避免画布缩放/窄触发器时
// 菜单按触发器屏幕宽渲染导致选项被 truncate 成「1…」。
const MUSIC_LENGTH_SELECT_CLASS =
  '!h-8 !w-[116px] !rounded-[8px] !border-white/[0.1] !bg-white/[0.04] !px-3 !text-[13px] !text-text-dark hover:!border-white/20';
const MUSIC_LENGTH_SELECT_MENU_CLASS =
  '!z-[260] !min-w-[140px] !border-white/10 !bg-[#202024] !text-text-dark shadow-[0_14px_34px_rgba(0,0,0,0.5)]';
// 音乐时长预设（毫秒）。后端范围 3000–600000，这里给常用档位。
export const MUSIC_LENGTH_PRESETS: ReadonlyArray<{ ms: number; label: string; labelKey: string }> = [
  { ms: 30000, label: '30秒', labelKey: 'node.audioPanel.musicLength.30s' },
  { ms: 60000, label: '1分钟', labelKey: 'node.audioPanel.musicLength.1m' },
  { ms: 120000, label: '2分钟', labelKey: 'node.audioPanel.musicLength.2m' },
  { ms: 180000, label: '3分钟', labelKey: 'node.audioPanel.musicLength.3m' },
  { ms: 240000, label: '4分钟', labelKey: 'node.audioPanel.musicLength.4m' },
  { ms: 300000, label: '5分钟', labelKey: 'node.audioPanel.musicLength.5m' },
  { ms: 600000, label: '10分钟', labelKey: 'node.audioPanel.musicLength.10m' },
];

export function musicBillingSecondsFromMs(ms: number): number {
  return Math.max(Math.ceil(Math.max(ms, 0) / 1000), 1);
}

function countBillableTextChars(text: string): number {
  return Array.from(text.replace(/[\s\u3000]+/gu, '')).length;
}

export function useCanvasAudioQuote(data: AudioNodeData, effectivePrompt: string, isMusic: boolean) {
  const isClone = !isMusic && !(usesLegacySpeechVoice(data) && data.speechMode === 'preset');
  const projectId = readUrl().project ?? '';
  const catalog = useQuery({
    queryKey: ['freezone-audio-models', projectId],
    queryFn: () => fetchAudioCloneModels(projectId),
    enabled: !!projectId && isClone,
    retry: false,
  });
  const { refetch } = catalog;
  useEffect(() => {
    if (!projectId || !isClone) return;
    const refresh = () => { void refetch(); };
    window.addEventListener('media-model-catalog-updated', refresh);
    return () => window.removeEventListener('media-model-catalog-updated', refresh);
  }, [isClone, projectId, refetch]);
  const choice = data.cloneModelId
    ? catalog.data?.find(option => option.id === data.cloneModelId)
    : catalog.data?.[0];
  const speechBillableChars = countBillableTextChars(effectivePrompt);
  const musicLengthMs =
    typeof data.musicLengthMs === 'number' ? data.musicLengthMs : DEFAULT_MUSIC_LENGTH_MS;
  const musicBillingSeconds = musicBillingSecondsFromMs(musicLengthMs);
  const audioCost = useGenerationCreditCost(
    'feature',
    isMusic ? AUDIO_MUSIC_FEATURE_KEY
      : isClone && (!choice || choice.requiresVoiceId) ? null : AUDIO_SPEECH_FEATURE_KEY,
    {
      surface: 'canvas',
      quantity: isMusic ? undefined : speechBillableChars,
      params: isMusic
        ? {
            operation: 'music',
            music_length_ms: musicLengthMs,
            pricing_quantity: musicBillingSeconds,
          }
        : {
            operation: 'speech',
            ...(isClone && choice ? { pricing_kind: 'audio', pricing_model: choice.model, catalog_id: choice.id } : {}),
            billable_chars: speechBillableChars,
            pricing_quantity: speechBillableChars,
          },
    },
  );
  return { choice, catalog, isClone, musicLengthMs, audioCost };
}

// 正在「描述生成新音色」的节点：面板随选中挂载/卸载，放模块级才能在重新选中时回到表单。
const designingVoiceNodes = new Set<string>();
const VOICE_MENU_CONTENT_CLASS =
  'z-[260] min-w-[200px] border-white/10 bg-[#202024] p-1 text-text-dark shadow-[0_14px_34px_rgba(0,0,0,0.5)]';
const VOICE_MENU_ITEM_CLASS =
  'gap-2 rounded-md px-2 py-1.5 text-[13px] text-text-dark/85 focus:bg-white/[0.08] focus:text-text-dark';

interface AudioOperationsPanelProps {
  nodeId: string;
  data: AudioNodeData;
  /** 「声线生成」页签的生成状态，节点卡片据此显示进度。 */
  onVoiceDesignGeneratingChange?: (generating: boolean) => void;
}

export function AudioOperationsPanel({
  nodeId,
  data,
  onVoiceDesignGeneratingChange,
}: AudioOperationsPanelProps) {
  const { t } = useTranslation();
  const updateNodeData = useCanvasStore((state) => state.updateNodeData);
  const [isTranslating, setIsTranslating] = useState(false);
  const [panelExpanded, setPanelExpanded] = useState(false);
  const [voicePickerOpen, setVoicePickerOpen] = useState(false);
  const [voicePickerTab, setVoicePickerTab] = useState<'library' | 'mine'>('mine');
  const openVoicePicker = useCallback((tab: 'library' | 'mine') => {
    setVoicePickerTab(tab);
    setVoicePickerOpen(true);
  }, []);
  // 「描述生成新音色」：面板临时换成声线生成表单；保存后自动选用并回到配音。
  // 「文生音色」派生的节点带 voiceDesignOpen，首次打开面板直接进表单。
  const [designingVoice, setDesigningVoiceState] = useState(
    () => designingVoiceNodes.has(nodeId) || data.voiceDesignOpen === true,
  );
  const voiceDesignSeeded = data.voiceDesignOpen === true;
  const setDesigningVoice = useCallback(
    (next: boolean) => {
      if (next) designingVoiceNodes.add(nodeId);
      else designingVoiceNodes.delete(nodeId);
      if (!next && voiceDesignSeeded) updateNodeData(nodeId, { voiceDesignOpen: false });
      setDesigningVoiceState(next);
    },
    [nodeId, updateNodeData, voiceDesignSeeded],
  );
  const project = readUrl().project;
  // music 模式：高级设置（音乐时长等）默认收起，点底部设置按钮展开。
  const [showMusicSettings, setShowMusicSettings] = useState(false);
  // 'music'：文字生成音乐(走 /freezone/audio/eleven-music)；缺省/'speech'：克隆音频(TTS)。
  const voiceMissing = requiresCustomVoiceSelection(data);
  // 生成逻辑(含失败重试)抽到 useAudioGeneration，与节点本体的重试共用同一实现。
  const {
    generate: handleSubmit,
    isMusic,
    effectivePrompt,
    isGenerating,
    modelTaskAccess,
  } = useAudioGeneration(nodeId, data);
  const { choice, catalog, isClone, audioCost } = useCanvasAudioQuote(data, effectivePrompt, isMusic);
  const billingRuleMissing =
    audioCost.error instanceof BillingRuleNotConfiguredError;
  const costDisplay =
    audioCost.data?.data.display ??
    (billingRuleMissing ? t('common.billingRuleNotConfiguredShort') : null);
  const text = useMemo(() => deriveAudioText(data), [data]);
  const emotionPrompt = data.emotionPrompt ?? '';

  // 本地草稿 + composition 守卫——避免 store 直绑导致 IME 候选被打断。
  // 同 docs/changes/2026-05-12-image-gen-ime-fix.md 的修复模式。
  const [textDraft, setTextDraft] = useState(text);
  const isComposingTextRef = useRef(false);
  useEffect(() => {
    if (isComposingTextRef.current) return;
    setTextDraft(text);
  }, [text]);

  const [emotionDraft, setEmotionDraft] = useState(emotionPrompt);
  const isComposingEmotionRef = useRef(false);
  useEffect(() => {
    if (isComposingEmotionRef.current) return;
    setEmotionDraft(emotionPrompt);
  }, [emotionPrompt]);

  // 收集上游 text 内容 —— 音频节点上游只允许文本节点（textAnnotation /
  // script），用 graphContentResolver 统一拿到 `text` 字段后过滤出非空项。
  // 注意：上游文本「不回显」进输入框（textarea 只反映用户本地输入），仅作为引用
  // chip 展示；提交时由 useAudioGeneration.effectivePrompt 拼接进最终 prompt。
  const upstreamContents = useUpstreamContents(nodeId);
  const upstreamTextContents = useMemo(
    () =>
      upstreamContents.filter(
        (c) => typeof c.text === 'string' && c.text.trim().length > 0,
      ),
    [upstreamContents],
  );
  const detachUpstream = useDetachUpstream(nodeId);

  const handleTextChange = useCallback(
    (next: string) => {
      updateNodeData(nodeId, { text: next });
    },
    [nodeId, updateNodeData],
  );

  const handleEmotionChange = useCallback(
    (next: string) => {
      updateNodeData(nodeId, { emotionPrompt: next });
    },
    [nodeId, updateNodeData],
  );

  const handleTranslate = useCallback(async () => {
    if (modelTaskAccess.blocked || isGenerating || isTranslating) return;
    const trimmed = text.trim();
    if (trimmed.length === 0) return;
    const project = readUrl().project;
    if (!project) {
      console.error('[audio-node] translate: no project in URL');
      return;
    }
    setIsTranslating(true);
    try {
      const ref = await submitFreezoneTextTranslate(project, {
        text: trimmed,
        nodeType: 'audio',
        canvasId: readUrl().canvas ?? 'default',
        nodeId,
      });
      await awaitTaskCompletion(ref.task_key, project, { taskType: ref.task_type });
      const result = await fetchFreezoneTextTranslateResult(project, ref.job_id);
      handleTextChange(result.translated_text);
    } catch (error) {
      // 轮询超时 ≠ 生成失败：后端还在跑，节点上的任务句柄仍可续接。
      // 写错误横幅会把一个还活着的任务标成失败，并清掉句柄。
      if (isTaskPollTimeoutError(error)) {
        notifyTaskStillRunning(t);
        return;
      }
      console.error('[audio-node] translate failed', error);
    } finally {
      setIsTranslating(false);
    }
  }, [handleTextChange, isGenerating, isTranslating, modelTaskAccess.blocked, t, text]);

  const applyVoice = useCallback(
    ({ ref, label, language }: VoicePickResult) => {
      updateNodeData(nodeId, {
        speechMode: 'clone',
        voicePolicyConfirmed: true,
        voiceRef: ref,
        voiceAvailable: true,
        voiceLabel: label,
        voiceLanguage: language ?? '',
        generationError: null,
      });
    },
    [nodeId, updateNodeData],
  );

  // 文本框为空但引用了非空文本时也允许提交（effectivePrompt 会回退到上游引用）。
  const submitDisabled =
    (isClone && (!choice || choice.requiresVoiceId || catalog.isError)) ||
    isGenerating || billingRuleMissing || modelTaskAccess.blocked ||
    effectivePrompt.length === 0;

  return (
    <>
    <OperationPanelShell
      expanded={panelExpanded}
      onCollapse={() => setPanelExpanded(false)}
      inlineClassName={`nodrag absolute z-10 flex flex-col rounded-[var(--node-radius)] ${CANVAS_NODE_OPS_PANEL_CLASS}`}
      inlineStyle={{
        top: `calc(100% + ${PANEL_GAP_PX}px)`,
        left: -PANEL_OVERHANG_PX,
        right: -PANEL_OVERHANG_PX,
      }}
      modalStyle={{ width: `min(${PANEL_EXPANDED_WIDTH_PX}px, 92vw)` }}
    >
      <PanelExpandButton
        expanded={panelExpanded}
        onToggle={() => setPanelExpanded((v) => !v)}
        className="absolute right-2 top-2 z-20"
      />
      {!isMusic && designingVoice && project ? (
        <div className="px-3 pb-3 pt-2.5 pr-10">
          <button
            type="button"
            onClick={() => setDesigningVoice(false)}
            className="mb-2 inline-flex h-7 items-center gap-1.5 rounded-lg px-1.5 text-[12px] text-text-muted transition-colors hover:bg-white/[0.06] hover:text-text-dark"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            {t('node.audioPanel.backToSpeech')}
          </button>
          <VoiceDesignDialog
            project={project}
            surface="canvas"
            inline
            compact
            open
            onGeneratingChange={onVoiceDesignGeneratingChange}
            referenceDescription={upstreamTextContents.map((c) => c.text?.trim()).join('\n')}
            descriptionAddon={
              upstreamTextContents.length > 0
                ? upstreamTextContents.map((content) => (
                    <ReferenceTextChip
                      key={`upstream-text-${content.nodeId}`}
                      nodeId={content.nodeId}
                      text={content.text ?? ''}
                      sourceLabel={content.displayName ?? content.nodeType}
                      onDetach={detachUpstream}
                      triggerClassName="nodrag flex h-7 w-7 items-center justify-center rounded-md bg-white/12 transition-colors hover:bg-white/20"
                    />
                  ))
                : undefined
            }
            onOpenChange={(open) => {
              if (!open) setDesigningVoice(false);
            }}
            target={{
              kind: 'account',
              // 草稿按节点隔离：别的节点生成的试听不能出现在这里被保存/应用。
              key: `my-voices:${nodeId}`,
              label: t('node.voiceModal.tab.mine'),
              saveLabel: t('node.audioPanel.quickDesignSave'),
              onSave: async (input) => {
                const voice = await saveGeneratedFreezoneAudioVoice(project, input);
                const label = voice.label || voice.name;
                applyVoice({ ref: { scope: 'user_custom', voiceId: voice.voice_id }, label });
                toast.success(t('node.audioPanel.quickVoiceApplied', { name: label }));
                return voice;
              },
            }}
          />
        </div>
      ) : (
      <>
      {!isMusic && (
        <div className="flex shrink-0 items-center px-3 pr-10 pt-2.5">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                disabled={isGenerating}
                onMouseDown={(event) => event.stopPropagation()}
                className={`inline-flex h-7 min-w-0 max-w-full items-center gap-1.5 rounded-lg px-2 text-[13px] transition-colors hover:bg-white/[0.06] disabled:opacity-50 ${
                  voiceMissing ? 'text-amber-300' : 'text-text-dark'
                }`}
              >
                <Mic className="h-3.5 w-3.5 shrink-0 text-text-muted" />
                <span className="truncate">
                  {t('node.audioPanel.currentVoice', {
                    name: voiceMissing
                      ? t('node.audioPanel.voiceMissingShort')
                      : data.voiceLabel ?? t('node.audioPanel.voiceLoading'),
                  })}
                </span>
                <ChevronDown className="h-3.5 w-3.5 shrink-0 text-text-muted" />
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start" sideOffset={6} className={VOICE_MENU_CONTENT_CLASS}>
              <DropdownMenuItem className={VOICE_MENU_ITEM_CLASS} onSelect={() => openVoicePicker('library')}>
                <Library className="h-4 w-4" />
                {t('node.audioPanel.browseVoices')}
              </DropdownMenuItem>
              <DropdownMenuSeparator className="my-1 bg-white/[0.06]" />
              {project && (
                <DropdownMenuItem className={VOICE_MENU_ITEM_CLASS} onSelect={() => setDesigningVoice(true)}>
                  <AudioLines className="h-4 w-4" />
                  {t('node.audioPanel.designVoice')}
                </DropdownMenuItem>
              )}
              <DropdownMenuItem className={VOICE_MENU_ITEM_CLASS} onSelect={() => openVoicePicker('mine')}>
                <Upload className="h-4 w-4" />
                {t('node.audioPanel.uploadCloneVoice')}
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      )}
      {upstreamTextContents.length > 0 && (
        <div className="flex shrink-0 items-center gap-2 px-3 pt-2">
          {upstreamTextContents.map((content) => (
            <ReferenceTextChip
              key={`upstream-text-${content.nodeId}`}
              nodeId={content.nodeId}
              text={content.text ?? ''}
              sourceLabel={content.displayName ?? content.nodeType}
              onDetach={detachUpstream}
            />
          ))}
        </div>
      )}

      <div className="px-3 pt-3">
        <label className="flex flex-col gap-2">
          <span className={AUDIO_INPUT_LABEL_CLASS}>
            {isMusic
              ? t('node.audioPanel.promptLabel.music')
              : t('node.audioPanel.promptLabel.speech')}
          </span>
          <textarea
            value={textDraft}
            onChange={(event) => {
              const next = event.target.value;
              setTextDraft(next);
              if (!isComposingTextRef.current) handleTextChange(next);
            }}
            onCompositionStart={() => {
              isComposingTextRef.current = true;
            }}
            onCompositionEnd={(event) => {
              isComposingTextRef.current = false;
              const next = (event.target as HTMLTextAreaElement).value;
              setTextDraft(next);
              handleTextChange(next);
            }}
            onMouseDown={(event) => event.stopPropagation()}
            onClick={(event) => event.stopPropagation()}
            onKeyDown={(event) => event.stopPropagation()}
            placeholder={
              isMusic
                ? t('node.audioPanel.promptPlaceholder.music')
                : t('node.audioPanel.promptPlaceholder.speech')
            }
            disabled={isGenerating}
            className={`${AUDIO_INPUT_FIELD_CLASS} ui-scrollbar resize-none py-2 leading-[1.65] ${
              panelExpanded ? 'min-h-[360px] max-h-[560px]' : 'min-h-[108px] max-h-[180px]'
            }`}
          />
        </label>
      </div>

      {!isMusic && (
      <div className="px-3 pb-3 pt-4">
        <label className="flex flex-col gap-2">
          <span className={AUDIO_INPUT_LABEL_CLASS}>
            {t('node.audioPanel.emotionLabel')}
            <span className="ml-1 text-text-muted/60">
              {t('node.audioPanel.emotionOptional')}
            </span>
          </span>
          <input
            type="text"
            value={emotionDraft}
            onChange={(event) => {
              const next = event.target.value;
              setEmotionDraft(next);
              if (!isComposingEmotionRef.current) handleEmotionChange(next);
            }}
            onCompositionStart={() => {
              isComposingEmotionRef.current = true;
            }}
            onCompositionEnd={(event) => {
              isComposingEmotionRef.current = false;
              const next = (event.target as HTMLInputElement).value;
              setEmotionDraft(next);
              handleEmotionChange(next);
            }}
            onMouseDown={(event) => event.stopPropagation()}
            onClick={(event) => event.stopPropagation()}
            onKeyDown={(event) => event.stopPropagation()}
            placeholder={t('node.audioPanel.emotionPlaceholder')}
            disabled={isGenerating}
            className={`${AUDIO_INPUT_FIELD_CLASS} h-9`}
          />
        </label>
      </div>
      )}

      {voiceMissing ? (
        <div className="flex items-center justify-between gap-3 px-3 pb-2 text-[12px] text-amber-300">
          <span>{t('node.audioPanel.voiceMissing')}</span>
          <button
            type="button"
            onClick={() => openVoicePicker('mine')}
            className="rounded-full border border-amber-300/30 px-2.5 py-1 text-[11px] text-amber-200 hover:bg-amber-300/10"
          >
            {t('node.audioPanel.switchVoice')}
          </button>
        </div>
      ) : null}

      {isClone && choice?.requiresVoiceId && (
        <p role="status" className="px-3 text-xs text-text-muted">{t('node.audioPanel.cloneVoiceIdRequired')}</p>
      )}
      <div className="flex shrink-0 items-center justify-between gap-2 px-3 py-2">
        <div className="flex min-w-0 items-center gap-2">
          {isClone && (
            <ProviderModelPicker
              className="min-w-0"
              title={t('node.audioPanel.cloneModel')}
              selectedModelId={choice?.id ?? ''}
              placeholder={t(catalog.isLoading ? 'common.loading' : catalog.isError ? 'node.audioPanel.cloneModelsLoadFailed'
                : !catalog.data?.length ? 'modelPicker.empty' : 'node.audioPanel.noCloneModel')}
              disabled={isGenerating || catalog.isError || !catalog.data?.length}
              models={(catalog.data ?? []).map(({ id, label, model }) => ({ id, label, apiModel: model, providerId: 'newapi' }))}
              showGuide={false}
              popoverPlacement="bottom"
              onChange={(cloneModelId) => updateNodeData(nodeId, { cloneModelId })}
            />
          )}
          <IconButton
            title={modelTaskAccess.message ?? t('node.audioPanel.translate')}
            onClick={handleTranslate}
            disabled={
              modelTaskAccess.blocked
              || isGenerating
              || isTranslating
              || text.trim().length === 0
            }
            active={isTranslating}
          >
            {isTranslating ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Languages className="h-4 w-4" />
            )}
          </IconButton>
          {isMusic && (
            <IconButton
              title={t('node.audioPanel.advancedSettings')}
              onClick={() => setShowMusicSettings((v) => !v)}
              active={showMusicSettings}
            >
              <Settings2 className="h-4 w-4" />
            </IconButton>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <CreditCostPill
            display={costDisplay}
            promotion={audioCost.data?.data.promotion}
            disabled={submitDisabled}
            className={NODE_CREDIT_PILL_FLAT_CLASS}
          />
          <button
            type="button"
            disabled={submitDisabled}
            title={
              modelTaskAccess.message
              ?? (voiceMissing
                ? t('node.audioPanel.generateWithoutVoice')
                : t('node.audioPanel.generate'))
            }
            onClick={() => {
              // Pin the model whose price was shown, even if the catalog changes before enqueue.
              if (isClone && choice && !data.cloneModelId) updateNodeData(nodeId, { cloneModelId: choice.id });
              void handleSubmit();
            }}
            className={`${NODE_GENERATE_BUTTON_BASE_CLASS} ${
              submitDisabled
                ? NODE_GENERATE_BUTTON_DISABLED_CLASS
                : NODE_GENERATE_BUTTON_ENABLED_CLASS
            }`}
          >
            {isGenerating ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <ArrowUp className="h-3 w-3" />
            )}
          </button>
        </div>
      </div>

      {isMusic && showMusicSettings && (
        <AudioMusicSettingsPanel nodeId={nodeId} data={data} />
      )}
      </>
      )}
      {!isMusic && (
        <VoiceSelectionModal
          open={voicePickerOpen}
          initialTab={voicePickerTab}
          draftScope={nodeId}
          currentRef={data.voiceRef ?? { scope: 'project_narrator' }}
          onClose={() => setVoicePickerOpen(false)}
          onPick={(result) => {
            applyVoice(result);
            setVoicePickerOpen(false);
          }}
        />
      )}
    </OperationPanelShell>
    </>
  );
}

// ---------------------------------------------------------------------------
// 通用 icon 按钮
// ---------------------------------------------------------------------------

interface IconButtonProps {
  children: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
  active?: boolean;
  title?: string;
}

function IconButton({ children, onClick, disabled, active, title }: IconButtonProps) {
  return (
    <button
      type="button"
      title={title}
      onClick={onClick}
      disabled={disabled}
      className={`${NODE_INLINE_ICON_BUTTON_CLASS} ${
        active ? NODE_INLINE_ICON_BUTTON_ACTIVE_CLASS : ''
      }`}
    >
      {children}
    </button>
  );
}

// ---------------------------------------------------------------------------
// music 高级设置面板：音乐时长（带说明 tooltip + 预设下拉）
// ---------------------------------------------------------------------------

// 布尔设置开关，沿用画布里 VideoNode 的拨动开关样式（暗色面板下清晰可见）。
function MusicSettingToggle({
  checked,
  onChange,
  ariaLabel,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  ariaLabel: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel}
      onMouseDown={(event) => event.stopPropagation()}
      onClick={(event) => {
        event.stopPropagation();
        onChange(!checked);
      }}
      className="nodrag inline-flex shrink-0 items-center"
    >
      <span
        className={`relative inline-flex h-4 w-7 shrink-0 items-center rounded-full transition-colors ${
          checked ? 'bg-[rgb(var(--accent-rgb))]' : 'bg-white/15'
        }`}
      >
        <span
          className={`inline-block h-3 w-3 transform rounded-full bg-white transition-transform ${
            checked ? 'translate-x-3.5' : 'translate-x-0.5'
          }`}
        />
      </span>
    </button>
  );
}

// 设置项标签后的「?」说明（hover 弹 tooltip）。
function MusicSettingHelp({ text }: { text: string }) {
  const { t } = useTranslation();
  return (
    <TooltipProvider delay={120}>
      <Tooltip>
        <TooltipTrigger
          render={
            <button
              type="button"
              aria-label={t('node.audioPanel.help')}
              className="inline-flex cursor-help items-center text-text-muted/70 transition-colors hover:text-text-dark"
              onClick={(event) => event.stopPropagation()}
            />
          }
        >
          <CircleHelp className="h-3.5 w-3.5" />
        </TooltipTrigger>
        <TooltipContent side="top" className="max-w-[220px] leading-5">
          {text}
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}

function AudioMusicSettingsPanel({
  nodeId,
  data,
}: {
  nodeId: string;
  data: AudioNodeData;
}) {
  const { t } = useTranslation();
  const updateNodeData = useCanvasStore((state) => state.updateNodeData);
  const musicLengthMs =
    typeof data.musicLengthMs === 'number' ? data.musicLengthMs : DEFAULT_MUSIC_LENGTH_MS;
  const forceInstrumental = data.forceInstrumental ?? true;
  const respectSectionsDurations = data.respectSectionsDurations ?? true;
  return (
    <div className="border-t border-white/[0.04] px-4 pb-3 pt-1">
      <div className="flex items-center justify-between py-2">
        <span className="text-[12px] font-semibold text-text-muted">
          {t('node.audioPanel.advancedSettings')}
        </span>
      </div>
      <div className="flex items-center justify-between gap-3 py-1">
        <span className="inline-flex items-center gap-1.5 text-[13px] text-text-dark">
          {t('node.audioPanel.musicDuration')}
          <MusicSettingHelp text={t('node.audioPanel.musicDurationHelp')} />
        </span>
        <UiSelect
          aria-label={t('node.audioPanel.musicDuration')}
          value={String(musicLengthMs)}
          onChange={(event) =>
            updateNodeData(nodeId, { musicLengthMs: Number(event.target.value) })
          }
          onMouseDown={(event) => event.stopPropagation()}
          className={MUSIC_LENGTH_SELECT_CLASS}
          menuClassName={MUSIC_LENGTH_SELECT_MENU_CLASS}
        >
          {MUSIC_LENGTH_PRESETS.map((preset) => (
            <option key={preset.ms} value={String(preset.ms)}>
              {t(preset.labelKey)}
            </option>
          ))}
        </UiSelect>
      </div>
      <div className="flex items-center justify-between gap-3 py-1">
        <span className="inline-flex items-center gap-1.5 text-[13px] text-text-dark">
          {t('node.audioPanel.forceInstrumental')}
          <MusicSettingHelp text={t('node.audioPanel.forceInstrumentalHelp')} />
        </span>
        <MusicSettingToggle
          ariaLabel={t('node.audioPanel.forceInstrumental')}
          checked={forceInstrumental}
          onChange={(next) => updateNodeData(nodeId, { forceInstrumental: next })}
        />
      </div>
      <div className="flex items-center justify-between gap-3 py-1">
        <span className="inline-flex items-center gap-1.5 text-[13px] text-text-dark">
          {t('node.audioPanel.respectSections')}
          <MusicSettingHelp text={t('node.audioPanel.respectSectionsHelp')} />
        </span>
        <MusicSettingToggle
          ariaLabel={t('node.audioPanel.respectSections')}
          checked={respectSectionsDurations}
          onChange={(next) =>
            updateNodeData(nodeId, { respectSectionsDurations: next })
          }
        />
      </div>
    </div>
  );
}

// SPDX-License-Identifier: Elastic-2.0
import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Handle, Position, type NodeProps } from '@xyflow/react';
import { useTranslation } from 'react-i18next';
import { AudioLines, Download, Languages, LoaderCircle, Mic, Play } from 'lucide-react';
import { apiCall } from '@/api/client';
import { awaitTaskCompletion, isTaskPollTimeoutError } from '@/api/tasks';
import { useCanvasStore } from '@/stores/canvasStore';
import { useSettingsStore } from '@/stores/settingsStore';
import { useCreditDisplayHidden } from '@/components/credits/credit-visual';
import { readUrl } from '@/lib/url-params';
import { resolveImageDisplayUrl } from '../application/imageData';
import type { AudioTaskNodeData } from '../domain/canvasNodes';
import { localizeNodeDisplayName } from '../domain/nodeDisplay';
import { VoiceSelectionModal } from './VoiceSelectionModal';
import { resolveMediaUrl } from '@/lib/media-url';
import { useCompositionSafeText } from '@/hooks/use-composition-safe-text';

const operations = { audioStemNode: 'separation', videoVoiceNode: 'video', videoDubNode: 'dubbing' } as const;
const MAX_INSTRUCTION_LENGTH = 4096;
type Artifact = NonNullable<AudioTaskNodeData['audioTaskResults']>[number];
const subtitleGroups = ['translatedSubtitles', 'sourceSubtitles', 'otherSubtitles'] as const;
function subtitleGroup(label: string) {
  if (label === 'subtitles') return 'translatedSubtitles';
  if (label === 'subtitles_source') return 'sourceSubtitles';
  return 'otherSubtitles';
}
function subtitleFormat(r: Artifact) {
  // Older canvas snapshots only stored the local file URL.
  const format = r.format || r.url.split(/[?#]/, 1)[0].split('.').pop();
  return /^(srt|jsonl)$/i.test(format ?? '') ? format?.toUpperCase() : undefined;
}
const languages = 'zh en ja ko de fr pt-BR th id vi ms fil it ru nl pl tr sv es-ES es-MX ar pt-PT fi da no cs hu el ro hi'.split(' ');

export function AudioTaskNode({ id, type, data: raw }: NodeProps) {
  const data = raw as AudioTaskNodeData;
  const kind = type as keyof typeof operations;
  const operation = operations[kind];
  const { t, i18n } = useTranslation();
  const project = readUrl().project ?? '';
  const endpoint = `projects/${encodeURIComponent(project)}/freezone/audio/tasks`;
  const patch = useCanvasStore(s => s.updateNodeData);
  const edges = useCanvasStore(s => s.edges);
  const nodes = useCanvasStore(s => s.nodes);
  const sources = edges.filter(e => e.target === id).map(e => nodes.find(n => n.id === e.source));
  const audio = sources.filter(n => n?.type === 'audioNode');
  const videos = sources.filter(n => n?.type === 'videoNode');
  const validSources = operation === 'separation' ? audio.length === 1 && !videos.length :
    videos.length === 1 && audio.length <= (operation === 'video' ? 1 : 0);
  const source = operation === 'separation' ? audio[0]?.data.audioUrl : videos[0]?.data.videoUrl;
  const voice = operation === 'video' && audio.length ? audio[0]?.data.audioUrl : undefined;
  const accountVoice = operation === 'video' ? data.accountVoice : null;
  const [picking, setPicking] = useState(false);
  const [pendingVoice, setPendingVoice] = useState<NonNullable<AudioTaskNodeData['accountVoice']> | null>(null);
  const voicePreview = accountVoice
    ? `/api/v1/projects/${encodeURIComponent(project)}/freezone/audio/voices/${encodeURIComponent(accountVoice.id)}/media`
    : resolveMediaUrl(typeof voice === 'string' ? voice : null);
  const query = useQuery({
    queryKey: ['audio-task-models', project, operation], enabled: !!project,
    queryFn: () => apiCall<{id: string; label: string}[]>(`${endpoint}/models?operation=${operation}`),
  });
  const models = query.data ?? [];
  const model = models.some(m => m.id === data.audioTaskModel) ? data.audioTaskModel : models[0]?.id;
  const creditsHidden = useCreditDisplayHidden();
  const showNodePrice = useSettingsStore(s => s.showNodePrice);
  const showQuote = !creditsHidden && showNodePrice && !!project && !!model &&
    validSources && typeof source === 'string' && !!source;
  const quote = useQuery({
    queryKey: ['audio-task-quote', project, operation, model, source],
    enabled: showQuote,
    staleTime: 60_000,
    retry: false,
    queryFn: ({signal}) => apiCall<{cost: number}>(`${endpoint}/quote`, {
      method: 'POST', retry: 0, signal, json: {operation, model_id: model, source_url: source},
    }),
  });
  const instruction = data.instruction ?? (operation === 'separation' ? t('audioTasks.defaultGoal') : '');
  const instructionField = useCompositionSafeText(instruction, next => patch(id, {instruction: next}));
  const [sending, setSending] = useState(false);
  const lock = useRef(false);
  const [watch, setWatch] = useState(0);
  const [detached, setDetached] = useState(false);
  const task = data.audioTaskKey;
  useEffect(() => {
    if (!task || !project) return;
    let active = true;
    setDetached(false);
    awaitTaskCompletion(task, project, { taskType: 'freezone_audio_creation' }).then(done => {
      if (!active) return;
      const items = (done.result as {results?: Artifact[]} | null)?.results;
      if (!items?.length) throw new Error(t('audioTasks.empty'));
      patch(id, {audioTaskKey: null, audioTaskError: '', audioTaskResults: items});
    }).catch((err: Error) => {
      if (!active) return;
      if (isTaskPollTimeoutError(err)) setDetached(true);
      else patch(id, {audioTaskKey: null, audioTaskError: err.message});
    });
    return () => { active = false; };
  }, [task, project, watch, id, patch, t]);
  const ready = !!model && validSources && typeof source === 'string' && !!source &&
    !pendingVoice && (!audio.length || operation !== 'video' || !!accountVoice || !!voice) && (operation === 'dubbing' || !!instruction.trim());
  async function submit() {
    if (lock.current || task || !ready) return;
    lock.current = true;
    setSending(true);
    try {
      const ref = await apiCall<{task_key: string}>(endpoint, {method: 'POST', retry: 0, json: {
        model_id: model, operation, source_url: source,
        ...(accountVoice ? {account_voice_id: accountVoice.id} : voice ? {voice_url: voice} : {}),
        ...(operation === 'dubbing' ? {target_language: data.targetLanguage ?? 'en'} : {input: instruction}),
      }});
      patch(id, { audioTaskKey: ref.task_key, audioTaskError: '' });
    } catch (err) { patch(id, {audioTaskError: err instanceof Error ? err.message : String(err)}); }
    finally { lock.current = false; setSending(false); }
  }
  const busy = sending || !!task;
  const names = new Intl.DisplayNames([i18n.resolvedLanguage || 'en'], {type: 'language'});
  const results = (data.audioTaskResults ?? []).filter(r => r.url?.startsWith(`/static/projects/${encodeURIComponent(project)}/`));
  const Icon = operation === 'separation' ? AudioLines : operation === 'video' ? Mic : Languages;
  return <section className="tap-panel w-[352px] space-y-3 p-3 text-sm">
    <Handle type="target" position={Position.Left} id="target" />
    <header className="flex items-center gap-2"><Icon size={16} aria-hidden />
      <strong>{localizeNodeDisplayName(kind, data, t)}</strong></header>
    <p className="text-xs leading-relaxed text-muted-foreground">{t(`audioTasks.${operation}Hint`)}</p>
    <div className="nodrag nowheel space-y-2">
      <div className="flex items-center gap-2"><span className="text-xs">{t('audioTasks.model')}</span>
      <select className="tap-field min-w-0 flex-1 px-2 py-1" aria-label={t('audioTasks.model')} disabled={busy || !models.length}
        value={model ?? ''} onChange={e => patch(id, {audioTaskModel: e.target.value})}>
        {!models.length && <option value="">{t(query.isError ? 'audioTasks.loadError' : 'audioTasks.noModel')}</option>}
        {models.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
      </select></div>
      {operation === 'video' && <fieldset className="space-y-1 rounded-md border border-border px-2 py-1.5">
        <legend className="px-1 text-xs">{t('audioTasks.referenceVoice')}</legend>
        <p className="break-words text-xs">{accountVoice
          ? t('audioTasks.fromMine', {name: accountVoice.label})
          : audio[0] ? t('audioTasks.fromCanvas', {name: audio[0].data.displayName || t('node.menu.audio')})
          : t('audioTasks.unspecified')}</p>
        {voicePreview && <audio className="h-8 w-full" controls preload="none" src={voicePreview} />}
        {accountVoice && audio.length > 0 && <p className="text-xs text-muted-foreground">{t('audioTasks.wireIgnored')}</p>}
        {pendingVoice ? <div className="space-y-1" role="group">
          <p className="text-xs">{t('audioTasks.confirmVoice', {name:pendingVoice.label})}</p>
          <button className="tap-button" onClick={() => {patch(id, {accountVoice: pendingVoice}); setPendingVoice(null);}}>{t('audioTasks.useVoice')}</button>
          <button className="tap-button" onClick={() => setPendingVoice(null)}>{t('common.cancel')}</button>
        </div> : <div className="flex flex-wrap gap-2">
          <button className="tap-button" disabled={busy} onClick={() => setPicking(true)}>{t('audioTasks.pickMine')}</button>
          {accountVoice && <button className="tap-button" disabled={busy} onClick={() => patch(id, {accountVoice: null})}>
            {t(audio.length ? 'audioTasks.useCanvas' : 'audioTasks.clearVoice')}
          </button>}
        </div>}
        {picking && <VoiceSelectionModal open accountSampleOnly initialTab="mine" draftScope={id}
          currentRef={{scope:'user_custom', voiceId:accountVoice?.id}} onClose={() => setPicking(false)}
          onPick={({ref,label}) => {
            setPicking(false);
            if (ref.scope !== 'user_custom' || !ref.voiceId) return;
            const selected = {id:ref.voiceId, label};
            if (audio.length && !accountVoice) setPendingVoice(selected);
            else patch(id, {accountVoice:selected});
          }} />}
      </fieldset>}
      <label className="block space-y-1"><span className="flex items-baseline justify-between gap-2 text-xs">
        {t(operation === 'dubbing' ? 'audioTasks.language' : `audioTasks.${operation}Label`)}
        {operation === 'video' && <span className="tabular-nums text-[color:var(--canvas-node-input-helper)]">{instructionField.value.length} / {MAX_INSTRUCTION_LENGTH}</span>}
      </span>
      {operation === 'dubbing' ? <select aria-label={t('audioTasks.language')} className="tap-field w-full px-2 py-1" disabled={busy}
        value={data.targetLanguage ?? 'en'} onChange={e => patch(id, {targetLanguage: e.target.value})}>
        {languages.map(lang => <option key={lang} value={lang}>{names.of(lang)}</option>)}
      </select> : <textarea aria-label={t(`audioTasks.${operation}Label`)}
        className={`tap-field w-full resize-y px-2 py-1.5 ${operation === 'video' ? 'ui-scrollbar field-sizing-content min-h-[calc(6lh+1rem)] max-h-[calc(12lh+1rem)] overflow-y-auto leading-relaxed' : ''}`}
        rows={operation === 'video' ? 6 : 2} readOnly={busy}
        maxLength={MAX_INSTRUCTION_LENGTH}
        placeholder={t(operation === 'video' ? 'audioTasks.videoPlaceholder' : 'audioTasks.separationLabel')}
        {...instructionField} />}</label>
      <button type="button" className="tap-button tap-button-quiet-primary inline-flex items-center gap-1.5"
        aria-busy={busy} disabled={!ready || busy} onClick={submit}>
        {busy ? <LoaderCircle size={14} className="motion-safe:animate-spin" aria-hidden /> : <Play size={14} fill="currentColor" aria-hidden />}
        {t(busy ? 'audioTasks.working' : 'audioTasks.submit')}
        {!busy && showQuote && !quote.isError && quote.data?.cost != null &&
          <span className="tabular-nums">· {t('audioTasks.estimatedCredits', {cost: quote.data.cost})}</span>}
      </button>
      {!busy && showQuote && quote.isError &&
        <p role="status" className="text-xs text-muted-foreground">{t('canvas.derivedMedia.quoteUnavailable')}</p>}
      {detached && <button className="tap-button" onClick={() => setWatch(n => n + 1)}>{t('audioTasks.resume')}</button>}
      {data.audioTaskError && <p role="alert">{data.audioTaskError}</p>}
      {results.filter(r => r.type !== 'subtitle').map((r, i) => <div key={r.url} className="space-y-1">
        <span>{r.label || t('audioTasks.result', {n: i+1})}</span>
        {r.type === 'audio' && <audio controls preload="none" className="w-full" src={resolveImageDisplayUrl(r.url)} />}
        {r.type === 'video' && <video controls preload="metadata" className="w-full" src={resolveImageDisplayUrl(r.url)} />}
        <a className="tap-button" href={resolveImageDisplayUrl(r.url)} download>{t('audioTasks.download')}</a>
        <button className="tap-button" onClick={() => {
          const store = useCanvasStore.getState();
          store.addNode(r.type === 'audio' ? 'audioNode' : 'videoNode', store.findNodePosition(id, 480, 250),
            {displayName: r.label || t('audioTasks.result', {n: i+1}),
             ...(r.type === 'audio' ? {audioUrl: r.url} : {videoUrl: r.url, referenceOnly: true})});
        }}>{t('audioTasks.toCanvas')}</button>
      </div>)}
      {subtitleGroups.map(group => {
        const files = results.filter(r => r.type === 'subtitle' && subtitleGroup(r.label) === group);
        if (!files.length) return null;
        const lang = files[0].language;
        const title = group === 'translatedSubtitles' && lang && languages.includes(lang)
          ? t('audioTasks.translatedSubtitlesIn', {language: names.of(lang)})
          : t(`audioTasks.${group}`);
        return <div key={group} role="group" aria-label={title} className="flex items-center justify-between gap-2">
          <span className="min-w-0 break-words">{title}</span>
          <div className="flex w-max max-w-[55%] shrink-0 flex-wrap items-center justify-end gap-1">
            {files.map(r => {
              const format = subtitleFormat(r);
              const action = format ? t('audioTasks.downloadFormat', {format}) : t('audioTasks.download');
              return <a key={r.url} className="tap-button inline-flex items-center gap-1" href={resolveImageDisplayUrl(r.url)}
                download aria-label={action} title={action}>
                <Download size={12} aria-hidden />{format || action}
              </a>;
            })}
          </div>
        </div>;
      })}
    </div>
  </section>;
}

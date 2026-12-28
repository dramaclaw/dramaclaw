// SPDX-License-Identifier: Elastic-2.0
import { AnimatePresence, motion } from "framer-motion";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { PikoBot, type PikoBotCue, type PikoBotState } from "@/components/piko-bot";
import { useReducedMotion } from "@/hooks/use-reduced-motion";
import { ComposerWaitingStatus } from "./composer-waiting-status";

export type DirectorActivity =
  | { kind: "tool"; label: string }
  | { kind: "plan" | "thought"; label: string };

export interface DirectorStatusProps {
  variant?: "default" | "freezone";
  busy: boolean;
  connected: boolean;
  turnId: string | null;
  stoppedTurn: string | null;
  failed: boolean;
  focused: boolean;
  drafting: boolean;
  draftText: string;
  recording: boolean;
  dragging: boolean;
  confirming: boolean;
  activity: DirectorActivity | null;
  replying: boolean;
}

type Feedback = "success" | "error" | "stopped";

const sendOpeningCues = {
  sending: "lift",
  curious: "glance",
  listening: "nod",
  shy: "tilt",
  happy: "wink",
} as const satisfies Partial<Record<PikoBotState, PikoBotCue>>;
type SendOpening = keyof typeof sendOpeningCues;

interface TurnMotion {
  send: SendOpening;
  thinking: PikoBotState;
  longWait: PikoBotState;
  working: PikoBotState;
  reply: PikoBotState;
  done: PikoBotState;
  replyCue: PikoBotCue;
  doneCue: PikoBotCue;
}

const phasePools: { [K in keyof TurnMotion]: readonly TurnMotion[K][] } = {
  send: Object.keys(sendOpeningCues) as SendOpening[],
  thinking: ["thinking", "curious", "searching", "shy", "listening"],
  longWait: ["humming", "orbit", "radar"],
  working: ["working", "progress", "radar", "orbit"],
  reply: ["writing", "receiving", "working", "humming", "radar", "orbit"],
  done: ["happy", "proud", "playful", "excited", "notifying", "surprised"],
  replyCue: ["nod", "wink", "tilt", "glance", "lift"],
  doneCue: ["glance", "nod", "wink", "lift", "tilt"],
};

const defaultMotion: TurnMotion = {
  send: "sending", thinking: "thinking", longWait: "humming", working: "working", reply: "writing", done: "happy",
  replyCue: "nod", doneCue: "glance",
};

function pick<T>(options: readonly T[], previous: T | undefined): T {
  const candidates = options.filter(option => option !== previous);
  return candidates[Math.floor(Math.random() * candidates.length)];
}

function useTurnMotion(turnId: string | null) {
  const lastId = useRef<string | null>(null);
  const previous = useRef<TurnMotion | undefined>(undefined);
  const used = useRef(new Map<keyof TurnMotion, Set<string>>());
  const [turn, setTurn] = useState(defaultMotion);
  useLayoutEffect(() => {
    if (!turnId || lastId.current === turnId) return;
    // Each phase has its own draw. Keep its choice through streaming and reconnection.
    function draw<K extends keyof TurnMotion>(phase: K): TurnMotion[K] {
      const seen = used.current.get(phase) ?? new Set<string>();
      const pool = phasePools[phase].filter(option => !seen.has(option));
      if (pool.length === 0) seen.clear();
      const next = pick<TurnMotion[K]>(pool.length ? pool : phasePools[phase], previous.current?.[phase]);
      seen.add(next);
      used.current.set(phase, seen);
      return next;
    }
    const next = {
      send: draw("send"),
      thinking: draw("thinking"),
      longWait: draw("longWait"),
      working: draw("working"),
      reply: draw("reply"),
      done: draw("done"),
      replyCue: draw("replyCue"),
      doneCue: draw("doneCue"),
    };
    lastId.current = turnId;
    previous.current = next;
    setTurn(next);
  }, [turnId]);
  return turn;
}

const composerAccents = {
  welcome: [
    { state: "notifying", cue: "lift" },
    { state: "curious", cue: "tilt" },
    { state: "happy", cue: "wink" },
    { state: "idle", cue: "glance" },
    { state: "listening", cue: "nod" },
    { state: "waking", cue: "nod" },
    { state: "spawning", cue: "lift" },
  ],
  draft: [
    { state: "curious", cue: "glance" },
    { state: "shy", cue: "tilt" },
    { state: "listening", cue: "nod" },
    { state: "idle", cue: "wink" },
  ],
} as const satisfies Record<string, readonly { state: PikoBotState; cue: PikoBotCue }[]>;
type ComposerPhase = keyof typeof composerAccents;
type ComposerAccent = typeof composerAccents[ComposerPhase][number];

function useComposerAccent(phase: ComposerPhase | null, draftText: string) {
  const last = useRef<Partial<Record<ComposerPhase, ComposerAccent>>>({});
  const [entry, setEntry] = useState<{ phase: ComposerPhase; motion: ComposerAccent } | null>(null);
  const [rest, setRest] = useState<{ phase: ComposerPhase; motion: ComposerAccent } | null>(null);
  const play = useCallback((phase: ComposerPhase) => {
    const motion = pick<ComposerAccent>(composerAccents[phase], last.current[phase]);
    last.current[phase] = motion;
    return { phase, motion };
  }, []);
  useLayoutEffect(() => {
    setEntry(null);
    if (!phase) return;
    // Start with the fade, after same-commit reply feedback has settled.
    const start = window.requestAnimationFrame(() => {
      if (!document.hidden) setEntry(play(phase));
    });
    const end = window.setTimeout(() => {
      window.cancelAnimationFrame(start);
      setEntry(null);
    }, 1800);
    return () => {
      window.cancelAnimationFrame(start);
      window.clearTimeout(end);
    };
  }, [phase, play]);

  useLayoutEffect(() => {
    setRest(null);
    if (!phase) return;
    let timer: number;
    const wait = () => {
      timer = window.setTimeout(() => {
        if (document.hidden) { wait(); return; }
        setRest(play(phase));
        timer = window.setTimeout(() => { setRest(null); wait(); }, 1500);
      }, 6500 + Math.random() * 3000);
    };
    wait();
    return () => window.clearTimeout(timer);
  }, [phase, draftText, play]);
  const accent = rest ?? entry;
  return accent?.phase === phase ? accent.motion : undefined;
}

function useStageDelay(stage: string | null, delay: number) {
  const [reached, setReached] = useState<string | null>(null);
  useLayoutEffect(() => {
    setReached(null);
    if (!stage) return;
    const timer = window.setTimeout(() => setReached(stage), delay);
    return () => window.clearTimeout(timer);
  }, [stage, delay]);
  return stage !== null && reached === stage;
}

// An active turn may disappear on cancellation even after streaming text.
// Never infer success from the last message in the conversation.
function useFeedback({ busy, connected, turnId, stoppedTurn, failed, replying }: DirectorStatusProps) {
  const previous = useRef<{ id: string; replied: boolean; hadError: boolean } | null>(null);
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  useLayoutEffect(() => {
    if (busy) {
      if (turnId) {
        // The chat banner can keep the previous error until history sync.
        const hadError = previous.current?.id === turnId ? previous.current.hadError : failed;
        previous.current = { id: turnId, replied: replying, hadError };
      }
      setFeedback(null);
      return;
    }
    const turn = previous.current;
    if (!turn) return;
    previous.current = null;
    if (turn.id === stoppedTurn) setFeedback("stopped");
    else if (failed && (!turn.hadError || !turn.replied)) setFeedback("error");
    else if (connected && turn.replied) setFeedback("success");
  }, [busy, connected, turnId, stoppedTurn, failed, replying]);

  useEffect(() => {
    if (!feedback) return;
    const timer = window.setTimeout(() => setFeedback(null), feedback === "error" ? 2400 : feedback === "success" ? 2000 : 1400);
    return () => window.clearTimeout(timer);
  }, [feedback]);
  return feedback;
}

export default function DirectorStatus(props: DirectorStatusProps) {
  const { t } = useTranslation();
  const { variant = "default", busy, turnId, connected, activity, replying, confirming, focused, drafting, draftText, recording, dragging } = props;
  const feedback = useFeedback(props);
  const reduced = useReducedMotion();
  const drawn = useTurnMotion(reduced ? null : turnId);
  const turn = reduced ? defaultMotion : drawn;
  const { replyCue, doneCue } = turn;
  const sending = busy && !reduced ? turnId : null;
  const sent = useStageDelay(sending, 960);
  const canShowSend = connected && !confirming && !replying && !activity;
  const [interruptedSend, setInterruptedSend] = useState<string | null>(null);
  useLayoutEffect(() => {
    // A fast reply or an activity update can finish the opening early.
    if (sending && !canShowSend) setInterruptedSend(sending);
  }, [sending, canShowSend]);
  const quiet = busy && connected && !replying && !confirming && (!activity || activity.kind === "thought");
  const waiting = useStageDelay(quiet && !reduced ? turnId : null, 10_000);
  const canShowAccent = !reduced && focused && connected && !busy && !confirming && !recording && !dragging && !feedback;
  const composerPhase = canShowAccent ? drafting ? "draft" : "welcome" : null;
  const accent = useComposerAccent(composerPhase, drafting ? draftText : "");

  let state: PikoBotState | null = null;
  let cue: PikoBotCue | undefined;
  let restartKey: string | undefined;
  let speed = 1;
  let directLabel: string | undefined;
  let activityLabel: string | undefined;
  if (busy && !connected) {
    state = "loading";
    activityLabel = t("aiAssistant.reconnectingAgent");
  } else if (confirming) {
    state = "curious";
    directLabel = t("aiAssistant.directorStatus.confirming");
  } else if (busy && activity?.kind === "tool") {
    state = turn.working;
    activityLabel = activity.label;
  } else if (busy && replying) {
    state = turn.reply;
    cue = replyCue;
    speed = 1.45;
    directLabel = t("aiAssistant.directorStatus.replying");
  } else if (busy && activity?.kind === "plan") {
    state = turn.working;
    activityLabel = activity.label;
  } else if (sending && canShowSend && !sent && interruptedSend !== sending) {
    state = turn.send;
    cue = sendOpeningCues[turn.send];
    restartKey = sending;
    speed = 1.35;
    directLabel = t("aiAssistant.directorStatus.sending");
  } else if (busy) {
    state = waiting ? turn.longWait : turn.thinking;
    activityLabel = activity?.label;
  } else if (recording && connected) {
    state = "dictating";
    directLabel = t("aiAssistant.directorStatus.dictating");
  } else if (dragging && connected) {
    state = "dragging";
    directLabel = t("aiAssistant.directorStatus.dragging");
  } else if (feedback) {
    state = feedback === "stopped" ? "idle" : feedback === "error" ? "confused" : turn.done;
    if (feedback === "success") {
      cue = doneCue;
      speed = 1.25;
    }
    directLabel = t(`aiAssistant.directorStatus.${feedback}`);
  } else if (focused && connected) {
    state = accent?.state ?? (drafting ? "listening" : "idle");
    cue = accent?.cue;
    directLabel = t(drafting ? "aiAssistant.directorStatus.draft" : "aiAssistant.directorStatus.welcome");
  }

  return (
    <AnimatePresence>
      {state && (
        <motion.div
          key="director-status"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1, transition: { duration: reduced ? 0 : 0.55, ease: "easeInOut" } }}
          exit={{ opacity: 0, transition: { duration: reduced ? 0 : 0.65, ease: "easeInOut" } }}
        >
          <ComposerWaitingStatus
            visible={busy && !directLabel}
            label={t(variant === "freezone" ? "aiAssistant.freezoneWaitingResponse" : "aiAssistant.waitingResponse")}
            directLabel={directLabel}
            activityLabel={activityLabel}
            variant={variant}
            indicator={
              <span className="shrink-0" data-piko-state={state} data-piko-cue={reduced ? undefined : cue}>
                <PikoBot state={state} size={28} sustain={busy} speed={reduced ? 1 : speed} openingCue={reduced ? undefined : cue} restartKey={restartKey} />
              </span>
            }
          />
        </motion.div>
      )}
    </AnimatePresence>
  );
}

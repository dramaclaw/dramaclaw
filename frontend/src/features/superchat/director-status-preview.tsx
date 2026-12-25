// SPDX-License-Identifier: Elastic-2.0
import { AnimatePresence, motion } from "framer-motion";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { PikoBot, type PikoBotState } from "@/components/piko-bot";
import { useReducedMotion } from "@/hooks/use-reduced-motion";
import { ComposerWaitingStatus } from "./composer-waiting-status";

export type DirectorActivity =
  | { kind: "tool"; name: string; label: string }
  | { kind: "plan" | "thought"; label: string };

export interface DirectorStatusProps {
  busy: boolean;
  connected: boolean;
  turnId: string | null;
  stoppedTurn: string | null;
  failed: boolean;
  focused: boolean;
  drafting: boolean;
  confirming: boolean;
  activity: DirectorActivity | null;
  replying: boolean;
}

type Feedback = "happy" | "confused" | "stopped";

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
    else if (failed && (!turn.hadError || !turn.replied)) setFeedback("confused");
    else if (connected && turn.replied) setFeedback("happy");
  }, [busy, connected, turnId, stoppedTurn, failed, replying]);

  useEffect(() => {
    if (!feedback) return;
    const timer = window.setTimeout(() => setFeedback(null), feedback === "confused" ? 2400 : 1400);
    return () => window.clearTimeout(timer);
  }, [feedback]);
  return feedback;
}

function processingState(activity: DirectorActivity | null, replying: boolean, waiting: boolean): PikoBotState {
  if (activity?.kind === "tool") {
    const name = activity.name.toLowerCase();
    if (/^(tool_)?(search|lookup|web_search)(_|$)/.test(name)) return "searching";
    if (/^(tool_)?generate_(image|video)$/.test(name)) return "orbit";
    return "working";
  }
  if (replying) return "writing";
  if (activity?.kind === "plan") return "working";
  return waiting ? "humming" : "thinking";
}

export default function DirectorStatusPreview(props: DirectorStatusProps) {
  const { t } = useTranslation();
  const { busy, turnId, connected, activity, replying, confirming, drafting } = props;
  const feedback = useFeedback(props);
  const reduced = useReducedMotion();
  const [waiting, setWaiting] = useState(false);
  const quiet = busy && connected && !activity && !replying && !confirming;
  useEffect(() => {
    setWaiting(false);
    if (!quiet) return;
    const timer = window.setTimeout(() => setWaiting(true), 10_000);
    return () => window.clearTimeout(timer);
  }, [turnId, quiet]);

  let state: PikoBotState | null = null;
  let directLabel: string | undefined;
  let activityLabel: string | undefined;
  if (busy && !connected) {
    state = "loading";
    activityLabel = t("aiAssistant.reconnectingAgent");
  } else if (confirming) {
    state = "curious";
    directLabel = "等待你确认";
  } else if (busy) {
    state = processingState(activity, replying, waiting);
    activityLabel = state === "writing" ? "正在回复" : activity?.label;
  } else if (drafting && connected) {
    state = "listening";
    directLabel = "等待发送";
  } else if (feedback) {
    state = feedback === "stopped" ? "idle" : feedback;
    directLabel = feedback === "stopped" ? "已停止" : feedback === "confused" ? "回复失败，请重试" : "已回复";
  } else if (props.focused && connected) {
    state = "idle";
    directLabel = "今天想从哪一幕开始？";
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
            label={t("aiAssistant.waitingResponse")}
            directLabel={directLabel}
            activityLabel={activityLabel}
            indicator={
              <span className="shrink-0" data-piko-state={state}>
                <PikoBot state={state} size={28} />
              </span>
            }
          />
        </motion.div>
      )}
    </AnimatePresence>
  );
}

// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { AnimatePresence, motion } from "framer-motion";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { useReducedMotion } from "@/hooks/use-reduced-motion";
import { cn } from "@/lib/utils";

type WaitingPhase = "hidden" | "entering" | "idle" | "switching";

export function ActivityWave({
  className,
  active = true,
  variant = "waiting",
}: {
  className?: string;
  active?: boolean;
  variant?: "waiting" | "plan";
}) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        "flex size-3.5 shrink-0 items-center justify-center gap-[2px]",
        variant === "plan" && "text-foreground dark:text-white",
        className,
      )}
    >
      {[0, 1, 2].map((barIndex) => (
        <span
          key={barIndex}
          className={cn(
            "w-[2px] origin-center rounded-full bg-current",
            variant === "plan" && "scale-x-75",
            // Tint the fill while the animation controls opacity.
            variant === "plan" && active && "first:bg-current/60 even:bg-current/80",
            active
              ? "h-[9px] animate-[superchat-thinking-wave_2.2s_ease-in-out_infinite] motion-reduce:animate-none"
              : "first:h-1 first:opacity-45 even:h-[6.5px] even:opacity-65 last:h-[9px] last:opacity-80",
          )}
          style={active ? { animationDelay: `${barIndex * -240}ms` } : undefined}
        />
      ))}
    </span>
  );
}

function StatusLabel({ text }: { text: string }) {
  const reduced = useReducedMotion();
  if (reduced) return <span className="flex h-full items-center truncate">{text}</span>;
  return (
    <AnimatePresence initial={false}>
      <motion.span
        key={text}
        className="absolute inset-0 flex items-center truncate"
        initial={{ opacity: 0 }}
        animate={{ opacity: 1, transition: { delay: 0.12, duration: 0.28, ease: "easeInOut" } }}
        exit={{ opacity: 0, transition: { duration: 0.18, ease: "easeOut" } }}
      >
        {text}
      </motion.span>
    </AnimatePresence>
  );
}

export function ComposerWaitingStatus({
  label,
  activityLabel,
  indicator,
  directLabel,
  visible,
  variant = "default",
}: {
  label: string;
  activityLabel?: string | null;
  indicator?: ReactNode;
  /** Non-waiting feedback. An empty string displays just the decorative indicator. */
  directLabel?: string;
  visible: boolean;
  variant?: "default" | "freezone";
}) {
  const { t } = useTranslation();
  const waitingResponseOptions = t(
    variant === "freezone" ? "aiAssistant.freezoneWaitingResponses" : "aiAssistant.waitingResponses",
    { returnObjects: true },
  );
  const longWaitingLabel = t("aiAssistant.waitingLongResponse");
  const veryLongWaitingLabel = t("aiAssistant.waitingVeryLongResponse");
  const waitingLabels = Array.isArray(waitingResponseOptions)
    ? waitingResponseOptions.filter((item): item is string => typeof item === "string" && item.trim().length > 0)
    : [];
  const waitingLabelsKey = waitingLabels.join("\u0000");
  const [slotLabels, setSlotLabels] = useState<[string, string]>([label, ""]);
  const [activeSlot, setActiveSlot] = useState<0 | 1>(0);
  const [phase, setPhase] = useState<WaitingPhase>("hidden");
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const activeSlotRef = useRef<0 | 1>(0);
  const visibleSinceRef = useRef<number | null>(null);

  useEffect(() => {
    if (!visible) {
      visibleSinceRef.current = null;
      setElapsedSeconds(0);
      return;
    }
    if (visibleSinceRef.current === null) {
      visibleSinceRef.current = Date.now();
      setElapsedSeconds(0);
    }
    const updateElapsed = () => {
      if (visibleSinceRef.current === null) return;
      setElapsedSeconds(Math.max(0, Math.floor((Date.now() - visibleSinceRef.current) / 1000)));
    };
    const timer = window.setInterval(updateElapsed, 1_000);
    return () => window.clearInterval(timer);
  }, [visible]);

  useEffect(() => {
    if (!visible) {
      setPhase("hidden");
      return;
    }

      const liveActivityLabel = activityLabel?.trim() || "";
      const options = liveActivityLabel
        ? [liveActivityLabel]
        : waitingLabels.length > 0
          ? waitingLabels
          : [label];
      const reduceMotion =
        window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    const timers = new Set<number>();
    const schedule = (callback: () => void, delay: number) => {
      const timer = window.setTimeout(() => {
        timers.delete(timer);
        callback();
      }, delay);
      timers.add(timer);
    };

    const transitionTo = (next: string, onComplete: () => void) => {
      const incomingSlot: 0 | 1 = activeSlotRef.current === 0 ? 1 : 0;
      setSlotLabels((currentSlots) => {
        const updatedSlots: [string, string] = [...currentSlots];
        updatedSlots[incomingSlot] = next;
        return updatedSlots;
      });

      if (reduceMotion) {
        activeSlotRef.current = incomingSlot;
        setActiveSlot(incomingSlot);
        setPhase("idle");
        onComplete();
        return;
      }

      setPhase("switching");
      schedule(() => {
        activeSlotRef.current = incomingSlot;
        setActiveSlot(incomingSlot);
        setPhase("idle");
        onComplete();
      }, 440);
    };

    const timeline = liveActivityLabel
      ? [{ label: liveActivityLabel, delay: 0 }]
      : [
        { label: options[0] ?? label, delay: 350 },
        ...options.slice(1).map((option, index) => ({
          label: option,
          delay: index < 3 ? 3200 : 5000,
        })),
        { label: longWaitingLabel, delay: 5000 },
        { label: veryLongWaitingLabel, delay: 32000 },
      ];
    let timelineIndex = 0;

    const advanceTimeline = () => {
      const entry = timeline[timelineIndex];
      if (!entry) return;
      schedule(() => {
        if (timelineIndex === 0) {
          activeSlotRef.current = 0;
          setSlotLabels([entry.label, ""]);
          setActiveSlot(0);
          if (reduceMotion) {
            setPhase("idle");
            timelineIndex += 1;
            advanceTimeline();
          } else {
            setPhase("entering");
            schedule(() => setPhase("idle"), 100);
            schedule(() => {
              timelineIndex += 1;
              advanceTimeline();
            }, 280);
          }
        } else {
          transitionTo(entry.label, () => {
            timelineIndex += 1;
            advanceTimeline();
          });
        }
      }, entry.delay);
    };

    advanceTimeline();

    return () => {
      timers.forEach((timer) => window.clearTimeout(timer));
    };
  }, [activityLabel, label, longWaitingLabel, veryLongWaitingLabel, waitingLabelsKey, visible]);

  const liveActivityLabel = activityLabel?.trim() || "";
  const displayLabels = slotLabels.map((item) => {
    const normalized = item.replace(/[.。…\s]+$/u, "");
    if (variant !== "default" || !liveActivityLabel || elapsedSeconds < 10) return normalized;
    if (elapsedSeconds >= 45) {
      return t("aiAssistant.waitingStageVeryLong", {
        label: normalized.replace(/^正在/u, ""),
        seconds: elapsedSeconds,
      });
    }
    return t("aiAssistant.waitingStageElapsed", {
      label: normalized,
      seconds: elapsedSeconds,
    });
  }) as [string, string];
  const shown = directLabel !== undefined || (visible && (phase !== "hidden" || Boolean(indicator)));
  const immediate = directLabel ?? (indicator && phase === "hidden" ? liveActivityLabel || waitingLabels[0] || label : undefined);
  return (
    <div
      className={cn(
        "flex h-7 w-full items-center px-1 text-xs text-foreground/55 transition-[opacity,translate]",
        shown
          ? "translate-y-0 opacity-100 duration-[260ms] ease-out"
          : "pointer-events-none translate-y-[2px] opacity-0 duration-150 ease-in",
      )}
      aria-live="polite"
      aria-hidden={!shown || directLabel === ""}
      aria-label={shown ? immediate ?? displayLabels[activeSlot] : undefined}
    >
      {shown && (
        <span className="flex w-full max-w-[360px] min-w-0 items-center gap-2" aria-hidden="true">
          {indicator ?? (
            <ActivityWave
              className={cn(
                "h-3 text-foreground/40 transition-[opacity,scale] duration-200 motion-reduce:transition-none",
                phase === "entering" ? "scale-90 opacity-40" : "scale-100 opacity-100",
              )}
            />
          )}
          <span
            className={cn(
              "relative block h-[18px] min-w-0 flex-1 overflow-hidden whitespace-nowrap transition-[opacity,translate] duration-200 motion-reduce:transition-none",
              !indicator && phase === "entering" ? "translate-y-[2px] opacity-0" : "translate-y-0 opacity-100",
            )}
          >
            {immediate !== undefined ? <StatusLabel text={immediate} /> : displayLabels.map((slotLabel, slotIndex) => {
              const isActive = slotIndex === activeSlot;
              const isSwitching = phase === "switching";
              return (
                <span
                  key={slotIndex}
                  className={cn(
                    "absolute inset-x-0 top-0 flex h-[18px] items-center truncate will-change-transform",
                    isSwitching && "transition-[translate,opacity] duration-[360ms] ease-[cubic-bezier(0.4,0,0.2,1)] motion-reduce:transition-none",
                    isActive
                      ? isSwitching
                        ? "-translate-y-[18px] opacity-0"
                        : "translate-y-0 opacity-100"
                      : isSwitching
                        ? "translate-y-0 opacity-100 delay-[60ms]"
                        : "translate-y-[18px] opacity-0",
                  )}
                >
                  {slotLabel}
                </span>
              );
            })}
          </span>
        </span>
      )}
    </div>
  );
}

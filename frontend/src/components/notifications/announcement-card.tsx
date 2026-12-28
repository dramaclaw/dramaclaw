// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { Fragment, type ReactNode } from "react";
import { Bell, type LucideIcon } from "lucide-react";
import { NotificationDot } from "@/components/ui/notification-dot";
import { cn } from "@/lib/utils";
import styles from "./announcement-card.module.css";

const DAY_MS = 24 * 60 * 60 * 1000;
const ANNOUNCEMENT_AGE_THRESHOLD_MS = 30 * DAY_MS;

export type AnnouncementCardBodyToken = {
  kind: "text" | "hl" | "time";
  text: string;
};

export function AnnouncementCard({
  title,
  body,
  bodyTokens,
  publishedAt,
  locale,
  icon: Icon = Bell,
  unread = false,
  badge,
  actions,
}: {
  title: string;
  body: string;
  bodyTokens?: readonly AnnouncementCardBodyToken[];
  publishedAt?: string | null;
  locale: string;
  icon?: LucideIcon;
  unread?: boolean;
  badge?: ReactNode;
  actions?: ReactNode;
}) {
  const publishedOffset = publishedAt ? Date.parse(publishedAt) - Date.now() : NaN;
  const publishedLabel = formatRelativeTime(publishedOffset, locale);
  const isOlder = publishedOffset < -ANNOUNCEMENT_AGE_THRESHOLD_MS;

  return (
    <article className={cn(styles.card, isOlder && styles.older)}>
      <span className={styles.icon} aria-hidden="true">
        <Icon />
        {unread ? <NotificationDot className={styles.unreadDot} /> : null}
      </span>

      <div className={styles.content}>
        <div className={styles.header}>
          <div className={styles.titleGroup}>
            <h3 className={styles.title}>{title}</h3>
            {badge ? <span className={styles.badge}>{badge}</span> : null}
          </div>
          {publishedLabel ? (
            <time className={styles.publishedAt} dateTime={publishedAt ?? undefined}>
              {publishedLabel}
            </time>
          ) : null}
        </div>

        <p className={styles.body}>
          {bodyTokens
            ? bodyTokens.map((token, index) => {
                if (token.kind === "text") {
                  return <Fragment key={index}>{token.text}</Fragment>;
                }
                return (
                  <span
                    key={index}
                    className={token.kind === "time" ? styles.highlightTime : styles.highlight}
                  >
                    {token.text}
                  </span>
                );
              })
            : body}
        </p>

        {actions ? <div className={styles.actions}>{actions}</div> : null}
      </div>
    </article>
  );
}

// `Intl` knows far more locales than the UI ships translations for, so pass the
// resolved language straight through instead of collapsing everything that is
// not Chinese into English. A malformed tag throws, so fall back rather than
// take the notification list down with it.
function relativeTimeFormat(locale: string): Intl.RelativeTimeFormat {
  try {
    return new Intl.RelativeTimeFormat(locale || "en", { numeric: "auto" });
  } catch {
    return new Intl.RelativeTimeFormat("en", { numeric: "auto" });
  }
}

function formatRelativeTime(diffMs: number, locale: string): string | undefined {
  if (!Number.isFinite(diffMs)) return undefined;
  const absMs = Math.abs(diffMs);
  const rtf = relativeTimeFormat(locale);
  if (absMs < 60 * 60 * 1000) {
    return rtf.format(Math.round(diffMs / (60 * 1000)), "minute");
  }
  if (absMs < DAY_MS) {
    return rtf.format(Math.round(diffMs / (60 * 60 * 1000)), "hour");
  }
  return rtf.format(Math.round(diffMs / DAY_MS), "day");
}

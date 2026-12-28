// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useEffect, useRef, useState, type RefObject } from "react";
import { Dialog } from "@base-ui/react/dialog";
import { useTranslation } from "react-i18next";
import { Sparkles, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  AnnouncementCard as SharedAnnouncementCard,
  type AnnouncementCardBodyToken,
} from "@/components/notifications/announcement-card";
import {
  type Announcement,
  parseAnnouncementBody,
  pickAnnouncementText,
} from "@/components/login/cinematic/announcements";
import { useReleaseNotifications } from "@/lib/queries/release-notifications";
import {
  markUpgradeSeen,
  markUpgradeSkipped,
} from "@/lib/release-notification-state";

interface NotificationItem {
  id: string;
  title: string;
  body: string;
  bodyTokens?: AnnouncementCardBodyToken[];
  publishedAt?: string | null;
  actions?: React.ReactNode;
}

const PANEL_CLASS_NAME = "min-h-0 overflow-y-auto px-5 pb-3 pt-1";
const TAB_CLASS_NAME =
  "min-w-0 flex-initial whitespace-normal px-3 text-center leading-tight text-slate-400 hover:text-slate-100 data-active:text-white after:bg-cyan-300 dark:text-slate-400 dark:hover:text-slate-100 dark:data-active:text-white";

export function NotificationDrawer({
  open,
  onOpenChange,
  returnFocus,
  onUpgradeStateChange,
  announcements = [],
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  returnFocus?: RefObject<HTMLButtonElement | null>;
  onUpgradeStateChange?: () => void;
  announcements?: Announcement[];
}) {
  const { t, i18n } = useTranslation();
  const locale = i18n.resolvedLanguage ?? i18n.language;
  const releaseNotifications = useReleaseNotifications(locale);
  const feed = releaseNotifications.data?.data;
  const currentVersion = feed?.current_tag ?? feed?.current_version;
  const highlights = feed?.current_items ?? [];
  const [activeTab, setActiveTab] = useState("announcements");
  const announcementTabRef = useRef<HTMLButtonElement>(null);
  const notifications = buildNotifications({
    announcements,
    latestTag: feed?.latest_tag ?? null,
    updateAvailable: feed?.update_available ?? false,
    releaseUrl: feed?.release_url ?? null,
    publishedAt: feed?.latest_published_at ?? null,
    locale,
    t,
    onSkip: () => {
      markUpgradeSkipped(feed?.latest_tag);
      onUpgradeStateChange?.();
    },
  });

  useEffect(() => {
    if (open) setActiveTab("announcements");
  }, [open]);

  useEffect(() => {
    if (!open || !feed?.update_available || !feed.latest_tag) return;
    if (markUpgradeSeen(feed.latest_tag)) onUpgradeStateChange?.();
  }, [feed?.latest_tag, feed?.update_available, onUpgradeStateChange, open]);

  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Backdrop
          className="fixed inset-0 z-[70] bg-black/60 transition-opacity duration-[var(--duration-base)] ease-[var(--ease-out-quint)] data-starting-style:opacity-0 data-ending-style:opacity-0 motion-reduce:transition-none"
        />
        <Dialog.Popup
          initialFocus={announcementTabRef}
          finalFocus={returnFocus}
          className="fixed inset-y-0 right-0 z-[70] flex w-[460px] max-w-[calc(100vw-20px)] flex-col border-l border-white/[0.08] bg-[#111113]/92 text-slate-100 shadow-[-24px_0_60px_rgba(0,0,0,0.34)] backdrop-blur-md transition-transform duration-[var(--duration-base)] ease-[var(--ease-out-quint)] data-starting-style:translate-x-full data-ending-style:translate-x-full motion-reduce:transition-none"
        >
          <header className="flex h-[54px] shrink-0 items-end justify-between px-5 pb-1.5">
            <Dialog.Title className="text-[20px] font-semibold tracking-normal text-white">
              {t("notifications.title")}
            </Dialog.Title>
            <Dialog.Close
              aria-label={t("notifications.close")}
              render={
                <Button
                  variant="ghost"
                  size="icon-sm"
                  className="size-8 rounded-full text-slate-300 hover:bg-white/[0.06] hover:text-white"
                />
              }
            >
              <X className="size-4" />
            </Dialog.Close>
          </header>

          <Tabs value={activeTab} onValueChange={setActiveTab} className="min-h-0 flex-1 gap-3">
            <TabsList
              aria-label={t("notifications.title")}
              variant="line"
              className="mx-5 w-auto shrink-0 justify-start border-b border-white/10 p-0"
            >
              <TabsTrigger ref={announcementTabRef} value="announcements" className={TAB_CLASS_NAME}>
                {t("notifications.announcements")}
              </TabsTrigger>
              <TabsTrigger value="highlights" className={TAB_CLASS_NAME}>
                {t("notifications.highlights")}
              </TabsTrigger>
            </TabsList>

            <TabsContent value="announcements" className={PANEL_CLASS_NAME} keepMounted>
              <div className="space-y-4">
                {notifications.length > 0 ? (
                  notifications.map(({ id, ...item }) => (
                    <SharedAnnouncementCard key={id} {...item} locale={locale} />
                  ))
                ) : (
                  <p className="px-2 py-6 text-[13px] leading-5 text-slate-400">
                    {t("notifications.empty")}
                  </p>
                )}
              </div>
            </TabsContent>
            <TabsContent value="highlights" className={PANEL_CLASS_NAME} keepMounted>
              {highlights.length > 0 ? (
                <div className="space-y-4">
                  {currentVersion ? (
                    <p className="text-xs font-medium text-slate-400">
                      {t("notifications.currentVersion", { version: currentVersion })}
                    </p>
                  ) : null}
                  {highlights.map((item) => (
                    <SharedAnnouncementCard
                      key={item.id}
                      title={item.title}
                      body={item.body}
                      locale={locale}
                      icon={Sparkles}
                    />
                  ))}
                </div>
              ) : (
                <p className="px-2 py-6 text-[13px] leading-5 text-slate-400">
                  {t(releaseNotifications.isLoading ? "common.loading" : "notifications.noHighlights")}
                </p>
              )}
            </TabsContent>
          </Tabs>
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function buildNotifications({
  announcements,
  latestTag,
  updateAvailable,
  releaseUrl,
  publishedAt,
  locale,
  t,
  onSkip,
}: {
  announcements: Announcement[];
  latestTag: string | null;
  updateAvailable: boolean;
  releaseUrl: string | null;
  publishedAt: string | null;
  locale: string;
  t: (key: string, options?: Record<string, string>) => string;
  onSkip: () => void;
}): NotificationItem[] {
  const rows: NotificationItem[] = [];
  for (const announcement of announcements) {
    const text = pickAnnouncementText(announcement, locale);
    const bodyTokens = parseAnnouncementBody(text.body);
    rows.push({
      id: `announcement:${announcement.id}`,
      title: text.title,
      body: bodyTokens.map((token) => token.text).join(""),
      bodyTokens,
      publishedAt: announcement.publishedAt,
    });
  }

  if (updateAvailable && latestTag) {
    rows.push({
      id: `release-upgrade:${latestTag}`,
      title: t("notifications.upgrade.title", { version: latestTag }),
      body: t("notifications.upgrade.body"),
      publishedAt,
      actions: (
        <>
          {releaseUrl ? (
            <a
              className="rounded-[6px] border border-white/10 px-2 py-1 text-[11px] font-medium leading-none text-cyan-100 transition-colors hover:bg-white/[0.06]"
              href={releaseUrl}
              target="_blank"
              rel="noreferrer"
            >
              {t("notifications.upgrade.open")}
            </a>
          ) : null}
          <button
            type="button"
            className="rounded-[6px] px-2 py-1 text-[11px] font-medium leading-none text-slate-400 transition-colors hover:bg-white/[0.06] hover:text-slate-100"
            onClick={onSkip}
          >
            {t("notifications.upgrade.skip")}
          </button>
        </>
      ),
    });
  }

  return rows;
}

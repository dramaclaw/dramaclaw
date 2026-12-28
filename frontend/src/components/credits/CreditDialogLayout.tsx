// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useEffect, useRef, type ReactNode, type RefObject } from "react";
import type { LucideIcon } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { CreditSparkIcon } from "@/components/credits/credit-visual";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import { useAuthStore } from "@/stores/auth-store";

export interface CreditDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onOpenChangeComplete?: (open: boolean) => void;
  returnFocus?: RefObject<HTMLButtonElement | null>;
}

type CreditNavItem<T extends string> = { tab: T; icon: LucideIcon };

function titleKey(tab: string): string {
  return tab === "subscriptions" ? "subscriptions.title" : `credits.centerModal.tabs.${tab}`;
}

export function CreditDialogLayout<T extends string>({
  open,
  onOpenChange,
  onOpenChangeComplete,
  returnFocus,
  activeTab,
  tabs,
  onTabChange,
  balance,
  balanceAccount,
  mobileFooter,
  size = "wide",
  showHorizontalDividers = true,
  focusActiveTab = false,
  children,
}: CreditDialogProps & {
  activeTab: T;
  tabs: readonly CreditNavItem<T>[];
  onTabChange: (tab: T) => void;
  balance?: string;
  balanceAccount?: string;
  mobileFooter?: ReactNode;
  size?: "compact" | "wide";
  showHorizontalDividers?: boolean;
  focusActiveTab?: boolean;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const displayName = useAuthStore((state) => state.displayName ?? state.username) ?? t("credits.centerModal.account");
  const avatarUrl = useAuthStore((state) => state.avatarUrl);
  const currentMenu = useRef<HTMLButtonElement>(null);
  const content = useRef<HTMLDivElement>(null);
  useEffect(() => {
    currentMenu.current?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
    if (content.current) content.current.scrollTop = 0;
  }, [activeTab, open]);

  return (
    <Dialog open={open} onOpenChange={onOpenChange} onOpenChangeComplete={onOpenChangeComplete}>
      <DialogContent
        className={cn(
          "max-h-[calc(100dvh-2rem)] max-w-none grid-cols-1 grid-rows-[auto_auto_minmax(0,1fr)] gap-0 overflow-hidden rounded-xl border border-white/10 bg-[#0d0f13] p-0 text-white shadow-2xl sm:max-w-none md:grid-cols-[200px_minmax(0,1fr)] md:grid-rows-[auto_minmax(0,1fr)]",
          mobileFooter && "max-lg:grid-rows-[auto_auto_minmax(0,1fr)_auto] md:max-lg:grid-rows-[auto_minmax(0,1fr)_auto]",
          size === "compact"
            ? "h-[min(680px,calc(100dvh-2rem))] w-[min(1200px,calc(100vw-2rem))]"
            : "h-[min(780px,calc(100dvh-2rem))] w-[min(1380px,calc(100vw-2rem))]",
        )}
        overlayClassName="bg-black/60 backdrop-blur-sm"
        initialFocus={focusActiveTab ? currentMenu : undefined}
        finalFocus={returnFocus}
      >
        <header className={cn(
          "flex items-center justify-between gap-3 px-5 py-4 pr-14 md:col-start-2 md:row-start-1 md:px-7 md:pr-14",
          showHorizontalDividers && "border-b border-white/8",
        )}>
          <div className="min-w-0">
            <DialogTitle className="text-lg font-semibold leading-tight">{t(titleKey(activeTab))}</DialogTitle>
            <DialogDescription className="mt-1 text-xs text-white/55">
              {t(activeTab === "subscriptions" ? "subscriptions.intro" : `credits.centerModal.descriptions.${activeTab}`)}
            </DialogDescription>
          </div>
          <div className="flex max-w-[38%] shrink-0 flex-col items-end md:hidden">
            <span className="text-xs text-white/60">{t("credits.availableBalance")}</span>
            <span className="max-w-full truncate text-sm font-semibold tabular-nums">{balance ?? "—"}</span>
          </div>
        </header>

        <aside className="contents md:col-start-1 md:row-span-full md:flex md:min-h-0 md:flex-col md:border-r md:border-white/8 md:bg-white/[0.035] md:px-3 md:py-5">
          <div className="hidden shrink-0 pb-5 md:block">
            <div className="flex min-w-0 items-center gap-2.5 px-1">
              <Avatar>
                {avatarUrl ? <AvatarImage src={avatarUrl} alt="" /> : null}
                <AvatarFallback>{Array.from(displayName)[0]?.toUpperCase()}</AvatarFallback>
              </Avatar>
              <span className="truncate text-sm font-semibold" title={displayName}>{displayName}</span>
            </div>
            <div className="mt-3 rounded-sm bg-white/5 p-3">
              <span className="block text-xs text-white/65">{t("credits.availableBalance")}</span>
              <div className="mt-1 flex items-center gap-1.5">
                <CreditSparkIcon className="size-4 shrink-0" />
                <span className="min-w-0 text-lg font-semibold tabular-nums wrap-break-word">{balance ?? "—"}</span>
              </div>
              {balanceAccount ? <p className="mt-1 truncate text-xs text-white/65" title={balanceAccount}>{balanceAccount}</p> : null}
            </div>
          </div>
          <nav
            aria-label={t("credits.centerTitle")}
            className={cn(
              "ui-scrollbar flex min-w-0 gap-1 overflow-auto px-4 py-2 md:min-h-0 md:flex-col md:p-0",
              showHorizontalDividers && "border-b border-white/8 md:border-0",
            )}
          >
            {tabs.map(({ tab, icon: Icon }) => (
              <button
                key={tab}
                type="button"
                ref={tab === activeTab ? currentMenu : undefined}
                aria-current={tab === activeTab ? "true" : undefined}
                onClick={() => onTabChange(tab)}
                className={cn(
                  "relative flex h-11 shrink-0 items-center gap-2.5 rounded-[8px] px-3 text-left text-xs whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-primary md:h-10 md:text-sm",
                  activeTab === tab
                    ? "bg-primary/14 text-white"
                    : "text-white/65 hover:bg-white/5 hover:text-white",
                )}
              >
                <Icon className={cn("hidden size-4 shrink-0 md:block", activeTab === tab && "text-primary")} strokeWidth={1.75} aria-hidden="true" />
                {t(titleKey(tab))}
              </button>
            ))}
          </nav>
        </aside>

        <div ref={content} className="ui-scrollbar min-h-0 min-w-0 overflow-y-auto p-5 md:col-start-2 md:row-start-2 md:p-7">
          {children}
        </div>
        {mobileFooter ? (
          <div className="row-start-4 bg-[#0d0f13] px-5 pt-2 pb-4 md:col-start-2 md:row-start-3 lg:hidden">
            {mobileFooter}
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

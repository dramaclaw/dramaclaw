// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useTranslation } from "react-i18next";
import { ChevronRight } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { CREDIT_PANEL_CLASS, CREDIT_VALUE_CLASS, CreditSparkIcon } from "@/components/credits/credit-visual";
import promotionStyles from "@/components/credits/CreditPromotionCard.module.css";
import interactionStyles from "@/components/credits/CreditInteraction.module.css";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useCreditSummary } from "@/lib/queries/credits";
import { isCeRuntime } from "@/lib/runtime-config";
import { cn } from "@/lib/utils";
import { useAuthStore } from "@/stores/auth-store";

import { CreditDetailsDialog, CreditRechargeDialog, type CreditDetailsTab, type CreditRechargeTab } from "@/components/credits/CreditCenterDialog";
import { surfaceAccess, useProductSurfaces } from "@/lib/queries/product-surfaces";
import { consumeCreditCenterReturn, type CheckoutDraft } from "@/lib/payment-navigation";

import entryStyles from "./header-entry.module.css";

type CreditDestination =
  | { kind: "recharge"; tab: CreditRechargeTab; draft?: CheckoutDraft }
  | { kind: "details"; tab: CreditDetailsTab; billNumber?: string | null };

function formatFullCredits(value: number, language: string): string {
  return new Intl.NumberFormat(language, { maximumFractionDigits: 0 }).format(value);
}

export function CreditBalanceBadge() {
  // Keep hooks unconditional; disable requests in CE and when signed out.
  const ce = isCeRuntime();
  const { t, i18n } = useTranslation();
  const [open, setOpen] = useState(false);
  const [centerOpen, setCenterOpen] = useState(false);
  const [destination, setDestination] = useState<CreditDestination | null>(null);
  const badgeRef = useRef<HTMLButtonElement>(null);
  const openTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pinnedRef = useRef(false);
  const closeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const username = useAuthStore((s) => s.username);
  const summaryQuery = useCreditSummary(Boolean(username) && !ce);
  const productSurfaces = useProductSurfaces(Boolean(username) && !ce);
  const paymentAvailable = productSurfaces.isPending
    ? undefined
    : surfaceAccess(productSurfaces.data, "payment")?.available ?? false;
  const summary = summaryQuery.data?.data;
  // Auth may describe a different wallet; never use it as a loading fallback.
  const balance = summary?.balance;
  const language = i18n?.resolvedLanguage ?? i18n?.language ?? "en";

  useEffect(
    () => () => {
      if (openTimerRef.current) clearTimeout(openTimerRef.current);
      if (closeTimerRef.current !== null) {
        clearTimeout(closeTimerRef.current);
      }
    },
    [],
  );

  useEffect(() => {
    if (ce || !username) return;
    const requested = consumeCreditCenterReturn();
    if (!requested) return;
    setDestination(requested);
    setCenterOpen(true);
  }, [ce, username]);

  if (ce || !username) return null;

  const cancelScheduledClose = () => {
    if (closeTimerRef.current !== null) {
      clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
  };

  const openPanel = () => {
    if (openTimerRef.current) clearTimeout(openTimerRef.current);
    openTimerRef.current = null;
    cancelScheduledClose();
    if (!open) void summaryQuery.refetch();
    setOpen(true);
  };

  const scheduleOpenPanel = () => {
    cancelScheduledClose();
    if (openTimerRef.current) clearTimeout(openTimerRef.current);
    openTimerRef.current = setTimeout(openPanel, 100);
  };

  const scheduleClosePanel = () => {
    if (openTimerRef.current) clearTimeout(openTimerRef.current);
    openTimerRef.current = null;
    if (pinnedRef.current) return;
    cancelScheduledClose();
    closeTimerRef.current = setTimeout(() => {
      setOpen(false);
      closeTimerRef.current = null;
    }, 180);
  };

  const openCredits = (nextDestination: CreditDestination) => {
    if (openTimerRef.current) clearTimeout(openTimerRef.current);
    openTimerRef.current = null;
    pinnedRef.current = false;
    cancelScheduledClose();
    setOpen(false);
    setDestination(nextDestination);
    setCenterOpen(true);
  };

  const creditDialog = {
    open: centerOpen,
    onOpenChange: setCenterOpen,
    onOpenChangeComplete: (nextOpen: boolean) => {
      if (!nextOpen) setDestination(null);
    },
    paymentAvailable,
    returnFocus: badgeRef,
  };

  return (
    <>
      <span aria-hidden="true" className={entryStyles.separator} />
      <Popover
        modal={false}
        open={open}
        onOpenChange={(nextOpen) => {
          if (openTimerRef.current) clearTimeout(openTimerRef.current);
          cancelScheduledClose();
          pinnedRef.current = nextOpen;
          if (nextOpen && !open) void summaryQuery.refetch();
          setOpen(nextOpen);
        }}
      >
        <PopoverTrigger
          render={
            <button
              ref={badgeRef}
              type="button"
              className={`${entryStyles.trigger} group/credits ml-1 flex h-9 min-w-0 items-center gap-1 rounded-md px-1 text-sm font-medium text-muted-foreground outline-none focus-visible:outline-none focus-visible:ring-0 focus-visible:shadow-none`}
              aria-label={t("credits.openPanel")}
              onMouseEnter={scheduleOpenPanel}
              onMouseLeave={scheduleClosePanel}
            />
          }
        >
          <span className="flex shrink-0 items-center">
            <CreditSparkIcon className="size-[17px]" />
          </span>
          <span
            data-credit-value
            className={cn(
              "shrink-0 whitespace-nowrap text-[12px] leading-none tabular-nums",
              CREDIT_VALUE_CLASS,
            )}
          >
            {balance === undefined ? "--" : formatFullCredits(balance, language)}
          </span>
        </PopoverTrigger>
        <PopoverContent
          initialFocus={() => pinnedRef.current}
          finalFocus={() => pinnedRef.current}
          align="end"
          sideOffset={8}
          className={`${entryStyles.panel} w-[330px] overflow-hidden p-0`}
          onMouseEnter={openPanel}
          onMouseLeave={scheduleClosePanel}
        >
          <div className="px-4 pb-2.5 pt-3.5">
            <div className="flex items-center justify-between">
              <div className="text-xs font-semibold">{t("credits.availableBalance")}</div>
              <div className="-my-1 flex items-center gap-3 text-xs font-medium">
                <button
                  type="button"
                  onClick={() => openCredits({ kind: "details", tab: "usage" })}
                  className="h-6 text-white/65 outline-none transition-colors hover:text-white focus:outline-none focus:shadow-none focus:ring-0 focus-visible:outline-none focus-visible:shadow-none focus-visible:ring-0"
                >
                  {t("credits.details")}
                </button>
                {paymentAvailable ? (
                  <button
                    type="button"
                    onClick={() => openCredits({ kind: "recharge", tab: "custom" })}
                    className="h-6 rounded-[6px] bg-primary/15 px-2 text-[color:color-mix(in_oklab,var(--primary)_82%,white)] transition-colors hover:bg-primary/25 active:bg-primary/30 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
                  >
                    {t("credits.centerModal.tabs.custom")}
                  </button>
                ) : null}
              </div>
            </div>
            <div className="mt-3 flex items-center gap-1.5">
              <CreditSparkIcon className="size-5" />
              <span className="text-2xl font-semibold tabular-nums">
                {balance === undefined ? "--" : formatFullCredits(balance, language)}
              </span>
            </div>
          </div>

          <div className="grid grid-cols-3 gap-2 px-4 pb-4 pt-1.5">
            {[
              ["earned", summary?.earned],
              ["spent", summary?.spent],
              ["refunded", summary?.refunded],
            ].map(([key, value]) => (
              <div key={String(key)} className={cn(interactionStyles.subtleHover,
                "rounded-sm bg-white/[0.075] px-3 py-2.5")}>
                <div className="text-[10px] font-medium text-white/58">{t(`credits.${key}`)}</div>
                <div className="mt-1 text-sm font-semibold tabular-nums text-white/95">
                  {typeof value === "number" ? formatFullCredits(value, language) : "--"}
                </div>
              </div>
            ))}
          </div>

          {summary && summary.promotion_count > 0 ? (
            <div className="px-4 pb-4">
              <button
                type="button"
                onClick={() => openCredits({ kind: "details", tab: "benefits" })}
                className={cn(
                  CREDIT_PANEL_CLASS, promotionStyles.entryCard, interactionStyles.subtleHover,
                  "flex min-h-18 w-full items-center justify-between gap-2 rounded-sm px-3 py-2.5 text-left text-white focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary",
                )}
              >
                <span className="min-w-0 max-w-[65%] break-words">
                  <span className="block text-sm font-semibold">{t("credits.promotions")}</span>
                  <span className="mt-0.5 block text-xs leading-4 text-white/75">
                    {t("credits.promotionCount", { count: summary.promotion_count })}
                  </span>
                </span>
                <ChevronRight className="size-4 shrink-0 text-white/75" aria-hidden="true" />
              </button>
            </div>
          ) : null}
        </PopoverContent>
      </Popover>
      {destination?.kind === "details" ? (
        <CreditDetailsDialog {...creditDialog} initialTab={destination.tab}
          billNumber={destination.billNumber} />
      ) : destination?.kind === "recharge" ? (
        <CreditRechargeDialog {...creditDialog} initialTab={destination.tab} draft={destination.draft}
          onViewOrders={() => openCredits({ kind: "details", tab: "orders" })} />
      ) : null}
    </>
  );
}

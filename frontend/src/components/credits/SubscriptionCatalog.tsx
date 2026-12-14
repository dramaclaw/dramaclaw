// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";
import { EnterprisePlanPanel } from "./EnterprisePlanPanel";
import type {
  SubscriptionPlan,
  SubscriptionPlanGroup,
} from "@/lib/queries/subscriptions";
import {
  PricingCard,
  PricingCardPrice,
  PricingCardDetails,
  PricingCardNote,
  PricingCardAction,
  pricingCatalogActionClass,
  pricingCatalogCardClass,
} from "./PricingCard";

type BillingPeriod = 1 | 3 | 12;
const periods: BillingPeriod[] = [1, 3, 12];
export function SubscriptionCatalog({
  groups,
  disabled,
  onSelect,
  loaded = true,
  currentPlan = null,
  resume,
}: {
  groups: SubscriptionPlanGroup[];
  disabled: boolean;
  onSelect: (plan: SubscriptionPlan) => void;
  loaded?: boolean;
  resume?: { planId: string; planVersion: number };
  currentPlan?: { plan_id?: string; version?: number } | null;
}) {
  const { t, i18n } = useTranslation();
  const [period, setPeriod] = useState<BillingPeriod | "all" | null>(null);
  const [tiers, setTiers] = useState<Record<string, number>>({});
  const restoredPlan = groups.flatMap((group) => group.options)
    .find((plan) => plan.plan_id === resume?.planId && plan.version === resume.planVersion);
  const availablePeriods = periods.filter((months) =>
    groups.some((g) => g.options.some((o) => o.billing_months === months)),
  );
  const commonPeriods = availablePeriods.filter((months) =>
    groups.every((g) => g.options.some((o) => o.billing_months === months)),
  );
  // Old catalogs may contain a monthly-only, quarterly-only and yearly-only card.
  // Show their actual offers together, without inventing prices for missing periods.
  const showAllPeriods =
    availablePeriods.length > 1 && commonPeriods.length === 0;
  const defaultPeriod = restoredPlan?.billing_months ?? (showAllPeriods
    ? "all"
    : (commonPeriods[0] ?? availablePeriods[0]));
  const selectedPeriod =
    period === "all" && showAllPeriods
      ? "all"
      : typeof period === "number" && availablePeriods.includes(period)
        ? period
        : defaultPeriod;
  const visibleGroups =
    selectedPeriod === "all"
      ? groups
      : groups.filter((g) =>
          g.options.some((o) => o.billing_months === selectedPeriod),
        );
  const money = (amount: number) =>
    new Intl.NumberFormat(i18n.language, {
      style: "currency",
      currency: "CNY",
      minimumFractionDigits: 0,
    }).format(amount / 100);
  const tabs = showAllPeriods
    ? ["all" as const, ...availablePeriods]
    : availablePeriods;
  return (
    <section className="@container space-y-4" aria-label={t("subscriptions.catalog")}>
      {resume && loaded && !restoredPlan ? (
        <p role="status" className="text-sm text-amber-200">{t("subscriptionCheckout.planChanged")}</p>
      ) : null}
      {tabs.length > 0 ? (
        <Tabs value={selectedPeriod} onValueChange={(value) => setPeriod(value as BillingPeriod | "all")} className="gap-4">
          <TabsList aria-label={t("subscriptions.billingPeriod")}
            className="mx-auto w-fit max-w-full gap-0.5 rounded-full bg-white/[0.065] p-0.5 group-data-horizontal/tabs:h-auto">
            {tabs.map((months) => (
              <TabsTrigger key={months} value={months}
                className="h-auto min-h-8 min-w-0 basis-14 rounded-full px-1.5 text-center text-xs whitespace-normal text-white/65 hover:text-white data-active:bg-white/12 data-active:text-white dark:text-white/65 dark:data-active:border-transparent dark:data-active:bg-white/12 dark:data-active:text-white sm:min-w-20 sm:px-3 sm:text-sm">
                {t(months === "all" ? "subscriptions.allPeriods" : `subscriptions.billingPeriodLabels.${months}`)}
              </TabsTrigger>
            ))}
          </TabsList>
          <TabsContent value={selectedPeriod} className="grid gap-4 @[480px]:grid-cols-2 @[768px]:grid-cols-3">
            {visibleGroups.map((group) => {
              const billingPeriod =
                selectedPeriod === "all"
                  ? availablePeriods.find((months) =>
                      group.options.some((o) => o.billing_months === months),
                    )
                  : selectedPeriod;
              const options = group.options
                .filter((o) => o.billing_months === billingPeriod)
                .sort((a, b) => a.credits_per_month - b.credits_per_month);
              const selectedCredits = tiers[group.group_id];
              const selectedIndex = Math.max(0, options.findIndex((option) =>
                selectedCredits === undefined ? option === restoredPlan : option.credits_per_month === selectedCredits));
              const plan = options[selectedIndex];
              const offer =
                plan?.offers.find((o) => o.available !== false) ??
                plan?.offers[0];
              if (!plan || !offer) return null;
              const availableOffers = plan.offers.filter((item) => item.available !== false);
              const canBuy = availableOffers.length > 0;
              const first = offer.first_amount_minor ?? offer.amount_minor;
              const comparable = canBuy && availableOffers.every((item) =>
                item.payment_method !== "dodo" && item.amount_minor === offer.amount_minor
                && (item.first_amount_minor ?? item.amount_minor) === first);
              const hasIntro = comparable && first !== offer.amount_minor;
              const isCurrent = currentPlan?.plan_id === plan.plan_id &&
                currentPlan.version === plan.version;
              return (
                <PricingCard
                  key={group.group_id}
                  name={group.name}
                  description={group.description}
                  badge={group.badge}
                  tone={group.badge ? "primary" : undefined}
                  className={cn(pricingCatalogCardClass, group.badge && "hover:border-primary/50")}
                >
                  <PricingCardPrice
                    className="mt-4"
                    unit={t(`subscriptions.billingPeriodLabels.${plan.billing_months}`)}
                    caption={hasIntro ? t("subscriptions.catalogIntroLabel", { cycles: plan.intro_cycles || 1 })
                      : t(comparable ? "subscriptions.periodPaymentLabel" : "subscriptions.catalogReferencePrice")}
                  >
                    {money(comparable ? first : offer.amount_minor)}
                  </PricingCardPrice>
                  {comparable ? (
                    <div className="mt-2 space-y-1 text-xs leading-4">
                      <p className="text-white/75">{t(`subscriptions.billingTotal.${plan.billing_months}`, { price: money(offer.amount_minor) })}</p>
                      {plan.billing_months > 1 ? (
                        <p className="text-white/55">{t("subscriptions.catalogMonthly", {
                          price: money(offer.amount_minor / plan.billing_months),
                        })}</p>
                      ) : null}
                    </div>
                  ) : null}
                  <div className={cn(options.length > 1 && "mt-3")}>
                    {options.length > 1 && (
                      <>
                        <div className="flex justify-between gap-2 text-[11px] text-white/35">
                          {options.map((o) => (
                            <span
                              key={o.plan_id}
                              className={cn(
                                o === plan && "font-semibold text-white/80",
                              )}
                            >
                              {o.credits_per_month.toLocaleString(i18n.language)}
                            </span>
                          ))}
                        </div>
                        <input
                          type="range"
                          min={0}
                          max={options.length - 1}
                          step={1}
                          value={selectedIndex}
                          aria-label={t("subscriptions.chooseTier", {
                            name: group.name,
                          })}
                          aria-valuetext={t("subscriptions.monthlyCredits", {
                            credits: plan.credits_per_month,
                          })}
                          onChange={(e) =>
                            setTiers({
                              ...tiers,
                              [group.group_id]:
                                options[Number(e.target.value)].credits_per_month,
                            })
                          }
                          className="mt-2 h-1.5 w-full cursor-pointer accent-primary"
                        />
                      </>
                    )}
                  </div>
                  <PricingCardDetails className="mt-5 space-y-3 p-3.5">
                    <div>
                      <dt className="text-xs text-white/70">{t("subscriptions.periodCredits")}</dt>
                      <dd className="mt-1 text-xl font-semibold tabular-nums">{(plan.credits_per_month * plan.billing_months).toLocaleString(i18n.language)}</dd>
                    </div>
                    <div className="space-y-1.5 text-xs text-white/70">
                      <div className="flex flex-wrap justify-between gap-x-2">
                        <dt>{t("subscriptions.creditsLabel")}</dt>
                        <dd className="tabular-nums">{plan.credits_per_month.toLocaleString(i18n.language)}</dd>
                      </div>
                      <div className="flex flex-wrap justify-between gap-x-2">
                        <dt>{t("subscriptions.grantLabel")}</dt>
                        <dd>{t(`subscriptions.grantModeShort.${plan.grant_mode}`)}</dd>
                      </div>
                    </div>
                  </PricingCardDetails>
                  <PricingCardNote className="mt-auto pt-4 pb-4">
                    {t("subscriptions.renewalNote")}
                  </PricingCardNote>
                  <PricingCardAction className={cn(pricingCatalogActionClass, "mt-0",
                    group.badge && "bg-primary/80 text-primary-foreground hover:bg-primary/95")}
                    disabled={disabled || !canBuy || isCurrent}
                    onClick={() => onSelect(plan)}
                  >
                    {t(
                      isCurrent
                        ? "subscriptions.currentPlan"
                        : canBuy
                        ? "subscriptions.catalogCheckout"
                        : "subscriptions.periodUnavailable",
                    )}
                  </PricingCardAction>
                </PricingCard>
              );
            })}
          </TabsContent>
        </Tabs>
      ) : loaded && !groups.length ? (
        <p className="text-sm text-muted-foreground">{t("subscriptions.noPlans")}</p>
      ) : null}
      <EnterprisePlanPanel />
    </section>
  );
}

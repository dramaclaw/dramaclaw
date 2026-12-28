// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { Collapsible } from "@base-ui/react/collapsible";
import {
  BarChart3,
  ChevronRight,
  CircleHelp,
  Gift,
  History,
  ReceiptText,
  Sparkles,
  WalletCards,
} from "lucide-react";
import { useId, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { CREDIT_PANEL_CLASS, CREDIT_SECONDARY_ACTION_CLASS, creditPackageTier, formatCreditPromotionLabel } from "@/components/credits/credit-visual";
import {
  creditOrgOf,
  creditScopeOf,
  type CreditPromotion,
  useCreditPromotions,
  useCreditSummary,
} from "@/lib/queries/credits";
import {
  normalizeWholeCnyCredits,
  wholeCnyRechargeBounds,
} from "@/lib/custom-recharge";
import {
  CHECKOUT_DRAFT_KEY,
  CHECKOUT_RETURN_KEY,
  clearPaymentAttempt,
  readCheckoutDraft,
  PAYMENT_RETURN_ORDER_ID_KEY,
  PAYMENT_RETURN_ORDER_KEY,
  type CheckoutDraft,
  type RechargeDraft,
} from "@/lib/payment-navigation";
import {
  type CustomRechargeConfig,
  type RechargePackage,
  useCustomRechargeConfig,
  useRechargeOrders,
  useRechargePackages,
} from "@/lib/queries/payments";
import { cn } from "@/lib/utils";
import { PricingCard, PricingCardPrice, PricingCardDetails, PricingCardNote, PricingCardAction, pricingCatalogActionClass, pricingCatalogCardClass } from "./PricingCard";
import { SubscriptionPanel } from "@/components/credits/SubscriptionPanel";
import { SubscriptionBenefits } from "@/components/credits/SubscriptionBenefits";
import { CreditDialogLayout, type CreditDialogProps } from "@/components/credits/CreditDialogLayout";
import { BillingOrdersTab } from "@/components/credits/BillingOrdersTab";
import { useMembership } from "@/lib/queries/subscriptions";
import { CreditUsageTab } from "./CreditUsageTab";
import { CreditDetailsState } from "./CreditDetailsUI";
import promotionStyles from "./CreditPromotionCard.module.css";
import interactionStyles from "./CreditInteraction.module.css";

function formatNumber(value: number, language: string): string {
  return new Intl.NumberFormat(language, { maximumFractionDigits: 0 }).format(value);
}

function formatMoney(cents: number, language: string, currency = "CNY"): string {
  return new Intl.NumberFormat(language, {
    style: "currency",
    currency,
    minimumFractionDigits: 0,
  }).format(cents / 100);
}

function formatDate(value: string, language: string): string {
  return new Intl.DateTimeFormat(language, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date(value));
}

function beginCheckout(draft: RechargeDraft): void {
  clearPaymentAttempt();
  sessionStorage.removeItem(PAYMENT_RETURN_ORDER_ID_KEY);
  sessionStorage.removeItem(PAYMENT_RETURN_ORDER_KEY);
  sessionStorage.removeItem("dramaclaw-subscription-return");
  sessionStorage.setItem(CHECKOUT_DRAFT_KEY, JSON.stringify(draft));
  sessionStorage.setItem(
    CHECKOUT_RETURN_KEY,
    `${window.location.pathname}${window.location.search}`,
  );
  window.location.assign("/checkout");
}

const rechargeTabs = [
  { tab: "custom", icon: WalletCards },
  { tab: "packages", icon: Gift },
  { tab: "subscriptions", icon: History },
  { tab: "help", icon: CircleHelp },
] as const;

const detailsTabs = [
  { tab: "usage", icon: BarChart3 },
  { tab: "orders", icon: ReceiptText },
  { tab: "benefits", icon: Sparkles },
] as const;

export type CreditRechargeTab = typeof rechargeTabs[number]["tab"];
export type CreditDetailsTab = typeof detailsTabs[number]["tab"];

export function CreditRechargeDialog({
  initialTab = "custom",
  paymentAvailable,
  draft,
  onViewOrders,
  ...dialog
}: CreditDialogProps & {
  initialTab?: CreditRechargeTab;
  paymentAvailable: boolean | undefined;
  draft?: CheckoutDraft;
  onViewOrders?: () => void;
}) {
  const { t, i18n } = useTranslation();
  const [activeTab, setActiveTab] = useState<CreditRechargeTab>(initialTab);
  const [visitedSubscriptions, setVisitedSubscriptions] = useState(initialTab === "subscriptions");
  const [selectedPackages, setSelectedPackages] = useState<Record<string, string>>({});
  const [resumeSubscription] = useState(() => {
    if (draft?.kind === "subscription") return draft;
    const saved = initialTab === "subscriptions" ? readCheckoutDraft() : null;
    return saved?.kind === "subscription" ? saved : undefined;
  });
  const [customInput, setCustomInput] = useState<string | null>(draft?.kind === "custom" ? String(draft.credits) : null);
  const language = i18n.resolvedLanguage ?? i18n.language ?? "zh";
  const summaryQuery = useCreditSummary(dialog.open);
  const summary = summaryQuery.data?.data;
  const packages = useRechargePackages(dialog.open && paymentAvailable === true && activeTab === "packages");
  const customConfig = useCustomRechargeConfig(dialog.open && paymentAvailable === true && activeTab === "custom");
  const customRecharge = customConfig.data?.data;
  const bounds = customRecharge ? wholeCnyRechargeBounds(customRecharge) : undefined;
  const creditInput = customInput ?? (customRecharge ? String(normalizeWholeCnyCredits(3000, customRecharge)) : "");
  const quantity = Number(creditInput);
  const credits = bounds && customRecharge && /^[0-9]+$/.test(creditInput)
    && Number.isSafeInteger(quantity) && quantity >= customRecharge.min_credits
    && quantity <= bounds.max && quantity >= bounds.min && quantity % bounds.step === 0
    ? quantity : null;
  const amount = credits !== null && customRecharge
    ? formatMoney(Math.ceil(credits * 100 / customRecharge.credits_per_cny), language) : "—";
  const org = creditOrgOf(summary);
  const isOrgMember = creditScopeOf(summary) === "org_member";
  const account = !summary || (isOrgMember && !org) ? undefined : org
    ? t("checkout.orgCredits", { organization: org.name }) : t("checkout.personalCredits");
  const customReady = paymentAvailable && activeTab === "custom" && customRecharge?.enabled && bounds
    && !customConfig.isError;
  const canCheckout = credits !== null && Boolean(customReady && account && !summaryQuery.isError);
  const checkoutButton = (
    <Button type="button" disabled={!canCheckout} onClick={() => {
      if (canCheckout && credits !== null) beginCheckout({ kind: "custom", credits });
    }} className="h-11 bg-primary px-3 text-primary-foreground hover:bg-primary/90">
      {t("credits.centerModal.checkoutNext")}
    </Button>
  );

  return (
    <CreditDialogLayout
      {...dialog}
      tabs={paymentAvailable ? rechargeTabs : []}
      activeTab={activeTab}
      onTabChange={(tab) => {
        if (tab === "subscriptions") setVisitedSubscriptions(true);
        setActiveTab(tab);
      }}
      balance={summary ? formatNumber(summary.balance, language) : undefined}
      balanceAccount={isOrgMember ? account : undefined}
      mobileFooter={customReady ? (
        <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2 rounded-lg bg-white/5 p-2 pl-3">
          <div className="min-w-0">
            <div className="text-xs text-white/65">{t("credits.centerModal.amountDue")}</div>
            <div aria-live="polite" className="text-lg font-semibold tabular-nums">{amount}</div>
          </div>
          {checkoutButton}
        </div>
      ) : undefined}
      size="compact"
      showHorizontalDividers={false}
    >
      {paymentAvailable === undefined ? <LoadingState /> : null}
      {paymentAvailable === false ? <EmptyState text={t("credits.recharge.unavailable")} /> : null}
      {paymentAvailable && visitedSubscriptions ? (
        <SubscriptionPanel enabled={dialog.open && activeTab === "subscriptions"}
          hidden={activeTab !== "subscriptions"}
          resume={resumeSubscription} />
      ) : null}
      {paymentAvailable && activeTab === "packages" ? (
        packages.isError ? (
          <div className="flex flex-col items-center gap-3 py-12">
            <p role="alert" className="text-sm text-white/75">{t("credits.centerModal.packageLoadError")}</p>
            <Button variant="outline" type="button" onClick={() => void packages.refetch()}>{t("credits.retry")}</Button>
          </div>
        ) : <PackageTab
          packages={packages.data?.data.items ?? []}
          loading={packages.isPending}
          language={language}
          initialPackageId={draft?.kind === "package" ? draft.packageId : undefined}
          selectedPackages={selectedPackages}
          onSelect={(groupId, packageId) => setSelectedPackages((current) => ({ ...current, [groupId]: packageId }))}
          onCheckout={(packageId) => beginCheckout({ kind: "package", packageId })}
        />
      ) : null}
      {paymentAvailable && activeTab === "custom" ? (
        customReady && customRecharge && bounds ? (
          <CustomRechargeTab
            config={customRecharge}
            bounds={bounds}
            creditInput={creditInput}
            credits={credits}
            amount={amount}
            account={account}
            accountError={summaryQuery.isError || (isOrgMember && !org)}
            retryAccount={() => void summaryQuery.refetch()}
            language={language}
            onCreditInputChange={setCustomInput}
            checkoutButton={checkoutButton}
          />
        ) : customConfig.isError ? (
          <div className="flex flex-col items-center gap-3 py-12">
            <p role="alert" className="text-sm text-white/75">{t("credits.centerModal.customLoadError")}</p>
            <Button variant="outline" type="button" onClick={() => void customConfig.refetch()}>
              {t("credits.retry")}
            </Button>
          </div>
        ) : customConfig.isPending ? <LoadingState /> : (
          <EmptyState text={t("credits.centerModal.customUnavailable")} />
        )
      ) : null}
      {paymentAvailable && activeTab === "help" ? <HelpTab onViewOrders={onViewOrders} /> : null}
    </CreditDialogLayout>
  );
}

export function CreditDetailsDialog({
  initialTab = "usage",
  paymentAvailable,
  billNumber,
  ...dialog
}: CreditDialogProps & {
  initialTab?: CreditDetailsTab;
  paymentAvailable: boolean | undefined;
  billNumber?: string | null;
}) {
  const { t, i18n } = useTranslation();
  const [activeTab, setActiveTab] = useState<CreditDetailsTab>(initialTab);
  const [keepUsage, setKeepUsage] = useState(false);
  const language = i18n.resolvedLanguage ?? i18n.language ?? "zh";
  const summaryQuery = useCreditSummary(dialog.open);
  const summary = summaryQuery.data?.data;
  const visibleTab = activeTab === "orders" && paymentAvailable === false ? "usage" : activeTab;
  const tabs = detailsTabs.filter(({ tab }) => tab !== "orders"
    || paymentAvailable === true
    || (paymentAvailable === undefined && visibleTab === "orders"));
  const promotions = useCreditPromotions(dialog.open && visibleTab === "benefits");

  return (
    <CreditDialogLayout
      {...dialog}
      tabs={tabs}
      activeTab={visibleTab}
      onTabChange={(tab) => {
        if (visibleTab === "usage") setKeepUsage(true);
        setActiveTab(tab);
      }}
      balance={summary ? formatNumber(summary.balance, language) : undefined}
      balanceAccount={summary ? creditOrgOf(summary)?.name
        ?? t(creditScopeOf(summary) === "org_member" ? "credits.orgAccount" : "credits.personalAccount") : undefined}
      showHorizontalDividers={false}
      focusActiveTab
    >
      {(visibleTab === "usage" || keepUsage) && (
        <div hidden={visibleTab !== "usage"}>
          <CreditUsageTab summary={summary} language={language} enabled={dialog.open && visibleTab === "usage"}
            onRetrySummary={summaryQuery.isError ? () => void summaryQuery.refetch() : undefined} />
        </div>
      )}
      {visibleTab === "orders" && paymentAvailable === undefined ? <LoadingState /> : null}
      {visibleTab === "orders" && paymentAvailable ? (
        <CreditOrders open={dialog.open} language={language} billNumber={billNumber} />
      ) : null}
      {visibleTab === "benefits" ? (
        <BenefitsTab
          promotions={promotions.data?.data.items ?? []}
          loading={promotions.isPending}
          onRetryPromotions={promotions.isError ? () => void promotions.refetch() : undefined}
          membershipPending={dialog.open && paymentAvailable === undefined}
          paymentAvailable={dialog.open && paymentAvailable === true}
        />
      ) : null}
    </CreditDialogLayout>
  );
}

function CreditOrders({ open, language, billNumber }: {
  open: boolean;
  language: string;
  billNumber?: string | null;
}) {
  const orders = useRechargeOrders({ enabled: open });
  return (
    <BillingOrdersTab
      orders={orders.data?.data.items ?? []}
      loading={orders.isPending}
      onRetryOrders={orders.isError ? () => void orders.refetch() : undefined}
      language={language}
      enabled={open}
      billNumber={billNumber}
    />
  );
}

function PackageTab({
  packages,
  loading,
  language,
  initialPackageId,
  selectedPackages,
  onSelect,
  onCheckout,
}: {
  packages: RechargePackage[];
  loading: boolean;
  language: string;
  initialPackageId?: string;
  selectedPackages: Record<string, string>;
  onSelect: (groupId: string, packageId: string) => void;
  onCheckout: (packageId: string) => void;
}) {
  const { t } = useTranslation();
  const packageGroups = useMemo(() => {
    const grouped = new Map<string, {
      id: string;
      name: string;
      description: string;
      validity: string;
      purchaseNote: string;
      sortOrder: number;
      options: RechargePackage[];
    }>();
    for (const item of packages) {
      const groupId = item.package_group_id ?? item.package_id;
      const current = grouped.get(groupId);
      if (current) {
        current.options.push(item);
        continue;
      }
      grouped.set(groupId, {
        id: groupId,
        name: item.name,
        description: item.description ?? "",
        validity: item.validity_label ?? "",
        purchaseNote: item.purchase_note ?? "",
        sortOrder: item.sort_order,
        options: [item],
      });
    }
    return [...grouped.values()]
      .map((group) => ({
        ...group,
        options: group.options.sort((a, b) =>
          (a.variant_sort_order ?? 0) - (b.variant_sort_order ?? 0) ||
          a.package_id.localeCompare(b.package_id),
        ),
      }))
      .sort((a, b) => a.sortOrder - b.sortOrder || a.id.localeCompare(b.id));
  }, [packages]);

  if (loading) return <LoadingState />;
  if (packageGroups.length === 0) return <EmptyState text={t("credits.centerModal.packagesUnavailable")} />;

  const missingDraft = initialPackageId && !packages.some((item) => item.package_id === initialPackageId);
  return (
    <div className="@container space-y-4">
      {missingDraft ? <p role="status" className="text-sm text-amber-200">{t("credits.centerModal.packageChanged")}</p> : null}
      <div className="grid gap-4 @[456px]:grid-cols-2 @[928px]:grid-cols-4">
        {packageGroups.map((group) => {
          const selectedId = selectedPackages[group.id]
            ?? group.options.find((option) => option.package_id === initialPackageId)?.package_id;
          const selected = group.options.find((option) => option.package_id === selectedId);
          const missingSelection = Boolean(selectedId && !selected);
          const option = selected ?? group.options[0];
          const total = option.base_credits + option.gift_credits;
          const tier = creditPackageTier(group.id, group.name, option.name);
          const name = tier ? t(`credits.centerModal.packageTiers.${tier}.title`) : option.name;
          // A sparse catalog may repeat the card badge on only one variant.
          const badge = option.badge?.trim() || group.options.find((item) => item.badge?.trim())?.badge?.trim();
          const tone = badge && tier === "pro" ? "primary" : badge && tier === "max" ? "warm" : undefined;
          return (
            <PricingCard key={group.id} name={name} description={option.description ?? group.description}
              badge={badge} tone={tone}
              className={cn(pricingCatalogCardClass,
                tone === "primary" && "hover:border-primary/50",
                tone === "warm" && "hover:border-warning/50")}>
              <PricingCardPrice caption={option.validity_label ?? group.validity} className="mt-4">
                {formatMoney(option.amount_cents, language, option.currency)}
              </PricingCardPrice>
              <PricingCardDetails className="mt-5 space-y-3 p-3.5">
                <div>
                  <dt className="text-xs text-white/70">{t("credits.centerModal.totalCredits")}</dt>
                  <dd className="mt-1 text-xl font-semibold tabular-nums">{formatNumber(total, language)}</dd>
                </div>
                {option.gift_credits > 0 ? (
                  <div className="space-y-1.5 text-xs text-white/70">
                    <div className="flex flex-wrap justify-between gap-x-2"><dt>{t("credits.centerModal.baseCredits")}</dt><dd className="tabular-nums">{formatNumber(option.base_credits, language)}</dd></div>
                    <div className="flex flex-wrap justify-between gap-x-2"><dt>{t("credits.centerModal.giftCredits")}</dt><dd className="tabular-nums text-amber-300">+{formatNumber(option.gift_credits, language)}</dd></div>
                  </div>
                ) : null}
              </PricingCardDetails>
              {group.options.length > 1 || missingSelection ? (
                <div role="group" aria-label={t("credits.centerModal.packageTiers.choose", { tier: name })}
                  className="mt-4 flex flex-wrap gap-1.5">
                  {group.options.map((item) => (
                    <Button key={item.package_id} type="button" size="xs" variant="outline"
                      aria-pressed={!missingSelection && item.package_id === option.package_id}
                      className="h-8 px-2 tabular-nums aria-pressed:border-primary/50 aria-pressed:bg-primary/15 aria-pressed:text-primary dark:aria-pressed:border-primary/50 dark:aria-pressed:bg-primary/15"
                      onClick={() => onSelect(group.id, item.package_id)}>
                      {formatNumber(item.base_credits + item.gift_credits, language)}
                    </Button>
                  ))}
                </div>
              ) : null}
              <PricingCardNote>
                {missingSelection ? t("credits.centerModal.packageChanged")
                  : option.purchase_note ?? (option.purchase_limit === "once"
                    ? t("credits.centerModal.packageTiers.starter.note") : group.purchaseNote)}
              </PricingCardNote>
              <PricingCardAction
                className={cn(pricingCatalogActionClass,
                  tone === "primary" && "bg-primary/80 text-primary-foreground hover:bg-primary/95",
                  tone === "warm" && "bg-warning/85 text-warning-foreground hover:bg-warning/95")}
                disabled={missingSelection || option.payment_methods.length === 0}
                onClick={() => onCheckout(option.package_id)}
              >
                {option.payment_methods.length ? t("credits.centerModal.checkoutNext") : t("credits.recharge.unavailable")}
              </PricingCardAction>
            </PricingCard>
          );
        })}
      </div>
    </div>
  );
}

function CustomRechargeTab({
  config, bounds, creditInput, credits, amount, account, accountError, retryAccount, language, onCreditInputChange, checkoutButton,
}: {
  config: CustomRechargeConfig;
  bounds: ReturnType<typeof wholeCnyRechargeBounds>;
  creditInput: string;
  credits: number | null;
  amount: string;
  account?: string;
  accountError: boolean;
  retryAccount: () => void;
  language: string;
  onCreditInputChange: (value: string) => void;
  checkoutButton: React.ReactNode;
}) {
  const { t } = useTranslation();
  const id = useId();
  const [touched, setTouched] = useState(false);
  const presets = Array.from(new Set(config.quick_credits.filter((preset) =>
    Number.isSafeInteger(preset) && preset >= config.min_credits
    && preset >= bounds.min && preset <= bounds.max && preset % bounds.step === 0)));
  const invalid = touched && credits === null;
  const range = {
    min: formatNumber(bounds.min, language),
    max: formatNumber(bounds.max, language),
    step: formatNumber(bounds.step, language),
  };
  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1.45fr)_minmax(250px,1fr)]">
      <div className="space-y-5 rounded-lg bg-white/[0.035] p-4 sm:p-6">
        {presets.length > 0 ? (
          <div className="space-y-2">
            <h3 className="text-sm font-medium">{t("credits.centerModal.quickAmounts")}</h3>
            <div className="grid grid-cols-2 gap-2 xl:grid-cols-4">
              {presets.map((preset) => (
                <Button
                  key={preset}
                  type="button"
                  variant="outline"
                  aria-pressed={credits === preset}
                  onClick={() => onCreditInputChange(String(preset))}
                  className={cn("h-11 border-white/12 bg-transparent tabular-nums",
                    credits === preset && "border-primary/50 bg-primary/15 text-primary hover:bg-primary/20 hover:text-primary dark:border-primary/50 dark:bg-primary/15 dark:hover:bg-primary/20")}
                >
                  {formatNumber(preset, language)}
                </Button>
              ))}
            </div>
          </div>
        ) : null}
        <div className="space-y-2">
          <label htmlFor={id} className="block text-sm font-medium">{t("credits.centerModal.customCredits")}</label>
          <div className="relative">
            <Input id={id} type="text" inputMode="numeric" autoComplete="off" value={creditInput}
              onChange={(event) => onCreditInputChange(event.target.value)} onBlur={() => setTouched(true)}
              aria-invalid={invalid || undefined} aria-describedby={id + "-range"}
              className={cn(interactionStyles.subtleHover, "h-11 rounded-sm bg-background/25 pr-20 tabular-nums")} />
            <span className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-sm text-white/65">
              {t("credits.short")}
            </span>
          </div>
          <p id={id + "-range"} className={cn("text-xs", invalid ? "text-red-300" : "text-white/65")}>
            {t(invalid ? "credits.centerModal.invalidAmount" : "credits.centerModal.amountRange", range)}
          </p>
        </div>
      </div>
      <div className="space-y-4 rounded-lg bg-white/[0.035] p-4 sm:p-6">
        <div className="hidden lg:block">
          <div className="text-sm text-white/65">{t("credits.centerModal.amountDue")}</div>
          <div aria-live="polite" className="mt-1 text-3xl font-semibold tabular-nums">{amount}</div>
        </div>
        <dl className="space-y-2.5 text-sm">
          <div className="flex justify-between gap-3">
            <dt className="text-white/65">{t("credits.centerModal.totalCredits")}</dt>
            <dd className="font-semibold tabular-nums">{credits === null ? "—" : formatNumber(credits, language)}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt className="shrink-0 text-white/65">{t("checkout.rechargeSubject")}</dt>
            <dd className="text-right wrap-break-word">{account ?? "—"}</dd>
          </div>
        </dl>
        {accountError ? (
          <div className="flex flex-wrap items-center gap-2">
            <p role="alert" className="text-sm text-white/75">{t("credits.centerModal.accountLoadError")}</p>
            <Button variant="outline" type="button" onClick={retryAccount}>{t("credits.retry")}</Button>
          </div>
        ) : null}
        <p className="text-xs text-white/55">
          {t("credits.centerModal.exchangeRate")} · ¥1 = {formatNumber(config.credits_per_cny, language)} {t("credits.short")}
        </p>
        <div className="hidden lg:grid">{checkoutButton}</div>
      </div>
    </div>
  );
}

function BenefitsTab({ promotions, loading, onRetryPromotions, membershipPending, paymentAvailable }: {
  promotions: CreditPromotion[];
  loading: boolean;
  onRetryPromotions?: () => void;
  membershipPending: boolean;
  paymentAvailable: boolean;
}) {
  const { t, i18n } = useTranslation();
  const membership = useMembership(paymentAvailable);
  const language = i18n.resolvedLanguage ?? i18n.language ?? "zh";
  const fetchingMembership = membershipPending || (paymentAvailable && membership.isPending);
  const showMembership = paymentAvailable && (membership.data?.data.active || membership.isError);
  const hasPromotionSection = loading || onRetryPromotions || promotions.length > 0;

  if (!showMembership && !fetchingMembership && !hasPromotionSection) {
    return (
      <div className={CREDIT_PANEL_CLASS}>
        <CreditDetailsState text={t("credits.centerModal.noBenefits")} />
      </div>
    );
  }
  return (
    <div className="@container space-y-7 sm:space-y-8">
      {fetchingMembership && (
        <div className={CREDIT_PANEL_CLASS}><CreditDetailsState text={t("common.loading")} loading /></div>
      )}
      {showMembership && <SubscriptionBenefits enabled={paymentAvailable} />}
      {hasPromotionSection && (
        <section className="grid gap-4">
          <h3 className="text-sm font-semibold">{t("credits.availablePromotions")}</h3>
          {loading && <CreditDetailsState text={t("common.loading")} loading />}
          {onRetryPromotions && <CreditDetailsState text={t("credits.promotionsLoadFailed")} onRetry={onRetryPromotions} />}
          {promotions.length > 0 && (
            <>
              <div className="grid gap-4 @[680px]:grid-cols-2 @[920px]:gap-5">
                {promotions.map((promotion) => (
                  <article key={promotion.id} data-target-type={promotion.target_type}
                    className={cn(CREDIT_PANEL_CLASS, promotionStyles.card, interactionStyles.subtleHover,
                      "flex min-h-38 min-w-0 items-center p-4 text-white sm:aspect-3/1 sm:p-5")}>
                    <div className="min-w-0 max-w-[63%] break-words">
                      <h4 className="text-sm font-semibold">{promotion.name}</h4>
                      <p className="mt-1 text-xs text-white/75">{promotion.target_label}</p>
                      <p className={cn("mt-3 text-2xl font-semibold tabular-nums sm:text-3xl", promotionStyles.discount)}>
                        {formatCreditPromotionLabel(promotion, i18n) ?? t("credits.promotion.active")}
                      </p>
                      <p className="mt-1 text-xs text-white/75">
                        {promotion.ends_at
                          ? t("credits.endsAt", { time: formatDate(promotion.ends_at, language) })
                          : t("credits.longTerm")}
                      </p>
                    </div>
                  </article>
                ))}
              </div>
              <p className="mt-1 text-xs leading-5 text-muted-foreground">{t("credits.promotionDisclaimer")}</p>
            </>
          )}
        </section>
      )}
    </div>
  );
}

function HelpTab({ onViewOrders }: { onViewOrders?: () => void }) {
  const { t } = useTranslation();
  return (
    <div className="space-y-3">
      {["arrival", "validity", "refund"].map((key) => (
        <Collapsible.Root key={key}
          className="rounded-sm border border-white/10 bg-white/[0.035] transition-colors duration-[var(--duration-fast)] hover:border-white/16 hover:bg-white/5 motion-reduce:transition-none">
          <Collapsible.Trigger
            className="group flex w-full cursor-pointer items-center justify-between gap-3 rounded-sm px-4 py-3 text-left text-sm font-medium focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-primary">
            {t(`credits.centerModal.help.${key}.question`)}
            <ChevronRight aria-hidden="true"
              className="size-4 shrink-0 text-white/35 transition-transform duration-[var(--duration-fast)] ease-[var(--ease-out-quint)] group-data-panel-open:rotate-90 motion-reduce:transition-none" />
          </Collapsible.Trigger>
          <Collapsible.Panel
            className="h-[var(--collapsible-panel-height)] overflow-hidden transition-[height,opacity] duration-[var(--duration-base)] ease-[var(--ease-out-quint)] data-closed:duration-[var(--duration-fast)] data-starting-style:h-0 data-starting-style:opacity-0 data-ending-style:h-0 data-ending-style:opacity-0 motion-reduce:transition-none">
            <div className="px-4 pb-3">
              <p className="text-sm leading-6 text-white/48">
                {t(`credits.centerModal.help.${key}.answer`)}
              </p>
              {key === "arrival" && onViewOrders ? (
                <Button type="button" className={cn(CREDIT_SECONDARY_ACTION_CLASS, "mt-3")} onClick={onViewOrders}>
                  {t("credits.centerModal.tabs.orders")}
                </Button>
              ) : null}
            </div>
          </Collapsible.Panel>
        </Collapsible.Root>
      ))}
    </div>
  );
}

function LoadingState() {
  const { t } = useTranslation();
  return <div role="status" className="flex h-48 items-center justify-center text-sm text-white/42">{t("common.loading")}</div>;
}

function EmptyState({ text }: { text: string }) {
  return (
    <div className="flex h-48 flex-col items-center justify-center text-sm text-white/42">
      <History className="mb-3 size-5" />
      {text}
    </div>
  );
}

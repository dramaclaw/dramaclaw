// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { createFileRoute } from "@tanstack/react-router";
import {
  ArrowLeft,
  CircleAlert,
  CreditCard,
  LockKeyhole,
  Clock3,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";

import {
  CREDIT_PANEL_CLASS, CREDIT_PRIMARY_ACTION_CLASS, CREDIT_SECONDARY_ACTION_CLASS,
  CreditDetailRow, CreditSparkIcon, creditPackageTier,
} from "@/components/credits/credit-visual";
import {
  CheckoutAccount, CheckoutPaymentMethods, CheckoutSecurity, CheckoutShell, CheckoutSummary,
} from "@/components/credits/CheckoutShell";
import { Button } from "@/components/ui/button";
import { SubscriptionCheckout } from "@/components/credits/SubscriptionCheckout";
import { ProductSurfaceUnavailable } from "@/components/product-surface-unavailable";
import {
  creditOrgOf,
  creditScopeOf,
  useCreditSummary,
} from "@/lib/queries/credits";
import {
  type RechargePaymentMethod,
  submitPaymentCheckout,
  useCreateCustomRechargeOrder,
  useCreateRechargeOrder,
  useCustomRechargeConfig,
  usePaymentQuote,
  useRechargeOrder,
  useRechargePackages,
} from "@/lib/queries/payments";
import {
  paymentTimeRemaining,
  paymentWindowExpired,
} from "@/lib/payment-return";
import {
  CHECKOUT_RETURN_KEY,
  type RechargeDraft,
  clearPaymentAttempt,
  PAYMENT_RETURN_ORDER_ID_KEY,
  PAYMENT_RETURN_ORDER_KEY,
  paymentIdempotencyKey,
  queueCreditCenterReturn,
  readCheckoutDraft,
  rememberPaymentOrder,
  safePaymentReturnPath,
} from "@/lib/payment-navigation";
import {
  paymentErrorToastMessage,
  paymentQuoteNeedsRefresh,
} from "@/lib/payment-errors";
import { surfaceAccess, useProductSurfaces } from "@/lib/queries/product-surfaces";
import { cn } from "@/lib/utils";
import { useAuthStore } from "@/stores/auth-store";

function money(cents: number, language: string, currency: string): string {
  return new Intl.NumberFormat(language, {
    style: "currency",
    currency,
    minimumFractionDigits: 2,
  }).format(cents / 100);
}

function number(value: number, language: string): string {
  return new Intl.NumberFormat(language, { maximumFractionDigits: 0 }).format(
    value,
  );
}

export function CheckoutPage() {
  const { t } = useTranslation();
  const surfaces = useProductSurfaces();
  const payment = surfaceAccess(surfaces.data, "payment");
  const draft = useMemo(() => readCheckoutDraft(), []);
  // Check the shared entry setting before mounting either checkout, including
  // drafts saved before the entry was hidden. This is UI visibility, not API auth.
  if (surfaces.isPending || surfaces.isError || payment?.available !== true) {
    return (
      <main className="flex h-dvh flex-col overflow-y-auto bg-background text-foreground">
        <a
          href="/"
          className="m-5 inline-flex h-9 w-fit shrink-0 items-center gap-2 rounded-md px-2 text-sm text-muted-foreground hover:bg-muted hover:text-foreground sm:m-8"
        >
          <ArrowLeft className="size-4" aria-hidden="true" />
          {t("checkout.back")}
        </a>
        <div className="min-h-0 flex-1">
          {surfaces.isPending ? (
            <div
              role="status"
              className="flex h-full items-center justify-center px-6 text-sm text-muted-foreground"
            >
              {t("checkout.loading")}
            </div>
          ) : (
            <ProductSurfaceUnavailable
              message={
                surfaces.isError
                  ? t("productSurface.statusUnknown")
                  : (payment?.unavailable_message ??
                    t("productSurface.misconfigured"))
              }
              retry={() => void surfaces.refetch()}
            />
          )}
        </div>
      </main>
    );
  }
  if (draft?.kind === "subscription")
    return <SubscriptionCheckout draft={draft} />;
  return <RechargeCheckoutPage draft={draft} />;
}

function RechargeCheckoutPage({ draft }: { draft: RechargeDraft | null }) {
  const { t, i18n } = useTranslation();
  const [paymentMethod, setPaymentMethod] =
    useState<RechargePaymentMethod>("alipay");
  const [nowMs, setNowMs] = useState(() => Date.now());
  const existingOrderId = useMemo(
    () => sessionStorage.getItem(PAYMENT_RETURN_ORDER_ID_KEY)?.trim() || null,
    [],
  );
  const language = i18n.resolvedLanguage ?? i18n.language ?? "zh";
  const username =
    useAuthStore((state) => state.username) ?? t("checkout.account");
  const packagesQuery = useRechargePackages();
  const customRechargeQuery = useCustomRechargeConfig(draft?.kind === "custom");
  const summaryQuery = useCreditSummary();
  const createOrder = useCreateRechargeOrder();
  const createCustomOrder = useCreateCustomRechargeOrder();
  const existingOrderQuery = useRechargeOrder(existingOrderId);
  const existingOrder = existingOrderQuery.data?.data;
  const packageItem =
    draft?.kind === "package"
      ? packagesQuery.data?.data.items.find(
          (item) => item.package_id === draft.packageId,
        )
      : undefined;
  const summary = summaryQuery.data?.data;
  const org = creditOrgOf(summary);
  const customOrgMember =
    draft?.kind === "custom" && creditScopeOf(summary) === "org_member";
  const targetOrderType =
    existingOrder?.order_type ??
    packageItem?.order_type ??
    (customOrgMember ? "org_member_recharge" : "personal_recharge");
  const effectiveOrgId =
    existingOrder?.org_id ??
    packageItem?.effective_org_id ??
    (customOrgMember ? (org?.org_id ?? null) : null);
  const isOrgScope =
    targetOrderType === "org_member_recharge" && Boolean(effectiveOrgId);
  const targetOrganizationName =
    org?.org_id === effectiveOrgId ? org.name : effectiveOrgId;
  const subjectMatches = Boolean(
    existingOrder ||
    (summary &&
      (targetOrderType === "personal_recharge"
        ? creditScopeOf(summary) === "personal" && effectiveOrgId === null
        : isOrgScope &&
          creditScopeOf(summary) === "org_member" &&
          org?.org_id === effectiveOrgId)),
  );
  const customRecharge = customRechargeQuery.data?.data;
  const configuredPaymentMethods =
    draft?.kind === "custom"
      ? (customRecharge?.payment_methods ?? [])
      : (packageItem?.payment_methods ?? []);
  const selectedPaymentMethod = configuredPaymentMethods.includes(paymentMethod)
    ? paymentMethod
    : configuredPaymentMethods[0];
  const availablePaymentMethods = existingOrder
    ? [existingOrder.payment_method]
    : configuredPaymentMethods;
  const credits =
    draft?.kind === "custom"
      ? draft.credits
      : (packageItem?.base_credits ?? 0) + (packageItem?.gift_credits ?? 0);
  const baseAmountCents =
    draft?.kind === "custom" && customRecharge
      ? Math.ceil((draft.credits * 100) / customRecharge.credits_per_cny)
      : (packageItem?.amount_cents ?? 0);
  const quoteQuery = usePaymentQuote(
    baseAmountCents,
    selectedPaymentMethod === "dodo" && !existingOrder,
  );
  const quote = quoteQuery.data?.data;
  const currency =
    existingOrder?.currency ??
    (selectedPaymentMethod === "dodo" ? "USD" : "CNY");
  const amountCents =
    existingOrder?.amount_cents ??
    (selectedPaymentMethod === "dodo"
      ? quote?.payment_amount_cents
      : baseAmountCents);
  const quoteReady =
    Boolean(existingOrder) ||
    selectedPaymentMethod !== "dodo" ||
    (Boolean(quote) && !quoteQuery.isFetching && !quoteQuery.isError);
  const customReady = Boolean(
    draft?.kind === "custom" &&
    customRecharge?.enabled &&
    draft.credits >= customRecharge.min_credits &&
    draft.credits <= customRecharge.max_credits,
  );
  const ready = Boolean(
    draft &&
    subjectMatches &&
    selectedPaymentMethod &&
    (draft.kind === "custom" ? customReady : packageItem),
  );
  const creating = createOrder.isPending || createCustomOrder.isPending;
  const paymentClosed = Boolean(
    existingOrder &&
    ["closed", "expired"].includes(existingOrder.payment_status),
  );
  const paymentFailed = existingOrder?.payment_status === "failed";
  const paymentExpired = Boolean(
    existingOrder &&
    existingOrder.payment_status === "pending" &&
    paymentWindowExpired(existingOrder.expires_at, nowMs),
  );
  const paymentPending = Boolean(
    existingOrder &&
    existingOrder.payment_status === "pending" &&
    !paymentExpired,
  );
  const effectivePaymentMethod =
    existingOrder?.payment_method ?? selectedPaymentMethod;

  useEffect(() => {
    if (!existingOrder || existingOrder.payment_status !== "pending") return;
    const timer = window.setInterval(() => setNowMs(Date.now()), 1_000);
    return () => window.clearInterval(timer);
  }, [existingOrder]);

  const leaveCheckout = () => {
    queueCreditCenterReturn(draft?.kind === "custom" ? "custom" : "packages");
    window.location.assign(
      safePaymentReturnPath(sessionStorage.getItem(CHECKOUT_RETURN_KEY)),
    );
  };

  const continuePayment = async () => {
    if (!draft || !ready || !quoteReady || !selectedPaymentMethod || creating)
      return;
    try {
      const fingerprint = JSON.stringify({
        draft,
        paymentMethod: selectedPaymentMethod,
        orderType: targetOrderType,
        effectiveOrgId,
        amountCents,
        quote: selectedPaymentMethod === "dodo" ? quote : undefined,
        credits,
        configVersion:
          draft.kind === "custom" ? customRecharge?.version : undefined,
      });
      const idempotencyKey = paymentIdempotencyKey("checkout", fingerprint);
      const response =
        draft.kind === "custom"
          ? await createCustomOrder.mutateAsync({
              credits: draft.credits,
              configVersion: customRecharge!.version,
              paymentMethod: selectedPaymentMethod,
              idempotencyKey,
              quote: selectedPaymentMethod === "dodo" ? quote : undefined,
            })
          : await createOrder.mutateAsync({
              packageId: draft.packageId,
              paymentMethod: selectedPaymentMethod,
              idempotencyKey,
              quote: selectedPaymentMethod === "dodo" ? quote : undefined,
            });
      rememberPaymentOrder(response.data.order);
      if (!response.data.checkout) {
        window.location.assign("/payment-return");
        return;
      }
      submitPaymentCheckout(response.data.checkout);
    } catch (error) {
      if (selectedPaymentMethod === "dodo" && paymentQuoteNeedsRefresh(error))
        void quoteQuery.refetch();
      toast.error(
        paymentErrorToastMessage(error, t, "credits.recharge.createFailed"),
      );
    }
  };

  const handlePrimaryAction = () => {
    if (paymentClosed || paymentFailed) {
      sessionStorage.removeItem(PAYMENT_RETURN_ORDER_ID_KEY);
      sessionStorage.removeItem(PAYMENT_RETURN_ORDER_KEY);
      clearPaymentAttempt();
      window.location.reload();
      return;
    }
    if (existingOrder) {
      window.location.assign("/payment-return");
      return;
    }
    void continuePayment();
  };

  if (
    summaryQuery.isPending ||
    (draft?.kind === "package" && packagesQuery.isPending) ||
    (draft?.kind === "custom" && customRechargeQuery.isPending)
  ) {
    return (
      <main className="flex min-h-dvh items-center justify-center bg-background text-sm text-muted-foreground">
        {t("checkout.loading")}
      </main>
    );
  }

  if (
    !draft ||
    !subjectMatches ||
    (draft.kind === "package" ? !packageItem : !customReady)
  ) {
    return (
      <main className="flex min-h-dvh items-center justify-center bg-background px-4 text-foreground">
        <section className={cn(CREDIT_PANEL_CLASS, "w-full max-w-md p-6 text-center")}>
          <h1 className="text-lg font-semibold">
            {t("checkout.invalidTitle")}
          </h1>
          <p className="mt-2 text-sm text-muted-foreground">
            {t(
              subjectMatches
                ? "checkout.invalidDescription"
                : "checkout.subjectMismatch",
            )}
          </p>
          <Button onClick={leaveCheckout} className={cn(CREDIT_PRIMARY_ACTION_CLASS, "mt-6")}>
            {t("credits.back")}
          </Button>
        </section>
      </main>
    );
  }

  const tier = creditPackageTier(packageItem?.package_group_id, packageItem?.name);
  const name = tier
    ? t(`credits.centerModal.packageTiers.${tier}.title`)
    : packageItem?.name ?? t("checkout.customRecharge");
  const retryQuote = quoteQuery.isError && selectedPaymentMethod === "dodo";

  return (
    <CheckoutShell
      onLeave={leaveCheckout}
      summary={
        <CheckoutSummary name={name} amountLabel={t("checkout.amountDue")}
          amount={amountCents === undefined ? "—" : money(amountCents, language, currency)}
          notes={retryQuote || currency === "USD" ? (
            <>
              {currency === "USD" && <p>{t("checkout.dodoTax")}</p>}
              {retryQuote && (
                <Button variant="ghost" className={CREDIT_SECONDARY_ACTION_CLASS}
                  onClick={() => void quoteQuery.refetch()}>
                  {t("checkout.retryQuote")}
                </Button>
              )}
            </>
          ) : undefined}>
          <CreditDetailRow label={t("credits.centerModal.totalCredits")}>
            <span className="inline-flex items-center gap-1.5 text-base font-semibold">
              <CreditSparkIcon className="size-4" />
              {number(credits, language)}
            </span>
          </CreditDetailRow>
          {packageItem && (
            <>
              <CreditDetailRow label={t("credits.centerModal.baseCredits")}>
                {number(packageItem.base_credits, language)}
              </CreditDetailRow>
              <CreditDetailRow label={t("credits.centerModal.giftCredits")}>
                +{number(packageItem.gift_credits, language)}
              </CreditDetailRow>
            </>
          )}
        </CheckoutSummary>
      }
    >
      <CheckoutAccount title={t("checkout.rechargeSubject")} name={username ?? t("checkout.account")}
        description={t(isOrgScope ? "checkout.orgCredits" : "checkout.personalCredits", {
          organization: targetOrganizationName,
        })} />
      <CheckoutPaymentMethods methods={availablePaymentMethods} selected={effectivePaymentMethod}
        disabled={Boolean(existingOrder)} onSelect={setPaymentMethod}
        label={(method) => t(`credits.recharge.methods.${method}`)} />

      {existingOrder && (
        <div className={cn("mt-3 flex min-h-10 items-center gap-2 rounded-md px-3 py-2 text-sm",
          paymentClosed || paymentExpired ? "bg-foreground/5"
            : paymentFailed ? "bg-destructive/10" : "bg-warning/10")}>
          {paymentPending ? (
            <Clock3 className="size-4 shrink-0 text-warning" aria-hidden="true" />
          ) : (
            <CircleAlert className={cn("size-4 shrink-0", paymentFailed && "text-destructive")} aria-hidden="true" />
          )}
          <span>
            {paymentClosed ? t("checkout.paymentClosed")
              : paymentFailed ? t("checkout.paymentFailed")
                : paymentExpired ? t("checkout.paymentClosing")
                  : t("checkout.paymentPending", {
                    time: paymentTimeRemaining(existingOrder.expires_at, nowMs),
                  })}
          </span>
        </div>
      )}

      <Button
        disabled={creating || !quoteReady}
        onClick={handlePrimaryAction}
        className={cn(CREDIT_PRIMARY_ACTION_CLASS, "mt-6 w-full")}
      >
        {creating ? (
          <CreditCard className="size-4 motion-safe:animate-pulse" />
        ) : (
          <LockKeyhole className="size-4" />
        )}
        {creating
          ? t("checkout.creating")
          : paymentClosed || paymentFailed
            ? t("checkout.restart")
            : existingOrder
              ? t("checkout.viewResult")
              : t("checkout.continue")}
      </Button>
      <CheckoutSecurity />
    </CheckoutShell>
  );
}

export const Route = createFileRoute("/checkout")({ component: CheckoutPage });

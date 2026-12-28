// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import {
  CheckCircle2,
  Clock3,
  LoaderCircle,
  RefreshCw,
  TriangleAlert,
  XCircle,
} from "lucide-react";
import {
  CHECKOUT_DRAFT_KEY,
  CHECKOUT_RETURN_KEY,
  queueCreditCenterReturn,
  safePaymentReturnPath,
} from "@/lib/payment-navigation";
import { queryKeys } from "@/lib/query-keys";
import {
  useSubscription,
  useRefreshSubscription,
} from "@/lib/queries/subscriptions";
import {
  SUBSCRIPTION_RETURN_KEY,
  subscriptionResultState,
  subscriptionResultShouldPoll,
} from "@/lib/subscription-checkout";
import { cn } from "@/lib/utils";
import { PaymentResultShell, type PaymentResultTone } from "@/components/credits/PaymentResultShell";
import { Button } from "@/components/ui/button";
import {
  CREDIT_PRIMARY_ACTION_CLASS, CREDIT_SECONDARY_ACTION_CLASS, CreditDetailRow,
} from "@/components/credits/credit-visual";

export function SubscriptionPaymentReturn({ id }: { id: string }) {
  const { t, i18n } = useTranslation();
  const client = useQueryClient();
  const [pollExpired, setPollExpired] = useState(false);
  const [pollEpoch, setPollEpoch] = useState(0);
  const [recoveryNotice, setRecoveryNotice] = useState<string | null>(null);
  const query = useSubscription(id, true, (value) =>
    subscriptionResultShouldPoll(value), pollExpired ? 15_000 : 5_000);
  const refresh = useRefreshSubscription();
  const subscription = query.data?.data;
  const now = Date.now();
  const resultState = subscriptionResultState(subscription, query.isError, now);
  const state = pollExpired &&
    ["confirming", "awaitingPayment", "checkoutUnavailable"].includes(resultState)
    ? "unconfirmed" : resultState;
  const paid = state === "active" || state === "paid";
  const pending = ["confirming", "awaitingPayment", "authorized", "unconfirmed"].includes(state);
  const Icon =
    state === "active"
      ? CheckCircle2
      : paid || ["authorized", "awaitingPayment", "unconfirmed"].includes(state)
        ? Clock3
        : pending
          ? LoaderCircle
          : state === "failed" || state === "cancelled"
            ? XCircle
            : TriangleAlert;
  useEffect(() => {
    setPollExpired(false);
    const timer = window.setTimeout(() => setPollExpired(true), 60_000);
    return () => window.clearTimeout(timer);
  }, [id, pollEpoch]);
  useEffect(() => {
    if (paid) {
      void client.invalidateQueries({ queryKey: queryKeys.creditSummary() });
      void client.invalidateQueries({
        queryKey: ["subscriptions"],
        predicate: (query) => query.queryKey[2] === "membership",
      });
    }
  }, [paid, client]);
  const back = () => {
    queueCreditCenterReturn("subscriptions");
    sessionStorage.removeItem(CHECKOUT_DRAFT_KEY);
    sessionStorage.removeItem(SUBSCRIPTION_RETURN_KEY);
    window.location.assign(
      safePaymentReturnPath(sessionStorage.getItem(CHECKOUT_RETURN_KEY)),
    );
  };
  const viewBills = () => {
    queueCreditCenterReturn("orders", billNumber);
    sessionStorage.removeItem(CHECKOUT_DRAFT_KEY);
    sessionStorage.removeItem(SUBSCRIPTION_RETURN_KEY);
    window.location.assign(
      safePaymentReturnPath(sessionStorage.getItem(CHECKOUT_RETURN_KEY)),
    );
  };
  // Review and compensation can override the paid result while a renewal is pending.
  const invoice = (subscription?.invoices ?? [])
    .filter((item) => {
      if (paid) {
        return item.status === "paid" && item.period_start && item.period_end &&
          Date.parse(item.period_start) <= now && Date.parse(item.period_end) > now;
      }
      if (state === "review" || state === "compensating") {
        return (item.status === "paid" || item.status === "processing") &&
          (!item.period_start || Date.parse(item.period_start) <= now) &&
          (!item.period_end || Date.parse(item.period_end) > now);
      }
      return true;
    })
    .sort((a, b) => b.cycle_index - a.cycle_index)[0];
  const billNumber = invoice?.merchant_order_no || invoice?.invoice_id;
  const priceAmount = invoice?.provider_total_minor ?? invoice?.payment_amount_minor;
  const priceCurrency = invoice?.payment_currency;
  const price = invoice?.status === "paid" && typeof priceAmount === "number" &&
    Number.isSafeInteger(priceAmount) && priceAmount >= 0 && priceCurrency
    ? new Intl.NumberFormat(i18n.language, {
      style: "currency", currency: priceCurrency,
    }).format(priceAmount / 100)
    : null;
  const refreshStatus = async () => {
    setRecoveryNotice(null);
    try {
      const result = await refresh.mutateAsync(id);
      setPollEpoch((epoch) => epoch + 1);
      if (result.data.recovery_error) {
        setRecoveryNotice(result.data.recovery_error === "SUBSCRIPTION_PAYMENT_CONFIG_INVALID"
          ? "subscriptions.recoveryConfigUnavailable" : "subscriptions.recoveryUnavailable");
        return;
      }
    } catch {
      setRecoveryNotice("subscriptions.recoveryUnavailable");
    }
  };
  const tone: PaymentResultTone = state === "active" ? "success"
    : paid || pending ? "pending"
      : state === "failed" ? "failed"
        : state === "cancelled" || state === "refunded" ? "neutral" : "warning";
  const canRefresh = query.isError || pending || state === "checkoutUnavailable" || state === "expired";
  const paidUntil = paid && subscription?.paid_until ? new Date(subscription.paid_until) : null;

  return (
    <PaymentResultShell
      icon={Icon}
      tone={tone}
      spinning={state === "confirming"}
      title={t(`subscriptionReturn.states.${state}.title`)}
      description={t(`subscriptionReturn.states.${state}.description`)}
      details={subscription ? (
        <>
          <CreditDetailRow label={t("subscriptions.title")}>
            {subscription.offer.name}
          </CreditDetailRow>
          <CreditDetailRow label={t("subscriptionCheckout.membership")}>
            {t("subscriptionCheckout.months", { months: subscription.offer.billing_months })}
          </CreditDetailRow>
          {price && <CreditDetailRow label={t("credits.recharge.columns.amount")}>{price}</CreditDetailRow>}
          {paidUntil && (
            <>
              <CreditDetailRow label={t("subscriptions.paidUntil")}>
                {paidUntil.toLocaleString(i18n.language)}
              </CreditDetailRow>
              <div className="space-y-1 text-muted-foreground">
                <dt className="sr-only">{t("subscriptionCheckout.periodCredits")}</dt>
                <dd>
                  <p>{t(
                    subscription.offer.grant_mode === "monthly"
                      ? "subscriptionCheckout.monthlyGrants"
                      : "subscriptionCheckout.upfrontGrants",
                    {
                      credits: (
                        subscription.offer.credits_per_month *
                        (subscription.offer.grant_mode === "monthly" ? 1 : subscription.offer.billing_months)
                      ).toLocaleString(i18n.language),
                      count: subscription.offer.billing_months,
                    },
                  )}</p>
                  <p className="mt-1">{t(
                    subscription.auto_renew ? "subscriptionReturn.renewal" : "subscriptionReturn.notRenewing",
                    { date: paidUntil.toLocaleDateString(i18n.language) },
                  )}</p>
                </dd>
              </div>
            </>
          )}
          {billNumber && (
            <CreditDetailRow label={t("credits.recharge.columns.billId")}>
              <span className="font-mono text-xs">{billNumber}</span>
            </CreditDetailRow>
          )}
        </>
      ) : undefined}
      actions={
        <>
          {recoveryNotice && (
            <p role="status" className="w-full text-center text-sm text-muted-foreground">{t(recoveryNotice)}</p>
          )}
          {canRefresh && (
            <Button variant="ghost" disabled={query.isFetching || refresh.isPending}
              onClick={() => void refreshStatus()} className={cn(CREDIT_SECONDARY_ACTION_CLASS, "h-10")}>
              <RefreshCw aria-hidden="true" />
              {t("paymentReturn.retry")}
            </Button>
          )}
          <Button className={CREDIT_PRIMARY_ACTION_CLASS} onClick={viewBills}>
            {t("subscriptionReturn.manage")}
          </Button>
          <Button variant="ghost" className="h-10 rounded-[8px] text-muted-foreground" onClick={back}>
            {t("paymentReturn.returnButton")}
          </Button>
        </>
      }
    />
  );
}

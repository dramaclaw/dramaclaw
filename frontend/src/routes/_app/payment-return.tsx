// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { createFileRoute } from "@tanstack/react-router";
import { useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  Clock3,
  LoaderCircle,
  RefreshCw,
  RotateCcw,
  TriangleAlert,
  XCircle,
} from "lucide-react";
import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";

import {
  CHECKOUT_DRAFT_KEY,
  CHECKOUT_RETURN_KEY,
  clearPaymentAttempt,
  PAYMENT_RETURN_ORDER_ID_KEY,
  PAYMENT_RETURN_ORDER_KEY,
  paymentOrderNumberFromSearch,
  queueCreditCenterReturn,
  safePaymentReturnPath,
} from "@/lib/payment-navigation";
import {
  resolvePaymentReturnState,
  type PaymentReturnState,
} from "@/lib/payment-return";
import { useRechargeOrder, useRechargeOrders } from "@/lib/queries/payments";
import { queryKeys } from "@/lib/query-keys";
import { cn } from "@/lib/utils";
import { PaymentResultShell, type PaymentResultTone } from "@/components/credits/PaymentResultShell";
import { Button } from "@/components/ui/button";
import {
  CREDIT_PRIMARY_ACTION_CLASS, CREDIT_SECONDARY_ACTION_CLASS, CreditDetailRow, creditPackageTier,
} from "@/components/credits/credit-visual";
import { SubscriptionPaymentReturn } from "@/components/credits/SubscriptionPaymentReturn";
import { subscriptionReturnId } from "@/lib/subscription-checkout";

const STATE_PRESENTATION: Record<
  PaymentReturnState,
  { icon: typeof Clock3; tone: PaymentResultTone }
> = {
  confirming: { icon: LoaderCircle, tone: "pending" },
  credited: { icon: CheckCircle2, tone: "success" },
  closed: { icon: Clock3, tone: "neutral" },
  failed: { icon: XCircle, tone: "failed" },
  fulfillment_failed: { icon: TriangleAlert, tone: "warning" },
  manual_review: { icon: TriangleAlert, tone: "warning" },
  refunded: { icon: RotateCcw, tone: "neutral" },
  unavailable: { icon: TriangleAlert, tone: "warning" },
};

export function PaymentReturnPage() {
  const id = subscriptionReturnId(window.location.search);
  return id ? <SubscriptionPaymentReturn id={id} /> : <RechargePaymentReturnPage />;
}

function RechargePaymentReturnPage() {
  const { t, i18n } = useTranslation();
  const queryClient = useQueryClient();
  const refreshedCreditedOrderRef = useRef<string | null>(null);
  const expectedOrderNo = sessionStorage.getItem(PAYMENT_RETURN_ORDER_KEY)?.trim() || null;
  const providerOrderNo = paymentOrderNumberFromSearch(window.location.search);
  const merchantOrderNo = providerOrderNo ?? expectedOrderNo;
  const expectedOrderId =
    !providerOrderNo || providerOrderNo === expectedOrderNo
      ? sessionStorage.getItem(PAYMENT_RETURN_ORDER_ID_KEY)?.trim() || null
      : null;
  const orderQuery = useRechargeOrder(expectedOrderId);
  const ordersQuery = useRechargeOrders({
    pollForMerchantOrderNo: merchantOrderNo,
    enabled: !expectedOrderId && Boolean(merchantOrderNo),
  });
  const order =
    orderQuery.data?.data ??
    ordersQuery.data?.data.items.find(
      (item) => item.merchant_order_no === merchantOrderNo,
    );
  const activeQueryFailed = expectedOrderId
    ? orderQuery.isError
    : ordersQuery.isError;
  const state = resolvePaymentReturnState(
    order,
    activeQueryFailed || (!expectedOrderId && !merchantOrderNo),
  );
  const displayOrderNo = order?.merchant_order_no ?? merchantOrderNo;
  const presentation = STATE_PRESENTATION[state];

  useEffect(() => {
    const orderId = order?.order_id;
    if (
      state !== "credited" ||
      !orderId ||
      refreshedCreditedOrderRef.current === orderId
    ) {
      return;
    }
    refreshedCreditedOrderRef.current = orderId;
    void queryClient.invalidateQueries({ queryKey: queryKeys.creditSummary() });
  }, [order?.order_id, queryClient, state]);

  const returnToDramaClaw = () => {
    const returnPath = safePaymentReturnPath(
      sessionStorage.getItem(CHECKOUT_RETURN_KEY),
    );
    queueCreditCenterReturn("orders", displayOrderNo ?? expectedOrderId);
    sessionStorage.removeItem(CHECKOUT_DRAFT_KEY);
    sessionStorage.removeItem(PAYMENT_RETURN_ORDER_ID_KEY);
    sessionStorage.removeItem(PAYMENT_RETURN_ORDER_KEY);
    clearPaymentAttempt();
    window.location.assign(returnPath);
  };

  const language = i18n?.resolvedLanguage ?? i18n?.language ?? "en";
  const tier = creditPackageTier(order?.package_name);
  const purchaseName = tier ? t(`credits.centerModal.packageTiers.${tier}.title`) : order?.package_name;
  const paidAmount = order?.payment_status === "paid"
    ? new Intl.NumberFormat(language, { style: "currency", currency: order.currency }).format(
      (order.provider_total_cents ?? order.amount_cents) / 100,
    )
    : null;
  const canRefresh = Boolean(expectedOrderId || merchantOrderNo) &&
    (state === "unavailable" || state === "confirming");
  const query = expectedOrderId ? orderQuery : ordersQuery;
  return (
    <PaymentResultShell
      icon={presentation.icon}
      tone={presentation.tone}
      spinning={state === "confirming"}
      title={t(`paymentReturn.states.${state}.title`)}
      description={t(`paymentReturn.states.${state}.description`)}
      details={order || displayOrderNo ? (
        <>
          {purchaseName && <CreditDetailRow label={t("credits.recharge.columns.package")}>{purchaseName}</CreditDetailRow>}
          {paidAmount && <CreditDetailRow label={t("credits.recharge.columns.amount")}>{paidAmount}</CreditDetailRow>}
          {state === "credited" && order && (
            <CreditDetailRow label={t("credits.centerModal.totalCredits")}>
              {(order.base_credits + order.gift_credits).toLocaleString(language)}
            </CreditDetailRow>
          )}
          {displayOrderNo && (
            <CreditDetailRow label={t("paymentReturn.orderNumber")}>
              <span className="font-mono text-xs">{displayOrderNo}</span>
            </CreditDetailRow>
          )}
        </>
      ) : undefined}
      actions={
        <>
          {canRefresh && (
            <Button variant="ghost" disabled={query.isFetching} onClick={() => void query.refetch()}
              className={cn(CREDIT_SECONDARY_ACTION_CLASS, "h-10")}>
              <RefreshCw aria-hidden="true" />
              {t("paymentReturn.retry")}
            </Button>
          )}
          <Button className={CREDIT_PRIMARY_ACTION_CLASS} onClick={returnToDramaClaw}>
            {t("credits.centerModal.tabs.orders")}
          </Button>
        </>
      }
    />
  );
}

export const Route = createFileRoute("/_app/payment-return")({
  component: PaymentReturnPage,
});

// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";

import { resolveRechargeOrderStatus } from "@/lib/payment-return";
import type { RechargeOrder } from "@/lib/queries/payments";
import {
  type Subscription,
  type SubscriptionInvoice,
  useSubscriptionBilling,
} from "@/lib/queries/subscriptions";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { CREDIT_PANEL_CLASS, creditPackageTier } from "./credit-visual";
import { CREDIT_RECORD_ROW_CLASS, CreditDetailsState, CreditRecordCell, CreditRecordStatus, CreditRecordTable } from "./CreditDetailsUI";

const billFilters = [
  { kind: "all", label: "credits.category.all" },
  { kind: "recharge", label: "credits.centerModal.tabs.custom" },
  { kind: "subscription", label: "subscriptions.title" },
] as const;

type BillFilter = (typeof billFilters)[number]["kind"];

type Invoice = SubscriptionInvoice & { created_at?: string };
type Bill =
  | { kind: "recharge"; order: RechargeOrder; at: string }
  | { kind: "subscription"; subscription: Subscription; invoice: Invoice; at: string };

function dateTime(value: string, language: string): string {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "--";
  return new Intl.DateTimeFormat(language, {
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
  }).format(date);
}

function money(cents: number, language: string, currency: string): string {
  return new Intl.NumberFormat(language, {
    style: "currency", currency, minimumFractionDigits: 0,
  }).format(cents / 100);
}

/** Display confirmed subscription invoices alongside existing one-time bills. */
export function BillingOrdersTab({
  orders, loading, language, enabled, billNumber, onRetryOrders,
}: {
  orders: RechargeOrder[];
  loading: boolean;
  language: string;
  enabled: boolean;
  billNumber?: string | null;
  onRetryOrders?: () => void;
}) {
  const { t } = useTranslation();
  const subscriptions = useSubscriptionBilling(enabled);
  const [filter, setFilter] = useState<BillFilter>("all");
  const scrollToBill = useCallback((row: HTMLTableRowElement | null) => {
    row?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, []);
  if (loading || (enabled && subscriptions.isPending)) {
    return <CreditDetailsState text={t("credits.recharge.loadingOrders")} loading />;
  }
  const invoiceIds = new Set<string>();
  const invoices: Bill[] = [];
  for (const subscription of subscriptions.data?.data.items ?? []) {
    for (const invoice of (subscription.invoices ?? []) as Invoice[]) {
      // Personal recharge history may also contain this exact underlying order.
      invoiceIds.add(invoice.invoice_id);
      const at = invoice.created_at ?? invoice.paid_at ?? "";
      invoices.push({ kind: "subscription", subscription, invoice, at });
    }
  }
  const bills: Bill[] = [
    ...orders.filter((order) => !invoiceIds.has(order.order_id) && !order.order_id.startsWith("sinv_"))
      .map((order): Bill => ({ kind: "recharge", order, at: order.created_at })),
    ...invoices,
  ].sort((a, b) => (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0));

  const visibleBills = filter === "all" ? bills : bills.filter((bill) => bill.kind === filter);
  const columns = ["billId", "transactionTime", "content", "amount", "status"].map((key) => ({
    label: t(`credits.recharge.columns.${key}`), numeric: key === "amount",
  }));
  const title = t("credits.centerModal.tabs.orders");

  return (
    <div className="@container space-y-3">
      {onRetryOrders && (
        <div className={CREDIT_PANEL_CLASS}>
          <CreditDetailsState text={t("credits.transactionsLoadFailed")} onRetry={onRetryOrders} />
        </div>
      )}
      {subscriptions.isError && (
        <div className={CREDIT_PANEL_CLASS}>
          <CreditDetailsState text={t("subscriptions.loadError")} onRetry={() => void subscriptions.refetch()} />
        </div>
      )}
      <section className={cn(CREDIT_PANEL_CLASS, "overflow-hidden")} aria-label={title}>
        <div className="flex flex-wrap items-center justify-between gap-2 p-3 sm:px-4">
          <div className="flex flex-wrap gap-1" role="group" aria-label={title}>
            {billFilters.map(({ kind, label }) => (
              <Button key={kind} variant="ghost" size="sm" aria-pressed={filter === kind}
                onClick={() => setFilter(kind)}
                className={cn("rounded-full px-3 text-xs text-muted-foreground", filter === kind && "bg-primary/15 text-primary")}>
                {t(label)}
              </Button>
            ))}
          </div>
          <span className="text-xs text-muted-foreground" aria-live="polite">
            {t("credits.centerModal.usage.recordCount", { count: visibleBills.length })}
          </span>
        </div>
        {visibleBills.length ? (
          <CreditRecordTable columns={columns} label={title}>
            {visibleBills.map((bill) => {
              let id: string;
              let number: string;
              let label: string;
              let amount: string;
              let statusLabel: string;
              let status: string;
              let credits: number | undefined;
              if (bill.kind === "subscription") {
                const { invoice, subscription } = bill;
                id = invoice.invoice_id;
                number = invoice.merchant_order_no || id;
                label = t("subscriptions.bill.content", { name: subscription.offer.name });
                amount = money(invoice.provider_total_minor ?? invoice.payment_amount_minor, language, invoice.payment_currency);
                status = subscription.settlement_state === "compensating" && invoice.status === "paid"
                  ? "compensating" : invoice.status === "processing" ||
                  (invoice.status === "pending" && ["creating", "unknown"].includes(subscription.checkout_state))
                    ? "unconfirmed" : invoice.status;
                statusLabel = t(`subscriptions.bill.${status}`);
              } else {
                const { order } = bill;
                id = order.order_id;
                number = order.merchant_order_no || id;
                const tier = creditPackageTier(order.package_name);
                label = tier ? t(`credits.centerModal.packageTiers.${tier}.title`) : order.package_name;
                amount = money(order.provider_total_cents ?? order.amount_cents, language, order.currency);
                status = resolveRechargeOrderStatus(order);
                statusLabel = t(`credits.recharge.status.${status}`);
                credits = order.base_credits + order.gift_credits;
              }
              const current = Boolean(billNumber && (billNumber === id || billNumber === number));
              const tone = status === "credited" || (bill.kind === "subscription" && status === "paid")
                ? "success" : status === "failed" ? "failed"
                  : ["pending", "paid", "unconfirmed", "compensating", "creditFailed", "manualReview"].includes(status)
                    ? "warning" : "neutral";
              return (
                <tr role="row" key={`${bill.kind}:${id}`} aria-current={current || undefined}
                  ref={current ? scrollToBill : undefined}
                  className={cn(CREDIT_RECORD_ROW_CLASS, current && "bg-primary/10 hover:bg-primary/10")}>
                  <CreditRecordCell label={columns[0].label} className="font-mono text-xs">{number}</CreditRecordCell>
                  <CreditRecordCell label={columns[1].label} className="text-xs tabular-nums text-muted-foreground">
                    {dateTime(bill.at, language)}
                  </CreditRecordCell>
                  <CreditRecordCell label={columns[2].label} wide className="font-medium">
                    {label}
                    {credits !== undefined && (
                      <div className="mt-1 text-xs text-muted-foreground">
                        {new Intl.NumberFormat(language).format(credits)} {t("credits.short")}
                      </div>
                    )}
                  </CreditRecordCell>
                  <CreditRecordCell label={columns[3].label} numeric className="font-medium">{amount}</CreditRecordCell>
                  <CreditRecordCell label={columns[4].label}>
                    <CreditRecordStatus tone={tone}>{statusLabel}</CreditRecordStatus>
                  </CreditRecordCell>
                </tr>
              );
            })}
          </CreditRecordTable>
        ) : (
          <CreditDetailsState text={t("subscriptions.bill.empty")} />
        )}
      </section>
    </div>
  );
}

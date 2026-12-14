// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { CalendarDays, CreditCard, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  AlertDialog, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader,
  AlertDialogTitle, AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { cn } from "@/lib/utils";
import { CREDIT_PANEL_CLASS } from "./credit-visual";
import { CreditDetailsState, CreditRecordStatus } from "./CreditDetailsUI";
import {
  useCancelSubscription,
  useMembership,
  useSubscription,
  useSubscriptions,
} from "@/lib/queries/subscriptions";

export function SubscriptionBenefits({ enabled }: { enabled: boolean }) {
  const { t, i18n } = useTranslation();
  const membership = useMembership(enabled);
  const subscriptions = useSubscriptions(enabled);
  const detail = useSubscription(membership.data?.data.active ? membership.data.data.subscription_id ?? null : null, enabled, false);
  const cancel = useCancelSubscription();
  const [confirm, setConfirm] = useState(false);
  const current = membership.data?.data;
  if (!enabled) return null;
  if (membership.isError || subscriptions.isError) {
    return <div className={CREDIT_PANEL_CLASS}>
      <CreditDetailsState text={t("subscriptions.loadError")} onRetry={() => {
        void membership.refetch();
        void subscriptions.refetch();
      }} />
    </div>;
  }
  if (!current?.active) return null;
  const subscription = subscriptions.data?.data.items.find(
    (item) => item.subscription_id === current.subscription_id,
  );
  const date = current.valid_until
    ? new Date(current.valid_until).toLocaleString(i18n.language)
    : "—";
  const invoice = detail.data?.data.invoices?.find((item) => item.status === "paid" &&
    item.period_end === current.valid_until);
  const amount = invoice?.provider_total_minor ?? invoice?.payment_amount_minor;
  const price = typeof amount === "number" && invoice?.payment_currency
    ? new Intl.NumberFormat(i18n.language, { style: "currency", currency: invoice.payment_currency }).format(amount / 100)
    : null;
  const renewalLabel = current.auto_renew
    ? t("subscriptions.automaticRenewalEnabled")
    : subscription?.cancellation_confirmed_at
      ? t("subscriptions.automaticRenewalDisabled")
      : t("subscriptions.automaticRenewalCancelling");
  return (
    <article className={cn(CREDIT_PANEL_CLASS, "@container/membership p-4 sm:p-5")}>
      <div className="grid min-w-0 items-center gap-x-6 gap-y-4 @[480px]/membership:grid-cols-[minmax(0,1fr)_auto] @[860px]/membership:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_auto]">
        <div className="flex min-w-0 items-center gap-3">
          <div className="flex size-9 shrink-0 items-center justify-center rounded-[8px] bg-primary/15 text-primary">
            <Sparkles className="size-4" aria-hidden="true" />
          </div>
          <div className="min-w-0">
            <p className="text-xs text-muted-foreground">{t("subscriptions.currentPlan")}</p>
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1.5">
              <h3 className="min-w-0 break-words text-lg font-semibold">{current.name}</h3>
              <CreditRecordStatus tone={current.auto_renew ? "success" : "neutral"}>{renewalLabel}</CreditRecordStatus>
            </div>
          </div>
        </div>
        <dl className={cn(
          "grid min-w-0 gap-3 @[480px]/membership:col-span-2 @[860px]/membership:col-span-1 @[860px]/membership:col-start-2 @[860px]/membership:row-start-1",
          price && "@[300px]/membership:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]",
        )}>
          <div className="flex min-w-0 items-start gap-2.5">
            <CalendarDays className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
            <div className="min-w-0">
              <dt className="text-xs text-muted-foreground">{t("subscriptions.paidUntil")}</dt>
              <dd className="mt-1 break-words text-sm font-medium tabular-nums">{date}</dd>
            </div>
          </div>
          {price && (
            <div className="flex min-w-0 items-start gap-2.5">
              <CreditCard className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              <div className="min-w-0">
                <dt className="text-xs text-muted-foreground">{t("subscriptions.periodPaymentLabel")}</dt>
                <dd className="mt-1 text-sm font-medium tabular-nums">{price}</dd>
              </div>
            </div>
          )}
        </dl>
        {current.auto_renew && subscription?.auto_renew && (
          <AlertDialog open={confirm} onOpenChange={(open) => {
            if (!cancel.isPending) {
              if (!open) cancel.reset();
              setConfirm(open);
            }
          }}>
            <AlertDialogTrigger render={
              <Button variant="ghost"
                className="h-auto min-h-8 w-fit justify-self-start whitespace-normal rounded-[8px] border-border px-3 py-1.5 text-left text-muted-foreground @[480px]/membership:col-start-2 @[480px]/membership:row-start-1 @[480px]/membership:justify-self-end @[860px]/membership:col-start-3" />
            }>
              {t("subscriptions.cancel")}
            </AlertDialogTrigger>
            <AlertDialogContent size="sm" className="bg-[var(--ui-surface-modal)] backdrop-blur-none">
              <AlertDialogHeader>
                <AlertDialogTitle>{t("subscriptions.cancel")}</AlertDialogTitle>
                <AlertDialogDescription>{t("subscriptions.cancelExplain")}</AlertDialogDescription>
              </AlertDialogHeader>
              {cancel.isError && <p role="alert" className="mt-3 text-sm text-destructive">{t("subscriptions.cancelUnconfirmed")}</p>}
              <AlertDialogFooter>
                <Button variant="ghost" disabled={cancel.isPending} onClick={() => {
                  cancel.reset();
                  setConfirm(false);
                }}>{t("subscriptions.keep")}</Button>
                <Button variant="destructive" disabled={cancel.isPending} onClick={() => cancel.mutate(subscription.subscription_id, {
                  onSuccess: () => setConfirm(false),
                })}>{t("subscriptions.confirmCancel")}</Button>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        )}
      </div>
      {!subscriptions.isPending && !subscription && (
        <p role="alert" className="mt-3 text-sm text-destructive">{t("subscriptions.loadError")}</p>
      )}
    </article>
  );
}

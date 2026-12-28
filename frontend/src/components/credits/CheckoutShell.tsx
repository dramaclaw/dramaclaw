// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ArrowLeft, Check, CreditCard, ShieldCheck, UserRound } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import {
  CREDIT_PANEL_CLASS, CREDIT_PRIMARY_ACTION_CLASS, CREDIT_SECONDARY_ACTION_CLASS,
} from "@/components/credits/credit-visual";
import type { RechargePaymentMethod } from "@/lib/queries/payments";
import { cn } from "@/lib/utils";

export function CheckoutShell({ summary, children, onLeave }: {
  summary: ReactNode;
  children: ReactNode;
  onLeave: () => void;
}) {
  const { t } = useTranslation();
  const [leaveOpen, setLeaveOpen] = useState(false);
  return (
    <main className="min-h-dvh bg-background text-foreground">
      <div className="mx-auto max-w-5xl px-4 py-8 sm:px-8 sm:py-12">
        <Button variant="ghost" className="-ml-2 rounded-[8px] text-muted-foreground"
          onClick={() => setLeaveOpen(true)}>
          <ArrowLeft aria-hidden="true" />
          {t("checkout.back")}
        </Button>
        <h1 className="mt-4 text-2xl font-semibold">{t("checkout.orderSummary")}</h1>
        <div className="mt-5 grid items-start gap-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)]">
          <section className={cn(CREDIT_PANEL_CLASS, "min-w-0 p-4 sm:p-6")}>{summary}</section>
          <section className={cn(CREDIT_PANEL_CLASS, "min-w-0 p-4 sm:p-6")}>{children}</section>
        </div>
      </div>
      <Dialog open={leaveOpen} onOpenChange={setLeaveOpen}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{t("checkout.leaveTitle")}</DialogTitle>
            <DialogDescription>{t("checkout.leaveDescription")}</DialogDescription>
          </DialogHeader>
          <DialogFooter className="px-0 pb-0 pt-2">
            <Button variant="ghost" className={CREDIT_SECONDARY_ACTION_CLASS} onClick={onLeave}>
              {t("checkout.leave")}
            </Button>
            <Button className={CREDIT_PRIMARY_ACTION_CLASS} onClick={() => setLeaveOpen(false)}>
              {t("checkout.stay")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </main>
  );
}

export function CheckoutSummary({ name, amountLabel, amount, children, notes }: {
  name: string;
  amountLabel: string;
  amount: string;
  children: ReactNode;
  notes?: ReactNode;
}) {
  return (
    <>
      <h2 className="break-words text-lg font-semibold">{name}</h2>
      <dl className="mt-4 space-y-2.5 rounded-md bg-foreground/5 p-4 text-sm">{children}</dl>
      <div className="mt-5" aria-live="polite">
        <p className="text-sm text-muted-foreground">{amountLabel}</p>
        <p className="mt-1 break-words text-3xl font-semibold tabular-nums">{amount}</p>
      </div>
      {notes && <div className="mt-3 space-y-2 text-sm leading-6 text-muted-foreground">{notes}</div>}
    </>
  );
}

export function CheckoutAccount({ title, name, description }: {
  title: string;
  name: string;
  description: string;
}) {
  return (
    <section>
      <h2 className="text-base font-semibold">{title}</h2>
      <div className="mt-3 flex items-center gap-3 rounded-md bg-foreground/5 p-3">
        <span className="flex size-9 shrink-0 items-center justify-center rounded-full bg-primary/15 text-primary">
          <UserRound className="size-4" aria-hidden="true" />
        </span>
        <div className="min-w-0 text-sm">
          <p className="break-words font-medium">{name}</p>
          <p className="mt-0.5 break-words text-muted-foreground">{description}</p>
        </div>
      </div>
    </section>
  );
}

const PAYMENT_METHOD_LOGO = {
  alipay: "/images/payments/alipay.png",
  wxpay: "/images/payments/wechat-pay.png",
};

export function CheckoutPaymentMethods({ methods, selected, onSelect, disabled, label }: {
  methods: readonly RechargePaymentMethod[];
  selected: RechargePaymentMethod | null | undefined;
  onSelect: (method: RechargePaymentMethod) => void;
  disabled?: boolean;
  label: (method: RechargePaymentMethod) => string;
}) {
  const { t } = useTranslation();
  return (
    <section className="mt-6">
      <h2 className="text-base font-semibold">{t("checkout.paymentMethod")}</h2>
      <div className="mt-3 grid gap-2 sm:grid-cols-2" role="group" aria-label={t("checkout.paymentMethod")}>
        {methods.map((method) => {
          const active = method === selected;
          return (
            <Button key={method} variant="ghost" aria-pressed={active} disabled={disabled}
              onClick={() => onSelect(method)}
              className={cn(
                "h-auto min-h-12 justify-start gap-2.5 whitespace-normal rounded-[8px] border px-3 py-2 text-left",
                active
                  ? "border-primary/40 bg-primary/15 hover:bg-primary/20 dark:hover:bg-primary/20"
                  : "border-border bg-foreground/[0.025] hover:bg-foreground/[0.06] dark:hover:bg-foreground/[0.06]",
              )}>
              {method === "dodo" ? (
                <CreditCard className="size-6 text-muted-foreground" aria-hidden="true" />
              ) : (
                <img src={PAYMENT_METHOD_LOGO[method]} alt="" width={24} height={24} className="size-6 shrink-0 rounded-[6px]" />
              )}
              <span className="min-w-0 flex-1 break-words">{label(method)}</span>
              <span className={cn("flex size-4 shrink-0 items-center justify-center rounded-full border",
                active ? "border-primary text-primary" : "border-muted-foreground/65")} aria-hidden="true">
                {active && <Check className="size-3" />}
              </span>
            </Button>
          );
        })}
      </div>
    </section>
  );
}

export function CheckoutSecurity() {
  const { t } = useTranslation();
  return (
    <p className="mt-3 flex items-start justify-center gap-2 text-center text-xs leading-5 text-muted-foreground">
      <ShieldCheck className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
      {t("checkout.securePayment")}
    </p>
  );
}

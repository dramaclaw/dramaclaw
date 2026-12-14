// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import type { ReactNode } from "react";
import type { LucideIcon } from "lucide-react";
import { CREDIT_PANEL_CLASS } from "@/components/credits/credit-visual";
import { cn } from "@/lib/utils";

const toneStyles = {
  success: "bg-success/12 text-success",
  pending: "bg-primary/15 text-primary",
  warning: "bg-warning/12 text-warning",
  failed: "bg-destructive/12 text-destructive",
  neutral: "bg-foreground/8 text-muted-foreground",
};

export type PaymentResultTone = keyof typeof toneStyles;

export function PaymentResultShell({ icon: Icon, tone, spinning, title, description, details, actions }: {
  icon: LucideIcon;
  tone: PaymentResultTone;
  spinning?: boolean;
  title: string;
  description: string;
  details?: ReactNode;
  actions: ReactNode;
}) {
  return (
    <div className="grid min-h-full flex-1 place-items-center px-2 py-8 sm:px-4 sm:py-12">
      <section className={cn(CREDIT_PANEL_CLASS, "w-full max-w-lg p-5 sm:p-8")} aria-labelledby="payment-result-title">
        <div className="text-center" aria-live="polite" aria-atomic="true">
          <span className={cn("mx-auto flex size-12 items-center justify-center rounded-full", toneStyles[tone])}>
            <Icon className={cn("size-6", spinning && "motion-safe:animate-spin")} aria-hidden="true" />
          </span>
          <h1 id="payment-result-title" className="mt-4 text-xl font-semibold">{title}</h1>
          <p className="mx-auto mt-2 max-w-sm text-sm leading-6 text-muted-foreground">{description}</p>
        </div>
        {details && <dl className="mt-5 space-y-2.5 rounded-md bg-foreground/5 p-4 text-sm">{details}</dl>}
        <div className="mt-5 flex flex-col items-stretch justify-center gap-2 sm:flex-row sm:flex-wrap sm:items-center">
          {actions}
        </div>
      </section>
    </div>
  );
}

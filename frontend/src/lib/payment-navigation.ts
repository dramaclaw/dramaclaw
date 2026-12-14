// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab

import type { SubscriptionDraft } from "@/lib/subscription-checkout";

export const CHECKOUT_DRAFT_KEY = "dramaclaw-checkout-draft";
export const CHECKOUT_RETURN_KEY = "dramaclaw-checkout-return";
export const PAYMENT_RETURN_ORDER_KEY = "dramaclaw-payment-return-order";
export const PAYMENT_RETURN_ORDER_ID_KEY = "dramaclaw-payment-return-order-id";
export const PAYMENT_ATTEMPT_KEY = "dramaclaw-payment-attempt";
const OPEN_CREDIT_CENTER_KEY = "dramaclaw-open-credit-center";
const CREDIT_CENTER_TAB_KEY = "dramaclaw-credit-center-tab";

const CREDIT_CENTER_BILL_KEY = "dramaclaw-credit-center-bill";

type CreditReturnTab = "custom" | "packages" | "subscriptions" | "orders";

export function queueCreditCenterReturn(tab: CreditReturnTab, billNumber?: string | null): void {
  sessionStorage.setItem(OPEN_CREDIT_CENTER_KEY, "1");
  sessionStorage.setItem(CREDIT_CENTER_TAB_KEY, tab);
  if (billNumber) sessionStorage.setItem(CREDIT_CENTER_BILL_KEY, billNumber);
  else sessionStorage.removeItem(CREDIT_CENTER_BILL_KEY);
}

export function consumeCreditCenterReturn() {
  if (sessionStorage.getItem(OPEN_CREDIT_CENTER_KEY) !== "1") return null;
  const tab = sessionStorage.getItem(CREDIT_CENTER_TAB_KEY);
  const billNumber = sessionStorage.getItem(CREDIT_CENTER_BILL_KEY);
  sessionStorage.removeItem(OPEN_CREDIT_CENTER_KEY);
  sessionStorage.removeItem(CREDIT_CENTER_TAB_KEY);
  sessionStorage.removeItem(CREDIT_CENTER_BILL_KEY);

  if (tab === "orders") return { kind: "details", tab, billNumber } as const;
  if (tab === "custom" || tab === "packages") {
    const draft = readCheckoutDraft();
    const expectedKind = tab === "custom" ? "custom" : "package";
    return {
      kind: "recharge",
      tab,
      draft: draft?.kind === expectedKind ? draft : undefined,
    } as const;
  }
  return { kind: "recharge", tab: "subscriptions" } as const;
}

export type RechargeDraft =
  | { kind: "package"; packageId: string }
  | { kind: "custom"; credits: number };

export type CheckoutDraft = RechargeDraft | SubscriptionDraft;

export function readCheckoutDraft(): CheckoutDraft | null {
  if (typeof window === "undefined") return null;
  try {
    const value = JSON.parse(
      sessionStorage.getItem(CHECKOUT_DRAFT_KEY) ?? "null",
    ) as unknown;
    if (!value || typeof value !== "object") return null;
    const draft = value as Record<string, unknown>;
    if (
      draft.kind === "subscription" &&
      typeof draft.planId === "string" &&
      typeof draft.username === "string" &&
      typeof draft.planVersion === "number" &&
      Number.isSafeInteger(draft.planVersion) &&
      draft.planVersion > 0
    ) {
      return {
        kind: "subscription",
        planId: draft.planId,
        planVersion: draft.planVersion,
        username: draft.username,
      };
    }
    if (draft.kind === "package" && typeof draft.packageId === "string") {
      return { kind: "package", packageId: draft.packageId };
    }
    if (
      draft.kind === "custom" &&
      typeof draft.credits === "number" &&
      Number.isFinite(draft.credits) &&
      Number.isSafeInteger(draft.credits) &&
      draft.credits > 0
    ) {
      return {
        kind: "custom",
        credits: draft.credits,
      };
    }
  } catch {
    return null;
  }
  return null;
}

type PaymentAttempt = {
  fingerprint: string;
  idempotencyKey: string;
};

export function paymentIdempotencyKey(prefix: string, fingerprint: string): string {
  try {
    const existing = JSON.parse(sessionStorage.getItem(PAYMENT_ATTEMPT_KEY) ?? "null") as unknown;
    if (existing && typeof existing === "object") {
      const attempt = existing as Partial<PaymentAttempt>;
      if (
        attempt.fingerprint === fingerprint &&
        typeof attempt.idempotencyKey === "string" &&
        attempt.idempotencyKey.startsWith(`${prefix}-`)
      ) {
        return attempt.idempotencyKey;
      }
    }
  } catch {
    // Invalid session state is replaced below.
  }
  const idempotencyKey = `${prefix}-${crypto.randomUUID()}`;
  sessionStorage.setItem(
    PAYMENT_ATTEMPT_KEY,
    JSON.stringify({ fingerprint, idempotencyKey } satisfies PaymentAttempt),
  );
  return idempotencyKey;
}

export function rememberPaymentOrder(order: {
  order_id: string;
  merchant_order_no: string;
}): void {
  sessionStorage.setItem(PAYMENT_RETURN_ORDER_KEY, order.merchant_order_no);
  sessionStorage.setItem(PAYMENT_RETURN_ORDER_ID_KEY, order.order_id);
}

export function clearPaymentAttempt(): void {
  sessionStorage.removeItem(PAYMENT_ATTEMPT_KEY);
}

export function safePaymentReturnPath(value: string | null): string {
  if (!value || !value.startsWith("/") || value.startsWith("//")) return "/";
  if (value.includes("\\")) return "/";
  const base = "https://dramaclaw.invalid";
  let destination: URL;
  try {
    destination = new URL(value, base);
  } catch {
    return "/";
  }
  if (destination.origin !== base) return "/";
  const pathname = destination.pathname.replace(/\/+$/, "");
  if (["/checkout", "/payment-return", "/credits"].includes(pathname)) return "/";
  return destination.pathname + destination.search + destination.hash;
}

export function paymentOrderNumberFromSearch(search: string): string | null {
  const parameters = new URLSearchParams(search);
  for (const key of ["mchOrderNo", "out_trade_no", "merchant_order_no"]) {
    const value = parameters.get(key)?.trim();
    if (value) return value;
  }
  return null;
}

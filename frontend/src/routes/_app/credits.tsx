// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { createFileRoute, redirect, useNavigate } from "@tanstack/react-router";

import { CreditDetailsDialog, CreditRechargeDialog } from "@/components/credits/CreditCenterDialog";
import { paymentOrderNumberFromSearch, queueCreditCenterReturn } from "@/lib/payment-navigation";
import { surfaceAccess, useProductSurfaces } from "@/lib/queries/product-surfaces";
import { isCeRuntime } from "@/lib/runtime-config";

export function CreditsPage() {
  const navigate = useNavigate();
  const surfaces = useProductSurfaces();
  const paymentAvailable = surfaces.isPending
    ? undefined
    : surfaceAccess(surfaces.data, "payment")?.available ?? false;
  const onOpenChange = (open: boolean) => {
    if (!open) void navigate({ to: "/", replace: true });
  };

  return paymentAvailable === false ? (
    <CreditDetailsDialog open initialTab="usage" paymentAvailable={false} onOpenChange={onOpenChange} />
  ) : (
    <CreditRechargeDialog open initialTab="subscriptions" paymentAvailable={paymentAvailable}
      onOpenChange={onOpenChange} onViewOrders={() => {
        queueCreditCenterReturn("orders");
        window.location.assign("/");
      }} />
  );
}

export const Route = createFileRoute("/_app/credits")({
  beforeLoad: ({ location }) => {
    if (isCeRuntime()) throw redirect({ to: "/", replace: true });
    const orderNo = paymentOrderNumberFromSearch(location.searchStr);
    if (orderNo) {
      // Old payment links are navigation hints, never proof of payment.
      throw redirect({
        href: `/payment-return?merchant_order_no=${encodeURIComponent(orderNo)}`,
        replace: true,
      });
    }
  },
  component: CreditsPage,
});

// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { CreditDetailsDialog, CreditRechargeDialog } from "@/components/credits/CreditCenterDialog";
import type { RechargePackage } from "@/lib/queries/payments";

const rechargeOrdersQuery = vi.hoisted(() => vi.fn());
const subscriptionPanel = vi.hoisted(() => vi.fn());
const creditState = vi.hoisted(() => ({
  summary: undefined as Record<string, unknown> | undefined,
  transactions: [] as Record<string, unknown>[],
  packages: [] as RechargePackage[],
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { resolvedLanguage: "zh", language: "zh" },
  }),
}));

vi.mock("@/stores/auth-store", () => ({
  useAuthStore: (selector: (state: { username: string }) => unknown) =>
    selector({ username: "alice" }),
}));

vi.mock("@/components/ui/dialog", () => ({
  Dialog: ({ children }: React.PropsWithChildren) => <>{children}</>,
  DialogContent: ({ children }: React.PropsWithChildren) => <div>{children}</div>,
  DialogDescription: ({ children }: React.PropsWithChildren) => <p>{children}</p>,
  DialogTitle: ({ children }: React.PropsWithChildren) => <h1>{children}</h1>,
}));

vi.mock("@/lib/queries/credits", async (original) => ({
  ...await original<typeof import("@/lib/queries/credits")>(),
  useCreditSummary: () => ({ data: creditState.summary ? { data: creditState.summary } : undefined }),
  useCreditPromotions: () => ({ data: undefined, isPending: false }),
  useCreditFilterOptions: () => ({ data: undefined }),
  useCreditTransactions: () => ({ data: { data: { items: creditState.transactions, total: creditState.transactions.length } }, isPending: false }),
}));

vi.mock("@/lib/queries/payments", () => ({
  useRechargePackages: () => ({ data: { data: { items: creditState.packages } }, isPending: false }),
  useCustomRechargeConfig: () => ({ data: { data: {
    enabled: true, credits_per_cny: 100, min_credits: 100, max_credits: 50_000, quick_credits: [1000, 3000, 5000],
  } }, isPending: false }),
  useRechargeOrders: rechargeOrdersQuery,
}));
vi.mock("@/lib/queries/subscriptions", () => ({
  useSubscriptionBilling: () => ({ data: { data: { items: [] } }, isPending: false }),
  useMembership: () => ({ data: { data: { active: false } }, isPending: false }),
}));
vi.mock("@/components/credits/SubscriptionPanel", () => ({
  SubscriptionPanel: subscriptionPanel,
}));

function renderDialog(
  paymentAvailable: boolean | undefined,
  initialTab: "benefits" | "orders" | "usage" = "benefits",
) {
  return render(
    <CreditDetailsDialog
      open
      onOpenChange={vi.fn()}
      initialTab={initialTab}
      paymentAvailable={paymentAvailable}
    />,
  );
}

describe("credit dialogs", () => {
  beforeEach(() => {
    creditState.summary = undefined;
    creditState.transactions = [];
    creditState.packages = [];
    rechargeOrdersQuery.mockReset();
    rechargeOrdersQuery.mockReturnValue({ data: undefined, isPending: false });
    subscriptionPanel.mockClear();
    subscriptionPanel.mockReturnValue(<div>Subscription catalog and enterprise</div>);
  });

  it("keeps purchase options and order requests out of the usage view", () => {
    renderDialog(true, "usage");

    expect(screen.queryByRole("button", { name: "credits.centerModal.tabs.packages" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "credits.centerModal.tabs.custom" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "subscriptions.title" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "credits.centerModal.tabs.orders" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "credits.centerModal.tabs.usage" })).toBeInTheDocument();
    expect(rechargeOrdersQuery).not.toHaveBeenCalled();
  });

  it("keeps the requested billing tab while payment availability loads", () => {
    const view = renderDialog(undefined, "orders");

    expect(screen.getByRole("heading", { name: "credits.centerModal.tabs.orders" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("common.loading");
    expect(rechargeOrdersQuery).not.toHaveBeenCalled();

    view.rerender(<CreditDetailsDialog open onOpenChange={vi.fn()} initialTab="orders" paymentAvailable />);
    expect(rechargeOrdersQuery).toHaveBeenCalledWith({ enabled: true });
    expect(screen.getByRole("heading", { name: "credits.centerModal.tabs.orders" })).toBeInTheDocument();
  });

  it("falls back to usage when payment is disabled and billing history was requested", () => {
    renderDialog(false, "orders");

    expect(screen.getByRole("heading", { name: "credits.centerModal.tabs.usage" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "credits.centerModal.tabs.orders" })).not.toBeInTheDocument();
    expect(rechargeOrdersQuery).not.toHaveBeenCalled();
  });

  it("keeps transaction views out of recharge and hides purchase actions when availability changes", () => {
    const dialog = (paymentAvailable: boolean) => (
      <CreditRechargeDialog open onOpenChange={vi.fn()} initialTab="subscriptions" paymentAvailable={paymentAvailable} />
    );
    const view = render(dialog(true));
    expect(screen.getByText("Subscription catalog and enterprise")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "credits.centerModal.tabs.packages" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "credits.centerModal.tabs.custom" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "credits.centerModal.tabs.usage" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "credits.centerModal.tabs.orders" })).not.toBeInTheDocument();
    expect(rechargeOrdersQuery).not.toHaveBeenCalled();

    view.rerender(dialog(false));
    expect(screen.queryByText("Subscription catalog and enterprise")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "credits.centerModal.tabs.custom" })).not.toBeInTheDocument();
    expect(screen.getByText("credits.recharge.unavailable")).toBeInTheDocument();
  });

  it("updates the price for valid input and blocks checkout without rounding invalid input", () => {
    creditState.summary = { balance: 375, scope: "personal" };
    render(<CreditRechargeDialog open onOpenChange={vi.fn()} paymentAvailable />);
    const input = screen.getByRole("textbox", { name: "credits.centerModal.customCredits" });
    const actions = screen.getAllByRole("button", { name: "credits.centerModal.checkoutNext" });

    fireEvent.change(input, { target: { value: "3050" } });
    fireEvent.blur(input);
    expect(input).toHaveValue("3050");
    expect(input).toHaveAttribute("aria-invalid", "true");
    actions.forEach((button) => expect(button).toBeDisabled());

    fireEvent.change(input, { target: { value: "" } });
    expect(input).toHaveValue("");
    actions.forEach((button) => expect(button).toBeDisabled());

    fireEvent.change(input, { target: { value: "5000" } });
    expect(input).not.toHaveAttribute("aria-invalid");
    expect(screen.getAllByText(/^[¥￥]50$/)).toHaveLength(2);
    actions.forEach((button) => expect(button).toBeEnabled());
  });

  it.each([
    ["pro", "Most popular", "border-primary/35"],
    ["max", "Highest benefits", "border-warning/35"],
  ])("keeps the %s card highlighted when only one variant has a badge", (tier, badge, border) => {
    const variant = (index: number, optionBadge?: string): RechargePackage => ({
      package_id: `${tier}-${index}`,
      package_group_id: tier,
      name: tier,
      order_type: "personal_recharge",
      effective_org_id: null,
      payment_methods: ["alipay"],
      amount_cents: index * 1_000,
      base_credits: index * 1_000,
      gift_credits: 0,
      org_credit_cost: 0,
      currency: "CNY",
      sort_order: 0,
      variant_sort_order: index,
      badge: optionBadge,
    });
    creditState.packages = [variant(1), variant(2, badge), variant(3, " ")];
    render(<CreditRechargeDialog open onOpenChange={vi.fn()} initialTab="packages" paymentAvailable />);

    const card = screen.getByRole("article", { name: `credits.centerModal.packageTiers.${tier}.title` });
    expect(card).toHaveClass(border);
    expect(card).toHaveTextContent(badge);
    fireEvent.click(screen.getByRole("button", { name: "3,000" }));

    expect(screen.getByRole("button", { name: "3,000" })).toHaveAttribute("aria-pressed", "true");
    expect(card).toHaveClass(border);
    expect(card).toHaveTextContent(badge);
  });

  it.each(["personal", "org_member"])("shows the current %s account balance, not a dormant wallet", (scope) => {
    creditState.summary = {
      scope, balance: 3999, earned: 5000, spent: 1001, refunded: 0,
      dormant_personal_balance: scope === "org_member" ? 12345 : null,
      organization: scope === "org_member" ? { org_id: "org-a", name: "Organization A" } : null,
    };
    renderDialog(false, "orders");
    expect(screen.getAllByText("3,999").length).toBeGreaterThan(0);
    expect(screen.queryByText("12,345")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "credits.centerModal.tabs.usage" })).toBeInTheDocument();
  });
});


describe("credit transaction source", () => {
  it.each([
    ["payment_org_member_recharge", "credits.transactionSource.orgRecharge"],
    ["payment_personal_recharge", "credits.transactionSource.personalRecharge"],
  ])("labels %s instead of missing feature and model", (reason, label) => {
    creditState.transactions = [{ id: "recharge", reason, occurred_at: null, category: "earned",
      status: "completed", delta: 495, balance_after: 18398, feature_label: "", model: "", project_name: "" }];
    renderDialog(false, "orders");
    expect(screen.getByText(label)).toBeInTheDocument();
    expect(screen.getByText("credits.transactionSource.paymentReceived")).toBeInTheDocument();
    expect(screen.getByText("+495")).toBeInTheDocument();
  });

  it.each([
    ["org_credit_allocate", "orgAllocate", 100],
    ["org_credit_reduce", "orgReduce", -20],
    ["org_credit_departure_sweep", "orgDepartureSweep", -80],
    ["org_credit_refund_sweep", "orgRefundSweep", -5],
  ])("explains %s without inventing a historical balance", (reason, title, delta) => {
    creditState.transactions = [{ id: "transfer", reason, occurred_at: null,
      category: delta > 0 ? "earned" : "spent", status: "completed", delta,
      balance_after: null, feature_label: "", model: "", project_name: "" }];
    renderDialog(false, "orders");
    expect(screen.getByText(`credits.transactionSource.${title}`)).toBeInTheDocument();
    expect(screen.getByText("credits.transactionSource.orgTransfer")).toBeInTheDocument();
    expect(screen.getByText(`${delta > 0 ? "+" : ""}${delta}`)).toBeInTheDocument();
    expect(screen.queryByText("credits.transactionSource.paymentReceived")).not.toBeInTheDocument();
  });

  it.each([
    ["admin_credit_increase", "adminIncrease", "adminAdjustment", 1],
    ["admin_credit_decrease", "adminDecrease", "adminAdjustment", -300],
    ["admin_recharge", "adminRecharge", "adminRechargeReceived", 100],
  ])("explains %s without claiming an online payment", (reason, title, detail, delta) => {
    creditState.transactions = [{ id: "manual", reason, occurred_at: null, category: "earned",
      status: "completed", delta, balance_after: 18398, feature_label: "", model: "", project_name: "" }];
    renderDialog(false, "orders");
    expect(screen.getByText(`credits.transactionSource.${title}`)).toBeInTheDocument();
    expect(screen.getByText(`credits.transactionSource.${detail}`)).toBeInTheDocument();
    expect(screen.getByText(`${Number(delta) > 0 ? "+" : ""}${delta}`)).toBeInTheDocument();
    expect(screen.queryByText("credits.transactionSource.paymentReceived")).not.toBeInTheDocument();
  });

  it.each([undefined, "promotion_grant", "model_call_refund"])("does not call %s a recharge", (reason) => {
    creditState.transactions = [{ id: "other", reason, occurred_at: null, category: "earned",
      status: "completed", delta: 495, balance_after: 18398, feature_label: "Image generation",
      model: "Model A", project_name: "Project A" }];
    renderDialog(false, "orders");
    expect(screen.getByText("Image generation")).toBeInTheDocument();
    expect(screen.getByText("Model A")).toBeInTheDocument();
    expect(screen.queryByText("credits.transactionSource.paymentReceived")).not.toBeInTheDocument();
  });
});

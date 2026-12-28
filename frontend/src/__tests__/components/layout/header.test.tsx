// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { cloneElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { Header } from "@/components/layout/header";
import { featureEntrySeenKey } from "@/lib/feature-entry-state";

const runtimeState = vi.hoisted(() => ({ authRequired: true, isCe: false, phoneVisible: false }));
const authState = vi.hoisted(() => ({ username: "local", logout: vi.fn() }));
const resetUserSessionStateMock = vi.hoisted(() => vi.fn());
const settingsAccount = vi.hoisted(() => ({ current: undefined as Record<string, unknown> | undefined }));
const settingsPage = vi.hoisted(() => ({ current: undefined as string | undefined }));
const securityState = vi.hoisted(() => ({
  data: undefined as
    | undefined
    | { password_configured: boolean; phone: string | null; phone_masked: string | null },
}));
const brandingState = vi.hoisted(() => ({
  enabled: null as boolean | null,
  data: undefined as undefined | {
    schema_version: 1;
    organization: { org_id: string; name: string };
    branding: { logo_url: string; updated_at: string };
  },
}));

vi.mock("@/lib/reset-region-state", () => ({
  resetUserSessionState: resetUserSessionStateMock,
}));

vi.mock("@/lib/runtime-config", () => ({
  authRequired: () => runtimeState.authRequired,
  isCeRuntime: () => runtimeState.isCe,
  phoneOtpEntryVisible: () => runtimeState.phoneVisible,
}));

vi.mock("@/lib/queries/model-gateway", () => ({
  useModelGatewayConfig: () => ({ data: undefined }),
}));

vi.mock("@/components/settings/settings-dialog", () => ({
  SettingsDialog: ({ open, account, initialPage }: { open: boolean; account: Record<string, unknown>; initialPage?: string }) => {
    settingsAccount.current = account;
    settingsPage.current = initialPage;
    return open ? <div role="dialog">Settings dialog</div> : null;
  },
}));

vi.mock("@/components/settings/freezone-skill-recipe-settings", () => ({
  FreezoneSkillsDialog: ({ initialKind }: { initialKind: string }) => <div role="dialog">Skill library {initialKind}</div>,
}));

vi.mock("@/lib/queries/auth", () => ({
  useAccountSecurity: () => securityState,
}));

vi.mock("@/lib/queries/org-branding", () => ({
  useOrgBranding: (enabled: boolean) => {
    brandingState.enabled = enabled;
    return { data: brandingState.data };
  },
}));

vi.mock("@tanstack/react-router", () => ({
  Link: ({
    children,
    to,
    ...props
  }: React.ComponentProps<"a"> & { to?: string }) => (
    <a href={to} {...props}>{children}</a>
  ),
  useNavigate: () => vi.fn(),
  useParams: () => ({}),
  useRouterState: ({ select }: { select: (state: { location: { pathname: string } }) => string }) =>
    select({ location: { pathname: "/" } }),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) =>
      ({
        "app.logoHomeTooltip": "Home",
        "header.settings": "Feature Settings",
        "settings.pages.freezoneSkills": "Skill library",
        "header.account.open": "Open account",
        "header.notifications": "Announcement Center",
        "notifications.title": "Announcement Center",
        "notifications.announcements": "Announcements",
        "notifications.highlights": "Release highlights",
        "header.account.changeAvatar": "Change avatar",
        "header.account.changePassword": "Change password",
        "header.account.setPassword": "Set password",
        "header.account.phoneBinding.title": "Bind phone",
        "header.account.selectLanguage": "Select language",
        "header.account.languageChinese": "Chinese",
        "header.account.languageEnglish": "English",
        "auth.logout": "Log out",
      })[key] ?? key,
    i18n: {
      language: "en",
      resolvedLanguage: "en",
      changeLanguage: vi.fn(),
    },
  }),
}));

vi.mock("@/stores/auth-store", () => ({
  useAuthStore: () => authState,
}));

vi.mock("@/stores/app-store", () => ({
  useAppStore: () => vi.fn(),
}));

vi.mock("@/components/layout/credit-balance-badge", () => ({
  CreditBalanceBadge: () => <div data-testid="credit-balance" />,
}));

vi.mock("@/components/task-center/header-entry", () => ({
  HeaderEntry: () => <button type="button">Tasks</button>,
}));

vi.mock("@/components/ui/button", () => ({
  Button: ({ children, ...props }: React.ComponentProps<"button">) => (
    <button type="button" {...props}>
      {children}
    </button>
  ),
}));

vi.mock("@/components/ui/tooltip", () => ({
  TooltipProvider: ({ children }: React.PropsWithChildren) => <>{children}</>,
  Tooltip: ({ children }: React.PropsWithChildren) => <>{children}</>,
  TooltipTrigger: ({
    children,
    render,
  }: React.PropsWithChildren<{ render?: React.ReactElement }>) =>
    render ? cloneElement(render, {}, children) : <>{children}</>,
  TooltipContent: ({ children }: React.PropsWithChildren) => <>{children}</>,
}));

function renderHeader() {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <Header />
    </QueryClientProvider>,
  );
}

describe("Header runtime gating", () => {
  beforeEach(() => {
    localStorage.clear();
    runtimeState.authRequired = true;
    runtimeState.isCe = false;
    runtimeState.phoneVisible = false;
    authState.username = "local";
    authState.logout.mockReset();
    resetUserSessionStateMock.mockReset();
    brandingState.enabled = null;
    brandingState.data = undefined;
    securityState.data = undefined;
  });

  it.each([true, false])("shows Piko Town only in EE and keeps the other Piko entries (CE: %s)", async (ce) => {
    runtimeState.isCe = ce;
    const user = userEvent.setup();
    renderHeader();
    await user.hover(screen.getByRole("button", { name: "Piko Piko" }));
    expect(await screen.findByText("header.pikoHub.companion")).toBeVisible();
    expect(screen.getByText("header.pikoHub.play")).toBeVisible();
    expect(Boolean(screen.queryByText("header.pikoHub.world"))).toBe(!ce);
  });

  it("keeps the Piko reminder on hover, then dismisses and persists it on entry click", async () => {
    const user = userEvent.setup();
    const view = renderHeader();
    const entry = screen.getByRole("button", { name: "Piko Piko" });
    const dot = () => entry.querySelector('[data-slot="notification-dot"]');
    expect(dot()).not.toBeNull();

    await user.hover(entry);
    expect(await screen.findByText("New")).toBeInTheDocument();
    expect(screen.queryByText("Beta")).not.toBeInTheDocument();
    expect(dot()).not.toBeNull();

    await user.click(entry);
    expect(dot()).toBeNull();
    expect(localStorage.getItem(featureEntrySeenKey("piko-hub-v1", "local"))).toBe("seen");

    view.unmount();
    renderHeader();
    expect(screen.getByRole("button", { name: "Piko Piko" }).querySelector('[data-slot="notification-dot"]')).toBeNull();
  });

  it.each(["{Enter}", " ", "{ArrowDown}"])("dismisses the Piko reminder on keyboard activation (%s)", async (key) => {
    const user = userEvent.setup();
    renderHeader();
    const entry = screen.getByRole("button", { name: "Piko Piko" });
    entry.focus();
    await user.keyboard(key);
    expect(await screen.findByText("New")).toBeInTheDocument();
    expect(entry.querySelector('[data-slot="notification-dot"]')).toBeNull();
  });

  it("reads branding only for an authenticated EE session and renders it in the home link", () => {
    brandingState.data = {
      schema_version: 1,
      organization: { org_id: "org-1", name: "Claymore" },
      branding: {
        logo_url: "/assets/org-brand/org-1/logo",
        updated_at: "2026-08-21T10:00:00Z",
      },
    };

    renderHeader();

    expect(brandingState.enabled).toBe(true);
    expect(screen.getByRole("link", { name: "Home — Claymore" })).toBeInTheDocument();
    expect(screen.queryByRole("img", { name: "Claymore" })).not.toBeInTheDocument();

    fireEvent.error(screen.getByTestId("organization-brand").querySelector("img")!);
    expect(screen.queryByTestId("organization-brand")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Home — Claymore" })).toBeInTheDocument();
  });

  it("disables branding in CE", () => {
    runtimeState.isCe = true;
    renderHeader();
    expect(brandingState.enabled).toBe(false);
  });

  it("keeps settings available in the avatar menu in EE runtime", async () => {
    runtimeState.isCe = false;

    renderHeader();

    expect(screen.queryByRole("button", { name: "Feature Settings" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Open account"));
    fireEvent.click(await screen.findByRole("button", { name: "Feature Settings" }));

    expect(screen.getByRole("dialog")).toHaveTextContent("Settings dialog");
    expect(screen.queryByText("Change avatar")).not.toBeInTheDocument();
  });

  it("renders logout in the account panel when runtime requires auth", async () => {
    renderHeader();

    fireEvent.mouseEnter(screen.getByLabelText("Open account").parentElement!);

    expect(await screen.findByText("Log out")).toBeInTheDocument();
    expect(screen.queryByText("Change password")).not.toBeInTheDocument();
    expect(settingsAccount.current?.onPasswordChanged).toBeTypeOf("function");
  });

  it("shows a masked phone and first-password action for a passwordless account", async () => {
    securityState.data = {
      password_configured: false,
      phone: "+8613800138000",
      phone_masked: "138****8000",
    };
    renderHeader();

    fireEvent.mouseEnter(screen.getByLabelText("Open account").parentElement!);

    expect(await screen.findByText("138****8000")).toBeInTheDocument();
    expect(settingsAccount.current?.passwordConfigured).toBe(false);
  });

  it.each([false, true])("gates first phone binding on phone entry visibility (%s)", async (visible) => {
    runtimeState.phoneVisible = visible;
    securityState.data = { password_configured: true, phone: null, phone_masked: null };
    renderHeader();
    fireEvent.mouseEnter(screen.getByLabelText("Open account").parentElement!);
    await screen.findByText("Log out");
    expect(screen.queryByText("Bind phone") !== null).toBe(visible);
  });

  it("does not offer replacing an existing phone", async () => {
    runtimeState.phoneVisible = true;
    securityState.data = { password_configured: true, phone: "+8613800138000", phone_masked: "138****8000" };
    renderHeader();
    fireEvent.mouseEnter(screen.getByLabelText("Open account").parentElement!);
    await screen.findByText("Log out");
    expect(screen.queryByText("Bind phone")).not.toBeInTheDocument();
  });

  it("moves the announcement entry from the header actions into the account panel", async () => {
    renderHeader();

    expect(screen.queryByRole("button", { name: "Announcement Center" })).not.toBeInTheDocument();

    fireEvent.mouseEnter(screen.getByLabelText("Open account").parentElement!);

    expect(
      await screen.findByRole("button", { name: "Announcement Center" }),
    ).toBeInTheDocument();
  });

  // 回归用例：独立公告按钮被删掉后，账号头像成了公告中心的唯一入口。它当时只绑了
  // onMouseEnter —— 触屏没有 hover、键盘也激活不了，公告中心等于对这两类用户消失。
  it("opens the account panel on click so the announcement entry survives without hover", async () => {
    const user = userEvent.setup();
    renderHeader();

    const trigger = screen.getByLabelText("Open account");
    expect(trigger).toHaveAttribute("aria-expanded", "false");

    await user.click(trigger);

    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(
      await screen.findByRole("button", { name: "Announcement Center" }),
    ).toBeInTheDocument();
  });

  it("hands keyboard focus to the announcement tabs and returns it to the avatar", async () => {
    const user = userEvent.setup();
    renderHeader();

    const avatar = screen.getByRole("button", { name: "Open account" });
    avatar.focus();
    await user.keyboard("{Enter}");

    const entry = await screen.findByRole("button", { name: "Announcement Center" });
    entry.focus();
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("dialog", { name: "Announcement Center" })).toBeVisible();
    await waitFor(() => expect(screen.getByRole("tab", { name: "Announcements" })).toHaveFocus());

    await user.keyboard("{ArrowRight}{Enter}");
    expect(screen.getByRole("tab", { name: "Release highlights" })).toHaveAttribute("aria-selected", "true");

    await user.keyboard("{Escape}");
    await waitFor(() => expect(avatar).toHaveFocus());
  });

  it("opens the Skill library separately from Feature Settings in the avatar menu", async () => {
    renderHeader();

    fireEvent.click(screen.getByRole("button", { name: "Open account" }));
    expect(await screen.findByRole("button", { name: "Feature Settings" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Skill library" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent("Skill library skills");
  });

  it("opens the standalone Skill library from a cross-region entry", async () => {
    renderHeader();

    window.dispatchEvent(new CustomEvent("dramaclaw-open-settings-dialog", {
      detail: { page: "freezone-skills" },
    }));

    expect(await screen.findByRole("dialog")).toHaveTextContent("Skill library skills");
    expect(settingsPage.current).toBeUndefined();
  });

  it("opens with the keyboard, lands focus inside the panel and closes on Escape", async () => {
    const user = userEvent.setup();
    renderHeader();

    const trigger = screen.getByLabelText("Open account");
    trigger.focus();
    await user.keyboard("{Enter}");

    // 面板 portal 到 body 末尾，Tab 走不进去，所以打开时必须主动把焦点送进第一项。
    expect(await screen.findByRole("button", { name: "Feature Settings" })).toHaveFocus();

    await user.keyboard("{Escape}");

    await waitFor(() => {
      expect(
        screen.queryByRole("button", { name: "Announcement Center" }),
      ).not.toBeInTheDocument();
    });
    expect(trigger).toHaveFocus();
  });

  it("closes the pinned panel on a second click and on an outside pointer press", async () => {
    const user = userEvent.setup();
    renderHeader();

    const trigger = screen.getByLabelText("Open account");

    await user.click(trigger);
    await screen.findByRole("button", { name: "Announcement Center" });
    await user.click(trigger);
    await waitFor(() => {
      expect(
        screen.queryByRole("button", { name: "Announcement Center" }),
      ).not.toBeInTheDocument();
    });

    await user.click(trigger);
    await screen.findByRole("button", { name: "Announcement Center" });
    fireEvent.pointerDown(document.body);
    await waitFor(() => {
      expect(
        screen.queryByRole("button", { name: "Announcement Center" }),
      ).not.toBeInTheDocument();
    });
  });

  it("keeps a click-opened panel open when the pointer leaves it", async () => {
    const user = userEvent.setup();
    renderHeader();

    const trigger = screen.getByLabelText("Open account");
    await user.click(trigger);
    await screen.findByRole("button", { name: "Announcement Center" });

    // 悬停打开的面板移开就收；点击「钉住」的不该被 mouseleave 收走，
    // 否则触屏点开后手指一抬内容就没了。
    fireEvent.mouseLeave(trigger.parentElement!);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Announcement Center" })).toBeInTheDocument();
    });
  });

  it("hides logout when runtime does not require auth while keeping the local identity", async () => {
    runtimeState.authRequired = false;

    renderHeader();

    fireEvent.mouseEnter(screen.getByLabelText("Open account").parentElement!);

    await waitFor(() => {
      expect(screen.getByText("local")).toBeInTheDocument();
    });
    expect(screen.queryByText("Log out")).not.toBeInTheDocument();
    expect(screen.queryByText("Change password")).not.toBeInTheDocument();
    expect(settingsAccount.current?.onPasswordChanged).toBeUndefined();
  });

  it("purges user-scoped caches after logout so the next account can't see stale data", async () => {
    // 回归用例：手动退出是 SPA 内部跳转，不清 QueryClient 的话换账号登录后
    // projectSummaries 还在 staleTime 内，新账号会看到上一个账号的项目列表。
    authState.logout.mockResolvedValue(undefined);

    renderHeader();

    fireEvent.mouseEnter(screen.getByLabelText("Open account").parentElement!);
    fireEvent.click(await screen.findByText("Log out"));

    await waitFor(() => {
      expect(resetUserSessionStateMock).toHaveBeenCalled();
    });
    expect(authState.logout).toHaveBeenCalled();
  });

});

// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { readFileSync } from "node:fs";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ReleaseFeed } from "@/lib/queries/release-notifications";

const feedState = vi.hoisted<{ feed: ReleaseFeed }>(() => ({
  feed: {
    source: "local_file+github",
    current_version: "1.0.2",
    current_tag: "v1.0.2",
    current_items: [
      {
        id: "release:v1.0.2:abc12345",
        kind: "release",
        icon: "sparkles",
        title: "Current highlight",
        body: "Current body",
      },
    ],
    update_available: true,
    latest_version: "1.0.5",
    latest_tag: "v1.0.5",
    release_url: "https://example.test/v1.0.5",
    update_items: [],
    attention: "high",
    latest_published_at: "2026-07-01T08:00:00Z",
  },
}));

vi.mock("@/lib/queries/release-notifications", () => ({
  useReleaseNotifications: () => ({ data: { ok: true, data: feedState.feed }, isLoading: false }),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, vars?: Record<string, string>) =>
      ({
        "notifications.title": "Announcement Center",
        "notifications.close": "Close announcement center",
        "notifications.empty": "No announcements",
        "notifications.announcements": "Announcements",
        "notifications.highlights": "Release highlights",
        "notifications.currentVersion": `Current version ${vars?.version}`,
        "notifications.upgrade.title": `New version ${vars?.version} available`,
        "notifications.upgrade.body": "Open the release page to update.",
        "notifications.upgrade.open": "Update",
        "notifications.upgrade.skip": "Skip this version",
      })[key] ?? key,
    i18n: { language: "en", resolvedLanguage: "en" },
  }),
}));

vi.mock("@/components/ui/button", () => ({
  Button: ({ children, ...props }: React.ComponentProps<"button">) => (
    <button type="button" {...props}>
      {children}
    </button>
  ),
}));

import { NotificationDrawer } from "@/components/notifications/notification-drawer";

const drawerSource = readFileSync("src/components/notifications/notification-drawer.tsx", "utf8");
const cardStyles = readFileSync(
  "src/components/notifications/announcement-card.module.css",
  "utf8",
);

describe("NotificationDrawer release feed behavior", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it("matches the login announcement card surface without a title icon", () => {
    expect(drawerSource).toContain("SharedAnnouncementCard");
    expect(cardStyles).toContain("grid-template-columns: 34px minmax(0, 1fr)");
    expect(cardStyles).toContain("border-radius: 14px");
    expect(cardStyles).toContain("border: 1px solid rgba(255, 255, 255, 0.075)");
    expect(drawerSource).not.toMatch(/<header[\s\S]*?<Bell[\s\S]*?<h2/);
    expect(drawerSource).toContain("overflow-y-auto px-5 pb-3 pt-1");
    expect(drawerSource).not.toContain("pl-2 pr-4");
    expect(cardStyles).toContain("font-size: 10.5px");
  });

  it("opens on announcements and keeps the current version highlights in a separate tab", async () => {
    const onUpgradeStateChange = vi.fn();

    render(
      <NotificationDrawer
        open={true}
        onOpenChange={vi.fn()}
        onUpgradeStateChange={onUpgradeStateChange}
      />,
    );

    expect(await screen.findByText("New version v1.0.5 available")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Announcements" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("Current highlight")).not.toBeVisible();
    expect(localStorage.getItem("dramaclaw:release-upgrade:v1.0.5")).toBe("seen");
    expect(onUpgradeStateChange).toHaveBeenCalled();

    fireEvent.click(screen.getByRole("tab", { name: "Release highlights" }));

    expect(screen.getByText("Current version v1.0.2")).toBeVisible();
    expect(screen.getByText("Current highlight")).toBeVisible();
    expect(screen.getByText("New version v1.0.5 available")).not.toBeVisible();
    expect(screen.getByText("Current highlight").closest("article")?.querySelector("time")).toBeNull();
  });

  it("can skip an upgrade version without hiding release history", async () => {
    const { rerender } = render(
      <NotificationDrawer open={true} onOpenChange={vi.fn()} onUpgradeStateChange={vi.fn()} />,
    );

    fireEvent.click(await screen.findByText("Skip this version"));

    await waitFor(() => {
      expect(localStorage.getItem("dramaclaw:release-upgrade:v1.0.5")).toBe("skipped");
    });
    fireEvent.click(screen.getByRole("tab", { name: "Release highlights" }));
    expect(screen.getByText("Current highlight")).toBeVisible();

    rerender(<NotificationDrawer open={false} onOpenChange={vi.fn()} />);
    rerender(<NotificationDrawer open onOpenChange={vi.fn()} />);

    expect(screen.getByRole("tab", { name: "Announcements" })).toHaveAttribute("aria-selected", "true");
    expect(localStorage.getItem("dramaclaw:release-upgrade:v1.0.5")).toBe("skipped");
  });

  it("shows the same remote announcements as the login announcement center", async () => {
    render(
      <NotificationDrawer
        open={true}
        onOpenChange={vi.fn()}
        announcements={[
          {
            id: "channel-release-2026-08",
            publishedAt: "2026-08-24T10:00:00+08:00",
            i18n: {
              en: {
                title: "Channel release update",
                body: "The <hl>channel release</hl> arrives at <time>18:00</time>.",
              },
            },
          },
        ]}
      />,
    );

    expect(await screen.findByRole("heading", { name: "Announcement Center" })).toBeInTheDocument();
    expect(screen.getByText("Channel release update")).toBeInTheDocument();
    expect(
      screen.getByText(
        (_content, element) =>
          element?.tagName === "P" &&
          element.textContent === "The channel release arrives at 18:00.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("channel release").className).toMatch(/highlight/);
    expect(screen.getByText("18:00").className).toMatch(/highlightTime/);
  });

  it("dims messages only after 30 full days and keeps undated rows at full strength", () => {
    const now = vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-12-07T12:00:00Z"));
    const messages = [
      ["Older message", "2026-11-07T11:59:59Z"],
      ["Exactly 30 days old", "2026-11-07T12:00:00Z"],
      ["Recent message", "2026-12-06T12:00:00Z"],
    ] as const;

    try {
      render(
        <NotificationDrawer
          open
          onOpenChange={vi.fn()}
          announcements={messages.map(([title, publishedAt]) => ({
            id: title,
            publishedAt,
            i18n: { en: { title, body: "Announcement body" } },
          }))}
        />,
      );

      expect(screen.getByText("Older message").closest("article")?.className).toMatch(/older/);
      for (const title of ["Exactly 30 days old", "Recent message", "Current highlight"]) {
        const card = screen.getByText(title).closest("article");
        expect(card).toBeInTheDocument();
        expect(card?.className).not.toMatch(/older/);
      }
    } finally {
      now.mockRestore();
    }
  });
});

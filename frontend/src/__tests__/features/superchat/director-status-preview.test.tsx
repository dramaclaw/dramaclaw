// SPDX-License-Identifier: Elastic-2.0
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import DirectorStatusPreview, { type DirectorStatusProps } from "@/features/superchat/director-status-preview";

vi.mock("@/components/piko-bot", () => ({ PikoBot: () => null }));

const idle: DirectorStatusProps = {
  busy: false, connected: true, focused: false, drafting: false, confirming: false, replying: false,
  turnId: null, stoppedTurn: null, activity: null, failed: false,
};
const active = { ...idle, busy: true, turnId: "one" };

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { cleanup(); vi.useRealTimers(); });

function setup() {
  const { rerender, container } = render(<DirectorStatusPreview {...idle} />);
  return (props: DirectorStatusProps) => {
    rerender(<DirectorStatusPreview {...props} />);
    return container.querySelector("[data-piko-state]")?.getAttribute("data-piko-state");
  };
}

it("shows the bot on focus and waits for content before prompting to send", () => {
  const { container, rerender, getByLabelText } = render(<DirectorStatusPreview {...idle} focused />);
  const bot = container.querySelector("[data-piko-state]");
  expect(bot).toHaveAttribute("data-piko-state", "idle");
  const status = getByLabelText("今天想从哪一幕开始？");
  rerender(<DirectorStatusPreview {...idle} focused drafting />);
  expect(bot).toHaveAttribute("data-piko-state", "listening");
  expect(status).toHaveAttribute("aria-label", "等待发送");
  expect(status).toHaveTextContent("今天想从哪一幕开始？");
  expect(status).toHaveTextContent("等待发送");
  rerender(<DirectorStatusPreview {...idle} focused />);
  expect(status).toHaveAttribute("aria-label", "今天想从哪一幕开始？");
  rerender(<DirectorStatusPreview {...active} focused />);
  expect(bot).toHaveAttribute("data-piko-state", "thinking");
  expect(status).not.toHaveAttribute("aria-label", "今天想从哪一幕开始？");
});

it("follows structured events and gives confirmation and reconnecting priority", () => {
  const state = setup();
  expect(state(idle)).toBeUndefined();
  expect(state({ ...idle, drafting: true })).toBe("listening");
  expect(state(active)).toBe("thinking");
  act(() => vi.advanceTimersByTime(10000));
  expect(state(active)).toBe("humming");
  expect(state({ ...active, activity: { kind: "plan", label: "搜索素材" } })).toBe("working");
  const tool = (name: string) => ({ ...active, activity: { kind: "tool" as const, name, label: "执行中" } });
  expect(state(tool("search_assets"))).toBe("searching");
  expect(state(tool("generate_video"))).toBe("orbit");
  expect(state(tool("other"))).toBe("working");
  expect(state({ ...active, replying: true })).toBe("writing");
  expect(state({ ...active, confirming: true, replying: true })).toBe("curious");
  expect(state({ ...active, connected: false, confirming: true })).toBe("loading");
});

it("clears feedback on the next turn and never celebrates cancelled text", () => {
  const state = setup();
  state({ ...active, replying: true });
  expect(state({ ...idle, stoppedTurn: "one" })).toBe("idle");
  state({ ...active, turnId: "two" });
  expect(state({ ...idle, failed: true })).toBe("confused");
  expect(state({ ...active, turnId: "three", failed: true, replying: true })).toBe("writing");
  expect(state({ ...idle, focused: true, failed: true })).toBe("happy");
  act(() => vi.advanceTimersByTime(1400));
  expect(state({ ...idle, focused: true })).toBe("idle");
});

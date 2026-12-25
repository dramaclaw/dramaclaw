// SPDX-License-Identifier: Elastic-2.0
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import DirectorStatus, { type DirectorStatusProps } from "@/features/superchat/director-status";
import zh from "../../../../public/locales/zh/translation.json";

vi.mock("@/components/piko-bot", () => ({ PikoBot: () => null }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => {
      const status = key.replace("aiAssistant.directorStatus.", "") as keyof typeof zh.aiAssistant.directorStatus;
      return zh.aiAssistant.directorStatus[status] ?? key;
    },
  }),
}));

const idle: DirectorStatusProps = {
  busy: false, connected: true, focused: false, drafting: false, confirming: false, replying: false,
  turnId: null, stoppedTurn: null, activity: null, failed: false, recording: false, dragging: false, draftText: "",
};
const active = { ...idle, busy: true, turnId: "one" };

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(Math, "random").mockReturnValue(0);
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); });

function setup() {
  const { rerender, container } = render(<DirectorStatus {...idle} />);
  return (props: DirectorStatusProps) => {
    rerender(<DirectorStatus {...props} />);
    return container.querySelector("[data-piko-state]")?.getAttribute("data-piko-state");
  };
}

it("shows the bot on focus and waits for content before prompting to send", () => {
  const { container, rerender, getByLabelText } = render(<DirectorStatus {...idle} focused />);
  const bot = container.querySelector("[data-piko-state]");
  expect(bot).toHaveAttribute("data-piko-state", "idle");
  const status = getByLabelText("今天想从哪一幕开始？");
  rerender(<DirectorStatus {...idle} focused drafting />);
  expect(bot).toHaveAttribute("data-piko-state", "listening");
  expect(status).toHaveAttribute("aria-label", "等待发送");
  expect(status).toHaveTextContent("今天想从哪一幕开始？");
  expect(status).toHaveTextContent("等待发送");
  rerender(<DirectorStatus {...idle} focused />);
  expect(status).toHaveAttribute("aria-label", "今天想从哪一幕开始？");
  rerender(<DirectorStatus {...active} focused />);
  expect(bot).toHaveAttribute("data-piko-state", "sending");
  act(() => vi.advanceTimersByTime(960));
  expect(bot).toHaveAttribute("data-piko-state", "thinking");
  expect(status).not.toHaveAttribute("aria-label", "今天想从哪一幕开始？");
});

it("follows structured events and gives confirmation and reconnecting priority", () => {
  const state = setup();
  expect(state(idle)).toBeUndefined();
  expect(state({ ...idle, drafting: true, focused: true })).toBe("listening");
  expect(state(active)).toBe("sending");
  act(() => vi.advanceTimersByTime(960));
  expect(state(active)).toBe("thinking");
  act(() => vi.advanceTimersByTime(9040));
  expect(state(active)).toBe("humming");
  expect(state({ ...active, activity: { kind: "plan", label: "搜索素材" } })).toBe("working");
  const tool = (label: string) => ({ ...active, activity: { kind: "tool" as const, label } });
  expect(state(tool("正在搜索素材"))).toBe("working");
  expect(state(tool("正在生成视频"))).toBe("working");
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
  expect(state({ ...active, turnId: "three", failed: true, replying: true })).toBe("working");
  expect(state({ ...idle, focused: true, failed: true })).toBe("playful");
  act(() => vi.advanceTimersByTime(2000));
  act(() => vi.advanceTimersByTime(120));
  expect(state({ ...idle, focused: true })).toBe("notifying");
  act(() => vi.advanceTimersByTime(1700));
  expect(state({ ...idle, focused: true })).toBe("idle");
});

it("uses different animations in consecutive turns and keeps each phase stable while streaming", () => {
  const state = setup();
  expect(state({ ...idle, recording: true, drafting: true })).toBe("dictating");
  expect(state({ ...idle, dragging: true })).toBe("dragging");
  expect(state({ ...active, activity: { kind: "plan", label: "正在写计划" } })).toBe("working");
  expect(state({ ...active, replying: true })).toBe("writing");
  expect(state(idle)).toBe("happy");

  const next = { ...active, turnId: "next" };
  expect(state(next)).toBe("sending");
  act(() => vi.advanceTimersByTime(960));
  expect(state(next)).toBe("curious");
  expect(state({ ...next, activity: { kind: "plan", label: "正在写计划" } })).toBe("progress");
  expect(state({ ...next, activity: { kind: "plan", label: "正在检查计划" } })).toBe("progress");
  expect(state({ ...next, replying: true })).toBe("receiving");
  expect(state({ ...next, replying: true, focused: true })).toBe("receiving");
  expect(state({ ...idle, focused: true })).toBe("proud");
  act(() => vi.advanceTimersByTime(2000));
  act(() => vi.advanceTimersByTime(120));
  expect(state({ ...idle, focused: true })).toBe("notifying");
  act(() => vi.advanceTimersByTime(1700));
  expect(state({ ...idle, focused: true })).toBe("idle");
});

it("draws replies and completion motions from separate pools with no immediate repeats", () => {
  vi.mocked(Math.random).mockReturnValue(0.99);
  const state = setup();
  const finish = (turnId: string) => {
    const reply = state({ ...active, turnId, replying: true });
    return [reply, state(idle)];
  };
  expect(finish("random-first")).toEqual(["orbit", "surprised"]);
  vi.mocked(Math.random).mockReturnValue(0);
  expect(["two", "three", "four", "five", "six"].map(finish))
    .toEqual([["writing", "happy"], ["receiving", "proud"], ["working", "playful"], ["humming", "excited"], ["radar", "notifying"]]);
  vi.mocked(Math.random).mockReturnValue(0.7);
  expect(finish("new-pass")).toEqual(["humming", "excited"]);
});

it("keeps a draft accent stable through typing, then varies it only after an editing pause", () => {
  const state = setup();
  const focused = { ...idle, focused: true };
  const draft = { ...focused, drafting: true, draftText: "开场" };
  expect(state(focused)).toBe("idle");
  act(() => vi.advanceTimersByTime(120));
  expect(state(focused)).toBe("notifying");
  expect(state(draft)).toBe("listening");
  act(() => vi.advanceTimersByTime(120));
  expect(state(draft)).toBe("curious");
  act(() => vi.advanceTimersByTime(1900));
  expect(state(draft)).toBe("listening");
  act(() => vi.advanceTimersByTime(4000));
  const edited = { ...draft, draftText: "开场镜头" };
  expect(state(edited)).toBe("listening");
  act(() => vi.advanceTimersByTime(6400));
  expect(state(edited)).toBe("listening");
  act(() => vi.advanceTimersByTime(100));
  expect(state(edited)).toBe("shy");
  act(() => vi.advanceTimersByTime(1500));
  expect(state(edited)).toBe("listening");
  act(() => vi.advanceTimersByTime(6500));
  expect(state(edited)).toBe("curious");
});

it("uses distinct opening cues while keeping streaming and completion independent of the animation", () => {
  const { container, rerender, getByLabelText } = render(<DirectorStatus {...active} />);
  const bot = container.querySelector("[data-piko-state]");
  expect(bot).toHaveAttribute("data-piko-cue", "lift");
  rerender(<DirectorStatus {...active} replying />);
  expect(getByLabelText("正在回复")).toBeInTheDocument();
  expect(bot).toHaveAttribute("data-piko-cue", "nod");
  rerender(<DirectorStatus {...idle} />);
  expect(getByLabelText("已回复")).toBeInTheDocument();
  expect(bot).toHaveAttribute("data-piko-cue", "glance");
});

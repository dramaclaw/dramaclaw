// SPDX-License-Identifier: Elastic-2.0
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { enter, sample, type State } from "@/components/piko-bot/motion";
import { applyOpeningCue, type PikoBotCue } from "@/components/piko-bot/opening-cue";
import DirectorStatus, { type DirectorStatusProps } from "@/features/superchat/director-status";
import zh from "../../../../public/locales/zh/translation.json";

vi.mock("@/components/piko-bot", () => ({
  PikoBot: ({ speed, restartKey }: { speed: number; restartKey?: string }) => (
    <span data-speed={speed} data-restart-key={restartKey} />
  ),
}));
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
  act(() => vi.advanceTimersToNextFrame());
  expect(bot).toHaveAttribute("data-piko-state", "notifying");
  const status = getByLabelText("今天想从哪一幕开始？");
  rerender(<DirectorStatus {...idle} focused drafting />);
  act(() => vi.advanceTimersToNextFrame());
  expect(bot).toHaveAttribute("data-piko-state", "curious");
  expect(status).toHaveAttribute("aria-label", "等待发送");
  expect(status).toHaveTextContent("今天想从哪一幕开始？");
  expect(status).toHaveTextContent("等待发送");
  rerender(<DirectorStatus {...idle} focused />);
  act(() => vi.advanceTimersToNextFrame());
  expect(bot).toHaveAttribute("data-piko-state", "curious");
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
  const draft = { ...idle, drafting: true, focused: true };
  expect(state(draft)).toBe("listening");
  act(() => vi.advanceTimersToNextFrame());
  expect(state(draft)).toBe("curious");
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
  act(() => vi.advanceTimersToNextFrame());
  expect(state({ ...idle, focused: true })).toBe("notifying");
  act(() => vi.advanceTimersByTime(1800));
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
  expect(state(next)).toBe("curious");
  act(() => vi.advanceTimersByTime(960));
  expect(state(next)).toBe("curious");
  expect(state({ ...next, activity: { kind: "plan", label: "正在写计划" } })).toBe("progress");
  expect(state({ ...next, activity: { kind: "plan", label: "正在检查计划" } })).toBe("progress");
  expect(state({ ...next, replying: true })).toBe("receiving");
  expect(state({ ...next, replying: true, focused: true })).toBe("receiving");
  expect(state({ ...idle, focused: true })).toBe("proud");
  act(() => vi.advanceTimersByTime(2000));
  act(() => vi.advanceTimersToNextFrame());
  expect(state({ ...idle, focused: true })).toBe("notifying");
  act(() => vi.advanceTimersByTime(1800));
  expect(state({ ...idle, focused: true })).toBe("idle");
});

it("cycles through five distinct send openings before repeating across both layouts", () => {
  const view = render(<DirectorStatus {...idle} />);
  const from = sample("listening", 0);
  const at = (seconds: number) => {
    const bot = view.container.querySelector("[data-piko-state]")!;
    const state = bot.getAttribute("data-piko-state") as State;
    const cue = bot.getAttribute("data-piko-cue") as PikoBotCue;
    const speed = Number(bot.querySelector("[data-speed]")!.getAttribute("data-speed"));
    const time = seconds * speed;
    return applyOpeningCue(sample(state, time, enter(from, "listening", state)), time, cue);
  };
  const openings = ["sending", "curious", "listening", "shy", "happy"];
  const poses = openings.map((state, index) => {
    const turnId = `send-${index}`;
    view.rerender(<DirectorStatus {...active} turnId={turnId} variant={index % 2 ? "freezone" : "default"} />);
    expect(view.getByLabelText("正在发送")).toBeInTheDocument();
    expect(view.container.querySelector("[data-piko-state]")).toHaveAttribute("data-piko-state", state);
    expect(view.container.querySelector("[data-restart-key]")).toHaveAttribute("data-restart-key", turnId);
    const pose = at(index === 0 ? .45 : .24);
    view.rerender(<DirectorStatus {...idle} />);
    return pose;
  });
  expect(poses[0].round).toBeGreaterThan(.6);
  expect(poses[1].x).toBeGreaterThan(12);
  expect(poses[2].stretch).toBeLessThan(.9);
  expect(poses[3].roll).toBeLessThan(-20);
  expect(poses[4].arch).toBeGreaterThan(.8);
  expect(poses[4].left).toBeLessThan(.2);

  vi.mocked(Math.random).mockReturnValue(0.99);
  view.rerender(<DirectorStatus {...active} turnId="refill" />);
  expect(view.container.querySelector("[data-piko-state]")).toHaveAttribute("data-piko-state", "shy");
});

it("gives a fast reply priority and never replays an interrupted send opening", () => {
  const view = render(<DirectorStatus {...active} />);
  act(() => vi.advanceTimersByTime(140));
  view.rerender(<DirectorStatus {...active} replying />);
  expect(view.getByLabelText("正在回复")).toBeInTheDocument();
  view.rerender(<DirectorStatus {...active} />);
  expect(view.container.querySelector("[data-piko-state]")).toHaveAttribute("data-piko-state", "thinking");
  expect(view.container.querySelector("[data-restart-key]")).toBeNull();
  view.rerender(<DirectorStatus {...active} turnId="next" />);
  expect(view.getByLabelText("正在发送")).toBeInTheDocument();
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
  act(() => vi.advanceTimersToNextFrame());
  expect(state(focused)).toBe("notifying");
  expect(state(draft)).toBe("listening");
  act(() => vi.advanceTimersToNextFrame());
  expect(state(draft)).toBe("curious");
  act(() => vi.advanceTimersByTime(450));
  expect(state({ ...draft, draftText: "正在整理开场" })).toBe("curious");
  act(() => vi.advanceTimersByTime(1350));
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

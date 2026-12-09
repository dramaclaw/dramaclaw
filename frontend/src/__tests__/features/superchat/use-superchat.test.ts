import { SUPPORTED } from "@/i18n/languages";
import { enT, zhT } from "@/__tests__/helpers/i18n-fixtures";
// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { act, fireEvent, render, renderHook, waitFor } from "@testing-library/react";
import { createElement } from "react";
import { useCanvasStore } from "@/stores/canvasStore";
import {
  normalizeCanvasChatCommandEnvelopesForValidation,
  workflowGenerationTargetsForPreflight,
} from "@/features/freezone/canvasChatCommands";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { normalizeMessage } from "@/features/superchat/message";
import { buildCanvasCommandToolResultPayload as buildCanvasCommandToolResultPayloadForTest } from "@/features/freezone/canvasCommandReceipt";
import i18next from "i18next";
import {
  SUPERCHAT_CANVAS_COMMAND_EVENT,
  abortTerminalGraceMsForTest,
  canvasContextToolResultFrameForTest,
  cancelAssistantClarificationsForTurnForTest,
  dedupeMessagesByIdForTest,
  dispatchCanvasCommandFrameForTest,
  freezoneCanvasCommandExecutionModeForTest,
  mergeHistorySnapshot,
  normalizeMessageForScopeForTest,
  pendingAssistantClarificationEventsForTurnForTest,
  removeSkillStudioStatusForTurnForTest,
  revealIncompleteSkillStudioDraftForTurnForTest,
  updatePendingSkillStudioDraftChunksFromToolFrameForTest,
  pruneOldMessageCaches,
  resolveUiEventTurnIdForTest,
  sanitizeMessagesForCache,
  shouldKeepActiveTurnAfterScopeSync,
  scopeForProjectForTest,
  scopeSessionKeyForTest,
  updateAssistantUiEventsForTest,
  upsertRuntimePartInMessagesForTest,
  upsertAssistantMessageForTest,
  upsertAssistantUiEventForTest,
  upsertServerAssistantMessageForTest,
  useSuperChat,
} from "@/features/superchat/use-superchat";
import {
  CANVAS_NODE_REFERENCE_ATTACHMENT_TYPE,
  CANVAS_NODE_REFERENCE_SCHEMA_VERSION,
  isCanvasNodeReferenceAttachment,
} from "@/features/freezone/chatNodeReferences";
import {
  CanvasCommandApprovalCardForTest,
  buildAssistantClarificationResponseForTest,
  activeAssistantClarificationIsSkillStudioRevisionForTest,
  AssistantClarificationSummaryCard,
  buildAssistantClarificationToolResultForTest,
  buildAssistantInteractionFlowItemsForTest,
  collapseRepeatedCanvasStatusFlowItemsForTest,
  collapseRepeatedCanvasStatusPartsForTest,
  amendCanvasApprovalWithAudioParamsForTest,
  amendCanvasApprovalWithImageParamsForTest,
  amendCanvasApprovalWithHumanReviewForTest,
  amendCanvasApprovalWithVideoParamsForTest,
  audioApprovalInitialParamsForTest,
  canvasApprovalRequiresAudioVoiceChoiceForTest,
  canvasApprovalRequiresManualUiActionForTest,
  canvasApprovalRequiresHumanReviewConfirmationForTest,
  clarificationQuestionsWithLiveModelCatalogsForTest,
  assistantClarificationCanSubmit,
  assistantClarificationCanSubmitRecommended,
  assistantClarificationGenerationCatalogIssue,
  assistantClarificationCanExitUnavailableVideoModel,
  assistantClarificationShowsRecommended,
  imageApprovalInitialParamsForTest,
  imageApprovalParamGroupsForTest,
  imageQualityOptionsForApprovalForTest,
  normalizeImageQualityForApprovalForTest,
  textApprovalInitialParamsForTest,
  videoApprovalInitialParamsForTest,
  videoApprovalParamGroupsForTest,
  buildSkillStudioCatalogSaveItemsForTest,
  buildSkillStudioDraftCancelToolResultForTest,
  buildSkillStudioDraftRevisionToolResultForTest,
  buildSkillStudioDraftToolResultForTest,
  normalizeSkillStudioDraftForCatalogForTest,
  skillStudioDraftFieldLabelsForTest,
  buildSkillStudioFlowItemsForTest,
  buildSkillStudioQuestionTimelineItemsForTest,
  buildSkillStudioQuestionResponseForTest,
  buildSkillStudioQuestionToolResultForTest,
  assistantClarificationEventIdentityForTest,
  assistantPartsPreferWideLayoutForTest,
  skillStudioDraftFooterTextForTest,
  skillStudioEventMatchesForTest,
  hydrateOrderedPartsWithUiEventsForTest,
  latestPendingAssistantClarificationEventForTest,
  latestPendingAssistantClarificationEventForActiveTurnForTest,
  latestPendingSkillStudioQuestionEventForTest,
  latestPendingSkillStudioQuestionEventForActiveTurnForTest,
  skillStudioQuestionEventIdentityForTest,
  agentRuntimeDisplayPartsForTest,
  assistantRuntimeShouldHideSettledToolStatusForTest,
  agentThoughtRuntimePresentationForTest,
  genericToolTitleForTest,
  toolStatusRuntimeTextForTest,
  messageIsWaitingForUserReplyForTest,
  messageHasSkillStudioUiEventForTest,
  messageHasAgentRuntimeActivityForTest,
  messageHasVisibleAgentProgressActivityForTest,
  messageIdForThinkingCanvasContextActivityForTest,
  mergeAdjacentAgentThoughtPartsForTest,
  mergeAdjacentToolStatusPartsForTest,
  shouldHideSkillStudioStatusOnlyMessageForTest,
  shouldShowComposerWaitingIndicator,
  skillStudioEvaluationDraftFieldsForTest,
  skillStudioReferencedRecipesForTest,
  skillStudioEventsFromUiEventsForTest,
  visibleCanvasContextActivitiesForMessageForTest,
  visibleAssistantOrderedPartsForMessageForTest,
  visibleAssistantClarificationTimelineItemsForTest,
  visibleSkillStudioEventsForMessageForTest,
} from "@/features/superchat/superchat-panel";
import type { ChatMessage, ChatMessagePart, ChatRole, ServerFrame } from "@/features/superchat/types";

const MESSAGE_CACHE_PREFIX = "superchat:messages:v2:";
const DAY_MS = 24 * 60 * 60 * 1000;
const apiPostMock = vi.hoisted(() => vi.fn((_url: string, _options?: unknown) => Promise.resolve({})));

it("keeps keyed notifications local and replaces a repeated message", async () => {
  apiPostMock.mockClear();
  localStorage.clear();
  const { result, unmount } = renderHook(() => useSuperChat({
    project: "local-notices", displayName: "Tester",
  }));
  const appended: boolean[] = [];
  try {
    await act(async () => {
      appended.push(await result.current.appendNotification("✅ 分镜图已完成。", "batch:b1"));
      appended.push(await result.current.appendNotification("✅ 分镜图已完成。", "batch:b1"));
    });
    expect(apiPostMock.mock.calls.map(([url]) => url))
      .not.toContain("api/v1/chat/notifications");
    expect(appended).toEqual([true, true]);
    expect(result.current.messages.map(({ id, role, text }) => ({ id, role, text }))).toEqual([
      { id: "task-notification:batch:b1", role: "assistant", text: "✅ 分镜图已完成。" },
    ]);
  } finally {
    unmount();
  }
});

it("adds an unkeyed notification locally with a generated id", async () => {
  apiPostMock.mockClear();
  localStorage.clear();
  const { result, unmount } = renderHook(() => useSuperChat({
    project: "local-notices", displayName: "Tester",
  }));
  let appended = false;
  try {
    await act(async () => {
      appended = await result.current.appendNotification("  ✅ 分镜图已完成。  ");
    });
    expect(apiPostMock.mock.calls.map(([url]) => url))
      .not.toContain("api/v1/chat/notifications");
    expect(appended).toBe(true);
    expect(result.current.messages).toHaveLength(1);
    expect(result.current.messages[0]).toMatchObject({
      id: expect.stringMatching(/^task-notification-/),
      role: "assistant",
      text: "✅ 分镜图已完成。",
    });
  } finally {
    unmount();
  }
});

it("does not POST chat history during a full live turn or its history snapshot", async () => {
  apiPostMock.mockClear();
  localStorage.clear();
  const sockets: TestSocket[] = [];
  const sent: Record<string, unknown>[] = [];
  class TestSocket {
    static OPEN = 1;
    readyState = 1;
    onopen: (() => void) | null = null;
    onmessage: ((event: MessageEvent) => void) | null = null;
    onerror = null;
    onclose = null;
    constructor() { sockets.push(this); }
    send(frame: string) { sent.push(JSON.parse(frame)); }
    close() {}
  }
  vi.stubGlobal("WebSocket", TestSocket);
  const hook = renderHook(() => useSuperChat({ project: "live-history", displayName: "Tester" }));
  const scope = { kind: "project", id: "live-history", surface: "director" };
  const frame = async (payload: Record<string, unknown>) => {
    await act(async () => {
      sockets[0].onmessage?.({ data: JSON.stringify({ scope, ...payload }) } as MessageEvent);
    });
  };
  try {
    await waitFor(() => expect(sockets).toHaveLength(1));
    await act(async () => { sockets[0].onopen?.(); });
    await frame({ type: "scope.changed", history: [], busy: false });
    act(() => { expect(hook.result.current.send("Read the file")).toBe(true); });
    const turnId = sent.find(message => message.type === "chat.message")?.turn_id;
    const target = { turn_id: turnId, message_id: "assistant:live-history" };
    const reasoning = {
      id: "reason-1", seq: 5, type: "agent_thought",
      event: { type: "agent.thought", turn_id: turnId, text: "Check", status: "running",
        truncated: false },
    };
    const tool = (status: string) => ({
      id: "tool-1", seq: 7, type: "tool_status", event: {
        id: "agent-tool-tool-1", role: "tool", text: "read_file", turnId, timestamp: 7,
        raw: { type: "agent.tool.updated", turn_id: turnId, call_id: "tool-1", name: "read_file",
          status, input: null, text: "", error: null, result_json: null, duration_ms: null },
      },
    });
    const text = { id: "msg-1", seq: 10, type: "text", text: "Hello" };
    await frame({ type: "chat.item", ...target, item_id: "reason-1", card: reasoning });
    await frame({ type: "chat.item.delta", ...target, item_id: "reason-1",
      kind: "reasoning", offset: 5, text: "ed" });
    await frame({ type: "chat.item", ...target, item_id: "tool-1", card: tool("in_progress") });
    await frame({ type: "chat.item", ...target, item_id: "msg-1", card: { ...text, text: "" } });
    await frame({ type: "chat.item.delta", ...target, item_id: "msg-1",
      kind: "text", offset: 0, text: "Hel" });
    await frame({ type: "chat.item.delta", ...target, item_id: "msg-1",
      kind: "text", offset: 3, text: "lo" });
    const completedReasoning = { ...reasoning,
      event: { ...reasoning.event, text: "Checked", status: "completed" } };
    await frame({ type: "chat.item", ...target, item_id: "reason-1", card: completedReasoning });
    await frame({ type: "chat.item", ...target, item_id: "tool-1", card: tool("completed") });
    expect(hook.result.current.messages.find(message => message.role === "assistant")?.text)
      .toBe("Hello");
    await frame({ type: "chat.done", ...target, message: null });
    await frame({ type: "scope.changed", busy: false, history: [{
      id: "assistant:live-history", role: "assistant", turn_id: turnId, content: "Hello",
      parts: [completedReasoning, tool("completed"), text],
    }] });
    expect(hook.result.current.busy).toBe(false);
    expect(hook.result.current.messages.find(message => message.role === "assistant")?.parts)
      .toEqual([completedReasoning, tool("completed"), text]);
    expect(apiPostMock.mock.calls.map(([url]) => url)).not.toContain("api/v1/chat/ui-events");
  } finally {
    hook.unmount();
    vi.unstubAllGlobals();
  }
});

describe("scope sync active turn recovery", () => {
  const pendingMessages: ChatMessage[] = [
    {
      id: "user-turn-1",
      role: "user",
      text: "继续生成",
      turnId: "turn-1",
      timestamp: 1,
    },
  ];

  it("keeps a pending local turn only when the server reports it busy", () => {
    expect(shouldKeepActiveTurnAfterScopeSync(true, "turn-1", pendingMessages)).toBe(true);
    expect(shouldKeepActiveTurnAfterScopeSync(false, "turn-1", pendingMessages)).toBe(false);
    expect(shouldKeepActiveTurnAfterScopeSync(undefined, "turn-1", pendingMessages)).toBe(false);
  });
});

vi.mock("@/lib/api", () => ({
  api: {
    post: apiPostMock,
  },
}));

vi.mock("@tanstack/react-router", async (importOriginal) => ({
  ...await importOriginal<typeof import("@tanstack/react-router")>(),
  useParams: () => ({ project: "project-a" }),
}));
vi.mock("@/features/canvas/hooks/useFreezoneImageModels", async (importOriginal) => {
  const models = [{ id: "image-model", label: "测试图片模型" }];
  return { ...await importOriginal<typeof import("@/features/canvas/hooks/useFreezoneImageModels")>(), useFreezoneImageModels: () => ({ models }) };
});
vi.mock("@/features/canvas/hooks/useFreezoneVideoModels", async (importOriginal) => {
  const models = [
    { id: "video-model", label: "测试视频模型", minDuration: 5, maxDuration: 15 },
    { id: "review-model", label: "支持真人验证的模型", humanReview: true },
  ];
  return { ...await importOriginal<typeof import("@/features/canvas/hooks/useFreezoneVideoModels")>(), useFreezoneVideoModels: () => ({ models }) };
});

describe("mixed workflow approval execution", () => {
  it("keeps confirmed media groups when upstream image/audio nodes complete", () => {
    const previous = useCanvasStore.getState();
    const nodes = [
      { id: "image-a", type: "imageGenNode" as const, position: { x: 0, y: 0 }, data: { prompt: "城市", model: "image-model" } },
      { id: "video-a", type: "videoNode" as const, position: { x: 0, y: 0 }, data: { prompt: "城市", model: "video-model", durationSec: 5 } },
      { id: "audio-a", type: "audioNode" as const, position: { x: 0, y: 0 }, data: { prompt: "音乐", audioKind: "music", forceInstrumental: true } },
    ];
    useCanvasStore.setState({ nodes, edges: [] });
    expect(workflowGenerationTargetsForPreflight({ type: "run_workflow", scope: "canvas" })).toHaveLength(3);
    const approval = {
      id: "mixed", key: "mixed", messageId: "assistant", receivedAt: 1,
      commandCount: 1, plans: [],
      envelopes: [{ schema_version: "canvas_chat_commands.v1" as const,
        commands: [{ type: "run_workflow" as const, scope: "canvas" as const }] }],
    };
    const props = { approval, onApply: vi.fn(), onCancel: vi.fn() };
    const view = render(createElement(CanvasCommandApprovalCardForTest, props));
    try {
      expect(view.getByLabelText("图片模型")).toBeTruthy();
      expect(view.getByLabelText("视频模型")).toBeTruthy();
      view.rerender(createElement(CanvasCommandApprovalCardForTest, { ...props, isExecuting: true }));
      act(() => useCanvasStore.setState({ nodes: nodes.map((node) => ({
        ...node, data: { ...node.data, imageUrl: "image.png", audioUrl: "audio.mp3" },
      })) }));
      expect(view.getByLabelText("图片模型")).toBeTruthy();
      expect(view.getByLabelText("视频模型")).toBeTruthy();
      expect(view.container.textContent).toContain("纯音乐");
      expect(view.queryByText("待确认的画布操作")).toBeNull();
    } finally {
      view.unmount();
      useCanvasStore.setState({ nodes: previous.nodes, edges: previous.edges });
    }
  });
});

function message(
  id: string,
  role: ChatRole,
  text: string,
  timestamp: number,
  turnId?: string,
): ChatMessage {
  return { id, role, text, timestamp, turnId };
}

describe("mergeHistorySnapshot", () => {
  it("keeps only the latest message content for a duplicated id", () => {
    const messages = [
      message("72", "assistant", "partial", 10),
      message("73", "user", "next", 20),
      message("72", "assistant", "complete", 30),
    ];

    const deduped = dedupeMessagesByIdForTest(messages);

    expect(deduped.map((item) => item.id)).toEqual(["72", "73"]);
    expect(deduped[0]).toMatchObject({ text: "complete", timestamp: 30 });
  });

  it("removes duplicate ids from backend history snapshots", () => {
    const history = [
      message("72", "assistant", "partial", 10),
      message("72", "assistant", "complete", 20),
    ];

    const merged = mergeHistorySnapshot([], history);

    expect(merged).toHaveLength(1);
    expect(merged[0]).toMatchObject({ id: "72", text: "complete", timestamp: 20 });
  });

  it("replaces local turn messages with matching backend history", () => {
    const current = [
      message("user-turn-1", "user", "你好", 10, "turn-1"),
      message("assistant-turn-1", "assistant", "你好，有什么可以帮你？", 20, "turn-1"),
    ];
    const history = [
      message("backend-user-1", "user", "你好", 30),
      message("backend-assistant-1", "assistant", "你好，有什么可以帮你？", 40),
    ];

    const merged = mergeHistorySnapshot(current, history, "turn-1");

    expect(merged.map((item) => item.id)).toEqual(["backend-user-1", "backend-assistant-1"]);
  });

  it("replaces a completed local turn when the final local delta is newer than backend history", () => {
    const current = [
      message("user-turn-1", "user", "你好", 100, "turn-1"),
      message("assistant-turn-1", "assistant", "你好，有什么可以帮你？", 300, "turn-1"),
    ];
    const history = [
      message("backend-user-1", "user", "你好", 150),
      message("backend-assistant-1", "assistant", "你好，有什么可以帮你？", 250),
    ];

    const merged = mergeHistorySnapshot(current, history, "turn-1");

    expect(merged.map((item) => item.id)).toEqual(["backend-user-1", "backend-assistant-1"]);
  });

  it("replaces a completed local turn even when local partial text differs", () => {
    const current = [
      message("user-turn-1", "user", "你好", 100, "turn-1"),
      message("assistant-turn-1", "assistant", "正在生成", 120, "turn-1"),
    ];
    const history = [
      message("backend-user-1", "user", "你好", 150),
      message("backend-assistant-1", "assistant", "你好！有什么我可以帮你的吗？", 250),
    ];

    const merged = mergeHistorySnapshot(current, history, "turn-1");

    expect(merged.map((item) => item.id)).toEqual(["backend-user-1", "backend-assistant-1"]);
  });

  it("keeps the protected in-flight turn when a stale snapshot has the same user text", () => {
    const current = [
      message("backend-user-1", "user", "你好", 10),
      message("backend-assistant-1", "assistant", "第一轮回复", 20),
      message("user-turn-2", "user", "你好", 30, "turn-2"),
      message("assistant-turn-2", "assistant", "正在生成", 40, "turn-2"),
    ];
    const staleHistory = [
      message("backend-user-1", "user", "你好", 10),
      message("backend-assistant-1", "assistant", "第一轮回复", 20),
    ];

    const merged = mergeHistorySnapshot(current, staleHistory, "turn-2");

    expect(merged.map((item) => item.id)).toEqual([
      "backend-user-1",
      "backend-assistant-1",
      "user-turn-2",
      "assistant-turn-2",
    ]);
  });

  it("keeps a protected assistant reply even when it resembles an earlier turn", () => {
    const current = [
      message("backend-user-1", "user", "你好", 10, "turn-1"),
      message("backend-assistant-1", "assistant", "你好，有什么可以帮你？", 20, "turn-1"),
      message("user-turn-2", "user", "你好", 30, "turn-2"),
      message("assistant-turn-2", "assistant", "你好，有什么可以帮你？", 40, "turn-2"),
    ];
    const staleHistory = [
      message("backend-user-1", "user", "你好", 10, "turn-1"),
      message("backend-assistant-1", "assistant", "你好，有什么可以帮你？", 20, "turn-1"),
    ];

    const merged = mergeHistorySnapshot(current, staleHistory, "turn-2");

    expect(merged.map((item) => item.id)).toEqual([
      "backend-user-1",
      "backend-assistant-1",
      "user-turn-2",
      "assistant-turn-2",
    ]);
  });

  it("does not collapse repeated completed turns from backend history", () => {
    const history = [
      message("backend-user-1", "user", "你好", 10),
      message("backend-assistant-1", "assistant", "回复", 20),
      message("backend-user-2", "user", "你好", 30),
      message("backend-assistant-2", "assistant", "回复", 40),
    ];

    const merged = mergeHistorySnapshot([], history);

    expect(merged.map((item) => item.id)).toEqual([
      "backend-user-1",
      "backend-assistant-1",
      "backend-user-2",
      "backend-assistant-2",
    ]);
  });

  it("drops unprotected local assistant leftovers when backend history arrives", () => {
    const current = [
      message("backend-user-1", "user", "第一句", 10),
      message("backend-assistant-1", "assistant", "第一轮回复", 20),
      message("assistant-stale", "assistant", "上次残留的回复", 30, "turn-stale"),
    ];
    const history = [
      message("backend-user-1", "user", "第一句", 10),
      message("backend-assistant-1", "assistant", "第一轮回复", 20),
    ];

    const merged = mergeHistorySnapshot(current, history);

    expect(merged.map((item) => item.id)).toEqual(["backend-user-1", "backend-assistant-1"]);
  });

  it("keeps locally submitted prompt state when history still has the pending card", () => {
    const current: ChatMessage[] = [
      message("backend-user-1", "user", "我想创建一个宣传海报 skill", 10, "turn-1"),
      {
        id: "assistant-turn-1",
        role: "assistant",
        text: "",
        timestamp: 30,
        turnId: "turn-1",
        uiEvents: [
          {
            type: "skill_studio.questions",
            bridge_key: "skill-key-1",
            skill_studio_session_id: "studio-1",
            questions: [],
            submitted: true,
            action: "submit",
            selections: { audience: { option_ids: ["locals"], custom_text: "" } },
          },
        ],
      },
    ];
    const history: ChatMessage[] = [
      message("backend-user-1", "user", "我想创建一个宣传海报 skill", 10, "turn-1"),
      {
        id: "backend-assistant-1",
        role: "assistant",
        text: "",
        timestamp: 20,
        turnId: "turn-1",
        uiEvents: [
          {
            type: "skill_studio.questions",
            bridge_key: "skill-key-1",
            skill_studio_session_id: "studio-1",
            questions: [],
          },
        ],
      },
    ];

    const merged = mergeHistorySnapshot(current, history, "turn-1");
    const assistant = merged.find((item) => item.role === "assistant");

    expect(assistant?.uiEvents?.[0]).toMatchObject({
      type: "skill_studio.questions",
      bridge_key: "skill-key-1",
      submitted: true,
      action: "submit",
      selections: { audience: { option_ids: ["locals"], custom_text: "" } },
    });
  });

  it("keeps locally edited draft state when history still has the original draft", () => {
    const current: ChatMessage[] = [
      message("backend-user-1", "user", "生成 skill 草稿", 10, "turn-1"),
      {
        id: "assistant-turn-1",
        role: "assistant",
        text: "",
        timestamp: 30,
        turnId: "turn-1",
        uiEvents: [
          {
            type: "skill_studio.draft",
            bridge_key: "draft-key-1",
            skill_studio_session_id: "studio-1",
            draft: {
              skill: { id: "edited-skill", description: "编辑后的草稿" },
              recipes: [],
            },
          },
        ],
      },
    ];
    const history: ChatMessage[] = [
      message("backend-user-1", "user", "生成 skill 草稿", 10, "turn-1"),
      {
        id: "backend-assistant-1",
        role: "assistant",
        text: "",
        timestamp: 20,
        turnId: "turn-1",
        uiEvents: [
          {
            type: "skill_studio.draft",
            bridge_key: "draft-key-1",
            skill_studio_session_id: "studio-1",
            skill: { id: "original-skill", description: "原始草稿" },
            recipes: [],
          },
        ],
      },
    ];

    const merged = mergeHistorySnapshot(current, history, "turn-1");
    const assistant = merged.find((item) => item.role === "assistant");

    expect(assistant?.uiEvents).toHaveLength(1);
    expect(assistant?.uiEvents?.[0]).toMatchObject({
      type: "skill_studio.draft",
      bridge_key: "draft-key-1",
      draft: {
        skill: { id: "edited-skill", description: "编辑后的草稿" },
      },
    });
  });

  it("reveals an incomplete Skill Studio draft from submitted tool chunks when the turn ends", () => {
    const messages: ChatMessage[] = [
      message("user-1", "user", "把画布提炼成 Skill", 10, "turn-1"),
      {
        id: "assistant-turn-1",
        role: "assistant",
        text: "正在生成草稿。",
        timestamp: 20,
        turnId: "turn-1",
        uiEvents: [
          {
            type: "skill_studio.status",
            status: "draft_skill_ready",
            message: "已生成 Skill 基础配置",
            skill_studio_session_id: "studio-1",
          },
          {
            type: "skill_studio.status",
            status: "draft_recipe_ready",
            message: "已生成 Recipe 1 / 2",
            recipe_index: 0,
            recipe_count: 2,
            skill_studio_session_id: "studio-1",
          },
        ],
      },
    ];
    const draftChunks = new Map([
      [
        "studio-1",
        {
          turnId: "turn-1",
          sessionId: "studio-1",
          mode: "create",
          expectedRecipeCount: 2,
          skill: { id: "pixar-ad", description: "皮克斯广告" },
          recipes: new Map([[0, { id: "storyboard", name: "分镜" }]]),
        },
      ],
    ]);

    const next = revealIncompleteSkillStudioDraftForTurnForTest(messages, "turn-1", draftChunks);
    const assistant = next.find((item) => item.role === "assistant" && item.turnId === "turn-1");
    const event = assistant?.uiEvents?.find((item): item is Record<string, unknown> =>
      Boolean(item && typeof item === "object" && (item as Record<string, unknown>).type === "skill_studio.draft"),
    );

    expect(event).toMatchObject({
      type: "skill_studio.draft",
      skill_studio_session_id: "studio-1",
      incomplete: true,
      read_only: true,
      skill: { id: "pixar-ad" },
      recipes: [{ id: "storyboard" }],
    });
    expect(event?.warnings).toContain("Recipe 已生成 1 / 2，缺少 1 个。");
    expect(assistant?.uiEvents?.some((item) =>
      Boolean(item && typeof item === "object" && (item as Record<string, unknown>).type === "skill_studio.status"),
    )).toBe(false);
  });
});

// Shape of the websocket frame the chat route sends for a completed agent tool call.
// Codex reports dramaclaw MCP tools as "<server>.<tool>"; other runtimes send the bare name.
const TOOL_NAME_PREFIXES = [
  { runtime: "Codex", prefix: "dramaclaw." },
  { runtime: "unprefixed", prefix: "" },
];

function skillStudioToolFrame(
  name: string,
  callId: string,
  input: Record<string, unknown>,
  scope: unknown = { type: "project", id: "project-a", canvasId: "canvas-a" },
): ServerFrame {
  return {
    type: "agent.tool.updated",
    scope,
    turn_id: "turn-1",
    call_id: callId,
    name,
    status: "completed",
    text: "",
    input: {
      project_id: "project-a",
      canvas_id: "canvas-a",
      skill_studio_session_id: "skill_studio_01",
      ...input,
    },
    output: null,
    error: null,
    result_json: null,
  } as ServerFrame;
}

describe("Skill Studio draft chunk capture", () => {
  it.each(TOOL_NAME_PREFIXES)("captures skill and recipe chunks from $runtime tool frames", ({ prefix }) => {
    const chunks: Parameters<typeof updatePendingSkillStudioDraftChunksFromToolFrameForTest>[0] = new Map();

    updatePendingSkillStudioDraftChunksFromToolFrameForTest(chunks, skillStudioToolFrame(
      `${prefix}freezone_put_agent_catalog_skill`,
      "mcp-skill",
      { skill: { id: "public-service-video", description: "公益短片 Skill" } },
    ));
    updatePendingSkillStudioDraftChunksFromToolFrameForTest(chunks, skillStudioToolFrame(
      `${prefix}freezone_put_agent_catalog_recipe`,
      "mcp-recipe",
      { index: 0, recipe: { id: "public-service-video-recipe", name: "公益短片" } },
    ));

    const captured = chunks.get("skill_studio_01");
    expect(captured).toMatchObject({
      turnId: "turn-1",
      sessionId: "skill_studio_01",
      skill: { id: "public-service-video", description: "公益短片 Skill" },
    });
    expect([...(captured?.recipes.entries() ?? [])]).toEqual([
      [0, { id: "public-service-video-recipe", name: "公益短片" }],
    ]);
  });

  it.each(TOOL_NAME_PREFIXES)("drops captured chunks when a $runtime finish call completes", ({ prefix }) => {
    const chunks: Parameters<typeof updatePendingSkillStudioDraftChunksFromToolFrameForTest>[0] = new Map([
      [
        "skill_studio_01",
        {
          turnId: "turn-1",
          sessionId: "skill_studio_01",
          mode: "create",
          expectedRecipeCount: 1,
          skill: { id: "public-service-video" },
          recipes: new Map(),
        },
      ],
    ]);

    updatePendingSkillStudioDraftChunksFromToolFrameForTest(chunks, skillStudioToolFrame(
      `${prefix}freezone_finish_agent_catalog_draft`,
      "mcp-finish",
      {},
    ));

    expect(chunks.has("skill_studio_01")).toBe(false);
  });
});

describe("assistant message ordered parts", () => {
  it("hydrates ordered draft parts with merged cancellation state without dropping draft content", () => {
    const parts = hydrateOrderedPartsWithUiEventsForTest(
      [
        {
          id: "skill_studio.draft:draft-key-1",
          type: "skill_studio",
          event: {
            type: "skill_studio.draft",
            bridge_key: "draft-key-1",
            skill_studio_session_id: "studio-1",
            draft: {
              skill: { id: "pixar-ip-brand-ad", description: "皮克斯广告" },
              recipes: [{ id: "character-design" }],
            },
          },
        },
      ],
      [
        {
          type: "skill_studio.draft",
          bridge_key: "draft-key-1",
          skill_studio_session_id: "studio-1",
          draft: {
            skill: { id: "pixar-ip-brand-ad", description: "皮克斯广告" },
            recipes: [{ id: "character-design" }],
          },
        },
        {
          type: "skill_studio.draft",
          bridge_key: "draft-key-1",
          skill_studio_session_id: "studio-1",
          cancelled: true,
        },
      ],
    );

    expect(parts?.[0]).toMatchObject({
      type: "skill_studio",
      event: {
        type: "skill_studio.draft",
        cancelled: true,
        draft: {
          skill: { id: "pixar-ip-brand-ad", description: "皮克斯广告" },
          recipes: [{ id: "character-design" }],
        },
      },
    });
  });

  it("keeps text and interaction cards in arrival order within one turn", () => {
    let messages: ChatMessage[] = [];

    messages = upsertAssistantMessageForTest(messages, "turn-ordered", "第一段文字");
    messages = upsertAssistantUiEventForTest(messages, "turn-ordered", {
      type: "skill_studio.questions",
      bridge_key: "questions-1",
      skill_studio_session_id: "studio-1",
      title: "方向确认",
      questions: [],
    });
    messages = upsertAssistantMessageForTest(messages, "turn-ordered", "第一段文字\n\n第二段文字");
    messages = upsertAssistantUiEventForTest(messages, "turn-ordered", {
      type: "skill_studio.draft",
      bridge_key: "draft-1",
      skill_studio_session_id: "studio-1",
      summary: "草稿",
      skill: { id: "skill-1" },
      recipes: [],
    });
    messages = upsertAssistantMessageForTest(
      messages,
      "turn-ordered",
      "第一段文字\n\n第二段文字\n\n第三段文字",
    );

    const assistant = messages.find((item) => item.turnId === "turn-ordered" && item.role === "assistant");
    expect(assistant?.parts?.map((part) => part.type)).toEqual([
      "text",
      "skill_studio",
      "text",
      "skill_studio",
      "text",
    ]);
    expect(assistant?.parts?.filter((part) => part.type === "text").map((part) => part.text)).toEqual([
      "第一段文字",
      "\n\n第二段文字",
      "\n\n第三段文字",
    ]);
  });

  it("keeps streamed prose around submitted Skill Studio cards when the final assistant message arrives", () => {
    let messages: ChatMessage[] = [];
    const firstText = [
      "我先了解一下画布关键节点的详细内容，再来和你确认提炼方向。",
      "",
      "我已经读完当前画布，整体看这是一条品牌 IP 短片制作流程。",
      "",
      "在正式提炼前，我先和你确认几个关键方向。",
      "",
    ].join("\n");
    const confirmedText = `${firstText}\n好的，方向已确认：可复用 Skill / 细粒度 6 个 Recipe。我现在开始起草。\n\n`;

    messages = upsertAssistantMessageForTest(messages, "turn-skill-studio-final", firstText);
    messages = upsertAssistantUiEventForTest(messages, "turn-skill-studio-final", {
      type: "assistant.clarification.request",
      submitted: true,
      bridge_key: "clarification-key",
      anchor_text_prefix: firstText,
      questions: [],
      answers: {},
    });
    messages = upsertAssistantMessageForTest(messages, "turn-skill-studio-final", confirmedText);
    messages = upsertAssistantUiEventForTest(messages, "turn-skill-studio-final", {
      type: "skill_studio.draft",
      bridge_key: "draft-key",
      skill_studio_session_id: "studio-1",
      skill: { id: "skill-1" },
      recipes: [],
    });
    messages = upsertServerAssistantMessageForTest(
      messages,
      {
        id: 9,
        role: "assistant",
        content: confirmedText,
        turn_id: "turn-skill-studio-final",
        created_at: "2026-07-24T06:39:26.750139+00:00",
      },
      "turn-skill-studio-final",
    );

    const assistant = messages.find((item) => item.turnId === "turn-skill-studio-final" && item.role === "assistant");
    expect(assistant?.parts?.map((part) => part.type)).toEqual([
      "text",
      "clarification",
      "text",
      "skill_studio",
    ]);
    expect(assistant?.parts?.filter((part) => part.type === "text").map((part) => part.text)).toEqual([
      firstText,
      confirmedText.slice(firstText.length),
    ]);
  });

  it("does not move realtime Skill Studio cards ahead of earlier streamed text on final assistant message", () => {
    let messages: ChatMessage[] = [];
    const firstText = "好的，方向已确认。我现在开始起草 Skill。";
    const secondText = `${firstText}\n\n明白，皮克斯风格是核心视觉协议，我现在补回草稿。`;
    const finalText = `${secondText}\n\n已更新部分内容，你可以继续调整。`;

    messages = upsertAssistantMessageForTest(messages, "turn-skill-studio-patch", firstText);
    messages = upsertAssistantUiEventForTest(messages, "turn-skill-studio-patch", {
      type: "skill_studio.questions",
      bridge_key: "questions-key",
      submitted: true,
      questions: [],
      skill_studio_session_id: "studio-1",
    });
    messages = upsertAssistantMessageForTest(messages, "turn-skill-studio-patch", secondText);
    messages = upsertAssistantUiEventForTest(messages, "turn-skill-studio-patch", {
      type: "skill_studio.draft",
      bridge_key: "draft-key",
      skill: { id: "skill-1" },
      recipes: [],
      skill_studio_session_id: "studio-1",
    });
    messages = upsertServerAssistantMessageForTest(
      messages,
      {
        id: 10,
        role: "assistant",
        content: finalText,
        turn_id: "turn-skill-studio-patch",
        created_at: "2026-07-24T08:56:19.103488+00:00",
      },
      "turn-skill-studio-patch",
    );

    const assistant = messages.find((item) => item.turnId === "turn-skill-studio-patch" && item.role === "assistant");
    expect(assistant?.parts?.map((part) => part.type)).toEqual([
      "text",
      "skill_studio",
      "text",
      "skill_studio",
      "text",
    ]);
    expect(assistant?.parts?.filter((part) => part.type === "text").map((part) => part.text)).toEqual([
      firstText,
      secondText.slice(firstText.length),
      finalText.slice(secondText.length),
    ]);
  });

  it("reorders historical Skill Studio parts around their text anchors", () => {
    const firstText = [
      "我先了解一下画布关键节点的详细内容，再来和你确认提炼方向。",
      "",
      "我已经读完当前画布，整体看这是一条品牌 IP 短片制作流程。",
      "",
      "在正式提炼前，我先和你确认几个关键方向。",
      "",
    ].join("\n");
    const confirmedText = `${firstText}\n好的，方向已确认：可复用 Skill / 细粒度 6 个 Recipe。我现在开始起草。\n\n`;
    const assistant: ChatMessage = {
      id: "backend-assistant-1",
      role: "assistant",
      text: confirmedText,
      turnId: "turn-skill-studio-history",
      timestamp: 1,
      parts: [
        {
          id: "clarification:clarification-key",
          type: "clarification",
          event: {
            type: "assistant.clarification.request",
            submitted: true,
            bridge_key: "clarification-key",
            anchor_text_prefix: firstText,
            questions: [],
            answers: {},
          },
        },
        {
          id: "agent_thought:turn-skill-studio-history:middle",
          type: "agent_thought",
          event: {
            type: "agent.thought.delta",
            status: "completed",
            text: "开始起草 Skill 和 Recipe。",
          },
        },
        {
          id: "skill_studio.draft:draft-key",
          type: "skill_studio",
          event: {
            type: "skill_studio.draft",
            bridge_key: "draft-key",
            skill_studio_session_id: "studio-1",
            anchor_text_prefix: firstText,
            skill: { id: "skill-1" },
            recipes: [],
          },
        },
        {
          id: "text-1",
          type: "text",
          text: confirmedText,
        },
      ],
    };

    const parts = visibleAssistantOrderedPartsForMessageForTest(assistant);

    expect(parts.map((part) => part.type)).toEqual([
      "text",
      "clarification",
      "agent_thought",
      "text",
      "skill_studio",
    ]);
    expect(parts.filter((part) => part.type === "text").map((part) => part.text)).toEqual([
      firstText,
      confirmedText.slice(firstText.length),
    ]);
  });

  it("keeps Skill Studio status in ordered parts after a submitted question card", () => {
    let messages: ChatMessage[] = [];

    messages = upsertAssistantUiEventForTest(messages, "turn-skill-status", {
      type: "skill_studio.questions",
      bridge_key: "questions-1",
      skill_studio_session_id: "studio-1",
      submitted: true,
      action: "submit",
      questions: [],
    });
    messages = upsertAssistantUiEventForTest(messages, "turn-skill-status", {
      type: "skill_studio.status",
      status: "draft_begin",
      message: "正在创建草稿结构...",
    });

    const assistant = messages.find((item) => item.turnId === "turn-skill-status" && item.role === "assistant");
    expect(assistant?.parts?.map((part) => part.type)).toEqual(["skill_studio", "skill_studio"]);
    expect(assistant?.parts?.map((part) => part.type === "text" ? part.text : (part.event as { type?: string }).type)).toEqual([
      "skill_studio.questions",
      "skill_studio.status",
    ]);
  });

  it("keeps real Skill Studio progress in ordered parts when prose arrives", () => {
    let messages: ChatMessage[] = [];

    messages = upsertAssistantUiEventForTest(messages, "turn-skill-status", {
      type: "skill_studio.status",
      status: "draft_begin",
      message: "正在创建草稿结构...",
    });
    messages = upsertAssistantMessageForTest(messages, "turn-skill-status", "开始整理草稿");

    const assistant = messages.find((item) => item.turnId === "turn-skill-status" && item.role === "assistant");
    expect(assistant?.parts?.map((part) => part.type)).toEqual(["skill_studio", "text"]);
    expect(assistant?.parts?.map((part) => part.type === "text" ? part.text : (part.event as { type?: string }).type)).toEqual([
      "skill_studio.status",
      "开始整理草稿",
    ]);
  });

  it("keeps real Skill Studio progress when the final assistant message arrives", () => {
    let messages: ChatMessage[] = [];

    messages = upsertAssistantUiEventForTest(messages, "turn-skill-status", {
      type: "skill_studio.questions",
      bridge_key: "questions-1",
      skill_studio_session_id: "studio-1",
      submitted: true,
      action: "submit",
      questions: [],
    });
    messages = upsertAssistantUiEventForTest(messages, "turn-skill-status", {
      type: "skill_studio.status",
      status: "draft_recipe_ready",
      message: "已生成 Recipe 2 / 6",
    });
    messages = upsertServerAssistantMessageForTest(
      messages,
      {
        id: 3,
        role: "assistant",
        content: "草稿生成未完成，请继续补充调整方向。",
        turn_id: "turn-skill-status",
        created_at: "2026-07-15T08:51:44.199417+00:00",
      },
      "turn-skill-status",
    );

    const assistant = messages.find((item) => item.turnId === "turn-skill-status" && item.role === "assistant");
    expect(assistant?.text).toBe("草稿生成未完成，请继续补充调整方向。");
    expect(assistant?.parts?.map((part) => part.type)).toEqual(["skill_studio", "skill_studio", "text"]);
    expect(assistant?.parts?.map((part) => part.type === "text" ? part.text : (part.event as { type?: string }).type)).toEqual([
      "skill_studio.questions",
      "skill_studio.status",
      "草稿生成未完成，请继续补充调整方向。",
    ]);
    expect(assistant?.uiEvents?.map((event) => (event as { type?: string }).type)).toEqual([
      "skill_studio.questions",
      "skill_studio.status",
    ]);
  });

  it("keeps real Skill Studio progress when a turn completes without a final assistant payload", () => {
    let messages: ChatMessage[] = [];

    messages = upsertAssistantUiEventForTest(messages, "turn-skill-status", {
      type: "skill_studio.questions",
      bridge_key: "questions-1",
      skill_studio_session_id: "studio-1",
      submitted: true,
      action: "submit",
      questions: [],
    });
    messages = upsertAssistantUiEventForTest(messages, "turn-skill-status", {
      type: "skill_studio.status",
      status: "draft_recipe_ready",
      message: "已生成 Recipe 2 / 6",
    });

    const cleaned = removeSkillStudioStatusForTurnForTest(messages, "turn-skill-status");
    const assistant = cleaned.find((item) => item.turnId === "turn-skill-status" && item.role === "assistant");

    expect(assistant?.parts?.map((part) => part.type === "text" ? part.text : (part.event as { type?: string }).type)).toEqual([
      "skill_studio.questions",
      "skill_studio.status",
    ]);
    expect(assistant?.uiEvents?.map((event) => (event as { type?: string }).type)).toEqual([
      "skill_studio.questions",
      "skill_studio.status",
    ]);
  });

  it("hydrates ordered part events from the latest uiEvents without changing order", () => {
    const parts = hydrateOrderedPartsWithUiEventsForTest(
      [
        {
          id: "skill_studio.draft:draft-key-1",
          type: "skill_studio",
          event: {
            type: "skill_studio.draft",
            bridge_key: "draft-key-1",
            draft: { skill: { id: "public-welfare-short-film" }, recipes: [] },
          },
        },
        {
          id: "assistant.clarification.request:clarify-key-1",
          type: "clarification",
          event: {
            type: "assistant.clarification.request",
            bridge_key: "clarify-key-1",
            title: "修订方向",
          },
        },
      ],
      [
        {
          type: "skill_studio.draft",
          bridge_key: "draft-key-1",
          revision_pending: true,
          action: "start_revision",
        },
      ],
    );

    expect(parts?.map((part) => part.id)).toEqual([
      "skill_studio.draft:draft-key-1",
      "assistant.clarification.request:clarify-key-1",
    ]);
    expect((parts?.[0] as { event?: { revision_pending?: boolean } }).event?.revision_pending).toBe(true);
  });
});

describe("updateAssistantUiEvents", () => {
  it("updates matching ordered parts even when uiEvents are absent", () => {
    const messages: ChatMessage[] = [
      {
        id: "assistant-turn-a",
        role: "assistant",
        text: "",
        turnId: "turn-a",
        timestamp: 1,
        parts: [
          {
            id: "clarification:bridge-a",
            type: "clarification",
            event: {
              type: "assistant.clarification.request",
              bridge_key: "bridge-a",
              submitted: false,
            },
          },
        ],
      },
    ];

    const updated = updateAssistantUiEventsForTest(
      messages,
      "turn-a",
      (event) =>
        Boolean(
          event
          && typeof event === "object"
          && (event as Record<string, unknown>).bridge_key === "bridge-a",
        ),
      (event) => ({ ...(event as Record<string, unknown>), submitted: true }),
    );

    expect(updated).not.toBe(messages);
    expect((updated[0].parts?.[0] as { event?: { submitted?: boolean } }).event?.submitted).toBe(true);
  });
});

describe("normalizeMessage", () => {
  it("strips internal DramaClaw context blocks from displayed text", () => {
    const normalized = normalizeMessage({
      id: "backend-user-1",
      role: "user",
      content: `上传了哪些文件了

[DRAMACLAW_UPLOADED_FILES]
dramaclaw_project_id: 01KT62KTBQCDR69WW889VHJR3N
file_1_filename: 她与她的江山.docx
[/DRAMACLAW_UPLOADED_FILES]`,
      created_at: "2026-06-03T09:00:00Z",
    });

    expect(normalized?.text).toBe("上传了哪些文件了");
  });

  it("strips internal SuperTale canvas command blocks from displayed text", () => {
    const normalized = normalizeMessage({
      id: "backend-user-2",
      role: "user",
      content: `你好

[SUPERTALE_CANVAS_CHAT_COMMANDS]
This Freezone chat can change the current canvas by returning a JSON block.
[/SUPERTALE_CANVAS_CHAT_COMMANDS]`,
      created_at: "2026-06-08T08:00:00Z",
    });

    expect(normalized?.text).toBe("你好");
  });

  it("maps internal empty Hermes replies to a user-facing message", () => {
    const normalized = normalizeMessage({
      id: "backend-assistant-empty",
      role: "assistant",
      content: "(hermes returned no content)",
      created_at: "2026-07-10T08:00:00Z",
    });

    expect(normalized?.text).toBe("这轮操作没有收到虾导的有效回复，请稍后重试。");
  });

  it("preserves backend ui events for persisted canvas feedback", () => {
    const uiEvents = [
      {
        type: "canvas_command_result",
        bridge_key: "bridge-a",
      },
    ];
    const normalized = normalizeMessage({
      id: "assistant-1",
      role: "assistant",
      content: "已完成",
      ui_events: uiEvents,
    });

    expect(normalized?.uiEvents).toBe(uiEvents);
  });

  it("keeps ordered canvas and tool parts from cache or server history", () => {
    const normalized = normalizeMessage({
      id: "assistant-1",
      role: "assistant",
      text: "",
      parts: [
        {
          id: "feedback-a",
          type: "canvas_feedback",
          event: { key: "feedback-a", applied: true },
        },
        {
          id: "tool-a",
          type: "tool_status",
          event: { role: "tool", text: "创建节点", raw: { type: "tool.result" } },
        },
      ],
    });

    expect(normalized?.parts?.map((part) => part.type)).toEqual(["canvas_feedback", "tool_status"]);
  });

  it("removes bridged canvas context tool status parts from history", () => {
    const normalized = normalizeMessage({
      id: "assistant-1",
      role: "assistant",
      text: "我来分析当前画布内容。",
      parts: [
        {
          id: "tool-a",
          type: "tool_status",
          event: {
            role: "tool",
            text: "读取画布 Ontology",
            raw: { type: "agent.tool.updated", name: "freezone_get_canvas_ontology" },
          },
        },
        { id: "text-a", type: "text", text: "我来分析当前画布内容。" },
      ],
    });

    expect(normalized?.parts?.map((part) => part.type)).toEqual(["text"]);
  });

  it("removes Codex-projected canvas context and write tool status parts from history", () => {
    // Card shape produced by the Codex thread projection for dramaclaw MCP tool calls.
    const codexToolCard = (callId: string, tool: string): ChatMessagePart => ({
      id: callId,
      seq: 1,
      type: "tool_status",
      event: {
        id: `agent-tool-${callId}`,
        role: "tool",
        text: `dramaclaw.${tool}`,
        turnId: "turn-1",
        timestamp: 1,
        raw: {
          type: "agent.tool.updated",
          turn_id: "turn-1",
          call_id: callId,
          name: `dramaclaw.${tool}`,
          status: "completed",
          input: { canvas_id: "canvas-a" },
          text: "",
          error: null,
          result_json: null,
          duration_ms: 12,
        },
      },
    });
    const normalized = normalizeMessage({
      id: "assistant-1",
      role: "assistant",
      text: "我来分析当前画布内容。",
      parts: [
        codexToolCard("item-ontology", "freezone_get_canvas_ontology"),
        codexToolCard("item-create", "freezone_create_node"),
        { id: "text-a", type: "text", text: "我来分析当前画布内容。" },
      ],
    });

    expect(normalized?.parts?.map((part) => part.type)).toEqual(["text"]);
  });

  it("removes internal tool search and describe status parts from history", () => {
    const normalized = normalizeMessage({
      id: "assistant-1",
      role: "assistant",
      text: "已打开打光面板。",
      parts: [
        {
          id: "tool-search",
          type: "tool_status",
          event: {
            role: "tool",
            text: "Tool Search",
            raw: { type: "agent.tool.updated", name: "Tool Search" },
          },
        },
        {
          id: "tool-describe",
          type: "tool_status",
          event: {
            role: "tool",
            text: "Tool Describe",
            raw: { type: "agent.tool.updated", name: "tool-describe" },
          },
        },
        { id: "text-a", type: "text", text: "已打开打光面板。" },
      ],
    });

    expect(normalized?.parts?.map((part) => part.type)).toEqual(["text"]);
  });

  it("keeps ordered agent runtime parts from cache or server history", () => {
    const normalized = normalizeMessage({
      id: "assistant-1",
      role: "assistant",
      text: "",
      parts: [
        {
          id: "thought-a",
          type: "agent_thought",
          event: { text: "I am planning the next step.", status: "completed" },
        },
        {
          id: "plan-a",
          type: "agent_plan",
          event: { entries: [] },
        },
        {
          id: "usage-a",
          type: "agent_usage",
          event: { usage: { used: 10 } },
        },
      ],
    });

    expect(normalized?.parts?.map((part) => part.type)).toEqual([
      "agent_thought",
      "agent_plan",
      "agent_usage",
    ]);
  });

  it("restores trailing assistant text when ordered history parts stop at an interaction card", () => {
    const normalized = normalizeMessage({
      id: "assistant-1",
      role: "assistant",
      content: "先确认方向。\n\n草稿已生成。\n\nSkill 已创建完成，可以继续使用。",
      parts: [
        {
          id: "text-1",
          type: "text",
          text: "先确认方向。\n\n",
        },
        {
          id: "draft-1",
          type: "skill_studio",
          event: {
            type: "skill_studio.draft",
            bridge_key: "draft-1",
          },
        },
      ],
    });

    expect(normalized?.parts?.map((part) => part.type)).toEqual(["text", "skill_studio", "text"]);
    expect(normalized?.parts?.[2]).toMatchObject({
      type: "text",
      text: "草稿已生成。\n\nSkill 已创建完成，可以继续使用。",
    });
  });

  it("restores assistant text when ordered history parts only contain interaction cards", () => {
    const normalized = normalizeMessage({
      id: "assistant-1",
      role: "assistant",
      content: "Skill 已保存成功，可以直接使用。",
      parts: [
        {
          id: "clarification-1",
          type: "clarification",
          event: {
            type: "assistant.clarification.request",
            bridge_key: "clarify-key-1",
            submitted: true,
          },
        },
        {
          id: "draft-1",
          type: "skill_studio",
          event: {
            type: "skill_studio.draft",
            bridge_key: "draft-key-1",
          },
        },
      ],
    });

    expect(normalized?.parts?.map((part) => part.type)).toEqual(["clarification", "skill_studio", "text"]);
    expect(normalized?.parts?.[2]).toMatchObject({
      type: "text",
      text: "Skill 已保存成功，可以直接使用。",
    });
  });

  it("uses the complete persisted text when ordered text parts are stale", () => {
    const fullText = [
      "工作流已创建完成，包含以下节点：",
      "1. 用户需求",
      "2. 创意大纲",
      "3. 广告脚本",
      "4. 多宫格分镜图",
      "5. 高清分镜图（3张）",
      "6. 视频片段（3段）",
    ].join("\n");
    const normalized = normalizeMessage({
      id: "assistant-workflow-summary",
      role: "assistant",
      content: fullText,
      parts: [
        {
          id: "tool-1",
          type: "tool_status",
          event: { role: "tool", text: "加载 Workflow Skill", raw: { type: "tool.result" } },
        },
        {
          id: "text-stale",
          type: "text",
          text: "我先读取工作流配置。",
        },
        {
          id: "text-partial",
          type: "text",
          text: "工作流已创建完成，包含以下节点：\n1. 用户需求\n2. 创意大纲\n3. 广告脚本\n4. 多宫格分镜图\n5.",
        },
      ],
    });

    expect(normalized?.parts?.map((part) => part.type)).toEqual(["tool_status", "text"]);
    expect(normalized?.parts?.[1]).toMatchObject({ type: "text", text: fullText });
  });

  it("hydrates ordered interaction parts from newer persisted ui events", () => {
    const normalized = normalizeMessage({
      id: "assistant-1",
      role: "assistant",
      content: "草稿已生成。",
      parts: [
        {
          id: "draft-1",
          type: "skill_studio",
          event: {
            type: "skill_studio.draft",
            bridge_key: "draft-key-1",
            submitted: false,
            draft: { skill: { id: "draft-skill" }, recipes: [] },
          },
        },
      ],
      ui_events: [
        {
          type: "skill_studio.draft",
          bridge_key: "draft-key-1",
          submitted: true,
          saved_to_catalog: true,
          saved_skill_ids: ["draft-skill"],
          saved_recipe_ids: ["draft-recipe"],
          draft: { skill: { id: "saved-skill" }, recipes: [] },
        },
      ],
    });

    expect(normalized?.parts?.[0]).toMatchObject({
      type: "skill_studio",
      event: {
        type: "skill_studio.draft",
        bridge_key: "draft-key-1",
        submitted: true,
        saved_to_catalog: true,
        saved_skill_ids: ["draft-skill"],
        draft: { skill: { id: "saved-skill" } },
      },
    });
  });
});

describe("normalizeMessageForScope", () => {
  const freezoneScope = scopeForProjectForTest("project-a", "freezone", "canvas-a", "agent-a");
  const directorScope = scopeForProjectForTest("project-a", "director");
  const canvasReferencePayload = {
    schema_version: CANVAS_NODE_REFERENCE_SCHEMA_VERSION,
    project: "project-a",
    canvas_id: "canvas-a",
    nodes: [
      {
        node_id: "node-text",
        node_type: "textAnnotationNode",
        label: "文本",
        text_field: "content",
        text_content: "你好",
        media_type: null,
        source_url: null,
        preview_url: null,
        slot_target: null,
        mainline_context: null,
        candidate_origin: null,
        position: { x: 0, y: 0 },
        action_catalog: { actions: [] },
      },
    ],
    edges: [],
  };
  const canvasReferenceMedia = {
    id: "canvas_node_reference:文本",
    kind: CANVAS_NODE_REFERENCE_ATTACHMENT_TYPE,
    type: CANVAS_NODE_REFERENCE_ATTACHMENT_TYPE,
    label: "文本",
    content: JSON.stringify(canvasReferencePayload),
  };

  it("hydrates cached Freezone canvas node references from raw media", () => {
    const normalized = normalizeMessageForScopeForTest(
      {
        id: "user-1",
        role: "user",
        text: "帮我连接到图片节点",
        attachments: [
          {
            id: "canvas_node_reference:文本",
            type: CANVAS_NODE_REFERENCE_ATTACHMENT_TYPE,
            kind: CANVAS_NODE_REFERENCE_ATTACHMENT_TYPE,
            label: "文本",
            fileName: "文本",
          },
        ],
        rawMedia: [canvasReferenceMedia],
      },
      "assistant",
      freezoneScope,
    );

    expect(normalized?.attachments).toHaveLength(1);
    expect(normalized?.attachments?.[0].content).toBe(JSON.stringify(canvasReferencePayload));
    expect(isCanvasNodeReferenceAttachment(normalized!.attachments![0])).toBe(true);
  });

  it("does not hydrate canvas node references for the director scope", () => {
    const normalized = normalizeMessageForScopeForTest(
      {
        id: "user-1",
        role: "user",
        text: "帮我连接到图片节点",
        attachments: [
          {
            id: "canvas_node_reference:文本",
            type: CANVAS_NODE_REFERENCE_ATTACHMENT_TYPE,
            kind: CANVAS_NODE_REFERENCE_ATTACHMENT_TYPE,
            label: "文本",
            fileName: "文本",
          },
        ],
        rawMedia: [canvasReferenceMedia],
      },
      "assistant",
      directorScope,
    );

    expect(normalized?.attachments).toEqual([]);
  });
});

describe("upsertServerAssistantMessage", () => {
  it("keeps live agent details visible when the final assistant message arrives", () => {
    const current = upsertRuntimePartInMessagesForTest([], "turn-agent", {
      id: "agent_thought:turn-agent",
      type: "agent_thought",
      event: { text: "正在检查素材" },
    });

    const merged = upsertServerAssistantMessageForTest(
      current,
      {
        id: 7,
        role: "assistant",
        content: "素材检查完成",
        turn_id: "turn-agent",
        created_at: "2026-07-19T00:00:00+00:00",
      },
      "turn-agent",
    );

    const assistant = merged.find((item) => item.role === "assistant");
    expect(assistant?.parts?.map((part) => part.type)).toEqual(["agent_thought", "text"]);
  });

  it("replaces partial streamed text when the final assistant message arrives", () => {
    const current: ChatMessage[] = [
      {
        id: "assistant-turn-grid",
        role: "assistant",
        text: "多角度网格已提交到画布，稍",
        timestamp: 20,
        turnId: "turn-grid",
        parts: [
          { id: "text-1", type: "text", text: "多角度网格已提交到画布，稍" },
        ],
      },
    ];

    const merged = upsertServerAssistantMessageForTest(
      current,
      {
        id: 11,
        role: "assistant",
        content: "多角度网格已提交到画布，稍等结果生成。",
        turn_id: "turn-grid",
        created_at: "2026-07-23T01:56:37.894980+00:00",
      },
      "turn-grid",
    );

    const assistant = merged.find((item) => item.role === "assistant");
    expect(assistant?.text).toBe("多角度网格已提交到画布，稍等结果生成。");
    expect(assistant?.parts?.filter((part) => part.type === "text").map((part) => part.text)).toEqual([
      "多角度网格已提交到画布，稍等结果生成。",
    ]);
  });

  it("preserves transient ui events when the final assistant message arrives", () => {
    const uiEvent = {
      type: "skill_studio.questions",
      skill_studio_session_id: "skill_studio_01",
      questions: [],
    };
    const current: ChatMessage[] = [
      message("user-turn-1", "user", "创建 Skill", 10, "turn-1"),
      {
        id: "assistant-turn-1",
        role: "assistant",
        text: "",
        timestamp: 20,
        turnId: "turn-1",
        uiEvents: [uiEvent],
      },
    ];

    const merged = upsertServerAssistantMessageForTest(
      current,
      {
        id: 3,
        role: "assistant",
        content: "已进入问答环节",
        turn_id: "turn-1",
        created_at: "2026-07-08T03:47:06.538231+00:00",
      },
      "turn-1",
    );

    const assistant = merged.find((item) => item.role === "assistant");
    expect(assistant?.text).toBe("已进入问答环节");
    expect(assistant?.uiEvents).toEqual([uiEvent]);
  });

  it("keeps transient cancelled canvas feedback before final assistant text", () => {
    const current: ChatMessage[] = [
      {
        id: "assistant-turn-canvas-timeout",
        role: "assistant",
        text: "",
        timestamp: 20,
        turnId: "turn-canvas-timeout",
        parts: [
          {
            id: "canvas_feedback:bridge-timeout",
            type: "canvas_feedback",
            seq: 1,
            event: {
              key: "bridge-timeout",
              applied: 0,
              openedUiActions: 0,
              errors: ["画布操作等待超时，已自动取消"],
              commandResults: [
                {
                  commandIndex: -1,
                  type: "validate",
                  status: "error",
                  label: "已取消",
                  error: "画布操作等待超时，已自动取消",
                },
              ],
              cancelled: true,
              cancelReason: "timeout",
            },
          },
        ],
        uiEvents: [
          {
            type: "canvas_command_result",
            bridge_key: "bridge-timeout",
            result: {
              applied: 0,
              openedUiActions: 0,
              errors: ["画布操作等待超时，已自动取消"],
              commandResults: [
                {
                  commandIndex: -1,
                  type: "validate",
                  status: "error",
                  label: "已取消",
                  error: "画布操作等待超时，已自动取消",
                },
              ],
            },
            cancelled: true,
            cancel_reason: "timeout",
            received_at: 1,
          },
        ],
      },
    ];

    const merged = upsertServerAssistantMessageForTest(
      current,
      {
        id: 9,
        role: "assistant",
        content: "生成请求提交超时，可能是画布连接暂时中断。请在画布上直接点击该节点的生成按钮重试。",
        turn_id: "turn-canvas-timeout",
        created_at: "2026-07-30T07:00:00+00:00",
      },
      "turn-canvas-timeout",
    );

    const assistant = merged.find((item) => item.role === "assistant");
    expect(assistant?.parts?.map((part) => part.type)).toEqual(["canvas_feedback", "text"]);
    expect(visibleAssistantOrderedPartsForMessageForTest(assistant as ChatMessage).map((part) => part.type)).toEqual([
      "canvas_feedback",
      "text",
    ]);
  });

  it("merges same draft ui event when the final assistant message arrives", () => {
    const current: ChatMessage[] = [
      message("user-turn-1", "user", "创建 Skill", 10, "turn-1"),
      {
        id: "assistant-turn-1",
        role: "assistant",
        text: "",
        timestamp: 20,
        turnId: "turn-1",
        uiEvents: [
          {
            type: "skill_studio.draft",
            bridge_key: "draft-key-1",
            skill_studio_session_id: "studio-1",
            skill: { id: "original-skill" },
          },
          {
            type: "skill_studio.draft",
            bridge_key: "draft-key-1",
            skill_studio_session_id: "studio-1",
            draft: { skill: { id: "edited-skill" }, recipes: [] },
          },
        ],
      },
    ];

    const merged = upsertServerAssistantMessageForTest(
      current,
      {
        id: 3,
        role: "assistant",
        content: "继续处理",
        turn_id: "turn-1",
        created_at: "2026-07-08T03:47:06.538231+00:00",
      },
      "turn-1",
    );

    const assistant = merged.find((item) => item.role === "assistant");
    expect(assistant?.uiEvents).toHaveLength(1);
    expect(assistant?.uiEvents?.[0]).toMatchObject({
      type: "skill_studio.draft",
      bridge_key: "draft-key-1",
      draft: { skill: { id: "edited-skill" } },
    });
  });

  it("preserves transient clarification parts in arrival order when the final assistant message has draft parts", () => {
    const current: ChatMessage[] = [
      message("user-turn-1", "user", "创建 Skill", 10, "turn-1"),
      {
        id: "assistant-turn-1",
        role: "assistant",
        text: "先确认方向。",
        timestamp: 20,
        turnId: "turn-1",
        parts: [
          { id: "text-1", type: "text", text: "先确认方向。" },
          {
            id: "assistant.clarification.request:clarify-key-1",
            type: "clarification",
            event: {
              type: "assistant.clarification.request",
              bridge_key: "clarify-key-1",
              clarification_id: "hometown-culture-poster-skill-setup",
              submitted: true,
              questions: [],
            },
          },
        ],
      },
    ];

    const merged = upsertServerAssistantMessageForTest(
      current,
      {
        id: 3,
        role: "assistant",
        content: "先确认方向。\n\n草稿已生成。",
        turn_id: "turn-1",
        created_at: "2026-07-08T03:47:06.538231+00:00",
        parts: [
          { id: "text-1", type: "text", text: "先确认方向。\n\n" },
          {
            id: "skill_studio.draft:draft-key-1",
            type: "skill_studio",
            event: {
              type: "skill_studio.draft",
              bridge_key: "draft-key-1",
              skill_studio_session_id: "studio-1",
              skill: { id: "home-culture" },
              recipes: [],
            },
          },
        ],
      },
      "turn-1",
    );

    const assistant = merged.find((item) => item.role === "assistant");
    expect(assistant?.parts?.map((part) => part.type)).toEqual(["text", "clarification", "skill_studio", "text"]);
    expect(assistant?.parts?.[1]).toMatchObject({
      type: "clarification",
      event: {
        type: "assistant.clarification.request",
        bridge_key: "clarify-key-1",
      },
    });
  });
});

describe("updateAssistantUiEvents", () => {
  it("persists submitted Skill Studio question selections on the assistant message", () => {
    const current: ChatMessage[] = [
      {
        id: "assistant-turn-1",
        role: "assistant",
        text: "",
        timestamp: 20,
        turnId: "turn-1",
        uiEvents: [
          {
            type: "skill_studio.questions",
            skill_studio_session_id: "skill_studio_01",
            questions: [],
          },
        ],
      },
    ];

    const next = updateAssistantUiEventsForTest(
      current,
      "turn-1",
      (event) =>
        Boolean(
          event
            && typeof event === "object"
            && (event as Record<string, unknown>).type === "skill_studio.questions",
        ),
      (event) => ({
        ...(event as Record<string, unknown>),
        submitted: true,
        action: "submit",
        selections: { audience: "young" },
      }),
    );

    expect(next[0]?.uiEvents?.[0]).toMatchObject({
      type: "skill_studio.questions",
      submitted: true,
      action: "submit",
      selections: { audience: "young" },
    });
  });
});

describe("Skill Studio question response", () => {
  it("settles every replay of a clarification and preserves readable model choices", () => {
    const pending = {
      type: "assistant.clarification.request", bridge_key: "shared-card",
      clarification_id: "shared-choice", questions: [{ id: "image_model", options: [] }],
    };
    const current = ["old-turn", "recovery-turn"].map((turn, index) => ({
      ...message(`assistant-${turn}`, "assistant", "", index + 1, turn),
      uiEvents: [pending],
    }));
    const questions = [{
      id: "image_model", title: "图片模型",
      options: [{ id: "internal-model-id", label: "LingShan G2" }],
    }];
    const answers = { image_model: { option_ids: ["internal-model-id"] } };
    const settled = updateAssistantUiEventsForTest(current, null,
      (event) => (event as typeof pending).bridge_key === "shared-card",
      (event) => ({ ...(event as object), submitted: true, questions, answers }),
    );
    for (const turn of ["old-turn", "recovery-turn"]) {
      expect(pendingAssistantClarificationEventsForTurnForTest(settled, turn)).toHaveLength(0);
    }
    expect(visibleAssistantClarificationTimelineItemsForTest(questions, answers)[0]?.summary)
      .toBe("LingShan G2");
    // A delayed websocket delivery in a third turn must stay settled.
    const replayed = upsertAssistantUiEventForTest(settled, "late-turn", pending);
    expect(pendingAssistantClarificationEventsForTurnForTest(replayed, "late-turn")).toHaveLength(0);
    // A new choice version for another subject remains answerable.
    const different = upsertAssistantUiEventForTest(replayed, "new-turn", {
      ...pending, bridge_key: "new-card", clarification_id: "new-choice",
    });
    expect(pendingAssistantClarificationEventsForTurnForTest(different, "new-turn")).toHaveLength(1);
  });

  it("uses the server turn id for incoming UI events before pending local turns", () => {
    expect(resolveUiEventTurnIdForTest("server-turn", "pending-turn", "active-turn")).toBe("server-turn");
    expect(resolveUiEventTurnIdForTest("  ", "pending-turn", "active-turn")).toBe("pending-turn");
    expect(resolveUiEventTurnIdForTest(null, null, "active-turn")).toBe("active-turn");
  });

  it("hides generic waiting status while a composer prompt is active", () => {
    expect(shouldShowComposerWaitingIndicator({
      busy: true,
      hasAssistantText: false,
      streamText: "",
      pendingCanvasCommandApprovalCount: 0,
      hasPendingVisibleUserMessage: true,
      hasThinkingCanvasContextActivity: false,
      hasActiveComposerPrompt: true,
    })).toBe(false);
  });

  it("keeps an existing assistant event message in its original timeline position", () => {
    const current = [
      message("assistant-turn-1", "assistant", "", 10, "turn-1"),
      message("user-turn-2", "user", "用户提交后的下一条消息", 20, "turn-2"),
    ];

    const next = upsertAssistantUiEventForTest(current, "turn-1", {
      type: "assistant.clarification.request",
      clarification_id: "clarify-1",
      submitted: true,
    });

    expect(next.map((item) => item.id)).toEqual(["assistant-turn-1", "user-turn-2"]);
    expect(next[0]?.timestamp).toBe(10);
    expect(next[0]?.uiEvents?.[0]).toMatchObject({
      type: "assistant.clarification.request",
      clarification_id: "clarify-1",
    });
  });

  it("settles the active clarification card when the user cancels the turn", () => {
    const assistant = message("assistant-turn-1", "assistant", "", 10, "turn-1");
    const clarification = {
      type: "assistant.clarification.request",
      bridge_key: "clarify-key-1",
      clarification_id: "clarify-1",
      questions: [{ id: "image_model", options: [] }],
    };
    assistant.uiEvents = [clarification];
    assistant.parts = [{
      id: "assistant.clarification.request:clarify-key-1",
      type: "clarification",
      event: clarification,
    }];

    expect(pendingAssistantClarificationEventsForTurnForTest(
      [assistant], "turn-1",
    )).toHaveLength(1);

    const next = cancelAssistantClarificationsForTurnForTest([assistant], "turn-1");
    expect(next[0]?.uiEvents?.[0]).toMatchObject({
      submitted: true,
      cancelled: true,
      action: "cancel",
      clarification_status: "cancelled",
    });
    expect(next[0]?.parts?.[0]).toMatchObject({
      event: {
        submitted: true,
        cancelled: true,
        clarification_status: "cancelled",
      },
    });
    expect(pendingAssistantClarificationEventsForTurnForTest(
      next, "turn-1",
    )).toHaveLength(0);
  });

  it("marks an assistant message with pending questions as waiting for the user", () => {
    const pending = message("assistant-skill-question", "assistant", "", 100);
    pending.uiEvents = [
      {
        type: "skill_studio.questions",
        title: "创建宣传海报 Skill",
        questions: [
          {
            id: "audience",
            title: "目标受众是谁？",
            options: [{ id: "locals", label: "本地居民" }],
          },
        ],
      },
    ];

    const submitted = message("assistant-skill-question-done", "assistant", "", 100);
    submitted.uiEvents = [
      {
        type: "skill_studio.questions",
        submitted: true,
        title: "创建宣传海报 Skill",
        questions: [],
      },
    ];

    expect(messageIsWaitingForUserReplyForTest(pending)).toBe(true);
    expect(messageIsWaitingForUserReplyForTest(submitted)).toBe(false);
  });

  it("does not keep a stale clarification card active after a draft exists", () => {
    const stale = message("assistant-clarification-stale", "assistant", "(hermes timed out)", 100);
    stale.uiEvents = [
      {
        type: "assistant.clarification.request",
        bridge_key: "clarify-key-1",
        title: "家乡文化海报 Skill 设定",
        questions: [
          {
            id: "audience",
            title: "海报主要面向哪类人群？",
            options: [{ id: "tourist", label: "外地游客" }],
          },
        ],
      },
      {
        type: "skill_studio.draft",
        bridge_key: "draft-key-1",
        draft: {
          skill: { id: "home-culture-poster" },
          recipes: [],
        },
      },
    ];

    expect(messageIsWaitingForUserReplyForTest(stale)).toBe(false);
  });

  it("uses the latest pending clarification after a draft instead of an older stale one", () => {
    const assistant = message("assistant-clarification-sequence", "assistant", "", 100);
    assistant.turnId = "turn-sequence";
    assistant.uiEvents = [
      {
        type: "assistant.clarification.request",
        bridge_key: "clarify-old",
        title: "旧问题",
        questions: [{ id: "old_question", title: "旧问题", options: [{ id: "old", label: "旧" }] }],
      },
      {
        type: "skill_studio.draft",
        bridge_key: "draft-key",
        draft: { skill: { id: "public-service-video" }, recipes: [] },
      },
      {
        type: "assistant.clarification.request",
        bridge_key: "clarify-new",
        title: "新问题",
        questions: [{ id: "new_question", title: "新问题", options: [{ id: "new", label: "新" }] }],
      },
    ];

    expect(latestPendingAssistantClarificationEventForTest([assistant])?.bridge_key).toBe("clarify-new");
    expect(messageIsWaitingForUserReplyForTest(assistant)).toBe(true);
  });

  it("detects clarification cards that belong to a Skill Studio revision flow", () => {
    const assistant = message("assistant-revision-clarification", "assistant", "", 100);
    assistant.turnId = "turn-revision";
    assistant.uiEvents = [
      {
        type: "skill_studio.draft",
        bridge_key: "draft-key",
        revision_pending: true,
      },
      {
        type: "assistant.clarification.request",
        bridge_key: "clarify-revision",
        title: "修订方向",
        questions: [{ id: "focus", title: "先改哪里？", options: [{ id: "style", label: "风格" }] }],
      },
    ];

    expect(activeAssistantClarificationIsSkillStudioRevisionForTest(
      [assistant],
      {
        type: "assistant.clarification.request",
        bridge_key: "clarify-revision",
      },
    )).toBe(true);
    expect(activeAssistantClarificationIsSkillStudioRevisionForTest(
      [assistant],
      {
        type: "assistant.clarification.request",
        bridge_key: "other",
      },
    )).toBe(false);
  });

  it("uses the latest pending Skill Studio question in arrival order", () => {
    const assistant = message("assistant-skill-question-sequence", "assistant", "", 100);
    assistant.turnId = "turn-skill-sequence";
    assistant.uiEvents = [
      {
        type: "skill_studio.questions",
        bridge_key: "skill-question-old",
        questions: [{ id: "old_question", title: "旧问题", options: [{ id: "old", label: "旧" }] }],
      },
      {
        type: "skill_studio.questions",
        bridge_key: "skill-question-new",
        questions: [{ id: "new_question", title: "新问题", options: [{ id: "new", label: "新" }] }],
      },
    ];

    expect(latestPendingSkillStudioQuestionEventForTest([assistant])?.bridge_key).toBe("skill-question-new");
  });

  it("does not surface ended-turn pending clarification as the active composer prompt", () => {
    const endedAssistant = message("assistant-ended-clarification", "assistant", "", 100, "turn-ended");
    endedAssistant.uiEvents = [
      {
        type: "assistant.clarification.request",
        bridge_key: "clarify-ended",
        title: "历史问题",
        questions: [{ id: "history_question", title: "历史问题", options: [{ id: "old", label: "旧" }] }],
      },
    ];

    expect(latestPendingAssistantClarificationEventForActiveTurnForTest(
      [endedAssistant],
      { busy: false, activeTurnId: null },
    )).toBeNull();
    expect(latestPendingAssistantClarificationEventForActiveTurnForTest(
      [endedAssistant],
      { busy: true, activeTurnId: "turn-live" },
    )).toBeNull();
    expect(latestPendingAssistantClarificationEventForActiveTurnForTest(
      [endedAssistant],
      { busy: true, activeTurnId: "turn-ended" },
    )?.bridge_key).toBe("clarify-ended");
  });

  it("does not surface ended-turn pending Skill Studio questions as the active composer prompt", () => {
    const endedAssistant = message("assistant-ended-skill-question", "assistant", "", 100, "turn-ended");
    endedAssistant.uiEvents = [
      {
        type: "skill_studio.questions",
        bridge_key: "skill-question-ended",
        questions: [{ id: "history_question", title: "历史问题", options: [{ id: "old", label: "旧" }] }],
      },
    ];

    expect(latestPendingSkillStudioQuestionEventForActiveTurnForTest(
      [endedAssistant],
      { busy: false, activeTurnId: null },
    )).toBeNull();
    expect(latestPendingSkillStudioQuestionEventForActiveTurnForTest(
      [endedAssistant],
      { busy: true, activeTurnId: "turn-live" },
    )).toBeNull();
    expect(latestPendingSkillStudioQuestionEventForActiveTurnForTest(
      [endedAssistant],
      { busy: true, activeTurnId: "turn-ended" },
    )?.bridge_key).toBe("skill-question-ended");
  });

  it("uses bridge scoped identities for active composer question cards", () => {
    expect(assistantClarificationEventIdentityForTest({
      type: "assistant.clarification.request",
      bridge_key: "clarify-a",
      title: "同名问题",
    })).toBe("clarify-a");
    expect(assistantClarificationEventIdentityForTest({
      type: "assistant.clarification.request",
      bridge_key: "clarify-b",
      title: "同名问题",
    })).toBe("clarify-b");
    expect(skillStudioQuestionEventIdentityForTest({
      type: "skill_studio.questions",
      bridge_key: "skill-question-a",
      skill_studio_session_id: "studio-1",
      title: "同名问题",
    })).toBe("skill-question-a");
  });

  it("builds a chat message from selected card options", () => {
    const text = buildSkillStudioQuestionResponseForTest(
      {
        type: "skill_studio.questions",
        skill_studio_session_id: "skill_studio_01",
        title: "创建宣传海报 Skill",
        questions: [
          {
            id: "audience",
            title: "核心使用场景是什么？",
            options: [
              { id: "social", label: "用于社媒平台发布", description: "小红书/抖音等" },
            ],
          },
          {
            id: "style",
            title: "偏好的视觉风格是？",
            options: [
              { id: "ink", label: "水墨国风/新中式" },
              { id: "modern", label: "现代简约/信息图风" },
            ],
          },
        ],
      },
      { audience: "social", style: "modern" },
    );

    expect(text).toContain("Skill Studio 会话：skill_studio_01");
    expect(text).toContain("创建宣传海报 Skill");
    expect(text).toContain("核心使用场景是什么？：用于社媒平台发布（小红书/抖音等）");
    expect(text).toContain("偏好的视觉风格是？：现代简约/信息图风");
    expect(text).toContain("用户已完成选择，请结合当前上下文继续。");
    expect(text).not.toContain("继续生成 Skill / Recipe 草稿");
  });

  it("keeps unanswered questions visible when partially submitted", () => {
    const text = buildSkillStudioQuestionResponseForTest(
      {
        type: "skill_studio.questions",
        skill_studio_session_id: "skill_studio_01",
        questions: [
          {
            id: "audience",
            title: "核心使用场景是什么？",
            options: [{ id: "social", label: "用于社媒平台发布" }],
          },
          {
            id: "style",
            title: "偏好的视觉风格是？",
            options: [{ id: "modern", label: "现代简约/信息图风" }],
          },
        ],
      },
      { audience: "social" },
    );

    expect(text).toContain("核心使用场景是什么？：用于社媒平台发布");
    expect(text).toContain("偏好的视觉风格是？：未选择");
  });

  it("describes multiple options and custom text in question answers", () => {
    const text = buildSkillStudioQuestionResponseForTest(
      {
        type: "skill_studio.questions",
        skill_studio_session_id: "skill_studio_multi",
        questions: [
          {
            id: "elements",
            title: "海报通常需要包含哪些内容元素？",
            selection_mode: "multiple",
            options: [
              { id: "intro", label: "家乡名称与简介" },
              { id: "feature", label: "特色图片/插画" },
              { id: "slogan", label: "宣传标语" },
            ],
          },
        ],
      },
      {
        elements: {
          option_ids: ["intro", "feature"],
          custom_text: "再加一个适合社媒传播的互动话题",
        },
      },
    );

    expect(text).toContain("海报通常需要包含哪些内容元素？：家乡名称与简介；特色图片/插画；补充：再加一个适合社媒传播的互动话题");
  });

  it("builds compact timeline items for submitted question cards", () => {
    const items = buildSkillStudioQuestionTimelineItemsForTest(
      [
        {
          id: "audience",
          title: "目标受众是谁？",
          options: [{ id: "travelers", label: "外地游客", description: "潜在旅行者" }],
        },
        {
          id: "elements",
          title: "希望突出哪些内容？",
          selection_mode: "multiple",
          options: [
            { id: "food", label: "地方美食" },
            { id: "heritage", label: "非遗文化" },
          ],
        },
        {
          id: "extra",
          title: "其他补充",
          options: [],
        },
      ],
      {
        audience: "travelers",
        elements: {
          option_ids: ["food", "heritage"],
          custom_text: "突出苏州桃花坞年画",
        },
      },
    );

    expect(items).toEqual([
      {
        key: "audience",
        title: "目标受众是谁？",
        summary: "外地游客（潜在旅行者）",
        answered: true,
      },
      {
        key: "elements",
        title: "希望突出哪些内容？",
        summary: "地方美食；非遗文化；补充：突出苏州桃花坞年画",
        answered: true,
      },
      {
        key: "extra",
        title: "其他补充",
        summary: "未选择",
        answered: false,
      },
    ]);
  });

  it("shows question text when a submitted question has no title", () => {
    const items = buildSkillStudioQuestionTimelineItemsForTest(
      [
        {
          id: "video_duration_seconds",
          question: "视频时长是多久？",
          options: [{ id: "6", label: "6" }],
        },
      ],
      { video_duration_seconds: "6" },
    );

    expect(items[0]?.title).toBe("视频时长是多久？");
  });

  it("preserves submitted skip status in compact question cards", () => {
    const items = buildSkillStudioQuestionTimelineItemsForTest(
      [
        {
          id: "confirm",
          title: "草稿确认",
          options: [{ id: "needs_edit", label: "需要调整" }],
        },
      ],
      {},
      "skip",
    );

    expect(items).toEqual([
      {
        key: "confirm",
        title: "草稿确认",
        summary: "已跳过",
        answered: true,
      },
    ]);
  });

  it("hides unanswered fields from submitted clarification summaries", () => {
    const items = visibleAssistantClarificationTimelineItemsForTest(
      [
        {
          id: "image_model",
          title: "图片模型",
          options: [{ id: "newapi_nanobanana2", label: "LingShan NB 2" }],
        },
        {
          id: "image_quality",
          title: "图片画质",
          options: [
            { id: "low", label: "低画质" },
            { id: "medium", label: "标准画质" },
            { id: "high", label: "高画质" },
          ],
        },
      ],
      { image_model: { option_ids: ["newapi_nanobanana2"] } },
    );

    expect(items).toEqual([
      {
        key: "image_model",
        title: "图片模型",
        summary: "LingShan NB 2",
        answered: true,
      },
    ]);
  });

  it("shows question text in submitted clarification summaries when title is missing", () => {
    const items = visibleAssistantClarificationTimelineItemsForTest(
      [{
        id: "video_duration_seconds",
        question: "视频时长是多久？",
        options: [{ id: "6", label: "6 秒" }],
      }],
      { video_duration_seconds: "6" },
    );

    expect(items[0]?.title).toBe("视频时长是多久？");
  });

  it("keeps submitted option ids visible when dynamic labels are unavailable", () => {
    const items = visibleAssistantClarificationTimelineItemsForTest(
      [{ id: "image_resolution", title: "图片分辨率", options: [] }],
      { image_resolution: { option_ids: ["1K"] } },
    );

    expect(items).toEqual([
      {
        key: "image_resolution",
        title: "图片分辨率",
        summary: "1K",
        answered: true,
      },
    ]);
  });

  it("builds a bridge tool result payload instead of a new chat message", () => {
    const payload = buildSkillStudioQuestionToolResultForTest(
      {
        type: "skill_studio.questions",
        bridge_key: "skill-key-1",
        project_id: "project-a",
        canvas_id: "canvas-a",
        agent_id: "agent-1",
        turn_id: "turn-a",
        skill_studio_session_id: "skill_studio_01",
        questions: [
          {
            id: "scope",
            title: "主要做什么？",
            options: [{ id: "planning", label: "策划" }],
          },
        ],
      },
      { scope: "planning" },
    );

    expect(payload).toMatchObject({
      bridge_key: "skill-key-1",
      project_id: "project-a",
      canvas_id: "canvas-a",
      agent_id: "agent-1",
      turn_id: "turn-a",
      tool_call_status: "completed",
      skill_studio_status: "answered",
      action: "submit",
      selections: { scope: "planning" },
      ok: true,
    });
    expect(payload.message).toContain("主要做什么？：策划");
  });

  it("summarizes canvas command failures without exposing protocol details to users", () => {
    const payload = buildCanvasCommandToolResultPayloadForTest({
      translate: (key, options) => i18next.t(key, options),
      bridgeKey: "bridge-a",
      projectId: "project-a",
      canvasId: "canvas-a",
      result: {
        applied: 0,
        openedUiActions: 0,
        createdNodeIds: [],
        errors: [
          "envelopes[0].commands[0]: edge output role planning_text is not accepted by target imageGenNode for link_type prompt_for. Expected source role input_text.",
        ],
        commandResults: [
          {
            commandIndex: -1,
            type: "validate",
            status: "error",
            label: "校验画布命令",
            error:
              "edge output role planning_text is not accepted by target imageGenNode for link_type prompt_for. Expected source role input_text.",
          },
        ],
      },
    });

    expect(payload.user_message).toBe("当前文本需要先作为生成提示词连接到图片节点，我会按可执行的提示词来源来处理。");
    expect(payload.agent_hint).toContain("Do not mention");
    expect(payload.agent_hint).toContain("prompt_for");
    expect(payload.message).toBe(payload.user_message);
    expect(payload.errors.join("\n")).toContain("planning_text");
    expect(payload.user_message).not.toContain("planning_text");
    expect(payload.user_message).not.toContain("input_text");
    expect(payload.user_message).not.toContain("prompt_for");
  });

  it("marks a workflow persistence failure as failed even after parameter updates applied", () => {
    const persistenceError = "无法创建持久化工作流记录，未启动节点动作：database unavailable";
    const payload = buildCanvasCommandToolResultPayloadForTest({
      translate: (key, options) => i18next.t(key, options),
      bridgeKey: "bridge-workflow-persistence",
      projectId: "project-a",
      canvasId: "canvas-a",
      result: {
        applied: 4,
        openedUiActions: 0,
        createdNodeIds: [],
        errors: [persistenceError],
        commandResults: [
          { commandIndex: 0, type: "update_node_data", status: "success", label: "更新图片参数" },
          { commandIndex: 1, type: "update_node_data", status: "success", label: "更新视频参数" },
          { commandIndex: 2, type: "update_node_data", status: "success", label: "更新审核参数" },
          { commandIndex: 3, type: "run_workflow", status: "success", label: "运行工作流" },
          {
            commandIndex: 3,
            type: "run_node_action",
            status: "error",
            label: "生成图片",
            nodeId: "image-a",
            action: "generate_image",
            error: persistenceError,
          },
        ],
      },
    });

    expect(payload).toMatchObject({
      tool_call_status: "failed",
      canvas_apply_status: "failed",
      applied: false,
      applied_count: 4,
      errors: [persistenceError],
    });
  });

  it("keeps non-workflow partial command batches distinguishable from terminal workflow failure", () => {
    const payload = buildCanvasCommandToolResultPayloadForTest({
      translate: (key, options) => i18next.t(key, options),
      bridgeKey: "bridge-partial-edit",
      result: {
        applied: 1,
        openedUiActions: 0,
        createdNodeIds: [],
        errors: ["第二个节点不存在"],
        commandResults: [
          { commandIndex: 0, type: "update_node_data", status: "success", label: "更新节点" },
          { commandIndex: 1, type: "update_node_data", status: "error", label: "更新节点", error: "第二个节点不存在" },
        ],
      },
    });

    expect(payload).toMatchObject({
      tool_call_status: "completed",
      canvas_apply_status: "partially_applied",
      message: "Canvas command finished; see canvas_apply_status for the outcome.",
      applied: true,
      applied_count: 1,
    });
  });

  it("keeps structured multiple-choice answers in bridge payload", () => {
    const payload = buildSkillStudioQuestionToolResultForTest(
      {
        type: "skill_studio.questions",
        bridge_key: "skill-key-2",
        questions: [
          {
            id: "content",
            title: "内容元素？",
            selection_mode: "multiple",
            options: [
              { id: "photo", label: "特色图片" },
              { id: "qr", label: "二维码/Logo" },
            ],
          },
        ],
      },
      {
        content: {
          option_ids: ["photo", "qr"],
          custom_text: "需要留一个主标题位置",
        },
      },
    );

    expect(payload.selections).toEqual({
      content: {
        option_ids: ["photo", "qr"],
        custom_text: "需要留一个主标题位置",
      },
    });
    expect(payload.message).toContain("内容元素？：特色图片；二维码/Logo；补充：需要留一个主标题位置");
  });
});

describe("Assistant clarification response", () => {
  it("uses question text in answers when the title is missing", () => {
    const text = buildAssistantClarificationResponseForTest(
      {
        type: "assistant.clarification.request",
        questions: [{
          id: "video_duration_seconds",
          question: "视频时长是多久？",
          options: [{ id: "6", label: "6 秒" }],
        }],
      },
      { video_duration_seconds: "6" },
    );

    expect(text).toContain("视频时长是多久？\n6 秒");
  });

  it.each(["skip", "skipped"])("shows a skipped clarification for a status-only %s event", (status) => {
    const view = render(createElement(AssistantClarificationSummaryCard, {
      event: { type: "assistant.clarification.request", submitted: true, clarification_status: status },
    }));
    try {
      expect(view.container.textContent).toMatch(/skipped|已跳过/i);
      expect(view.container.textContent).not.toMatch(/submitted|已提交/i);
    } finally {
      view.unmount();
    }
  });

  it("builds a reusable clarification summary from selected answers", () => {
    const text = buildAssistantClarificationResponseForTest(
      {
        type: "assistant.clarification.request",
        clarification_id: "clarify_01",
        title: "向用户提问",
        questions: [
          {
            id: "skill_kind",
            title: "你想创建的 skill 是做什么的？",
            options: [
              { id: "workflow", label: "工作流自动化" },
              { id: "domain", label: "领域知识" },
            ],
          },
          {
            id: "scope",
            title: "这个 skill 的使用范围是？",
            options: [
              { id: "user", label: "用户级（推荐）" },
              { id: "project", label: "项目级" },
            ],
          },
        ],
      },
      {
        skill_kind: { option_ids: ["workflow"], custom_text: "用于海报生成" },
        scope: { option_ids: ["user"], custom_text: "" },
      },
    );

    expect(text).toContain("你想创建的 skill 是做什么的？\n工作流自动化；补充：用于海报生成");
    expect(text).toContain("这个 skill 的使用范围是？\n用户级（推荐）");
  });

  it("keeps clarification replies in the current project when tool metadata omits scope", () => {
    const payload = buildAssistantClarificationToolResultForTest(
      { type: "assistant.clarification.request", clarification_id: "c", bridge_key: "key", questions: [] },
      {},
      { projectId: "project-a", canvasId: "canvas-a", agentId: "main" },
    );
    expect(payload).toMatchObject({project_id: "project-a", canvas_id: "canvas-a", agent_id: "main"});
  });

  it("keeps Skill Studio replies in the current project when tool metadata omits scope", () => {
    const current = { projectId: "project-a", canvasId: "canvas-a", agentId: "main" };
    const questions = { type: "skill_studio.questions" as const, bridge_key: "key", questions: [] };
    const draft = { type: "skill_studio.draft" as const, bridge_key: "key", draft: { skill: {}, recipes: [] } };
    const payloads = [
      buildSkillStudioQuestionToolResultForTest(questions, {}, current),
      buildSkillStudioDraftToolResultForTest(draft, draft.draft, current),
      buildSkillStudioDraftCancelToolResultForTest(draft, current),
      buildSkillStudioDraftRevisionToolResultForTest(draft, draft.draft, current),
    ];
    for (const payload of payloads) {
      expect(payload).toMatchObject({ project_id: "project-a", canvas_id: "canvas-a", agent_id: "main" });
    }
  });

  it("prefers the scope carried by the Skill Studio event over the current page", () => {
    const payload = buildSkillStudioDraftToolResultForTest(
      {
        type: "skill_studio.draft",
        bridge_key: "key",
        project_id: "project-b",
        canvas_id: "canvas-b",
        agent_id: "agent-b",
        draft: { skill: {}, recipes: [] },
      },
      { skill: {}, recipes: [] },
      { projectId: "project-a", canvasId: "canvas-a", agentId: "main" },
    );
    expect(payload).toMatchObject({ project_id: "project-b", canvas_id: "canvas-b", agent_id: "agent-b" });
  });

  it("returns cancellation to the agent without treating it as generation consent", () => {
    const payload = buildAssistantClarificationToolResultForTest(
      { type: "assistant.clarification.request", clarification_id: "c", bridge_key: "key", questions: [] },
      { __action: "cancel" },
      { cancelMessage: "请调整镜头模式。" },
    );
    expect(payload).toMatchObject({ action: "cancel", clarification_status: "cancelled",
      ok: false, answers: {}, message: "请调整镜头模式。" });
  });

  it("builds a generic bridge tool result payload", () => {
    const payload = buildAssistantClarificationToolResultForTest(
      {
        type: "assistant.clarification.request",
        bridge_key: "clarify-key-1",
        project_id: "project-a",
        canvas_id: "canvas-a",
        agent_id: "agent-1",
        turn_id: "turn-a",
        anchor_text_prefix: "我先问几个问题。",
        clarification_id: "clarify_01",
        questions: [
          {
            id: "skill_kind",
            title: "你想创建的 skill 是做什么的？",
            options: [{ id: "workflow", label: "工作流自动化" }],
          },
        ],
      },
      {
        skill_kind: { option_ids: ["workflow"], custom_text: "" },
      },
    );

    expect(payload).toMatchObject({
      bridge_key: "clarify-key-1",
      project_id: "project-a",
      canvas_id: "canvas-a",
      agent_id: "agent-1",
      turn_id: "turn-a",
      anchor_text_prefix: "我先问几个问题。",
      tool_call_status: "completed",
      clarification_status: "answered",
      action: "submit",
      answers: {
        skill_kind: { option_ids: ["workflow"], custom_text: "" },
      },
      ok: true,
    });
    expect(payload.message).toContain("你想创建的 skill 是做什么的？");
    expect(payload.message).not.toContain("一次只提出一个问题");
  });

  it("adds one-question guidance only for Skill Studio revision clarification results", () => {
    const payload = buildAssistantClarificationToolResultForTest(
      {
        type: "assistant.clarification.request",
        bridge_key: "clarify-key-revision",
        clarification_id: "revise_01",
        questions: [
          {
            id: "revision_focus",
            title: "你想先调整哪个方向？",
            options: [{ id: "style", label: "风格" }],
          },
        ],
      },
      {
        revision_focus: { option_ids: ["style"], custom_text: "" },
      },
      { skillStudioRevision: true },
    );

    expect(payload.message).toContain("Skill Studio 草稿修订流程");
    expect(payload.message).toContain("下一步必须继续调用 freezone_request_user_clarification");
    expect(payload.message).toContain("freezone_finish_agent_catalog_draft");
    expect(payload.message).toContain("不要只回复普通文本");
    expect(payload.message).not.toContain("请基于以上补充信息继续");
  });
});

describe("Skill Studio status events", () => {
  it("marks assistant messages with a status event as Skill Studio UI", () => {
    expect(messageHasSkillStudioUiEventForTest({
      id: "assistant-turn-1",
      role: "assistant",
      text: "",
      timestamp: 10,
      turnId: "turn-1",
      uiEvents: [
        {
          type: "skill_studio.status",
          status: "routing",
          message: "正在进入 Skill Studio...",
        },
      ],
    })).toBe(true);
  });

  it("hides stale status once an interactive Skill Studio card is present", () => {
    expect(skillStudioEventsFromUiEventsForTest([
      {
        type: "skill_studio.status",
        status: "routing",
        message: "正在进入 Skill Studio...",
      },
      {
        type: "skill_studio.questions",
        skill_studio_session_id: "skill_studio_01",
        questions: [],
      },
    ]).map((event) => event.type)).toEqual(["skill_studio.questions"]);
  });

  it("shows real chunked progress after a submitted Skill Studio card", () => {
    expect(skillStudioEventsFromUiEventsForTest([
      {
        type: "skill_studio.questions",
        skill_studio_session_id: "skill_studio_01",
        submitted: true,
        questions: [],
      },
      {
        type: "skill_studio.status",
        status: "draft_begin",
        message: "正在创建草稿结构...",
      },
    ]).map((event) => event.type)).toEqual(["skill_studio.questions", "skill_studio.status"]);
  });

  it("keeps only the latest Skill Studio status update before the draft arrives", () => {
    const events = skillStudioEventsFromUiEventsForTest([
      {
        type: "skill_studio.status",
        status: "routing",
        message: "正在整理 Skill 方向...",
      },
      {
        type: "skill_studio.status",
        status: "drafting",
        message: "正在生成 Skill 草稿...",
      },
      {
        type: "skill_studio.status",
        status: "finalizing",
        message: "草稿较完整，正在补齐 Recipes 和校验项...",
      },
    ]);

    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({
      type: "skill_studio.status",
      status: "finalizing",
      message: "草稿较完整，正在补齐 Recipes 和校验项...",
    });
  });

  it("keeps real chunked draft progress ahead of later timer status", () => {
    const events = skillStudioEventsFromUiEventsForTest([
      {
        type: "skill_studio.status",
        status: "draft_recipe_ready",
        message: "已生成 Recipe 1 / 6",
      },
      {
        type: "skill_studio.status",
        status: "finalizing",
        message: "草稿较完整，正在补齐 Recipes 和校验项...",
      },
    ]);

    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({
      type: "skill_studio.status",
      status: "draft_recipe_ready",
      message: "已生成 Recipe 1 / 6",
    });
  });

  it("merges repeated Skill Studio question events into the latest state", () => {
    const events = skillStudioEventsFromUiEventsForTest([
      {
        type: "skill_studio.questions",
        bridge_key: "skill-key-1",
        skill_studio_session_id: "studio-1",
        questions: [],
      },
      {
        type: "skill_studio.questions",
        bridge_key: "skill-key-1",
        skill_studio_session_id: "studio-1",
        submitted: true,
        action: "submit",
        selections: { audience: "locals" },
      },
    ]);

    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({
      type: "skill_studio.questions",
      bridge_key: "skill-key-1",
      submitted: true,
      selections: { audience: "locals" },
    });
  });

  it("does not match different Skill Studio question cards only because they share a session", () => {
    const initialQuestion = {
      type: "skill_studio.questions" as const,
      bridge_key: "initial-question-key",
      skill_studio_session_id: "studio-1",
      questions: [],
    };
    const revisionQuestion = {
      type: "skill_studio.questions" as const,
      bridge_key: "revision-question-key",
      skill_studio_session_id: "studio-1",
      questions: [],
    };

    expect(skillStudioEventMatchesForTest(initialQuestion, revisionQuestion)).toBe(false);
    expect(skillStudioEventMatchesForTest(revisionQuestion, revisionQuestion)).toBe(true);
  });

  it("merges repeated Skill Studio draft events into the latest draft state", () => {
    const events = skillStudioEventsFromUiEventsForTest([
      {
        type: "skill_studio.draft",
        bridge_key: "draft-key-1",
        skill_studio_session_id: "studio-1",
        skill: { id: "original-skill" },
      },
      {
        type: "skill_studio.draft",
        bridge_key: "draft-key-1",
        skill_studio_session_id: "studio-1",
        draft: { skill: { id: "edited-skill" }, recipes: [] },
      },
      {
        type: "skill_studio.draft",
        bridge_key: "draft-key-1",
        skill_studio_session_id: "studio-1",
        submitted: true,
        draft: { skill: { id: "submitted-skill" }, recipes: [] },
      },
    ]);

    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({
      type: "skill_studio.draft",
      bridge_key: "draft-key-1",
      submitted: true,
      draft: { skill: { id: "submitted-skill" } },
    });
  });

  it("hides routing status once assistant prose has started", () => {
    expect(visibleSkillStudioEventsForMessageForTest({
      id: "assistant-turn-1",
      role: "assistant",
      text: "我正在查看可用 Skill。",
      timestamp: 10,
      turnId: "turn-1",
      uiEvents: [
        {
          type: "skill_studio.status",
          status: "routing",
          message: "正在进入 Skill Studio...",
        },
      ],
    }).map((event) => event.type)).toEqual([]);
  });

  it("keeps submitted Skill Studio progress status once assistant prose has started", () => {
    expect(visibleSkillStudioEventsForMessageForTest({
      id: "assistant-turn-1",
      role: "assistant",
      text: "好的，我来构建 Skill 草稿。",
      timestamp: 10,
      turnId: "turn-1",
      uiEvents: [
        {
          type: "assistant.clarification.request",
          bridge_key: "clarify-key-1",
          submitted: true,
          action: "submit",
          questions: [],
          answers: {},
        },
        {
          type: "skill_studio.status",
          status: "draft_begin",
          message: "正在创建草稿结构...",
        },
      ],
    }).map((event) => event.type)).toEqual(["skill_studio.status"]);
  });

  it("keeps submitted Skill Studio progress parts once assistant prose has started", () => {
    const assistant = message(
      "assistant-turn-1",
      "assistant",
      "好的，通用品牌广告短片流程 + 细粒度 5 个 Recipe。我来构建 Skill 草稿。",
      10,
      "turn-1",
    );
    assistant.parts = [
      {
        id: "clarification:clarify-key-1",
        type: "clarification",
        event: {
          type: "assistant.clarification.request",
          bridge_key: "clarify-key-1",
          submitted: true,
          action: "submit",
          questions: [],
          answers: {},
        },
      },
      {
        id: "skill_studio.status",
        type: "skill_studio",
        event: {
          type: "skill_studio.status",
          status: "draft_begin",
          message: "正在创建草稿结构...",
        },
      },
    ];
    assistant.uiEvents = assistant.parts.flatMap((part) => part.type === "text" ? [] : [part.event]);

    expect(visibleAssistantOrderedPartsForMessageForTest(assistant).map((part) => part.type)).toEqual([
      "clarification",
      "skill_studio",
    ]);
  });

  it("hides routing status once an assistant clarification card is visible", () => {
    expect(visibleSkillStudioEventsForMessageForTest({
      id: "assistant-turn-1",
      role: "assistant",
      text: "",
      timestamp: 10,
      turnId: "turn-1",
      uiEvents: [
        {
          type: "skill_studio.status",
          status: "routing",
          message: "正在进入 Skill Studio...",
        },
        {
          type: "assistant.clarification.request",
          bridge_key: "clarify-key-1",
          title: "家乡文化短片 Skill 配置",
          submitted: true,
          action: "submit",
          questions: [],
          answers: {},
        },
      ],
    }).map((event) => event.type)).toEqual([]);
  });

  it("hides status-only Skill Studio messages once the same turn has a submitted card", () => {
    const statusOnly = message("assistant-status", "assistant", "", 10, "turn-1");
    statusOnly.uiEvents = [
      {
        type: "skill_studio.status",
        status: "routing",
        message: "正在进入 Skill Studio...",
      },
    ];

    expect(shouldHideSkillStudioStatusOnlyMessageForTest(statusOnly, new Set(["turn-1"]))).toBe(true);
    expect(shouldHideSkillStudioStatusOnlyMessageForTest(statusOnly, new Set(["turn-2"]))).toBe(false);
  });

  it("hides canvas context reads once a Skill Studio card is available", () => {
    const assistant = message("assistant-turn-1", "assistant", "", 10, "turn-1");
    assistant.uiEvents = [
      {
        type: "skill_studio.draft",
        skill_studio_session_id: "studio-1",
        draft: { skill: { id: "home-culture" }, recipes: [] },
      },
    ];

    const visible = visibleCanvasContextActivitiesForMessageForTest(assistant, [
      {
        key: "context:node-params",
        turnId: "turn-1",
        bridgeKey: "node-params",
        status: "done",
        labels: ["节点参数"],
        errors: [],
      },
      {
        key: "context:validate",
        turnId: "turn-1",
        bridgeKey: "validate",
        status: "done",
        labels: ["命令校验"],
        errors: [],
      },
    ]);

    expect(visible.map((activity) => activity.key)).toEqual(["context:validate"]);
  });
});

describe("Skill Studio draft response", () => {
  it("uses the same Chinese field names as the catalog edit pages", () => {
    expect(skillStudioDraftFieldLabelsForTest.skill).toMatchObject({
      keywords: "触发关键词",
      node_scopes: "节点类型",
      metaPlanningHints: "规划器提示词",
      promptStyleGuide: "风格指引",
      behaviorRules: "行为规则",
      passingScore: "通过分数线",
      domainRules: "领域规则",
      ratingBands: "评分档位",
      visualReviewItems: "视觉评审项",
      textReviewItems: "文案评审项",
    });
    expect(skillStudioDraftFieldLabelsForTest.recipe).toMatchObject({
      output_kind: "生成类型",
      action_keys: "操作类型",
      system_prompt: "System Prompt",
      must_have_items: "必需元素",
      planning_prompt: "规划器提示词",
      result_summary: "输出概述",
      requires_source_media: "依赖上游多模态输入",
      enabled: "启用",
      force_enhancement: "强制增强",
      skip_detail_check: "跳过细节检查",
    });
    const legacyRecipeKeys = [
      "required" + "_elements",
      "planner" + "_cue",
      "output" + "_summary",
      "needs" + "_multimodal_input",
    ];
    for (const legacyKey of legacyRecipeKeys) {
      expect(skillStudioDraftFieldLabelsForTest.recipe).not.toHaveProperty(legacyKey);
    }
  });

  it("maps canonical evaluation fields for draft display", () => {
    const fields = skillStudioEvaluationDraftFieldsForTest({
      quality_threshold: 7,
      domain_constraints: ["必须为竖版 9:16 比例"],
      rating_bands: [
        { score: 8, description: "风格统一且文化元素表达准确" },
      ],
      visual_review_items: [
        { name: "风格一致性", weight: 0.35, description: "是否符合国潮视觉风格" },
      ],
      text_review_items: [
        { name: "文案传播力", weight: 0.4, description: "标题是否有记忆点" },
      ],
      passingScore: 5,
      domainRules: ["旧字段不应显示"],
      scoreAnchors: [{ score: 10, description: "旧字段不应显示" }],
      visual: {
        dimensions: [{ name: "旧视觉字段", weight: 1, description: "不应显示" }],
      },
      text: {
        dimensions: [{ name: "旧文案字段", weight: 1, description: "不应显示" }],
      },
    });

    expect(fields).toEqual({
      qualityThreshold: 7,
      domainConstraints: ["必须为竖版 9:16 比例"],
      ratingBands: ["8：风格统一且文化元素表达准确"],
      visualReviewItems: ["风格一致性（0.35）：是否符合国潮视觉风格"],
      textReviewItems: ["文案传播力（0.4）：标题是否有记忆点"],
    });
  });

  it("builds a bridge tool result with the edited draft payload", () => {
    const event = {
      type: "skill_studio.draft" as const,
      bridge_key: "skill-key-2",
      project_id: "project-a",
      canvas_id: "canvas-a",
      agent_id: "agent-1",
      turn_id: "turn-a",
      skill_studio_session_id: "skill_studio_01",
      summary: "草稿摘要",
      skill: {
        id: "home-culture-poster",
        name: "家乡文化海报",
        schema_version: 1,
        version: "1.0.0",
        description: "家乡文化海报",
        category: "social",
        allowed_recipe_ids: ["home-culture-poster-image"],
        planning: {
          metaPlanningHints: "先识别地域符号",
        },
      },
      recipes: [
        {
          id: "home-culture-poster-image",
          name: "家乡文化海报出图",
          output_kind: "image",
          system_prompt: "生成海报",
          must_have_items: ["地域符号"],
        },
      ],
    };

    const payload = buildSkillStudioDraftToolResultForTest(event, {
      skill: event.skill,
      recipes: event.recipes,
      summary: event.summary,
    });

    expect(payload).toMatchObject({
      bridge_key: "skill-key-2",
      project_id: "project-a",
      canvas_id: "canvas-a",
      agent_id: "agent-1",
      turn_id: "turn-a",
      action: "confirm_add",
      skill_studio_status: "catalog_saved",
      saved_to_catalog: true,
      saved_skill_ids: ["home-culture-poster"],
      saved_recipe_ids: ["home-culture-poster-image"],
      draft: {
        skill: {
          id: "home-culture-poster",
          planning: {
            metaPlanningHints: "先识别地域符号",
          },
        },
        recipes: [
          {
            id: "home-culture-poster-image",
            must_have_items: ["地域符号"],
          },
        ],
      },
    });
    expect(payload.message).toContain("home-culture-poster");
    expect(payload.message).toContain("已保存为正式 Skill / Recipe");
  });

  it("normalizes Skill Studio draft input parameters before catalog save", () => {
    const draft = normalizeSkillStudioDraftForCatalogForTest({
      skill: {
        id: "pixar-ip-brand-short-video",
        input_parameters: [
          {
            id: "aspect_ratio",
            label: "画面比例",
            type: "single_select",
            required: false,
            default: "16:9",
            placeholder: "不要保存这个展示字段",
            options: ["16:9 横版", "9:16 竖版"],
          },
          {
            id: "shot_count",
            label: "分镜数量",
            type: "number",
            required: false,
            default: 6,
            options: [4, 6, 8, 9],
          },
        ],
      },
      recipes: [],
    });

    expect(draft.skill).toMatchObject({
      input_parameters: [
        {
          id: "aspect_ratio",
          label: "画面比例",
          type: "single_select",
          required: false,
          default: "16:9 横版",
          options: ["16:9 横版", "9:16 竖版"],
        },
        {
          id: "shot_count",
          label: "分镜数量",
          type: "number",
          required: false,
          default: 6,
          options: ["4", "6", "8", "9"],
        },
      ],
    });
    expect(JSON.stringify(draft)).not.toContain("placeholder");
  });

  it("builds a bridge tool result when the draft is cancelled", () => {
    const event = {
      type: "skill_studio.draft" as const,
      bridge_key: "skill-key-2",
      project_id: "project-a",
      canvas_id: "canvas-a",
      agent_id: "agent-1",
      turn_id: "turn-a",
      skill_studio_session_id: "skill_studio_01",
      draft: { skill: { id: "home-culture-poster" }, recipes: [] },
    };

    const payload = buildSkillStudioDraftCancelToolResultForTest(event);

    expect(payload).toMatchObject({
      bridge_key: "skill-key-2",
      project_id: "project-a",
      canvas_id: "canvas-a",
      agent_id: "agent-1",
      turn_id: "turn-a",
      action: "cancel",
      skill_studio_status: "catalog_cancelled",
      cancelled: true,
      draft: null,
      saved_to_catalog: false,
      saved_skill_ids: [],
      saved_recipe_ids: [],
    });
    expect(payload.message).toContain("用户已取消 Skill Studio 草稿保存");
    expect(payload.message).toContain("本次草稿不会写入虾画配置");
    expect(payload.message).toContain("不要重新提交");
    expect(payload.agent_instruction).toContain("Do not resubmit");
    expect(payload.agent_instruction).toContain("Do not call any Skill Studio");
    expect(payload.message).not.toContain("继续回复");
  });

  it("builds a bridge tool result to start a Skill Studio draft revision session", () => {
    const event = {
      type: "skill_studio.draft" as const,
      bridge_key: "skill-key-3",
      project_id: "project-a",
      canvas_id: "canvas-a",
      agent_id: "agent-1",
      turn_id: "turn-a",
      skill_studio_session_id: "skill_studio_01",
      draft: { skill: { id: "home-culture-poster" }, recipes: [] },
    };
    const draft = {
      skill: {
        id: "home-culture-poster",
        description: "用户手动编辑后的草稿",
      },
      recipes: [],
      summary: "当前草稿",
    };

    const payload = buildSkillStudioDraftRevisionToolResultForTest(event, draft);

    expect(payload).toMatchObject({
      bridge_key: "skill-key-3",
      project_id: "project-a",
      canvas_id: "canvas-a",
      agent_id: "agent-1",
      turn_id: "turn-a",
      action: "start_revision",
      skill_studio_status: "revision_started",
      saved_to_catalog: false,
      draft: {
        skill: {
          id: "home-culture-poster",
          description: "用户手动编辑后的草稿",
        },
        recipes: [],
        summary: "当前草稿",
      },
      draft_ref: {
        skill_studio_session_id: "skill_studio_01",
        skill_id: "home-culture-poster",
        skill_name: null,
        summary: "当前草稿",
        recipe_count: 0,
      },
    });
    expect(payload.message).toContain("启动 Skill Studio 草稿修改会话");
    expect(payload.message).toContain("本次回执提供当前完整 draft");
    expect(payload.message).toContain("draft 只用于理解被修改对象和后续局部 patch");
    expect(payload.message).toContain("用户已经明确表示需要调整");
    expect(payload.message).toContain("不要再询问是否需要调整");
    expect(payload.message).toContain("不要询问是否保存当前版本");
    expect(payload.message).toContain("save_now");
    expect(payload.message).toContain("不是继续完成原草稿");
    expect(payload.message).toContain("下一步必须调用 freezone_request_user_clarification");
    expect(payload.message).toContain("questions 数组必须只有一个问题");
    expect(payload.message).toContain("在用户回答修改方向之前，禁止调用 freezone_begin_agent_catalog_draft");
    expect(payload.message).toContain("freezone_begin_agent_catalog_draft");
    expect(payload.message).toContain("freezone_finish_agent_catalog_draft");
    expect(payload.message).toContain("禁止调用 freezone_finish_agent_catalog_draft 原样展示当前草稿");
    expect(payload.message).toContain("不要在单个 tool_call 里传完整 Skill / Recipe catalog");
    expect(payload.message).toContain("不要用普通文本总结修改结果");
  });

  it("shows the draft as AI adjusting while a revision session is pending", () => {
    expect(skillStudioDraftFooterTextForTest({
      submitted: false,
      cancelled: false,
      revisionPending: true,
    })).toBe("AI 调整中，请按后续问题补充修改方向");
  });

  it("preserves HTML webpage deliverables when saving an imported Skill Studio recipe", () => {
    const recipe = {id:"campaign-page",name:"Campaign page",output_kind:"text",output_format:"html",action_keys:["campaign-page"],system_prompt:"Create a complete page",planning_prompt:"Use campaign assets",result_summary:"A finished webpage"};
    const normalized = normalizeSkillStudioDraftForCatalogForTest({recipes:[recipe]});
    const saved = buildSkillStudioCatalogSaveItemsForTest(normalized);
    expect(saved[0].payload).toMatchObject({output_kind:"text",output_format:"html"});
    const reimported = JSON.parse(JSON.stringify(saved[0].payload));
    expect(buildSkillStudioCatalogSaveItemsForTest({recipes:[reimported]})[0].payload).toMatchObject({output_kind:"text",output_format:"html"});
  });

  it("normalizes the draft into catalog payloads before saving", () => {
    const items = buildSkillStudioCatalogSaveItemsForTest({
      skill: {
        id: "home-culture-poster",
        name: "家乡文化海报",
        schema_version: "dramaclaw.workflow-skill.v1",
        version: "1.0.0",
        description: "家乡文化海报",
        category: "social",
        allowed_recipe_ids: ["home-culture-poster-image"],
        triggers: {
          keywords: ["家乡文化"],
          node_scopes: ["imageGeneration"],
        },
        planning: {
          metaPlanningHints: "先识别地域符号",
          promptStyleGuide: "水墨写意",
          behaviorRules: ["保持文化准确"],
          default_aspect_ratios: {
            imageGeneration: "9:16",
            textGeneration: "1:1",
            videoGeneration: "auto",
          },
        },
        evaluation: {
          scoreAnchors: [{ score: 8, description: "文化符号明确" }],
          passingScore: 7,
          domainRules: ["不得混用地域符号"],
          visual: {
            dimensions: [{ name: "文化识别度", weight: 0.6, description: "能看出地域特征" }],
          },
          text: {
            dimensions: [{ name: "文案清晰度", weight: 0.4, description: "文案简洁" }],
          },
        },
      },
      recipes: [
        {
          id: "home-culture-poster-image",
          name: "家乡文化海报出图",
          output_kind: "image",
          action_keys: ["home-culture-poster-image"],
          system_prompt: "生成海报",
          must_have_items: ["地域符号"],
          planning_prompt: "根据地域符号生成海报",
          result_summary: "一张家乡文化海报",
          requires_source_media: true,
        },
      ],
    });

    expect(items).toEqual([
      expect.objectContaining({
        kind: "recipes",
        payload: expect.objectContaining({
          id: "home-culture-poster-image",
          output_kind: "image",
          action_keys: ["home-culture-poster-image"],
          system_prompt: "生成海报",
          must_have_items: ["地域符号"],
          planning_prompt: "根据地域符号生成海报",
          result_summary: "一张家乡文化海报",
          requires_source_media: true,
        }),
      }),
      expect.objectContaining({
        kind: "skills",
        payload: expect.objectContaining({
          id: "home-culture-poster",
          name: "家乡文化海报",
          schema_version: "dramaclaw.workflow-skill.v1",
          version: "1.0.0",
          enabled: true,
          allowed_recipe_ids: ["home-culture-poster-image"],
          triggers: {
            keywords: ["家乡文化"],
            node_scopes: ["imageGeneration"],
          },
          planning: expect.objectContaining({
            planning_notes: "先识别地域符号",
            prompt_guide: "水墨写意",
            conduct_rules: ["保持文化准确"],
          }),
          evaluation: expect.objectContaining({
            quality_threshold: 7,
            domain_constraints: ["不得混用地域符号"],
            rating_bands: [{ score: 8, description: "文化符号明确" }],
            visual_review_items: [
              { name: "文化识别度", weight: 0.6, description: "能看出地域特征" },
            ],
            text_review_items: [
              { name: "文案清晰度", weight: 0.4, description: "文案简洁" },
            ],
          }),
        }),
      }),
    ]);
    expect(items[1]?.payload.planning).not.toHaveProperty("default_aspect_ratios");
  });
});

describe("Canvas command approval image params", () => {
  it("replaces a shortened image-model clarification with the complete live catalog", () => {
    const questions = clarificationQuestionsWithLiveModelCatalogsForTest(
      [{
        id: "image_model",
        title: "图片模型",
        options: [{ id: "seedream-4.5", label: "Seedream 4.5", description: "快速" }],
      }],
      [
        { id: "newapi_gpt_image2", label: "LingShan G2", apiModel: "LingShan-G2" },
        { id: "seedream-catalog-id", label: "Seedream 4.5", apiModel: "seedream-4.5" },
      ],
      [],
    );

    expect(questions[0]?.options).toEqual([
      { id: "newapi_gpt_image2", label: "LingShan G2" },
      { id: "seedream-catalog-id", label: "Seedream 4.5", description: "快速" },
    ]);
  });

  it("resolves a tool-declared video model source from the complete live catalog", () => {
    const questions = clarificationQuestionsWithLiveModelCatalogsForTest(
      [{
        id: "preferred_model",
        title: "视频模型",
        options_source: "video_models",
        options: [{ id: "video-fast", label: "快速模型", description: "速度优先" }],
      }],
      [],
      [
        { id: "video-quality", label: "高质量模型", apiModel: "video-quality-v1" },
        { id: "video-fast", label: "快速模型", apiModel: "video-fast-v1" },
      ],
    );

    expect(questions[0]?.options).toEqual([
      { id: "video-quality", label: "高质量模型" },
      { id: "video-fast", label: "快速模型", description: "速度优先" },
    ]);
  });

  it("only offers models supporting every verified target mode and rejects stale answers", () => {
    const rawQuestions = [{
      id: "video_model", title: "视频模型", options_source: "video_models" as const,
      required_video_modes: ["all_reference", "image_to_video"], options: [],
    }];
    const models = [
      { id: "single", supportedModes: ["image_to_video"] },
      { id: "unknown" },
      { id: "omni", supportedModes: ["image_to_video", "all_reference"] },
    ];
    const questions = clarificationQuestionsWithLiveModelCatalogsForTest(rawQuestions, [], models);
    expect(questions[0]?.options).toEqual([{ id: "omni", label: "omni" }]);
    expect(assistantClarificationCanSubmit(questions, { video_model: { option_ids: ["single"] } })).toBe(false);
    expect(assistantClarificationCanSubmit(questions, { video_model: { option_ids: ["omni"] } })).toBe(true);
    expect(assistantClarificationShowsRecommended(questions, true,
      { video_model: { option_ids: ["single"] } })).toBe(false);
    const catalog = { models: models.slice(0, 2), isLoading: false, isFallback: false };
    expect(assistantClarificationCanExitUnavailableVideoModel(rawQuestions, catalog)).toBe(true);
    expect(assistantClarificationCanExitUnavailableVideoModel(rawQuestions,
      { ...catalog, isLoading: true })).toBe(false);
    expect(assistantClarificationCanExitUnavailableVideoModel(rawQuestions,
      { ...catalog, models })).toBe(false);
    expect(assistantClarificationCanExitUnavailableVideoModel(rawQuestions,
      { ...catalog, isFallback: true })).toBe(true);
    expect(assistantClarificationGenerationCatalogIssue(rawQuestions,
      { models: [], isLoading: false, isFallback: false }, catalog)).toBe("no_compatible_video_model");
    const unavailableQuestions = clarificationQuestionsWithLiveModelCatalogsForTest(rawQuestions, [], catalog.models);
    expect(assistantClarificationCanSubmit(unavailableQuestions, { video_model: { option_ids: ["single"] } })).toBe(false);
  });

  it("blocks partial cards when a previously confirmed video model disappears or loses a required mode", () => {
    const rawQuestions = [{ id: "video_resolution", title: "视频分辨率",
      options_source: "selected_video_model_resolutions" as const,
      required_video_modes: ["all_reference"], options: [] }];
    const imageCatalog = { models: [], isLoading: false, isFallback: false };
    const models = [
      { id: "old", supportedModes: ["image_to_video"], resolutionOptions: ["720P"] },
      { id: "new", supportedModes: ["all_reference"], resolutionOptions: ["720P"] },
    ];
    const videoCatalog = { models, isLoading: false, isFallback: false };
    const answers = { video_model: { option_ids: ["old"] }, video_resolution: { option_ids: ["720P"] } };
    expect(assistantClarificationGenerationCatalogIssue(rawQuestions, imageCatalog, videoCatalog, answers))
      .toBe("model_incompatible");
    expect(assistantClarificationCanExitUnavailableVideoModel(rawQuestions, videoCatalog, answers)).toBe(true);
    const questions = clarificationQuestionsWithLiveModelCatalogsForTest(rawQuestions, [], models, answers);
    expect(questions[0]?.options).toEqual([]);
    expect(assistantClarificationCanSubmit(questions, answers)).toBe(false);
    const removed = { ...videoCatalog, models: models.slice(1) };
    expect(assistantClarificationGenerationCatalogIssue(rawQuestions, imageCatalog, removed, answers))
      .toBe("model_unavailable");
    expect(assistantClarificationCanExitUnavailableVideoModel(rawQuestions, removed, answers)).toBe(true);
    const validAnswers = { ...answers, video_model: { option_ids: ["new"] } };
    expect(assistantClarificationGenerationCatalogIssue(rawQuestions, imageCatalog, videoCatalog, validAnswers)).toBeNull();
    expect(assistantClarificationCanExitUnavailableVideoModel(rawQuestions, videoCatalog, validAnswers)).toBe(false);
  });

  it("derives dependent generation options from the selected live model", () => {
    const questions = clarificationQuestionsWithLiveModelCatalogsForTest(
      [
        { id: "image_model", title: "图片模型", options: [] },
        { id: "image_aspect_ratio", title: "图片比例", options: [{ id: "1:1", label: "1:1" }] },
        { id: "image_resolution", title: "图片分辨率", options: [] },
        { id: "image_quality", title: "图片画质", options: [] },
        { id: "video_model", title: "视频模型", options: [] },
        { id: "video_resolution", title: "视频分辨率", options: [] },
        { id: "video_duration_seconds", title: "视频时长", options: [] },
        { id: "video_generate_audio", title: "生成声音", options: [] },
      ],
      [{
        id: "image-a",
        label: "图片 A",
        ratioOptions: ["1:1", "16:9"],
        resolutionOptions: ["1K", "2K"],
        qualityOptions: ["low", "medium", "high"],
      }],
      [{
        id: "video-a",
        label: "视频 A",
        resolutionOptions: ["480P", "720P"],
        minDuration: 4,
        maxDuration: 6,
        supportsGenerateAudio: false,
      }],
      {
        image_model: { option_ids: ["image-a"] },
        video_model: { option_ids: ["video-a"] },
      },
    );

    expect(questions.find((question) => question.id === "image_aspect_ratio")?.options)
      .toEqual([{ id: "1:1", label: "1:1" }, { id: "16:9", label: "16:9" }]);
    expect(questions.find((question) => question.id === "image_resolution")?.options)
      .toEqual([{ id: "1K", label: "1K" }, { id: "2K", label: "2K" }]);
    expect(questions.find((question) => question.id === "image_quality")?.options)
      .toEqual([
        { id: "low", label: "low" },
        { id: "medium", label: "medium" },
        { id: "high", label: "high" },
      ]);
    expect(questions.find((question) => question.id === "video_resolution")?.options)
      .toEqual([{ id: "480P", label: "480P" }, { id: "720P", label: "720P" }]);
    expect(questions.find((question) => question.id === "video_duration_seconds")?.options)
      .toEqual([
        { id: "4", label: "4 seconds" },
        { id: "5", label: "5 seconds" },
        { id: "6", label: "6 seconds" },
      ]);
    expect(questions.find((question) => question.id === "video_generate_audio"))
      .toBeUndefined();
  });

  it("requires concrete generation answers before showing recommendation", () => {
    const questions = [
      { id: "image_model", title: "图片模型", options: [{ id: "image-a", label: "图片 A" }] },
      { id: "image_resolution", title: "图片分辨率", options: [{ id: "1K", label: "1K" }] },
    ];

    expect(assistantClarificationCanSubmit(questions, {
      image_model: { option_ids: ["image-a"] },
    })).toBe(false);
    expect(assistantClarificationCanSubmit(questions, {
      image_model: { option_ids: ["image-a"] },
      image_resolution: { option_ids: ["1K"] },
    })).toBe(true);
    expect(assistantClarificationShowsRecommended(questions, true)).toBe(false);
    const recommendationEvent = {
      type: "assistant.clarification.request" as const,
      questions,
      recommended_answers: {
        image_model: { option_ids: ["image-a"] },
        image_resolution: { option_ids: ["1K"] },
      },
    };
    expect(assistantClarificationCanSubmitRecommended({ ...recommendationEvent, recommended_answers: {} }, {
      __action: "recommended",
    })).toBe(false);
    expect(assistantClarificationCanSubmitRecommended(recommendationEvent, {
      __action: "recommended",
      image_model: { option_ids: ["image-a"] },
    })).toBe(false);
    expect(assistantClarificationShowsRecommended(questions, true, {
      image_model: { option_ids: ["image-a"] },
      image_resolution: { option_ids: ["1K"] },
    })).toBe(true);
    expect(assistantClarificationShowsRecommended(questions, true, {
      image_model: { option_ids: ["stale-model"] },
      image_resolution: { option_ids: ["1K"] },
    })).toBe(false);
    const payload = buildAssistantClarificationToolResultForTest(
      { type: "assistant.clarification.request", questions },
      {
        __action: "recommended",
        image_model: { option_ids: ["image-a"] },
        image_resolution: { option_ids: ["1K"] },
      },
    );
    expect(payload.answers).toEqual({
      image_model: { option_ids: ["image-a"] },
      image_resolution: { option_ids: ["1K"] },
    });
    expect(assistantClarificationCanSubmitRecommended(recommendationEvent, {
      __action: "recommended",
      ...payload.answers,
    })).toBe(true);
    expect(assistantClarificationCanSubmitRecommended({
      ...recommendationEvent,
      questions: questions.map((question) => ({ ...question, options: [] })),
    }, { __action: "recommended", ...payload.answers })).toBe(true);
    expect(assistantClarificationShowsRecommended([
      { id: "creative_style", title: "风格", options: [{ id: "warm", label: "温暖" }] },
    ], true)).toBe(true);
  });

  it.each([
    ["loading", { models: [], isLoading: true, isFallback: false }],
    ["fallback", { models: [{ id: "fallback-model" }], isLoading: false, isFallback: true }],
    ["empty", { models: [], isLoading: false, isFallback: false }],
  ] as const)("blocks generation answers when the model catalog is %s", (issue, catalog) => {
    const rawQuestions = [
      { id: "image_model", title: "图片模型", options: [{ id: "stale-model", label: "旧模型" }] },
      { id: "image_resolution", title: "图片分辨率", options: [{ id: "1K", label: "1K" }] },
      { id: "image_variants_per_node", title: "生成数量", options: [{ id: "1", label: "1" }] },
    ];
    const questions = clarificationQuestionsWithLiveModelCatalogsForTest(
      rawQuestions, [], [], {
        image_model: { custom_text: "unlisted-model" },
        image_variants_per_node: { option_ids: ["1"] },
      },
    );
    expect(assistantClarificationGenerationCatalogIssue(rawQuestions, catalog, {
      models: [], isLoading: false, isFallback: false,
    })).toBe(issue);
    expect(questions[0]).toMatchObject({ options: [], allow_custom: false });
    expect(questions[1]).toMatchObject({ options: [], allow_custom: false });
    expect(assistantClarificationCanSubmit(questions, {
      image_model: { custom_text: "unlisted-model" },
      image_variants_per_node: { option_ids: ["1"] },
    })).toBe(false);
  });

  it("requires a live option for every remaining generation question", () => {
    const questions = [
      { id: "image_model", title: "图片模型", options: [{ id: "image-a", label: "图片 A" }] },
      { id: "image_resolution", title: "图片分辨率", options: [] },
      { id: "image_variants_per_node", title: "生成数量", options: [{ id: "1", label: "1" }] },
    ];
    expect(assistantClarificationCanSubmit(questions, {
      image_model: { option_ids: ["image-a"] },
      image_variants_per_node: { option_ids: ["1"] },
    })).toBe(false);
    expect(assistantClarificationCanSubmit([
      { ...questions[0], options: [{ id: "image-b", label: "图片 B" }] },
    ], { image_model: { option_ids: ["image-a"] } })).toBe(false);
    expect(assistantClarificationGenerationCatalogIssue([
      { id: "preferred_model", title: "视频模型", options_source: "video_models", options: [] },
    ], { models: [], isLoading: false, isFallback: false }, {
      models: [], isLoading: false, isFallback: false,
    })).toBe("empty");
  });

  it.each([
    ["loading", { models: [], isLoading: true, isFallback: false }],
    ["fallback", { models: [{ id: "fallback-model" }], isLoading: false, isFallback: true }],
    ["empty", { models: [], isLoading: false, isFallback: false }],
  ] as const)("explains %s catalogs on missing-field cards", (issue, catalog) => {
    for (const media of ["image", "video"] as const) {
      const dependentId = media === "image" ? "image_resolution" : "video_duration_seconds";
      const dependentSource = media === "image"
        ? "selected_image_model_resolutions" as const
        : "selected_video_model_durations" as const;
      const countId = media === "image" ? "image_variants_per_node" : "video_variants_per_node";
      const modelId = media === "image" ? "image_model" : "video_model";
      const rawQuestions = [
        { id: dependentId, title: "缺少的参数", options_source: dependentSource,
          options: [{ id: "stale-option", label: "旧选项" }] },
        { id: countId, title: "生成数量", options: [{ id: "1", label: "1" }] },
      ];
      const answers = {
        [modelId]: { option_ids: ["previous-model"] },
        [dependentId]: { custom_text: "unsupported" },
        [countId]: { option_ids: ["1"] },
      };
      const questions = clarificationQuestionsWithLiveModelCatalogsForTest(
        rawQuestions, [], [], answers,
      );
      const healthy = { models: [{ id: "other-model" }], isLoading: false, isFallback: false };
      expect(assistantClarificationGenerationCatalogIssue(
        rawQuestions, media === "image" ? catalog : healthy,
        media === "video" ? catalog : healthy, answers,
      )).toBe(issue);
      expect(questions[0]).toMatchObject({ options: [], allow_custom: false });
      expect(assistantClarificationCanSubmit(questions, answers)).toBe(false);
    }
  });

  it("explains a missing preselected model on missing-field cards", () => {
    const imageCatalog = {
      models: [{ id: "current-image", resolutionOptions: ["2K"] }],
      isLoading: false, isFallback: false,
    };
    const videoCatalog = {
      models: [{ id: "current-video", minDuration: 4, maxDuration: 6 }],
      isLoading: false, isFallback: false,
    };
    for (const media of ["image", "video"] as const) {
      const isImage = media === "image";
      const questions = [
        { id: isImage ? "image_resolution" : "video_duration_seconds",
          title: isImage ? "分辨率" : "时长",
          options_source: isImage
            ? "selected_image_model_resolutions" as const
            : "selected_video_model_durations" as const,
          options: [{ id: isImage ? "1K" : "5", label: isImage ? "1K" : "5" }] },
        { id: isImage ? "image_variants_per_node" : "video_variants_per_node",
          title: "数量", options: [{ id: "1", label: "1" }] },
      ];
      const answers = {
        [isImage ? "image_model" : "video_model"]: {
          option_ids: [isImage ? "retired-image" : "retired-video"],
        },
      };
      expect(assistantClarificationGenerationCatalogIssue(
        questions, imageCatalog, videoCatalog, answers,
      )).toBe("model_unavailable");
      const resolved = clarificationQuestionsWithLiveModelCatalogsForTest(
        questions, imageCatalog.models, videoCatalog.models, answers,
      );
      expect(resolved[0]).toMatchObject({ options: [], allow_custom: false });
      expect(assistantClarificationCanSubmit(resolved, answers)).toBe(false);
    }
  });

  it("keeps tool-provided options when the model was already fixed outside the card", () => {
    const questions = clarificationQuestionsWithLiveModelCatalogsForTest(
      [{
        id: "image_resolution",
        title: "图片分辨率",
        options_source: "selected_image_model_resolutions",
        options: [{ id: "2K", label: "2K" }],
      }],
      [{ id: "image-a", label: "图片 A", resolutionOptions: ["1K", "2K"] }],
      [],
    );

    expect(questions[0]?.options).toEqual([{ id: "2K", label: "2K" }]);
  });

  it("derives missing-field options from an already confirmed model answer", () => {
    const questions = clarificationQuestionsWithLiveModelCatalogsForTest(
      [
        {
          id: "image_resolution",
          title: "图片分辨率",
          options_source: "selected_image_model_resolutions",
          options: [],
        },
        {
          id: "video_duration_seconds",
          title: "视频时长",
          options_source: "selected_video_model_durations",
          options: [],
        },
      ],
      [{ id: "image-a", label: "图片 A", resolutionOptions: ["1K", "2K"] }],
      [{ id: "video-a", label: "视频 A", minDuration: 4, maxDuration: 5 }],
      {
        image_model: { option_ids: ["image-a"] },
        video_model: { option_ids: ["video-a"] },
      },
    );

    expect(questions[0]?.options).toEqual([
      { id: "1K", label: "1K" },
      { id: "2K", label: "2K" },
    ]);
    expect(questions[1]?.options).toEqual([
      { id: "4", label: "4 seconds" },
      { id: "5", label: "5 seconds" },
    ]);
  });

  it("derives image quality only from the selected model capability", () => {
    expect(imageQualityOptionsForApprovalForTest({
      qualityOptions: ["low", "medium", "high"],
    })).toEqual(["low", "medium", "high"]);
    expect(normalizeImageQualityForApprovalForTest(
      "high",
      ["low", "medium", "high"],
    )).toBe("high");
    expect(normalizeImageQualityForApprovalForTest("medium", [])).toBeNull();
  });

  it("updates image node data before running generate_image", () => {
    const approval = {
      id: "approval-a",
      key: "approval-a",
      messageId: "assistant-a",
      receivedAt: 1,
      commandCount: 1,
      plans: [],
      envelopes: [
        {
          schema_version: "canvas_chat_commands.v1" as const,
          commands: [
            { type: "run_node_action" as const, node_id: "image-a", action: "generate_image" },
          ],
        },
      ],
    };

    const amended = amendCanvasApprovalWithImageParamsForTest(approval as never, {
      nodeId: "image-a",
      model: "newapi_gpt_image2",
      aspectRatio: "9:16",
      size: "2K",
      quality: "high",
      count: 2,
    });

    expect(amended.envelopes[0].commands).toEqual([
      {
        type: "update_node_data",
        node_id: "image-a",
        data: {
          model: "newapi_gpt_image2",
          aspectRatio: "9:16",
          size: "2K",
          quality: "high",
          count: 2,
        },
      },
      { type: "run_node_action", node_id: "image-a", action: "generate_image" },
    ]);
  });

  it("discovers media and text targets from a not-yet-created workflow", () => {
    const approval = {
      id: "approval-workflow-settings",
      key: "approval-workflow-settings",
      messageId: "assistant-workflow-settings",
      receivedAt: 1,
      commandCount: 7,
      plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [
          {
            type: "create_node" as const,
            client_id: "text-a",
            node_type: "textAnnotationNode" as const,
            data: { workflowCatalog: { recipeId: "story-copy", recipeLabel: "故事文案" } },
          },
          {
            type: "create_node" as const,
            client_id: "image-source",
            node_type: "imageGenNode" as const,
            data: { imageUrl: "/static/source.png" },
          },
          {
            type: "create_node" as const,
            client_id: "image-a",
            node_type: "imageGenNode" as const,
            data: { model: "image-model", aspectRatio: "9:16", size: "2K" },
          },
          {
            type: "create_node" as const,
            client_id: "video-a",
            node_type: "videoNode" as const,
            data: { model: "video-model", durationSec: 10, quality: "720P" },
          },
          {
            type: "create_node" as const,
            client_id: "speech-a",
            node_type: "audioNode" as const,
            data: { audioKind: "speech", speechMode: "preset" },
          },
          {
            type: "create_node" as const,
            client_id: "music-a",
            node_type: "audioNode" as const,
            data: { audioKind: "music", musicLengthMs: 60000 },
          },
          {
            type: "run_workflow" as const,
            node_ids: ["text-a", "image-a", "video-a", "speech-a", "music-a"],
            scope: "selection" as const,
          },
        ],
      }],
    };

    expect(imageApprovalInitialParamsForTest(
      approval as never,
      [],
      "fallback-image",
      [{
        id: "image-model",
        ratioOptions: ["1:1"],
        resolutionOptions: ["4K"],
      }],
    )).toMatchObject({
      nodeId: "image-a",
      nodeIds: ["image-a"],
      model: "image-model",
      aspectRatio: "1:1",
      size: "4K",
    });
    expect(videoApprovalInitialParamsForTest(
      approval as never,
      [],
      [],
      [{
        id: "video-model",
        ratioOptions: ["1:1"],
        resolutionOptions: ["480P"],
        minDuration: 4,
        maxDuration: 6,
        supportsGenerateAudio: false,
      }],
      "fallback-video",
    )).toMatchObject({
      nodeId: "video-a",
      nodeIds: ["video-a"],
      model: "video-model",
      aspectRatio: "1:1",
      quality: "480P",
      durationSec: 6,
      generateAudio: false,
    });
    expect(textApprovalInitialParamsForTest(approval as never, [])).toEqual({
      nodeIds: ["text-a"],
      recipeLabel: "故事文案",
    });
    expect(audioApprovalInitialParamsForTest(approval as never, [])).toEqual([
      expect.objectContaining({ nodeIds: ["speech-a"], audioKind: "speech" }),
      expect.objectContaining({ nodeIds: ["music-a"], audioKind: "music", musicLengthSec: 60 }),
    ]);
  });

  it("writes batch image settings immediately before the single workflow run", () => {
    const approval = {
      id: "approval-batch-image",
      key: "approval-batch-image",
      messageId: "assistant-batch-image",
      receivedAt: 1,
      commandCount: 1,
      plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [{ type: "run_workflow" as const, scope: "canvas" as const }],
      }],
    };
    const amended = amendCanvasApprovalWithImageParamsForTest(approval as never, {
      nodeId: "image-a",
      nodeIds: ["image-a", "image-b"],
      model: "image-model",
      aspectRatio: "16:9",
      size: "2K",
      quality: "medium",
      count: 1,
    });
    expect(amended.envelopes[0].commands.map((command) => command.type)).toEqual([
      "update_node_data",
      "update_node_data",
      "run_workflow",
    ]);
    expect(amended.envelopes[0].commands[2]).toEqual({
      type: "run_workflow",
      scope: "canvas",
    });
  });

  it("merges image settings into a node created by the same workflow batch", () => {
    const approval = {
      id: "approval-created-image",
      key: "approval-created-image",
      messageId: "assistant-created-image",
      receivedAt: 1,
      commandCount: 2,
      plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [
          {
            type: "create_node" as const,
            client_id: "image-a",
            node_type: "imageGenNode" as const,
            data: { prompt: "城市雨夜", model: "recommended" },
          },
          { type: "run_workflow" as const, node_ids: ["image-a"], scope: "selection" as const },
        ],
      }],
    };

    const amended = amendCanvasApprovalWithImageParamsForTest(approval as never, {
      nodeId: "image-a",
      nodeIds: ["image-a"],
      model: "seedream-4.5",
      aspectRatio: "16:9",
      size: "2K",
      quality: null,
      count: 1,
    });

    expect(amended.envelopes[0].commands).toEqual([
      {
        type: "create_node",
        client_id: "image-a",
        node_type: "imageGenNode",
        data: {
          prompt: "城市雨夜",
          model: "seedream-4.5",
          aspectRatio: "16:9",
          size: "2K",
          count: 1,
        },
      },
      { type: "run_workflow", node_ids: ["image-a"], scope: "selection" },
    ]);
  });

  it("keeps add_next_node image params through the approval card and amend (#685)", () => {
    const approval = {
      id: "add-next-approval", key: "add-next-approval", messageId: "assistant",
      receivedAt: 1, commandCount: 2, plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [
          {
            type: "add_next_node" as const,
            client_id: "image-a",
            source_node_id: "upload-1",
            node_type: "imageGenNode" as const,
            data: {
              prompt: "水彩风格",
              model: "newapi_gpt_image2",
              aspectRatio: "9:16",
              size: "1k",
              quality: "medium",
              count: 1,
            },
          },
          { type: "run_node_action" as const, node_id: "image-a", action: "generate_image" },
        ],
      }],
    };
    const groups = imageApprovalParamGroupsForTest(approval as never, [], "other-model", [{
      id: "newapi_gpt_image2",
      resolutionOptions: ["1k", "2k", "4k"],
      qualityOptions: ["low", "medium", "high"],
    }]);
    expect(groups).toHaveLength(1);
    expect(groups[0]).toMatchObject({
      nodeId: "image-a",
      model: "newapi_gpt_image2",
      aspectRatio: "9:16",
      size: "1k",
      quality: "medium",
      count: 1,
    });

    const amended = amendCanvasApprovalWithImageParamsForTest(approval as never, groups[0]);
    expect(amended.envelopes[0].commands).toEqual([
      {
        ...approval.envelopes[0].commands[0],
        data: { ...approval.envelopes[0].commands[0].data },
      },
      approval.envelopes[0].commands[1],
    ]);
  });

  it("keeps confirmed params when a later update_node_data targets the add_next_node node", () => {
    const approval = {
      id: "add-next-update-approval", key: "add-next-update-approval", messageId: "assistant",
      receivedAt: 1, commandCount: 3, plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [
          {
            type: "add_next_node" as const,
            client_id: "image-a",
            source_node_id: "upload-1",
            node_type: "imageGenNode" as const,
            data: { model: "newapi_gpt_image2", aspectRatio: "9:16", size: "1k" },
          },
          { type: "update_node_data" as const, node_id: "image-a", data: { aspectRatio: "1:1", prompt: "水彩" } },
          { type: "run_node_action" as const, node_id: "image-a", action: "generate_image" },
        ],
      }],
    };
    const models = [{ id: "newapi_gpt_image2", resolutionOptions: ["1k", "2k", "4k"] }];
    const groups = imageApprovalParamGroupsForTest(approval as never, [], "other-model", models);
    expect(groups[0]).toMatchObject({ aspectRatio: "1:1", size: "1k" });

    const amended = amendCanvasApprovalWithImageParamsForTest(approval as never, {
      ...groups[0],
      aspectRatio: "3:4",
      size: "2k",
    });
    const commands = amended.envelopes[0].commands as Array<{ type: string; data?: Record<string, unknown> }>;
    expect(commands.map((command) => command.type)).toEqual([
      "add_next_node",
      "update_node_data",
      "run_node_action",
    ]);
    expect(commands[1].data).toMatchObject({ aspectRatio: "3:4", size: "2k", prompt: "水彩" });
    expect(imageApprovalParamGroupsForTest(amended as never, [], "other-model", models)[0])
      .toMatchObject({ aspectRatio: "3:4", size: "2k" });
  });

  it("collects add_next_node image params for run_workflow approvals", () => {
    const approval = {
      id: "add-next-workflow-approval", key: "add-next-workflow-approval", messageId: "assistant",
      receivedAt: 1, commandCount: 2, plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [
          {
            type: "add_next_node" as const,
            client_id: "image-a",
            source_node_id: "upload-1",
            node_type: "imageGenNode" as const,
            data: { model: "newapi_gpt_image2", aspectRatio: "9:16", size: "1k" },
          },
          { type: "run_workflow" as const, scope: "canvas" as const },
        ],
      }],
    };
    const groups = imageApprovalParamGroupsForTest(approval as never, [], "other-model", [{
      id: "newapi_gpt_image2",
      resolutionOptions: ["1k", "2k", "4k"],
    }]);
    expect(groups).toHaveLength(1);
    expect(groups[0]).toMatchObject({ nodeId: "image-a", aspectRatio: "9:16", size: "1k" });

    const amended = amendCanvasApprovalWithImageParamsForTest(approval as never, {
      ...groups[0],
      aspectRatio: "3:4",
    });
    expect(amended.envelopes[0].commands).toEqual([
      {
        ...approval.envelopes[0].commands[0],
        data: expect.objectContaining({ aspectRatio: "3:4", size: "1k" }),
      },
      approval.envelopes[0].commands[1],
    ]);
  });

  it("infers an omitted add_next_node node_type for run_workflow approvals", () => {
    const previous = useCanvasStore.getState();
    useCanvasStore.setState({
      nodes: [{
        id: "upload-1",
        type: "uploadNode" as const,
        position: { x: 0, y: 0 },
        data: { imageUrl: "https://example.com/source.png" },
      }] as never,
      edges: [],
    });
    try {
      const approval = {
        id: "add-next-inferred-approval", key: "add-next-inferred-approval", messageId: "assistant",
        receivedAt: 1, commandCount: 3, plans: [],
        envelopes: [{
          schema_version: "canvas_chat_commands.v1" as const,
          commands: [
            {
              type: "add_next_node" as const,
              client_id: "image-a",
              source_node_id: "upload-1",
              data: { model: "newapi_gpt_image2", aspectRatio: "9:16", size: "1k" },
            },
            // 本批新建节点作源：类型沿 client_id 链继续推断（imageGen 的首个下游
            // 类型仍是 imageGen），与执行器 chooseNextNodeType 的结果一致。
            {
              type: "add_next_node" as const,
              client_id: "image-b",
              source_node_id: "image-a",
              data: { model: "newapi_gpt_image2", aspectRatio: "1:1", size: "2k" },
            },
            { type: "run_workflow" as const, scope: "canvas" as const },
          ],
        }],
      };
      const groups = imageApprovalParamGroupsForTest(approval as never, [], "other-model", [{
        id: "newapi_gpt_image2",
        resolutionOptions: ["1k", "2k", "4k"],
      }]);
      expect(groups).toHaveLength(2);
      expect(groups[0]).toMatchObject({ nodeIds: ["image-a"], aspectRatio: "9:16", size: "1k" });
      expect(groups[1]).toMatchObject({ nodeIds: ["image-b"], aspectRatio: "1:1", size: "2k" });
    } finally {
      useCanvasStore.setState(previous, true);
    }
  });

  it("collects add_next_node without client_id for run_workflow approvals", () => {
    const previous = useCanvasStore.getState();
    const uploadNode = {
      id: "upload-1",
      type: "uploadNode" as const,
      position: { x: 0, y: 0 },
      data: { imageUrl: "https://example.com/source.png" },
    };
    useCanvasStore.setState({ nodes: [uploadNode] as never, edges: [] });
    try {
      const envelopes = normalizeCanvasChatCommandEnvelopesForValidation([{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [
          {
            type: "add_next_node" as const,
            source_node_id: "upload-1",
            node_type: "imageGenNode" as const,
            data: { model: "newapi_gpt_image2", aspectRatio: "9:16", size: "1k" },
          },
          { type: "run_workflow" as const, scope: "canvas" as const },
        ],
      }], ["upload-1"]);
      const clientId = (envelopes[0].commands[0] as { client_id?: string }).client_id;
      expect(clientId).toBe("auto:new:0:0");
      // 执行器会再规范化一次，已补的 id 必须保持不变，审批与执行才对得上同一节点。
      expect(normalizeCanvasChatCommandEnvelopesForValidation(envelopes, ["upload-1"])).toEqual(envelopes);

      const approval = {
        id: "add-next-no-client-id", key: "add-next-no-client-id", messageId: "assistant",
        receivedAt: 1, commandCount: 2, plans: [], envelopes,
      };
      const groups = imageApprovalParamGroupsForTest(approval as never, [], "other-model", [{
        id: "newapi_gpt_image2",
        resolutionOptions: ["1k", "2k", "4k"],
      }]);
      expect(groups).toHaveLength(1);
      expect(groups[0]).toMatchObject({ nodeId: clientId, aspectRatio: "9:16", size: "1k" });

      const amended = amendCanvasApprovalWithImageParamsForTest(approval as never, {
        ...groups[0],
        aspectRatio: "3:4",
      });
      expect(amended.envelopes[0].commands[0]).toMatchObject({
        type: "add_next_node",
        client_id: clientId,
        data: { aspectRatio: "3:4", size: "1k" },
      });
    } finally {
      useCanvasStore.setState(previous, true);
    }
  });

  it("groups mixed workflow media in one approval and amends one run request", () => {
    const approval = {
      id: "mixed-approval", key: "mixed-approval", messageId: "assistant",
      receivedAt: 1, commandCount: 6, plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [
          { type: "create_node" as const, client_id: "image-a", node_type: "imageGenNode" as const, data: { model: "image-model" } },
          { type: "create_node" as const, client_id: "image-b", node_type: "imageGenNode" as const, data: { model: "image-model" } },
          { type: "create_node" as const, client_id: "video-a", node_type: "videoNode" as const, data: { model: "video-model", durationSec: 5 } },
          { type: "create_node" as const, client_id: "video-b", node_type: "videoNode" as const, data: { model: "video-model", durationSec: 5 } },
          { type: "create_node" as const, client_id: "audio-a", node_type: "audioNode" as const, data: { audioKind: "music" } },
          { type: "run_workflow" as const, scope: "canvas" as const },
        ],
      }],
    };
    const images = imageApprovalParamGroupsForTest(approval as never, [], "image-model");
    const videos = videoApprovalParamGroupsForTest(
      approval as never, [], [], [{ id: "video-model", minDuration: 5, maxDuration: 15 }], "video-model",
    );
    const audio = audioApprovalInitialParamsForTest(approval as never, []);
    expect(images).toHaveLength(1);
    expect(images[0].nodeIds).toEqual(["image-a", "image-b"]);
    expect(videos).toHaveLength(1);
    expect(videos[0].nodeIds).toEqual(["video-a", "video-b"]);
    expect(audio).toHaveLength(1);
    let amended = amendCanvasApprovalWithImageParamsForTest(approval as never, { ...images[0], count: 2 });
    amended = amendCanvasApprovalWithVideoParamsForTest(amended, { ...videos[0], count: 2 });
    amended = amendCanvasApprovalWithAudioParamsForTest(amended, audio[0]);
    expect(amended.envelopes).toHaveLength(1);
    expect(amended.envelopes[0].commands.filter((command) => command.type === "run_workflow")).toHaveLength(1);
    expect(amended.envelopes[0].commands.filter((command) => command.type === "create_node" && command.node_type !== "audioNode").map((command) => (command as { data?: Record<string, unknown> }).data?.count)).toEqual([2, 2, 2, 2]);
  });

  it("keeps intentionally different image and video settings in separate rows", () => {
    const approval = {
      id: "approval-distinct-settings",
      key: "approval-distinct-settings",
      messageId: "assistant-distinct-settings",
      receivedAt: 1,
      commandCount: 5,
      plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [
          { type: "create_node" as const, client_id: "image-a", node_type: "imageGenNode" as const, data: { aspectRatio: "16:9" } },
          { type: "create_node" as const, client_id: "image-b", node_type: "imageGenNode" as const, data: { aspectRatio: "9:16" } },
          { type: "create_node" as const, client_id: "video-a", node_type: "videoNode" as const, data: { durationSec: 5 } },
          { type: "create_node" as const, client_id: "video-b", node_type: "videoNode" as const, data: { durationSec: 10 } },
          { type: "run_workflow" as const, scope: "canvas" as const },
        ],
      }],
    };

    expect(imageApprovalParamGroupsForTest(approval as never, [], "image-model")).toHaveLength(2);
    expect(videoApprovalParamGroupsForTest(
      approval as never,
      [],
      [],
      [{ id: "video-model", minDuration: 5, maxDuration: 15 }],
      "video-model",
    )).toHaveLength(2);
  });

  it("keeps interactive-story durations dynamic and exposes segment continuity", () => {
    const approval = {
      id: "story-dynamic-duration", key: "story-dynamic-duration", messageId: "assistant",
      receivedAt: 1, commandCount: 4, plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [
          { type: "update_node_data" as const, node_id: "story-a", data: { durationSec: 6, continuityMode: "independent" } },
          { type: "update_node_data" as const, node_id: "story-b", data: { durationSec: 11, continuityMode: "auto" } },
          { type: "run_node_action" as const, node_id: "story-a", action: "generate_video" },
          { type: "run_node_action" as const, node_id: "story-b", action: "generate_video" },
        ],
      }],
    };
    const canvasNodes = [
      {
        id: "story-a", type: "videoNode" as const, position: { x: 0, y: 0 },
        data: { storySegmentId: "a", storyRole: "start", displayName: "开场", model: "video-model" },
      },
      {
        id: "story-b", type: "videoNode" as const, position: { x: 0, y: 0 },
        data: { storySegmentId: "b", displayName: "追问", model: "video-model" },
      },
    ];
    const groups = videoApprovalParamGroupsForTest(
      approval as never,
      canvasNodes as never,
      [],
      [{ id: "video-model", minDuration: 5, maxDuration: 15 }],
      "video-model",
    );
    expect(groups).toHaveLength(2);
    expect(groups.map((group) => ({
      durationSec: group.durationSec,
      labels: group.storySegmentLabels,
      continuityMode: group.continuityMode,
    }))).toEqual([
      { durationSec: 6, labels: ["开场"], continuityMode: "independent" },
      { durationSec: 11, labels: ["追问"], continuityMode: "auto" },
    ]);
  });

  it("shows an unsupported story duration verbatim instead of silently clamping it", () => {
    const approval = {
      id: "story-long-shot", key: "story-long-shot", messageId: "assistant",
      receivedAt: 1, commandCount: 1, plans: [],
      envelopes: [{ schema_version: "canvas_chat_commands.v1" as const, commands: [
        { type: "run_node_action" as const, node_id: "story-a", action: "generate_video" },
      ] }],
    };
    const canvasNodes = [{ id: "story-a", type: "videoNode" as const,
      position: { x: 0, y: 0 }, data: {
        storySegmentId: "a", displayName: "长镜头", model: "video-model",
        durationSec: 30, aspectRatio: "16:9", quality: "720P",
      } }];
    const groups = videoApprovalParamGroupsForTest(
      approval as never, canvasNodes as never, [],
      [{ id: "video-model", minDuration: 5, maxDuration: 15 }], "video-model",
    );
    expect(groups[0].durationSec).toBe(30);
    expect(groups[0].storySegmentLabels).toEqual(["长镜头"]);
  });

  it("keeps equal-duration interactive-story segments independently editable", () => {
    const approval = {
      id: "story-independent-rows", key: "story-independent-rows", messageId: "assistant",
      receivedAt: 1, commandCount: 4, plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [
          { type: "update_node_data" as const, node_id: "story-a", data: { durationSec: 8, continuityMode: "auto" } },
          { type: "update_node_data" as const, node_id: "story-b", data: { durationSec: 8, continuityMode: "auto" } },
          { type: "run_node_action" as const, node_id: "story-a", action: "generate_video" },
          { type: "run_node_action" as const, node_id: "story-b", action: "generate_video" },
        ],
      }],
    };
    const canvasNodes = ["a", "b"].map((id) => ({
      id: `story-${id}`,
      type: "videoNode" as const,
      position: { x: 0, y: 0 },
      data: { storySegmentId: id, displayName: `片段${id}`, model: "video-model" },
    }));

    const groups = videoApprovalParamGroupsForTest(
      approval as never,
      canvasNodes as never,
      [],
      [{ id: "video-model", minDuration: 5, maxDuration: 15 }],
      "video-model",
    );

    expect(groups).toHaveLength(2);
    expect(groups.map((group) => group.storySegmentLabels)).toEqual([["片段a"], ["片段b"]]);
  });
});

describe("Canvas command approval audio params", () => {
  it("does not block auto execution when missing custom voice will be skipped", () => {
    const approval = {
      id: "approval-voice-choice",
      key: "approval-voice-choice",
      messageId: "assistant-voice-choice",
      receivedAt: 1,
      commandCount: 1,
      plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [{ type: "run_node_action" as const, node_id: "speech-a", action: "generate_audio" }],
      }],
    };
    const speechNode = {
      id: "speech-a",
      type: "audioNode",
      position: { x: 0, y: 0 },
      data: { audioKind: "speech", speechMode: "preset" },
    };
    expect(canvasApprovalRequiresAudioVoiceChoiceForTest(
      approval as never,
      [speechNode] as never,
    )).toBe(false);
    expect(canvasApprovalRequiresAudioVoiceChoiceForTest(
      approval as never,
      [{ ...speechNode, data: { ...speechNode.data, voicePolicyConfirmed: true } }] as never,
    )).toBe(false);
  });

  it("does not block auto execution when a speech node has no custom voice", () => {
    const approval = {
      id: "approval-agent-voice-switch",
      key: "approval-agent-voice-switch",
      messageId: "assistant-agent-voice-switch",
      receivedAt: 1,
      commandCount: 2,
      plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [
          {
            type: "update_node_data" as const,
            node_id: "speech-a",
            data: {
              speechMode: "clone",
              voicePolicyConfirmed: true,
              voiceAvailable: false,
            },
          },
          { type: "run_node_action" as const, node_id: "speech-a", action: "generate_audio" },
        ],
      }],
    };
    const speechNode = {
      id: "speech-a",
      type: "audioNode",
      position: { x: 0, y: 0 },
      data: {
        audioKind: "speech",
        speechMode: "preset",
        voicePolicyConfirmed: true,
      },
    };

    expect(canvasApprovalRequiresAudioVoiceChoiceForTest(
      approval as never,
      [speechNode] as never,
    )).toBe(false);
  });

  it("allows an unchanged confirmed system voice retry in auto mode", () => {
    const approval = {
      id: "approval-system-retry",
      key: "approval-system-retry",
      messageId: "assistant-system-retry",
      receivedAt: 1,
      commandCount: 1,
      plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [
          { type: "run_node_action" as const, node_id: "speech-a", action: "generate_audio" },
        ],
      }],
    };
    const speechNode = {
      id: "speech-a",
      type: "audioNode",
      position: { x: 0, y: 0 },
      data: {
        audioKind: "speech",
        speechMode: "preset",
        voicePolicyConfirmed: true,
        generationError: "ORG_SERVICE_EGRESS_DENIED",
      },
    };

    expect(canvasApprovalRequiresAudioVoiceChoiceForTest(
      approval as never,
      [speechNode] as never,
    )).toBe(false);
  });

  it("never auto executes the manual voice picker action", () => {
    const approval = {
      id: "approval-open-picker",
      key: "approval-open-picker",
      messageId: "assistant-open-picker",
      receivedAt: 1,
      commandCount: 1,
      plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [
          { type: "run_node_action" as const, node_id: "speech-a", action: "open_voice_picker" },
        ],
      }],
    };

    expect(canvasApprovalRequiresManualUiActionForTest(approval as never)).toBe(true);
  });

  it("persists the selected uploaded voice before generation", () => {
    const approval = {
      id: "approval-custom-speech",
      key: "approval-custom-speech",
      messageId: "assistant-custom-speech",
      receivedAt: 1,
      commandCount: 1,
      plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [{ type: "run_node_action" as const, node_id: "speech-a", action: "generate_audio" }],
      }],
    };
    const amended = amendCanvasApprovalWithAudioParamsForTest(approval as never, {
      nodeId: "speech-a",
      nodeIds: ["speech-a"],
      audioKind: "speech",
      speechMode: "clone",
      presetVoice: "Serena",
      voiceLabel: "我的旁白",
      voiceRef: { scope: "user_custom", voiceId: "fv_voice_1" },
      voiceAvailable: true,
      emotionPrompt: "",
      musicLengthSec: 30,
      forceInstrumental: true,
      respectSectionsDurations: true,
    });
    expect(amended.envelopes[0].commands[0]).toEqual({
      type: "update_node_data",
      node_id: "speech-a",
      data: expect.objectContaining({
        speechMode: "clone",
        voiceRef: { scope: "user_custom", voiceId: "fv_voice_1" },
        voiceAvailable: true,
        voiceLabel: "我的旁白",
      }),
    });
  });

  it("coerces a legacy system selection to custom mode and skips when unselected", () => {
    const approval = {
      id: "approval-speech",
      key: "approval-speech",
      messageId: "assistant-speech",
      receivedAt: 1,
      commandCount: 1,
      plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [{ type: "run_workflow" as const, scope: "canvas" as const }],
      }],
    };
    const amended = amendCanvasApprovalWithAudioParamsForTest(approval as never, {
      nodeId: "speech-a",
      nodeIds: ["speech-a"],
      audioKind: "speech",
      speechMode: "preset",
      presetVoice: "Serena",
      voiceLabel: "系统女声",
      emotionPrompt: "克制",
      musicLengthSec: 30,
      forceInstrumental: true,
      respectSectionsDurations: true,
    });
    expect(amended.envelopes[0].commands).toEqual([
      {
        type: "update_node_data",
        node_id: "speech-a",
        data: {
          audioKind: "speech",
          speechMode: "clone",
          voicePolicyConfirmed: true,
          emotionPrompt: "克制",
          voiceRef: null,
          voiceAvailable: false,
          voiceLabel: "未选择自定义声线",
          voiceLanguage: "",
        },
      },
      { type: "run_workflow", scope: "canvas" },
    ]);
  });

  it("merges custom-only skip metadata into a newly created speech node", () => {
    const approval = {
      id: "approval-created-speech",
      key: "approval-created-speech",
      messageId: "assistant-created-speech",
      receivedAt: 1,
      commandCount: 2,
      plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [
          {
            type: "create_node" as const,
            client_id: "speech-a",
            node_type: "audioNode" as const,
            data: { audioKind: "speech", prompt: "雨停以后" },
          },
          { type: "run_workflow" as const, node_ids: ["speech-a"], scope: "selection" as const },
        ],
      }],
    };

    const amended = amendCanvasApprovalWithAudioParamsForTest(approval as never, {
      nodeId: "speech-a",
      nodeIds: ["speech-a"],
      audioKind: "speech",
      speechMode: "preset",
      presetVoice: "Serena",
      voiceLabel: "系统女声",
      emotionPrompt: "克制",
      musicLengthSec: 30,
      forceInstrumental: true,
      respectSectionsDurations: true,
    });

    expect(amended.envelopes[0].commands).toEqual([
      {
        type: "create_node",
        client_id: "speech-a",
        node_type: "audioNode",
        data: {
          audioKind: "speech",
          prompt: "雨停以后",
          speechMode: "clone",
          voicePolicyConfirmed: true,
          emotionPrompt: "克制",
          voiceRef: null,
          voiceAvailable: false,
          voiceLabel: "未选择自定义声线",
          voiceLanguage: "",
        },
      },
      { type: "run_workflow", node_ids: ["speech-a"], scope: "selection" },
    ]);
  });

  it("writes music settings before the workflow run", () => {
    const approval = {
      id: "approval-music",
      key: "approval-music",
      messageId: "assistant-music",
      receivedAt: 1,
      commandCount: 1,
      plans: [],
      envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: [{ type: "run_workflow" as const, scope: "canvas" as const }],
      }],
    };
    const amended = amendCanvasApprovalWithAudioParamsForTest(approval as never, {
      nodeId: "music-a",
      nodeIds: ["music-a"],
      audioKind: "music",
      speechMode: "preset",
      presetVoice: "Serena",
      voiceLabel: "项目默认声线",
      emotionPrompt: "",
      musicLengthSec: 60,
      forceInstrumental: true,
      respectSectionsDurations: true,
    });
    expect(amended.envelopes[0].commands).toEqual([
      {
        type: "update_node_data",
        node_id: "music-a",
        data: {
          audioKind: "music",
          model: "suno_music",
          musicLengthMs: 60000,
          forceInstrumental: true,
          respectSectionsDurations: true,
        },
      },
      { type: "run_workflow", scope: "canvas" },
    ]);
  });
});

describe("Canvas command approval video params", () => {
  it.each(["480p", "480P", " 480p "])("preserves %s through workflow approval and execution updates", (quality) => {
    const approval = {
      id: "resolution", key: "resolution", messageId: "assistant",
      receivedAt: 1, commandCount: 1, plans: [],
      envelopes: [{ schema_version: "canvas_chat_commands.v1" as const,
        commands: [{ type: "run_workflow" as const, node_ids: ["video-a"],
          scope: "selection" as const, direction: "node" as const }],
      }],
    };
    const nodes = [{ id: "video-a", type: "videoNode", position: { x: 0, y: 0 },
      data: { model: "video-model", quality, durationSec: 10, prompt: "草原", genMode: "textToVideo" } }];
    const previous = useCanvasStore.getState();
    useCanvasStore.setState({ nodes: nodes as never, edges: [] });
    try {
      const params = videoApprovalInitialParamsForTest(approval as never, nodes as never, [],
        [{ id: "video-model", resolutionOptions: ["480p", "720p"] }], "video-model");
      expect(params?.quality).toBe("480P");
      const amended = amendCanvasApprovalWithVideoParamsForTest(approval as never, params);
      expect(amended.envelopes[0].commands[0]).toMatchObject({
        type: "update_node_data", node_id: "video-a", data: { quality: "480P" },
      });
      const commands = amended.envelopes[0].commands;
      expect(commands[commands.length - 1]).toMatchObject({ type: "run_workflow" });
    } finally {
      useCanvasStore.setState({ nodes: previous.nodes, edges: previous.edges });
    }
  });

  it("keeps the selected 480P when unrelated canvas state changes before confirmation", () => {
    const previous = useCanvasStore.getState();
    const node = { id: "video-a", type: "videoNode" as const, position: { x: 0, y: 0 },
      data: { model: "video-model", quality: "720p", durationSec: 10,
        genMode: "textToVideo" as const, humanReview: false } };
    useCanvasStore.setState({ nodes: [node], edges: [] });
    const approval = {
      id: "resolution-ui", key: "resolution-ui", messageId: "assistant",
      receivedAt: 1, commandCount: 1, plans: [],
      envelopes: [{ schema_version: "canvas_chat_commands.v1" as const,
        commands: [{ type: "run_node_action" as const, node_id: "video-a", action: "generate_video" }],
      }],
    };
    const onApply = vi.fn();
    const view = render(createElement(CanvasCommandApprovalCardForTest,
      { approval, onApply, onCancel: vi.fn() }));
    try {
      fireEvent.click(view.getByRole("button", { name: /视频参数/ }));
      fireEvent.click(view.getByRole("button", { name: /^480P$/ }));
      fireEvent.click(view.getByRole("button", { name: /视频参数/ }));
      act(() => useCanvasStore.setState({ nodes: [{ ...node, position: { x: 30, y: 20 } }] }));
      expect(view.getByRole("button", { name: /视频参数.*480P/ })).toBeTruthy();
      const confirm = view.getAllByRole("button").find((button) =>
        button.textContent?.includes("canvasConfirmExecution") || button.textContent === "确认执行")!;
      fireEvent.click(confirm);
      expect(onApply.mock.calls[0][0].envelopes[0].commands[0]).toMatchObject({
        type: "update_node_data", data: { quality: "480P" },
      });
    } finally {
      view.unmount();
      useCanvasStore.setState({ nodes: previous.nodes, edges: previous.edges });
    }
  });

  it.each([false, true])("checks each final review flag in a mixed batch (explicit first: %s)", (explicitFirst) => {
    const previous = useCanvasStore.getState();
    const nodes = [false, true].map((explicit) => ({
      id: explicit ? "explicit-review" : "default-review", type: "videoNode" as const,
      position: { x: 0, y: 0 }, data: { model: "review-model", genMode: "imageToVideo" as const,
        prompt: "人物走路", ...(explicit ? { humanReview: true } : {}) },
    }));
    if (explicitFirst) nodes.reverse();
    useCanvasStore.setState({ nodes, edges: [] });
    const approval = { id: "mixed-review", key: "mixed-review", messageId: "assistant",
      receivedAt: 1, commandCount: 2, plans: [], envelopes: [{
        schema_version: "canvas_chat_commands.v1" as const,
        commands: nodes.map((node) => ({ type: "run_node_action" as const,
          node_id: node.id, action: "generate_video" })),
      }] };
    const onApply = vi.fn();
    const view = render(createElement(CanvasCommandApprovalCardForTest,
      { approval, onApply, onCancel: vi.fn() }));
    try {
      expect(view.getAllByLabelText("视频模型")).toHaveLength(1);
      fireEvent.click(view.getByRole("switch", { name: "真人审核" }));
      fireEvent.change(view.getByLabelText("视频模型"), { target: { value: "video-model" } });
      const confirm = view.getAllByRole("button").find((button) =>
        button.textContent?.includes("canvasConfirmExecution") || button.textContent === "确认执行")!;
      expect((confirm as HTMLButtonElement).disabled).toBe(true);
      fireEvent.click(confirm);
      expect(onApply).not.toHaveBeenCalled();
      fireEvent.change(view.getByLabelText("切换到支持真人验证的模型"),
        { target: { value: "review-model" } });
      expect((confirm as HTMLButtonElement).disabled).toBe(false);
      fireEvent.click(confirm);
      const commands = onApply.mock.calls[0][0].envelopes[0].commands;
      for (const nodeId of ["default-review", "explicit-review"]) {
        const finalData = Object.assign({}, ...commands.filter((command: {
          type: string; node_id: string;
        }) => command.type === "update_node_data" && command.node_id === nodeId)
          .map((command: { data: object }) => command.data));
        expect(finalData).toMatchObject({ model: "review-model", humanReview: nodeId === "explicit-review" });
      }
    } finally {
      view.unmount();
      useCanvasStore.setState({ nodes: previous.nodes, edges: previous.edges });
    }
  });

  const reviewApproval = {
    id: "review-capability", key: "review-capability", messageId: "assistant",
    receivedAt: 1, commandCount: 1, plans: [],
    envelopes: [{ schema_version: "canvas_chat_commands.v1" as const, commands: [
      { type: "run_node_action" as const, node_id: "review-video", action: "generate_video" },
    ] }],
  };

  it("pauses auto execution for an explicitly requested but unsupported review", () => {
    const nodes = [{ id: "review-video", type: "videoNode", position: { x: 0, y: 0 },
      data: { model: "custom-model", humanReview: true } }];
    expect(canvasApprovalRequiresHumanReviewConfirmationForTest(
      reviewApproval as never, nodes as never, [], [{ id: "custom-model", humanReview: false }],
    )).toBe(true);
  });

  it("recognizes review capability on custom model IDs", () => {
    const nodes = [{ id: "review-video", type: "videoNode", position: { x: 0, y: 0 },
      data: { model: "custom-model", genMode: "imageToVideo" } }];
    expect(canvasApprovalRequiresHumanReviewConfirmationForTest(
      reviewApproval as never, nodes as never, [], [{ id: "custom-model", humanReview: true }],
    )).toBe(true);
  });

  it("pauses text-to-video even when the selected model supports material review", () => {
    const nodes = [{ id: "review-video", type: "videoNode", position: { x: 0, y: 0 },
      data: { model: "review-model", genMode: "textToVideo", humanReview: true } }];
    expect(canvasApprovalRequiresHumanReviewConfirmationForTest(
      reviewApproval as never, nodes as never, [], [{ id: "review-model", humanReview: true }],
    )).toBe(true);
  });

  it("does not suggest switching models to enable review for text-to-video", () => {
    const previous = useCanvasStore.getState();
    useCanvasStore.setState({ nodes: [{ id: "review-video", type: "videoNode",
      position: { x: 0, y: 0 }, data: { model: "review-model", humanReview: true,
        genMode: "textToVideo", prompt: "人物走路" },
    }], edges: [] });
    const view = render(createElement(CanvasCommandApprovalCardForTest,
      { approval: reviewApproval, onApply: vi.fn(), onCancel: vi.fn() }));
    try {
      expect(view.getByText(/当前文生视频模式不支持真人验证/)).toBeTruthy();
      expect((view.getByLabelText("切换到支持真人验证的模型") as HTMLSelectElement).disabled).toBe(true);
    } finally {
      view.unmount();
      useCanvasStore.setState({ nodes: previous.nodes, edges: previous.edges });
    }
  });

  it.each(["disable", "switch", "cancel"])("requires an explicit %s choice before generation", (choice) => {
    const previous = useCanvasStore.getState();
    useCanvasStore.setState({ nodes: [{ id: "review-video", type: "videoNode",
      position: { x: 0, y: 0 }, data: { model: "video-model", humanReview: true,
        genMode: "imageToVideo", prompt: "人物走路" },
    }], edges: [] });
    const onApply = vi.fn();
    const onCancel = vi.fn();
    const view = render(createElement(CanvasCommandApprovalCardForTest,
      { approval: reviewApproval, onApply, onCancel }));
    try {
      const confirm = view.getAllByRole("button").find((button) =>
        button.textContent?.includes("canvasConfirmExecution") || button.textContent === "确认执行")!;
      expect(confirm).toBeTruthy();
      expect((confirm as HTMLButtonElement).disabled).toBe(true);
      expect(onApply).not.toHaveBeenCalled();
      if (choice === "cancel") {
        fireEvent.click(view.getByText("取消本次生成"));
        expect(onCancel).toHaveBeenCalledOnce();
        expect(onApply).not.toHaveBeenCalled();
        return;
      }
      if (choice === "disable") {
        fireEvent.click(view.getByText("关闭本次视频的真人验证"));
      } else {
        fireEvent.change(view.getByLabelText("切换到支持真人验证的模型"),
          { target: { value: "review-model" } });
      }
      expect((confirm as HTMLButtonElement).disabled).toBe(false);
      expect(onApply).not.toHaveBeenCalled();
      fireEvent.click(confirm);
      const commands = onApply.mock.calls[0][0].envelopes[0].commands;
      expect(commands[0]).toMatchObject({ type: "update_node_data", data: {
        model: choice === "switch" ? "review-model" : "video-model",
        humanReview: choice === "switch",
      } });
      expect(commands.at(-1)).toMatchObject({ type: "run_node_action", action: "generate_video" });
    } finally {
      view.unmount();
      useCanvasStore.setState({ nodes: previous.nodes, edges: previous.edges });
    }
  });

  it("updates video node data before running generate_video", () => {
    const approval = {
      id: "approval-a",
      key: "approval-a",
      messageId: "assistant-a",
      receivedAt: 1,
      commandCount: 1,
      plans: [],
      envelopes: [
        {
          schema_version: "canvas_chat_commands.v1" as const,
          commands: [
            { type: "run_node_action" as const, node_id: "video-a", action: "generate_video" },
          ],
        },
      ],
    };

    const amended = amendCanvasApprovalWithVideoParamsForTest(approval as never, {
      nodeId: "video-a",
      model: "newapi_seedance-2.0",
      aspectRatio: "9:16",
      quality: "1080P",
      durationSec: 10,
      generateAudio: true,
      humanReview: true,
      requiresHumanReviewConfirmation: true,
      count: 2,
    });

    expect(amended.envelopes[0].commands).toEqual([
      {
        type: "update_node_data",
        node_id: "video-a",
        data: {
          model: "newapi_seedance-2.0",
          aspectRatio: "9:16",
          quality: "1080P",
          durationSec: 10,
          generateAudio: true,
          humanReview: true,
          count: 2,
        },
      },
      { type: "run_node_action", node_id: "video-a", action: "generate_video" },
    ]);
  });

  it("requires confirmation for a Seedance image-to-video command", () => {
    const approval = {
      id: "approval-real-person",
      key: "approval-real-person",
      messageId: "assistant-real-person",
      receivedAt: 1,
      commandCount: 4,
      plans: [],
      envelopes: [
        {
          schema_version: "canvas_chat_commands.v1" as const,
          commands: [
            {
              type: "create_node" as const,
              client_id: "image-a",
              node_type: "imageGenNode" as const,
              data: { imageUrl: "/static/reference.png" },
            },
            {
              type: "create_node" as const,
              client_id: "video-a",
              node_type: "videoNode" as const,
              data: { model: "newapi_seedance-2.0-fast", genMode: "imageToVideo" },
            },
            {
              type: "create_edge" as const,
              source: "image-a",
              target: "video-a",
              link_type: "reference" as const,
            },
            { type: "run_node_action" as const, node_id: "video-a", action: "generate_video" },
          ],
        },
      ],
    };

    expect(
      canvasApprovalRequiresHumanReviewConfirmationForTest(
        approval as never,
        [],
        [],
      ),
    ).toBe(true);
  });

  it("does not require confirmation after human review is enabled", () => {
    const approval = {
      id: "approval-reviewed",
      key: "approval-reviewed",
      messageId: "assistant-reviewed",
      receivedAt: 1,
      commandCount: 1,
      plans: [],
      envelopes: [
        {
          schema_version: "canvas_chat_commands.v1" as const,
          commands: [
            { type: "run_node_action" as const, node_id: "video-a", action: "generate_video" },
          ],
        },
      ],
    };
    const nodes = [
      {
        id: "video-a",
        type: "videoNode",
        position: { x: 0, y: 0 },
        data: {
          model: "newapi_seedance-2.0-fast",
          genMode: "imageToVideo",
          humanReview: true,
        },
      },
    ];

    expect(
      canvasApprovalRequiresHumanReviewConfirmationForTest(
        approval as never,
        nodes as never,
        [],
      ),
    ).toBe(false);
  });

  it("requires confirmation and enables review before running a dynamic workflow", () => {
    const approval = {
      id: "approval-workflow",
      key: "approval-workflow",
      messageId: "assistant-workflow",
      receivedAt: 1,
      commandCount: 4,
      plans: [],
      envelopes: [
        {
          schema_version: "canvas_chat_commands.v1" as const,
          commands: [
            {
              type: "create_node" as const,
              client_id: "image-a",
              node_type: "imageGenNode" as const,
              data: { imageUrl: "/static/reference.png" },
            },
            {
              type: "create_node" as const,
              client_id: "video-a",
              node_type: "videoNode" as const,
              data: { genMode: "imageToVideo" },
            },
            {
              type: "create_edge" as const,
              source: "image-a",
              target: "video-a",
              link_type: "reference" as const,
            },
            {
              type: "run_workflow" as const,
              node_ids: ["image-a", "video-a"],
              scope: "selection" as const,
            },
          ],
        },
      ],
    };

    expect(
      canvasApprovalRequiresHumanReviewConfirmationForTest(
        approval as never,
        [],
        [],
      ),
    ).toBe(true);

    const amended = amendCanvasApprovalWithHumanReviewForTest(
      approval as never,
      ["video-a"],
      true,
    );
    expect(amended.envelopes[0].commands.slice(-2)).toEqual([
      {
        type: "update_node_data",
        node_id: "video-a",
        data: { humanReview: true },
      },
      {
        type: "run_workflow",
        node_ids: ["image-a", "video-a"],
        scope: "selection",
      },
    ]);
  });
});

describe("Skill Studio flow ordering", () => {
  it("places submitted clarification summaries at their saved text anchor", () => {
    const items = buildAssistantInteractionFlowItemsForTest(
      "你要做的是 Skill 配置草稿。我先用几道关键选择题帮你定方向。\n\n方向已明确，正在生成草稿。",
      [
        {
          type: "skill_studio.draft",
          anchor_text_prefix: "你要做的是 Skill 配置草稿。我先用几道关键选择题帮你定方向。\n\n方向已明确，正在生成草稿。",
          skill_studio_session_id: "skill_studio_01",
          skill: { id: "home-culture-poster" },
          recipes: [],
        },
      ],
      [
        {
          type: "assistant.clarification.request",
          submitted: true,
          bridge_key: "clarification-key",
          anchor_text_prefix: "你要做的是 Skill 配置草稿。我先用几道关键选择题帮你定方向。\n\n",
          questions: [],
          answers: {},
        },
      ],
    );

    expect(items.map((item) => item.kind)).toEqual(["text", "clarification", "text", "skill_studio"]);
    expect(items[0]).toMatchObject({
      kind: "text",
      text: "你要做的是 Skill 配置草稿。我先用几道关键选择题帮你定方向。\n\n",
    });
  });

  it("keeps interaction cards before text when they arrived before streaming text", () => {
    const items = buildAssistantInteractionFlowItemsForTest(
      "我会根据你的选择继续生成草稿。",
      [],
      [
        {
          type: "assistant.clarification.request",
          submitted: true,
          bridge_key: "clarification-key",
          questions: [],
          answers: {},
        },
      ],
    );

    expect(items.map((item) => item.kind)).toEqual(["clarification", "text"]);
    expect(items[1]).toMatchObject({ kind: "text", text: "我会根据你的选择继续生成草稿。" });
  });

  it("keeps a draft card at its arrival point when later text is appended after cancellation", () => {
    const firstText = "好的，明确了：我来生成完整的 Skill 配置草稿。";
    const continuation = "\n\n好的，已取消本次 Skill 草稿的保存，不会写入任何配置。";
    const items = buildAssistantInteractionFlowItemsForTest(
      `${firstText}${continuation}`,
      [
        {
          type: "skill_studio.draft",
          cancelled: true,
          received_at: 100,
          anchor_text_prefix: `${firstText}（正在提交草稿卡片）`,
          skill_studio_session_id: "skill_studio_01",
          skill: { id: "poster-skill" },
          recipes: [],
        },
      ],
      [],
    );

    expect(items.map((item) => item.kind)).toEqual(["text", "skill_studio", "text"]);
    expect(items[0]).toMatchObject({ kind: "text", text: firstText });
    expect(items[2]).toMatchObject({ kind: "text", text: continuation });
  });

  it("renders anchored cards at the text position where the event arrived", () => {
    const items = buildSkillStudioFlowItemsForTest(
      "先说明。\n后续文字。",
      [
        {
          type: "skill_studio.draft",
          anchor_text_prefix: "先说明。\n",
          skill_studio_session_id: "skill_studio_01",
          skill: { id: "poster-skill" },
          recipes: [],
        },
      ],
    );

    expect(items.map((item) => item.kind)).toEqual(["text", "event", "text"]);
    expect(items[0]).toMatchObject({ kind: "text", text: "先说明。\n" });
    expect(items[2]).toMatchObject({ kind: "text", text: "后续文字。" });
  });

  it("keeps stale-anchor cards after continuation text when streaming restarts after a tool result", () => {
    const items = buildSkillStudioFlowItemsForTest(
      "已保存这个 Skill，接下来可以继续扩展。",
      [
        {
          type: "skill_studio.draft",
          anchor_text_prefix: "Here's the complete Skill and Recipe draft:",
          skill_studio_session_id: "skill_studio_01",
          skill: { id: "poster-skill" },
          recipes: [],
        },
      ],
    );

    expect(items.map((item) => item.kind)).toEqual(["text", "event"]);
    expect(items[0]).toMatchObject({ kind: "text", text: "已保存这个 Skill，接下来可以继续扩展。" });
  });

  it("keeps submitted question cards after assistant narration when their saved anchor is stale", () => {
    const items = buildSkillStudioFlowItemsForTest(
      [
        "你要做一个「家乡文化海报」工作流 Skill——我先按 Skill Studio 的方式问几个关键选择，再据此起草完整 Skill/Recipe。",
        "这是 Skill Studio 配置，不是画布写入。先收几个方向信息，再生成完整 Skill/Recipe 草稿。",
        "已根据你的选择整理完整 Skill 草稿，正在提交可视化卡片供你确认与微调。",
      ].join("\n\n"),
      [
        {
          type: "skill_studio.questions",
          submitted: true,
          anchor_text_prefix: "我先进入 Skill Studio。",
          skill_studio_session_id: "skill_studio_01",
          selections: { audience: "local" },
          questions: [],
        },
      ],
    );

    expect(items.map((item) => item.kind)).toEqual(["text", "event"]);
    expect(items[0]).toMatchObject({
      kind: "text",
      text: expect.stringContaining("你要做一个「家乡文化海报」工作流 Skill"),
    });
  });

  it("keeps submitted unanchored question cards after assistant text", () => {
    const items = buildSkillStudioFlowItemsForTest(
      "我会根据你的选择生成草稿。",
      [
        {
          type: "skill_studio.questions",
          submitted: true,
          skill_studio_session_id: "skill_studio_01",
          selections: { audience: "young" },
          questions: [],
        },
      ],
    );

    expect(items.map((item) => item.kind)).toEqual(["text", "event"]);
  });

  it("keeps cancelled draft cards after text when no anchor is available", () => {
    const items = buildSkillStudioFlowItemsForTest(
      "已取消保存，我会继续按当前上下文回复。",
      [
        {
          type: "skill_studio.draft",
          cancelled: true,
          skill_studio_session_id: "skill_studio_01",
          skill: { id: "poster-skill" },
          recipes: [],
        },
      ],
    );

    expect(items.map((item) => item.kind)).toEqual(["text", "event"]);
    expect(items[0]).toMatchObject({ kind: "text", text: "已取消保存，我会继续按当前上下文回复。" });
  });

  it("keeps cancelled draft cards at the saved anchor before continuation text", () => {
    const items = buildSkillStudioFlowItemsForTest(
      "已生成 Skill 草稿，正在提交卡片。\n已取消保存，我会继续按当前上下文回复。",
      [
        {
          type: "skill_studio.draft",
          cancelled: true,
          anchor_text_prefix: "已生成 Skill 草稿，正在提交卡片。\n",
          skill_studio_session_id: "skill_studio_01",
          skill: { id: "poster-skill" },
          recipes: [],
        },
      ],
    );

    expect(items.map((item) => item.kind)).toEqual(["text", "event", "text"]);
    expect(items[0]).toMatchObject({ kind: "text", text: "已生成 Skill 草稿，正在提交卡片。\n" });
    expect(items[2]).toMatchObject({ kind: "text", text: "已取消保存，我会继续按当前上下文回复。" });
  });
});

describe("repeated canvas status collapsing", () => {
  it("collapses consecutive identical context flow items without crossing text", () => {
    const items = collapseRepeatedCanvasStatusFlowItemsForTest([
      {
        kind: "context",
        key: "context:1",
        activity: { key: "1", turnId: null, bridgeKey: null, status: "done", labels: ["节点详情"], errors: [] },
      },
      {
        kind: "context",
        key: "context:2",
        activity: { key: "2", turnId: null, bridgeKey: null, status: "done", labels: ["节点详情"], errors: [] },
      },
      { kind: "text", key: "text:1", text: "继续分析。" },
      {
        kind: "context",
        key: "context:3",
        activity: { key: "3", turnId: null, bridgeKey: null, status: "done", labels: ["节点详情"], errors: [] },
      },
      {
        kind: "context",
        key: "context:4",
        activity: { key: "4", turnId: null, bridgeKey: null, status: "done", labels: ["画布 Ontology"], errors: [] },
      },
    ]);

    expect(items).toHaveLength(4);
    expect(items[0]).toMatchObject({
      kind: "context",
      activity: { labels: ["节点详情"], repeatCount: 2 },
    });
    expect(items[1]).toMatchObject({ kind: "text" });
    expect(items[2]).toMatchObject({
      kind: "context",
      activity: { labels: ["节点详情"] },
    });
    expect(items[3]).toMatchObject({
      kind: "context",
      activity: { labels: ["画布 Ontology"] },
    });
  });

  it("collapses consecutive identical canvas context ordered parts for history and streaming", () => {
    const parts = collapseRepeatedCanvasStatusPartsForTest([
      {
        id: "context-1",
        type: "canvas_context",
        event: { key: "1", turnId: null, bridgeKey: null, status: "done", labels: ["节点详情"], errors: [] },
      },
      {
        id: "context-2",
        type: "canvas_context",
        event: { key: "2", turnId: null, bridgeKey: null, status: "done", labels: ["节点详情"], errors: [] },
      },
      { id: "text-1", type: "text", text: "Let me continue." },
      {
        id: "context-3",
        type: "canvas_context",
        event: { key: "3", turnId: null, bridgeKey: null, status: "done", labels: ["节点详情"], errors: [] },
      },
    ]);

    expect(parts).toHaveLength(3);
    expect(parts[0]).toMatchObject({
      type: "canvas_context",
      event: { labels: ["节点详情"], repeatCount: 2 },
    });
    expect(parts[1]).toMatchObject({ type: "text" });
    expect(parts[2]).toMatchObject({
      type: "canvas_context",
      event: { labels: ["节点详情"] },
    });
  });
});

describe("Freezone chat scope", () => {
  it("keeps different Freezone canvases in separate local session buckets", () => {
    const canvasA = scopeForProjectForTest("project-a", "freezone", "canvas-a");
    const canvasB = scopeForProjectForTest("project-a", "freezone", "canvas-b");

    expect(canvasA).toMatchObject({
      kind: "project",
      id: "project-a",
      surface: "freezone",
      canvasId: "canvas-a",
    });
    expect(scopeSessionKeyForTest(canvasA)).toBe(
      "supertale:project:project-a:freezone:canvas-a:agent:main",
    );
    expect(scopeSessionKeyForTest(canvasB)).toBe(
      "supertale:project:project-a:freezone:canvas-b:agent:main",
    );
  });

  it("keeps different Freezone agents on the same canvas in separate local session buckets", () => {
    const agentA = scopeForProjectForTest("project-a", "freezone", "canvas-a", "main");
    const agentB = scopeForProjectForTest("project-a", "freezone", "canvas-a", "agent-2");

    expect(agentA).toMatchObject({
      kind: "project",
      id: "project-a",
      surface: "freezone",
      canvasId: "canvas-a",
      agentId: "main",
    });
    expect(scopeSessionKeyForTest(agentA)).toBe(
      "supertale:project:project-a:freezone:canvas-a:agent:main",
    );
    expect(scopeSessionKeyForTest(agentB)).toBe(
      "supertale:project:project-a:freezone:canvas-a:agent:agent-2",
    );
  });

  it("does not let agent ids affect director chat scopes", () => {
    const director = scopeForProjectForTest("project-a", "director", null, "agent-2");

    expect(director).toEqual({
      kind: "project",
      id: "project-a",
      surface: "director",
      canvasId: null,
    });
    expect(scopeSessionKeyForTest(director)).toBe("supertale:project:project-a:director");
  });
});

describe("useSuperChat websocket lifecycle", () => {
  const OriginalWebSocket = globalThis.WebSocket;

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    localStorage.removeItem("freezone.canvasCommandExecutionMode");
    Object.defineProperty(globalThis, "WebSocket", {
      value: OriginalWebSocket,
      writable: true,
      configurable: true,
    });
  });

  it("does not open a websocket while the panel connection is disabled", () => {
    vi.useFakeTimers();
    const sockets: unknown[] = [];
    class TestWebSocket {
      static OPEN = 1;
      readyState = 0;
      onopen: (() => void) | null = null;
      onmessage: ((event: MessageEvent) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;

      constructor() {
        sockets.push(this);
      }

      send() {}
      close() {}
    }
    Object.defineProperty(globalThis, "WebSocket", {
      value: TestWebSocket,
      writable: true,
      configurable: true,
    });

    renderHook(() =>
      useSuperChat({
        project: "project-a",
        displayName: "Tester",
        surface: "freezone",
        freezoneCanvasId: "canvas-a",
        freezoneAgentId: "agent-2",
        connectionEnabled: false,
      }),
    );

    act(() => {
      vi.advanceTimersByTime(100);
    });

    expect(sockets).toHaveLength(0);
  });

  it("sends original user text separately from augmented transport text", async () => {
    localStorage.setItem("freezone.canvasCommandExecutionMode", "auto_execute");
    const sentFrames: string[] = [];
    class TestWebSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((event: MessageEvent) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;

      constructor() {
        sockets.push(this);
      }

      send(frame: string) {
        sentFrames.push(frame);
      }

      close() {}
    }
    const sockets: TestWebSocket[] = [];
    Object.defineProperty(globalThis, "WebSocket", {
      value: TestWebSocket,
      writable: true,
      configurable: true,
    });

    const hook = renderHook(() =>
      useSuperChat({
        project: "project-a",
        displayName: "Tester",
        surface: "freezone",
        freezoneCanvasId: "canvas-a",
      }),
    );

    await waitFor(() => expect(sockets).toHaveLength(1));
    await act(async () => {
      sockets[0]?.onopen?.();
      sockets[0]?.onmessage?.({
        data: JSON.stringify({
          type: "scope.changed",
          scope: {
            kind: "project",
            id: "project-a",
            surface: "freezone",
            canvasId: "canvas-a",
          },
          history: [],
        }),
      } as MessageEvent);
    });
    await waitFor(() => expect(hook.result.current.connected).toBe(true));

    act(() => {
      hook.result.current.send(
        "查看下当前节点详情然后返回ok",
        [],
        "查看下当前节点详情然后返回ok\n\nnode_type: skillNode\navailable_actions: run_skill",
      );
    });

    const chatFrame = sentFrames
      .map((frame) => JSON.parse(frame) as Record<string, unknown>)
      .find((frame) => frame.type === "chat.message");

    expect(chatFrame).toEqual(expect.objectContaining({
      text: expect.stringContaining("node_type: skillNode"),
      user_text: "查看下当前节点详情然后返回ok",
      context: {
        freezone_canvas_id: "canvas-a",
        ui_locale: expect.stringMatching(/^(zh|en|pt|vi)$/),
        canvas_command_execution_mode: "auto_execute",
      },
    }));
  });

  it("names the open compose node in the chat context only while the workspace is open", async () => {
    localStorage.setItem("freezone.canvasCommandExecutionMode", "manual_confirm");
    const sentFrames: string[] = [];
    class TestWebSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((event: MessageEvent) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;

      constructor() {
        sockets.push(this);
      }

      send(frame: string) {
        sentFrames.push(frame);
      }

      close() {}
    }
    const sockets: TestWebSocket[] = [];
    Object.defineProperty(globalThis, "WebSocket", {
      value: TestWebSocket,
      writable: true,
      configurable: true,
    });

    const hook = renderHook(
      ({ composeNodeId }: { composeNodeId: string | null }) =>
        useSuperChat({
          project: "project-a",
          displayName: "Tester",
          surface: "freezone",
          freezoneCanvasId: "canvas-a",
          freezoneComposeNodeId: composeNodeId,
        }),
      { initialProps: { composeNodeId: "compose-1" as string | null } },
    );

    await waitFor(() => expect(sockets).toHaveLength(1));
    await act(async () => {
      sockets[0]?.onopen?.();
      sockets[0]?.onmessage?.({
        data: JSON.stringify({
          type: "scope.changed",
          scope: {
            kind: "project",
            id: "project-a",
            surface: "freezone",
            canvasId: "canvas-a",
          },
          history: [],
        }),
      } as MessageEvent);
    });
    await waitFor(() => expect(hook.result.current.connected).toBe(true));

    act(() => {
      hook.result.current.send("把第二段提前一秒");
    });
    const inside = sentFrames
      .map((frame) => JSON.parse(frame) as Record<string, unknown>)
      .filter((frame) => frame.type === "chat.message");
    expect(inside[inside.length - 1]).toEqual(expect.objectContaining({
      context: {
        freezone_canvas_id: "canvas-a",
        ui_locale: expect.stringMatching(/^(zh|en|pt|vi)$/),
        canvas_command_execution_mode: "manual_confirm",
        freezone_compose_node_id: "compose-1",
      },
    }));

    hook.rerender({ composeNodeId: null });
    act(() => {
      hook.result.current.send("看看画布");
    });
    const outside = sentFrames
      .map((frame) => JSON.parse(frame) as Record<string, unknown>)
      .filter((frame) => frame.type === "chat.message");
    expect(outside[outside.length - 1]).toEqual(expect.objectContaining({
      context: {
        freezone_canvas_id: "canvas-a",
        ui_locale: expect.stringMatching(/^(zh|en|pt|vi)$/),
        canvas_command_execution_mode: "manual_confirm",
      },
    }));
  });

  it("cancels only the active business turn in the current scope", async () => {
    apiPostMock.mockClear();
    const sentFrames: string[] = [];
    const closeCalls: Array<[number | undefined, string | undefined]> = [];
    class TestWebSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((event: MessageEvent) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;

      constructor() {
        sockets.push(this);
      }

      send(frame: string) {
        sentFrames.push(frame);
      }

      close(code?: number, reason?: string) {
        closeCalls.push([code, reason]);
      }
    }
    const sockets: TestWebSocket[] = [];
    Object.defineProperty(globalThis, "WebSocket", {
      value: TestWebSocket,
      writable: true,
      configurable: true,
    });
    const scope = {
      kind: "project" as const,
      id: "project-a",
      surface: "freezone" as const,
      canvasId: "canvas-a",
      agentId: "agent-2",
    };
    const hook = renderHook(() => useSuperChat({
      project: "project-a",
      displayName: "Tester",
      surface: "freezone",
      freezoneCanvasId: "canvas-a",
      freezoneAgentId: "agent-2",
    }));
    await waitFor(() => expect(sockets).toHaveLength(1));
    await act(async () => {
      sockets[0]?.onopen?.();
      sockets[0]?.onmessage?.({
        data: JSON.stringify({ type: "scope.changed", scope, history: [], busy: false }),
      } as MessageEvent);
    });
    await waitFor(() => expect(hook.result.current.connected).toBe(true));

    act(() => {
      expect(hook.result.current.send("keep this scoped", [])).toBe(true);
    });
    const chatFrame = sentFrames
      .map((frame) => JSON.parse(frame) as Record<string, unknown>)
      .find((frame) => frame.type === "chat.message");
    expect(chatFrame?.turn_id).toEqual(expect.any(String));

    act(() => hook.result.current.abort());

    await waitFor(() => expect(apiPostMock).toHaveBeenCalledWith("api/v1/chat/cancel", {
      json: { scope, turn_id: chatFrame?.turn_id },
    }));
    // 取消是请求而不是终态，连接要留着等服务端的终态帧。这里只断言"取消发给了正确的
    // 业务轮次"（本测试的主题），关连接的时机由下面两条专门的测试管。
    expect(closeCalls).toEqual([]);
  });

  it("keeps the websocket open after abort until the server terminal frame arrives", async () => {
    apiPostMock.mockClear();
    const sentFrames: string[] = [];
    const closeCalls: Array<[number | undefined, string | undefined]> = [];
    class TestWebSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((event: MessageEvent) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;

      constructor() {
        sockets.push(this);
      }

      send(frame: string) {
        sentFrames.push(frame);
      }

      close(code?: number, reason?: string) {
        closeCalls.push([code, reason]);
        this.readyState = 3;
      }
    }
    const sockets: TestWebSocket[] = [];
    Object.defineProperty(globalThis, "WebSocket", {
      value: TestWebSocket,
      writable: true,
      configurable: true,
    });
    const scope = {
      kind: "project" as const,
      id: "project-a",
      surface: "freezone" as const,
      canvasId: "canvas-a",
      agentId: "agent-2",
    };
    const hook = renderHook(() => useSuperChat({
      project: "project-a",
      displayName: "Tester",
      surface: "freezone",
      freezoneCanvasId: "canvas-a",
      freezoneAgentId: "agent-2",
    }));
    await waitFor(() => expect(sockets).toHaveLength(1));
    await act(async () => {
      sockets[0]?.onopen?.();
      sockets[0]?.onmessage?.({
        data: JSON.stringify({ type: "scope.changed", scope, history: [], busy: false }),
      } as MessageEvent);
    });
    await waitFor(() => expect(hook.result.current.connected).toBe(true));
    act(() => {
      expect(hook.result.current.send("cancel me", [])).toBe(true);
    });
    const turnId = sentFrames
      .map((frame) => JSON.parse(frame) as Record<string, unknown>)
      .find((frame) => frame.type === "chat.message")?.turn_id as string;

    act(() => hook.result.current.abort());

    // 服务端要在几十毫秒内把 `agent.turn.completed disposition=cancelled` 发到这条
    // 连接上；abort 立刻 close 的话这一帧对任何客户端都不可观测。
    expect(closeCalls).toEqual([]);
    expect(sockets[0]?.readyState).toBe(1);

    const historyRequestsBefore = sentFrames.map(raw => JSON.parse(raw))
      .filter(frame => frame.type === "scope.set").length;
    await act(async () => {
      sockets[0]?.onmessage?.({ data: JSON.stringify({ type: "chat.item", scope, turn_id: turnId,
        message_id: "assistant:cancelled", item_id: "msg-cancelled",
        card: { id: "msg-cancelled", type: "text", text: "Late reply" } }) } as MessageEvent);
      sockets[0]?.onmessage?.({ data: JSON.stringify({ type: "chat.item.delta", scope, turn_id: turnId,
        message_id: "assistant:cancelled", item_id: "msg-cancelled", kind: "text", offset: 0,
        text: "Late delta" }) } as MessageEvent);
    });
    expect(hook.result.current.messages.some(message => message.text === "Late reply")).toBe(false);
    await act(async () => {
      sockets[0]?.onmessage?.({
        data: JSON.stringify({
          type: "agent.turn.completed",
          scope,
          turn_id: turnId,
          status: "cancelled",
          disposition: "cancelled",
        }),
      } as MessageEvent);
      sockets[0]?.onmessage?.({
        data: JSON.stringify({ type: "chat.done", scope, turn_id: turnId }),
      } as MessageEvent);
    });

    // 正常收到终态帧就不需要关连接了，也不该触发重连。
    expect(closeCalls).toEqual([]);
    expect(sockets).toHaveLength(1);
    expect(hook.result.current.busy).toBe(false);
    expect(sentFrames.map(raw => JSON.parse(raw)).filter(frame => frame.type === "scope.set"))
      .toHaveLength(historyRequestsBefore + 1);
  });

  it("closes the websocket when no terminal frame arrives within the abort grace window", async () => {
    apiPostMock.mockClear();
    const sentFrames: string[] = [];
    const closeCalls: Array<[number | undefined, string | undefined]> = [];
    class TestWebSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((event: MessageEvent) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;

      constructor() {
        sockets.push(this);
      }

      send(frame: string) {
        sentFrames.push(frame);
      }

      close(code?: number, reason?: string) {
        closeCalls.push([code, reason]);
        this.readyState = 3;
      }
    }
    const sockets: TestWebSocket[] = [];
    Object.defineProperty(globalThis, "WebSocket", {
      value: TestWebSocket,
      writable: true,
      configurable: true,
    });
    const scope = {
      kind: "project" as const,
      id: "project-a",
      surface: "freezone" as const,
      canvasId: "canvas-a",
      agentId: "agent-2",
    };
    const hook = renderHook(() => useSuperChat({
      project: "project-a",
      displayName: "Tester",
      surface: "freezone",
      freezoneCanvasId: "canvas-a",
      freezoneAgentId: "agent-2",
    }));
    await waitFor(() => expect(sockets).toHaveLength(1));
    await act(async () => {
      sockets[0]?.onopen?.();
      sockets[0]?.onmessage?.({
        data: JSON.stringify({ type: "scope.changed", scope, history: [], busy: false }),
      } as MessageEvent);
    });
    await waitFor(() => expect(hook.result.current.connected).toBe(true));
    act(() => {
      expect(hook.result.current.send("cancel me", [])).toBe(true);
    });

    vi.useFakeTimers();
    act(() => hook.result.current.abort());
    expect(closeCalls).toEqual([]);

    act(() => {
      vi.advanceTimersByTime(abortTerminalGraceMsForTest() - 1);
    });
    expect(closeCalls).toEqual([]);

    act(() => {
      vi.advanceTimersByTime(1);
    });
    // 服务端一直不给终态帧时才自救：关掉并让 onclose 重连，用历史对账。
    expect(closeCalls).toEqual([[4000, "client abort"]]);
  });

  it("defaults freezone canvas execution context to manual confirmation", () => {
    expect(freezoneCanvasCommandExecutionModeForTest()).toBe("manual_confirm");
  });

  it("ignores legacy reply and thought deltas without creating messages", async () => {
    const sockets: TestSocket[] = [];
    class TestSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((event: MessageEvent) => void) | null = null;
      onerror = null;
      onclose = null;
      constructor() { sockets.push(this); }
      send() {}
      close() {}
    }
    vi.stubGlobal("WebSocket", TestSocket);
    const hook = renderHook(() => useSuperChat({ project: "legacy-ignored", displayName: "Tester" }));
    try {
      await waitFor(() => expect(sockets).toHaveLength(1));
      await act(async () => {
        sockets[0].onopen?.();
        for (const frame of [
          { type: "assistant.delta", turn_id: "legacy", offset: 0, text: "Obsolete reply" },
          { type: "agent.thought.delta", turn_id: "legacy", text: "Obsolete thought" },
        ]) sockets[0].onmessage?.({ data: JSON.stringify(frame) } as MessageEvent);
      });
      expect(hook.result.current.messages).toEqual([]);
    } finally {
      hook.unmount();
      vi.unstubAllGlobals();
    }
  });

  it("renders server text items and deltas by message and item id", async () => {
    class TestWebSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((event: MessageEvent) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;

      constructor() {
        sockets.push(this);
      }

      send() {}
      close() {}
    }
    const sockets: TestWebSocket[] = [];
    Object.defineProperty(globalThis, "WebSocket", {
      value: TestWebSocket,
      writable: true,
      configurable: true,
    });

    const hook = renderHook(() =>
      useSuperChat({ project: "project-delta-patch", displayName: "Tester" }),
    );
    await waitFor(() => expect(sockets).toHaveLength(1));
    const socket = sockets[0];
    const scope = { kind: "project", id: "project-delta-patch" };
    const frame = async (payload: Record<string, unknown>) => {
      await act(async () => { socket.onmessage?.({ data: JSON.stringify(payload) } as MessageEvent); });
    };
    await act(async () => { socket.onopen?.(); });
    await frame({ type: "scope.changed", scope, history: [] });
    const target = { scope, turn_id: "turn-1", message_id: "assistant:codex-turn-1", item_id: "msg-1" };
    await frame({ type: "chat.item", ...target, card: { id: "msg-1", seq: 10, type: "text", text: "" } });
    await frame({ type: "chat.item.delta", ...target, kind: "text", offset: 0, text: "Hel" });
    expect(hook.result.current.messages[0]?.text).toBe("Hel");
    await frame({ type: "chat.item.delta", ...target, kind: "text", offset: 3, text: "lo" });
    await frame({ type: "chat.item", ...target, card: { id: "msg-1", seq: 10, type: "text", text: "Hello" } });
    expect(hook.result.current.messages).toEqual([expect.objectContaining({
      id: "assistant:codex-turn-1", role: "assistant", turnId: "turn-1", text: "Hello",
      parts: [{ id: "msg-1", seq: 10, type: "text", text: "Hello" }],
    })]);
    const before = hook.result.current.messages;
    await frame({ type: "assistant.delta", scope, turn_id: "turn-1", offset: 0, text: "Obsolete reply" });
    await frame({ type: "agent.thought.delta", scope, turn_id: "turn-1", text: "Obsolete thought" });
    expect(hook.result.current.messages).toEqual(before);
    await frame({ type: "assistant.delta", scope, turn_id: "obsolete-turn", offset: 0, text: "Obsolete reply" });
    await frame({ type: "agent.thought.delta", scope, turn_id: "obsolete-turn", text: "Obsolete thought" });
    expect(hook.result.current.messages).toEqual(before);
    await frame({ type: "assistant.clarification.event", scope, turn_id: "turn-1", bridge_key: "bk-1",
      event: { type: "assistant.clarification.request", questions: [] } });
    const assistants = hook.result.current.messages.filter(message => message.role === "assistant");
    expect(assistants).toHaveLength(1);
    expect(assistants[0].id).toBe("assistant:codex-turn-1");
    expect(assistants[0].uiEvents).toEqual([expect.objectContaining({ anchor_text_prefix: "Hello" })]);
    hook.unmount();
  });

  it("reconciles a partial stream from the final message carried by chat.done", async () => {
    const sentFrames: string[] = [];
    class TestWebSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((event: MessageEvent) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;

      constructor() {
        sockets.push(this);
      }

      send(data: string) {
        sentFrames.push(data);
      }
      close() {}
    }
    const sockets: TestWebSocket[] = [];
    Object.defineProperty(globalThis, "WebSocket", {
      value: TestWebSocket,
      writable: true,
      configurable: true,
    });

    const hook = renderHook(() =>
      useSuperChat({ project: "project-a", displayName: "Tester" }),
    );
    await waitFor(() => expect(sockets).toHaveLength(1));
    const socket = sockets[0];
    const scope = { kind: "project", id: "project-a" };

    await act(async () => {
      socket.onopen?.();
      socket.onmessage?.({
        data: JSON.stringify({ type: "scope.changed", scope, history: [] }),
      } as MessageEvent);
      socket.onmessage?.({
        data: JSON.stringify({
          type: "chat.item",
          scope,
          turn_id: "turn-identity",
          message_id: "assistant:identity",
          item_id: "msg-identity",
          card: { id: "msg-identity", type: "text", text: "Partial reply" },
        }),
      } as MessageEvent);
      socket.onmessage?.({
        data: JSON.stringify({
          type: "chat.done",
          scope,
          turn_id: "turn-identity",
          message: {
            id: 403,
            role: "assistant",
            content: "身份规划已完成，可直接进入下一步（剧本生成）。",
            created_at: "2026-08-04T09:13:46.445748+00:00",
          },
        }),
      } as MessageEvent);
    });

    await waitFor(() => {
      const replies = hook.result.current.messages.filter((item) => item.role === "assistant");
      expect(replies).toHaveLength(1);
      expect(replies[0]?.text).toBe("身份规划已完成，可直接进入下一步（剧本生成）。");
    });
    expect(
      sentFrames
        .map((frame) => JSON.parse(frame) as Record<string, unknown>)
        .filter((frame) => frame.type === "scope.set"),
    ).toHaveLength(2);
  });

  it("keeps merged assistant parts after the final assistant message arrives", async () => {
    apiPostMock.mockClear();
    class TestWebSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((event: MessageEvent) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;

      constructor() {
        sockets.push(this);
      }

      send() {}
      close() {}
    }
    const sockets: TestWebSocket[] = [];
    Object.defineProperty(globalThis, "WebSocket", {
      value: TestWebSocket,
      writable: true,
      configurable: true,
    });

    const hook = renderHook(() =>
      useSuperChat({
        project: "project-a",
        displayName: "Tester",
        surface: "freezone",
        freezoneCanvasId: "canvas-a",
        freezoneAgentId: "agent-2",
      }),
    );

    await waitFor(() => expect(sockets).toHaveLength(1));
    const socket = sockets[0];
    await waitFor(() => expect(socket.onmessage).toBeTypeOf("function"));
    await act(async () => {
      socket.onopen?.();
    });
    const scope = {
      kind: "project",
      id: "project-a",
      surface: "freezone",
      canvasId: "canvas-a",
      agentId: "agent-2",
    };

    await act(async () => {
      socket.onmessage?.({
        data: JSON.stringify({
          type: "assistant.clarification.event",
          scope,
          turn_id: "turn-1",
          bridge_key: "clarify-key-1",
          event: {
            type: "assistant.clarification.request",
            bridge_key: "clarify-key-1",
            clarification_id: "skill-setup",
            questions: [],
          },
        }),
      } as MessageEvent);
    });

    await waitFor(() => {
      expect(hook.result.current.messages.some((item) =>
        item.parts?.some((part) => part.type === "clarification"),
      )).toBe(true);
    });

    await act(async () => {
      socket.onmessage?.({
        data: JSON.stringify({
          type: "assistant.message",
          scope,
          turn_id: "turn-1",
          message: {
            id: 9,
            role: "assistant",
            content: "草稿已生成。",
            turn_id: "turn-1",
            created_at: "2026-07-13T08:00:00+00:00",
            parts: [
              {
                id: "skill_studio.draft:draft-key-1",
                type: "skill_studio",
                event: {
                  type: "skill_studio.draft",
                  bridge_key: "draft-key-1",
                  skill_studio_session_id: "studio-1",
                  draft: { skill: { id: "hometown-skill" }, recipes: [] },
                },
              },
            ],
          },
        }),
      } as MessageEvent);
    });

    expect(hook.result.current.messages.find(message => message.turnId === "turn-1")?.parts)
      .toEqual(expect.arrayContaining([
        expect.objectContaining({ type: "clarification" }),
        expect.objectContaining({ type: "skill_studio" }),
        expect.objectContaining({ type: "text", text: "草稿已生成。" }),
      ]));
  });

  it("keeps an active thought running across hidden catalog draft tools", async () => {
    class TestWebSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((event: MessageEvent) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;

      constructor() {
        sockets.push(this);
      }

      send() {}
      close() {}
    }
    const sockets: TestWebSocket[] = [];
    Object.defineProperty(globalThis, "WebSocket", {
      value: TestWebSocket,
      writable: true,
      configurable: true,
    });

    const hook = renderHook(() =>
      useSuperChat({
        project: "project-a",
        displayName: "Tester",
        surface: "freezone",
        freezoneCanvasId: "canvas-a",
        freezoneAgentId: "agent-2",
      }),
    );

    await waitFor(() => expect(sockets).toHaveLength(1));
    const socket = sockets[0];
    await waitFor(() => expect(socket.onmessage).toBeTypeOf("function"));
    await act(async () => {
      socket.onopen?.();
    });
    const scope = {
      kind: "project",
      id: "project-a",
      surface: "freezone",
      canvasId: "canvas-a",
      agentId: "agent-2",
    };

    await act(async () => {
      socket.onmessage?.({
        data: JSON.stringify({
          type: "chat.item", scope, turn_id: "turn-1",
          message_id: "assistant:codex-turn-1", item_id: "reason-1",
          card: { id: "reason-1", type: "agent_thought", event: {
            type: "agent.thought", turn_id: "turn-1", text: "I should submit the draft chunks.",
            status: "running", truncated: false,
          } },
        }),
      } as MessageEvent);
      socket.onmessage?.({
        data: JSON.stringify({
          type: "agent.tool.started",
          scope,
          turn_id: "turn-1",
          call_id: "call-1",
          name: "freezone_put_agent_catalog_recipe",
          status: "running",
        }),
      } as MessageEvent);
    });

    await waitFor(() => {
      const assistant = hook.result.current.messages.find((item) => item.turnId === "turn-1");
      const parts = assistant?.parts ?? [];
      expect(parts.some((part) => part.type === "tool_status")).toBe(false);
      const thoughtPart = parts.find((part) => part.type === "agent_thought") as
        | { event: unknown }
        | undefined;
      expect(thoughtPart?.event).toMatchObject({ status: "running" });
    });
  });

  it.each(TOOL_NAME_PREFIXES)(
    "shows the read-only incomplete Skill Studio draft when a turn with $runtime draft tools ends without a final draft",
    async ({ prefix }) => {
      class TestWebSocket {
        static OPEN = 1;
        readyState = 1;
        onopen: (() => void) | null = null;
        onmessage: ((event: MessageEvent) => void) | null = null;
        onerror: (() => void) | null = null;
        onclose: ((event: CloseEvent) => void) | null = null;

        constructor() {
          sockets.push(this);
        }

        send() {}
        close() {}
      }
      const sockets: TestWebSocket[] = [];
      Object.defineProperty(globalThis, "WebSocket", {
        value: TestWebSocket,
        writable: true,
        configurable: true,
      });

      const hook = renderHook(() =>
        useSuperChat({
          project: "project-a",
          displayName: "Tester",
          surface: "freezone",
          freezoneCanvasId: "canvas-a",
          freezoneAgentId: "agent-2",
        }),
      );

      await waitFor(() => expect(sockets).toHaveLength(1));
      const socket = sockets[0];
      await waitFor(() => expect(socket.onmessage).toBeTypeOf("function"));
      await act(async () => {
        socket.onopen?.();
      });
      const scope = {
        kind: "project",
        id: "project-a",
        surface: "freezone",
        canvasId: "canvas-a",
        agentId: "agent-2",
      };

      await act(async () => {
        for (const frame of [
          skillStudioToolFrame(
            `${prefix}freezone_put_agent_catalog_skill`,
            "mcp-skill",
            { skill: { id: "public-service-video", description: "公益短片 Skill" } },
            scope,
          ),
          skillStudioToolFrame(
            `${prefix}freezone_put_agent_catalog_recipe`,
            "mcp-recipe",
            { index: 0, recipe: { id: "public-service-video-recipe", name: "公益短片" } },
            scope,
          ),
          { type: "chat.done", scope, turn_id: "turn-1" },
        ]) {
          socket.onmessage?.({ data: JSON.stringify(frame) } as MessageEvent);
        }
      });

      await waitFor(() => {
        const assistant = hook.result.current.messages.find((item) =>
          item.role === "assistant" && item.turnId === "turn-1");
        const draft = assistant?.uiEvents?.find((event): event is Record<string, unknown> =>
          Boolean(event && typeof event === "object"
            && (event as Record<string, unknown>).type === "skill_studio.draft"));
        expect(draft).toMatchObject({
          skill_studio_session_id: "skill_studio_01",
          incomplete: true,
          read_only: true,
          skill: { id: "public-service-video" },
          recipes: [{ id: "public-service-video-recipe" }],
        });
      });
    },
  );

  it("updates local draft part state after confirming a Skill Studio draft", async () => {
    apiPostMock.mockClear();
    class TestWebSocket {
      static OPEN = 1;
      readyState = 1;
      sent: string[] = [];
      onopen: (() => void) | null = null;
      onmessage: ((event: MessageEvent) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;

      constructor() {
        sockets.push(this);
      }

      send(value: string) {
        this.sent.push(value);
      }
      close() {}
    }
    const sockets: TestWebSocket[] = [];
    Object.defineProperty(globalThis, "WebSocket", {
      value: TestWebSocket,
      writable: true,
      configurable: true,
    });

    const hook = renderHook(() =>
      useSuperChat({
        project: "project-a",
        displayName: "Tester",
        surface: "freezone",
        freezoneCanvasId: "canvas-a",
        freezoneAgentId: "agent-2",
      }),
    );

    await waitFor(() => expect(sockets).toHaveLength(1));
    const socket = sockets[0];
    await waitFor(() => expect(socket.onmessage).toBeTypeOf("function"));
    await act(async () => {
      socket.onopen?.();
    });
    const scope = {
      kind: "project",
      id: "project-a",
      surface: "freezone",
      canvasId: "canvas-a",
      agentId: "agent-2",
    };

    await act(async () => {
      socket.onmessage?.({
        data: JSON.stringify({
          type: "assistant.message",
          scope,
          turn_id: "turn-1",
          message: {
            id: 10,
            role: "assistant",
            content: "草稿已生成。",
            turn_id: "turn-1",
            created_at: "2026-07-13T08:00:00+00:00",
            parts: [
              {
                id: "skill_studio.draft:draft-key-1",
                type: "skill_studio",
                event: {
                  type: "skill_studio.draft",
                  bridge_key: "draft-key-1",
                  skill_studio_session_id: "studio-1",
                  mode: "create",
                  draft: {
                    summary: "草稿",
                    skill: { id: "saved-skill" },
                    recipes: [{ id: "saved-recipe" }],
                    warnings: [],
                  },
                },
              },
            ],
          },
        }),
      } as MessageEvent);
    });

    await waitFor(() => {
      expect(hook.result.current.messages.some((message) =>
        message.parts?.some((part) => part.type === "skill_studio"),
      )).toBe(true);
    });
    apiPostMock.mockClear();

    act(() => {
      const draftPart = hook.result.current.messages
        .flatMap((message) => message.parts ?? [])
        .find((part) => part.type === "skill_studio");
      const draft = draftPart?.type === "skill_studio"
        ? draftPart.event as { type: "skill_studio.draft" }
        : null;
      hook.result.current.updateUiEvent(
        "turn-1",
        (candidate) =>
          Boolean(
            candidate
            && typeof candidate === "object"
            && (candidate as Record<string, unknown>).type === "skill_studio.draft"
            && (candidate as Record<string, unknown>).bridge_key === "draft-key-1",
          ),
        (candidate) => ({
          ...(candidate as Record<string, unknown>),
          submitted: true,
          saved_to_catalog: true,
          saved_skill_ids: ["saved-skill"],
          saved_recipe_ids: ["saved-recipe"],
          action: "confirm_add",
          draft: {
            summary: "草稿",
            skill: { id: "saved-skill" },
            recipes: [{ id: "saved-recipe" }],
            warnings: [],
          },
        }),
      );
      expect(draft?.type).toBe("skill_studio.draft");
    });

    expect(hook.result.current.messages.find(message => message.turnId === "turn-1")?.parts)
      .toEqual(expect.arrayContaining([
        expect.objectContaining({ type: "skill_studio", event: expect.objectContaining({
          type: "skill_studio.draft",
          submitted: true,
          saved_to_catalog: true,
          saved_skill_ids: ["saved-skill"],
          saved_recipe_ids: ["saved-recipe"],
        }) }),
        expect.objectContaining({ type: "text", text: "草稿已生成。" }),
      ]));
  });
});

describe("canvas command bridge events", () => {
  it("passes the current assistant text as the canvas command anchor", () => {
    const received: unknown[] = [];
    const handleEvent = (event: Event) => {
      received.push((event as CustomEvent).detail);
    };
    window.addEventListener(SUPERCHAT_CANVAS_COMMAND_EVENT, handleEvent);

    try {
      dispatchCanvasCommandFrameForTest(
        {
          type: "canvas.command",
          turn_id: "turn-a",
          bridge_key: "bridge-a",
          canvas_id: "canvas-a",
          envelope: { schema_version: "canvas_chat_commands.v1", commands: [] },
        },
        "正在更新视频节点的内容...\n",
      );
    } finally {
      window.removeEventListener(SUPERCHAT_CANVAS_COMMAND_EVENT, handleEvent);
    }

    expect(received).toHaveLength(1);
    expect(received[0]).toMatchObject({
      anchorTextPrefix: "正在更新视频节点的内容...\n",
      frame: {
        type: "canvas.command",
        bridge_key: "bridge-a",
      },
    });
  });

  it("keeps one thought segment across skill studio status updates", async () => {
    localStorage.clear();
    apiPostMock.mockClear();
    class TestWebSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((event: MessageEvent) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;

      constructor() {
        sockets.push(this);
      }

      send() {}
      close() {}
    }
    const sockets: TestWebSocket[] = [];
    Object.defineProperty(globalThis, "WebSocket", {
      value: TestWebSocket,
      writable: true,
      configurable: true,
    });

    const hook = renderHook(() =>
      useSuperChat({
        project: "project-a",
        displayName: "Tester",
        surface: "freezone",
        freezoneCanvasId: "canvas-a",
        freezoneAgentId: "agent-2",
      }),
    );

    await waitFor(() => expect(sockets).toHaveLength(1));
    const socket = sockets[0];
    await waitFor(() => expect(socket.onmessage).toBeTypeOf("function"));
    await act(async () => {
      socket.onopen?.();
    });
    const scope = {
      kind: "project",
      id: "project-a",
      surface: "freezone",
      canvasId: "canvas-a",
      agentId: "agent-2",
    };

    await act(async () => {
      socket.onmessage?.({
        data: JSON.stringify({
          type: "chat.item", scope, turn_id: "turn-1",
          message_id: "assistant:codex-turn-1", item_id: "reason-1",
          card: { id: "reason-1", type: "agent_thought", event: {
            type: "agent.thought", turn_id: "turn-1", text: "Let me submit recipe 1.",
            status: "running", truncated: false,
          } },
        }),
      } as MessageEvent);
      socket.onmessage?.({
        data: JSON.stringify({
          type: "skill_studio.event",
          scope,
          turn_id: "turn-1",
          bridge_key: "bridge-recipe-1",
          event: {
            type: "skill_studio.status",
            status: "draft_recipe_ready",
            message: "已生成 Recipe 1 / 5",
          },
        }),
      } as MessageEvent);
      socket.onmessage?.({
        data: JSON.stringify({
          type: "chat.item.delta", scope, turn_id: "turn-1",
          message_id: "assistant:codex-turn-1", item_id: "reason-1",
          kind: "reasoning", offset: 23, text: " Let me submit recipe 2 now.",
        }),
      } as MessageEvent);
    });

    await waitFor(() => {
      const assistant = hook.result.current.messages.find((item) =>
        item.role === "assistant" && item.turnId === "turn-1");
      const thoughtParts = (assistant?.parts ?? []).filter((
        part,
      ): part is ChatMessagePart & { type: "agent_thought"; event: unknown } =>
        part.type === "agent_thought");
      expect(thoughtParts).toHaveLength(1);
      const thoughtPart = thoughtParts[0];
      expect(thoughtPart?.type).toBe("agent_thought");
      if (thoughtPart?.type !== "agent_thought") return;
      expect(thoughtPart.event).toMatchObject({
        status: "running",
        text: "Let me submit recipe 1. Let me submit recipe 2 now.",
      });
    });
  });
});

// Server card shape shared by the runtime presentation cases below.
function toolCard(payload: {
  turn_id: string; call_id: string; name: string; status?: string;
  input?: unknown; text?: string; result_json?: unknown; error?: unknown;
}): ChatMessagePart {
  return { id: payload.call_id, type: "tool_status", event: {
    id: `agent-tool-${payload.call_id}`, role: "tool", text: payload.text ?? payload.name,
    turnId: payload.turn_id, timestamp: 1,
    raw: { type: "agent.tool.updated", turn_id: payload.turn_id, call_id: payload.call_id,
      name: payload.name, status: payload.status ?? "in_progress",
      input: payload.input ?? null, text: payload.text ?? "", error: payload.error ?? null,
      result_json: payload.result_json ?? null, duration_ms: null },
  } };
}

describe("tool status parts", () => {
  it("attaches freezone thinking state to the active runtime-only assistant message", () => {
    const messages: ChatMessage[] = [
      {
        id: "assistant-turn-a",
        role: "assistant",
        text: "",
        timestamp: 1,
        turnId: "turn-a",
        parts: [
          { id: "usage", type: "agent_usage", event: { usage: { used: 10 } } },
        ],
      },
    ];

    expect(messageIdForThinkingCanvasContextActivityForTest(messages, "turn-a")).toBe("assistant-turn-a");
  });

  it("treats usage-only assistant messages as runtime activity", () => {
    const message = {
      id: "assistant-turn-a",
      role: "assistant",
      text: "",
      timestamp: 1,
      turnId: "turn-a",
      parts: [
        { id: "usage", type: "agent_usage", event: { usage: { used: 10 } } },
      ],
    } satisfies ChatMessage;

    expect(messageHasAgentRuntimeActivityForTest(message)).toBe(true);
    expect(messageHasVisibleAgentProgressActivityForTest(message)).toBe(false);
  });

  it("does not force assistant messages wide for runtime-only status parts", () => {
    expect(assistantPartsPreferWideLayoutForTest([
      { id: "usage", type: "agent_usage", event: { usage: { used: 10 } } },
      toolCard({
        turn_id: "turn-a",
        call_id: "call-1",
        name: "freezone_skill_list",
        status: "completed",
      }),
      { id: "text", type: "text", text: "你好，这是一段普通回复。" },
    ])).toBe(false);
  });

  it("keeps assistant messages wide for structured cards", () => {
    expect(assistantPartsPreferWideLayoutForTest([
      { id: "text", type: "text", text: "请确认下面的操作。" },
      { id: "approval", type: "canvas_approval", event: { id: "approval-a" } },
    ])).toBe(true);
  });



  it("merges adjacent agent thought parts into one runtime item", () => {
    const merged = mergeAdjacentAgentThoughtPartsForTest([
      {
        id: "thought-1",
        type: "agent_thought",
        seq: 1,
        event: { text: "先理解用户需求。", status: "completed" },
      },
      {
        id: "thought-2",
        type: "agent_thought",
        seq: 2,
        event: { text: "再检查画布状态。", status: "running" },
      },
      toolCard({
        turn_id: "turn-a",
        call_id: "call-1",
        name: "freezone_run_node_action",
        status: "completed",
      }),
      {
        id: "thought-3",
        type: "agent_thought",
        seq: 4,
        event: { text: "最后组织回复。", status: "completed" },
      },
    ]);

    expect(merged).toHaveLength(3);
    expect(merged[0]).toMatchObject({
      id: "thought-1+thought-2",
      type: "agent_thought",
      seq: 1,
      event: {
        text: "先理解用户需求。\n\n再检查画布状态。",
        status: "running",
      },
    });
    expect(merged[2]).toMatchObject({ id: "thought-3" });
  });

  it("merges adjacent tool status parts with the same display into one runtime item", () => {
    const merged = mergeAdjacentToolStatusPartsForTest([
      toolCard({
        turn_id: "turn-a",
        call_id: "call-1",
        name: "freezone_get_saved_recipe",
        status: "completed",
      }),
      toolCard({
        turn_id: "turn-a",
        call_id: "call-2",
        name: "freezone_get_saved_recipe",
        status: "completed",
      }),
      toolCard({
        turn_id: "turn-a",
        call_id: "call-3",
        name: "freezone_list_agent_catalog",
        status: "completed",
      }),
    ]);

    expect(merged).toHaveLength(2);
    expect(merged[0]).toMatchObject({
      id: "call-1+call-2",
      type: "tool_status",
      repeatCount: 2,
    });
    expect(merged[1]).toMatchObject({
      id: "call-3",
    });
    expect("repeatCount" in (merged[1] ?? {})).toBe(false);
  });

  it("uses friendly labels for Skill Studio catalog draft tools", () => {
    const part = toolCard({
      turn_id: "turn-a",
      call_id: "call-1",
      name: "freezone_put_agent_catalog_draft_outline",
      status: "completed",
    });

    expect(genericToolTitleForTest((part as { event: ChatMessage }).event)).toBe("整理 Skill 方案");
  });

  it("uses a lightweight retry label for failed Skill Studio outline status", () => {
    const part = toolCard({
      turn_id: "turn-a",
      call_id: "call-1",
      name: "freezone_put_agent_catalog_draft_outline",
      status: "failed",
    });
    const toolMessage = (part as { event: ChatMessage }).event;

    expect(toolStatusRuntimeTextForTest({
      t: zhT,
      status: "failed",
      title: genericToolTitleForTest(toolMessage),
      toolMessage,
    })).toBe("待重新整理 Skill 方案");
  });

  it("shows a model choice instead of a generated draft when preflight needs a decision", () => {
    const toolMessage = (toolCard({
      turn_id: "turn-a",
      call_id: "call-model-choice",
      name: "freezone_prepare_workflow_plan_draft",
      status: "completed",
      result_json: { ok: true, status: "video_model_clarification_required", draft_created: false },
    }) as { event: ChatMessage }).event;

    expect(toolStatusRuntimeTextForTest({
      t: zhT,
      status: "done",
      title: genericToolTitleForTest(toolMessage),
      toolMessage,
    })).toBe("等待选择生成参数");
  });

  it("uses friendly labels for Workflow Skill draft tool status", () => {
    const prepareCompleted = (toolCard({
      turn_id: "turn-a",
      call_id: "call-prepare",
      name: "freezone_prepare_workflow_draft",
      status: "completed",
    }) as { event: ChatMessage }).event;
    const prepareFailed = (toolCard({
      turn_id: "turn-a",
      call_id: "call-prepare-failed",
      name: "freezone_prepare_workflow_draft",
      status: "failed",
    }) as { event: ChatMessage }).event;
    const confirmCompleted = (toolCard({
      turn_id: "turn-a",
      call_id: "call-confirm",
      name: "freezone_confirm_workflow_draft",
      status: "completed",
    }) as { event: ChatMessage }).event;

    expect(toolStatusRuntimeTextForTest({
      t: zhT,
      status: "done",
      title: genericToolTitleForTest(prepareCompleted),
      toolMessage: prepareCompleted,
    })).toBe("已生成工作流草稿");
    expect(toolStatusRuntimeTextForTest({
      t: zhT,
      status: "failed",
      title: genericToolTitleForTest(prepareFailed),
      toolMessage: prepareFailed,
    })).toBe("待重新生成工作流草稿");
    expect(toolStatusRuntimeTextForTest({
      t: zhT,
      status: "done",
      title: genericToolTitleForTest(confirmCompleted),
      toolMessage: confirmCompleted,
    })).toBe("已提交到画布");
  });

  it.each(TOOL_NAME_PREFIXES)("keeps the retry labels for failed $runtime outline and workflow draft tools", ({ prefix }) => {
    const failed = (name: string) => (toolCard({
      turn_id: "turn-a",
      call_id: `call-${name}`,
      name: `${prefix}${name}`,
      status: "failed",
      error: "rejected",
    }) as { event: ChatMessage }).event;
    const outline = failed("freezone_put_agent_catalog_draft_outline");
    const prepare = failed("freezone_prepare_workflow_draft");

    expect(toolStatusRuntimeTextForTest({
      t: zhT,
      status: "failed",
      title: genericToolTitleForTest(outline),
      toolMessage: outline,
    })).toBe("待重新整理 Skill 方案");
    expect(toolStatusRuntimeTextForTest({
      t: zhT,
      status: "failed",
      title: genericToolTitleForTest(prepare),
      toolMessage: prepare,
    })).toBe("待重新生成工作流草稿");
  });

  it.each(TOOL_NAME_PREFIXES)("titles $runtime tools without a friendly label from the bare tool name", ({ prefix }) => {
    const title = (name: string) => genericToolTitleForTest((toolCard({
      turn_id: "turn-a",
      call_id: `call-${name}`,
      name: `${prefix}${name}`,
      status: "completed",
    }) as { event: ChatMessage }).event);

    expect(title("freezone_run_workflow")).toBe("Run Workflow");
    expect(title("dramaclaw_patch_interactive_story")).toBe("Dramaclaw Patch Interactive Story");
  });

  it("renders workflow parameter handoff as waiting instead of failed", () => {
    const waiting = (toolCard({
      turn_id: "turn-a",
      call_id: "call-waiting",
      name: "freezone_prepare_workflow_draft",
      status: "failed",
      input: { operation_id: "operation-a" },
      result_json: {
        ok: false,
        status: "clarification_required",
        code: "generation_parameters_required",
      },
    }) as { event: ChatMessage }).event;

    expect(toolStatusRuntimeTextForTest({
      t: zhT,
      status: "failed",
      title: genericToolTitleForTest(waiting),
      toolMessage: waiting,
    })).toBe("等待选择生成参数");
  });

  it("renders canvas confirmation as waiting for user confirmation", () => {
    const card = (toolCard({
      turn_id: "turn-a",
      call_id: "call-confirmation",
      name: "freezone_emit_canvas_command",
      status: "completed",
      result_json: {
        ok: true,
        status: "confirmation_required",
        code: "canvas_confirmation_required",
        applied: false,
      },
    }) as { event: ChatMessage }).event;

    expect(toolStatusRuntimeTextForTest({
      t: zhT,
      status: "done",
      title: genericToolTitleForTest(card),
      toolMessage: card,
    })).toBe("等待你确认");
  });

  it("translates confirmation_required in the English interface", () => {
    const card = (toolCard({
      turn_id: "turn-a",
      call_id: "call-confirmation",
      name: "freezone_emit_canvas_command",
      status: "completed",
      result_json: {
        ok: true,
        status: "confirmation_required",
        code: "canvas_confirmation_required",
        applied: false,
      },
    }) as { event: ChatMessage }).event;

    expect(toolStatusRuntimeTextForTest({
      t: enT,
      status: "done",
      title: genericToolTitleForTest(card),
      toolMessage: card,
    })).toBe("Waiting for your confirmation");
  });

  it.each([
    ["clarification_required", "Waiting for generation parameters"],
    ["clarification_frontend_timeout", "Waiting for an answer is paused"],
  ])("translates %s in the English interface", (businessStatus, expected) => {
    const toolMessage = (toolCard({
      turn_id: "turn-a",
      call_id: "call-clarification",
      name: "freezone_prepare_workflow_draft",
      status: "failed",
      result_json: { ok: false, status: businessStatus },
    }) as { event: ChatMessage }).event;

    expect(toolStatusRuntimeTextForTest({
      t: enT,
      status: "failed",
      title: genericToolTitleForTest(toolMessage),
      toolMessage,
    })).toBe(expected);
  });

  it("hides a superseded parameter handoff after the same draft operation succeeds", () => {
    const waiting = {
      ...toolCard({
        turn_id: "turn-a",
        call_id: "call-waiting",
        name: "freezone_prepare_workflow_draft",
        status: "failed",
        input: { operation_id: "operation-a" },
        result_json: {
          ok: false,
          status: "clarification_required",
          code: "generation_parameters_required",
        },
      }),
      seq: 1,
    };
    const ready = {
      ...toolCard({
        turn_id: "turn-a",
        call_id: "call-ready",
        name: "freezone_prepare_workflow_draft",
        status: "completed",
        input: { operation_id: "operation-a" },
        result_json: { ok: true, status: "workflow_draft_ready", draft_id: "draft-a" },
      }),
      seq: 2,
    };

    const visible = agentRuntimeDisplayPartsForTest([waiting, ready], { streaming: false });

    expect(visible.map((part) => part.id)).toEqual(["call-ready"]);
  });

  it("hides settled tool cards in history and keeps running cards distinct while streaming", () => {
    const runningTool = {
      ...toolCard({
        turn_id: "turn-a",
        call_id: "call-running",
        name: "freezone_put_agent_catalog_recipe",
        status: "in_progress",
      }),
      seq: 1,
    };
    const completedTool = {
      ...toolCard({
        turn_id: "turn-a",
        call_id: "call-completed",
        name: "freezone_put_agent_catalog_recipe",
        status: "completed",
      }),
      seq: 2,
    };
    const failedTool = {
      ...toolCard({
        turn_id: "turn-a",
        call_id: "call-failed",
        name: "freezone_put_agent_catalog_recipe",
        status: "failed",
        error: "提交失败",
      }),
      seq: 3,
    };
    const thought: ChatMessagePart = {
      id: "thought-a",
      type: "agent_thought",
      seq: 4,
      event: { text: "继续整理草稿。", status: "running" },
    };

    const historical = agentRuntimeDisplayPartsForTest(
      [runningTool, completedTool, failedTool, thought],
      { streaming: false },
    );
    const streaming = agentRuntimeDisplayPartsForTest(
      [runningTool, completedTool, failedTool, thought],
      { streaming: true },
    );

    expect(historical.map((part) => part.id)).toEqual(["call-failed", "thought-a"]);
    expect(streaming.map((part) => part.id)).toEqual([
      "call-running",
      "call-completed",
      "call-failed",
      "thought-a",
    ]);
  });

  it("keeps settled Skill Studio catalog tool status visible after the response completes", () => {
    const regularCompletedTool = {
      ...toolCard({
        turn_id: "turn-a",
        call_id: "call-regular",
        name: "read_file",
        status: "completed",
      }),
      seq: 1,
    };
    const catalogCompletedTool = {
      ...toolCard({
        turn_id: "turn-a",
        call_id: "call-catalog",
        name: "freezone_list_agent_catalog",
        status: "completed",
      }),
      seq: 2,
    };
    const outlineCompletedTool = {
      ...toolCard({
        turn_id: "turn-a",
        call_id: "call-outline",
        name: "freezone_put_agent_catalog_draft_outline",
        status: "completed",
      }),
      seq: 3,
    };

    expect(agentRuntimeDisplayPartsForTest(
      [regularCompletedTool, catalogCompletedTool, outlineCompletedTool],
      { streaming: false },
    ).map((part) => part.id)).toEqual([
      "call-catalog",
      "call-outline",
    ]);
  });

  it("keeps settled Workflow Skill tool status visible after the response completes", () => {
    const nativeSkillTool = {
      ...toolCard({
        turn_id: "turn-a",
        call_id: "call-native-skill",
        name: "skill",
        status: "completed",
      }),
      seq: 1,
    };
    const workflowSkillTool = {
      ...toolCard({
        turn_id: "turn-a",
        call_id: "call-skill",
        name: "freezone_get_workflow_skill",
        status: "completed",
      }),
      seq: 2,
    };
    const prepareWorkflowTool = {
      ...toolCard({
        turn_id: "turn-a",
        call_id: "call-prepare",
        name: "freezone_prepare_workflow_draft",
        status: "completed",
      }),
      seq: 3,
    };
    const confirmWorkflowTool = {
      ...toolCard({
        turn_id: "turn-a",
        call_id: "call-confirm",
        name: "freezone_confirm_workflow_draft",
        status: "completed",
      }),
      seq: 4,
    };

    expect(agentRuntimeDisplayPartsForTest(
      [nativeSkillTool, workflowSkillTool, prepareWorkflowTool, confirmWorkflowTool],
      { streaming: false },
    ).map((part) => part.id)).toEqual([
      "call-native-skill",
      "call-skill",
      "call-prepare",
      "call-confirm",
    ]);
  });

  it("shows the delivered plan draft and hides a duplicate failure for the same operation", () => {
    const failedDuplicate = {
      ...toolCard({
        turn_id: "turn-a",
        call_id: "call-failed",
        name: "dramaclaw.freezone_prepare_workflow_plan_draft",
        status: "failed",
        input: { operation_id: "operation-a" },
        error: "aggregate workflow planning text exceeds 4000 characters",
      }),
      seq: 1,
    };
    const deliveredDraft = {
      ...toolCard({
        turn_id: "turn-a",
        call_id: "call-completed",
        name: "dramaclaw.freezone_prepare_workflow_plan_draft",
        status: "completed",
        input: { operation_id: "operation-a" },
        result_json: { ok: true, status: "workflow_draft_ready", draft_id: "draft-a" },
      }),
      seq: 2,
    };

    expect(agentRuntimeDisplayPartsForTest(
      [failedDuplicate, deliveredDraft],
      { streaming: false },
    ).map((part) => part.id)).toEqual([
      "call-completed",
    ]);
  });

  it("hides settled tool status once a Skill Studio surface is present", () => {
    const skillStudioPart: ChatMessagePart = {
      id: "skill-studio-draft",
      type: "skill_studio",
      event: {
        type: "skill_studio.draft",
        skill_studio_session_id: "studio-1",
      },
    };
    const completedTool = toolCard({
      turn_id: "turn-a",
      call_id: "call-completed",
      name: "freezone_put_agent_catalog_recipe",
      status: "completed",
    });

    const hideWithoutSkillStudio = assistantRuntimeShouldHideSettledToolStatusForTest([completedTool]);
    const hideWithSkillStudio = assistantRuntimeShouldHideSettledToolStatusForTest([completedTool, skillStudioPart]);

    expect(hideWithoutSkillStudio).toBe(false);
    expect(hideWithSkillStudio).toBe(true);
    expect(agentRuntimeDisplayPartsForTest([completedTool], {
      streaming: true,
      hideSettledToolStatus: hideWithSkillStudio,
    })).toEqual([]);
  });

  it("keeps runtime activity live while only Skill Studio progress status is present", () => {
    const statusPart: ChatMessagePart = {
      id: "skill-studio-status",
      type: "skill_studio",
      event: {
        type: "skill_studio.status",
        status: "routing",
        message: "正在整理 Skill 方向...",
      },
    };
    const thought: ChatMessagePart & { type: "agent_thought"; event: unknown } = {
      id: "thought-a",
      type: "agent_thought",
      event: { text: "I need to read the canvas details.", status: "running" },
    };
    const hideSettledToolStatus = assistantRuntimeShouldHideSettledToolStatusForTest([statusPart, thought]);

    expect(hideSettledToolStatus).toBe(false);
    expect(agentThoughtRuntimePresentationForTest(thought, { streaming: true })).toMatchObject({
      label: "思考中",
      initiallyExpanded: true,
    });
  });

  it("hides Skill Studio progress status once a draft surface is present in ordered parts", () => {
    const assistant: ChatMessage = {
      id: "assistant-1",
      role: "assistant",
      text: "好的，我重新提交这份草稿，你可以在预览后确认保存或继续修改。",
      timestamp: Date.now(),
      parts: [
        {
          id: "text-1",
          type: "text",
          text: "好的，我重新提交这份草稿，你可以在预览后确认保存或继续修改。",
          seq: 1,
        },
        {
          id: "skill-status-1",
          type: "skill_studio",
          seq: 2,
          event: {
            type: "skill_studio.status",
            status: "draft_recipe_ready",
            message: "已生成 Recipe 1 / 5",
          },
        },
        {
          id: "skill-draft-1",
          type: "skill_studio",
          seq: 3,
          event: {
            type: "skill_studio.draft",
            skill_studio_session_id: "studio-1",
            submitted: true,
            cancelled: true,
          },
        },
      ],
    };

    expect(visibleAssistantOrderedPartsForMessageForTest(assistant).map((part) => part.id)).toEqual([
      "text-1",
      "skill-draft-1",
    ]);
  });

  it("resolves reused Skill Studio recipes from allowed ids without duplicating draft recipes", () => {
    const referenced = skillStudioReferencedRecipesForTest(
      {
        allowed_recipe_ids: [
          "drama-character-turnaround",
          "video-storyboard-grid",
          "new-recipe",
          "missing-recipe",
        ],
      },
      [{ id: "new-recipe", name: "新建 Recipe" }],
      [
        {
          id: "drama-character-turnaround",
          name: "角色多角度立绘",
          description: "角色设定与转面图",
          output_kind: "image",
          action_keys: ["character-turnaround"],
          system_prompt: "生成角色多角度模板",
          must_have_items: ["正面", "侧面"],
          planning_prompt: "整理角色外观",
          result_summary: "角色模板",
          requires_source_media: true,
          force_enhancement: true,
          skip_detail_check: true,
        },
        {
          id: "video-storyboard-grid",
          name: "多宫格分镜图",
          result_summary: "分镜草图",
          output_kind: "image",
        },
      ],
    );

    expect(referenced).toEqual([
      {
        id: "drama-character-turnaround",
        name: "角色多角度立绘",
        outputKind: "image",
        actionKeys: ["character-turnaround"],
        systemPrompt: "生成角色多角度模板",
        mustHaveItems: ["正面", "侧面"],
        planningPrompt: "整理角色外观",
        resultSummary: "角色模板",
        requiresSourceMedia: true,
        enabled: true,
        forceEnhancement: true,
        skipDetailCheck: true,
        missing: false,
      },
      {
        id: "video-storyboard-grid",
        name: "多宫格分镜图",
        outputKind: "image",
        actionKeys: [],
        systemPrompt: "",
        mustHaveItems: [],
        planningPrompt: "",
        resultSummary: "分镜草图",
        requiresSourceMedia: false,
        enabled: true,
        forceEnhancement: false,
        skipDetailCheck: false,
        missing: false,
      },
      {
        id: "missing-recipe",
        name: "",
        outputKind: "",
        actionKeys: [],
        systemPrompt: "",
        mustHaveItems: [],
        planningPrompt: "",
        resultSummary: "",
        requiresSourceMedia: false,
        enabled: true,
        forceEnhancement: false,
        skipDetailCheck: false,
        missing: true,
      },
    ]);
  });

  it("collapses running thought parts when they are shown from history", () => {
    const thought: ChatMessagePart & { type: "agent_thought"; event: unknown } = {
      id: "thought-a",
      type: "agent_thought",
      event: { text: "继续整理草稿。", status: "running" },
    };

    expect(agentThoughtRuntimePresentationForTest(thought, { streaming: false })).toMatchObject({
      label: "思考过程",
      initiallyExpanded: false,
    });
    expect(agentThoughtRuntimePresentationForTest(thought, { streaming: true })).toMatchObject({
      label: "思考中",
      initiallyExpanded: true,
    });
  });


});

describe("canvas context bridge results", () => {
  it("preserves canvas_context_status in the websocket frame", () => {
    const frame = canvasContextToolResultFrameForTest({
      type: "canvas.context.result",
      turn_id: "turn-a",
      bridge_key: "bridge-a",
      project_id: "project-a",
      canvas_id: "canvas-a",
      tool_call_status: "completed",
      canvas_context_status: "resolved",
      ok: true,
      responses: [],
      errors: [],
      message: "ok",
    });

    expect(frame).toMatchObject({
      type: "canvas.context.result",
      canvas_context_status: "resolved",
    });
  });
});

describe("sanitizeMessagesForCache", () => {
  it("strips attachment inline content but keeps metadata and raw", () => {
    const original: ChatMessage = {
      id: "m1",
      role: "user",
      text: "见图",
      timestamp: 1,
      raw: { keep: "me" },
      attachments: [
        {
          fileName: "a.png",
          mimeType: "image/png",
          fileSize: 1234,
          url: "https://example/a.png",
          path: "/a.png",
          content: "data:image/png;base64,AAAA",
        },
      ],
    };

    const [sanitized] = sanitizeMessagesForCache([original]);

    expect(sanitized.attachments?.[0].content).toBeUndefined();
    expect(sanitized.attachments?.[0].fileName).toBe("a.png");
    expect(sanitized.attachments?.[0].url).toBe("https://example/a.png");
    expect(sanitized.raw).toEqual({ keep: "me" });
    // The original message must not be mutated.
    expect(original.attachments?.[0].content).toBe("data:image/png;base64,AAAA");
  });

  it("leaves messages without attachments or raw untouched", () => {
    const original: ChatMessage = { id: "m1", role: "user", text: "hi", timestamp: 1 };
    expect(sanitizeMessagesForCache([original])[0]).toBe(original);
  });

  it("keeps agent runtime details in the recovery cache for history replay", () => {
    const original: ChatMessage = {
      id: "assistant-turn-a",
      role: "assistant",
      text: "完成",
      timestamp: 1,
      parts: [
        { id: "plan", type: "agent_plan", event: { entries: [] } },
        { id: "thought", type: "agent_thought", event: { text: "private reasoning" } },
        { id: "usage", type: "agent_usage", event: { usage: { used: 10 } } },
        {
          id: "tool",
          type: "tool_status",
          event: { raw: { output: { large: "payload" } } },
        },
      ],
    };

    const [sanitized] = sanitizeMessagesForCache([original]);

    expect(sanitized.parts?.map((part) => part.type)).toEqual([
      "agent_plan",
      "agent_thought",
      "agent_usage",
      "tool_status",
    ]);
  });

  it("drops raw ACP tool payloads from the recovery cache", () => {
    const original: ChatMessage = {
      id: "agent-tool-call-1",
      role: "tool",
      text: "读取完成",
      timestamp: 1,
      raw: { output: { large: "payload" } },
    };

    const [sanitized] = sanitizeMessagesForCache([original]);

    expect(sanitized.raw).toBeUndefined();
    expect(sanitized.text).toBe("读取完成");
  });

  it("de-nests raw so it can't grow across load→save cycles", () => {
    // After one round-trip, normalizeMessage stores the prior normalized
    // message under raw — which itself carries a raw field. Caching must drop
    // that inner raw so depth never exceeds 1.
    const serverPayload = { content: "<ui-spec>{}</ui-spec>" };
    const roundTripped: ChatMessage = {
      id: "m1",
      role: "assistant",
      text: "hi",
      timestamp: 1,
      raw: { id: "m1", role: "assistant", text: "hi", raw: serverPayload },
    };

    const [sanitized] = sanitizeMessagesForCache([roundTripped]);
    const raw = sanitized.raw as Record<string, unknown>;

    expect("raw" in raw).toBe(false);
    expect(raw.text).toBe("hi");
    // Re-sanitizing stays flat (stable fixpoint, no unbounded growth).
    const reSanitized = sanitizeMessagesForCache([
      { ...sanitized, raw: { ...raw, raw: serverPayload } },
    ]);
    expect("raw" in (reSanitized[0].raw as Record<string, unknown>)).toBe(false);
  });
});

describe("pruneOldMessageCaches", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it("removes expired, legacy, and malformed caches but keeps fresh ones", () => {
    const now = 10 * DAY_MS;
    localStorage.setItem(
      `${MESSAGE_CACHE_PREFIX}fresh`,
      JSON.stringify({ updatedAt: now - DAY_MS, messages: [] }),
    );
    localStorage.setItem(
      `${MESSAGE_CACHE_PREFIX}stale`,
      JSON.stringify({ updatedAt: now - 8 * DAY_MS, messages: [] }),
    );
    // Legacy bare-array format has no updatedAt → reclaimed.
    localStorage.setItem(`${MESSAGE_CACHE_PREFIX}legacy`, JSON.stringify([{ id: "x" }]));
    localStorage.setItem(`${MESSAGE_CACHE_PREFIX}broken`, "{not json");
    localStorage.setItem("unrelated:key", "keep-me");

    pruneOldMessageCaches(now);

    expect(localStorage.getItem(`${MESSAGE_CACHE_PREFIX}fresh`)).not.toBeNull();
    expect(localStorage.getItem(`${MESSAGE_CACHE_PREFIX}stale`)).toBeNull();
    expect(localStorage.getItem(`${MESSAGE_CACHE_PREFIX}legacy`)).toBeNull();
    expect(localStorage.getItem(`${MESSAGE_CACHE_PREFIX}broken`)).toBeNull();
    expect(localStorage.getItem("unrelated:key")).toBe("keep-me");
  });

  it("reclaims caches with a future timestamp (clock skew / corruption)", () => {
    const now = 10 * DAY_MS;
    localStorage.setItem(
      `${MESSAGE_CACHE_PREFIX}future`,
      JSON.stringify({ updatedAt: now + DAY_MS, messages: [] }),
    );
    pruneOldMessageCaches(now);
    expect(localStorage.getItem(`${MESSAGE_CACHE_PREFIX}future`)).toBeNull();
  });
});

describe("interactive ad clarification translations", () => {
  it.each(SUPPORTED)("localizes only server fallback questions in %s", async (language) => {
    const { readFileSync } = await import("node:fs");
    const { createInstance } = await import("i18next");
    const translation = JSON.parse(readFileSync(`public/locales/${language}/translation.json`, "utf8"));
    const i18n = createInstance();
    await i18n.init({ lng: language, resources: { [language]: { translation } } });
    const question = {
      id: "ad_direction", title: "Custom question",
      options: [{ id: "describe", label: "A" }, { id: "recommend", label: "B" }],
    };
    const [fallback, custom] = clarificationQuestionsWithLiveModelCatalogsForTest(
      [{ ...question, copy_template: "interactive_ad_direction" }, question], [], [], {}, i18n.t,
    );
    const copy = translation.freezone.chat.clarification.adDirection;
    expect(fallback.title).toBe(copy.question);
    expect(fallback.options?.map(option => option.label)).toEqual([copy.describe, copy.recommend]);
    expect(custom).toEqual(question);
  });
});

describe("story approval continuity translations", () => {
  it.each(SUPPORTED)("renders continuity labels from the %s locale", async (language) => {
    const { readFileSync } = await import("node:fs");
    const { createInstance } = await import("i18next");
    const { I18nextProvider } = await import("react-i18next");
    const translations = JSON.parse(readFileSync(`public/locales/${language}/translation.json`, "utf8"));
    const i18n = createInstance();
    await i18n.init({ lng: language, fallbackLng: false,
      resources: { [language]: { translation: translations } },
      interpolation: { escapeValue: false }, react: { useSuspense: false },
    });
    const previous = useCanvasStore.getState();
    const nodes = (["independent", "auto"] as const).map((continuityMode) => ({
      id: `story-${continuityMode}`, type: "videoNode" as const, position: { x: 0, y: 0 },
      data: { storySegmentId: continuityMode, storyRole: "scene", continuityMode,
        displayName: `Clip ${continuityMode}`, prompt: "Story video", model: "video-model", durationSec: 5 },
    }));
    useCanvasStore.setState({ nodes, edges: [] });
    const approval = { id: "continuity", key: "continuity", messageId: "assistant", receivedAt: 1,
      commandCount: 1, plans: [], envelopes: [{ schema_version: "canvas_chat_commands.v1" as const,
        commands: [{ type: "run_workflow" as const, scope: "canvas" as const }] }],
    };
    const view = render(createElement(I18nextProvider, { i18n },
      createElement(CanvasCommandApprovalCardForTest, { approval, onApply: vi.fn(), onCancel: vi.fn() }),
    ));
    try {
      for (const mode of ["independent", "auto"] as const) {
        expect(view.getByText(translations.canvas.story.continuity[mode])).toBeTruthy();
      }
      expect(view.container.textContent).not.toContain("freezone.story.continuity.");
      expect(view.container.textContent).not.toContain("canvas.story.continuity.");
    } finally {
      view.unmount();
      useCanvasStore.setState({ nodes: previous.nodes, edges: previous.edges });
    }
  });
});

describe("older chat history pages", () => {
  const scope = { kind: "project", id: "history-pages", surface: "director", canvasId: null } as const;
  const cacheKey = `${MESSAGE_CACHE_PREFIX}${scopeSessionKeyForTest(scope)}`;
  const turn = (number: number) => ["user", "assistant"].map((role, index) => ({
    id: `turn-${number}-${role}`,
    role,
    content: `Turn ${number} ${role}`,
    turn_id: `turn-${number}`,
    created_at: new Date(Date.UTC(2026, 0, 1, 0, 0, number * 2 + index)).toISOString(),
    parts: [],
  }));
  const allIds = [
    "turn-1-user", "turn-1-assistant", "turn-2-user", "turn-2-assistant",
    "turn-3-user", "turn-3-assistant", "turn-4-user", "turn-4-assistant",
  ];
  const sockets: TestSocket[] = [];
  const sent: unknown[] = [];
  class TestSocket {
    static OPEN = 1;
    readyState = 1;
    onopen: (() => void) | null = null;
    onmessage: ((event: MessageEvent) => void) | null = null;
    onerror = null;
    onclose: ((event: CloseEvent) => void) | null = null;
    constructor() { sockets.push(this); }
    send(frame: string) { sent.push(JSON.parse(frame)); }
    close() {}
  }
  const frame = async (payload: Record<string, unknown>) => {
    await act(async () => {
      sockets[0].onmessage?.({ data: JSON.stringify(payload) } as MessageEvent);
    });
  };
  const snapshot = (history = turn(3), before: string | null = "c3", hasMore = true) =>
    frame({ type: "scope.changed", scope, history, before, has_more: hasMore, busy: false });
  const page = (history = [...turn(1), ...turn(2)], before: string | null = "c1", hasMore = true) =>
    frame({ type: "history.page", scope, history, before, has_more: hasMore });
  const setup = async () => {
    const hook = renderHook(({ project }) => useSuperChat({ project, displayName: "Tester" }), {
      initialProps: { project: "history-pages" },
    });
    await waitFor(() => expect(sockets).toHaveLength(1));
    await act(async () => { sockets[0].onopen?.(); });
    await snapshot();
    sent.length = 0;
    return hook;
  };
  const loadFirstPage = async (hook: Awaited<ReturnType<typeof setup>>) => {
    expect(hook.result.current.hasOlderHistory).toBe(true);
    act(() => { hook.result.current.loadOlderHistory(); });
    await page();
    expect(hook.result.current.messages.map(message => message.id)).toEqual(allIds.slice(0, 6));
    sent.length = 0;
  };

  beforeEach(() => {
    localStorage.clear();
    sockets.length = 0;
    sent.length = 0;
    vi.stubGlobal("WebSocket", TestSocket);
  });
  afterEach(() => { vi.unstubAllGlobals(); });

  it("keeps existing replies and only adds new rows until an authoritative snapshot arrives", async () => {
    const hook = await setup();
    try {
      const [knownUser] = turn(3);
      const [newUser, errorRow] = turn(4);
      await frame({
        type: "scope.changed", scope, history_unavailable: true, before: null, has_more: false,
        busy: true, turn_id: "turn-4",
        history: [{ ...knownUser, content: "Duplicate row" }, newUser, { ...errorRow, chat_error: true }],
      });
      expect(hook.result.current.messages.map(message => [message.id, message.text])).toEqual([
        ["turn-3-user", "Turn 3 user"], ["turn-3-assistant", "Turn 3 assistant"],
        ["turn-4-user", "Turn 4 user"], ["turn-4-assistant", "Turn 4 assistant"],
      ]);
      expect(JSON.parse(localStorage.getItem(cacheKey)!).messages).toContainEqual(
        expect.objectContaining({ id: "turn-3-assistant", text: "Turn 3 assistant" }),
      );
      expect(hook.result.current.hasOlderHistory).toBe(true);
      expect(hook.result.current.busy).toBe(true);
      expect(hook.result.current.activeTurnId).toBe("turn-4");
      expect(hook.result.current.error).toBe(i18next.t("chatSnapshot.historyUnavailable"));

      await snapshot(turn(4).map(message => ({ ...message, content: `Recovered ${message.id}` })), null, false);
      expect(hook.result.current.messages.map(message => message.text)).toEqual([
        "Recovered turn-4-user", "Recovered turn-4-assistant",
      ]);
      expect(hook.result.current.busy).toBe(false);
      expect(hook.result.current.activeTurnId).toBeNull();
      expect(hook.result.current.error).toBeNull();
    } finally { hook.unmount(); }
  });

  const clarification = (key: string) => ({
    type: "assistant.clarification.request", bridge_key: key, clarification_id: key,
    questions: [{ id: "q1", question: "Which style?" }],
  });
  it.each(["older stand-in", "older real reply", "replacement snapshot", "partial snapshot"])(
    "reconciles split-turn cards on arrival of %s", async (arrival) => {
      const hook = await setup();
      try {
        const [user, assistant] = turn(2);
        const real = { ...assistant, ui_events: [{ ...clarification("k"), submitted: false }] };
        const standIn = { ...assistant, id: "ui-events:turn-2", content: "",
          ui_events: [{ ...clarification("k"), submitted: true }, clarification("extra")] };
        const realFirst = arrival === "older stand-in";
        await snapshot(realFirst ? [real] : [user, standIn]);
        if (!realFirst) {
          expect(hook.result.current.messages.find(m => m.id === standIn.id)?.uiEvents)
            .toEqual(standIn.ui_events);
        }
        if (arrival.startsWith("older")) {
          act(() => hook.result.current.loadOlderHistory());
          await page(realFirst ? [user, standIn] : [real]);
        } else {
          await frame({ type: "scope.changed", scope, history: [real],
            history_unavailable: arrival === "partial snapshot" });
        }
        const messages = hook.result.current.messages;
        expect(messages.map(m => m.id)).not.toContain(standIn.id);
        expect(messages.filter(m => m.uiEvents?.length)).toMatchObject([
          { id: real.id, uiEvents: [...real.ui_events, clarification("extra")] },
        ]);
      } finally { hook.unmount(); }
    },
  );

  const partialCards = (turnId: string, keys: string[]) => frame({
    type: "scope.changed", scope, history_unavailable: true, busy: true, turn_id: turnId,
    history: [
      { id: 57, role: "user", turn_id: turnId, content: "Local prompt" },
      { id: `ui-events:${turnId}`, role: "assistant", turn_id: turnId, content: "",
        ui_events: keys.map(clarification) },
    ],
  });
  const liveReply = (turnId: string) => frame({
    type: "chat.item", scope, turn_id: turnId, message_id: "assistant:live",
    item_id: "msg-live", card: { id: "msg-live", type: "text", text: "Reply" },
  });

  it("recovers a missed card on an actionable assistant row and keeps one card after live text", async () => {
    const hook = await setup();
    try {
      act(() => { expect(hook.result.current.send("Local prompt")).toBe(true); });
      const turnId = hook.result.current.activeTurnId!;
      const rows = () => hook.result.current.messages.filter(m => m.turnId === turnId);
      await partialCards(turnId, ["ka"]);
      expect(rows().filter(m => m.role === "user").map(m => m.id)).toEqual([`user-${turnId}`]);
      expect(rows().filter(m => m.role === "assistant")).toMatchObject([
        { id: `ui-events:${turnId}`, uiEvents: [clarification("ka")] },
      ]);
      act(() => hook.result.current.updateUiEvent(turnId, () => true,
        event => ({ ...event as object, submitted: true })));
      const cards = () => rows().flatMap(m => m.uiEvents ?? []);
      expect(cards()).toMatchObject([{ bridge_key: "ka", submitted: true }]);
      await liveReply(turnId);
      expect(rows()).toContainEqual(expect.objectContaining({ text: "Reply" }));
      await partialCards(turnId, ["ka"]);
      expect(rows().filter(m => m.role === "assistant")).toMatchObject([
        { id: "assistant:live", text: "Reply", uiEvents: [{ bridge_key: "ka", submitted: true }] },
      ]);
      expect(cards()).toHaveLength(1);
    } finally { hook.unmount(); }
  });

  it("merges partial cards onto the assistant with the matching id when a turn has two replies", async () => {
    const hook = await setup();
    try {
      const [user, first] = turn(3);
      const second = { ...first, id: "second-reply", content: "Second reply" };
      await snapshot([user, first, second]);
      await frame({
        type: "scope.changed", scope, history_unavailable: true, busy: false,
        history: [{ ...second, ui_events: [clarification("kb")] }],
      });
      const carriers = hook.result.current.messages.filter(m => m.uiEvents?.length);
      expect(carriers).toMatchObject([{ id: second.id, uiEvents: [clarification("kb")] }]);
    } finally { hook.unmount(); }
  });

  it("keeps submitted live cards, their order and array identity on a repeated partial subset", async () => {
    const hook = await setup();
    try {
      act(() => { expect(hook.result.current.send("Local prompt")).toBe(true); });
      const turnId = hook.result.current.activeTurnId!;
      await liveReply(turnId);
      for (const key of ["ka", "kb"]) {
        await frame({ type: "assistant.clarification.event", scope, turn_id: turnId,
          bridge_key: key, event: clarification(key) });
      }
      act(() => hook.result.current.updateUiEvent(turnId, () => true,
        event => ({ ...event as object, submitted: true })));
      const displayed = hook.result.current.messages;
      const assistant = () => hook.result.current.messages.find(m => m.turnId === turnId && m.role === "assistant")!;
      const existing = assistant().uiEvents;
      await partialCards(turnId, ["kb"]);
      expect(assistant().uiEvents).toMatchObject([
        { bridge_key: "ka", submitted: true }, { bridge_key: "kb", submitted: true },
      ]);
      expect(assistant().uiEvents).toBe(existing);
      expect(hook.result.current.messages).toBe(displayed);
      await partialCards(turnId, ["kb", "kc"]);
      expect(hook.result.current.messages.flatMap(m => m.uiEvents ?? [])).toMatchObject([
        { bridge_key: "ka", submitted: true }, { bridge_key: "kb", submitted: true }, clarification("kc"),
      ]);
    } finally { hook.unmount(); }
  });

  it("preserves cached replies when a store-only snapshot would fill the cache", async () => {
    const hook = await setup();
    try {
      const history = Array.from({ length: 51 }, (_, index) => turn(index + 4)[0]);
      await frame({ type: "scope.changed", scope, history, history_unavailable: true, busy: false });
      expect(JSON.parse(localStorage.getItem(cacheKey)!).messages).toContainEqual(
        expect.objectContaining({ id: "turn-3-assistant", text: "Turn 3 assistant" }),
      );
    } finally { hook.unmount(); }
  });

  it("keeps the older cursor retryable when a store-only page reports no more history", async () => {
    const hook = await setup();
    try {
      act(() => { hook.result.current.loadOlderHistory(); });
      const [olderUser] = turn(2);
      const [knownUser] = turn(3);
      await frame({
        type: "history.page", scope, history_unavailable: true, before: null, has_more: false,
        history: [olderUser, { ...knownUser, content: "Duplicate row" }],
      });
      expect(hook.result.current.messages.map(message => message.text)).toEqual([
        "Turn 2 user", "Turn 3 user", "Turn 3 assistant",
      ]);
      expect(hook.result.current.hasOlderHistory).toBe(true);
      expect(hook.result.current.loadingOlderHistory).toBe(false);
      expect(hook.result.current.error).toBe(i18next.t("chatSnapshot.historyUnavailable"));
      act(() => { hook.result.current.loadOlderHistory(); });
      expect(sent).toEqual([
        { type: "scope.set", scope, history_before: "c3" },
        { type: "scope.set", scope, history_before: "c3" },
      ]);
      await page(turn(2), null, false);
      expect(hook.result.current.messages.map(message => message.id)).toEqual(allIds.slice(2, 6));
      expect(hook.result.current.hasOlderHistory).toBe(false);
      expect(hook.result.current.error).toBeNull();
    } finally { hook.unmount(); }
  });

  it("P1 loads older pages once per request and stops at an empty final page", async () => {
    const hook = await setup();
    try {
      expect(hook.result.current.hasOlderHistory).toBe(true);
      expect(hook.result.current.loadingOlderHistory).toBe(false);
      act(() => {
        hook.result.current.loadOlderHistory();
        hook.result.current.loadOlderHistory();
      });
      expect(sent).toEqual([{ type: "scope.set", scope, history_before: "c3" }]);
      expect(hook.result.current.loadingOlderHistory).toBe(true);
      // Repeated page entries must not create repeated messages.
      await page([...turn(1), ...turn(2), ...turn(2)]);
      expect(hook.result.current.messages.map(message => message.id)).toEqual(allIds.slice(0, 6));
      expect(hook.result.current.loadingOlderHistory).toBe(false);
      act(() => { hook.result.current.loadOlderHistory(); });
      expect(sent).toEqual([
        { type: "scope.set", scope, history_before: "c3" },
        { type: "scope.set", scope, history_before: "c1" },
      ]);
      await page([], null, false);
      expect(hook.result.current.hasOlderHistory).toBe(false);
      expect(hook.result.current.loadingOlderHistory).toBe(false);
      expect(hook.result.current.messages.map(message => message.id)).toEqual(allIds.slice(0, 6));
      sent.length = 0;
      act(() => { hook.result.current.loadOlderHistory(); });
      expect(sent).toEqual([]);
    } finally { hook.unmount(); }
  });

  it("guards repeated short-page loads while pending and after has_more is false", async () => {
    const hook = await setup();
    try {
      act(() => {
        hook.result.current.loadOlderHistory();
        hook.result.current.loadOlderHistory();
      });
      // Also retry after React has rendered the loading state.
      act(() => { hook.result.current.loadOlderHistory(); });
      expect(sent).toEqual([{ type: "scope.set", scope, history_before: "c3" }]);
      // Keep a cursor to prove has_more alone stops further requests.
      await page(turn(2), "c2", false);
      expect(hook.result.current.hasOlderHistory).toBe(false);
      act(() => {
        hook.result.current.loadOlderHistory();
        hook.result.current.loadOlderHistory();
      });
      expect(sent).toEqual([{ type: "scope.set", scope, history_before: "c3" }]);
    } finally { hook.unmount(); }
  });

  it("P2 keeps loaded pages, turns displaced by snapshots, and the older cursor", async () => {
    const hook = await setup();
    try {
      await loadFirstPage(hook);
      await snapshot(turn(4), "c4");
      expect(hook.result.current.messages.map(message => message.id)).toEqual(allIds);
      act(() => { hook.result.current.loadOlderHistory(); });
      expect(sent).toEqual([{ type: "scope.set", scope, history_before: "c1" }]);
    } finally { hook.unmount(); }
  });

  it("P3 replaces loaded pages with a complete authoritative snapshot", async () => {
    const hook = await setup();
    try {
      await loadFirstPage(hook);
      const history = [...turn(1), ...turn(2), ...turn(3), ...turn(4)]
        .map(message => ({ ...message, content: `Snapshot ${message.id}` }));
      await snapshot(history, null, false);
      expect(hook.result.current.messages.map(message => [message.id, message.text])).toEqual([
        ["turn-1-user", "Snapshot turn-1-user"],
        ["turn-1-assistant", "Snapshot turn-1-assistant"],
        ["turn-2-user", "Snapshot turn-2-user"],
        ["turn-2-assistant", "Snapshot turn-2-assistant"],
        ["turn-3-user", "Snapshot turn-3-user"],
        ["turn-3-assistant", "Snapshot turn-3-assistant"],
        ["turn-4-user", "Snapshot turn-4-user"],
        ["turn-4-assistant", "Snapshot turn-4-assistant"],
      ]);
      expect(hook.result.current.hasOlderHistory).toBe(false);
      act(() => { hook.result.current.loadOlderHistory(); });
      expect(sent).toEqual([]);
    } finally { hook.unmount(); }
  });

  it("P4 ignores unsolicited pages and other scopes while a request is pending", async () => {
    const hook = await setup();
    try {
      await page();
      expect(hook.result.current.messages.map(message => message.id)).toEqual([
        "turn-3-user", "turn-3-assistant",
      ]);
      expect(hook.result.current.hasOlderHistory).toBe(true);
      act(() => { hook.result.current.loadOlderHistory(); });
      await frame({ type: "history.page", scope: { ...scope, id: "other-project" },
        history: turn(1), before: null, has_more: false });
      expect(hook.result.current.messages.map(message => message.id)).toEqual([
        "turn-3-user", "turn-3-assistant",
      ]);
      expect(hook.result.current.loadingOlderHistory).toBe(true);
      await page();
      expect(hook.result.current.messages.map(message => message.id)).toEqual(allIds.slice(0, 6));
      await page(turn(4), null, false);
      expect(hook.result.current.messages.map(message => message.id)).toEqual(allIds.slice(0, 6));
      expect(hook.result.current.hasOlderHistory).toBe(true);
    } finally { hook.unmount(); }
  });
});

describe("server-owned running turns", () => {
  const sockets: TestSocket[] = [];
  const sent: Record<string, unknown>[] = [];
  const scope = { kind: "project", id: "running-turn", surface: "director", canvasId: null };
  class TestSocket {
    static OPEN = 1;
    readyState = 1;
    onopen: (() => void) | null = null;
    onmessage: ((event: MessageEvent) => void) | null = null;
    onerror = null;
    onclose = null;
    constructor() { sockets.push(this); }
    send(frame: string) { sent.push(JSON.parse(frame)); }
    close() {}
  }
  const frame = async (payload: Record<string, unknown>) => {
    await act(async () => {
      sockets[0].onmessage?.({ data: JSON.stringify({ scope, ...payload }) } as MessageEvent);
    });
  };
  const setup = async () => {
    const hook = renderHook(() => useSuperChat({ project: "running-turn", displayName: "Tester" }));
    await waitFor(() => expect(sockets).toHaveLength(1));
    await act(async () => { sockets[0].onopen?.(); });
    sent.length = 0;
    return hook;
  };
  beforeEach(() => {
    localStorage.clear();
    apiPostMock.mockClear();
    sockets.length = 0;
    sent.length = 0;
    vi.stubGlobal("WebSocket", TestSocket);
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("does not poll history after a busy scope sync", async () => {
    const hook = await setup();
    try {
      await frame({ type: "scope.changed", history: [], busy: false });
      act(() => { expect(hook.result.current.send("Continue")).toBe(true); });
      const localTurnId = hook.result.current.activeTurnId;
      sent.length = 0;
      vi.useFakeTimers();
      await frame({ type: "scope.changed", history: [], busy: true });
      expect(hook.result.current.busy).toBe(true);
      expect(hook.result.current.activeTurnId).toBe(localTurnId);
      await act(async () => { vi.advanceTimersByTime(6000); });
      expect(sent.filter(message => message.type === "scope.set")).toEqual([]);
    } finally { hook.unmount(); }
  });

  it("stays busy without a turn id until the server reports idle", async () => {
    const hook = await setup();
    try {
      await frame({ type: "scope.changed", history: [], busy: true });
      expect(hook.result.current.busy).toBe(true);
      expect(hook.result.current.activeTurnId).toBeNull();
      await frame({ type: "scope.changed", history: [], busy: false });
      expect(hook.result.current.busy).toBe(false);
    } finally { hook.unmount(); }
  });

  it("follows a reconnected turn into one assistant message until its done frame", async () => {
    const hook = await setup();
    try {
      await frame({ type: "scope.changed", history: [], busy: true, turn_id: "t-remote" });
      expect(hook.result.current.busy).toBe(true);
      expect(hook.result.current.activeTurnId).toBe("t-remote");
      const target = { turn_id: "t-remote", message_id: "assistant:remote" };
      await frame({ type: "chat.item", ...target, item_id: "msg-1",
        card: { id: "msg-1", type: "text", text: "Hello" } });
      await frame({ type: "chat.item.delta", ...target, item_id: "msg-1",
        kind: "text", offset: 5, text: " world" });
      await frame({ type: "chat.item", ...target, item_id: "msg-2",
        card: { id: "msg-2", type: "text", text: "Still here" } });
      expect(hook.result.current.messages.filter(message => message.role === "assistant")
        .map(message => ({ id: message.id, turnId: message.turnId, text: message.text })))
        .toEqual([{ id: "assistant:remote", turnId: "t-remote", text: "Hello world\n\nStill here" }]);
      expect(hook.result.current.busy).toBe(true);
      await frame({ type: "chat.done", turn_id: "t-remote" });
      expect(hook.result.current.busy).toBe(false);
      expect(hook.result.current.activeTurnId).toBeNull();
    } finally { hook.unmount(); }
  });

  it.each([false, true])("keeps t-active running when another turn finishes (cancelled=%s)",
    async (cancelled) => {
      const hook = await setup();
      try {
        await frame({ type: "chat.busy", turn_id: "t-other" });
        if (cancelled) act(() => { hook.result.current.abort(); });
        await frame({ type: "chat.item", turn_id: "t-active", message_id: "assistant:active",
          item_id: "msg-active", card: { id: "msg-active", type: "text", text: "Working" } });
        await frame({ type: "chat.done", turn_id: "t-other", message: {
          id: "assistant:other", role: "assistant", content: "Other reply", turn_id: "t-other",
        } });
        expect(hook.result.current.busy).toBe(true);
        expect(hook.result.current.activeTurnId).toBe("t-active");
        expect(hook.result.current.messages.filter(message => message.role === "assistant")
          .map(message => ({ turnId: message.turnId, text: message.text })))
          .toEqual([
            { turnId: "t-active", text: "Working" },
            { turnId: "t-other", text: "Other reply" },
          ]);
      } finally { hook.unmount(); }
    });

  it("cancels the server turn after reconnect", async () => {
    const hook = await setup();
    try {
      await frame({ type: "scope.changed", history: [], busy: true, turn_id: "t-remote" });
      act(() => { hook.result.current.abort(); });
      expect(apiPostMock).toHaveBeenCalledWith("api/v1/chat/cancel", {
        json: { scope, turn_id: "t-remote" },
      });
    } finally { hook.unmount(); }
  });

  it("keeps its own active turn when chat.busy names a different turn", async () => {
    const hook = await setup();
    try {
      await frame({ type: "chat.busy", turn_id: "t-active" });
      expect(hook.result.current.activeTurnId).toBe("t-active");
      await frame({ type: "chat.busy", turn_id: "t-other" });
      expect(hook.result.current.activeTurnId).toBe("t-active");
      expect(hook.result.current.busy).toBe(true);
      await frame({ type: "chat.done" });
      expect(hook.result.current.activeTurnId).toBeNull();
      expect(hook.result.current.busy).toBe(false);
    } finally { hook.unmount(); }
  });
});

it("updates server items for a reply that keeps streaming while the user switches canvas", async () => {
  const sockets: TestSocket[] = [];
  class TestSocket {
    static OPEN = 1;
    readyState = 1;
    onopen: (() => void) | null = null;
    onmessage: ((event: MessageEvent) => void) | null = null;
    onerror = null;
    onclose = null;
    constructor() { sockets.push(this); }
    send() {}
    close() {}
  }
  vi.stubGlobal("WebSocket", TestSocket);
  const hook = renderHook(({ canvas }) => useSuperChat({
    project: "switch-live", surface: "freezone", freezoneCanvasId: canvas,
    freezoneAgentId: "main", displayName: "Tester",
  }), { initialProps: { canvas: "first" } });
  try {
    await waitFor(() => expect(sockets).toHaveLength(1));
    const scope = (canvas: string) => ({ kind: "project", id: "switch-live", surface: "freezone", canvasId: canvas, agentId: "main" });
    const frame = async (payload: Record<string, unknown>) => {
      await act(async () => { sockets[0].onmessage?.({ data: JSON.stringify(payload) } as MessageEvent); });
    };
    const sync = (canvas: string, busy: boolean, history: unknown[] = []) =>
      frame({ type: "scope.changed", scope: scope(canvas), history, busy });
    await act(async () => { sockets[0].onopen?.(); });
    await sync("first", false);
    act(() => { hook.result.current.send("go"); });
    const turnId = hook.result.current.activeTurnId;
    const reply = () => hook.result.current.messages.find((m) => m.role === "assistant")?.text;
    await frame({ type: "chat.item", scope: scope("first"), turn_id: turnId,
      message_id: "assistant:live", item_id: "msg-live",
      card: { id: "msg-live", type: "text", text: "Hello wor" } });
    expect(reply()).toBe("Hello wor");
    hook.rerender({ canvas: "second" });
    await sync("second", false);
    await frame({ type: "chat.item.delta", scope: scope("first"), turn_id: turnId,
      message_id: "assistant:live", item_id: "msg-live", kind: "text", offset: 9, text: "ld, how are" });
    hook.rerender({ canvas: "first" });
    const history = [{ id: "user-live", role: "user", turn_id: turnId, content: "go", created_at: new Date().toISOString() }];
    await sync("first", true, history);
    await frame({ type: "chat.item.delta", scope: scope("first"), turn_id: turnId,
      message_id: "assistant:live", item_id: "msg-live", kind: "text", offset: 20, text: " you" });
    expect(reply()).toBe("Hello world, how are you");
  } finally {
    hook.unmount();
    vi.unstubAllGlobals();
  }
});

it("keeps a turn that is still streaming on this connection busy across recovery syncs", async () => {
  const sockets: TestSocket[] = [];
  class TestSocket {
    static OPEN = 1;
    readyState = 1;
    onopen: (() => void) | null = null;
    onmessage: ((event: MessageEvent) => void) | null = null;
    onerror = null;
    onclose = null;
    constructor() { sockets.push(this); }
    send() {}
    close() {}
  }
  vi.stubGlobal("WebSocket", TestSocket);
  const hook = renderHook(({ canvas }) => useSuperChat({
    project: "recovery-live", surface: "freezone", freezoneCanvasId: canvas,
    freezoneAgentId: "main", displayName: "Tester",
  }), { initialProps: { canvas: "first" } });
  try {
    await waitFor(() => expect(sockets).toHaveLength(1));
    const scope = (canvas: string) => ({ kind: "project", id: "recovery-live", surface: "freezone", canvasId: canvas, agentId: "main" });
    const frame = async (payload: Record<string, unknown>) => {
      await act(async () => { sockets[0].onmessage?.({ data: JSON.stringify(payload) } as MessageEvent); });
    };
    const sync = (canvas: string, busy: boolean, history: unknown[] = []) =>
      frame({ type: "scope.changed", scope: scope(canvas), history, busy });
    await act(async () => { sockets[0].onopen?.(); });
    await sync("first", false);
    act(() => { hook.result.current.send("keep running"); });
    const turnId = hook.result.current.activeTurnId;
    expect(turnId).toBeTruthy();
    hook.rerender({ canvas: "second" });
    await sync("second", false);
    hook.rerender({ canvas: "first" });
    const history = [{ id: "user-live", role: "user", turn_id: turnId, content: "keep running",
      created_at: new Date().toISOString() }];
    await sync("first", true, history);
    await frame({ type: "chat.item", scope: scope("first"), turn_id: turnId,
      message_id: "assistant:live", item_id: "msg-live",
      card: { id: "msg-live", type: "text", text: "partial reply" } });
    await frame({ type: "assistant.clarification.event", scope: scope("first"), turn_id: turnId,
      bridge_key: "live-clarify", event: { type: "assistant.clarification.request",
        bridge_key: "live-clarify", clarification_id: "live", questions: [] } });
    expect(hook.result.current.busy).toBe(true);
    // A busy=true sync already in flight must not end the live turn.
    await sync("first", true, history);
    expect(hook.result.current.busy).toBe(true);
    expect(hook.result.current.activeTurnId).toBe(turnId);
    // The server stays authoritative once it reports idle.
    await sync("first", false, history);
    expect(hook.result.current.busy).toBe(false);
  } finally {
    hook.unmount();
    vi.unstubAllGlobals();
  }
});

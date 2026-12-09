import { zhT } from "@/__tests__/helpers/i18n-fixtures";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { buildCanvasOntologyContext } from "@/features/canvas/ontology/canvasOntology";
import { SuperChatPanel, serializeFreezoneSkillEditor } from "@/features/superchat/superchat-panel";
import type { CanvasNode } from "@/features/canvas/domain/canvasNodes";
import {
  buildCanvasNodeReferenceAttachment,
  canvasNodeReferenceAttachmentNodes,
  isCanvasNodeReferenceAttachment,
} from "@/features/freezone/chatNodeReferences";
import type { ChatAttachment, ChatMessage } from "@/features/superchat/types";
import * as canvasChatCommands from "@/features/freezone/canvasChatCommands";
import { useCanvasStore } from "@/stores/canvasStore";
import { enT } from "@/__tests__/helpers/i18n-fixtures";

const localeState = vi.hoisted(() => ({ language: "zh" }));

const superChatMocks = vi.hoisted(() => ({
  send: vi.fn(async () => true),
  appendNotification: vi.fn(() => true),
  messages: [] as ChatMessage[],
  busy: false,
  activeTurnId: null as string | null,
  showToolEvents: false,
  replaceAssistantMessagePart: vi.fn(),
  hasOlderHistory: false,
  loadingOlderHistory: false,
  loadOlderHistory: vi.fn(),
}));

const eventBusMocks = vi.hoisted(() => ({
  on: vi.fn(() => vi.fn()),
}));

const apiMocks = vi.hoisted(() => ({
  post: vi.fn(() => Promise.resolve()),
}));

const imageModelMocks = vi.hoisted(() => ({
  result: {
    models: [
      {
        id: "existing-model",
        providerId: "newapi",
        apiModel: "existing-model",
        label: "支持画质模型",
        qualityOptions: ["low", "medium", "high"],
      },
      {
        id: "seedream-4.5",
        providerId: "newapi",
        apiModel: "seedream-4.5",
        label: "Seedream 4.5",
      },
    ],
    isLoading: false,
    isFallback: false,
    error: null,
  },
}));

function getFreezoneComposerTextbox(): HTMLElement {
  return screen.getByRole("textbox", {
    name: "想画什么、改哪里，直接告诉虾画",
  });
}

function setFreezoneComposerText(input: HTMLElement, value: string): void {
  input.textContent = value;
  fireEvent.input(input);
}

function composeDraftNode(
  id: string,
  displayName: string,
  thumbUrl: string | null,
): CanvasNode {
  return {
    id,
    type: "videoComposeNode",
    position: { x: 0, y: 0 },
    selected: true,
    data: {
      displayName,
      draftTimeline: {
        resolution: "1080p",
        tracks: [
          {
            id: "track-1",
            kind: "video",
            clips: [
              {
                id: "clip-1",
                nodeId: "video-node-1",
                kind: "video",
                sourceUrl: "/static/clip.mp4",
                displayName: null,
                thumbUrl,
                durationMs: 5000,
                timelineStartMs: 0,
                trimStartMs: 0,
                trimEndMs: 5000,
                volume: 1,
                muted: false,
                speed: 1,
              },
            ],
          },
        ],
      },
    },
  } satisfies Partial<CanvasNode> as CanvasNode;
}

vi.mock("react-i18next", async () => {
  const { zhT } = await import("@/__tests__/helpers/i18n-fixtures");
  return {
  initReactI18next: {
    type: "3rdParty" as const,
    init: () => undefined,
  },
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) => {
      if (localeState.language === "en") return enT(key, { defaultValue: key, ...options });
      const translations: Record<string, string> = {
        "aiAssistant.placeholder": "写下灵感、剧情或任务，虾导来接住",
        "aiAssistant.freezonePlaceholder": "想画什么、改哪里，直接告诉虾画",
        "aiAssistant.canvasReferenceOnlyPrompt": "请基于当前选中的画布节点继续。",
        "aiAssistant.send": "发送",
        "aiAssistant.queuedCount": "待发送 {{count}} 条",
        "freezone.chat.currentSelection": "当前选中",
        "freezone.chat.usedThisTurn": "本轮会使用",

        "freezone.chat.canvasRetryPrompt": "请重新检查并继续刚才未完成的画布操作。先核对已有节点和运行状态，保留已完成结果；补齐生成参数后再提交新的审批。",
        "freezone.chat.canvasRetryDisplay": "重新检查并继续未完成的画布操作",
        "freezone.chat.generationParams.imageQuality": "图片画质",
        "freezone.chat.generationParams.generateAudio": "生成音频",
        "freezone.chat.generationParams.audioOn": "有声",
        "freezone.chat.generationParams.audioOff": "静音",
      };
      const template = translations[key] ?? zhT(key, options);
      if (typeof template !== "string") return template;
      return template.replace(/{{(\w+)}}/g, (_match, name: string) => String(options?.[name] ?? ""));
    },
  }),
  };
});

vi.mock("@tanstack/react-router", () => ({
  useParams: () => ({ project: "project-a" }),
}));

vi.mock("@tanstack/react-query", () => ({
  useMutation: () => ({
    mutateAsync: vi.fn(),
    isPending: false,
  }),
  useQuery: () => ({
    data: undefined,
    isLoading: false,
    isError: false,
    refetch: vi.fn(),
  }),
  useQueryClient: () => ({
    invalidateQueries: vi.fn(),
  }),
}));

vi.mock("@/task-center/event-bus-context", () => ({
  useEventBus: () => ({
    on: eventBusMocks.on,
  }),
}));

vi.mock("@/lib/api", () => ({
  api: {
    post: apiMocks.post,
  },
}));

vi.mock("@/features/canvas/hooks/useFreezoneImageModels", () => ({
  useFreezoneImageModels: () => imageModelMocks.result,
}));

vi.mock("@/features/canvas/domain/canvasModelCatalogs", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/features/canvas/domain/canvasModelCatalogs")>()),
  getCanvasImageModelCatalog: () => imageModelMocks.result,
}));

vi.mock("@/api/projects", () => ({
  listCharacters: vi.fn(async () => []),
  listFreezoneProjectAssets: vi.fn(async () => []),
}));

vi.mock("border-beam-vanilla", () => ({
  attachBorderBeam: () => ({ destroy: vi.fn() }),
}));

vi.mock("sonner", () => ({
  toast: {
    error: vi.fn(),
    success: vi.fn(),
  },
}));

vi.mock("dramaclaw-spec-render", () => ({
  SpecRenderer: () => null,
  SpecRendererProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  VideoDetailModal: () => null,
}));

vi.mock("@/features/superchat/use-superchat", () => ({
  SUPERCHAT_CANVAS_COMMAND_EVENT: "superchat/canvas-command",
  SUPERCHAT_CANVAS_CONTEXT_REQUEST_EVENT: "superchat/canvas-context-request",
  useSuperChat: () => ({
    abort: vi.fn(),
    activeTurnId: superChatMocks.activeTurnId,
    busy: superChatMocks.busy,
    connected: true,
    connecting: false,
    error: null,
    activeModel: null,
    clearPinned: vi.fn(),
    deleteMessage: vi.fn(),
    deletedIds: new Set<string>(),
    hasOlderHistory: superChatMocks.hasOlderHistory,
    loadingOlderHistory: superChatMocks.loadingOlderHistory,
    historyReady: true,
    loadOlderHistory: superChatMocks.loadOlderHistory,
    messages: superChatMocks.messages,
    models: [],
    modelsLoading: false,
    requestHistory: vi.fn(),
    refreshModels: vi.fn(),
    refreshRelayInstances: vi.fn(),
    relayInstances: [],
    selectRelayInstance: vi.fn(),
    appendNotification: superChatMocks.appendNotification,
    send: superChatMocks.send,
    selectedInstanceId: "",
    sessionControl: vi.fn(),
    setSettings: vi.fn(),
    settings: {
      showToolEvents: superChatMocks.showToolEvents,
      showStructuredSourceWhileStreaming: false,
      uploadTarget: "openclaw",
    },
    pinnedIds: new Set<string>(),
    streamText: "",
    switchModel: vi.fn(),
    togglePin: vi.fn(),
    upsertAssistantMessagePart: vi.fn(),
    removeAssistantMessagePart: vi.fn(),
    replaceAssistantMessagePart: superChatMocks.replaceAssistantMessagePart,
  }),
}));

describe("SuperChatPanel Freezone selection attachment state", () => {
  beforeAll(() => {
    Object.defineProperty(HTMLElement.prototype, "scrollTo", {
      configurable: true,
      value: vi.fn(),
    });
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: undefined,
    });
    Object.defineProperty(document, "execCommand", {
      configurable: true,
      value: vi.fn(() => true),
    });
  });

  afterEach(() => {
    localeState.language = "zh";
    window.localStorage.removeItem("freezone.canvasCommandExecutionMode");
    vi.useRealTimers();
    superChatMocks.send.mockClear();
    superChatMocks.appendNotification.mockClear();
    superChatMocks.messages = [];
    superChatMocks.busy = false;
    superChatMocks.activeTurnId = null;
    superChatMocks.showToolEvents = false;
    superChatMocks.hasOlderHistory = false;
    superChatMocks.loadingOlderHistory = false;
    superChatMocks.loadOlderHistory.mockClear();
    eventBusMocks.on.mockClear();
    apiMocks.post.mockClear();
    useCanvasStore.getState().setCanvasData([], []);
    useCanvasStore.getState().setSelectedNode(null);
  });

  it("loads earlier messages with an English button and disables it while loading", () => {
    localeState.language = "en";
    superChatMocks.hasOlderHistory = true;
    superChatMocks.messages = [{
      id: "turn-3-user", role: "user", text: "Recent message", timestamp: 6,
    }];
    const view = render(<SuperChatPanel variant="freezone" canvasId="canvas-a"
      workflowStatusEnabled={false} />);
    const button = screen.getByRole("button", { name: "Load earlier messages" });
    expect(button).toBeEnabled();
    superChatMocks.loadOlderHistory.mockClear();
    fireEvent.click(button);
    expect(superChatMocks.loadOlderHistory).toHaveBeenCalled();

    superChatMocks.loadingOlderHistory = true;
    view.rerender(<SuperChatPanel variant="freezone" canvasId="canvas-a"
      workflowStatusEnabled={false} />);
    expect(screen.getByRole("button", { name: "Loading earlier messages…" })).toBeDisabled();

    superChatMocks.hasOlderHistory = false;
    superChatMocks.loadingOlderHistory = false;
    view.rerender(<SuperChatPanel variant="freezone" canvasId="canvas-a"
      workflowStatusEnabled={false} />);
    expect(screen.queryByRole("button", { name: "Load earlier messages" })).not.toBeInTheDocument();
  });

  it("localizes selection, execution mode and Skill controls without changing reference data", async () => {
    localeState.language = "en";
    const nodes = [
      {
        id: "image-node-16", type: "imageGenNode", position: { x: 0, y: 0 }, selected: true,
        data: { displayName: "图片节点16", autoTitleIndex: 16 },
      },
      {
        id: "image-node-17", type: "imageGenNode", position: { x: 200, y: 0 }, selected: true,
        data: { displayName: "我的参考图", autoTitleIndex: 17 },
      },
    ] as CanvasNode[];
    useCanvasStore.getState().setCanvasData(nodes, []);
    useCanvasStore.getState().setSelectedNode(nodes[0].id);
    const props = { variant: "freezone" as const, canvasId: "canvas-a", workflowStatusEnabled: false };
    const view = render(<SuperChatPanel {...props} />);

    expect(screen.getByText("Current selection")).toBeInTheDocument();
    expect(screen.getByText("Used this turn")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Image node16 · image-node-16" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "我的参考图 · image-node-17" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Manual confirmation" }));
    expect(await screen.findByText("The agent asks for confirmation before executing canvas commands"))
      .toBeInTheDocument();
    fireEvent.click(screen.getByRole("menuitemradio", { name: /Auto-generate/ }));
    expect(screen.getByRole("button", { name: "Auto-generate" })).toBeInTheDocument();
    expect(window.localStorage.getItem("freezone.canvasCommandExecutionMode")).toBe("auto_execute");
    expect(superChatMocks.send).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Choose a Skill" }));
    expect(await screen.findByPlaceholderText("Search Skills")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Choose a Skill" }));

    localeState.language = "zh";
    view.rerender(<SuperChatPanel {...props} />);
    expect(screen.getByText("当前选中")).toBeInTheDocument();
    expect(screen.getByText("本轮会使用")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "自动生成" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "图片节点16 · image-node-16" })).toBeInTheDocument();
    expect(useCanvasStore.getState().nodes[0].data.displayName).toBe("图片节点16");
    fireEvent.click(screen.getByRole("button", { name: "取消全部画布引用" }));
    expect(useCanvasStore.getState().nodes.every((node) => !node.selected)).toBe(true);
  });

  it("uses the dedicated Xia Draw placeholder in freezone mode", () => {
    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    expect(getFreezoneComposerTextbox()).toBeInTheDocument();
    expect(screen.getByText("想画什么、改哪里，直接告诉虾画")).toBeInTheDocument();
  });

  it("pastes rich text as plain text, keeping line breaks and dropping source styles (#1016)", async () => {
    render(
      <SuperChatPanel variant="freezone" canvasId="canvas-a" currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], { canvasId: "canvas-a", selectedNodeIds: [] })}
        pendingAttachments={[]} />,
    );
    const input = getFreezoneComposerTextbox();
    act(() => input.focus());
    // 真实浏览器走 execCommand("insertHTML") 以进入撤销栈（见 e2e/plain-text-paste.e2e.ts）；
    // jsdom 没有编辑命令，这里模拟它不可用，验证退回直接改 DOM 的路径。
    vi.mocked(document.execCommand).mockReturnValueOnce(false);
    fireEvent.paste(input, {
      clipboardData: {
        getData: (type: string) =>
          type === "text/plain"
            ? "统一入口\r\n聚合模型 OpenRouter"
            : '<span style="color:#000;background:#fff"><b>统一入口</b></span>',
      },
    });
    expect(input.querySelector("[style], b, span:not([data-freezone-node-id])")).toBeNull();
    expect(input.textContent).toBe("统一入口\n聚合模型 OpenRouter");
    fireEvent.click(screen.getByLabelText("发送"));
    await waitFor(() => expect(superChatMocks.send).toHaveBeenCalledTimes(1));
    expect((superChatMocks.send.mock.calls[0] as unknown as [string])[0]).toBe("统一入口\n聚合模型 OpenRouter");
  });

  it("extracts plain text from an HTML-only clipboard and leaves image-only pastes alone (#1016)", () => {
    render(
      <SuperChatPanel variant="freezone" canvasId="canvas-a" currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], { canvasId: "canvas-a", selectedNodeIds: [] })}
        pendingAttachments={[]} />,
    );
    const input = getFreezoneComposerTextbox();
    act(() => input.focus());
    vi.mocked(document.execCommand).mockReturnValueOnce(false);
    const htmlOnly = fireEvent.paste(input, {
      clipboardData: {
        getData: (type: string) =>
          type === "text/html"
            ? '<p style="color:#000;background:#fff">第一行</p><p>第二<b>行</b><br>第三行</p><style>p{}</style>'
            : "",
      },
    });
    expect(htmlOnly).toBe(false);
    expect(input.querySelector("[style], b, p, span:not([data-freezone-node-id])")).toBeNull();
    expect(input.textContent).toBe("第一行\n第二行\n第三行");

    const imageOnly = fireEvent.paste(input, { clipboardData: { getData: () => "" } });
    expect(imageOnly).toBe(true);
  });

  it("keeps a trailing newline that belongs to text, but drops the one a trailing block adds", () => {
    const editor = document.createElement("div");
    editor.append("A\n");
    expect(serializeFreezoneSkillEditor(editor)).toBe("A\n");
    editor.innerHTML = "A<div>B</div>";
    expect(serializeFreezoneSkillEditor(editor)).toBe("AB");
    editor.innerHTML = "A<br>";
    expect(serializeFreezoneSkillEditor(editor)).toBe("A");
  });

  it("keeps a node chip and its send reference when typing immediately before it", async () => {
    const node = {
      id: "587ff3b1-1cb6-4d79-8f6a-b5594cc8aba",
      type: "imageNode",
      position: { x: 0, y: 0 },
      data: { displayName: "22", imageUrl: "https://example.test/image.png" },
    } as CanvasNode;
    useCanvasStore.getState().setCanvasData([node], []);
    render(
      <SuperChatPanel variant="freezone" canvasId="canvas-a" currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([node], [], { canvasId: "canvas-a", selectedNodeIds: [] })}
        pendingAttachments={[]} pendingNodeMentions={[node.id]} onPendingNodeMentionsConsumed={vi.fn()} />,
    );
    const input = getFreezoneComposerTextbox();
    expect(input.querySelector('[data-freezone-node-id]')).toHaveAttribute('data-freezone-node-id', node.id);
    act(() => {
      input.focus();
      input.insertBefore(document.createTextNode('q'), input.firstChild);
      fireEvent.input(input);
    });
    expect(input.querySelector('[data-freezone-node-id]')).toHaveAttribute('data-freezone-node-id', node.id);
    expect(input.textContent).not.toContain(node.id);
    fireEvent.click(screen.getByLabelText('发送'));
    await waitFor(() => expect(superChatMocks.send).toHaveBeenCalledTimes(1));
    const [text, attachments] = superChatMocks.send.mock.calls[0] as unknown as [string, ChatAttachment[]];
    expect(text).toBe('q[22]');
    expect(canvasNodeReferenceAttachmentNodes(attachments[0])).toEqual(expect.arrayContaining([
      expect.objectContaining({ nodeId: node.id }),
    ]));
  });

  it("opens message search with focus, filters messages and clears it with Escape", () => {
    superChatMocks.messages = [
      { id: 'search-a', role: 'user', text: '查找金色宫殿', displayName: 'User', timestamp: Date.now(), attachments: [] },
      { id: 'search-b', role: 'user', text: '查找山间木屋', displayName: 'User', timestamp: Date.now() + 1, attachments: [] },
    ];
    render(<SuperChatPanel variant="freezone" canvasId="canvas-a" currentCanvasSelection={[]}
      currentCanvasOntologyContext={buildCanvasOntologyContext([], [], { canvasId: 'canvas-a', selectedNodeIds: [] })}
      pendingAttachments={[]} />);
    fireEvent.click(screen.getByRole('button', { name: zhT('aiAssistant.search') }));
    const search = screen.getByRole('textbox', { name: zhT('aiAssistant.search') });
    expect(search).toHaveFocus();
    fireEvent.change(search, { target: { value: '宫殿' } });
    expect(screen.getByText('查找金色宫殿')).toBeInTheDocument();
    expect(screen.queryByText('查找山间木屋')).not.toBeInTheDocument();
    fireEvent.keyDown(search, { key: 'Escape' });
    expect(screen.queryByRole('search')).not.toBeInTheDocument();
    expect(screen.getByText('查找山间木屋')).toBeInTheDocument();
  });

  it("renders Freezone-only header actions when provided", () => {
    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
        freezoneHeaderActions={<button type="button">历史 Agent</button>}
      />,
    );

    expect(screen.getByRole("button", { name: "历史 Agent" })).toBeInTheDocument();
  });

  it("does not append global task completion notifications in freezone mode", async () => {
    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    expect(eventBusMocks.on).not.toHaveBeenCalledWith("*", expect.any(Function));
    expect(superChatMocks.appendNotification).not.toHaveBeenCalled();
  });

  it("does not show a selected canvas node as current-turn context after its attachment was consumed", () => {
    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[
          {
            nodeId: "image-node-1",
            nodeType: "imageNode",
            label: "图片节点",
          },
        ]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    expect(screen.queryByText("本轮会使用")).not.toBeInTheDocument();
    expect(screen.queryByText("图片节点")).not.toBeInTheDocument();
  });

  it("lets the user remove a selected canvas node from current-turn context", () => {
    const node = {
      id: "image-node-1",
      type: "imageNode",
      position: { x: 0, y: 0 },
      selected: true,
      data: {
        title: "图片节点",
      },
    } satisfies Partial<CanvasNode> as CanvasNode;

    useCanvasStore.getState().setCanvasData([node], []);
    useCanvasStore.getState().setSelectedNode(node.id);

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [node.id],
        })}
        pendingAttachments={[]}
      />,
    );

    expect(screen.getByText("本轮会使用")).toBeInTheDocument();

    const removeButton = screen.getByLabelText("移除画布引用");
    expect(removeButton).toHaveClass("opacity-0");
    expect(removeButton).toHaveClass("group-hover:opacity-100");

    fireEvent.click(removeButton);

    expect(screen.queryByText("本轮会使用")).not.toBeInTheDocument();
    expect(useCanvasStore.getState().nodes[0]?.selected).toBe(false);
    expect(useCanvasStore.getState().selectedNodeId).toBeNull();
  });

  it("uses the compose draft as the thumbnail for a selected video-compose node", () => {
    const node = composeDraftNode("compose-node-1", "合成草稿", "/static/cover.jpg");

    useCanvasStore.getState().setCanvasData([node], []);
    useCanvasStore.getState().setSelectedNode(node.id);

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([node], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [node.id],
        })}
        pendingAttachments={[]}
      />,
    );

    const thumb = screen.getByLabelText("合成草稿 · compose-node-1");
    expect(thumb.querySelector("img")).toHaveAttribute("src", "/static/cover.jpg");
  });

  it("falls back to the first video clip when the compose draft has no thumbnail", () => {
    const node = composeDraftNode("compose-node-2", "无封面合成", null);

    useCanvasStore.getState().setCanvasData([node], []);
    useCanvasStore.getState().setSelectedNode(node.id);

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([node], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [node.id],
        })}
        pendingAttachments={[]}
      />,
    );

    const thumb = screen.getByLabelText("无封面合成 · compose-node-2");
    expect(thumb.querySelector("video")).toHaveAttribute("src", "/static/clip.mp4#t=0.1");
  });

  it("lets the user remove all selected canvas nodes from current-turn context", () => {
    const nodes = [
      {
        id: "image-node-1",
        type: "imageNode",
        position: { x: 0, y: 0 },
        selected: true,
        data: { title: "图片节点 A" },
      },
      {
        id: "image-node-2",
        type: "imageNode",
        position: { x: 220, y: 0 },
        selected: true,
        data: { title: "图片节点 B" },
      },
    ] satisfies Partial<CanvasNode>[] as CanvasNode[];

    useCanvasStore.getState().setCanvasData(nodes, []);
    useCanvasStore.getState().setSelectedNode(nodes[0].id);

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: nodes.map((node) => node.id),
        })}
        pendingAttachments={[]}
      />,
    );

    expect(screen.getByText("本轮会使用")).toBeInTheDocument();
    expect(screen.getByText("全部取消")).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText("取消全部画布引用"));

    expect(screen.queryByText("本轮会使用")).not.toBeInTheDocument();
    expect(useCanvasStore.getState().nodes.every((node) => !node.selected)).toBe(true);
    expect(useCanvasStore.getState().selectedNodeId).toBeNull();
  });

  it("does not duplicate canvas references between attachments and current selection", async () => {
    const node = {
      id: "image-node-1",
      type: "imageNode",
      position: { x: 0, y: 0 },
      selected: true,
      data: {
        displayName: "图片节点",
      },
    } satisfies Partial<CanvasNode> as CanvasNode;
    const attachment = buildCanvasNodeReferenceAttachment(
      "project-a",
      "canvas-a",
      [node],
      [],
      [node],
      { displayNodes: [node] },
    );
    expect(attachment).not.toBeNull();

    useCanvasStore.getState().setCanvasData([node], []);
    useCanvasStore.getState().setSelectedNode(node.id);

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([node], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [node.id],
        })}
        pendingAttachments={[attachment as ChatAttachment]}
      />,
    );

    await act(async () => {
      await Promise.resolve();
    });

    expect(screen.getAllByRole("button", { name: /图片节点 · image-node-1/ })).toHaveLength(1);
    expect(screen.getAllByLabelText("移除画布引用")).toHaveLength(1);
    expect(screen.getByText("本轮会使用")).toBeInTheDocument();
  });

  it("sends selected canvas nodes as canvas reference attachments", async () => {
    const node = {
      id: "image-node-1",
      type: "imageNode",
      position: { x: 0, y: 0 },
      selected: true,
      data: {
        title: "图片节点",
        imageUrl: "https://example.test/image.png",
      },
    } satisfies Partial<CanvasNode> as CanvasNode;

    useCanvasStore.getState().setCanvasData([node], []);
    useCanvasStore.getState().setSelectedNode(node.id);

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([node], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [node.id],
        })}
        pendingAttachments={[]}
      />,
    );

    fireEvent.click(screen.getByLabelText("发送"));

    await waitFor(() => expect(superChatMocks.send).toHaveBeenCalledTimes(1));

    const [text, attachments, transportText] = superChatMocks.send.mock.calls[0] as unknown as [
      string,
      ChatAttachment[],
      string,
    ];
    expect(text).toBe("请基于当前选中的画布节点继续。");
    expect(attachments).toHaveLength(1);
    expect(isCanvasNodeReferenceAttachment(attachments[0])).toBe(true);
    expect(canvasNodeReferenceAttachmentNodes(attachments[0])).toEqual(expect.arrayContaining([
      expect.objectContaining({
        nodeId: node.id,
      }),
    ]));
    expect(transportText).toContain("[SUPERTALE_CANVAS_NODE_REFERENCES]");
    expect(useCanvasStore.getState().nodes[0]?.selected).toBe(false);
  });

  it("renders sent canvas references as node cards instead of ordinary attachment chips", () => {
    const node = {
      id: "image-node-1",
      type: "imageNode",
      position: { x: 0, y: 0 },
      selected: false,
      data: {
        imageUrl: "https://example.test/image.png",
      },
    } satisfies Partial<CanvasNode> as CanvasNode;
    const attachment = buildCanvasNodeReferenceAttachment(
      "project-a",
      "canvas-a",
      [node],
      [],
      [node],
      { displayNodes: [node] },
    );
    expect(attachment).not.toBeNull();
    superChatMocks.messages = [
      {
        id: "message-a",
        role: "user",
        text: "你好",
        displayName: "User",
        timestamp: Date.now(),
        attachments: [attachment as ChatAttachment],
      },
    ];
    useCanvasStore.getState().setCanvasData([node], []);

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([node], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    expect(screen.getByTitle(/image-node-1/)).toHaveClass("group/canvas-ref");
  });

  it("uses media-specific fallback icons for selected empty canvas nodes", () => {
    const audioNode = {
      id: "audio-node-1",
      type: "audioNode",
      position: { x: 0, y: 0 },
      selected: true,
      data: {
        displayName: "配音与BGM",
        audioUrl: null,
      },
    } satisfies Partial<CanvasNode> as CanvasNode;
    useCanvasStore.getState().setCanvasData([audioNode], []);

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([audioNode], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [audioNode.id],
        })}
        pendingAttachments={[]}
      />,
    );

    expect(screen.getByRole("button", { name: "配音与BGM · audio-node-1" })).toHaveAttribute(
      "data-media-kind",
      "audio",
    );
  });

  it("clears local queued messages when switching freezone canvas scope", () => {
    superChatMocks.busy = true;
    const { rerender } = render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    const input = getFreezoneComposerTextbox();
    setFreezoneComposerText(input, "帮我加个视频节点");
    fireEvent.keyDown(input, { key: "Enter" });

    expect(screen.getByText("待发送 1 条")).toBeInTheDocument();

    rerender(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-b"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-b",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    expect(screen.queryByText("待发送 1 条")).not.toBeInTheDocument();
    expect(superChatMocks.send).not.toHaveBeenCalled();
  });

  it("does not submit when Enter confirms an IME composition candidate", () => {
    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    const input = getFreezoneComposerTextbox();
    setFreezoneComposerText(input, "查看下当前画布summary 然后返回ok");
    fireEvent.keyDown(input, {
      key: "Enter",
      code: "Enter",
      keyCode: 229,
      nativeEvent: { isComposing: true, keyCode: 229 },
    });

    expect(superChatMocks.send).not.toHaveBeenCalled();
  });

  it("reveals user message actions below the bubble and copies with the legacy clipboard fallback", () => {
    superChatMocks.messages = [
      {
        id: "message-a",
        role: "user",
        text: "你好",
        displayName: "User",
        timestamp: Date.now(),
        attachments: [],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    const copyButton = screen.getByRole("button", { name: "复制" });
    // 工具条靠 top-full + mt-1 悬浮在气泡下方的消息间距里，容器不再用 hover:pb-10
    // 给它预留高度——hover 改高度会触发消息列表的 ResizeObserver，贴底时整条列表
    // 会往上抖（见「消除虾导消息 hover 时列表跳动」）。
    expect(copyButton.parentElement).toHaveClass("absolute");
    expect(copyButton.parentElement).toHaveClass("top-full");
    expect(copyButton.parentElement).toHaveClass("mt-1");
    expect(copyButton.parentElement).toHaveClass("right-0");
    expect(copyButton.parentElement?.parentElement).not.toHaveClass("hover:pb-10");

    fireEvent.click(copyButton);

    expect(document.execCommand).toHaveBeenCalledWith("copy");
  });

  it("renders historical freezone skill slash mentions as chips without catalog data", () => {
    superChatMocks.messages = [
      {
        id: "history-skill-message",
        role: "user",
        text: "/pixar-brand-ip-ad-video 做个手机广告",
        displayName: "User",
        timestamp: Date.now(),
        attachments: [],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    const chipLabel = screen.getByText("pixar-brand-ip-ad-video");
    expect(chipLabel.closest("[data-freezone-skill-message-chip]")).toBeTruthy();
    expect(screen.getByText("做个手机广告")).toBeInTheDocument();
  });

  it("reveals assistant message actions below the bubble on the left side", () => {
    superChatMocks.messages = [
      {
        id: "assistant-a",
        role: "assistant",
        text: "你好！有什么可以帮你的吗",
        displayName: "Agent",
        timestamp: Date.now(),
        turnId: "turn-a",
        parts: [
          { id: "usage", type: "agent_usage", event: { usage: { used: 10 } } },
        ],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    const copyButton = screen.getByLabelText("复制");
    const actionBar = copyButton.parentElement;
    // main 的展示语义将助手操作栏放在正文下方的正常文档流中，避免覆盖后续消息。
    expect(actionBar).toHaveClass("mt-1.5");
    expect(actionBar).not.toHaveClass("absolute");
    expect(actionBar).not.toHaveClass("right-0");
  });

  it("shows context usage as an assistant action badge instead of body text", () => {
    superChatMocks.messages = [
      {
        id: "assistant-a",
        role: "assistant",
        text: "你好！有什么可以帮你的吗",
        displayName: "Agent",
        timestamp: Date.now(),
        turnId: "turn-a",
        parts: [
          {
            id: "usage",
            type: "agent_usage",
            event: { usage: { size: 131072, used: 34320 } },
          },
        ],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    const usageButton = screen.getByLabelText("上下文用量");
    expect(usageButton).toHaveTextContent("");
    expect(usageButton).toHaveAttribute(
      "title",
      expect.stringContaining("used: 34320"),
    );
    expect(usageButton).not.toHaveAttribute(
      "title",
      expect.stringContaining("使用比例"),
    );
    expect(screen.queryByText("used: 34320")).not.toBeInTheDocument();
  });

  it("does not render an assistant shell for usage-only runtime metadata", () => {
    superChatMocks.messages = [
      {
        id: "assistant-a",
        role: "assistant",
        text: "",
        displayName: "Agent",
        timestamp: Date.now(),
        turnId: "turn-a",
        parts: [
          {
            id: "usage",
            type: "agent_usage",
            event: { usage: { size: 131072, used: 34320 } },
          },
        ],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    expect(screen.queryByLabelText("上下文用量")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "aiAssistant.actions.copy" })).not.toBeInTheDocument();
  });

  it("keeps the thinking placeholder visible when only usage metadata has arrived", () => {
    superChatMocks.busy = true;
    superChatMocks.activeTurnId = "turn-a";
    superChatMocks.messages = [
      {
        id: "user-a",
        role: "user",
        text: "你好",
        displayName: "User",
        timestamp: 100,
        turnId: "turn-a",
      },
      {
        id: "assistant-turn-a",
        role: "assistant",
        text: "",
        displayName: "Agent",
        timestamp: 110,
        turnId: "turn-a",
        parts: [
          {
            id: "usage",
            type: "agent_usage",
            event: { usage: { size: 131072, used: 85913 } },
          },
        ],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    expect(screen.getByText("正在思考中")).toBeInTheDocument();
    expect(screen.queryByLabelText("上下文用量")).not.toBeInTheDocument();
  });

  it("renders a user row's clarification directly after that row and before the next turn", () => {
    superChatMocks.messages = [
      {
        id: "user-a", role: "user", text: "Plan a video", turnId: "turn-a", timestamp: 100,
        uiEvents: [{
          type: "assistant.clarification.request", turn_id: "turn-a", submitted: true,
          bridge_key: "clarification-a",
          questions: [{ id: "duration", title: "How long?", options: [{ id: "short", label: "Five seconds" }] }],
          answers: { duration: { option_ids: ["short"] } },
        }],
      },
      { id: "user-b", role: "user", text: "Next request", turnId: "turn-b", timestamp: 200 },
      { id: "error-b", role: "assistant", text: "An unrelated error", turnId: "turn-b", timestamp: 210 },
    ];

    render(<SuperChatPanel variant="freezone" canvasId="canvas-a" />);

    const userRow = screen.getByText("Plan a video").closest("[data-message-id]");
    const cardRow = screen.getByText("How long?").closest("[data-message-id]");
    const nextRow = screen.getByText("Next request").closest("[data-message-id]");
    expect(userRow?.nextElementSibling).toBe(cardRow);
    expect(cardRow?.nextElementSibling).toBe(nextRow);
  });

  it("hides orphan recovered ui-event assistant messages without a matching user turn", () => {
    superChatMocks.messages = [
      {
        id: "54",
        role: "user",
        text: "最新用户消息",
        displayName: "User",
        timestamp: 100,
        turnId: "turn-current",
      },
      {
        id: "55",
        role: "assistant",
        text: "最新正常回复",
        displayName: "Agent",
        timestamp: 110,
        turnId: "turn-current",
      },
      {
        id: "ui-events:turn-orphan",
        role: "assistant",
        text: "孤儿恢复回复不该显示",
        displayName: "Agent",
        timestamp: 120,
        turnId: "turn-orphan",
        parts: [
          { id: "text-orphan", type: "text", text: "孤儿恢复回复不该显示" },
        ],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    expect(screen.getByText("最新用户消息")).toBeInTheDocument();
    expect(screen.getByText("最新正常回复")).toBeInTheDocument();
    expect(screen.queryByText("孤儿恢复回复不该显示")).not.toBeInTheDocument();
  });

  it("resolves frontend canvas context requests and shows activity status", async () => {
    superChatMocks.messages = [
      {
        id: "assistant-a",
        role: "assistant",
        text: "我来检查当前画布状态：",
        displayName: "Agent",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    act(() => {
      window.dispatchEvent(new CustomEvent("superchat/canvas-context-request", {
        detail: {
          bridge_key: "bridge-a",
          canvas_id: "canvas-a",
          turn_id: "turn-a",
          envelope: {
            schema_version: "canvas_context_request.v1",
            requests: [{ type: "canvas_ontology" }],
          },
        },
      }));
    });

    expect(await screen.findByText("正在读取画布 Ontology")).toBeInTheDocument();

    act(() => {
      window.dispatchEvent(new CustomEvent("freezone/canvas-context-tool-result", {
        detail: {
          type: "canvas.context.result",
          turn_id: "turn-a",
          bridge_key: "bridge-a",
          project_id: "project-a",
          canvas_id: "canvas-a",
          tool_call_status: "completed",
          canvas_context_status: "resolved",
          ok: true,
          responses: [{ type: "canvas_ontology", data: {} }],
          errors: [],
          message: "Frontend returned requested canvas context.",
        },
      }));
    });

    await waitFor(() => expect(screen.getByText("已读取画布 Ontology")).toBeInTheDocument());
  });

  it("reports approved canvas command results", async () => {
    superChatMocks.messages = [
      {
        id: "assistant-a",
        role: "assistant",
        text: "准备创建节点",
        displayName: "Agent",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    const scrollToMock = vi.mocked(HTMLElement.prototype.scrollTo);
    scrollToMock.mockClear();

    act(() => {
      window.dispatchEvent(new CustomEvent("freezone/canvas-context-activity", {
        detail: {
          type: "canvas.context.activity",
          turn_id: "turn-a",
          bridge_key: "validation-a",
          canvas_id: "canvas-a",
          status: "done",
          labels: ["命令校验"],
          errors: [],
          received_at: 1,
          surface_order: 1,
        },
      }));
      window.dispatchEvent(new CustomEvent("freezone/canvas-command-approval", {
        detail: {
          canvasId: "canvas-a",
          turnId: "turn-a",
          bridgeKey: "bridge-a",
          envelopes: [
            {
              schema_version: "canvas_chat_commands.v1",
              commands: [
                {
                  type: "create_node",
                  node_type: "imageGenNode",
                  data: { prompt: "test image" },
                },
              ],
            },
          ],
          receivedAt: Date.now(),
        },
      }));
    });

    expect(screen.getByText("待确认的画布操作")).toBeInTheDocument();
    await waitFor(() => expect(scrollToMock).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: "确认执行" }));

    await waitFor(() =>
      expect(apiMocks.post).toHaveBeenCalledWith("api/v1/chat/canvas-command-tool-result", expect.objectContaining({
        json: expect.objectContaining({
          bridge_key: "bridge-a",
          turn_id: "turn-a",
          canvas_id: "canvas-a",
          canvas_apply_status: "applied",
        }),
      })),
    );
    expect(superChatMocks.replaceAssistantMessagePart).toHaveBeenCalledWith(
      { messageId: "assistant-a", turnId: "turn-a" },
      expect.stringContaining("canvas_approval:"),
      expect.objectContaining({ type: "canvas_feedback" }),
    );
  });

  it("hides and omits image quality after switching to a model without that capability", async () => {
    const node = {
      id: "image-node-1",
      type: "imageGenNode",
      position: { x: 0, y: 0 },
      selected: false,
      data: {
        prompt: "test image",
        model: "existing-model",
        aspectRatio: "16:9",
        size: "1K",
        quality: "medium",
        count: 1,
      },
    } satisfies Partial<CanvasNode> as CanvasNode;
    useCanvasStore.getState().setCanvasData([node], []);
    superChatMocks.messages = [
      {
        id: "assistant-a",
        role: "assistant",
        text: "准备生成图片",
        displayName: "Agent",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([node], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    act(() => {
      window.dispatchEvent(new CustomEvent("freezone/canvas-command-approval", {
        detail: {
          canvasId: "canvas-a",
          turnId: "turn-a",
          bridgeKey: "bridge-image",
          envelopes: [
            {
              schema_version: "canvas_chat_commands.v1",
              commands: [
                {
                  type: "run_node_action",
                  node_id: node.id,
                  action: "generate_image",
                },
              ],
            },
          ],
          receivedAt: Date.now(),
        },
      }));
    });

    expect(await screen.findByLabelText("图片模型")).toBeInTheDocument();
    expect(screen.getByLabelText("图片画质")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("图片模型"), { target: { value: "seedream-4.5" } });
    await waitFor(() => expect(screen.queryByLabelText("图片画质")).not.toBeInTheDocument());
    fireEvent.change(screen.getByLabelText("图片比例"), { target: { value: "9:16" } });
    fireEvent.change(screen.getByLabelText("图片分辨率"), { target: { value: "2K" } });
    fireEvent.change(screen.getByLabelText("图片数量"), { target: { value: "2" } });
    fireEvent.click(screen.getByRole("button", { name: "确认执行" }));

    await waitFor(() => {
      expect(useCanvasStore.getState().nodes.find(item => item.id === node.id)?.data)
        .toMatchObject({ model: "seedream-4.5", aspectRatio: "9:16", size: "2K", count: 2 });
    });
  });

  it("groups video generation parameters like the canvas video node", async () => {
    const node = {
      id: "video-node-1",
      type: "videoNode",
      position: { x: 0, y: 0 },
      selected: false,
      data: {
        prompt: "test video",
        model: "newapi_seedance-2.0",
        aspectRatio: "16:9",
        quality: "720P",
        durationSec: 5,
        generateAudio: false,
        count: 1,
      },
    } satisfies Partial<CanvasNode> as CanvasNode;
    useCanvasStore.getState().setCanvasData([node], []);
    superChatMocks.messages = [
      {
        id: "assistant-a",
        role: "assistant",
        text: "准备生成视频",
        displayName: "Agent",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([node], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    act(() => {
      window.dispatchEvent(new CustomEvent("freezone/canvas-command-approval", {
        detail: {
          canvasId: "canvas-a",
          turnId: "turn-a",
          bridgeKey: "bridge-video",
          envelopes: [
            {
              schema_version: "canvas_chat_commands.v1",
              commands: [
                {
                  type: "run_node_action",
                  node_id: node.id,
                  action: "generate_video",
                },
              ],
            },
          ],
          receivedAt: Date.now(),
        },
      }));
    });

    expect(await screen.findByLabelText("视频模型")).toBeInTheDocument();
    expect(screen.queryByLabelText("视频比例")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("视频清晰度")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("视频时长")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("视频音频")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "视频参数：16:9 · 720P · 5s · 静音" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "视频参数：16:9 · 720P · 5s · 静音" }));
    fireEvent.click(screen.getByRole("button", { name: "9:16" }));
    fireEvent.click(screen.getByRole("button", { name: "1080P" }));
    fireEvent.change(screen.getByLabelText("视频时长"), { target: { value: "10" } });
    fireEvent.click(screen.getByRole("switch", { name: "生成音频" }));
    fireEvent.change(screen.getByLabelText("视频数量"), { target: { value: "2" } });

    expect(screen.getByRole("button", { name: "视频参数：9:16 · 1080P · 10s · 有声" })).toBeInTheDocument();
    expect(screen.getByLabelText("视频数量")).toHaveValue("2");
  });

  it("keeps story clip approval read-only with its planned duration", async () => {
    const node = {
      id: "story-video-1", type: "videoNode", position: { x: 0, y: 0 }, selected: false,
      data: { storySegmentId: "segment-1", displayName: "雨夜开场", model: "newapi_seedance-2.0",
        aspectRatio: "16:9", quality: "720P", durationSec: 17, generateAudio: false, count: 1 },
    } satisfies Partial<CanvasNode> as CanvasNode;
    useCanvasStore.getState().setCanvasData([node], []);
    superChatMocks.messages = [{ id: "assistant-story", role: "assistant", text: "准备生成影游镜头",
      displayName: "Agent", timestamp: Date.now(), turnId: "turn-story", attachments: [] }];
    render(<SuperChatPanel variant="freezone" canvasId="canvas-a"
      currentCanvasSelection={[]}
      currentCanvasOntologyContext={buildCanvasOntologyContext([node], [], {
        canvasId: "canvas-a", selectedNodeIds: [],
      })}
      pendingAttachments={[]}
    />);
    act(() => window.dispatchEvent(new CustomEvent("freezone/canvas-command-approval", {
      detail: { canvasId: "canvas-a", turnId: "turn-story", bridgeKey: "bridge-story",
        envelopes: [{ schema_version: "canvas_chat_commands.v1", commands: [
          { type: "run_node_action", node_id: node.id, action: "generate_video" },
        ] }], receivedAt: Date.now() },
    })));

    expect(await screen.findByText("雨夜开场")).toBeInTheDocument();
    expect(screen.getByLabelText(/镜头参数：.*17s/)).toBeInTheDocument();
    expect(screen.queryByLabelText("视频模型")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("视频时长")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "确认执行" }));
    await waitFor(() => {
      expect(useCanvasStore.getState().nodes.find(item => item.id === node.id)?.data.durationSec)
        .toBe(17);
      expect(screen.queryByText("待确认的画布操作")).not.toBeInTheDocument();
    });
  });

  it("does not revive a persisted canvas command approval when an assistant message arrives", async () => {
    superChatMocks.messages = [
      {
        id: "user-a",
        role: "user",
        text: "加个视频节点",
        displayName: "User",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
        raw: {
          ui_events: [
            {
              id: 1,
              type: "canvas_command_approval",
              turn_id: "turn-a",
              schema_version: "canvas_command_approval.v1",
              canvas_id: "canvas-a",
              bridge_key: "bridge-a",
              envelopes: [
                {
                  schema_version: "canvas_chat_commands.v1",
                  canvas_id: "canvas-a",
                  commands: [
                    {
                      type: "create_node",
                      node_type: "videoNode",
                      data: { title: "视频输入" },
                    },
                  ],
                },
              ],
              received_at: 2,
            },
          ],
        },
      } as ChatMessage,
    ];

    const { rerender } = render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    fireEvent.click(await screen.findByRole("button", { name: "画布操作已取消" }));
    expect(screen.getByText("画布操作等待超时，已自动取消。")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "确认执行" })).not.toBeInTheDocument();

    superChatMocks.messages = [
      superChatMocks.messages[0],
      {
        id: "assistant-a",
        role: "assistant",
        text: "已为你添加一个视频节点。",
        displayName: "Agent",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
      },
    ] as ChatMessage[];

    rerender(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    await waitFor(() => expect(screen.queryByText("待确认的画布操作")).not.toBeInTheDocument());
    expect(screen.getByText("已为你添加一个视频节点。")).toBeInTheDocument();
  });

  it("shows a canvas command approval even when the agent has no visible message yet", async () => {
    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    act(() => {
      window.dispatchEvent(new CustomEvent("freezone/canvas-context-activity", {
        detail: {
          type: "canvas.context.activity",
          turn_id: "turn-a",
          bridge_key: "validation-a",
          canvas_id: "canvas-a",
          status: "done",
          labels: ["命令校验"],
          errors: [],
          received_at: 1,
          surface_order: 1,
        },
      }));
      window.dispatchEvent(new CustomEvent("freezone/canvas-command-approval", {
        detail: {
          canvasId: "canvas-a",
          turnId: "turn-a",
          bridgeKey: "bridge-a",
          envelopes: [
            {
              schema_version: "canvas_chat_commands.v1",
              commands: [
                {
                  type: "create_node",
                  node_type: "videoNode",
                  data: {},
                },
              ],
            },
          ],
          receivedAt: 1,
        },
      }));
    });

    expect(await screen.findByText("已校验画布命令")).toBeInTheDocument();
    expect(await screen.findByText("待确认的画布操作")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "确认执行" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "确认执行" }));
    await waitFor(() => expect(screen.queryByText("待确认的画布操作")).not.toBeInTheDocument());
    expect(await screen.findByText("画布执行")).toBeInTheDocument();
  });

  it("renders canvas command approval once when the same turn has a tool card", async () => {
    superChatMocks.showToolEvents = true;
    superChatMocks.messages = [
      {
        id: "assistant-turn-a",
        role: "assistant",
        text: "我将执行画布操作。",
        timestamp: 1,
        turnId: "turn-a",
      },
      {
        id: "tool-turn-a",
        role: "tool",
        text: "freezone_emit_canvas_command",
        timestamp: 2,
        turnId: "turn-a",
        raw: {
          type: "tool.call",
          name: "freezone_emit_canvas_command",
          input: {
            canvas_id: "canvas-a",
            commands: [
              {
                type: "create_node",
                node_type: "imageGenNode",
                data: { prompt: "test image" },
              },
            ],
          },
        },
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    act(() => {
      window.dispatchEvent(new CustomEvent("freezone/canvas-command-approval", {
        detail: {
          canvasId: "canvas-a",
          turnId: "turn-a",
          bridgeKey: "bridge-a",
          envelopes: [
            {
              schema_version: "canvas_chat_commands.v1",
              commands: [
                {
                  type: "create_node",
                  node_type: "imageGenNode",
                  data: { prompt: "test image" },
                },
              ],
            },
          ],
          receivedAt: Date.now(),
        },
      }));
    });

    await waitFor(() => {
      expect(screen.getAllByText("待确认的画布操作")).toHaveLength(1);
    });
  });

  it("expires a persisted canvas command approval when no assistant message exists yet", async () => {
    superChatMocks.messages = [
      {
        id: "user-a",
        role: "user",
        text: "加个视频节点",
        displayName: "User",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
        raw: {
          ui_events: [
            {
              id: 1,
              type: "canvas_command_approval",
              turn_id: "turn-a",
              schema_version: "canvas_command_approval.v1",
              canvas_id: "canvas-a",
              bridge_key: "bridge-a",
              envelopes: [
                {
                  schema_version: "canvas_chat_commands.v1",
                  canvas_id: "canvas-a",
                  commands: [
                    {
                      type: "create_node",
                      node_type: "videoNode",
                      data: { title: "视频输入" },
                    },
                  ],
                },
              ],
              received_at: 2,
            },
          ],
        },
      } as ChatMessage,
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    fireEvent.click(await screen.findByRole("button", { name: "画布操作已取消" }));
    expect(screen.getByText("画布操作等待超时，已自动取消。")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "确认执行" })).not.toBeInTheDocument();
  });

  it("never applies a history delete approval without received_at in automatic mode", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(1_800_000_000_000);
    window.localStorage.setItem("freezone.canvasCommandExecutionMode", "auto_execute");
    const apply = vi.spyOn(canvasChatCommands, "applyCanvasChatCommandsAsync");
    const node: CanvasNode = {
      id: "video-a",
      type: "videoNode",
      position: { x: 0, y: 0 },
      data: { title: "保留的视频" },
    };
    useCanvasStore.getState().setCanvasData([node], []);
    superChatMocks.messages = [{
      id: "assistant-a",
      role: "assistant",
      text: "准备删除视频节点",
      timestamp: Date.now(),
      turnId: "turn-a",
      attachments: [],
      raw: {
        ui_events: [{
          id: 1,
          type: "canvas_command_approval",
          turn_id: "turn-a",
          schema_version: "canvas_command_approval.v1",
          canvas_id: "canvas-a",
          bridge_key: "bridge-a",
          envelopes: [{
            schema_version: "canvas_chat_commands.v1",
            canvas_id: "canvas-a",
            commands: [{ type: "delete_nodes", node_ids: ["video-a"] }],
          }],
        }],
      },
    }];

    try {
      render(<SuperChatPanel variant="freezone" canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([node], [], {
          canvasId: "canvas-a", selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />);

      expect(apply).not.toHaveBeenCalled();
      fireEvent.click(await screen.findByRole("button", { name: "画布操作已取消" }));
      expect(screen.getByText("画布操作等待超时，已自动取消。")).toBeInTheDocument();
      expect(apply).not.toHaveBeenCalled();
      expect(useCanvasStore.getState().nodes.map((item) => item.id)).toEqual(["video-a"]);
    } finally {
      apply.mockRestore();
    }
  });

  it("automatically cancels an expired persisted canvas command approval", async () => {
    superChatMocks.messages = [
      {
        id: "user-a",
        role: "user",
        text: "加个视频节点",
        displayName: "User",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
        raw: {
          ui_events: [
            {
              id: 1,
              type: "canvas_command_approval",
              turn_id: "turn-a",
              schema_version: "canvas_command_approval.v1",
              canvas_id: "canvas-a",
              bridge_key: "bridge-a",
              envelopes: [
                {
                  schema_version: "canvas_chat_commands.v1",
                  canvas_id: "canvas-a",
                  commands: [
                    {
                      type: "create_node",
                      node_type: "videoNode",
                      data: { title: "视频输入" },
                    },
                  ],
                },
              ],
              received_at: Date.now() - 301_000,
            },
          ],
        },
      } as ChatMessage,
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    await waitFor(() => {
      expect(screen.queryByText("待确认的画布操作")).not.toBeInTheDocument();
    });
    await waitFor(() => {
      expect(apiMocks.post).toHaveBeenCalledWith(
        "api/v1/chat/canvas-command-tool-result",
        expect.objectContaining({ json: expect.objectContaining({
          bridge_key: "bridge-a",
          canvas_apply_status: "cancelled_by_user",
          cancelled: true,
          errors: ["画布操作等待超时，已自动取消。"],
        }) }),
      );
    });
  });

  it("does not restore a persisted canvas command approval when a result already exists", async () => {
    superChatMocks.messages = [
      {
        id: "user-a",
        role: "user",
        text: "加个视频节点",
        displayName: "User",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
        raw: {
          ui_events: [
            {
              id: 1,
              type: "canvas_command_approval",
              turn_id: "turn-a",
              schema_version: "canvas_command_approval.v1",
              canvas_id: "canvas-a",
              bridge_key: "bridge-a",
              envelopes: [
                {
                  schema_version: "canvas_chat_commands.v1",
                  canvas_id: "canvas-a",
                  commands: [
                    {
                      type: "create_node",
                      node_type: "videoNode",
                      data: { title: "视频输入" },
                    },
                  ],
                },
              ],
              received_at: 2,
            },
            {
              id: 2,
              type: "canvas_command_result",
              turn_id: "turn-a",
              schema_version: "canvas_command_result.v1",
              canvas_id: "canvas-a",
              bridge_key: "bridge-a",
              result: {
                applied: 0,
                openedUiActions: 0,
                createdNodeIds: [],
                errors: ["画布操作已手动取消，没有应用到画布。"],
                commandResults: [
                  {
                    commandIndex: -1,
                    type: "validate",
                    status: "error",
                    label: "已取消",
                    error: "已取消画布操作",
                  },
                ],
              },
              received_at: 3,
              cancelled: true,
            },
          ],
        },
      } as ChatMessage,
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    await waitFor(() => expect(screen.queryByText("待确认的画布操作")).not.toBeInTheDocument());
  });

  it("starts an agent recovery turn instead of replaying a timed-out command", async () => {
    const envelopes = [
      {
        schema_version: "canvas_chat_commands.v1" as const,
        canvas_id: "canvas-a",
        commands: [
          {
            type: "create_node" as const,
            node_type: "imageGenNode" as const,
            data: { title: "恢复创建的图片节点", prompt: "test image" },
          },
        ],
      },
    ];
    superChatMocks.messages = [
      {
        id: "assistant-a",
        role: "assistant",
        text: "这轮操作没有收到虾导的有效回复，请稍后重试。",
        displayName: "Agent",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
        raw: {
          ui_events: [
            {
              id: 2,
              type: "canvas_command_result",
              turn_id: "turn-a",
              schema_version: "canvas_command_result.v1",
              canvas_id: "canvas-a",
              bridge_key: "bridge-a",
              envelopes,
              result: {
                applied: 0,
                openedUiActions: 0,
                createdNodeIds: [],
                errors: ["画布操作等待超时，已自动取消。"],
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
              received_at: 3,
              cancelled: true,
              cancel_reason: "timeout",
            },
          ],
        },
      } as ChatMessage,
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    expect(screen.queryByText("这轮操作没有收到虾导的有效回复，请稍后重试。")).not.toBeInTheDocument();
    // Expired approvals are expanded by default so recovery is immediately visible.
    expect(await screen.findByRole("button", { name: "重新执行" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "重新执行" }));

    await waitFor(() => {
      expect(superChatMocks.send).toHaveBeenCalledWith(
        expect.stringContaining("先核对已有节点和运行状态"), [], "重新检查并继续未完成的画布操作",
      );
      expect(useCanvasStore.getState().nodes).toHaveLength(0);
    });
  });

  it("reports cancelled canvas command approvals", async () => {
    superChatMocks.messages = [
      {
        id: "assistant-a",
        role: "assistant",
        text: "准备创建节点",
        displayName: "Agent",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    act(() => {
      window.dispatchEvent(new CustomEvent("freezone/canvas-command-approval", {
        detail: {
          canvasId: "canvas-a",
          turnId: "turn-a",
          bridgeKey: "bridge-a",
          envelopes: [
            {
              schema_version: "canvas_chat_commands.v1",
              commands: [
                {
                  type: "create_node",
                  node_type: "imageGenNode",
                  data: { prompt: "test image" },
                },
              ],
            },
          ],
          receivedAt: Date.now(),
        },
      }));
    });

    expect(await screen.findByText("待确认的画布操作")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "取消" }));

    await waitFor(() =>
      expect(apiMocks.post).toHaveBeenCalledWith("api/v1/chat/canvas-command-tool-result", expect.objectContaining({
        json: expect.objectContaining({
          bridge_key: "bridge-a",
          turn_id: "turn-a",
          canvas_apply_status: "cancelled_by_user",
          cancelled: true,
          errors: ["画布操作已手动取消，没有应用到画布。"],
        }),
      })),
    );
  });

  it("automatically cancels canvas command approvals after the countdown", async () => {
    superChatMocks.messages = [
      {
        id: "assistant-a",
        role: "assistant",
        text: "准备创建节点",
        displayName: "Agent",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    act(() => {
      window.dispatchEvent(new CustomEvent("freezone/canvas-command-approval", {
        detail: {
          canvasId: "canvas-a",
          turnId: "turn-a",
          bridgeKey: "bridge-a",
          envelopes: [
            {
              schema_version: "canvas_chat_commands.v1",
              commands: [
                {
                  type: "create_node",
                  node_type: "imageGenNode",
                  data: { prompt: "test image" },
                },
              ],
            },
          ],
          receivedAt: Date.now() - 301_000,
        },
      }));
    });

    await waitFor(() =>
      expect(apiMocks.post).toHaveBeenCalledWith("api/v1/chat/canvas-command-tool-result", expect.objectContaining({
        json: expect.objectContaining({
          bridge_key: "bridge-a",
          turn_id: "turn-a",
          canvas_apply_status: "cancelled_by_user",
          cancelled: true,
          errors: ["画布操作等待超时，已自动取消。"],
        }),
      })),
    );
  });

  it("shows a countdown before canvas approval buttons", async () => {
    superChatMocks.messages = [
      {
        id: "assistant-a",
        role: "assistant",
        text: "准备创建节点",
        displayName: "Agent",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    act(() => {
      window.dispatchEvent(new CustomEvent("freezone/canvas-command-approval", {
        detail: {
          canvasId: "canvas-a",
          turnId: "turn-a",
          bridgeKey: "bridge-a",
          envelopes: [
            {
              schema_version: "canvas_chat_commands.v1",
              commands: [
                {
                  type: "create_node",
                  node_type: "imageGenNode",
                  data: { prompt: "test image" },
                },
              ],
            },
          ],
          receivedAt: Date.now(),
        },
      }));
    });

    expect(await screen.findByText("待确认的画布操作")).toBeInTheDocument();
    expect(screen.getByText(/(?:299|300)s 后自动取消/)).toBeInTheDocument();
  });

  it("shows a cancelled feedback when a stale canvas approval remains in message parts", () => {
    superChatMocks.messages = [
      {
        id: "assistant-a",
        role: "assistant",
        text: "视频生成请求超时了，前端尚未返回结果。",
        displayName: "Agent",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
        parts: [
          {
            id: "part-text",
            type: "text",
            text: "视频生成请求超时了，前端尚未返回结果。",
          },
          {
            id: "canvas_approval:bridge:bridge-a:turn:turn-a",
            type: "canvas_approval",
            event: {
              id: "bridge:bridge-a:turn:turn-a",
              key: "bridge:bridge-a:turn:turn-a",
              messageId: "assistant-a",
              turnId: "turn-a",
              bridgeKey: "bridge-a",
              agentId: null,
              receivedAt: Date.now() - 31_000,
              autoExpires: true,
              expiresAt: Date.now() - 1_000,
              commandCount: 1,
              envelopes: [
                {
                  schema_version: "canvas_chat_commands.v1",
                  commands: [
                    {
                      type: "run_node_action",
                      node_id: "video-node-a",
                      action: "generate_video",
                    },
                  ],
                },
              ],
              plans: [
                {
                  type: "run_node_action",
                  label: "生成视频",
                  primary: "video-node-a",
                  details: [],
                  nodeId: "video-node-a",
                  action: "generate_video",
                },
              ],
            },
          },
        ],
      } as ChatMessage,
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    expect(screen.getByText("视频生成请求超时了，前端尚未返回结果。")).toBeInTheDocument();
    expect(screen.queryByText("待确认的画布操作")).not.toBeInTheDocument();
    expect(
      screen.getByText("画布操作因等待超时已取消，没有应用到画布。"),
    ).toBeInTheDocument();
  });

  it("renders Freezone tool calls as activity cards", async () => {
    superChatMocks.showToolEvents = true;
    superChatMocks.messages = [
      {
        id: "tool-a",
        role: "tool",
        text: "freezone_create_node",
        displayName: "Tool",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
        raw: {
          type: "tool.call",
          name: "freezone_create_node",
          input: { project_id: "project-a", canvas_id: "canvas-a" },
        },
      } as ChatMessage,
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    expect(await screen.findByText("创建节点")).toBeInTheDocument();
    expect(screen.getByText("进行中")).toBeInTheDocument();
    expect(screen.getByText("项目：project-a")).toBeInTheDocument();
  });

  it("hides protocol narration when a canvas command approval is shown", async () => {
    superChatMocks.messages = [
      {
        id: "assistant-a",
        role: "assistant",
        text: "canvas_chat_commands.v1\n{\"commands\":[]}",
        displayName: "Agent",
        timestamp: Date.now(),
        turnId: "turn-a",
        attachments: [],
      },
    ];

    render(
      <SuperChatPanel
        variant="freezone"
        canvasId="canvas-a"
        currentCanvasSelection={[]}
        currentCanvasOntologyContext={buildCanvasOntologyContext([], [], {
          canvasId: "canvas-a",
          selectedNodeIds: [],
        })}
        pendingAttachments={[]}
      />,
    );

    act(() => {
      window.dispatchEvent(new CustomEvent("freezone/canvas-command-approval", {
        detail: {
          canvasId: "canvas-a",
          turnId: "turn-a",
          bridgeKey: "bridge-a",
          envelopes: [
            {
              schema_version: "canvas_chat_commands.v1",
              commands: [
                {
                  type: "create_node",
                  node_type: "imageGenNode",
                  data: { prompt: "test image" },
                },
              ],
            },
          ],
          receivedAt: Date.now(),
        },
      }));
    });

    expect(await screen.findByText("待确认的画布操作")).toBeInTheDocument();
    expect(screen.queryByText(/canvas_chat_commands\.v1/)).not.toBeInTheDocument();
  });
});

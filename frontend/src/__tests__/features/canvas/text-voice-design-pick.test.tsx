// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { CANVAS_NODE_TYPES } from "@/features/canvas/domain/canvasNodes";
import { TextAnnotationNode } from "@/features/canvas/nodes/TextAnnotationNode";
import { useCanvasStore } from "@/stores/canvasStore";

vi.mock("@xyflow/react", async () => {
  const actual = await vi.importActual<typeof import("@xyflow/react")>(
    "@xyflow/react",
  );
  return {
    ...actual,
    Handle: () => <div />,
    useReactFlow: () => ({
      getNode: () => null,
      getInternalNode: () => null,
      setCenter: vi.fn(),
    }),
  };
});

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock("@/features/canvas/ui/NodeHeader", () => ({
  NODE_HEADER_FLOATING_POSITION_CLASS: "",
  NodeHeader: () => <div />,
}));

vi.mock("@/features/canvas/ui/NodeResizeHandle", () => ({
  NodeResizeHandle: () => <div />,
}));

vi.mock("@/features/canvas/ui/ProviderModelPicker", () => ({
  ProviderModelPicker: () => <div />,
}));

vi.mock("@/lib/queries/generation-credit-cost", () => ({
  useGenerationCreditCost: () => ({ data: null, error: null }),
}));

vi.mock("@/lib/model-task-access", () => ({
  useModelTaskAccess: () => ({ blocked: false, denialReason: null, message: null }),
}));

vi.mock("@/features/canvas/application/useNodeGenerationTaskState", () => ({
  useNodeGenerationTaskState: () => ({ isGenerating: false }),
}));

it("点「文生音色」：派生文生音色组，文本节点直接变成输入框", () => {
  useCanvasStore.getState().setCanvasData(
    [
      {
        id: "text-1",
        type: CANVAS_NODE_TYPES.textAnnotation,
        position: { x: 0, y: 0 },
        data: { content: "" },
      },
    ],
    [],
  );
  const view = render(
    <TextAnnotationNode
      id="text-1"
      type={CANVAS_NODE_TYPES.textAnnotation}
      data={{ content: "" }}
      selected
      dragging={false}
      draggable
      selectable
      deletable
      zIndex={0}
      isConnectable
      positionAbsoluteX={0}
      positionAbsoluteY={0}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "node.textNode.modes.textToVoiceDesign" }));

  const state = useCanvasStore.getState();
  const textNode = state.nodes.find((node) => node.id === "text-1");
  expect(textNode?.data).toMatchObject({ mode: "writing", pickerDismissed: true });
  const audio = state.nodes.find((node) => node.type === CANVAS_NODE_TYPES.audio);
  expect(audio?.data).toMatchObject({ audioKind: "speech", voiceDesignOpen: true });
  expect(state.nodes.find((node) => node.type === CANVAS_NODE_TYPES.group)?.data).toMatchObject({
    label: "node.textNode.group.textToVoiceDesign",
  });

  view.rerender(
    <TextAnnotationNode
      id="text-1"
      type={CANVAS_NODE_TYPES.textAnnotation}
      data={textNode!.data as never}
      selected
      dragging={false}
      draggable
      selectable
      deletable
      zIndex={0}
      isConnectable
      positionAbsoluteX={0}
      positionAbsoluteY={0}
    />,
  );
  // 选项列表消失，节点本体就是正文输入框。
  expect(screen.queryByRole("button", { name: "node.textNode.modes.writing" })).toBeNull();
  expect(view.container.querySelector("textarea.nowheel")).toBeTruthy();
});

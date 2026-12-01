// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { expect, it } from "vitest";

import { useCanvasStore } from "@/stores/canvasStore";
import { CANVAS_NODE_TYPES } from "@/features/canvas/domain/canvasNodes";

it("删除组（工具条「删除」）：组框和组内节点、组内连线一起删掉，可撤销", () => {
  useCanvasStore.getState().setCanvasData(
    [
      { id: "txt", type: CANVAS_NODE_TYPES.textAnnotation, position: { x: 0, y: 0 }, data: { content: "" } },
      { id: "aud", type: CANVAS_NODE_TYPES.audio, position: { x: 600, y: 0 }, data: { audioUrl: null } },
      { id: "other", type: CANVAS_NODE_TYPES.textAnnotation, position: { x: 0, y: 900 }, data: { content: "" } },
    ],
    [{ id: "e", source: "txt", target: "aud" }],
  );
  const groupId = useCanvasStore.getState().groupNodes(["txt", "aud"], { label: "文生音色组" })!;
  expect(groupId).toBeTruthy();

  useCanvasStore.getState().deleteNodes([groupId]);
  const after = useCanvasStore.getState();
  expect(after.nodes.map((n) => n.id)).toEqual(["other"]);
  expect(after.edges).toHaveLength(0);

  useCanvasStore.getState().undo();
  const restored = useCanvasStore.getState().nodes.map((n) => n.id).sort();
  expect(restored).toEqual([groupId, "aud", "other", "txt"].sort());
});

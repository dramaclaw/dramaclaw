// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { CANVAS_NODE_TYPES } from "@/features/canvas/domain/canvasNodes";
import { getDownstreamSpawnTypes } from "@/features/canvas/domain/nodeRegistry";
import { NodeSelectionMenu } from "@/features/canvas/NodeSelectionMenu";

const translations: Record<string, string> = {
  "node.menu.sectionAddNode": "添加节点",
  "node.menu.sectionAddResource": "添加资源",
  "node.menu.sectionSkillNode": "技能节点",
  "node.menu.uploadImage": "上传资源",
  "node.menu.image": "图片",
  "node.menu.aiImageGeneration": "AI 图片",
  "node.menu.storyboard": "分格抽取结果",
  "node.menu.storyboardGen": "多版本宫格",
  "node.menu.beatContext": "镜头上下文",
  "node.menu.textAnnotation": "文本",
  "node.menu.video": "视频",
  "node.menu.audio": "音频",
  "node.menu.videoStory": "视频故事",
  "node.menu.videoCompose": "视频合成",
  "node.menu.script": "脚本",
  "node.menu.pano360Viewer": "360° 全景",
  "node.menu.threeDWorld": "3D 世界",
  "node.menu.videoBreakdown": "逐帧拉片",
  "node.displayName.videoVoiceNode": "视频配音",
  "node.displayName.videoDubNode": "视频翻配",
  "node.displayName.audioStemNode": "音轨分离",
  "canvas.nodeMenu.referenceGenerate": "引用该节点生成",
};

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => translations[key] ?? key,
  }),
}));

describe("NodeSelectionMenu", () => {
  it.each([
    [CANVAS_NODE_TYPES.video, "视频配音", CANVAS_NODE_TYPES.videoVoice, "音轨分离"],
    [CANVAS_NODE_TYPES.video, "视频翻配", CANVAS_NODE_TYPES.dubbing, "音轨分离"],
    [CANVAS_NODE_TYPES.audio, "音轨分离", CANVAS_NODE_TYPES.separation, "视频翻配"],
    [CANVAS_NODE_TYPES.audio, "视频配音", CANVAS_NODE_TYPES.videoVoice, "视频翻配"],
  ] as const)("selects the compatible %s → %s action", async (source, label, target, excluded) => {
    const onSelect = vi.fn();
    render(<NodeSelectionMenu position={{ x: 12, y: 16 }}
      allowedTypes={getDownstreamSpawnTypes(source)} onSelect={onSelect} onClose={vi.fn()} />);

    expect(screen.getByText("引用该节点生成")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: excluded })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: label }), { clientX: 12, clientY: 16 });
    await waitFor(() => expect(onSelect).toHaveBeenCalledWith(target, { x: 12, y: 16 }));
  });

  it("shows standalone shot context in the add-node menu", () => {
    render(
      <NodeSelectionMenu
        position={{ x: 12, y: 16 }}
        onSelect={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByText("镜头上下文")).toBeInTheDocument();
  });

  it("keeps hover feedback immediate", () => {
    render(
      <NodeSelectionMenu
        position={{ x: 12, y: 16 }}
        onSelect={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    for (const button of screen.getAllByRole("button")) {
      expect(button.style.transitionDelay).toBe("");
    }
  });

  it("offers 逐帧拉片 when dragging a line out of a video node", () => {
    // 「引用该节点生成」的条目是手写的，白名单放行了但这里漏写条目的类型会被静默
    // 吞掉 —— 从真实的下游候选喂进去，漏项就在这里红。
    const allowedTypes = getDownstreamSpawnTypes(CANVAS_NODE_TYPES.video);
    expect(allowedTypes).toContain(CANVAS_NODE_TYPES.videoBreakdown);

    render(
      <NodeSelectionMenu
        position={{ x: 12, y: 16 }}
        allowedTypes={allowedTypes}
        onSelect={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByText("引用该节点生成")).toBeInTheDocument();
    expect(screen.getByText("逐帧拉片")).toBeInTheDocument();
  });
});

// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useTranslation } from "react-i18next";
import {
  Camera,
  FileText,
  Gamepad2,
  Megaphone,
  Film,
  Globe,
  Image,
  LayoutGrid,
  Music,
  Orbit,
  ScanSearch,
  Sparkles,
  Type,
  Upload,
  Video,
  type LucideIcon,
} from "lucide-react";

import {
  CANVAS_NODE_TYPES,
  type CanvasNodeType,
} from "@/features/canvas/domain/canvasNodes";
import { canvasCreationActions, nodeCatalog } from "@/features/canvas/application/nodeCatalog";
import type { MenuIconKey } from "@/features/canvas/domain/nodeRegistry";
import { canvasEventBus } from "@/features/canvas/application/canvasServices";

export const canvasMenuIconMap: Record<MenuIconKey | "gamepad" | "megaphone", LucideIcon> = {
  gamepad: Gamepad2,
  megaphone: Megaphone,
  upload: Upload,
  sparkles: Sparkles,
  layout: LayoutGrid,
  text: Type,
  video: Video,
  audio: Music,
  script: FileText,
  pano360: Globe,
  threeDWorld: Orbit,
  videoCompose: Film,
  previz: Camera,
  videoBreakdown: ScanSearch,
};

// 可直接创建画布节点的类型及其菜单顺序：按功能使用频率排列，高频节点在前。
// 新增普通节点仍在这里登记。
// 互动影游、互动广告属于打开虾导的创作动作，不是 CanvasNodeType，配置在 nodeCatalog.ts
// 的 canvasCreationActions 中，由下方 CANVAS_ADD_MENU_ENTRIES 合并到同一个菜单。
export const CANVAS_ADD_NODE_TYPES: readonly CanvasNodeType[] = [
  CANVAS_NODE_TYPES.imageGen,
  CANVAS_NODE_TYPES.video,
  CANVAS_NODE_TYPES.textAnnotation,
  CANVAS_NODE_TYPES.videoCompose,
  CANVAS_NODE_TYPES.videoBreakdown,
  CANVAS_NODE_TYPES.previz,
  CANVAS_NODE_TYPES.audio,
  CANVAS_NODE_TYPES.upload,
];

// 低频/辅助节点排在创作动作之后，让前两行留给高频节点和创作入口。
const CANVAS_ADD_TRAILING_NODE_TYPES: readonly CanvasNodeType[] = [
  CANVAS_NODE_TYPES.beatContext,
  CANVAS_NODE_TYPES.script,
  CANVAS_NODE_TYPES.pano360Viewer,
  CANVAS_NODE_TYPES.threeDWorld,
  CANVAS_NODE_TYPES.htmlArtifact,
];

const nodeMenuEntry = (type: CanvasNodeType) => {
  const definition = nodeCatalog.getDefinition(type);
  return definition ? [{ ...definition, id: type, entryType: "node" as const }] : [];
};

export const AUDIO_TASK_MENU_ENTRIES = [
  CANVAS_NODE_TYPES.videoVoice,
  CANVAS_NODE_TYPES.dubbing,
  CANVAS_NODE_TYPES.separation,
].flatMap(nodeMenuEntry);

// 完整的「添加节点」菜单：高频节点 → 创作动作 → 低频/辅助节点，共用按钮渲染与样式。
// entryType 区分点击行为：node 走节点创建，action 发事件交给虾导处理。
const CANVAS_ADD_MENU_ENTRIES = [
  ...CANVAS_ADD_NODE_TYPES.flatMap(nodeMenuEntry),
  ...canvasCreationActions.map((action) => ({ ...action, entryType: "action" as const })),
  ...CANVAS_ADD_TRAILING_NODE_TYPES.flatMap(nodeMenuEntry),
];

export const CANVAS_MENU_ICON_CELL_CLASS =
  "flex min-w-[58px] max-w-[96px] flex-col items-center gap-1.5 rounded-xl px-2.5 py-2 text-center transition-colors";

export const CANVAS_MENU_ROW_CLASS =
  "flex w-full items-center gap-3 rounded-xl py-2 pl-[17px] pr-2 text-left transition-colors";

interface CanvasMenuSectionHeaderProps {
  label: string;
  className?: string;
}

export function CanvasMenuSectionHeader({
  label,
  className = "",
}: CanvasMenuSectionHeaderProps) {
  return (
    <div className={`text-[15px] font-semibold leading-none text-white/62 ${className}`}>
      {label}
    </div>
  );
}

interface CanvasAddNodeGridProps {
  onActionSelected?: () => void;
  onSelectNode: (type: CanvasNodeType, clientPosition?: { x: number; y: number }) => void;
  onItemPointerEnter?: () => void;
}

export function CanvasAddNodeGrid({
  onActionSelected,
  onSelectNode,
  onItemPointerEnter,
}: CanvasAddNodeGridProps) {
  const { t } = useTranslation();

  const renderEntry = (definition: (typeof CANVAS_ADD_MENU_ENTRIES)[number], singleLine = false) => {
    const Icon = canvasMenuIconMap[definition.menuIcon] ?? Image;
    const label = t(definition.menuLabelKey);
    return (
      <button
        key={definition.id}
        type="button"
        title={singleLine ? label : undefined}
        onMouseEnter={onItemPointerEnter}
        className="flex w-full min-w-0 flex-col items-center gap-1.5 rounded-xl py-2 text-center transition-colors hover:bg-white/[0.075]"
        onClick={(event) => {
          if (definition.entryType === "node") {
            onSelectNode(definition.type, { x: event.clientX, y: event.clientY });
          } else {
            // 创作入口只分发意图；聊天状态由 FreezoneShell 统一处理，不调用节点工厂。
            onActionSelected?.();
            canvasEventBus.publish("freezone/start-creation", { actionId: definition.id });
          }
        }}
      >
        <div className="flex h-10 w-10 items-center justify-center rounded-full bg-cyan-300/[0.12]">
          <Icon className="h-4 w-4 text-cyan-200" />
        </div>
        <span className={`w-full text-[13px] leading-5 text-white/82 ${singleLine ? "truncate" : "line-clamp-2 break-words"}`}>
          {label}
        </span>
      </button>
    );
  };

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-5 justify-items-center gap-x-3 gap-y-5">
        {CANVAS_ADD_MENU_ENTRIES.map((definition) => renderEntry(definition))}
      </div>
      <div className="space-y-4 pt-1">
        <CanvasMenuSectionHeader label={t("audioTasks.section")} />
        <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,6.5rem),1fr))] gap-x-3 gap-y-2">
          {AUDIO_TASK_MENU_ENTRIES.map((definition) => renderEntry(definition, true))}
        </div>
      </div>
    </div>
  );
}

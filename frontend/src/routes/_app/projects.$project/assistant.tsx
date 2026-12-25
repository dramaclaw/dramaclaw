// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { createFileRoute } from "@tanstack/react-router";
import { lazy } from "react";

import { SuperChatPanel } from "@/features/superchat/superchat-panel";

const MotionPreview = import.meta.env.DEV
  ? lazy(() => import("@/features/superchat/director-status-preview"))
  : undefined;

function ProjectAssistantPage() {
  return (
    <div className="h-full min-h-0 overflow-hidden bg-background">
      <SuperChatPanel directorStatus={MotionPreview} />
    </div>
  );
}

export const Route = createFileRoute("/_app/projects/$project/assistant")({
  component: ProjectAssistantPage,
});

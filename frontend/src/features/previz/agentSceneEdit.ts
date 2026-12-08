// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab

/**
 * 把 Agent 的 `sceneEdit` 落到一个预演台节点上。
 *
 * 与白模落地（`blockoutLanding.ts`）同一个分岔：编辑器正开着这个节点时，真相在编辑器的
 * store 里——直接写 `node.data.scene` 会被下一次自动保存原样盖回去，所以要走 store，
 * 顺带得到一步撤销。其余情形从节点数据读、改、写回。
 */
import { planNodeAgentScenePatch, setNodeAgentSceneReader } from './agentScenePlanning';
import type { NodeScenePatch } from './nodeScene';
import type { PrevizScene } from './domain/scene';
import { clipById } from './domain/timeline';
import { usePrevizStore } from './store';

setNodeAgentSceneReader((nodeId) => {
  const store = usePrevizStore.getState();
  return store.editingNodeId === nodeId ? store.scene : undefined;
});

/** 执行编辑并返回要写回节点的补丁；不能执行时抛错，由命令执行器记成这条命令失败。 */
export function landNodeAgentSceneEdit(
  nodeId: string,
  nodeData: Record<string, unknown>,
  edit: unknown,
): NodeScenePatch {
  const result = planNodeAgentScenePatch(nodeId, nodeData, edit);

  if (usePrevizStore.getState().editingNodeId === nodeId) adoptEditorScene(result.scene);
  return result.patch;
}

/**
 * 把一份已经写进节点的场景接进打开着的编辑器：算一步撤销，清掉指向已删除对象、片段的
 * 会话状态，并记作已保存（节点里已经是这一份了）。Agent 在浏览器里落地、以及服务端写入
 * 后编辑器发现节点场景变了，都走这里。
 */
export function adoptEditorScene(next: PrevizScene): void {
  const store = usePrevizStore.getState();
  const kept = new Set(next.objects.map((object) => object.id));
  const removed = (id: string | null) => id !== null && !kept.has(id);
  const activeCameraRemoved = removed(store.activeCameraId);
  store.applyScene(next);
  usePrevizStore.setState({
    selectedObjectId: removed(store.selectedObjectId) ? null : store.selectedObjectId,
    activeCameraId: activeCameraRemoved ? null : store.activeCameraId,
    // 手动监看的那台没了：把监看交还给镜头轨，与 `removeObject` 同一个处理。
    monitorFollowsProgram: activeCameraRemoved ? true : store.monitorFollowsProgram,
    // 选中的片段被删掉了：属性面板不该继续指着一条不存在的片段。
    selectedClipId:
      store.selectedClipId !== null && !clipById(next, store.selectedClipId) ? null : store.selectedClipId,
  });
  // 时间轴被改短到播放头以内时把播放头拽回来，与 `setDurationFrames` 同一个理由。
  if (store.timelineFrame > next.settings.durationFrames) {
    usePrevizStore.getState().setTimelineFrame(next.settings.durationFrames);
  }
  usePrevizStore.getState().markSaved();
}

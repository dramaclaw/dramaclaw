// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { createContext } from 'react';
import { getFreezoneCanvas } from '@/api/canvas';
import { copyFreezoneAssets } from '@/api/ops';
import { toCopyableAsset } from '@/features/canvas/application/crossProjectAssets';
import { CANVAS_NODE_TYPES, type CanvasNode, type CanvasNodeType } from '@/features/canvas/domain/canvasNodes';
import { inheritMainlineFields } from '@/features/canvas/domain/inheritMainlineFields';
import { uuidGenerator } from '@/features/canvas/infrastructure/idGenerator';
import { createHtmlArtifact, readHtmlArtifact } from '@/features/html-artifacts/api';
import type { CanvasEdge } from '@/stores/canvasStore';
import { captureFreezoneCanvasScope } from './canvasSyncRuntime';

export const OtherCanvasContext = createContext<{
  current: string;
  collapsed?: boolean;
  locate: (canvas: string, node: string) => void;
} | null>(null);

export const OTHER_CANVAS_MIME = 'application/x-dramaclaw-canvas-node';

export function isCanvasNode(value: unknown): value is CanvasNode & { type: CanvasNodeType } {
  const node = value as CanvasNode | null;
  return Boolean(node?.id && node.data && node.type && Object.values(CANVAS_NODE_TYPES).includes(node.type));
}

// 快照不再受主线管理，后续刷新或移除同名投影时也不能回收它。
function detachProjection<T extends Record<string, unknown>>(data: T): T {
  const copy = inheritMainlineFields(null, data);
  delete copy.source_projection_key;
  delete copy.projection_archived;
  return copy;
}

// 上传、生成和已物化的库文件有独占路径。主线槽位等可覆盖的文件才需要另存。
async function freezeMedia(project: string, nodes: CanvasNode[]) {
  const refs = new Map<string, Array<(url: string) => void>>();
  function visit(data: object, field = '') {
    for (const [key, value] of Object.entries(data)) {
      const name = Array.isArray(data) ? field : key;
      if (value && typeof value === 'object') {
        visit(value, name);
      } else if (typeof value === 'string' && /(?:urls?|generationBatch)$/i.test(name)) {
        const asset = toCopyableAsset(value);
        if (!asset) continue;
        if (asset.project !== project) throw new Error('Foreign project');
        if (/\/freezone\/_(?:uploads|outputs|oss)\//.test(asset.source.split('?')[0])) continue;
        const setters = refs.get(asset.source) ?? [];
        setters.push((url: string) => { (data as Record<string, string>)[key] = url; });
        refs.set(asset.source, setters);
      }
    }
  }
  for (const node of nodes) visit(node.data);
  const sources = [...refs.keys()];
  for (let i = 0; i < sources.length; i += 64) {
    const batch = sources.slice(i, i + 64);
    const { mapping } = await copyFreezoneAssets(project, batch, true);
    for (const source of batch) {
      if (!mapping[source]) throw new Error('Media unavailable');
      refs.get(source)?.forEach((set) => set(mapping[source]));
    }
  }
}

/** 拖拽仅传定位信息。放下时重新读取已授权的版本，绝不直接导入拖拽载荷中的节点。 */
export async function prepareOtherCanvasDrop(
  raw: string, project: string, current: string, position: CanvasNode['position'],
) {
  const ref = JSON.parse(raw);
  if (ref.project !== project || !ref.canvas || typeof ref.canvas !== 'string' || ref.canvas === current ||
      !ref.node || typeof ref.node !== 'string') throw new Error('Invalid canvas reference');
  const valid = captureFreezoneCanvasScope(project, current);
  if (!valid()) return null;
  const source = await getFreezoneCanvas(project, ref.canvas);
  if (!valid()) return null;
  if (source.revision !== ref.revision || (source.project_id && source.project_id !== project) ||
      (source.canvas_id && source.canvas_id !== ref.canvas)) throw new Error('Stale canvas');
  const available = source.nodes.filter(isCanvasNode);
  const root = available.find((node) => node.id === ref.node);
  if (!root) throw new Error('Missing node');

  // 组内相对坐标与连线保留；单独拖动子节点时，脱离原组。
  const ids = new Map<string, string>();
  const children = new Map<string, typeof available>();
  for (const node of available) {
    if (!node.parentId) continue;
    const siblings = children.get(node.parentId) ?? [];
    siblings.push(node);
    children.set(node.parentId, siblings);
  }
  const queue = [root];
  const nodes: CanvasNode[] = [];
  for (const item of queue) {
    if (ids.has(item.id)) continue;
    const node = structuredClone(item);
    node.id = uuidGenerator.next();
    ids.set(item.id, node.id);
    node.selected = node.dragging = false;
    if (item === root) {
      node.position = position;
      delete node.parentId;
      delete node.extent;
      delete node.hidden;
    } else {
      node.parentId = ids.get(item.parentId!);
    }
    node.data = detachProjection(node.data);
    const data = node.data as Record<string, unknown>;
    if (!data.imageUrl && data.committed_slot_url) data.imageUrl = data.committed_slot_url;
    for (const key of ['slot_target', '__freezone_source', 'mainline_context', 'committed_slot_url',
      'isGenerating', 'isUploading', 'generationOwner', 'generationRunId', 'generationStartedAt',
      'generationJobId', 'generationTaskKey', 'generationTaskType', 'generationTaskJobId',
      'workflowActionRunning', 'workflowActionStartedAt', 'videoReceiptPendingJobId',
      'isAnalyzing', 'analysisStartedAt', 'isSeparatingAv', 'isBreakingDown',
      'taskKey', 'audioTaskKey', 'skillRunId', 'skillIdempotencyKey']) {
      delete data[key];
    }
    nodes.push(node);
    queue.push(...(children.get(item.id) ?? []));
  }
  // 组内上游可以排在下游之后，等新 ID 全部确定再重写引用。
  for (const { data } of nodes) {
    if (Array.isArray(data.referenceOrder)) {
      data.referenceOrder = data.referenceOrder.flatMap(id => ids.has(id) ? [ids.get(id)!] : []);
    }
    for (const key of ['continuitySourceNodeId', 'sourceNodeId']) {
      const source = data[key];
      if (typeof source === 'string') data[key] = ids.get(source);
    }
  }
  const edges = (source.edges as CanvasEdge[])
    .filter((edge) => ids.has(edge.source) && ids.has(edge.target))
    .map((edge) => {
      const copy = structuredClone(edge);
      if (copy.data) copy.data = detachProjection(copy.data);
      return { ...copy, id: uuidGenerator.next(), selected: false,
        source: ids.get(edge.source)!, target: ids.get(edge.target)! };
    });
  await freezeMedia(project, nodes);
  // HTML 草稿和历史由 artifactId 标识，只换节点 ID 仍会编辑源页面。
  for (const { id, type, data } of nodes) {
    if (type !== CANVAS_NODE_TYPES.htmlArtifact || typeof data.artifactId !== 'string' || !data.artifactId) continue;
    if (!valid()) return null;
    const version = typeof data.artifactVersion === 'number' ? data.artifactVersion : undefined;
    const page = await readHtmlArtifact(project, data.artifactId, version);
    if (!valid()) return null;
    const copy = await createHtmlArtifact(project, page.title, page.html, `html-node:${current}:${id}`);
    if (!copy.id || copy.id === data.artifactId) throw new Error('HTML copy unavailable');
    data.artifactId = copy.id;
    data.artifactVersion = copy.version;
    for (const key of Object.keys(data)) {
      if (key.startsWith('htmlGeneration') || key === 'htmlSelectionToken') delete data[key];
    }
  }
  return valid() ? { nodes, edges } : null;
}

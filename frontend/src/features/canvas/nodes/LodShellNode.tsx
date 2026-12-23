// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
/**
 * 画布低缩放档（zoom < LOW_DETAIL_ZOOM_THRESHOLD）的节点轻量外壳。
 *
 * 为什么存在：实测（300 节点 / zoom 0.1）快速平移只有 ~20fps，且主线程时间不在
 * JS、不在绘制（图片全部隐藏帧率不变、节点整体 visibility:hidden 也不变），而在
 * 「每帧 transform 变更后，渲染管线要遍历移动子树下全部 ~13.5k 个活元素」——成本
 * 与渲染树规模成正比，与画什么无关。把每个节点的 ~45 个元素换成这里的 ~4 个后，
 * 同一画布实测回到满帧（75fps）。
 *
 * 为什么是「替换渲染」而不是 CSS content-visibility：挂载时就处于隐藏态的节点，
 * React Flow 首测会把 handle 的 getBoundingClientRect 全零写成「存在但错误」的
 * handleBounds（@xyflow/system getHandleBounds），边会集体锚到视口左上角且永不
 * 自愈（ResizeObserver 只看根盒子尺寸）。shell 渲染的是真实 <Handle>，位置与完整
 * 组件完全一致（Left/Right + 垂直居中，id 恒为 'target'/'source'，全局 CSS 本来
 * 就 opacity:0），首测天然正确，跨档切换也无需强制重测。
 *
 * 豁免见 [[canvasLod]] 的 LOD_SHELL_EXEMPT_TYPES 与媒体活跃信号。
 */
import {
  memo,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
  type ComponentType,
  type CSSProperties,
} from 'react';
import { Handle, Position, useStore, type NodeProps } from '@xyflow/react';

import {
  LOD_SHELL_EXEMPT_TYPES,
  isCanvasGestureActive,
  isCanvasHydrateBurstActive,
  isLowDetailZoom,
  isNodeMediaActive,
  requestShellUpgrade,
} from '@/features/canvas/application/canvasLod';
import { useCanvasStore } from '@/stores/canvasStore';
import { ReferencePickNodeOverlay } from '@/features/canvas/ui/ReferencePickNodeOverlay';
import { AssetMigrationNodeOverlay } from '@/features/canvas/ui/AssetMigrationNodeOverlay';
import { ForeignMediaNodeOverlay } from '@/features/canvas/ui/ForeignMediaNodeOverlay';
import {
  getLodStill,
  requestLodStill,
  subscribeLodStills,
} from '@/features/canvas/application/videoFrameCapture';
import { resolveImageDisplayUrl } from '@/features/canvas/application/imageData';
import { useNodeBodyVariant } from '@/features/canvas/hooks/useNodeBodyVariantBudget';
import { withMediaVariant, type MediaVariant } from '@/lib/media-url';
import {
  nodeHasSourceHandle,
  nodeHasTargetHandle,
} from '@/features/canvas/domain/nodeRegistry';
import type { CanvasNodeType } from '@/features/canvas/domain/canvasNodes';

/**
 * 未测量且未显式设尺寸的节点（首屏恢复在低缩放档、且从未被渲染过）的兜底尺寸。
 * 与各组件的 DEFAULT_WIDTH/HEIGHT 对齐；只影响首帧盒子大小，放大跨档后完整组件
 * 渲染会触发 ResizeObserver 重测自动纠正。
 */
// 导出只为让测试上棘轮：新增节点类型要么在这里登记尺寸，要么进 LOD 豁免名单，
// 漏了就会拿 400×300 的通用兜底，首屏低缩放下盒子明显不对。
export const SHELL_FALLBACK_SIZES: Partial<Record<string, { width: number; height: number }>> = {
  vectorSvgNode: { width: 360, height: 192 },
  animatedGifNode: { width: 360, height: 192 },
  htmlArtifactNode: { width: 384, height: 226 },
  uploadNode: { width: 320, height: 350 },
  imageNode: { width: 580, height: 360 },
  imageGenNode: { width: 580, height: 360 },
  exportImageNode: { width: 533, height: 300 },
  videoNode: { width: 580, height: 380 },
  textAnnotationNode: { width: 440, height: 320 },
  scriptNode: { width: 480, height: 320 },
  audioNode: { width: 480, height: 210 },
  audioStemNode: { width: 352, height: 220 },
  videoVoiceNode: { width: 352, height: 220 },
  videoDubNode: { width: 352, height: 220 },
  videoStoryNode: { width: 720, height: 360 },
  videoComposeNode: { width: 360, height: 220 },
  videoBreakdownNode: { width: 300, height: 292 },
  pano360ViewerNode: { width: 900, height: 540 },
  threeDWorldNode: { width: 340, height: 210 },
  // 与 PrevizNode.tsx 的 NODE_WIDTH / NODE_HEIGHT 一致；改那两个数必须同步改这里，
  // 对不上只会在低缩放档看到盒子尺寸跳变，没有任何测试会因此变红。
  previzNode: { width: 360, height: 220 },
  storyboardNode: { width: 800, height: 600 },
  storyboardGenNode: { width: 800, height: 600 },
  styleNode: { width: 220, height: 124 },
};

const DEFAULT_SHELL_SIZE = { width: 400, height: 300 };

type ShellData = {
  imageUrl?: string | null;
  previewImageUrl?: string | null;
  referenceImageUrl?: string | null;
  videoUrl?: string | null;
  isGenerating?: boolean;
  isUploading?: boolean;
};

/**
 * shell 里的图喂哪一档变体，按这一格实际要多少设备像素来挑。
 *
 * shell 只在 zoom < 0.35 出现，此时最宽的节点（900px）也只占屏幕 315 CSS px，
 * 常见的 imageNode 更是 203 px；而这一档恰恰是节点最多的时候——一屏几十上百
 * 个。解码成本只看源图像素数，所以原图在这里是纯浪费：一张 5504x3072 要付
 * 16.9MP，换成 320px 变体是 0.06MP。
 *
 * 前端只请求生产会预热的 320px thumb。超过预算的节点主体会使用原图；LOD shell
 * 仍固定回落 thumb，因为它只在低缩放、大量节点同时出现时使用，避免同时解码几十
 * 上百张完整原图。
 *
 * 变体不适用时（blob: 预览、遗留路径、抓帧 data:）withMediaVariant 原样返回，
 * 行为与改动前一致。shell 不接 onLoad、不测尺寸、不进查看器/导出，所以这里
 * 没有节点主体那套「先知道真实尺寸才能换」的顾虑。
 */
function resolveShellImage(
  type: string,
  data: ShellData,
  variant: MediaVariant,
): string | null {
  const pick = (...candidates: Array<string | null | undefined>) => {
    for (const c of candidates) {
      if (c) return withMediaVariant(resolveImageDisplayUrl(c), variant);
    }
    return null;
  };
  switch (type) {
    case 'imageGenNode':
      return pick(data.imageUrl, data.previewImageUrl, data.referenceImageUrl);
    case 'uploadNode':
    case 'imageNode':
    case 'exportImageNode':
      return pick(data.imageUrl, data.previewImageUrl);
    case 'videoNode':
      // 优先离屏抓帧的静态首帧（见 videoFrameCapture），没有再回落封面字段。
      return null; // 视频走 lodStill 订阅，在组件里处理
    default:
      return pick(data.previewImageUrl);
  }
}

function LodShell({ type, id, data, selected, width, height, deferMedia }: {
  type: string;
  id: string;
  data: ShellData;
  selected: boolean | undefined;
  width: number | undefined;
  height: number | undefined;
  /** 节点还没被 React Flow 测量过（见 unmeasuredSelector）：不发任何媒体请求。 */
  deferMedia: boolean;
}) {
  const fallback = SHELL_FALLBACK_SIZES[type] ?? DEFAULT_SHELL_SIZE;
  const w = width ?? fallback.width;
  const h = height ?? fallback.height;
  // 一格盖不住时也继续喂 thumb：shell 的整个前提就是节点太多、不能同时解原图。
  const variant = useNodeBodyVariant({ width: w, height: h }) ?? 'thumb';

  // 视频缩略图：订阅模块级抓帧缓存；节点从未挂载过完整组件时（首屏即低缩放），
  // 这里负责把抓帧任务排进空闲队列，不依赖完整组件出现过。
  const videoSource =
    type === 'videoNode' && data.videoUrl ? resolveImageDisplayUrl(data.videoUrl) : null;
  const lodStill = useSyncExternalStore(subscribeLodStills, () =>
    getLodStill(videoSource)
  );
  useEffect(() => {
    if (deferMedia) return;
    requestLodStill(videoSource);
  }, [videoSource, deferMedia]);

  const imageSrc = deferMedia
    ? null
    : type === 'videoNode'
      ? (lodStill
          ?? (data.previewImageUrl
            ? withMediaVariant(resolveImageDisplayUrl(data.previewImageUrl), variant)
            : null))
      : resolveShellImage(type, data, variant);

  const busy = Boolean(data.isGenerating || data.isUploading);

  const style: CSSProperties = { width: w, height: h };

  return (
    <div className={`dc-lod-shell${selected ? ' dc-lod-shell--selected' : ''}`} style={style}>
      {nodeHasTargetHandle(type as CanvasNodeType) && (
        <Handle type="target" position={Position.Left} id="target" />
      )}
      {nodeHasSourceHandle(type as CanvasNodeType) && (
        <Handle type="source" position={Position.Right} id="source" />
      )}
      {imageSrc ? (
        <img src={imageSrc} alt="" draggable={false} className="dc-lod-shell__thumb" />
      ) : null}
      {busy ? <span className="dc-lod-shell__busy" data-node-id={id} /> : null}
    </div>
  );
}

const lowDetailSelector = (state: { transform: [number, number, number] }) =>
  isLowDetailZoom(state.transform[2]);

/**
 * 节点是否还没被 React Flow 测量过（internals.handleBounds 为空）。
 *
 * 为什么要看这个：onlyRenderVisibleElements 对没有 handleBounds 的节点一律强制
 * 渲染（@xyflow/system getNodesInside 的 forceInitialRender），所以首屏会把画布
 * 上**所有**节点挂一遍，测量完才按视口裁掉。若这一遍挂的是完整组件，屏外几百个
 * 节点的原图和视频会在同一次提交里全部发出请求（实测冷加载 575 节点：285 张原图
 * 421MB + 175 个 <video>），卸载也撤不回已发出的请求。
 *
 * hydrate burst 的两个 rAF 窗口罩不住这一遍：冷加载时 React Flow 真正挂节点的
 * 那次提交常常落在窗口关闭之后。这里直接用 React Flow 自己的判据，与时序无关。
 *
 * handleBounds 一旦写入，后续 setNodes 都会沿用（adoptUserNodes 的 parseHandles），
 * 被裁剪卸载再挂回的节点也是已测量的，不受影响；只有真正首次出现的节点会翻转。
 */
const unmeasuredSelector = (id: string) =>
  (state: { nodeLookup?: Map<string, { internals?: { handleBounds?: unknown } }> }) =>
    !state.nodeLookup?.get(id)?.internals?.handleBounds;

/**
 * 把节点组件包成「低缩放档渲染 shell、其余渲染原组件」。
 *
 * selector 返回 boolean，平移中 transform[0]/[1] 每帧变但返回值不变，不会造成
 * 每帧重渲染；只在缩放跨过阈值那一次全体切换。切换即完整组件的 mount/unmount，
 * 与 onlyRenderVisibleElements 的视口裁剪同构——组件早已被要求把重要状态放
 * store/模块级缓存（各组件内注释多处言明）。豁免类型和媒体活跃只挡得住换 shell，
 * 挡不住裁剪卸载；后者靠 canvasLod 的 holdNodeMounted 在低缩放档临时关裁剪。
 */
// 各节点组件的 props 都是自家收窄过的 XxxNodeProps（interface data 不满足
// Record<string, unknown> 的结构约束），这里与 React Flow 的 NodeTypes 一样按
// 宽类型接收；运行期 React Flow 传入的本来就是完整 NodeProps。
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyNodeComponent = ComponentType<any>;

export function withLodShell(
  type: string,
  Component: AnyNodeComponent
): ComponentType<NodeProps> {
  const exempt = LOD_SHELL_EXEMPT_TYPES.has(type);
  const Wrapped = (props: NodeProps) => {
    const lowDetail = useStore(lowDetailSelector);
    // 画布单选中的节点（canvasStore.selectedNodeId）不 shell：
    //   - 低缩放下新建节点（放置流程会 setSelectedNode(newNodeId)）要立即以完整
    //     组件出现——shell 是无标题的小灰块，10% 下用户会以为「没创建上」；
    //   - 低缩放下点选节点（React Flow 选中经 onSelectionChange 同步回
    //     selectedNodeId）要能唤出完整组件和操作面板，与拆分前行为一致。
    // 框选/全选不会写 selectedNodeId（多选时同步为 null），不会击穿降级。
    // selector 返回 boolean 且只在自己被选中/取消时翻转，无重渲染风暴。
    const isActiveSelection = useCanvasStore(
      (state) => state.selectedNodeId === props.id
    );
    const wantShell =
      lowDetail && !exempt && !isActiveSelection && !isNodeMediaActive(props.id);
    // 首次测量前的那一遍强制渲染（见 unmeasuredSelector）：先出不带媒体的 shell，
    // 测量完、裁剪把屏外节点卸掉之后，留在视口里的才进升级队列。
    const unmeasured = useStore(
      useMemo(() => unmeasuredSelector(props.id), [props.id])
    );
    const holdForMeasure = unmeasured && !exempt && !isActiveSelection;

    // shell → 完整组件的切换永远经过升级队列（每帧限量放行，手势中不放行）：
    //   - 手势进行中新挂载的节点（视口裁剪把它换进来的）从 shell 起步，避免
    //     快速平移时每秒几十次完整挂载造成的稳态掉帧尖刺；
    //   - 缩放升档时视口内的所有 shell 分批升级，摊平原先单次提交的长帧。
    //   - 换画布 hydrate 首帧挂载的节点（见 canvasLod 的 hydrate burst）：几百个
    //     节点同一次提交挂完是切画布卡顿的主要来源，先出 shell 再分批补齐。
    // 反方向（完整 → shell）立即生效：换成 shell 本身就便宜，降档那一刻视口里的
    // 完整组件同一提交换掉，不会出现大缩放的完整组件挤在小视口里的一帧。
    const [heldShell, setHeldShell] = useState(
      () =>
        wantShell ||
        holdForMeasure ||
        (!exempt &&
          !isActiveSelection &&
          (isCanvasGestureActive() || isCanvasHydrateBurstActive()))
    );
    if (wantShell && !heldShell) {
      // render 阶段同组件 setState 是 React 认可的「派生状态」写法，立即重渲染。
      setHeldShell(true);
    }
    useEffect(() => {
      // 未测量时不排队：屏外节点测量后会被裁剪直接卸掉，排进去只会白升级几个。
      if (!heldShell || wantShell || holdForMeasure) return;
      // 返回的取消函数在卸载/重新降档时把自己撤出队列。
      return requestShellUpgrade(() => setHeldShell(false));
    }, [heldShell, wantShell, holdForMeasure]);

    // 跨项目粘贴的素材占位遮罩、参考拾取遮罩都挂在每个节点上（shell 档也要有）：
    // `.react-flow__node` 本身是定位元素，遮罩用 inset-0 就精确贴合这个节点的盒子，
    // 不必在画布层重算 positionAbsolute × zoom。不在拾取态时它渲染 null。
    if (heldShell) {
      return (
        <>
          <LodShell
            type={type}
            id={props.id}
            data={props.data as ShellData}
            selected={props.selected}
            width={props.width}
            height={props.height}
            deferMedia={holdForMeasure}
          />
          <AssetMigrationNodeOverlay nodeId={props.id} data={props.data} />
          <ForeignMediaNodeOverlay nodeId={props.id} />
          <ReferencePickNodeOverlay nodeId={props.id} />
        </>
      );
    }
    return (
      <>
        <Component {...props} />
        <AssetMigrationNodeOverlay nodeId={props.id} data={props.data} />
        <ForeignMediaNodeOverlay nodeId={props.id} />
        <ReferencePickNodeOverlay nodeId={props.id} />
      </>
    );
  };
  Wrapped.displayName = `withLodShell(${type})`;
  return memo(Wrapped);
}

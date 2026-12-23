// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { readFileSync } from 'node:fs';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  LOD_SHELL_EXEMPT_TYPES,
  LOW_DETAIL_ZOOM_THRESHOLD,
  isCanvasGestureActive,
  isCanvasMeasurementDeferred,
  isLowDetailZoom,
  hasClientResumableSkillNode,
  holdNodeMounted,
  isNodeMediaActive,
  onCanvasMeasurementResume,
  requestShellUpgrade,
  setCanvasGestureActive,
  setCanvasLowDetail,
  setNodeMediaActive,
  shouldKeepAllNodesMounted,
  subscribeKeepAllNodesMounted,
} from '@/features/canvas/application/canvasLod';

describe('isLowDetailZoom', () => {
  it('阈值以下才算低缩放档，边界值本身不算', () => {
    expect(isLowDetailZoom(LOW_DETAIL_ZOOM_THRESHOLD - 0.01)).toBe(true);
    expect(isLowDetailZoom(LOW_DETAIL_ZOOM_THRESHOLD)).toBe(false);
    expect(isLowDetailZoom(LOW_DETAIL_ZOOM_THRESHOLD + 0.01)).toBe(false);
  });

  it('常用工作缩放区间(0.5~1)不受影响', () => {
    expect(isLowDetailZoom(0.5)).toBe(false);
    expect(isLowDetailZoom(1)).toBe(false);
  });

  it('非有限值一律按「不降级」处理，避免初始化期误判', () => {
    expect(isLowDetailZoom(Number.NaN)).toBe(false);
    expect(isLowDetailZoom(Number.POSITIVE_INFINITY)).toBe(false);
    expect(isLowDetailZoom(Number.NEGATIVE_INFINITY)).toBe(false);
  });
});

describe('画布测量延迟信号', () => {
  beforeEach(() => {
    // 模块级状态跨用例存活，每个用例前复位。
    setCanvasGestureActive(false);
    setCanvasLowDetail(false);
  });

  it('默认可以测量', () => {
    expect(isCanvasMeasurementDeferred()).toBe(false);
  });

  it('手势中或低缩放档都要跳过测量', () => {
    setCanvasGestureActive(true);
    expect(isCanvasMeasurementDeferred()).toBe(true);

    setCanvasGestureActive(false);
    setCanvasLowDetail(true);
    expect(isCanvasMeasurementDeferred()).toBe(true);
  });

  it('画布静下来时通知订阅方补测', () => {
    const listener = vi.fn();
    onCanvasMeasurementResume(listener);

    setCanvasGestureActive(true);
    expect(listener).not.toHaveBeenCalled();

    setCanvasGestureActive(false);
    expect(listener).toHaveBeenCalledTimes(1);
  });

  it('另一个条件仍在延迟时不通知——否则会在低缩放档下白量一遍', () => {
    const listener = vi.fn();
    onCanvasMeasurementResume(listener);

    setCanvasGestureActive(true);
    setCanvasLowDetail(true);

    // 手势结束，但仍处于低缩放档：还不能测量。
    setCanvasGestureActive(false);
    expect(listener).not.toHaveBeenCalled();

    // 缩放拉回来，此时才真正静止。
    setCanvasLowDetail(false);
    expect(listener).toHaveBeenCalledTimes(1);
  });

  it('重复设置同一状态不会重复通知', () => {
    const listener = vi.fn();
    onCanvasMeasurementResume(listener);

    setCanvasGestureActive(true);
    setCanvasGestureActive(true);
    setCanvasGestureActive(false);
    setCanvasGestureActive(false);

    expect(listener).toHaveBeenCalledTimes(1);
  });

  it('退订后不再收到通知', () => {
    const listener = vi.fn();
    const unsubscribe = onCanvasMeasurementResume(listener);

    setCanvasGestureActive(true);
    unsubscribe();
    setCanvasGestureActive(false);

    expect(listener).not.toHaveBeenCalled();
  });
});

describe('节点媒体活跃信号', () => {
  it('标记/清除/查询是一致的', () => {
    expect(isNodeMediaActive('n1')).toBe(false);
    setNodeMediaActive('n1', true);
    expect(isNodeMediaActive('n1')).toBe(true);
    expect(isNodeMediaActive('n2')).toBe(false);
    setNodeMediaActive('n1', false);
    expect(isNodeMediaActive('n1')).toBe(false);
  });

  it('重复清除是幂等的（卸载清理与 onPause 会先后触发）', () => {
    setNodeMediaActive('n1', true);
    setNodeMediaActive('n1', false);
    setNodeMediaActive('n1', false);
    expect(isNodeMediaActive('n1')).toBe(false);
  });
});

describe('低缩放档暂停视口裁剪信号', () => {
  afterEach(() => {
    setCanvasLowDetail(false);
    setNodeMediaActive('m1', false);
  });

  it('只有低缩放档且有节点登记时才关裁剪', () => {
    const release = holdNodeMounted('skill-resume:s1');
    expect(shouldKeepAllNodesMounted()).toBe(false);
    setCanvasLowDetail(true);
    expect(shouldKeepAllNodesMounted()).toBe(true);
    release();
    expect(shouldKeepAllNodesMounted()).toBe(false);
  });

  it('正在播放的媒体节点同样算在内', () => {
    setCanvasLowDetail(true);
    setNodeMediaActive('m1', true);
    expect(shouldKeepAllNodesMounted()).toBe(true);
    setNodeMediaActive('m1', false);
    expect(shouldKeepAllNodesMounted()).toBe(false);
  });

  it('旧登记晚到的撤销不会撤掉同一原因的新登记', () => {
    setCanvasLowDetail(true);
    const old = holdNodeMounted('skill-resume');
    old();
    const next = holdNodeMounted('skill-resume');
    old();
    expect(shouldKeepAllNodesMounted()).toBe(true);
    next();
    expect(shouldKeepAllNodesMounted()).toBe(false);
  });

  it('登记、撤销、跨档都会通知订阅方，重复撤销不重复通知', () => {
    const listener = vi.fn();
    const unsubscribe = subscribeKeepAllNodesMounted(listener);
    const release = holdNodeMounted('beat-context-edit:b1');
    setCanvasLowDetail(true);
    release();
    release();
    expect(listener).toHaveBeenCalledTimes(3);
    unsubscribe();
  });
});

describe('待续接技能节点识别', () => {
  const skill = (data: Record<string, unknown>) => ({ type: 'skillNode', data });

  it('客户端负责、生成中且有 runId 的技能节点算待续接', () => {
    expect(hasClientResumableSkillNode([skill({ isGenerating: true, skillRunId: 'r1' })])).toBe(true);
  });

  it('服务端负责、未在生成、缺 runId 或非技能节点都不算', () => {
    expect(
      hasClientResumableSkillNode([
        skill({ isGenerating: true, skillRunId: 'r1', generationOwner: 'server' }),
        skill({ isGenerating: false, skillRunId: 'r1' }),
        skill({ isGenerating: true, skillRunId: '' }),
        { type: 'imageGenNode', data: { isGenerating: true, skillRunId: 'r1' } },
      ]),
    ).toBe(false);
  });

  it('Canvas 按节点数据登记，不依赖技能节点组件挂载', () => {
    const canvasSource = readFileSync('src/features/canvas/Canvas.tsx', 'utf8');
    const skillSource = readFileSync('src/features/canvas/nodes/SkillNode.tsx', 'utf8');
    expect(canvasSource).toContain('hasClientResumableSkillNode(s.nodes)');
    expect(canvasSource).toContain("holdNodeMounted('skill-resume')");
    expect(skillSource).not.toContain('holdNodeMounted');
  });
});

describe('shell 升级队列', () => {
  let rafCallbacks: FrameRequestCallback[];

  beforeEach(() => {
    rafCallbacks = [];
    vi.stubGlobal(
      'requestAnimationFrame',
      (cb: FrameRequestCallback): number => rafCallbacks.push(cb)
    );
    setCanvasGestureActive(false);
    setCanvasLowDetail(false);
  });

  /** 跑一「帧」：执行当前已排期的 rAF 回调（泵可能重新排期到下一帧）。 */
  const tick = () => {
    const callbacks = rafCallbacks.splice(0);
    for (const cb of callbacks) cb(0);
  };

  /** 用例收尾：把队列彻底放干，避免模块级状态泄漏到下一个用例。 */
  const drain = () => {
    setCanvasGestureActive(false);
    for (let i = 0; i < 50 && rafCallbacks.length > 0; i++) tick();
  };

  afterEach(() => {
    drain();
    vi.unstubAllGlobals();
  });

  it('每帧只放行 3 个，其余顺延后续帧', () => {
    const granted: number[] = [];
    for (let i = 0; i < 7; i++) requestShellUpgrade(() => granted.push(i));
    tick();
    expect(granted).toEqual([0, 1, 2]);
    tick();
    expect(granted).toEqual([0, 1, 2, 3, 4, 5]);
    tick();
    expect(granted).toEqual([0, 1, 2, 3, 4, 5, 6]);
  });

  it('手势进行中不放行，手势结束后继续', () => {
    const granted = vi.fn();
    requestShellUpgrade(granted);
    requestShellUpgrade(granted);

    setCanvasGestureActive(true);
    expect(isCanvasGestureActive()).toBe(true);
    tick();
    expect(granted).not.toHaveBeenCalled();
    // 泵保持活着（重新排到下一帧），而不是死掉
    expect(rafCallbacks.length).toBeGreaterThan(0);

    setCanvasGestureActive(false);
    tick();
    expect(granted).toHaveBeenCalledTimes(2);
  });

  it('取消后不再放行（节点排队期间被卸载）', () => {
    const a = vi.fn();
    const b = vi.fn();
    const cancelA = requestShellUpgrade(a);
    requestShellUpgrade(b);
    cancelA();
    tick();
    expect(a).not.toHaveBeenCalled();
    expect(b).toHaveBeenCalledTimes(1);
  });
});

describe('低缩放档新建节点自动聚焦', () => {
  const CANVAS_SOURCE = readFileSync('src/features/canvas/Canvas.tsx', 'utf8');

  /**
   * 截出某个组件内 handler 的函数体：从声明锚点到下一个组件作用域（两空格缩进）
   * 的 `const` 声明为止。内层 `const` 缩进更深，不会误截。
   */
  const bodyAfter = (marker: string): string => {
    const start = CANVAS_SOURCE.indexOf(marker);
    expect(start, `Canvas.tsx 里找不到锚点：${marker}`).toBeGreaterThan(-1);
    const rest = CANVAS_SOURCE.slice(start + marker.length);
    const end = rest.indexOf('\n  const ');
    return end === -1 ? rest : rest.slice(0, end);
  };

  it('所有「凭空新建节点」的入口都要过 focusNewNodeIfLowZoom', () => {
    // 10% 缩放下新节点在屏幕上只有几十像素、深色面板贴深色背景，用户会以为
    // 「没创建上」。之前只有拖放式落点补了聚焦，底部「+」快捷栏与拖线菜单
    // 漏掉了 —— 这份清单就是为了锁住所有入口，新增入口必须一起补。
    for (const marker of [
      'const commitNodePlacementAtClientPosition = useCallback(',
      'const finalizeNodeSpawn = useCallback(',
      'const handleQuickAddNode = useCallback(',
      'const handleQuickAddSkill = useCallback(',
    ]) {
      expect(bodyAfter(marker), marker).toContain('focusNewNodeIfLowZoom(');
    }
  });

  it('聚焦门槛走 isLowDetailZoom，且把 zoom 拉到 ≥0.6', () => {
    expect(bodyAfter('const focusNewNodeIfLowZoom = useCallback(')).toContain(
      'isLowDetailZoom(reactFlowInstance.getZoom())'
    );
    expect(CANVAS_SOURCE).toContain('zoom: Math.max(currentZoom, 0.6)');
  });
});

describe('shell 豁免清单', () => {
  it('组件内恢复逻辑/blur 落盘/动态 handle 的三类节点不做 shell', () => {
    // 这三类的豁免理由见 canvasLod.ts 注释；清单变更应当是有意的设计决定。
    expect([...LOD_SHELL_EXEMPT_TYPES].sort()).toEqual([
      'beatContextNode',
      'groupNode',
      'skillNode',
    ]);
  });
});

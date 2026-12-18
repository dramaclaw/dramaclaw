// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { fetchFreezoneImageModels, sendGenerationWireRequest, submitFreezoneTemplateEdit } from '@/api/ops';
import { BillingRuleNotConfiguredError } from '@/lib/api-errors';
import { CANVAS_NODE_TYPES, type CanvasNode } from '@/features/canvas/domain/canvasNodes';
import { coerceModelList } from '@/features/canvas/domain/modelCatalogPayload';
import { useImageGenerationForm } from '@/features/canvas/nodes/shared/useImageGenerationForm';
import { AssetBoardView } from '@/features/canvas/ui/asset-board/AssetBoardView';
import { useCanvasStore } from '@/stores/canvasStore';

vi.mock('react-i18next', async () => {
  const { zhT } = await import('@/__tests__/helpers/i18n-fixtures');
  return { useTranslation: () => ({ t: zhT }) };
});

const quote = vi.hoisted(() => vi.fn((_kind: string, feature?: string | null, _options?: unknown) => ({
  error: null as Error | null,
  data: { data: { display: feature === 'freezone.image_grid' ? '17' : '42' } },
})));
vi.mock('@/lib/queries/generation-credit-cost', () => ({ useGenerationCreditCost: quote }));

const testLocation = vi.hoisted(() => ({ project: 'demo-project', canvas: 'default' }));
vi.mock('@/lib/url-params', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/url-params')>()),
  readUrl: () => testLocation,
}));

vi.mock('@/api/ops', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/ops')>()),
  fetchFreezoneImageModels: vi.fn(async () => [
    {
      id: 'huimeng/test-image',
      providerId: 'huimeng',
      apiModel: 'test_image_api',
      label: '测试模型',
      catalogId: 'cat-nb',
      resolutionOptions: ['2K', '4K'],
    },
    {
      id: 'other', providerId: 'newapi', apiModel: 'LingShan-G2',
      label: 'G2', catalogId: 'cat-g2',
      qualityOptions: ['low', 'medium', 'high'],
    },
  ]),
  listFreezoneStyleTemplates: vi.fn(async () => []),
  fetchFreezoneCameraOptions: vi.fn(async () => null),
  listFreezoneGenerationHistory: vi.fn(async () => []),
  sendGenerationWireRequest: vi.fn(async () => ({
    task_key: 'task-gen', task_type: 'freezone_gen', job_id: 'job-gen',
  })),
  submitFreezoneTemplateEdit: vi.fn(async () => ({
    task_key: 'task-1',
    task_type: 'freezone_template_edit',
    job_id: 'job-1',
  })),
  fetchFreezoneJobResult: vi.fn(async () => ({ url: '/static/out.png' })),
}));

vi.mock('@/api/tasks', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/tasks')>()),
  awaitTaskCompletion: vi.fn(async () => ({
    result: { output_url: '/static/out.png' },
  })),
}));

const SOURCE_NODE: CanvasNode = {
  id: 'src-1',
  type: CANVAS_NODE_TYPES.upload,
  position: { x: 0, y: 0 },
  data: {
    imageUrl: '/static/source.png',
    aspectRatio: '16:9',
    displayName: '源图',
  },
};

function detailPanel() {
  return screen.getByRole('region', { name: '资产详情' });
}

function nodeData(nodeId: string): Record<string, unknown> {
  const node = useCanvasStore.getState().nodes.find((candidate) => candidate.id === nodeId);
  return (node?.data ?? {}) as Record<string, unknown>;
}

function spawnedOpNode(): CanvasNode {
  const spawned = useCanvasStore
    .getState()
    .nodes.find((candidate) => candidate.id !== SOURCE_NODE.id);
  if (!spawned) throw new Error('功能节点没有被创建');
  return spawned;
}

function promptEditor(): HTMLElement {
  const editor = detailPanel().querySelector('.prompt-mention-editor');
  if (!(editor instanceof HTMLElement)) throw new Error('提示词输入框没渲染出来');
  return editor;
}

function opChip(): HTMLElement {
  return within(detailPanel()).getByTitle(/点击切换功能，退格删除/);
}

/** 把光标塌缩到 chip 正后面——用户想删掉它时手指所在的位置。 */
function putCaretAfterChip(): void {
  const host = promptEditor().querySelector('[data-lead-chip]');
  if (!host) throw new Error('chip 宿主节点不在输入框里');
  const range = document.createRange();
  range.setStartAfter(host);
  range.collapse(true);
  const selection = window.getSelection();
  if (!selection) throw new Error('环境没有 Selection');
  selection.removeAllRanges();
  selection.addRange(range);
}

/** 打开源图详情 → 展开「宫格模板」下拉 → 点某个功能。 */
async function pickGridOp(label: string) {
  const user = userEvent.setup();
  useCanvasStore.getState().setCanvasData([SOURCE_NODE], []);
  render(<AssetBoardView visible onLocateNode={() => {}} />);
  fireEvent.click(screen.getByRole('button', { name: '源图' }));
  await user.click(within(detailPanel()).getByRole('button', { name: '九宫格' }));
  await user.click(await screen.findByRole('menuitem', { name: new RegExp(label) }));
  return user;
}

describe('故事板 · 功能 chip（点功能建节点 → 确认后生成）', () => {
  beforeEach(() => {
    testLocation.project = 'demo-project';
    vi.mocked(submitFreezoneTemplateEdit).mockClear();
    vi.mocked(sendGenerationWireRequest).mockClear();
    quote.mockClear();
  });

  it('点功能只建节点、不提交：新节点是 imageGen、节点名=功能名、记住源图并连边', async () => {
    await pickGridOp('多机位九宫格');

    const spawned = spawnedOpNode();
    expect(spawned.type).toBe(CANVAS_NODE_TYPES.imageGen);
    const data = spawned.data as Record<string, unknown>;
    expect(data.displayName).toBe('多机位九宫格');
    expect(data.imageOpKey).toBe('multiCameraGrid');
    expect(sendGenerationWireRequest).not.toHaveBeenCalled();
    expect(data.imageOpSourceUrl).toBe('/static/source.png');
    expect(data.isGenerating).toBe(false);
    // 连在源节点下游。
    expect(
      useCanvasStore
        .getState()
        .edges.some((edge) => edge.source === SOURCE_NODE.id && edge.target === spawned.id),
    ).toBe(true);
    // 关键：这一步不提交。
    expect(submitFreezoneTemplateEdit).not.toHaveBeenCalled();
  });

  it('chip 落在提示词输入框内部：功能说明当占位文案，且不混进 prompt', async () => {
    await pickGridOp('角色三视图生成');
    const spawnedId = spawnedOpNode().id;

    const editor = promptEditor();
    // chip 是输入框里的一个内联块，不是输入框上方另起的一行控件。
    expect(editor.contains(opChip())).toBe(true);
    // 功能说明就是占位文案（接在 chip 右边同一行）。
    expect(editor.getAttribute('data-placeholder')).toContain(
      '直接基于当前图像生成完整的角色三视图',
    );

    // chip 只是展示节点：用户打的字才是 prompt，chip 文案不会被序列化进去。
    editor.appendChild(document.createTextNode('侧脸再清楚点'));
    fireEvent.input(editor);
    expect(nodeData(spawnedId).prompt).toBe('侧脸再清楚点');
  });

  it('提示词留空时使用普通生图和产品三视图模板，按当前模型询价', async () => {
    await pickGridOp('产品三视图');

    const submit = within(detailPanel()).getByRole('button', { name: '生成' });
    expect(submit).not.toBeDisabled();
    fireEvent.click(submit);

    await waitFor(() => expect(sendGenerationWireRequest).toHaveBeenCalledTimes(1));
    expect(submitFreezoneTemplateEdit).not.toHaveBeenCalled();
    expect(sendGenerationWireRequest).toHaveBeenCalledWith(expect.objectContaining({
      path: 'projects/demo-project/freezone/gen',
      body: expect.objectContaining({
        template_mode: 'product_three_view', prompt: '', reference_urls: ['/static/source.png'],
        model_id: 'cat-nb', model: 'test_image_api', image_size: '2K', quality: null, aspect_ratio: '3:2',
      }),
    }));
    expect(quote).toHaveBeenCalledWith('feature', 'freezone.image_generate', expect.objectContaining({
      params: { catalog_id: 'cat-nb', pricing_model: 'test_image_api', image_selection: 'test_image_api',
        size: '2K', pricing_quantity: 1 },
    }));
    expect(quote.mock.calls.some(([, key]) => key === 'freezone.image_grid')).toBe(false);
    // 产物回填到功能节点自己身上，而不是再建一个结果节点。
    await waitFor(() => expect(nodeData(spawnedOpNode().id).imageUrl).toBe('/static/out.png'));
    expect(useCanvasStore.getState().nodes).toHaveLength(2);
  });

  it('场景设定图：功能框「设定图」栏里能切到，提交走 scene_setting_sheet 模板', async () => {
    const user = await pickGridOp('多机位九宫格');
    const spawnedId = spawnedOpNode().id;

    await user.click(opChip());
    await user.click(screen.getByRole('button', { name: /^场景设定图/ }));
    expect(nodeData(spawnedId).imageOpKey).toBe('sceneSettingSheet');
    expect(nodeData(spawnedId).displayName).toBe('场景设定图');

    fireEvent.click(within(detailPanel()).getByRole('button', { name: '生成' }));

    await waitFor(() => expect(sendGenerationWireRequest).toHaveBeenCalledTimes(1));
    const [{ body }] = vi.mocked(sendGenerationWireRequest).mock.calls[0];
    expect(body).toMatchObject({ template_mode: 'scene_setting_sheet', prompt: '' });
  });

  it('uses the same selection for the quote and both outputs, with live references', async () => {
    await pickGridOp('多机位九宫格');
    const id = spawnedOpNode().id;
    act(() => {
      const store = useCanvasStore.getState();
      store.updateNodeData(id, { model: 'other', size: '4K', count: 2, quality: 'high', prompt: '保持微笑' });
      store.updateNodeData('src-1', { imageUrl: '/static/changed.png' });
    });
    expect(quote).toHaveBeenCalledWith('feature', 'freezone.image_generate', expect.objectContaining({
      quantity: 2, params: expect.objectContaining({ catalog_id: 'cat-g2', size: '4K', quality: 'high', pricing_quantity: 2 }),
    }));
    fireEvent.click(within(detailPanel()).getByRole('button', { name: '生成' }));
    await waitFor(() => expect(sendGenerationWireRequest).toHaveBeenCalledTimes(2));
    for (const [{ body }] of vi.mocked(sendGenerationWireRequest).mock.calls) {
      expect(body).toMatchObject({
        prompt: '保持微笑', template_mode: 'multi_camera_nine_grid', image_size: '4K', quality: 'high',
        reference_urls: ['/static/changed.png'], model_id: 'cat-g2', model: 'LingShan-G2',
      });
    }
    expect(submitFreezoneTemplateEdit).not.toHaveBeenCalled();
  });

  it('blocks submission if the ordinary image tier is unpriced', async () => {
    const original = quote.getMockImplementation()!;
    try {
      quote.mockImplementation((...args) => ({
        ...original(...args),
        error: args[1] === 'freezone.image_generate' ? new BillingRuleNotConfiguredError('missing', 409) : null,
      }));
      await pickGridOp('多机位九宫格');
      expect(within(detailPanel()).getByTitle(/计费规则未配置/)).toBeDisabled();
      expect(sendGenerationWireRequest).not.toHaveBeenCalled();
    } finally {
      quote.mockImplementation(original);
    }
  });

  it('disables generation after the source edge is removed', async () => {
    await pickGridOp('多机位九宫格');
    act(() => {
      const store = useCanvasStore.getState();
      store.updateNodeData(spawnedOpNode().id, { prompt: 'hello' });
      store.deleteEdge(store.edges[0].id);
    });
    expect(within(detailPanel()).getByTitle(/此模板需要参考图/)).toBeDisabled();
    expect(sendGenerationWireRequest).not.toHaveBeenCalled();
  });

  it('仅宫格等待真实模型目录，加载失败时阻止误提交，重试后按已保存模型提交', async () => {
    // Use a fresh project so that no previously loaded catalog can satisfy this request.
    testLocation.project = 'slow-catalog';
    let rejectCatalog!: (error: Error) => void;
    vi.mocked(fetchFreezoneImageModels).mockImplementationOnce(
      () => new Promise((_, reject) => { rejectCatalog = reject; }),
    );
    useCanvasStore.getState().setCanvasData([SOURCE_NODE, {
      id: 'saved', type: CANVAS_NODE_TYPES.imageGen, position: { x: 200, y: 0 },
      data: { imageOpKey: 'multiCameraGrid', prompt: '保持构图', model: 'huimeng/test-image', size: '4K' },
    }], [{ id: 'link', source: 'src-1', target: 'saved' }]);
    const { result } = renderHook(() => useImageGenerationForm('saved'));
    expect(result.current.submitDisabled).toBe(true);
    expect(result.current.formProps.selectedModelReferenceError).toMatch(/正在加载图片模型/);
    result.current.formProps.onSubmit();

    act(() => useCanvasStore.getState().updateNodeData('saved', { imageOpKey: null }));
    expect(result.current.submitDisabled).toBe(false);
    act(() => useCanvasStore.getState().updateNodeData('saved', { imageOpKey: 'multiCameraGrid' }));

    rejectCatalog(new Error('catalog offline'));
    await waitFor(() => expect(result.current.formProps.selectedModelReferenceError).toMatch(/图片模型加载失败/));
    expect(result.current.submitDisabled).toBe(true);
    await expect(result.current.submit({ executionSource: 'workflow' })).rejects.toThrow(/图片模型加载失败/);
    expect(sendGenerationWireRequest).not.toHaveBeenCalled();
    expect(quote.mock.calls.some(([, key]) => key === 'freezone.image_generate')).toBe(false);
    expect(nodeData('saved')).toMatchObject({ model: 'huimeng/test-image', size: '4K' });

    fireEvent(window, new Event('focus'));
    await waitFor(() => expect(result.current.submitDisabled).toBe(false));
    expect(quote).toHaveBeenCalledWith('feature', 'freezone.image_generate', expect.objectContaining({
      params: expect.objectContaining({ catalog_id: 'cat-nb', size: '4K' }),
    }));
    await act(async () => { await result.current.submit(); });
    expect(sendGenerationWireRequest).toHaveBeenCalledTimes(1);
    expect(vi.mocked(sendGenerationWireRequest).mock.calls[0][0].body).toMatchObject({
      template_mode: 'multi_camera_nine_grid', model_id: 'cat-nb', model: 'test_image_api', image_size: '4K',
    });
  });

  it('旧宫格按目录别名还原模型、询价和提交，去掉模板后仍采用普通节点规则', async () => {
    testLocation.project = 'legacy-grid-model';
    vi.mocked(fetchFreezoneImageModels).mockResolvedValueOnce(coerceModelList([
      { id: 'g2', apiModel: 'LingShan-G2', providerId: 'newapi', catalogId: 'cat-g2' },
      {
        id: 'nb2', apiModel: 'LingShan-NB-2', providerId: 'newapi', catalogId: 'cat-nb2',
        aliases: ['nano-banana-2', 'newapi_nanobanana2'], resolutionOptions: ['1k', '2k', '4k'],
      },
    ]));
    useCanvasStore.getState().setCanvasData([SOURCE_NODE, {
      id: 'saved', type: CANVAS_NODE_TYPES.imageGen, position: { x: 200, y: 0 },
      data: { imageOpKey: 'multiCameraGrid', model: 'newapi_nanobanana2', size: '4K', prompt: 'smile' },
    }], [{ id: 'link', source: 'src-1', target: 'saved' }]);
    const { result } = renderHook(() => useImageGenerationForm('saved'));
    await waitFor(() => expect(result.current.submitDisabled).toBe(false));
    expect(result.current.formProps).toMatchObject({ modelId: 'nb2', size: '4k' });
    expect(quote).toHaveBeenLastCalledWith('feature', 'freezone.image_generate', expect.objectContaining({
      params: expect.objectContaining({ catalog_id: 'cat-nb2', pricing_model: 'LingShan-NB-2', size: '4k' }),
    }));
    await act(async () => { await result.current.submit(); });
    expect(vi.mocked(sendGenerationWireRequest).mock.calls[0][0].body).toMatchObject({
      template_mode: 'multi_camera_nine_grid', model_id: 'cat-nb2', model: 'LingShan-NB-2', image_size: '4k',
    });
    expect(nodeData('saved')).toMatchObject({ model: 'newapi_nanobanana2', size: '4K' });

    act(() => useCanvasStore.getState().updateNodeData('saved', { imageOpKey: null }));
    expect(result.current.formProps.modelId).toBe('g2');
    expect(quote).toHaveBeenLastCalledWith('feature', 'freezone.image_generate', expect.objectContaining({
      params: expect.objectContaining({ catalog_id: 'cat-g2' }),
    }));
  });

  it.each(['2K', '4K'] as const)('旧宫格保存的 %s 按目录小写档位显示、询价和提交', async (size) => {
    testLocation.project = 'lowercase-' + size;
    vi.mocked(fetchFreezoneImageModels).mockResolvedValueOnce([{
      id: 'g2', providerId: 'newapi', apiModel: 'LingShan-G2', label: 'G2', catalogId: 'cat-g2',
      resolutionOptions: ['1k', '2k', '4k'],
    }]);
    useCanvasStore.getState().setCanvasData([SOURCE_NODE, {
      id: 'saved', type: CANVAS_NODE_TYPES.imageGen, position: { x: 200, y: 0 },
      data: { imageOpKey: 'multiCameraGrid', model: 'g2', size, prompt: '' },
    }], [{ id: 'link', source: 'src-1', target: 'saved' }]);
    const { result } = renderHook(() => useImageGenerationForm('saved'));
    await waitFor(() => expect(result.current.submitDisabled).toBe(false));
    const catalogSize = size.toLowerCase();
    expect(result.current.formProps.size).toBe(catalogSize);
    expect(quote).toHaveBeenLastCalledWith('feature', 'freezone.image_generate', expect.objectContaining({
      params: expect.objectContaining({ catalog_id: 'cat-g2', size: catalogSize }),
    }));
    await act(async () => { await result.current.submit(); });
    expect(sendGenerationWireRequest).toHaveBeenCalledTimes(1);
    expect(vi.mocked(sendGenerationWireRequest).mock.calls[0][0].body).toMatchObject({
      template_mode: 'multi_camera_nine_grid', model_id: 'cat-g2', image_size: catalogSize,
    });
    expect(nodeData('saved').size).toBe(size);
  });

  it('旧节点直接按保存的模型、分辨率和张数询价，点击生成时使用当前参考图', async () => {
    useCanvasStore.getState().setCanvasData([SOURCE_NODE, {
      id: 'legacy', type: CANVAS_NODE_TYPES.imageGen, position: { x: 200, y: 0 },
      data: { displayName: '旧节点', imageUrl: '/static/previous.png', imageOpKey: 'multiCameraGrid',
        imageOpSourceUrl: '/static/original.png', prompt: '', model: 'huimeng/test-image', size: '4K', count: 2 },
    }], [{ id: 'ref', source: 'src-1', target: 'legacy' }]);
    render(<AssetBoardView visible onLocateNode={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: '旧节点' }));
    const panel = within(detailPanel());
    expect(await panel.findByText('测试模型')).toBeInTheDocument();
    expect(panel.queryByText('切换到新版生成')).not.toBeInTheDocument();
    expect(nodeData('legacy')).toMatchObject({
      imageUrl: '/static/previous.png', imageOpKey: 'multiCameraGrid', size: '4K', count: 2,
    });
    expect(useCanvasStore.getState().edges[0].id).toBe('ref');
    expect(sendGenerationWireRequest).not.toHaveBeenCalled();
    expect(quote).toHaveBeenCalledWith('feature', 'freezone.image_generate', expect.objectContaining({
      quantity: 2, params: expect.objectContaining({ catalog_id: 'cat-nb', size: '4K', pricing_quantity: 2 }),
    }));
    expect(quote.mock.calls.some(([, key]) => key === 'freezone.image_grid')).toBe(false);

    fireEvent.click(panel.getByRole('button', { name: '生成' }));
    await waitFor(() => expect(sendGenerationWireRequest).toHaveBeenCalledTimes(2));
    for (const [request] of vi.mocked(sendGenerationWireRequest).mock.calls) {
      expect(request).toMatchObject({
        path: 'projects/demo-project/freezone/gen',
        body: {
          template_mode: 'multi_camera_nine_grid', prompt: '', reference_urls: ['/static/source.png'],
          model_id: 'cat-nb', model: 'test_image_api', image_size: '4K', quality: null,
        },
      });
    }
    expect(submitFreezoneTemplateEdit).not.toHaveBeenCalled();
    await waitFor(() => expect(nodeData('legacy').imageUrl).toBe('/static/out.png'));
  });

  it('点 chip 展开功能框（四栏），选另一个功能 → key 与节点名一起换', async () => {
    const user = await pickGridOp('剧情推演四宫格');
    const spawnedId = spawnedOpNode().id;

    await user.click(opChip());
    for (const category of ['分镜叙事', '空间与机位', '设定图', '质感调节']) {
      expect(await screen.findByText(category)).toBeInTheDocument();
    }
    // 每行是「功能名 + 一句话说明」，所以按名字前缀匹配。
    await user.click(screen.getByRole('button', { name: /^全景/ }));

    expect(nodeData(spawnedId).imageOpKey).toBe('scene360');
    expect(nodeData(spawnedId).displayName).toBe('全景');
  });

  it('在 chip 后面退格就能删掉它 → 退化成普通图片生成节点', async () => {
    await pickGridOp('电影级光影校正');
    const spawnedId = spawnedOpNode().id;

    putCaretAfterChip();
    fireEvent.keyDown(promptEditor(), { key: 'Backspace' });

    expect(nodeData(spawnedId).imageOpKey).toBeNull();
    expect(within(detailPanel()).queryByTitle(/点击切换功能，退格删除/)).not.toBeInTheDocument();
    expect(promptEditor().querySelector('[data-lead-chip]')).toBeNull();
    // 退回常规文生图：空提示词重新禁用提交。
    expect(within(detailPanel()).getByRole('button', { name: '生成' })).toBeDisabled();
  });
});

// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getFreezoneCanvas, listFreezoneCanvases } from '@/api/canvas';
import { copyFreezoneAssets } from '@/api/ops';
import { createHtmlArtifact, readHtmlArtifact } from '@/features/html-artifacts/api';
import { downloadUrlAsFile } from '@/lib/browserDownload';
import { queryKeys } from '@/lib/query-keys';
import { registerFreezoneCanvasRuntime } from '@/features/freezone/canvasSyncRuntime';
import { removeProjectionFromLocalCanvas } from '@/features/freezone/projections';
import { OtherCanvasAssets } from '@/features/freezone/OtherCanvasAssets';
import { OTHER_CANVAS_MIME, OtherCanvasContext, prepareOtherCanvasDrop } from '@/features/freezone/otherCanvas';

vi.mock('@/api/canvas', () => ({ getFreezoneCanvas: vi.fn(), listFreezoneCanvases: vi.fn() }));
vi.mock('@/api/ops', () => ({ copyFreezoneAssets: vi.fn() }));
vi.mock('@/features/html-artifacts/api', () => ({ createHtmlArtifact: vi.fn(), readHtmlArtifact: vi.fn() }));
vi.mock('@/lib/browserDownload', () => ({ downloadUrlAsFile: vi.fn() }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const image = '/static/projects/p/scenes/one.png';
const stable = '/static/projects/p/freezone/_uploads/one.png';
const position = { x: 20, y: 40 };
const ref = { project: 'p', canvas: 'other', revision: 2, node: 'group' };
const payload = {
  revision: 2,
  nodes: [
    { id: 'group', type: 'groupNode', data: { displayName: 'Collection' } },
    { id: 'text', type: 'textAnnotationNode', parentId: 'group', data: { displayName: 'Notes', content: 'First draft' } },
    { id: 'photo', type: 'uploadNode', parentId: 'group', position, data: { displayName: 'Photo', imageUrl: image, previewImageUrl: stable, audioTaskKey: 'pending', slot_target: { id: 1 } } },
    { id: 'unrelated', type: 'scriptNode', data: { displayName: 'Script' } },
  ],
  edges: [{ id: 'e1', source: 'text', target: 'photo' }, { id: 'e2', source: 'unrelated', target: 'photo' }],
};
const summaries = ['current', 'other'].map(id => ({ id, metadata: { display_name: id }, size: 1, modified_at: '', revision: 2 }));
const flush = vi.fn(async () => true);
let unregister: () => void;
beforeEach(() => {
  vi.clearAllMocks();
  unregister = registerFreezoneCanvasRuntime('p', 'current', () => true, flush);
  vi.mocked(listFreezoneCanvases).mockResolvedValue(summaries);
  vi.mocked(getFreezoneCanvas).mockResolvedValue(payload);
});
afterEach(() => unregister());

function setup(onClose?: () => void) {
  const client = new QueryClient();
  const locate = vi.fn();
  render(<QueryClientProvider client={client}>
    <OtherCanvasContext.Provider value={{ current: 'current', locate }}>
      <OtherCanvasAssets project="p" onClose={onClose} />
    </OtherCanvasContext.Provider>
  </QueryClientProvider>);
  return { client, locate };
}

describe('other canvas assets', () => {
  it('excludes the current canvas, passes only a reference and updates on new revisions', async () => {
    const { client, locate } = setup();
    const photo = await screen.findByText('Photo');
    expect(screen.queryByText('current')).toBeNull();
    expect(screen.getByText('other')).toBeTruthy();
    expect(getFreezoneCanvas).toHaveBeenCalledTimes(1);
    const dataTransfer = { setData: vi.fn() };
    fireEvent.dragStart(photo, { dataTransfer });
    expect(dataTransfer.setData).toHaveBeenCalledWith(OTHER_CANVAS_MIME, JSON.stringify({ ...ref, node: 'photo' }));
    fireEvent.click(photo);
    await waitFor(() => expect(locate).toHaveBeenCalledWith('other', 'photo'));
    expect(flush).toHaveBeenCalledOnce();
    vi.mocked(getFreezoneCanvas).mockResolvedValue({ revision: 3, nodes: [], edges: [] });
    act(() => { client.setQueryData(queryKeys.freezoneCanvases('p'), [{ ...summaries[1], revision: 3 }]); });
    expect(await screen.findByText('freezone.canvasOutline.empty')).toBeTruthy();
    expect(screen.queryByText('Photo')).toBeNull();
  });

  it('shows an empty list when no other canvas exists', async () => {
    vi.mocked(listFreezoneCanvases).mockResolvedValue([summaries[0]]);
    setup();
    expect(await screen.findByText('otherCanvas.empty')).toBeTruthy();
    expect(getFreezoneCanvas).not.toHaveBeenCalled();
  });

  it('manages preview and original download without editing the source', async () => {
    const close = vi.fn();
    setup(close);
    await screen.findByText('Photo');
    fireEvent.click(screen.getByLabelText('common.download'));
    expect(downloadUrlAsFile).toHaveBeenCalledWith(image);
    fireEvent.click(screen.getByText('Photo'));
    await waitFor(() => expect(close).toHaveBeenCalledOnce());
    fireEvent.click(screen.getAllByLabelText('canvas.reference.preview')[1]);
    expect(await screen.findByText('First draft')).toBeTruthy();
  });

  it('keeps the current canvas and dialog open if unsaved edits cannot be flushed', async () => {
    flush.mockResolvedValueOnce(false);
    const close = vi.fn();
    const { locate } = setup(close);
    fireEvent.click(await screen.findByText('Notes'));
    await waitFor(() => expect(flush).toHaveBeenCalledOnce());
    expect(locate).not.toHaveBeenCalled();
    expect(close).not.toHaveBeenCalled();
  });

  it('copies groups and internal edges, detaching slot bindings and freezing only mutable media', async () => {
    vi.mocked(copyFreezoneAssets).mockResolvedValue({ mapping: { [image]: stable }, failed: [] });
    const snapshot = await prepareOtherCanvasDrop(JSON.stringify(ref), 'p', 'current', position);
    expect(snapshot?.nodes).toHaveLength(3);
    const [group, text, photo] = snapshot!.nodes;
    expect(group.id).not.toBe('group');
    expect(group.position).toEqual(position);
    expect(text.parentId).toBe(group.id);
    expect(photo.data.imageUrl).toBe(stable);
    expect(photo.data.slot_target).toBeUndefined();
    expect(photo.data.audioTaskKey).toBeUndefined();
    expect(payload.nodes[2].data.imageUrl).toBe(image);
    expect(snapshot?.edges).toMatchObject([{ source: text.id, target: photo.id }]);
    expect(copyFreezoneAssets).toHaveBeenCalledWith('p', [image], true);
  });

  it('keeps copied nodes and edges independent of projection removal and in-flight jobs', async () => {
    const managed = { preset_managed: true, projection_key: 'beat', user_spawned: false };
    const running = { generationOwner: 'server', generationRunId: 'run', generationTaskJobId: 'job',
      workflowActionRunning: true, workflowActionStartedAt: 123, isAnalyzing: true, imageUrl: stable };
    const source = {
      revision: 2,
      nodes: [
        { id: 'group', type: 'groupNode', data: managed },
        { id: 'photo', type: 'imageGenNode', parentId: 'group',
          data: { ...running, projection_archived: true, source_projection_key: 'beat' } },
      ],
      edges: [{ id: 'edge', source: 'group', target: 'photo', data: { ...managed, link_type: 'dependency_for' } }],
    };
    const original = structuredClone(source);
    vi.mocked(getFreezoneCanvas).mockResolvedValue(source);
    const snapshot = (await prepareOtherCanvasDrop(JSON.stringify(ref), 'p', 'current', position))!;
    expect(snapshot.nodes[0].data).toEqual({ user_spawned: true });
    expect(snapshot.nodes[1].data).toEqual({ user_spawned: true, imageUrl: stable });
    expect(snapshot.edges[0].data).toEqual({ user_spawned: true, link_type: 'dependency_for' });
    expect(removeProjectionFromLocalCanvas(snapshot.nodes, snapshot.edges, 'beat')).toEqual(snapshot);
    expect(source).toEqual(original);
  });

  it('maps ordered references to copied nodes and drops dependencies outside the group', async () => {
    const referenceOrder = ['b', 'outside', 'a'];
    vi.mocked(getFreezoneCanvas).mockResolvedValue({
      revision: 2,
      nodes: [
        { id: 'group', type: 'groupNode', data: {} },
        { id: 'clip', type: 'videoNode', parentId: 'group', data: { referenceOrder, continuitySourceNodeId: 'b' } },
        { id: 'a', type: 'uploadNode', parentId: 'group', data: { sourceNodeId: 'outside' } },
        { id: 'b', type: 'videoNode', parentId: 'group', data: {} },
      ],
      edges: ['a', 'b'].map(source => ({ id: source, source, target: 'clip' })),
    });
    const [, clip, a, b] = (await prepareOtherCanvasDrop(JSON.stringify(ref), 'p', 'current', position))!.nodes;
    expect(clip.data.referenceOrder).toEqual([b.id, a.id]);
    expect(clip.data.continuitySourceNodeId).toBe(b.id);
    expect(a.data.sourceNodeId).toBeUndefined();
    expect(referenceOrder).toEqual(['b', 'outside', 'a']);
  });

  it('rejects foreign/stale references, and ignores responses after a canvas switch', async () => {
    const drop = (raw = ref) => prepareOtherCanvasDrop(JSON.stringify(raw), 'p', 'current', position);
    await expect(drop({ ...ref, project: 'other' })).rejects.toThrow();
    expect(getFreezoneCanvas).not.toHaveBeenCalled();
    await expect(drop({ ...ref, revision: 1 })).rejects.toThrow();
    const request = drop();
    unregister();
    await expect(request).resolves.toBeNull();
    expect(copyFreezoneAssets).not.toHaveBeenCalled();
  });

  it('forks the pinned HTML version and aborts if an independent page cannot be created', async () => {
    const data = { artifactId: 'old', artifactVersion: 3, htmlGenerationArtifactId: 'old' };
    const page = { id: 'old', version: 3, title: 'Page', html: '<p>Draft</p>', created_at: '', updated_at: '' };
    vi.mocked(getFreezoneCanvas).mockResolvedValue({
      revision: 2, nodes: [{ id: 'page', type: 'htmlArtifactNode', data }], edges: [],
    });
    vi.mocked(readHtmlArtifact).mockResolvedValue(page);
    vi.mocked(createHtmlArtifact).mockResolvedValueOnce({ ...page, id: 'new', version: 1 });
    const drop = () => prepareOtherCanvasDrop(JSON.stringify({ ...ref, node: 'page' }), 'p', 'current', position);
    const snapshot = await drop();
    expect(readHtmlArtifact).toHaveBeenCalledWith('p', 'old', 3);
    expect(createHtmlArtifact).toHaveBeenCalledWith('p', page.title, page.html, 'html-node:current:' + snapshot!.nodes[0].id);
    expect(snapshot?.nodes[0].data).toEqual({ artifactId: 'new', artifactVersion: 1, user_spawned: true });
    expect(data.artifactId).toBe('old');
    vi.mocked(createHtmlArtifact).mockRejectedValueOnce(new Error('Create failed'));
    await expect(drop()).rejects.toThrow('Create failed');
  });

  it('detaches a single child, and never imports a mutable URL when copying fails', async () => {
    const drop = (node: string) => prepareOtherCanvasDrop(JSON.stringify({ ...ref, node }), 'p', 'current', position);
    const snapshot = await drop('text');
    expect(snapshot?.nodes).toHaveLength(1);
    expect(snapshot?.nodes[0].parentId).toBeUndefined();
    expect(snapshot?.edges).toEqual([]);
    expect(copyFreezoneAssets).not.toHaveBeenCalled();
    vi.mocked(copyFreezoneAssets).mockResolvedValue({ mapping: {}, failed: [{ source: image, reason: 'unavailable' }] });
    await expect(drop('photo')).rejects.toThrow('Media unavailable');
  });
});

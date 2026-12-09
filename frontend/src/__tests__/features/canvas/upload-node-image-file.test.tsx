// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { uploadFreezoneImage } from '@/api/ops';
import { prepareNodeImageFromFile } from '@/features/canvas/application/imageData';
import { CANVAS_NODE_TYPES, type UploadImageNodeData } from '@/features/canvas/domain/canvasNodes';
import { UploadNode } from '@/features/canvas/nodes/UploadNode';
import { useCanvasStore } from '@/stores/canvasStore';
import { toast } from 'sonner';

vi.mock('@xyflow/react', async (importOriginal) => ({
  ...await importOriginal<typeof import('@xyflow/react')>(),
  Handle: () => null,
  NodeResizeControl: () => null,
  NodeToolbar: () => null,
  useStore: (selector: (state: { transform: number[]; nodeLookup: Map<string, unknown> }) => unknown) =>
    selector({ transform: [0, 0, 1], nodeLookup: new Map() }),
  useUpdateNodeInternals: () => () => {},
}));
vi.mock('@/features/viewer-kit/three-d/ThreeDDirectorDialog', () => ({
  ThreeDDirectorDialog: () => null,
}));
vi.mock('@/lib/url-params', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/lib/url-params')>(),
  readUrl: () => ({ project: 'demo' }),
}));
vi.mock('@/api/ops', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/api/ops')>(),
  uploadFreezoneImage: vi.fn(),
}));
vi.mock('@/features/canvas/application/imageData', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/features/canvas/application/imageData')>(),
  prepareNodeImageFromFile: vi.fn(),
}));
vi.mock('sonner', () => ({ toast: { error: vi.fn() } }));

const createObjectURL = vi.fn(() => 'blob:preview');
const stableUrl = 'https://example.test/portrait.jpg';

function selectFile(file: File) {
  const id = useCanvasStore.getState().addNode(CANVAS_NODE_TYPES.upload, { x: 0, y: 0 });
  if (!id) throw new Error('Could not set up upload node');
  const readData = () =>
    useCanvasStore.getState().nodes.find((node) => node.id === id)?.data as UploadImageNodeData;
  const { container } = render(
    <UploadNode id={id} type={CANVAS_NODE_TYPES.upload} data={readData()} selected={false}
      dragging={false} draggable selectable deletable isConnectable zIndex={0}
      positionAbsoluteX={0} positionAbsoluteY={0} />,
  );
  fireEvent.change(container.querySelector('input[type="file"]')!, { target: { files: [file] } });
  return readData;
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.stubGlobal('ResizeObserver', class {
    observe() {}
    disconnect() {}
  });
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = createObjectURL.mockReturnValue('blob:preview');
    static revokeObjectURL = vi.fn();
  });
  vi.mocked(uploadFreezoneImage).mockResolvedValue({ url: stableUrl, filename: 'portrait.jpg', size: 4 });
  vi.mocked(prepareNodeImageFromFile).mockResolvedValue({
    imageUrl: 'blob:preview', previewImageUrl: 'blob:preview', aspectRatio: '4:3',
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('canvas upload node image files', () => {
  it.each([
    ['portrait.HEIC', 'image/heic'],
    ['portrait.HEIF', ''],
    ['portrait.img', 'image/heic'],
  ])('reports unsupported format before preview or upload for %s (%s)', (name, type) => {
    const file = new File(['heif'], name, { type });
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const readData = selectFile(file);

    expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('HEIC/HEIF'), expect.anything());
    expect(warn).toHaveBeenCalledWith(
      '[canvas-upload] Unsupported image format',
      { name, type, size: file.size },
    );
    expect(readData().imageUrl).toBeNull();
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(createObjectURL).not.toHaveBeenCalled();
    expect(uploadFreezoneImage).not.toHaveBeenCalled();
  });

  it('leaves regular image files untouched', async () => {
    const file = new File(['png'], 'poster.png', { type: 'image/png' });
    selectFile(file);

    await waitFor(() => expect(uploadFreezoneImage).toHaveBeenCalledWith('demo', file, file.name));
    expect(toast.error).not.toHaveBeenCalled();
  });
});

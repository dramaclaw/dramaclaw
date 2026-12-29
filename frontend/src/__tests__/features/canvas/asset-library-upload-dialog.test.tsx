// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import * as library from '@/api/library';
import { AssetLibraryUploadDialog } from '@/features/canvas/ui/AssetLibraryUploadDialog';
import { SaveLibraryAsset } from '@/features/canvas/ui/SaveLibraryAsset';
import { ASSET_CATEGORIES } from '@/features/canvas/ui/assetLibraryItems';
import * as runtime from '@/lib/runtime-config';
import * as params from '@/lib/url-params';

const FOLDERS = [
  {
    key: 'other' as const,
    label: '待分类资产',
    items: [],
    system: true,
    uploadable: true,
  },
];

const CATEGORIES = [
  {
    key: 'other' as const,
    labelKey: 'canvas.assetLibrary.category.other',
    media: ['image' as const, 'video' as const],
  },
];

function renderDialog(onSubmit = vi.fn(), organization = false) {
  render(
    <AssetLibraryUploadDialog
      open
      organization={organization}
      folders={FOLDERS}
      categories={CATEGORIES}
      onCreateFolder={vi.fn()}
      onSubmit={onSubmit}
      onClose={vi.fn()}
    />,
  );
  return onSubmit;
}

describe('AssetLibraryUploadDialog', () => {
  afterEach(() => vi.restoreAllMocks());

  beforeEach(() => {
    Object.defineProperty(URL, 'createObjectURL', {
      configurable: true,
      value: vi.fn(() => 'blob:preview'),
    });
    Object.defineProperty(URL, 'revokeObjectURL', {
      configurable: true,
      value: vi.fn(),
    });
  });

  it('节点保存只提交当前素材，失败后可改名重试', async () => {
    vi.spyOn(runtime, 'libraryOssEnabled').mockReturnValue(true);
    vi.spyOn(params, 'readUrl').mockReturnValue({ project: 'demo', canvas: 'one', compose: null });
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('image', { headers: { 'Content-Type': 'image/png' } }));
    vi.spyOn(library, 'fetchCatalog').mockResolvedValue({ organization: true, editable: true, items: [], mine: [] });
    const upload = vi.spyOn(library, 'uploadLibraryAsset').mockRejectedValueOnce(new Error('重名')).mockResolvedValue(true);
    render(<QueryClientProvider client={new QueryClient()}>
      <SaveLibraryAsset toolbar url="/node.png" label="夜景" />
    </QueryClientProvider>);
    fireEvent.click(screen.getByRole('button', { name: '添加到资产库' }));
    const preview = await screen.findByTitle('node.png');
    expect(screen.queryByLabelText('选择本地文件')).toBeNull();
    expect(screen.queryByText('继续添加')).toBeNull();
    expect(screen.queryByLabelText('移除 node.png')).toBeNull();
    fireEvent.drop(preview, { dataTransfer: { files: [new File(['x'], 'new.png', { type: 'image/png' })] } });
    expect(screen.queryByTitle('new.png')).toBeNull();
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'org' } });
    const submit = screen.getByRole('button', { name: '上传 1 项' });
    fireEvent.click(submit);
    expect(await screen.findByRole('alert')).toHaveTextContent('重名');
    fireEvent.change(screen.getByLabelText('资产名称'), { target: { value: '夜景2' } });
    fireEvent.click(submit);
    await waitFor(() => expect(screen.queryByTitle('node.png')).toBeNull());
    expect(upload).toHaveBeenCalledTimes(2);
    expect(upload).toHaveBeenLastCalledWith('demo', upload.mock.calls[0][1], '夜景2', 'other', 'other', 'org');
  });

  it('资产管理页仍可追加文件并批量上传', () => {
    const submit = vi.fn();
    render(<AssetLibraryUploadDialog open destination="personal" folders={[]}
      categories={CATEGORIES} onSubmit={submit} onClose={vi.fn()} />);
    const files = ['a.png', 'b.png'].map(name => new File(['x'], name, { type: 'image/png' }));
    fireEvent.change(screen.getByLabelText('选择本地文件'), { target: { files: [files[0]] } });
    expect(screen.getByText('继续添加')).toBeInTheDocument();
    fireEvent.drop(screen.getByTitle('a.png'), { dataTransfer: { files: [files[1]] } });
    fireEvent.click(screen.getByRole('button', { name: '上传 2 项' }));
    expect(submit.mock.calls[0][0]).toMatchObject(files.map(file => ({ file })));
  });

  it('默认不向组织发布，主动勾选共享后无需项目文件夹', () => {
    const submit = renderDialog(vi.fn(), true);
    const share = screen.getByRole('checkbox', { name: '组织共享' });
    expect(share).not.toBeChecked();
    const file = new File(['image'], 'hero.png', { type: 'image/png' });
    fireEvent.change(screen.getByLabelText('选择本地文件'), { target: { files: [file] } });
    fireEvent.click(share);
    expect(screen.queryByRole('button', { name: '选择保存位置' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '上传 1 项' }));
    expect(submit).toHaveBeenCalledWith([{ file, media: 'image' }], 'other', null, 'org');
  });

  it('明确展示拖放入口与支持格式', () => {
    renderDialog();

    expect(screen.getByText('拖放文件到这里，或点击选择')).toBeInTheDocument();
    expect(screen.getByText(/jpg\/jpeg\/png\/webp/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '上传' })).toBeDisabled();
  });

  it('不支持的文件不会静默消失', () => {
    renderDialog();
    const file = new File(['notes'], 'notes.txt', { type: 'text/plain' });

    fireEvent.change(screen.getByLabelText('选择本地文件'), {
      target: { files: [file] },
    });

    expect(screen.getByRole('alert')).toHaveTextContent(
      '1 个文件格式不受支持，已自动忽略',
    );
  });

  it('显示选择数量，并在选定保存位置后用明确文案提交', () => {
    const onSubmit = renderDialog();
    const file = new File(['image'], 'cover.png', { type: 'image/png' });

    fireEvent.change(screen.getByLabelText('选择本地文件'), {
      target: { files: [file] },
    });
    expect(screen.getByTitle('cover.png')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '上传 1 项' })).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: '选择保存位置' }));
    fireEvent.click(screen.getByRole('button', { name: '待分类资产' }));
    fireEvent.click(screen.getByRole('button', { name: '上传 1 项' }));

    expect(onSubmit).toHaveBeenCalledWith(
      [{ file, media: 'image' }],
      'other',
      null,
    );
  });

  it('音频上传可沿用人物标签且保留音频媒体与用户保存位置', () => {
    const onSubmit = vi.fn();
    render(<AssetLibraryUploadDialog open folders={FOLDERS}
      categories={ASSET_CATEGORIES.filter(category => category.media.includes('audio'))}
      allowedMedia={['audio']} onCreateFolder={vi.fn()} onSubmit={onSubmit} onClose={vi.fn()} />);
    const input = screen.getByLabelText('选择本地文件');
    expect(input).toHaveAttribute('accept', 'audio/*');
    const file = new File(['voice'], 'hero.mp3', { type: 'audio/mpeg' });
    fireEvent.change(input, { target: { files: [file] } });
    fireEvent.click(screen.getByRole('button', { name: '选择保存位置' }));
    fireEvent.click(screen.getByRole('button', { name: '待分类资产' }));
    fireEvent.click(screen.getByRole('button', { name: '选择标签' }));
    fireEvent.click(screen.getByRole('button', { name: '人物' }));
    fireEvent.click(screen.getByRole('button', { name: '上传 1 项' }));
    expect(onSubmit).toHaveBeenCalledWith([{ file, media: 'audio' }], 'other', 'character');
  });
});

// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { VoiceSelectionModal } from '@/features/canvas/nodes/VoiceSelectionModal';
import { ConfirmDialogHost } from '@/components/confirm-dialog-host';
import { deleteFreezoneAudioVoice, fetchFreezoneAudioReferences } from '@/api/ops';

vi.mock('@/lib/url-params', async (original) => ({
  ...(await original<typeof import('@/lib/url-params')>()),
  readUrl: () => ({ project: 'proj_1' }),
}));

const deleted = new Set<string>();

vi.mock('@/api/ops', async (original) => ({
  ...(await original<typeof import('@/api/ops')>()),
  deleteFreezoneAudioVoice: vi.fn(async (_project: string, voiceId: string) => {
    deleted.add(voiceId);
  }),
  fetchFreezoneAudioReferences: vi.fn(async () => ({
    available: [
      {
        scope: 'character',
        character_name: '旁白',
        label: '角色声线',
        url: '/static/projects/proj_1/voice.mp3',
      },
      {
        scope: 'user_custom',
        voice_id: 'fv_a',
        label: '可莉',
        url: '/api/v1/projects/proj_1/freezone/audio/voices/fv_a/media',
      },
      {
        scope: 'user_custom',
        voice_id: 'fv_b',
        label: '迪卢克',
        url: '/api/v1/projects/proj_1/freezone/audio/voices/fv_b/media',
      },
      { scope: 'user_custom', voice_id: 'fv_c', label: '没有文件', url: '' },
    ].filter((item) => !deleted.has(String(item.voice_id))),
  })),
}));

const played: string[] = [];
let paused = 0;

class FakeAudio {
  src = '';
  paused = true;
  private listeners: Record<string, Array<() => void>> = {};
  addEventListener(name: string, cb: () => void) {
    (this.listeners[name] ??= []).push(cb);
  }
  play() {
    this.paused = false;
    played.push(this.src);
    return Promise.resolve();
  }
  pause() {
    if (!this.paused) paused += 1;
    this.paused = true;
  }
  emit(name: string) {
    this.listeners[name]?.forEach((cb) => cb());
  }
}

let lastAudio: FakeAudio | null = null;

beforeEach(() => {
  deleted.clear();
  vi.mocked(deleteFreezoneAudioVoice).mockClear();
  played.length = 0;
  paused = 0;
  vi.stubGlobal(
    'Audio',
    class extends FakeAudio {
      constructor() {
        super();
        // eslint-disable-next-line @typescript-eslint/no-this-alias
        lastAudio = this;
      }
    },
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderModal(onClose = vi.fn()) {
  return render(
    <VoiceSelectionModal
      open
      onClose={onClose}
      currentRef={{ scope: 'none' } as never}
      onPick={vi.fn()}
    />,
  );
}

it('试听：点播放出声，再点暂停，换一条先停上一条', async () => {
  renderModal();
  const playA = await screen.findByRole('button', { name: /试听「可莉」/ });
  fireEvent.click(playA);
  expect(played).toEqual(['/api/v1/projects/proj_1/freezone/audio/voices/fv_a/media']);
  await screen.findByRole('button', { name: '暂停试听' });

  fireEvent.click(screen.getByRole('button', { name: /试听「迪卢克」/ }));
  expect(played[1]).toBe('/api/v1/projects/proj_1/freezone/audio/voices/fv_b/media');
  expect(paused).toBe(1);
  await waitFor(() => expect(screen.getByRole('button', { name: /试听「可莉」/ })).toBeTruthy());

  fireEvent.click(screen.getByRole('button', { name: '暂停试听' }));
  expect(paused).toBe(2);
  await waitFor(() => expect(screen.queryByRole('button', { name: '暂停试听' })).toBeNull());
});

it('试听：播完自动复位，没有音频文件的音色不显示播放按钮', async () => {
  renderModal();
  fireEvent.click(await screen.findByRole('button', { name: /试听「可莉」/ }));
  await screen.findByRole('button', { name: '暂停试听' });
  lastAudio?.emit('ended');
  await waitFor(() => expect(screen.queryByRole('button', { name: '暂停试听' })).toBeNull());
  expect(screen.getByText('没有文件')).toBeTruthy();
  expect(screen.queryByRole('button', { name: /试听「没有文件」/ })).toBeNull();
});

it('试听：关闭弹窗时停止播放', async () => {
  const view = renderModal();
  fireEvent.click(await screen.findByRole('button', { name: /试听「可莉」/ }));
  view.rerender(
    <VoiceSelectionModal open={false} onClose={vi.fn()} currentRef={{ scope: 'none' } as never} onPick={vi.fn()} />,
  );
  expect(lastAudio?.paused).toBe(true);
});

it('删除：确认后删除并刷新列表，取消不删，角色声线不能删', async () => {
  render(
    <>
      <VoiceSelectionModal
        open
        onClose={vi.fn()}
        currentRef={{ scope: 'none' } as never}
        onPick={vi.fn()}
      />
      <ConfirmDialogHost />
    </>,
  );
  await screen.findByText('角色声线');
  expect(screen.queryByRole('button', { name: /删除「角色声线」/ })).toBeNull();

  fireEvent.click(screen.getByRole('button', { name: '删除「可莉」' }));
  fireEvent.click(await screen.findByRole('button', { name: '取消' }));
  await waitFor(() => expect(screen.queryByText('删除音色「可莉」？')).toBeNull());
  expect(deleteFreezoneAudioVoice).not.toHaveBeenCalled();

  const loads = vi.mocked(fetchFreezoneAudioReferences).mock.calls.length;
  fireEvent.click(screen.getByRole('button', { name: '删除「可莉」' }));
  await screen.findByText('删除音色「可莉」？');
  fireEvent.click(screen.getByRole('button', { name: '删除' }));
  await waitFor(() =>
    expect(deleteFreezoneAudioVoice).toHaveBeenCalledWith('proj_1', 'fv_a'),
  );
  await waitFor(() => expect(screen.queryByText('可莉')).toBeNull());
  expect(vi.mocked(fetchFreezoneAudioReferences).mock.calls.length).toBeGreaterThan(loads);
  expect(screen.getByText('迪卢克')).toBeTruthy();
});

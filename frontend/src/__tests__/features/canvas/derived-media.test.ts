// SPDX-License-Identifier: Elastic-2.0
import { describe, it, expect, vi, beforeEach } from 'vitest';
const mocks = vi.hoisted(() => ({
  awaitTaskCompletion: vi.fn(),
  apiCall: vi.fn(),
}));
vi.mock('@/api/tasks', () => ({
  ...mocks,
  isTaskPollTimeoutError: () => false,
}));
vi.mock('@/api/client', () => ({ apiCall: mocks.apiCall }));
vi.mock('@/api/ops', () => ({
  fetchFreezoneJobResult: vi.fn().mockResolvedValue(null),
}));
vi.mock('@/features/canvas/application/resumeGeneration', () => ({
  CLEARED_GENERATION_TASK_FIELDS: {
    isGenerating: false,
    generationTaskKey: null,
  },
  generationTaskDescriptor: (r: { task_key: string }) => ({
    generationTaskKey: r.task_key,
  }),
}));
import {
  completeDerivedMedia,
  generateDerivedMedia,
} from '@/features/canvas/application/derivedMedia';
describe('derived media task lifecycle', () => {
  beforeEach(() => vi.clearAllMocks());
  it.each(['svg', 'gif'] as const)('blocks %s generation without a quoted model', async (kind) => {
    const update = vi.fn();
    for (const model of [undefined, { id: 'empty', apiModel: '  ' }]) {
      await generateDerivedMedia('p', 'n', kind, '/source.png', undefined, 'canvas', update, model);
      expect(mocks.apiCall).not.toHaveBeenCalled();
      expect(update).toHaveBeenLastCalledWith(expect.objectContaining({
        isGenerating: false, generationError: expect.stringMatching(/刷新.*报价/),
      }));
    }
  });
  it.each(['svg', 'gif'] as const)('publishes a native %s without waiting for a video task', async (kind) => {
    mocks.apiCall.mockResolvedValueOnce({ task_type: 'freezone_gen', task_key: 'image', job_id: 'job' });
    mocks.awaitTaskCompletion.mockResolvedValueOnce({ result: { output_url: '/result.' + kind } });
    const update = vi.fn();
    await generateDerivedMedia('p', 'n', kind, '/source.png', undefined, 'canvas', update, {
      id: 'fast-option', apiModel: 'LingShan-G26-Fast', catalogId: 'fast-id',
    });
    expect(mocks.apiCall).toHaveBeenCalledWith(
      'projects/p/freezone/image/' + (kind === 'svg' ? 'vectorize' : 'animate'),
      expect.objectContaining({ json: {
        image_url: '/source.png', canvas_id: 'canvas', node_id: 'n',
        model: 'LingShan-G26-Fast', catalog_id: 'fast-id',
      } }),
    );
    expect(mocks.awaitTaskCompletion).toHaveBeenCalledTimes(1);
    expect(update).toHaveBeenLastCalledWith(
      expect.objectContaining({ imageUrl: '/result.' + kind, isGenerating: false }),
    );
  });
  it('submits the quoted Pro model and preserves the choice on a failed node', async () => {
    mocks.apiCall.mockRejectedValueOnce(new Error('failed'));
    const update = vi.fn();
    await generateDerivedMedia('p', 'n', 'gif', '/source.png', undefined, 'canvas', update, {
      id: 'pro-option', apiModel: 'LingShan-G26-Pro', catalogId: 'pro-id',
    });
    expect(mocks.apiCall).toHaveBeenCalledWith(
      'projects/p/freezone/image/animate',
      expect.objectContaining({ json: expect.objectContaining({
        model: 'LingShan-G26-Pro', catalog_id: 'pro-id',
      }) }),
    );
    expect(update).toHaveBeenCalledWith(expect.objectContaining({
      derivedImageModelId: 'pro-option',
    }));
  });
  it('persists child identity before waiting and finishes as GIF', async () => {
    mocks.awaitTaskCompletion
      .mockResolvedValueOnce({
        result: {
          output_url: '/video.mp4',
          gif_task_key: 'child',
          gif_job_id: 'c',
        },
      })
      .mockResolvedValueOnce({ result: { gif_url: '/image.gif' } });
    const update = vi.fn();
    await completeDerivedMedia(
      'p',
      { task_type: 'freezone_video_gen', task_key: 'parent', job_id: 'v' },
      update,
    );
    expect(update).toHaveBeenCalledWith({ sourceVideoUrl: '/video.mp4' });
    expect(update).toHaveBeenCalledWith(
      expect.objectContaining({ generationTaskKey: 'child' }),
    );
    expect(mocks.awaitTaskCompletion).toHaveBeenNthCalledWith(2, 'child', 'p', {
      taskType: 'freezone_image_animate_gif',
    });
    expect(update).toHaveBeenLastCalledWith(
      expect.objectContaining({ imageUrl: '/image.gif', isGenerating: false }),
    );
    expect(mocks.apiCall).not.toHaveBeenCalled();
  });
  it('resumes directly from persisted child', async () => {
    mocks.awaitTaskCompletion.mockResolvedValueOnce({
      result: { gif_url: '/done.gif' },
    });
    const update = vi.fn();
    await completeDerivedMedia(
      'p',
      {
        task_type: 'freezone_image_animate_gif',
        task_key: 'child',
        job_id: 'c',
      },
      update,
    );
    expect(mocks.awaitTaskCompletion).toHaveBeenCalledTimes(1);
    expect(update).toHaveBeenCalledWith(
      expect.objectContaining({ imageUrl: '/done.gif' }),
    );
  });
  it('retry with existing video only submits conversion', async () => {
    mocks.apiCall.mockResolvedValue({
      task_type: 'freezone_image_animate_gif',
      task_key: 'c',
      job_id: 'c',
    });
    mocks.awaitTaskCompletion.mockResolvedValue({
      result: { gif_url: '/ok.gif' },
    });
    await generateDerivedMedia(
      'p',
      'n',
      'gif',
      '/source.png',
      '/video.mp4',
      'canvas',
      vi.fn(),
    );
    expect(mocks.apiCall).toHaveBeenCalledWith(
      'projects/p/freezone/image/animate-gif',
      expect.objectContaining({
        json: {
          video_url: '/video.mp4',
          canvas_id: 'canvas',
          node_id: 'n',
        },
      }),
    );
  });
  it('does not auto-submit conversion when completed video has no child task', async () => {
    mocks.awaitTaskCompletion.mockResolvedValueOnce({
      result: { output_url: '/video.mp4' },
    });
    const update = vi.fn();

    await expect(completeDerivedMedia(
      'p',
      { task_type: 'freezone_video_gen', task_key: 'parent', job_id: 'video-job' },
      update,
    )).rejects.toThrow('转换任务未创建');

    expect(update).toHaveBeenCalledWith({ sourceVideoUrl: '/video.mp4' });
    expect(mocks.apiCall).not.toHaveBeenCalled();
  });
});

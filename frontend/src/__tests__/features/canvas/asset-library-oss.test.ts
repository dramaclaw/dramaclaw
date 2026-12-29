// SPDX-License-Identifier: Elastic-2.0
import { afterEach, describe, expect, it, vi } from 'vitest';
import { BackendStatusError } from '@/features/canvas/domain/backendErrors';
import { confirmDialog } from '@/components/confirm-dialog-host';
import { apiCall } from '@/api/client';
import { forProject, removeLibraryAsset, uploadLibraryAsset } from '@/api/library';
import { normalizeLibraryList } from '@/features/canvas/ui/assetLibraryItems';

vi.mock('@/components/confirm-dialog-host', () => ({ confirmDialog: vi.fn() }));
vi.mock('@/api/client', () => ({ apiCall: vi.fn() }));
vi.mock('@/api/ops', () => ({ deleteFreezoneVideoCharacterLibraryItem: vi.fn() }));

const ticket = { id: 'abc', url: 'https://assets.example.test/staging/abc', headers: { 'Content-Type': 'image/png' } };
const file = new File(['test'], 'photo.PNG', { type: 'image/png' });

describe('OSS asset library', () => {
  afterEach(() => { vi.resetAllMocks(); vi.unstubAllGlobals(); });

  it.each(['project', 'org', 'personal'] as const)('uploads %s bytes without application cookies', async scope => {
    vi.mocked(apiCall).mockResolvedValueOnce(ticket);
    const direct = vi.fn().mockResolvedValue({ ok: true });
    vi.stubGlobal('fetch', direct);
    await uploadLibraryAsset('p', file, 'photo', 'scene', 'custom', scope);
    expect(apiCall).toHaveBeenNthCalledWith(1, 'projects/p/library/uploads', {
      method: 'POST', json: { name: 'photo', size: 4, ext: 'png', category: 'scene', scope,
        ...(scope !== 'project' ? { original_filename: 'photo.PNG' } : {}),
        folder: scope === 'project' ? 'custom' : null },
    });
    expect(direct).toHaveBeenCalledWith(ticket.url, {
      method: 'PUT', headers: ticket.headers, body: file, credentials: 'omit', redirect: 'error',
    });
    expect(apiCall).toHaveBeenNthCalledWith(2, 'projects/p/library/uploads/abc/complete',
      expect.objectContaining({ method: 'POST' }));
  });

  it('never registers a failed upload or falls back to local storage', async () => {
    vi.mocked(apiCall).mockResolvedValueOnce(ticket);
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 403 }));
    await expect(uploadLibraryAsset('p', file, 'photo', 'other', 'other', 'project')).rejects.toThrow('403');
    expect(apiCall).toHaveBeenCalledTimes(1);
  });

  it('resolves a shared selection to a stable project reference before sending', async () => {
    const [entry] = normalizeLibraryList([{ id: 'org:a', scope: 'org', image_urls: ['/org/a'] }]);
    vi.mocked(apiCall).mockResolvedValueOnce({ id: 'oss:a', image_urls: ['/projects/p/media/a'] });
    const ref = await forProject('p', entry);
    expect(ref.url).toBe('/projects/p/media/a');
    expect(await forProject('p', ref)).toBe(ref);
    expect(apiCall).toHaveBeenCalledTimes(1);
    await removeLibraryAsset('p', 'org:a');
    expect(apiCall).toHaveBeenLastCalledWith('projects/p/library/org/a', { method: 'DELETE' });
  });

  it.each([true, false])('asks before completing duplicate content (confirmed=%s)', async confirmed => {
    vi.mocked(apiCall).mockResolvedValueOnce(ticket).mockRejectedValueOnce(
      new BackendStatusError('duplicate', 422, { detail: 'DUPLICATE_CONTENT' }),
    );
    const put = vi.fn().mockResolvedValue({ ok: true });
    vi.stubGlobal('fetch', put);
    vi.mocked(confirmDialog).mockResolvedValueOnce(confirmed);
    expect(await uploadLibraryAsset('p', file, 'photo', 'other', 'other', 'personal')).toBe(confirmed);
    expect(put).toHaveBeenCalledOnce();
    expect(apiCall).toHaveBeenCalledTimes(confirmed ? 3 : 2);
    if (confirmed) expect(apiCall).toHaveBeenLastCalledWith('projects/p/library/uploads/abc/complete',
      expect.objectContaining({ searchParams: { allow_duplicate: true } }));
  });

  it('imports the chosen image from a multi-image personal item and removes only the catalog entry', async () => {
    const [, entry] = normalizeLibraryList([{ id: 'personal:a', scope: 'personal', image_urls: ['/a', '/b'] }]);
    vi.mocked(apiCall).mockResolvedValueOnce({ id: 'oss:a', image_urls: ['/p/1', '/p/2'] });
    expect((await forProject('p', entry)).url).toBe('/p/2');
    expect(apiCall).toHaveBeenCalledWith('projects/p/library/personal/a/import', { method: 'POST' });
    await removeLibraryAsset('p', entry.id!);
    expect(apiCall).toHaveBeenLastCalledWith('projects/p/library/personal/a', { method: 'DELETE' });
  });
});

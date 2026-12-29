// SPDX-License-Identifier: Elastic-2.0
import { ApiError, BackendStatusError } from '@/features/canvas/domain/backendErrors';
import { confirmDialog } from '@/components/confirm-dialog-host';
import i18n from 'i18next';
import { apiCall } from './client';
import { libraryOssEnabled } from '@/lib/runtime-config';
import { normalizeLibraryList, type LibraryItem } from '@/features/canvas/ui/assetLibraryItems';
import { deleteFreezoneVideoCharacterLibraryItem } from './ops';

export type AssetDestination = 'personal' | 'org';
export type LibraryScope = 'all' | 'project' | AssetDestination | 'mine';
export interface Catalog {
  organization: boolean;
  editable: boolean;
  items: unknown[];
  mine: string[];
  admin?: boolean;
  can_manage?: boolean;
  can_import?: boolean;
  total?: number;
  counts?: Record<string,number>;
  folders?: {id:string; name:string}[];
  permissions?: Record<string,{mine:boolean;can_manage:boolean;can_publish:boolean}>;
}

export function canImportFromCatalog(catalog?: Catalog | null): boolean {
  return catalog?.can_import ?? (catalog?.editable === true);
}

const root = (project: string) => `projects/${encodeURIComponent(project)}/library`;
function assetPath(project: string, id: string) {
  const [scope, key] = id.split(':');
  if (!key || (scope !== 'personal' && scope !== 'org')) throw new Error('Invalid library item');
  return `${root(project)}/${scope}/${encodeURIComponent(key)}`;
}

export function fetchCatalog(project: string, searchParams: Record<string,string | number | boolean> = {}) {
  return libraryOssEnabled() ? apiCall<Catalog>(root(project), { searchParams }) : Promise.resolve(null);
}

function libraryError(error: unknown): never {
  if ((error instanceof ApiError || error instanceof BackendStatusError) && error.status === 409 &&
      (error.body as { detail?: string })?.detail === 'Name already exists') {
    throw new Error(i18n.t('canvas.assetLibrary.nameTaken'));
  }
  throw error;
}

export async function uploadLibraryAsset(project: string, file: File, name: string,
  category: string, folder: string, scope: 'project' | AssetDestination) {
  if (scope !== 'project') {
    if (!file.size) throw new Error(i18n.t('canvas.assetLibrary.emptyFile'));
    if (file.size > 200 * 1024 * 1024) throw new Error(i18n.t('canvas.assetLibrary.tooLarge'));
    if (!/\.(jpg|jpeg|png|webp|mp4|mov|mp3|wav)$/i.test(file.name)) throw new Error(i18n.t('canvas.assetLibrary.unsupported'));
  }
  const ticket = await apiCall<{ id: string; url: string; headers: Record<string, string> }>(
    `${root(project)}/uploads`, {
      method: 'POST',
      json: { name, ...(scope === 'project' ? {} : { original_filename: file.name }), size: file.size, ext: file.name.split('.').pop()?.toLowerCase(),
        category, folder: scope === 'project' || /^[0-9a-f]{32}$/.test(folder) ? folder : null, scope },
    },
  ).catch(libraryError);
  const result = await fetch(ticket.url, {
    method: 'PUT', headers: ticket.headers, body: file, credentials: 'omit', redirect: 'error',
  });
  if (!result.ok) throw new Error(`OSS upload failed (HTTP ${result.status})`);
  const complete = `${root(project)}/uploads/${ticket.id}/complete`;
  try {
    await apiCall(complete, { method: 'POST', timeout: false });
  } catch (err) {
    if (!(err instanceof ApiError || err instanceof BackendStatusError) ||
        (err.body as { detail?: string })?.detail !== 'DUPLICATE_CONTENT') libraryError(err);
    if (!await confirmDialog({ description: i18n.t('canvas.assetLibrary.duplicate') })) return false;
    await apiCall(complete, { method: 'POST', timeout: false, searchParams: { allow_duplicate: true } });
  }
  return true;
}

export function removeLibraryAsset(project: string, id: string) {
  return id.startsWith('org:') || id.startsWith('personal:')
    ? apiCall(assetPath(project, id), { method: 'DELETE' })
    : deleteFreezoneVideoCharacterLibraryItem(project, id);
}

export function publishAsset(project: string, id: string) {
  return apiCall(`${root(project)}/publish`, { method: 'POST', searchParams: { item_id: id, confirmed: true }, timeout: false });
}

export function updateLibraryAsset(project: string, id: string, changes: { name?: string; category?: string }) {
  return apiCall(assetPath(project, id), { method: 'PATCH', json: changes }).catch(libraryError);
}

export async function forProject(project: string, entry: LibraryItem): Promise<LibraryItem> {
  if (!entry.id || (entry.raw.scope !== 'org' && entry.raw.scope !== 'personal')) return entry;
  return importLibraryAsset(project, entry.id, entry.fileIndex);
}

export async function importLibraryAsset(project: string, id: string, fileIndex = 0) {
  const item = await apiCall(`${assetPath(project, id)}/import`, { method: 'POST' });
  const result = normalizeLibraryList([item])[fileIndex];
  if (!result) throw new Error('Missing project asset');
  return result;
}

export function orgFolder(method: 'POST' | 'PATCH' | 'DELETE', id?: string, name?: string) {
  return apiCall<{ id: string }>(`org/library/folders${id ? '/' + encodeURIComponent(id) : ''}`, {
    method, ...(name ? { json: { name } } : {}),
  });
}

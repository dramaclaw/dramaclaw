// SPDX-License-Identifier: Elastic-2.0
import { apiCall } from './client';
import { libraryOssEnabled } from '@/lib/runtime-config';
import { normalizeLibraryList, type LibraryItem } from '@/features/canvas/ui/assetLibraryItems';
import { deleteFreezoneVideoCharacterLibraryItem } from './ops';

export type LibraryScope = 'all' | 'project' | 'org' | 'mine';
export interface Catalog {
  organization: boolean;
  editable: boolean;
  items: unknown[];
  mine: string[];
  admin?: boolean;
  total?: number;
  counts?: Record<string,number>;
  folders?: {id:string; name:string}[];
  permissions?: Record<string,{mine:boolean;can_manage:boolean;can_publish:boolean}>;
}

const root = (project: string) => `projects/${encodeURIComponent(project)}/library`;
const orgPath = (project: string, id: string) =>
  `${root(project)}/org/${encodeURIComponent(id.slice(4))}`;

export function fetchCatalog(project: string, searchParams: Record<string,string | number | boolean> = {}) {
  return libraryOssEnabled() ? apiCall<Catalog>(root(project), { searchParams }) : Promise.resolve(null);
}

export async function uploadLibraryAsset(project: string, file: File, name: string,
  category: string, folder: string, scope: 'project' | 'org') {
  const ticket = await apiCall<{ id: string; url: string; headers: Record<string, string> }>(
    `${root(project)}/uploads`, {
      method: 'POST',
      json: { name, size: file.size, ext: file.name.split('.').pop()?.toLowerCase(),
        category, folder: scope === 'project' || /^[0-9a-f]{32}$/.test(folder) ? folder : null, scope },
    },
  );
  const result = await fetch(ticket.url, {
    method: 'PUT', headers: ticket.headers, body: file, credentials: 'omit', redirect: 'error',
  });
  if (!result.ok) throw new Error(`OSS upload failed (HTTP ${result.status})`);
  await apiCall(`${root(project)}/uploads/${ticket.id}/complete`, { method: 'POST', timeout: false });
}

export function removeLibraryAsset(project: string, id: string) {
  return id.startsWith('org:')
    ? apiCall(orgPath(project, id), { method: 'DELETE' })
    : deleteFreezoneVideoCharacterLibraryItem(project, id);
}

export function publishAsset(project: string, id: string) {
  return apiCall(`${root(project)}/publish`, { method: 'POST', searchParams: { item_id: id, confirmed: true }, timeout: false });
}

export function renameOrgAsset(project: string, id: string, name: string) {
  return apiCall(orgPath(project, id), { method: 'PATCH', json: { name } });
}

export async function forProject(project: string, entry: LibraryItem): Promise<LibraryItem> {
  if (!entry.id || entry.raw.scope !== 'org') return entry;
  const item = await apiCall(`${orgPath(project, entry.id)}/import`, { method: 'POST' });
  const [result] = normalizeLibraryList([item]);
  if (!result) throw new Error('Missing project asset');
  return result;
}

export function orgFolder(method: 'POST' | 'PATCH' | 'DELETE', id?: string, name?: string) {
  return apiCall<{ id: string }>(`org/library/folders${id ? '/' + encodeURIComponent(id) : ''}`, {
    method, ...(name ? { json: { name } } : {}),
  });
}

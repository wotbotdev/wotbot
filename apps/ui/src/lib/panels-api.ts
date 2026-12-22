import { httpClient, httpJson } from '@/lib/http-client';
import { type WotCapability } from '@/components/panels/web-interface-model';

export interface PanelRecord {
  id: string;
  title: string;
  capabilities: WotCapability[];
  data?: Record<string, string>;
  source_thread_id: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface PanelVersion {
  id: string;
  panel_id: string;
  version: number;
  source: 'initial' | 'manual' | 'ai' | 'restore' | string;
  title: string;
  capabilities: WotCapability[];
  data?: Record<string, string>;
  created_at: string | null;
}

interface PanelListResponse {
  items: PanelRecord[];
}

interface PanelVersionsResponse {
  items: PanelVersion[];
}

export async function fetchPanels(): Promise<PanelRecord[]> {
  const json = await httpJson<PanelListResponse>('/panels');
  return json.items;
}

export async function updatePanel(
  id: string,
  patch: {
    title: string;
  },
): Promise<PanelRecord> {
  return httpJson<PanelRecord>(`/panels/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
}

export async function fetchPanelVersions(id: string): Promise<PanelVersion[]> {
  const json = await httpJson<PanelVersionsResponse>(
    `/panels/${encodeURIComponent(id)}/versions`,
  );
  return json.items;
}

export async function restorePanelVersion(
  id: string,
  versionId: string,
): Promise<PanelRecord> {
  return httpJson<PanelRecord>(
    `/panels/${encodeURIComponent(id)}/versions/${encodeURIComponent(versionId)}/restore`,
    { method: 'POST' },
  );
}

export async function deletePanel(id: string): Promise<void> {
  await httpClient(`/panels/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  });
}

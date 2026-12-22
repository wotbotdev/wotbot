import { httpClient, httpJson } from '@/lib/http-client';
import type {
  ShareCandidates,
  ShareLevel,
  ThingAccess,
} from '@/lib/things-api';
import { type WotCapability } from '@/components/panels/web-interface-model';

export interface PanelRecord {
  id: string;
  title: string;
  /** `manage` for its owner and admins, else what it is shared for. */
  access: ThingAccess;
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

export async function fetchPanel(id: string): Promise<PanelRecord> {
  return httpJson<PanelRecord>(`/panels/${encodeURIComponent(id)}`);
}

/** One share: for a person, for a group, or with neither for the whole tenant. */
export interface PanelShare {
  user_id: string | null;
  group_id: string | null;
  level: ShareLevel;
  /** The panel works for them without access to its Things of their own. */
  includes_things: boolean;
  /** The panel does more by now than what this share includes. */
  outdated: boolean;
  name?: string | null;
}

export interface PanelThing {
  id: string;
  /** Null once the Thing is gone, or when the caller has no access to it. */
  title: string | null;
  capabilities: { ops: string[]; affordances: string[] }[];
  may_share: boolean;
}

type WithThings<T> = T & { things: boolean };

/** Whom the caller may share with; `things`: including access to the Things. */
export interface PanelShareCandidates {
  everyone: boolean;
  groups: WithThings<ShareCandidates['groups'][number]>[];
  people: WithThings<ShareCandidates['people'][number]>[];
}

export interface PanelSharing {
  version_id: string | null;
  things: PanelThing[];
  may_include_things: boolean;
  has_data: boolean;
  shares: PanelShare[];
  may_share_with: PanelShareCandidates;
}

export async function fetchPanelSharing(id: string): Promise<PanelSharing> {
  return httpJson<PanelSharing>(`/panels/${encodeURIComponent(id)}/shares`);
}

/** Replaces all of a panel's shares; an empty list shares it with nobody. */
export async function savePanelShares(
  id: string,
  body: {
    version_id: string | null;
    approve_changes: boolean;
    shares: {
      user_id: string | null;
      group_id: string | null;
      level: ShareLevel;
      include_things: boolean;
    }[];
  },
): Promise<PanelSharing> {
  return httpJson<PanelSharing>(`/panels/${encodeURIComponent(id)}/shares`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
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

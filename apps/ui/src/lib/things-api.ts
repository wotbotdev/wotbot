import { httpClient, httpJson } from '@/lib/http-client';

/** What the signed-in user may do with a Thing. */
export type ThingAccess = 'manage' | 'use' | 'view';

export type ShareLevel = 'view' | 'use';

/** Who a Thing is shared with, as admins see it in listings. */
export interface ThingSharingSummary {
  /** The level shared with everyone in the tenant, or null. */
  everyone: ShareLevel | null;
  /** How many groups have a share of their own. Missing from older backends. */
  groups?: number;
  /** How many people have a share of their own. */
  people: number;
}

/** One share: for a person, for a group, or with neither for everyone in the tenant. */
export interface ThingShare {
  user_id: string | null;
  group_id?: string | null;
  level: ShareLevel;
  created_by?: string | null;
  created_at?: string | null;
}

export interface ThingRecord {
  id: string;
  title: string;
  description: string;
  tags: string[];
  origin: {
    kind: 'manual' | 'discovery';
    provider?: string;
    source_id?: string;
    external_id?: string;
  };
  document?: Record<string, unknown>;
  json?: string;
  /** Missing from older backends, which let everyone manage Things. */
  access?: ThingAccess;
  /** Only for those who manage the Thing. */
  sharing?: ThingSharingSummary;
}

/** Whether the user may change, share and remove the Thing. */
export function managesThing(thing: Pick<ThingRecord, 'access'>): boolean {
  return (thing.access ?? 'manage') === 'manage';
}

/** Whether the user may write properties and invoke actions. */
export function operatesThing(thing: Pick<ThingRecord, 'access'>): boolean {
  return (thing.access ?? 'manage') !== 'view';
}

/** A short line on who may see a Thing, for those who manage it. */
export function describeSharing(sharing: ThingSharingSummary): string {
  const everyone = sharing.everyone ? `Everyone can ${sharing.everyone}` : null;
  const groups = sharing.groups ?? 0;
  const others = [
    groups > 0 ? `${groups} ${groups === 1 ? 'group' : 'groups'}` : null,
    sharing.people > 0
      ? `${sharing.people} ${sharing.people === 1 ? 'person' : 'people'}`
      : null,
  ].filter((part) => part !== null);
  if (everyone) return [everyone, ...others].join(' · ');
  return others.length > 0
    ? `Shared with ${others.join(' and ')}`
    : 'Admins only';
}

/** Whether a share is for the whole tenant. */
export function isForEveryone(
  share: Pick<ThingShare, 'user_id' | 'group_id'>,
): boolean {
  return share.user_id === null && (share.group_id ?? null) === null;
}

export interface EnrichmentDiffItem {
  kind: 'prefix' | 'type' | 'unit';
  path: string;
  value: unknown;
  label: string;
  rationale?: string;
}

export interface ShaclFinding {
  severity: string;
  message: string;
  focus_node?: string;
  focus_label?: string;
  result_path?: string;
  source_shape?: string;
}

export interface EnrichmentValidation {
  ok: boolean;
  attempts: number;
  unknown_iris?: string[];
  warnings?: string[];
  shacl_conforms?: boolean;
  shacl_findings?: ShaclFinding[];
}

export interface EnrichmentResult {
  enriched: Record<string, unknown>;
  diff: EnrichmentDiffItem[];
  validation: EnrichmentValidation;
}

interface ThingListResponse {
  items: ThingRecord[];
  total: number;
}

function parseThingRecord(value: unknown): ThingRecord {
  const v = value as ThingRecord;
  return {
    ...v,
    json: v.document ? JSON.stringify(v.document, null, 2) : undefined,
  };
}

export async function fetchThings(
  page: number,
  perPage: number,
  search: string,
  originKind?: string,
): Promise<{ data: ThingRecord[]; total: number }> {
  const query = new URLSearchParams({
    page: String(page),
    per_page: String(perPage),
  });
  if (search.trim()) query.set('q', search.trim());
  if (originKind) query.set('origin_kind', originKind);

  const json = await httpJson<ThingListResponse>(`/things?${query.toString()}`);
  return {
    data: json.items.map(parseThingRecord),
    total: json.total,
  };
}

export async function fetchThing(id: string): Promise<ThingRecord> {
  const json = await httpJson(`/things/${encodeURIComponent(id)}`);
  return parseThingRecord(json);
}

export async function createThing(
  document: Record<string, unknown>,
): Promise<ThingRecord> {
  const json = await httpJson('/things', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(document),
  });
  return parseThingRecord(json);
}

export async function updateThing(
  id: string,
  document: Record<string, unknown>,
): Promise<ThingRecord> {
  const json = await httpJson(`/things/${encodeURIComponent(id)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(document),
  });
  return parseThingRecord(json);
}

export async function enrichThing(
  id: string,
  document: Record<string, unknown>,
): Promise<EnrichmentResult> {
  return httpJson<EnrichmentResult>(
    `/things/${encodeURIComponent(id)}/enrich`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ document }),
    },
  );
}

export async function deleteThing(id: string): Promise<void> {
  await httpClient(`/things/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

export async function fetchThingShares(id: string): Promise<ThingShare[]> {
  const json = await httpJson<{ shares: ThingShare[] }>(
    `/things/${encodeURIComponent(id)}/shares`,
  );
  return json.shares;
}

/** Replaces all of a Thing's shares; an empty list shares it with nobody. */
export async function saveThingShares(
  id: string,
  shares: Pick<ThingShare, 'user_id' | 'group_id' | 'level'>[],
): Promise<ThingShare[]> {
  const json = await httpJson<{ shares: ThingShare[] }>(
    `/things/${encodeURIComponent(id)}/shares`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ shares }),
    },
  );
  return json.shares;
}

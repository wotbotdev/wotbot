import type { Pausing } from '@/lib/pausing';
import { httpClient, httpJson } from '@/lib/http-client';

/** A person of the current tenant, as its admins see them. */
export interface TenantUser extends Pausing {
  id: string;
  email: string;
  display_name: string;
  role: 'member' | 'admin';
  is_active: boolean;
  signed_in: boolean;
  /** Got the account by the tenant's rule for joining, not by invitation. */
  joined_automatically: boolean;
  last_login_at: string | null;
}

export interface UserGroup {
  id: string;
  name: string;
  /** The provider's group that decides who is in it; null if filled by hand. */
  login_group: string | null;
  /** The IDs of its members. */
  members: string[];
  /** Those of its members who manage the Things that belong to it. */
  admins?: string[];
  /** The provider's group that decides who administers it; null if chosen by hand. */
  admin_login_group?: string | null;
}

const JSON_HEADERS = { 'Content-Type': 'application/json' };

function groupPath(groupId: string): string {
  return `/groups/${encodeURIComponent(groupId)}`;
}

export function personName(
  user: Pick<TenantUser, 'email' | 'display_name'> | undefined,
  userId: string,
): string {
  if (!user) return userId;
  return user.display_name || user.email;
}

export async function fetchUsers(): Promise<TenantUser[]> {
  return (await httpJson<{ items: TenantUser[] }>('/users')).items;
}

export async function fetchGroups(): Promise<UserGroup[]> {
  return (await httpJson<{ items: UserGroup[] }>('/groups')).items;
}

export async function createGroup(name: string): Promise<UserGroup> {
  return httpJson<UserGroup>('/groups', {
    method: 'POST',
    headers: JSON_HEADERS,
    body: JSON.stringify({ name }),
  });
}

export async function updateGroup(
  groupId: string,
  change: Partial<
    Pick<UserGroup, 'name' | 'login_group' | 'admin_login_group'>
  >,
): Promise<UserGroup> {
  return httpJson<UserGroup>(groupPath(groupId), {
    method: 'PATCH',
    headers: JSON_HEADERS,
    body: JSON.stringify(change),
  });
}

export async function deleteGroup(groupId: string): Promise<void> {
  await httpClient(groupPath(groupId), { method: 'DELETE' });
}

export async function setGroupMember(
  groupId: string,
  userId: string,
  isMember: boolean,
): Promise<void> {
  await httpClient(
    `${groupPath(groupId)}/members/${encodeURIComponent(userId)}`,
    { method: isMember ? 'PUT' : 'DELETE' },
  );
}

/** Lets a member manage the Things that belong to the group, or no longer. */
export async function setGroupAdmin(
  groupId: string,
  userId: string,
  isAdmin: boolean,
): Promise<void> {
  await httpClient(
    `${groupPath(groupId)}/admins/${encodeURIComponent(userId)}`,
    { method: isAdmin ? 'PUT' : 'DELETE' },
  );
}

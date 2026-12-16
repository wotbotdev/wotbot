'use client';

import { ProvidersPanel } from '@/components/settings/authentication';
import { TenantsPanel } from '@/components/settings/tenants-panel';
import { SystemInfoPanel } from '@/components/settings/system-info-panel';
import {
  AuditPanel,
  PlatformKeysPanel,
  ProfilesPanel,
} from '@/components/settings/platform-panels';
import { usePlatformSection } from './navigation';

const panels = {
  tenants: TenantsPanel,
  authentication: ProvidersPanel,
  profiles: ProfilesPanel,
  keys: PlatformKeysPanel,
  audit: AuditPanel,
  system: SystemInfoPanel,
};

export default function PlatformPage() {
  const section = usePlatformSection();
  const Panel = panels[section.id];
  return <Panel />;
}

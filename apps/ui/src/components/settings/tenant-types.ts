export const featureLabels = {
  external_discovery: 'External discovery',
  thing_operations: 'Write properties and invoke actions',
  code_execution: 'Python execution',
  virtual_things: 'Virtual Things',
  panels: 'Generated panels',
};
export type Feature = keyof typeof featureLabels;
/** Who gets an account at their first sign-in. */
export type JoinRule = { group: string } | { claim: string; value: string };
export interface Tenant {
  id: string;
  title: string;
  description: string;
  prompt_extra: string;
  oidc_provider: string | null;
  /** Null: only invited people. */
  join_rule: JoinRule | null;
  login_url?: string | null;
  inference_profile: string | null;
  index_status: string;
  sync_pending: boolean;
  status: 'active' | 'suspended';
  features: Partial<Record<Feature, boolean>>;
  branding?: { app_name?: string; logo_url?: string; primary_color?: string };
}
export interface TenantData {
  tenants: Tenant[];
  profiles: { name: string; model: string; embedding_model: string }[];
  /** Features this deployment runs without, for every tenant. */
  unavailable: Feature[];
}

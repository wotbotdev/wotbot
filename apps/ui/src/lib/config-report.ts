/** One allowlisted setting, as reported by the backend's `GET /api/config`. */
export interface ConfigField {
  name: string;
  value: string | number | boolean | null;
  configured: boolean;
  is_default: boolean;
  secret: boolean;
  note: string | null;
}

export interface ConfigSection {
  key: string;
  title: string;
  fields: ConfigField[];
}

export interface ConfigReport {
  version: string;
  sections: ConfigSection[];
}

/** Display form for a reported value; secrets already arrive as placeholders. */
export function formatConfigValue(field: ConfigField): string {
  if (field.value === null || field.value === '') {
    return 'not set';
  }
  return String(field.value);
}

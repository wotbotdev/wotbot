import { TenantEditor } from '@/components/settings/tenant-editor';

export default async function EditTenantPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return <TenantEditor key={id} id={id} />;
}

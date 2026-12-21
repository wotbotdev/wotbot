import { headers } from 'next/headers';
import { UI_TENANT } from '@/lib/tenant-routing';
import { LoginForm } from './login-form';

export default async function LoginPage() {
  return <LoginForm fixed={(await headers()).has(UI_TENANT)} />;
}

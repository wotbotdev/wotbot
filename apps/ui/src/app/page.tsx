import { redirect } from 'next/navigation';

// The UI manages the catalog; conversations happen in the host's chat client.
export default function RootPage() {
  redirect('/things');
}

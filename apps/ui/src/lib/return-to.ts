export function getFirstSearchParam(
  value: string | string[] | undefined,
): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

export function getLocalReturnTo(
  returnTo: string | undefined,
  fallback: string,
) {
  // Browsers read `/\host` like `//host`: another site.
  if (
    !returnTo ||
    !returnTo.startsWith('/') ||
    returnTo.startsWith('//') ||
    returnTo.split('').some((char) => char.charCodeAt(0) < 32) ||
    returnTo.includes('\\')
  ) {
    return fallback;
  }

  return returnTo;
}

export function withReturnTo(href: string, returnTo: string | undefined) {
  if (!returnTo) {
    return href;
  }

  const separator = href.includes('?') ? '&' : '?';
  return `${href}${separator}returnTo=${encodeURIComponent(returnTo)}`;
}

export function isCollectionReturnTo(returnTo: string, collectionPath: string) {
  return (
    returnTo === collectionPath || returnTo.startsWith(`${collectionPath}?`)
  );
}

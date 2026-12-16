const configuredApiBase = String(import.meta.env.VITE_API_URL || '').replace(/\/$/, '');
const sameOriginApiProxy = configuredApiBase === '/api';
const apiBase = sameOriginApiProxy ? '' : configuredApiBase;
export const cloudIdentityEnabled = Boolean(configuredApiBase);
export function identityUrl(path: string) {
  return sameOriginApiProxy ? path : apiBase ? `${apiBase}${path}` : path;
}

export async function identityApi(path: string, options: RequestInit = {}) {
  if (!apiBase) throw new Error('Cloud accounts are not configured for this CREDX deployment.');
  const response = await fetch(identityUrl(path), {
    ...options,
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      'X-CREDX-Request': '1',
      ...(options.headers || {}),
    },
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || 'Could not contact the account service.');
  return data;
}

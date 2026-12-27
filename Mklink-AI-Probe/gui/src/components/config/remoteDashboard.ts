import { tr } from '../../composables/useLanguage'
import { frontendFetch } from '../../lib/frontendControl'
import { requestError } from '../../lib/requestError'
import { API_BASE } from '../../lib/runtimeEndpoint'

export interface DashboardEndpoint { url: string; token: string }

// Use the same runtime for both requests, even if the local backend changes.
export async function openRemoteDashboard(
  { url, token }: DashboardEndpoint, signal?: AbortSignal, onCreated?: () => void,
) {
  const base = API_BASE + '/_runtime/remote-windows'
  const post = { method: 'POST', cache: 'no-store', redirect: 'error' } as const
  const response = await frontendFetch(base, {
    ...post, signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url, token }),
  })
  const value = await response.json()
  if (!response.ok) throw new Error(requestError(value.detail, response.status, 'MKLink'))
  if (typeof value.id !== 'string' || !/^[\w-]+$/.test(value.id)) throw new Error('invalid_state')
  const session = base + '/' + value.id
  try {
    onCreated?.()
    signal?.throwIfAborted()
    const opened = await frontendFetch(session + '/open', { ...post, signal })
    if (!opened.ok) throw new Error(tr('打开窗口失败，请重新连接。', 'Could not open the window. Reconnect explicitly.'))
    signal?.throwIfAborted()
  } catch (e) {
    void frontendFetch(session + '/close', post).catch(() => {})
    throw e
  }
}

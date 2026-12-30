/**
 * HTTP client.
 *
 * Two rules shape this module:
 *
 * 1. The access token lives in a module-level variable, never in `localStorage`
 *    or `sessionStorage`. A cross-site scripting bug should not hand an attacker
 *    a durable credential, and the ESLint config forbids the storage APIs
 *    outright.
 * 2. The refresh token is never touched by JavaScript at all - it travels in an
 *    HttpOnly cookie, which is why every request sets `credentials: 'include'`.
 *
 * On a 401 the client performs exactly one refresh attempt and replays the
 * original request. Concurrent 401s share a single in-flight refresh so a burst
 * of requests cannot rotate the token several times in parallel.
 */

import type { ApiErrorBody } from './types'

const API_BASE = '/api/v1' // Demo edition: same-origin local API only.

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly correlationId: string | null
  readonly details: Array<{ location?: string; message?: string }>

  constructor(
    status: number,
    code: string,
    message: string,
    correlationId: string | null,
    details: Array<{ location?: string; message?: string }> = [],
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.correlationId = correlationId
    this.details = details
  }

  /** True when the session is gone and the user has to sign in again. */
  get isSessionExpired(): boolean {
    return this.status === 401
  }

  get isForbidden(): boolean {
    return this.status === 403
  }

  get needsTenantSelection(): boolean {
    return this.code === 'tenant_context_required' || this.code === 'tenant_context_stale'
  }
}

let accessToken: string | null = null
let refreshInFlight: Promise<boolean> | null = null
let onSessionLost: (() => void) | null = null

export function setAccessToken(token: string | null): void {
  accessToken = token
}

export function getAccessToken(): string | null {
  return accessToken
}

export function setSessionLostHandler(handler: (() => void) | null): void {
  onSessionLost = handler
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'PUT' | 'DELETE'
  body?: unknown
  /** Internal: prevents an endless refresh loop. */
  skipRefresh?: boolean
  signal?: AbortSignal
  /**
   * Extra request headers.
   *
   * Exists for `Idempotency-Key`, which the release endpoints require in the
   * header rather than the body. Merged *under* the client's own headers, so a
   * caller can never replace `Authorization` or `Content-Type` - a call site
   * that could rewrite the credential would defeat the point of keeping the
   * token in one module.
   */
  headers?: Record<string, string>
}

async function parseError(response: Response): Promise<ApiError> {
  let code = 'unknown_error'
  let message = `Request failed with status ${response.status}.`
  let correlationId = response.headers.get('X-Correlation-ID')
  let details: Array<{ location?: string; message?: string }> = []
  try {
    const body = (await response.json()) as ApiErrorBody
    if (body?.error) {
      code = body.error.code ?? code
      message = body.error.message ?? message
      correlationId = body.error.correlation_id ?? correlationId
      details = body.error.details ?? []
    }
  } catch {
    // A non-JSON error body (proxy error page, network appliance) must not
    // crash the client; the generic message above is used instead.
  }
  return new ApiError(response.status, code, message, correlationId, details)
}

/**
 * Single-flight token refresh.
 *
 * A burst of 401s must produce exactly one refresh round trip: rotating the
 * refresh token several times in parallel would make all but one of them look
 * like a replay to the backend, which revokes the whole family.
 */
async function refreshAccessToken(): Promise<boolean> {
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      try {
        const response = await fetch(`${API_BASE}/auth/refresh`, {
          method: 'POST',
          credentials: 'include',
          headers: { Accept: 'application/json' },
        })
        if (!response.ok) return false
        const body = (await response.json()) as { access_token: string }
        accessToken = body.access_token
        return true
      } catch {
        return false
      } finally {
        // Cleared synchronously. Every concurrent caller already holds this
        // promise, so clearing here cannot make them miss the result - and it
        // avoids leaving a settled promise around for a later caller to reuse.
        refreshInFlight = null
      }
    })()
  }
  return refreshInFlight
}

/** Test hook: drop any in-flight refresh between test cases. */
export function resetRefreshState(): void {
  refreshInFlight = null
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, skipRefresh = false, signal, headers: extra } = options

  const headers: Record<string, string> = { Accept: 'application/json', ...extra }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (accessToken) headers.Authorization = `Bearer ${accessToken}`

  const response = await fetch(`${API_BASE}${path}`, {
    method,
    headers,
    credentials: 'include',
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  })

  if (response.status === 401 && !skipRefresh) {
    const refreshed = await refreshAccessToken()
    if (refreshed) {
      return request<T>(path, { ...options, skipRefresh: true })
    }
    accessToken = null
    onSessionLost?.()
    throw await parseError(response)
  }

  if (!response.ok) {
    throw await parseError(response)
  }

  if (response.status === 204) {
    return undefined as T
  }
  return (await response.json()) as T
}

/** Options a caller may pass through the `api` helpers. */
type CallOptions = Pick<RequestOptions, 'skipRefresh' | 'signal' | 'headers'>

export const api = {
  get: <T>(path: string, signal?: AbortSignal, options: CallOptions = {}) =>
    request<T>(path, { ...options, method: 'GET', signal: signal ?? options.signal }),
  post: <T>(path: string, body?: unknown, options: CallOptions = {}) =>
    request<T>(path, { ...options, method: 'POST', body }),
  put: <T>(path: string, body?: unknown, options: CallOptions = {}) =>
    request<T>(path, { ...options, method: 'PUT', body }),
  patch: <T>(path: string, body?: unknown, options: CallOptions = {}) =>
    request<T>(path, { ...options, method: 'PATCH', body }),
  delete: <T>(path: string, options: CallOptions = {}) =>
    request<T>(path, { ...options, method: 'DELETE' }),
}

export function buildQuery(params: Record<string, string | number | undefined | null>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue
    search.set(key, String(value))
  }
  const rendered = search.toString()
  return rendered ? `?${rendered}` : ''
}

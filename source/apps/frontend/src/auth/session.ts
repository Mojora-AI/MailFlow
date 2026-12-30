/**
 * Silent session restore from the HttpOnly refresh cookie.
 *
 * Split out of the provider and given a **single-flight lock** for one reason:
 * React 18 StrictMode double-invokes effects in development, and `main.tsx` uses
 * StrictMode. Without a lock the provider would either issue the round trip twice
 * or - worse - guard against that with a ref and then throw the only result away
 * when the first run's cleanup fires. Both are silent failures: the network calls
 * succeed, the UI never leaves its loading state.
 *
 * With the lock, concurrent callers share exactly one `refresh` + one `me`, and
 * every caller receives the same answer.
 */

import { api, setAccessToken } from '@/api/client'
import type { CurrentUser, TokenResponse } from '@/api/types'

let inFlight: Promise<CurrentUser | null> | null = null

/**
 * Restore the session.
 *
 * Resolves with the current user, or with `null` when there is no usable cookie -
 * which is the normal state of a first visit, not an error. It never rejects, so
 * a caller cannot forget to handle the failure path and leave a spinner running.
 */
export function restoreSession(): Promise<CurrentUser | null> {
  if (inFlight) return inFlight

  inFlight = (async () => {
    try {
      // `skipRefresh` matters: without it a 401 here would make the client try to
      // "refresh the refresh", turning one failed restore into three requests and
      // firing the session-lost handler on a perfectly normal first visit.
      const token = await api.post<TokenResponse>('/auth/refresh', undefined, {
        skipRefresh: true,
      })
      setAccessToken(token.access_token)
      return await api.get<CurrentUser>('/auth/me')
    } catch {
      setAccessToken(null)
      return null
    } finally {
      // Cleared synchronously: callers already hold this promise, and the next
      // page initialisation must be able to start a fresh attempt.
      inFlight = null
    }
  })()

  return inFlight
}

/** Test hook: drop any in-flight restore between test cases. */
export function resetSessionRestore(): void {
  inFlight = null
}

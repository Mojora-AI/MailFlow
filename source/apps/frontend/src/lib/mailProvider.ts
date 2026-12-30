/**
 * Which service a mailbox belongs to, and how connected it is.
 *
 * Detection is a heuristic over the address, which is all the API gives us -
 * there is no provider field on `Mailbox`, and inventing one on the client
 * would be guessing dressed up as data. So the result is treated as what it is:
 * a *label for an icon*. Nothing branches on it, and an unrecognised address
 * gets a neutral mail mark rather than a wrong logo.
 *
 * `microsoft_mailbox_id` is the one hard signal available: a mailbox that came
 * through the Graph connection is Microsoft 365 whatever its address says, and
 * that is checked before any domain matching.
 */

import type { Mailbox, MailboxStatus } from '@/api/types'

export type MailProvider =
  | 'microsoft'
  | 'gmail'
  | 'linkedin'
  | 'proton'
  | 'icloud'
  | 'yahoo'
  | 'gmx'
  | 'webde'
  | 'generic'

export interface ProviderInfo {
  provider: MailProvider
  /** Shown in the icon's tooltip and to assistive technology. */
  label: string
}

/**
 * Domain fragments per provider, most specific first.
 *
 * Matched against the host part only. Matching the whole address would let a
 * local part like `gmail-export@example.com` claim to be Gmail.
 */
const DOMAIN_RULES: Array<[MailProvider, string, readonly string[]]> = [
  ['linkedin', 'LinkedIn', ['linkedin.com']],
  ['gmail', 'Gmail', ['gmail.com', 'googlemail.com', 'google.com']],
  ['proton', 'Proton Mail', ['proton.me', 'protonmail.com', 'protonmail.ch', 'pm.me']],
  ['icloud', 'iCloud Mail', ['icloud.com', 'me.com', 'mac.com']],
  ['yahoo', 'Yahoo Mail', ['yahoo.', 'ymail.com', 'rocketmail.com']],
  ['gmx', 'GMX', ['gmx.']],
  ['webde', 'WEB.DE', ['web.de']],
  [
    'microsoft',
    'Microsoft 365',
    ['outlook.', 'hotmail.', 'live.', 'msn.com', 'microsoft.com', 'office365.com', 'onmicrosoft.com'],
  ],
]

export function detectProvider(mailbox: Pick<Mailbox, 'address' | 'microsoft_mailbox_id'>): ProviderInfo {
  // The connection knows better than the domain does.
  if (mailbox.microsoft_mailbox_id) {
    return { provider: 'microsoft', label: 'Microsoft 365' }
  }

  const host = (mailbox.address.split('@')[1] ?? '').toLowerCase()
  if (host) {
    for (const [provider, label, fragments] of DOMAIN_RULES) {
      if (fragments.some((fragment) => host.includes(fragment))) {
        return { provider, label }
      }
    }
  }
  return { provider: 'generic', label: 'E-Mail-Postfach' }
}

/* ------------------------------------------------------------ connection -- */

export type ConnectionState = 'connected' | 'pending' | 'failed' | 'disconnected' | 'unknown'

export interface ConnectionInfo {
  state: ConnectionState
  label: string
  /** The short line under the address. `null` when the state needs no excuse. */
  hint: string | null
}

/**
 * The mailbox status, expressed as a connection.
 *
 * `active` is the only state in which mail actually flows, so it is the only
 * one that earns the gold badge. Everything else says plainly that it does
 * not - a mailbox that is merely "not erroring" must never look connected.
 */
export function connectionFor(status: MailboxStatus | string): ConnectionInfo {
  switch (status) {
    case 'active':
      return { state: 'connected', label: 'Verbunden', hint: null }
    case 'pending':
      return { state: 'pending', label: 'Wird verbunden', hint: 'Verbindung wird eingerichtet' }
    case 'error':
      return { state: 'failed', label: 'Fehler', hint: 'Verbindung prüfen' }
    case 'disabled':
      return { state: 'disconnected', label: 'Nicht verbunden', hint: 'Verbindung erforderlich' }
    default:
      return { state: 'unknown', label: 'Unbekannt', hint: 'Status nicht verfügbar' }
  }
}

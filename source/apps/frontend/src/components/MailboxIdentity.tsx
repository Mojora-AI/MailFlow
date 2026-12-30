/** Neutral provider identification for the explicitly fictional demo. */

import type { Mailbox } from '@/api/types'
import { IconMail } from '@/components/icons'
import {
  connectionFor,
  detectProvider,
  type ConnectionState,
} from '@/lib/mailProvider'

/** Neutral icon only: the demo does not redistribute provider brand marks. */
export function MailboxProviderMark({
  mailbox,
}: {
  mailbox: Pick<Mailbox, 'address' | 'microsoft_mailbox_id'>
}): JSX.Element {
  const { label } = detectProvider(mailbox)

  return (
    <span className="provider-tile" title={label}>
      <span className="visually-hidden">{label}</span>
      <span className="provider-glyph" aria-hidden="true"><IconMail size={15} /></span>
    </span>
  )
}

const STATE_CLASS: Record<ConnectionState, string> = {
  connected: 'is-connected',
  pending: 'is-pending',
  failed: 'is-failed',
  disconnected: 'is-disconnected',
  unknown: 'is-unknown',
}

/**
 * Connection state as a badge.
 *
 * Gold and lit only for `connected`; everything else is grey and flat, so
 * "working" is legible at a glance across a list. The dot is decoration - the
 * word carries the state, and `data-state` carries it for anything that needs
 * the value rather than the label.
 */
export function ConnectionBadge({ status }: { status: string }): JSX.Element {
  const { state, label } = connectionFor(status)
  return (
    <span className={`conn-badge ${STATE_CLASS[state]}`} data-state={state}>
      <span className="conn-dot" aria-hidden="true" />
      {label}
    </span>
  )
}

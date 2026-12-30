/**
 * The one place a queue row's state is turned into something readable.
 *
 * Three signals, never one: a word, a shape and a colour. A reviewer who cannot
 * distinguish the gold from the amber still reads "Blockiert", and a screen
 * reader announces the same sentence the sighted user sees. `data-status`
 * carries the untranslated value so tests - and anything else that needs the
 * machine-readable state - do not depend on the display text.
 */

import type { ReviewQueueItem } from '@/api/types'
import { decisionStateLabel } from '@/lib/labels'
import { queueState, type QueueState } from '@/lib/review'

/** Badge class and glyph per state. The glyph is what survives a colour loss. */
const PRESENTATION: Record<QueueState, { className: string; glyph: string; hint: string }> = {
  ready: { className: 'badge-gold', glyph: '◆', hint: 'Bereit zur Freigabe' },
  blocked: { className: 'badge-danger', glyph: '■', hint: 'Blockiert' },
  review: { className: 'badge-warn', glyph: '▲', hint: 'Prüfung erforderlich' },
  archived: { className: 'badge-ok', glyph: '●', hint: 'Archiviert' },
  failed: { className: 'badge-danger', glyph: '✕', hint: 'Fehlgeschlagen' },
  processing: { className: 'badge-info', glyph: '⋯', hint: 'In Bearbeitung' },
  unsupported: { className: 'badge-warn', glyph: '⊘', hint: 'Nicht unterstützt' },
  unevaluated: { className: 'badge-neutral', glyph: '○', hint: 'Nicht bewertet' },
}

export function QueueStateBadge({ item }: { item: ReviewQueueItem }): JSX.Element {
  const state = queueState(item)
  const { className, glyph } = PRESENTATION[state]
  // The decision's own word when there is one, so the badge says
  // "Bereit zur Freigabe" rather than a coarser grouping - except where the
  // row's state outranks the decision. A file type the pipeline will not read
  // is "Nicht unterstützt" whatever the last evaluation happened to conclude.
  const label =
    item.decision_state && state !== 'unsupported'
      ? decisionStateLabel(item.decision_state)
      : PRESENTATION[state].hint

  return (
    <span
      className={`badge ${className}`}
      data-status={item.decision_state ?? 'unevaluated'}
      data-queue-state={state}
    >
      <span aria-hidden="true" className="badge-glyph">
        {glyph}
      </span>
      {label}
    </span>
  )
}

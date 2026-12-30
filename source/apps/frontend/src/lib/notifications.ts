/**
 * Presentation helpers for the notification centre.
 *
 * Kept apart from the component so the component file exports only components,
 * which is what keeps fast refresh working.
 */

import type { NotificationType } from '@/api/types'

export type NotificationIconKind = 'mail' | 'file' | 'archive' | 'plug' | 'refresh' | 'alert'

const ICON_BY_TYPE: Record<NotificationType, NotificationIconKind> = {
  import_completed: 'mail',
  import_failed: 'alert',
  document_needs_review: 'file',
  document_ready_to_archive: 'file',
  document_archived: 'archive',
  document_archive_failed: 'alert',
  connection_established: 'plug',
  connection_lost: 'alert',
  reauthorization_required: 'plug',
  automation_job_failed: 'refresh',
}

/**
 * Which glyph a notification carries.
 *
 * The icon is deliberately driven by the *type* and not by the severity: two
 * notifications about the same subject should look related even when one of
 * them failed. Severity is carried by colour and by the wording, and the state
 * is always also in the text - never in the colour alone.
 */
export function notificationTypeIcon(type: NotificationType): NotificationIconKind {
  return ICON_BY_TYPE[type] ?? 'alert'
}

const MINUTE = 60
const HOUR = 60 * MINUTE
const DAY = 24 * HOUR

/**
 * "vor 2 Minuten", falling back to a date once that stops being useful.
 *
 * A relative stamp is what makes a notification list readable at a glance; past
 * a couple of days it becomes less informative than the date, so it stops.
 */
export function relativeTime(iso: string, now: Date = new Date()): string {
  const then = new Date(iso)
  if (Number.isNaN(then.getTime())) return '—'

  const seconds = Math.round((now.getTime() - then.getTime()) / 1000)
  if (seconds < 0) return 'gerade eben'
  if (seconds < MINUTE) return 'gerade eben'

  if (seconds < HOUR) {
    const minutes = Math.floor(seconds / MINUTE)
    return `vor ${minutes} Minute${minutes === 1 ? '' : 'n'}`
  }
  if (seconds < DAY) {
    const hours = Math.floor(seconds / HOUR)
    return `vor ${hours} Stunde${hours === 1 ? '' : 'n'}`
  }
  if (seconds < 2 * DAY) return 'gestern'

  return then.toLocaleDateString('de-AT', { day: '2-digit', month: '2-digit', year: 'numeric' })
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleString('de-DE', { dateStyle: 'medium', timeStyle: 'short' })
}

/**
 * The day alone.
 *
 * For values where the time is an artefact rather than information - a date
 * filter's window ends at 23:59:59 because a day has to end somewhere, and
 * showing that back to the reviewer is noise.
 */
export function formatDate(value: string | null | undefined): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleDateString('de-DE', { dateStyle: 'medium' })
}

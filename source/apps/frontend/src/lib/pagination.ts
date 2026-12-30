/**
 * Which page numbers a pager should render.
 *
 * Kept out of the component file so that file exports only components, which is
 * what keeps fast refresh working - and so the windowing can be tested on its
 * own, without a DOM.
 */

/**
 * Everything up to `maxShown`; beyond that the first and last page always, a
 * window around the current one, and `'gap'` where numbers were left out.
 *
 * Rendering every page of a 400-page result is not navigation, it is a wall.
 */
export function paginationItems(
  page: number,
  pages: number,
  maxShown = 7,
): Array<number | 'gap'> {
  if (pages <= 0) return []
  if (pages <= maxShown) {
    return Array.from({ length: pages }, (_, index) => index + 1)
  }

  const shown = new Set<number>([1, pages, page])
  for (const offset of [-1, 1]) {
    const candidate = page + offset
    if (candidate > 1 && candidate < pages) shown.add(candidate)
  }

  // Near either end the window is lopsided, so it is topped up from that side.
  // Without this, page 1 renders "1 2 … 40" and wastes half the control.
  if (page <= 3) {
    for (let n = 2; n <= 4 && n < pages; n += 1) shown.add(n)
  }
  if (page >= pages - 2) {
    for (let n = pages - 3; n < pages; n += 1) if (n > 1) shown.add(n)
  }

  const sorted = [...shown].filter((n) => n >= 1 && n <= pages).sort((a, b) => a - b)
  const items: Array<number | 'gap'> = []
  let previous = 0
  for (const number of sorted) {
    if (previous && number - previous > 1) items.push('gap')
    items.push(number)
    previous = number
  }
  return items
}

/** The "1–20 von 89" line. `total === 0` has no range to state. */
export function pageRangeLabel(page: number, pageSize: number, total: number): string {
  if (total === 0) return 'Keine Einträge'
  const pages = Math.max(1, Math.ceil(total / pageSize))
  const current = Math.min(Math.max(page, 1), pages)
  const from = (current - 1) * pageSize + 1
  const to = Math.min(current * pageSize, total)
  return `${from}–${to} von ${total}`
}

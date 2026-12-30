/**
 * What is currently narrowing the queue, and how to widen it again.
 *
 * The filter controls alone are not an answer to "why am I looking at three
 * documents": a reviewer who scrolled past the bar, or who followed a link,
 * sees the result without seeing the reason. Each active filter is therefore
 * named here in the reviewer's own words - a customer by name, not by id - and
 * each can be lifted on its own, which the reset-everything button cannot do.
 *
 * Nothing is rendered when no filter is active; an empty bar would only be a
 * row of whitespace claiming to be information.
 */

import { IconX } from '@/components/icons'
import type { ActiveFilter } from '@/lib/review'

export function ActiveFilters({
  filters,
  onRemove,
  onReset,
}: {
  filters: ActiveFilter[]
  onRemove: (key: string) => void
  onReset: () => void
}): JSX.Element | null {
  if (filters.length === 0) return null

  return (
    <div className="active-filters" data-testid="active-filters">
      {/* The count lives in the filter panel above; repeating it here would be
          the same number twice on one screen. */}
      <ul className="active-filter-list">
        {filters.map((filter) => (
          <li key={filter.key}>
            <span className="active-filter" data-testid={`active-filter-${filter.key}`}>
              <span className="active-filter-label">{filter.label}</span>
              <span className="active-filter-value">{filter.value}</span>
              <button
                type="button"
                className="active-filter-remove"
                // Named in full, because a bare × tells a screen reader nothing
                // about which of seven filters it would lift.
                aria-label={`Filter ${filter.label} entfernen`}
                data-testid={`remove-filter-${filter.key}`}
                onClick={() => onRemove(filter.key)}
              >
                <IconX size={11} />
              </button>
            </span>
          </li>
        ))}
      </ul>
      <button
        type="button"
        className="ghost small"
        data-testid="reset-filters"
        onClick={onReset}
      >
        Filter zurücksetzen
      </button>
    </div>
  )
}

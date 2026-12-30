/**
 * Choosing a customer or a project, without loading the whole master data.
 *
 * The picker asks the server for a bounded page and narrows it with the same
 * `search` parameter the customer and project lists use. Two reasons that
 * matters beyond politeness to the database:
 *
 * * an installation with a few thousand customers would otherwise ship all of
 *   them into a browser to render a dropdown, and
 * * the *project* list is narrowed by `customer_id` **server side**. Filtering
 *   the projects of the wrong customer out in the browser would be the client
 *   re-implementing a relation the server already owns - and a relation the
 *   server would then have to enforce again anyway.
 *
 * A selection that is no longer in the offered set - deactivated, deleted,
 * renamed out of the search - is still shown as the current value rather than
 * silently disappearing, because a value dropping out of a form is how a
 * confirmed assignment gets cleared by accident.
 */

import { useEffect, useId, useState } from 'react'
import { useQuery } from '@tanstack/react-query'

import { api, buildQuery } from '@/api/client'
import type { Page } from '@/api/types'
import { SearchField } from '@/components/ui'

/** Enough to choose from, few enough that nobody scrolls a thousand rows. */
const PICKER_PAGE_SIZE = 25

/** The shape both master-data lists share for this purpose. */
export interface PickerOption {
  id: string
  name: string
}

/**
 * The customer or project number, read from whichever field carries it.
 *
 * The two lists name it differently - `customer_number` and `project_number` -
 * and it is worth carrying across: two customers may legitimately share a name,
 * and the number is what tells them apart.
 */
function optionNumber(option: Record<string, unknown>, key: string | undefined): string | null {
  if (!key) return null
  const value = option[key]
  return typeof value === 'string' && value !== '' ? value : null
}

/**
 * A debounced value.
 *
 * Typing must not be one request per keystroke; the list catches up once the
 * reviewer pauses.
 */
function useDebounced<T>(value: T, delayMs = 250): T {
  const [settled, setSettled] = useState(value)
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), delayMs)
    return () => clearTimeout(timer)
  }, [value, delayMs])
  return settled
}

export function AssignmentPicker({
  label,
  value,
  currentName,
  path,
  numberKey,
  extraQuery,
  emptyLabel,
  disabled = false,
  enabled = true,
  testId,
  onChange,
}: {
  label: string
  value: string
  /** The name of the current selection, so it survives a narrowing search. */
  currentName?: string | null
  /** `/customers` or `/projects`. */
  path: string
  /** Which field carries the human-readable number, if any. */
  numberKey?: string
  /** Server-side narrowing that is not the search term, e.g. the customer. */
  extraQuery?: Record<string, string | undefined>
  emptyLabel: string
  disabled?: boolean
  /** False when the reviewer may not read this master data at all. */
  enabled?: boolean
  testId: string
  onChange: (id: string) => void
}): JSX.Element {
  const [term, setTerm] = useState('')
  const search = useDebounced(term)
  const selectId = useId()

  const query = useQuery({
    queryKey: ['picker', path, extraQuery, search],
    queryFn: () =>
      api.get<Page<PickerOption & Record<string, unknown>>>(
        `${path}${buildQuery({ page_size: PICKER_PAGE_SIZE, search, ...extraQuery })}`,
      ),
    enabled,
  })

  const options = query.data?.items ?? []
  const total = query.data?.total ?? 0
  // The current selection is always offerable, even when the search or the
  // customer filter would exclude it.
  const selectionMissing = Boolean(value) && !options.some((option) => option.id === value)

  return (
    <div className="assignment-picker" data-testid={testId}>
      <SearchField
        label={`${label} suchen`}
        value={term}
        placeholder={`${label} suchen …`}
        onChange={setTerm}
      />
      <label htmlFor={selectId}>
        <span>{label}</span>
        <select
          id={selectId}
          value={value}
          disabled={disabled || !enabled}
          data-testid={`${testId}-select`}
          onChange={(event) => onChange(event.target.value)}
        >
          <option value="">{emptyLabel}</option>
          {selectionMissing ? (
            <option value={value}>
              {currentName ?? 'Aktuelle Zuordnung'} (aktuell zugeordnet)
            </option>
          ) : null}
          {options.map((option) => {
            const number = optionNumber(option, numberKey)
            return (
              <option key={option.id} value={option.id}>
                {option.name}
                {number ? ` (${number})` : ''}
              </option>
            )
          })}
        </select>
      </label>
      {!enabled ? (
        <p className="small faint">Ihre Rolle erlaubt keinen Zugriff auf diese Liste.</p>
      ) : total > options.length ? (
        <p className="small faint" data-testid={`${testId}-more`}>
          {options.length} von {total} werden angezeigt. Suchen Sie, um die Liste
          einzugrenzen.
        </p>
      ) : null}
    </div>
  )
}

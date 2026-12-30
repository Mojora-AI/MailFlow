/**
 * Global search: the header field plus the command palette behind it.
 *
 * The field in the header is a button, not an input. It looks like an input
 * because that is what the reference shows and what people click, but the real
 * input lives in the palette - one input, one piece of state, and no need to
 * hand focus between two of them.
 *
 * Everything the palette shows comes from `/search`, which gates each entity
 * type on its own permission and returns the route for each hit. The frontend
 * therefore never decides what a user may find, and never builds a URL from a
 * search result.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'

import { api, buildQuery } from '@/api/client'
import type { SearchHit, SearchHitType, SearchResponse } from '@/api/types'
import { useAuth } from '@/auth/context'
import {
  IconBriefcase,
  IconBuilding,
  IconFileText,
  IconInbox,
  IconMail,
  IconSearch,
} from '@/components/icons'
import { ErrorBanner } from '@/components/ui'

/** Below this the backend answers with nothing, so the palette says so first. */
const MIN_QUERY_LENGTH = 2
const DEBOUNCE_MS = 200

const GROUP_LABEL: Record<SearchHitType, string> = {
  message: 'E-Mails',
  document: 'Dokumente',
  customer: 'Kunden',
  project: 'Projekte',
  mailbox: 'Postfächer',
}

/** Group order in the palette. Not alphabetical - most-searched first. */
const GROUP_ORDER: SearchHitType[] = ['message', 'document', 'customer', 'project', 'mailbox']

function hitIcon(type: SearchHitType): JSX.Element {
  switch (type) {
    case 'message':
      return <IconMail size={16} />
    case 'document':
      return <IconFileText size={16} />
    case 'customer':
      return <IconBuilding size={16} />
    case 'project':
      return <IconBriefcase size={16} />
    case 'mailbox':
      return <IconInbox size={16} />
  }
}

/** True on macOS, where the shortcut is ⌘K rather than Ctrl+K. */
function isMac(): boolean {
  if (typeof navigator === 'undefined') return false
  return /Mac|iPhone|iPad/i.test(navigator.platform || navigator.userAgent)
}

export function GlobalSearch(): JSX.Element {
  const navigate = useNavigate()
  const { activeTenant } = useAuth()

  const [open, setOpen] = useState(false)
  const [term, setTerm] = useState('')
  const [debounced, setDebounced] = useState('')
  const [cursor, setCursor] = useState(0)

  const inputRef = useRef<HTMLInputElement>(null)
  const openerRef = useRef<HTMLButtonElement>(null)
  const dialogRef = useRef<HTMLDivElement>(null)

  const shortcutLabel = useMemo(() => (isMac() ? '⌘ K' : 'Ctrl K'), [])

  // ---- the shortcut -------------------------------------------------------
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent): void {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        // Chrome focuses its own address bar on Ctrl+K; this is ours.
        event.preventDefault()
        setOpen(true)
        return
      }
      if (event.key === 'Escape' && open) {
        event.preventDefault()
        setOpen(false)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open])

  // Focus the input when the palette appears, and hand focus back to the
  // opener when it closes, so the keyboard never lands nowhere.
  useEffect(() => {
    if (open) {
      inputRef.current?.focus()
    } else {
      setCursor(0)
      openerRef.current?.focus({ preventScroll: true })
    }
  }, [open])

  // ---- debounce -----------------------------------------------------------
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(term.trim()), DEBOUNCE_MS)
    return () => clearTimeout(timer)
  }, [term])

  const enabled = open && debounced.length >= MIN_QUERY_LENGTH
  const query = useQuery({
    queryKey: ['global-search', activeTenant?.tenant_id, debounced],
    // React Query hands in an abort signal and cancels superseded runs with it,
    // so a fast typist never has an older answer overwrite a newer one.
    queryFn: ({ signal }) =>
      api.get<SearchResponse>(`/search${buildQuery({ q: debounced, limit: 20 })}`, signal),
    enabled,
    staleTime: 15_000,
  })

  const results = useMemo(() => query.data?.results ?? [], [query.data])

  const grouped = useMemo(() => {
    return GROUP_ORDER.map((type) => ({
      type,
      hits: results.filter((hit) => hit.type === type),
    })).filter((group) => group.hits.length > 0)
  }, [results])

  /** The flat order the arrow keys walk, matching what is on screen. */
  const ordered = useMemo(() => grouped.flatMap((group) => group.hits), [grouped])

  useEffect(() => {
    setCursor(0)
  }, [debounced])

  const openHit = useCallback(
    (hit: SearchHit) => {
      setOpen(false)
      setTerm('')
      navigate(hit.path)
    },
    [navigate],
  )

  function onInputKeyDown(event: React.KeyboardEvent<HTMLInputElement>): void {
    if (event.key === 'ArrowDown') {
      event.preventDefault()
      setCursor((index) => (ordered.length === 0 ? 0 : (index + 1) % ordered.length))
    } else if (event.key === 'ArrowUp') {
      event.preventDefault()
      setCursor((index) =>
        ordered.length === 0 ? 0 : (index - 1 + ordered.length) % ordered.length,
      )
    } else if (event.key === 'Enter') {
      event.preventDefault()
      const hit = ordered[cursor]
      if (hit) openHit(hit)
    }
  }

  const skipped = query.data?.skipped_types ?? []

  return (
    <>
      <button
        ref={openerRef}
        type="button"
        className="search-trigger"
        aria-label="Globale Suche"
        aria-keyshortcuts="Control+K Meta+K"
        onClick={() => setOpen(true)}
      >
        <IconSearch size={16} />
        <span className="search-trigger-text">Suchen …</span>
        <kbd className="kbd">{shortcutLabel}</kbd>
      </button>

      {open ? (
        <div
          className="palette-backdrop"
          role="presentation"
          onMouseDown={(event) => {
            // Only a click on the backdrop itself closes; a drag that ends
            // outside the dialog must not.
            if (event.target === event.currentTarget) setOpen(false)
          }}
        >
          <div
            ref={dialogRef}
            className="palette"
            role="dialog"
            aria-modal="true"
            aria-label="Globale Suche"
          >
            <div className="palette-input">
              <IconSearch size={18} />
              <input
                ref={inputRef}
                type="text"
                value={term}
                placeholder="E-Mails, Dokumente, Kunden suchen …"
                aria-label="Suchbegriff"
                autoComplete="off"
                onChange={(event) => setTerm(event.target.value)}
                onKeyDown={onInputKeyDown}
              />
              <kbd className="kbd">Esc</kbd>
            </div>

            <div className="palette-body">
              {debounced.length > 0 && debounced.length < MIN_QUERY_LENGTH ? (
                <p className="palette-hint">Bitte mindestens {MIN_QUERY_LENGTH} Zeichen eingeben.</p>
              ) : null}

              {debounced.length === 0 ? (
                <p className="palette-hint">
                  Durchsucht E-Mails, Dokumente, Kunden, Projekte und Postfächer des aktiven
                  Unternehmens.
                </p>
              ) : null}

              {enabled && query.isPending ? (
                <p className="palette-hint" role="status">
                  Wird gesucht …
                </p>
              ) : null}

              <ErrorBanner error={query.error} />

              {enabled && query.data && ordered.length === 0 && !query.isPending ? (
                <p className="palette-hint" data-testid="search-empty">
                  Keine Treffer für „{debounced}“.
                </p>
              ) : null}

              {grouped.length > 0 ? (
                <ul className="palette-results" role="listbox" aria-label="Suchergebnisse">
                  {grouped.map((group) => (
                    <li key={group.type} className="palette-group">
                      <div className="palette-group-label">{GROUP_LABEL[group.type]}</div>
                      <ul>
                        {group.hits.map((hit) => {
                          const index = ordered.indexOf(hit)
                          return (
                            <li key={`${hit.type}:${hit.id}`}>
                              <button
                                type="button"
                                role="option"
                                aria-selected={index === cursor}
                                className={`palette-hit${index === cursor ? ' is-active' : ''}`}
                                onMouseEnter={() => setCursor(index)}
                                onClick={() => openHit(hit)}
                              >
                                <span className="palette-hit-icon" aria-hidden="true">
                                  {hitIcon(hit.type)}
                                </span>
                                <span className="palette-hit-text">
                                  <span className="palette-hit-title truncate">{hit.title}</span>
                                  {hit.subtitle ? (
                                    <span className="palette-hit-sub truncate">
                                      {hit.subtitle}
                                      {hit.detail ? ` · ${hit.detail}` : ''}
                                    </span>
                                  ) : null}
                                </span>
                              </button>
                            </li>
                          )
                        })}
                      </ul>
                    </li>
                  ))}
                </ul>
              ) : null}

              {enabled && skipped.length > 0 ? (
                <p className="palette-note">
                  Nicht durchsucht (fehlende Berechtigung):{' '}
                  {skipped.map((type) => GROUP_LABEL[type]).join(', ')}.
                </p>
              ) : null}
            </div>

            <div className="palette-footer">
              <span>
                <kbd className="kbd">↑</kbd> <kbd className="kbd">↓</kbd> Auswählen
              </span>
              <span>
                <kbd className="kbd">↵</kbd> Öffnen
              </span>
              <span>
                <kbd className="kbd">Esc</kbd> Schließen
              </span>
            </div>
          </div>
        </div>
      ) : null}
    </>
  )
}

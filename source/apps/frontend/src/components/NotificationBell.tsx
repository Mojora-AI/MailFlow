/**
 * The notification centre: the bell, its unread badge and the panel.
 *
 * Polling, not a socket. The unread count is one indexed count query on a timer;
 * a WebSocket would add a connection to operate and keep alive for information
 * that is minutes-fresh by nature. The panel refetches when it opens, so what a
 * person actually looks at is never older than the click that opened it.
 *
 * Nothing here invents an event. Every row was written by a domain service at
 * the moment the thing happened.
 */

import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '@/api/client'
import type {
  Notification,
  NotificationSeverity,
  Page,
  UnreadCountResponse,
} from '@/api/types'
import { useAuth } from '@/auth/context'
import {
  IconAlert,
  IconArchive,
  IconBell,
  IconFileText,
  IconMail,
  IconPlug,
  IconRefresh,
} from '@/components/icons'
import { ErrorBanner, LoadingRow } from '@/components/ui'
import { formatDateTime } from '@/lib/format'
import { notificationTypeIcon, relativeTime } from '@/lib/notifications'

/** Slow on purpose: this runs for as long as the tab is open. */
const UNREAD_POLL_MS = 45_000
const PANEL_PAGE_SIZE = 8

const SEVERITY_CLASS: Record<NotificationSeverity, string> = {
  info: 'is-info',
  success: 'is-success',
  warning: 'is-warning',
  error: 'is-error',
  critical: 'is-error',
}

const ICONS = {
  mail: <IconMail size={15} />,
  file: <IconFileText size={15} />,
  archive: <IconArchive size={15} />,
  plug: <IconPlug size={15} />,
  refresh: <IconRefresh size={15} />,
  alert: <IconAlert size={15} />,
} as const

export function NotificationBell(): JSX.Element {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { activeTenant } = useAuth()

  const [open, setOpen] = useState(false)
  const containerRef = useRef<HTMLDivElement>(null)
  const buttonRef = useRef<HTMLButtonElement>(null)

  const unread = useQuery({
    queryKey: ['notifications-unread', activeTenant?.tenant_id],
    queryFn: () => api.get<UnreadCountResponse>('/notifications/unread-count'),
    refetchInterval: UNREAD_POLL_MS,
    refetchOnWindowFocus: true,
  })

  const list = useQuery({
    queryKey: ['notifications', activeTenant?.tenant_id],
    queryFn: () =>
      api.get<Page<Notification>>(`/notifications?page=1&page_size=${PANEL_PAGE_SIZE}`),
    // Fetched only while the panel is open; opening is what makes it current.
    enabled: open,
  })

  const markRead = useMutation({
    mutationFn: (id: string) => api.post<Notification>(`/notifications/${id}/read`),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['notifications'] })
      await queryClient.invalidateQueries({ queryKey: ['notifications-unread'] })
    },
  })

  const markAllRead = useMutation({
    mutationFn: () => api.post<{ updated: number }>('/notifications/read-all'),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['notifications'] })
      await queryClient.invalidateQueries({ queryKey: ['notifications-unread'] })
    },
  })

  // Close on an outside click or on Escape - the two ways people expect to
  // dismiss a popover.
  useEffect(() => {
    if (!open) return
    function onPointerDown(event: MouseEvent): void {
      if (!containerRef.current?.contains(event.target as Node)) setOpen(false)
    }
    function onKeyDown(event: KeyboardEvent): void {
      if (event.key === 'Escape') {
        setOpen(false)
        buttonRef.current?.focus({ preventScroll: true })
      }
    }
    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  const count = unread.data?.unread ?? 0
  const items = list.data?.items ?? []

  function activate(notification: Notification): void {
    if (notification.read_at === null) markRead.mutate(notification.id)
    if (notification.action_path) {
      setOpen(false)
      navigate(notification.action_path)
    }
  }

  return (
    <div className="bell-wrap" ref={containerRef}>
      <button
        ref={buttonRef}
        type="button"
        className="bell-button"
        aria-label={
          count > 0 ? `Mitteilungen, ${count} ungelesen` : 'Mitteilungen, keine ungelesenen'
        }
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((value) => !value)}
      >
        <IconBell size={18} />
        {count > 0 ? (
          <span className="bell-badge" data-testid="unread-badge">
            {count > 99 ? '99+' : count}
          </span>
        ) : null}
      </button>

      {open ? (
        <div className="bell-panel" role="dialog" aria-label="Mitteilungen">
          <div className="bell-panel-head">
            <div>
              <h2>Mitteilungen</h2>
              <p className="bell-panel-sub">
                {count > 0 ? `${count} ungelesen` : 'Alles gelesen'}
              </p>
            </div>
            {count > 0 ? (
              <button
                type="button"
                className="ghost small"
                disabled={markAllRead.isPending}
                onClick={() => markAllRead.mutate()}
              >
                Alle gelesen
              </button>
            ) : null}
          </div>

          <div className="bell-panel-body">
            {list.isPending ? <LoadingRow /> : null}
            <ErrorBanner error={list.error ?? markAllRead.error} />

            {list.data && items.length === 0 ? (
              <p className="palette-hint" data-testid="notifications-empty">
                Keine neuen Mitteilungen.
              </p>
            ) : null}

            {items.length > 0 ? (
              <ul className="bell-list">
                {items.map((notification) => {
                  const isUnread = notification.read_at === null
                  const kind = notificationTypeIcon(notification.notification_type)
                  return (
                    <li key={notification.id}>
                      <button
                        type="button"
                        className={`bell-item${isUnread ? ' is-unread' : ''} ${
                          SEVERITY_CLASS[notification.severity]
                        }`}
                        data-testid={`notification-${notification.id}`}
                        onClick={() => activate(notification)}
                      >
                        <span className="bell-item-icon" aria-hidden="true">
                          {ICONS[kind]}
                        </span>
                        <span className="bell-item-text">
                          <span className="bell-item-title">
                            {isUnread ? (
                              <span className="bell-dot" aria-label="ungelesen" />
                            ) : null}
                            {notification.title}
                          </span>
                          <span className="bell-item-message">{notification.message}</span>
                          <time
                            className="bell-item-time"
                            dateTime={notification.created_at}
                            title={formatDateTime(notification.created_at)}
                          >
                            {relativeTime(notification.created_at)}
                          </time>
                        </span>
                      </button>
                    </li>
                  )
                })}
              </ul>
            ) : null}
          </div>

          {(list.data?.total ?? 0) > items.length ? (
            <div className="bell-panel-foot">
              <span className="small faint">
                {items.length} von {list.data?.total} angezeigt
              </span>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}

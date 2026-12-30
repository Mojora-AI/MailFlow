/**
 * Application shell: brand, navigation, the always-visible active-tenant
 * indicator and the tenant switcher.
 *
 * Navigation entries are filtered by permission. That is a usability decision -
 * the backend rejects the request regardless of what the menu shows.
 */

import { useState, type ReactElement } from 'react'
import { NavLink, Outlet, useLocation } from 'react-router-dom'

import { useAuth } from '@/auth/context'
import type { Permission } from '@/api/types'
import { Brand } from '@/components/Brand'
import { GlobalSearch } from '@/components/GlobalSearch'
import { NotificationBell } from '@/components/NotificationBell'
import {
  IconBriefcase,
  IconBuilding,
  IconClock,
  IconClose,
  IconDashboard,
  IconFileSearch,
  IconInbox,
  IconLogout,
  IconMail,
  IconMenu,
  IconPlug,
  IconSettings,
  IconShield,
  IconSparkles,
  IconUsers,
} from '@/components/icons'
import { roleLabel } from '@/lib/labels'

interface NavEntry {
  to: string
  label: string
  icon: ReactElement
  permission?: Permission
  group: 'work' | 'admin'
}

/** One size for every navigation glyph; mixed sizes are what make a rail look assembled. */
const NAV_ICON = 18

const NAV: NavEntry[] = [
  { to: '/', label: 'Dashboard', icon: <IconDashboard size={NAV_ICON} />, group: 'work' },
  { to: '/messages', label: 'E-Mails', icon: <IconMail size={NAV_ICON} />, permission: 'message:read', group: 'work' },
  { to: '/review', label: 'Dokumentprüfung', icon: <IconFileSearch size={NAV_ICON} />, permission: 'document:read', group: 'work' },
  { to: '/mailboxes', label: 'Postfächer', icon: <IconInbox size={NAV_ICON} />, permission: 'mailbox:read', group: 'work' },
  { to: '/customers', label: 'Kunden', icon: <IconBuilding size={NAV_ICON} />, permission: 'customer:read', group: 'work' },
  { to: '/projects', label: 'Projekte', icon: <IconBriefcase size={NAV_ICON} />, permission: 'project:read', group: 'work' },
  { to: '/users', label: 'Benutzer und Rollen', icon: <IconUsers size={NAV_ICON} />, permission: 'membership:read', group: 'admin' },
  { to: '/settings', label: 'Einstellungen', icon: <IconSettings size={NAV_ICON} />, permission: 'settings:read', group: 'admin' },
  { to: '/automation', label: 'Automatisierung', icon: <IconClock size={NAV_ICON} />, permission: 'automation:read', group: 'admin' },
  { to: '/integrations', label: 'Integrationen', icon: <IconPlug size={NAV_ICON} />, permission: 'integration:read', group: 'admin' },
  { to: '/audit', label: 'Audit-Protokoll', icon: <IconShield size={NAV_ICON} />, permission: 'audit:read', group: 'admin' },
]

function initials(name: string | undefined): string {
  if (!name) return '–'
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase() ?? '')
    .join('')
}

export function AppLayout(): JSX.Element {
  const { user, activeTenant, tenants, selectTenant, logout, can } = useAuth()
  const [switching, setSwitching] = useState(false)
  const [navOpen, setNavOpen] = useState(false)
  const location = useLocation()

  const visible = NAV.filter((entry) => !entry.permission || can(entry.permission))
  const workEntries = visible.filter((entry) => entry.group === 'work')
  const adminEntries = visible.filter((entry) => entry.group === 'admin')

  async function handleTenantChange(tenantId: string): Promise<void> {
    if (!tenantId || tenantId === activeTenant?.tenant_id) return
    setSwitching(true)
    try {
      await selectTenant(tenantId)
    } finally {
      setSwitching(false)
    }
  }

  function renderGroup(label: string, entries: NavEntry[]): JSX.Element | null {
    if (entries.length === 0) return null
    return (
      <>
        <div className="nav-section">{label}</div>
        <ul className="nav-list">
          {entries.map((entry) => (
            <li key={entry.to}>
              <NavLink
                to={entry.to}
                end={entry.to === '/'}
                className={({ isActive }) => `nav-link${isActive ? ' active' : ''}`}
                // Close the drawer after navigating on a small screen.
                onClick={() => setNavOpen(false)}
              >
                {entry.icon}
                <span>{entry.label}</span>
              </NavLink>
            </li>
          ))}
        </ul>
      </>
    )
  }

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main">
        Zum Inhalt springen
      </a>

      <nav
        className="app-sidebar"
        aria-label="Hauptnavigation"
        // Drives the collapsed layout below 900px; ignored above it.
        data-open={navOpen ? 'true' : 'false'}
        id="main-navigation"
      >
        <Brand />
        {renderGroup('Arbeitsbereich', workEntries)}
        {renderGroup('Verwaltung', adminEntries)}

        <div className="nav-spacer" />

        <div className="nav-account">
          <div className="account-row">
            <span className="account-avatar" aria-hidden="true">
              {initials(user?.display_name)}
            </span>
            <span className="account-meta">
              <span className="account-name">{user?.display_name ?? '—'}</span>
              <span className="account-role">{roleLabel(activeTenant?.role)}</span>
            </span>
          </div>
          <button type="button" className="ghost" onClick={() => void logout()}>
            <IconLogout size={15} />
            <span>Abmelden</span>
          </button>
        </div>
      </nav>

      <header className="app-header">
        <button
          type="button"
          className="sidebar-toggle ghost"
          aria-expanded={navOpen}
          aria-controls="main-navigation"
          onClick={() => setNavOpen((open) => !open)}
        >
          {navOpen ? <IconClose size={18} /> : <IconMenu size={18} />}
          <span className="visually-hidden">
            {navOpen ? 'Navigation schließen' : 'Navigation öffnen'}
          </span>
        </button>

        {/* Search, then notifications, then the tenant control - the order in
            the approved header. Everything here sits above the dashboard's gold
            wave, which is inert decoration behind it. */}
        <GlobalSearch />
        <NotificationBell />

        <span className="tenant-chip" data-testid="active-tenant">
          <span className="dot" aria-hidden="true" />
          <span className="visually-hidden">Aktives Unternehmen:</span>
          <strong>{activeTenant?.name ?? '—'}</strong>
          {activeTenant?.via_platform_elevation ? (
            <span className="badge badge-warn">Plattform-Zugriff</span>
          ) : null}
          <IconSparkles size={14} className="tenant-chip-mark" />
        </span>

        {tenants.length > 1 ? (
          <label style={{ marginBottom: 0 }}>
            <span className="visually-hidden">Unternehmen wechseln</span>
            <select
              aria-label="Unternehmen wechseln"
              value={activeTenant?.tenant_id ?? ''}
              disabled={switching}
              onChange={(event) => void handleTenantChange(event.target.value)}
            >
              {tenants.map((tenant) => (
                <option key={tenant.tenant_id} value={tenant.tenant_id}>
                  {tenant.name}
                </option>
              ))}
            </select>
          </label>
        ) : null}
      </header>

      {/* `key` restarts the scroll position and any enter transition per route. */}
      <main className="app-main" id="main" key={location.pathname}>
        <Outlet />
      </main>
    </div>
  )
}

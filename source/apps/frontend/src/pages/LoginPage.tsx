import { useState, type FormEvent } from 'react'
import { Navigate } from 'react-router-dom'

import { useAuth } from '@/auth/context'
import { BrandMark } from '@/components/Brand'
import { PRODUCT_NAME, PRODUCT_TAGLINE } from '@/lib/branding'
import { ErrorBanner } from '@/components/ui'

export function LoginPage(): JSX.Element {
  const { state, login, sessionEndedReason } = useAuth()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<unknown>(null)
  const [submitting, setSubmitting] = useState(false)

  if (state === 'authenticated') return <Navigate to="/" replace />
  if (state === 'needs_tenant') return <Navigate to="/select-tenant" replace />

  async function handleSubmit(event: FormEvent): Promise<void> {
    event.preventDefault()
    setError(null)
    setSubmitting(true)
    try {
      await login(email, password)
    } catch (caught) {
      setError(caught)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="centered-page">
      <form className="centered-card" onSubmit={(event) => void handleSubmit(event)}>
        <div className="login-brand">
          <BrandMark size={66} />
          <div>
            <h1 className="login-title">{PRODUCT_NAME}</h1>
            <p className="login-tagline">{PRODUCT_TAGLINE}</p>
          </div>
        </div>

        {sessionEndedReason ? (
          <div className="alert alert-info" role="status">
            {sessionEndedReason}
          </div>
        ) : null}
        <ErrorBanner error={error} />

        <label>
          <span>E-Mail</span>
          <input
            type="email"
            name="email"
            autoComplete="username"
            required
            autoFocus
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
        </label>

        <label>
          <span>Passwort</span>
          <input
            type="password"
            name="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
        </label>

        <button
          type="submit"
          className="primary"
          disabled={submitting}
          style={{ width: '100%', marginTop: '0.35rem' }}
        >
          {submitting ? 'Anmeldung läuft …' : 'Anmelden'}
        </button>

        <p className="login-footnote">
          MailFlow greift ausschließlich lesend auf Microsoft 365 zu.
        </p>
      </form>
    </div>
  )
}

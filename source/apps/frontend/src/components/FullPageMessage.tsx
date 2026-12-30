import { BrandMark } from '@/components/Brand'

export function FullPageMessage({
  title,
  detail,
}: {
  title: string
  detail?: string
}): JSX.Element {
  return (
    <div className="centered-page">
      <div className="centered-card" style={{ textAlign: 'center' }}>
        <div style={{ display: 'flex', justifyContent: 'center', marginBottom: '1.1rem' }}>
          <BrandMark size={52} />
        </div>
        <h1 className="login-title">{title}</h1>
        {detail ? (
          <p className="muted small" style={{ margin: 0 }}>
            {detail}
          </p>
        ) : null}
      </div>
    </div>
  )
}

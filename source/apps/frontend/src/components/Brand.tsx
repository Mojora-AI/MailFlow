/**
 * Product brand mark.
 *
 * The logo itself is optional and resolved in `@/lib/branding`; see the note
 * there for the exact file names that are picked up. Nothing in this file
 * invents a logo - when no asset is present, a plain monogram stands in.
 */

import { useState } from 'react'

import { LOGO_URL, PRODUCT_NAME, PRODUCT_TAGLINE } from '@/lib/branding'

export function BrandMark({
  size = 42,
  className = '',
}: {
  size?: number
  className?: string
}): JSX.Element {
  // A logo file can also be present but unreadable (corrupt, wrong format).
  // Falling back on the error event covers that at runtime.
  const [failed, setFailed] = useState(false)
  const showImage = LOGO_URL !== null && !failed

  return (
    <span
      className={`brand-mark ${className}`.trim()}
      style={{ width: size, height: size }}
      data-testid="brand-mark"
      data-has-logo={showImage ? 'true' : 'false'}
    >
      {showImage ? (
        <img
          src={LOGO_URL ?? undefined}
          alt=""
          width={size}
          height={size}
          decoding="async"
          onError={() => setFailed(true)}
        />
      ) : (
        <span className="brand-mark-fallback" aria-hidden="true">
          MF
        </span>
      )}
    </span>
  )
}

/**
 * Mark plus product name and tagline, as used in the sidebar.
 *
 * The text is hidden through CSS at narrow widths rather than unmounted, so the
 * accessible name of the surrounding region never changes.
 */
export function Brand({ markSize = 42 }: { markSize?: number }): JSX.Element {
  return (
    <div className="brand">
      <BrandMark size={markSize} />
      <span className="brand-text">
        <span className="brand-name">{PRODUCT_NAME}</span>
        <span className="brand-tagline">{PRODUCT_TAGLINE}</span>
      </span>
    </div>
  )
}

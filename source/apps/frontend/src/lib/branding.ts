/**
 * Brand constants and the optional logo lookup.
 *
 * The logo file is **optional at build time**. It is resolved with
 * `import.meta.glob` rather than a static `import` on purpose: a static import
 * of a missing file fails the build, and a brand asset should never be able to
 * stop the application from starting. With the glob, an absent file simply
 * yields an empty match and the monogram fallback renders instead.
 *
 * Two file names are shipped, in this order of preference:
 *
 *     apps/frontend/src/assets/branding/mojora-mailflow-logo.svg       (best)
 *     apps/frontend/src/assets/branding/mojora-mailflow-logo-app.png
 *
 * `mojora-mailflow-logo.png` is deliberately *excluded*. That file is the
 * print-resolution master - 1254px, 2.5 MB - and the mark is never drawn larger
 * than 68px. Matching it would put 2.5 MB into every deployment for something
 * the size of a postage stamp. It stays in the folder as the source of truth,
 * next to the design references; `-app.png` is the export cut from it.
 *
 * So: a new logo is supplied as `…-logo.svg`, or exported to `…-logo-app.png`.
 * No other file name is picked up, and nothing here invents a logo.
 *
 * This lives apart from `components/Brand.tsx` so that the component file only
 * exports components, which is what keeps fast refresh working.
 */

const LOGO_MODULES = import.meta.glob<string>(
  [
    '../assets/branding/mojora-mailflow-logo*.{svg,png,webp}',
    '!../assets/branding/mojora-mailflow-logo.png',
  ],
  { eager: true, query: '?url', import: 'default' },
)

/** Lower sorts first. A vector beats everything; the sized export beats the master. */
function logoRank(path: string): number {
  if (path.endsWith('.svg')) return 0
  if (/-app\.(png|webp)$/.test(path)) return 1
  return 2
}

/** The resolved logo URL, or `null` when no branding file is present. */
export const LOGO_URL: string | null =
  Object.keys(LOGO_MODULES)
    .sort((a, b) => logoRank(a) - logoRank(b))
    .map((path) => LOGO_MODULES[path])[0] ?? null

export const PRODUCT_NAME = 'MailFlow · Demo'
export const PRODUCT_TAGLINE = 'Fiktive Demodaten · kein echtes Postfach'

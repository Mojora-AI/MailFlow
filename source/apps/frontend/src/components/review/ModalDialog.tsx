/**
 * The dialog the review workspace confirms things in.
 *
 * The existing pages each hand-rolled a backdrop and a `role="dialog"`. This
 * one adds the three behaviours a confirmation dialog has to have and they had
 * not needed: focus moves into the dialog when it opens, `Tab` stays inside it
 * while it is open, and focus returns to whatever opened it when it closes.
 *
 * `Escape` closes - but only while nothing is in flight. Cancelling a dialog
 * whose request is already on its way would tell the reviewer the release did
 * not happen, which is the one thing the UI must never claim without knowing.
 */

import { useEffect, useRef, type ReactNode } from 'react'

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), '
  + 'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

export function ModalDialog({
  title,
  children,
  footer,
  busy = false,
  testId,
  onClose,
}: {
  title: string
  children: ReactNode
  footer: ReactNode
  /** While true the dialog refuses to close itself. */
  busy?: boolean
  testId?: string
  onClose: () => void
}): JSX.Element {
  const dialogRef = useRef<HTMLDivElement>(null)
  const openerRef = useRef<Element | null>(null)
  // Read through a ref so the key handler does not need re-binding per render.
  const busyRef = useRef(busy)
  busyRef.current = busy

  useEffect(() => {
    openerRef.current = document.activeElement
    // The dialog itself, not its first control. Focusing a button scrolls it
    // into view inside the dialog's own scroll area, and since the buttons sit
    // under the summary, a long confirmation would open scrolled past the very
    // text the reviewer has to read before pressing them. From here `Tab`
    // reaches the first control, and the screen reader announces the title.
    dialogRef.current?.focus()

    return () => {
      const opener = openerRef.current
      if (opener instanceof HTMLElement && document.contains(opener)) opener.focus()
    }
  }, [])

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent): void {
      if (event.key === 'Escape' && !busyRef.current) {
        event.stopPropagation()
        onClose()
        return
      }
      if (event.key !== 'Tab') return

      const node = dialogRef.current
      if (!node) return
      const focusable = [...node.querySelectorAll<HTMLElement>(FOCUSABLE)].filter(
        (element) => element.offsetParent !== null || element === document.activeElement,
      )
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      if (!first || !last) return

      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault()
        first.focus()
      }
    }

    document.addEventListener('keydown', onKeyDown, true)
    return () => document.removeEventListener('keydown', onKeyDown, true)
  }, [onClose])

  const titleId = `${testId ?? 'dialog'}-title`

  return (
    <div
      className="modal-backdrop"
      role="presentation"
      onClick={() => {
        if (!busy) onClose()
      }}
    >
      <div
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        ref={dialogRef}
        data-testid={testId}
        onClick={(event) => event.stopPropagation()}
      >
        <h2 id={titleId}>{title}</h2>
        {children}
        <div className="row" style={{ justifyContent: 'flex-end', marginTop: '1rem' }}>
          {footer}
        </div>
      </div>
    </div>
  )
}

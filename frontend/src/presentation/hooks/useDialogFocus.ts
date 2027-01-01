import { useEffect, useRef, type RefObject } from 'react'

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

/**
 * Teclado y foco de un dialogo modal que se monta al abrirse: enfoca el
 * primer campo, mantiene Tab adentro, cierra con Escape y al desmontarse
 * devuelve el foco a quien lo abrio. Escucha en el documento porque un control
 * que se desmonta deja el foco en `body`, y desde ahi Escape no llegaria al
 * dialogo. Para un dialogo que admite otro encima, ver AgendaAppointmentDetail.
 */
export const useDialogFocus = (
  dialogRef: RefObject<HTMLElement | null>,
  initialFocusRef: RefObject<HTMLElement | null>,
  onClose: () => void
): void => {
  const onCloseRef = useRef(onClose)

  useEffect(() => {
    onCloseRef.current = onClose
  }, [onClose])

  useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    initialFocusRef.current?.focus()

    const handleKeyDown = (event: KeyboardEvent) => {
      // Ya la atendio la confirmacion que esta encima: sin esto, Escape la
      // cerraba y la volvia a abrir, y Tab sacaba el foco de ella.
      if (event.defaultPrevented) return
      if (event.key === 'Escape') {
        event.preventDefault()
        onCloseRef.current()
        return
      }
      const dialog = dialogRef.current
      if (event.key !== 'Tab' || !dialog) return
      const focusable = Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE))
      const target = event.shiftKey ? focusable[focusable.length - 1] : focusable[0]
      const edge = event.shiftKey ? focusable[0] : focusable[focusable.length - 1]
      const active = document.activeElement
      const outside = !active || active === dialog || !dialog.contains(active)
      if (target && (outside || active === edge)) {
        event.preventDefault()
        target.focus()
      }
    }

    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('keydown', handleKeyDown)
      if (opener?.isConnected) opener.focus()
    }
  }, [dialogRef, initialFocusRef])
}

import React, { useEffect, useId, useRef } from 'react'

import { colors2000s, orangeCtaGradient } from '../../../theme/colors'

interface ConfirmDialogProps {
  /** La pregunta, tal cual la mostraba window.confirm. */
  message: string
  onConfirm: () => void
  onCancel: () => void
  /** Texto del boton que confirma; por defecto "Confirmar". */
  confirmLabel?: string
  /** Texto del boton que no hace nada; por defecto "Cancelar". */
  cancelLabel?: string
  /** Sube sobre otro dialogo abierto (el detalle de la Agenda, z-50). */
  stackAboveDialogs?: boolean
}

/**
 * Reemplazo accesible de window.confirm: dialogo modal con la pregunta como
 * nombre, foco inicial en "Cancelar" (la opcion que no destruye nada), Escape
 * cancela, Tab no se escapa del dialogo y al cerrarse el foco vuelve a donde
 * estaba.
 */
export const ConfirmDialog: React.FC<ConfirmDialogProps> = ({
  message,
  onConfirm,
  onCancel,
  confirmLabel = 'Confirmar',
  cancelLabel = 'Cancelar',
  stackAboveDialogs = false
}) => {
  const titleId = useId()
  const dialogRef = useRef<HTMLDivElement>(null)
  const cancelRef = useRef<HTMLButtonElement>(null)
  const confirmRef = useRef<HTMLButtonElement>(null)

  // Sincroniza con el DOM: mover el foco al abrir y devolverlo al cerrar.
  useEffect(() => {
    const previous = document.activeElement
    cancelRef.current?.focus()
    return () => {
      if (previous instanceof HTMLElement) previous.focus()
    }
  }, [])

  // Solo la confirmacion apilada captura teclas si el foco se perdio fuera
  // de ella (por ejemplo al pulsar sobre texto). El detalle inferior no
  // puede recibir Escape ni Tab mientras la confirmacion siga abierta.
  useEffect(() => {
    if (!stackAboveDialogs) return
    const recoverKeyboard = (event: KeyboardEvent) => {
      const dialog = dialogRef.current
      if (!dialog || (event.target instanceof Node && dialog.contains(event.target))) return
      if (event.key !== 'Escape' && event.key !== 'Tab') return
      event.preventDefault()
      event.stopPropagation()
      if (event.key === 'Escape') onCancel()
      else (event.shiftKey ? confirmRef : cancelRef).current?.focus()
    }
    document.addEventListener('keydown', recoverKeyboard, true)
    return () => document.removeEventListener('keydown', recoverKeyboard, true)
  }, [stackAboveDialogs, onCancel])

  const handleKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === 'Escape') {
      event.preventDefault()
      onCancel()
      return
    }
    if (event.key !== 'Tab') return
    // Con dos botones el ciclo es cerrado: el siguiente del ultimo es el primero.
    event.preventDefault()
    const next = document.activeElement === cancelRef.current ? confirmRef : cancelRef
    next.current?.focus()
  }

  return (
    <div
      ref={dialogRef}
      role="alertdialog"
      aria-modal="true"
      aria-labelledby={titleId}
      onKeyDown={handleKeyDown}
      className={`fixed inset-0 ${stackAboveDialogs ? 'z-[110]' : 'z-50'} flex items-center justify-center bg-black/40 p-4`}
    >
      <div className="w-full max-w-md rounded-3xl bg-white p-6 shadow-2xl space-y-6">
        <p id={titleId} className="text-sm font-bold text-gray-700">
          {message}
        </p>
        <div className="flex justify-end gap-3">
          <button
            ref={cancelRef}
            type="button"
            onClick={onCancel}
            className="rounded-xl border border-gray-200 bg-white px-4 py-2 text-xs font-black uppercase tracking-widest text-gray-600"
          >
            {cancelLabel}
          </button>
          <button
            ref={confirmRef}
            type="button"
            onClick={onConfirm}
            className="rounded-xl px-4 py-2 text-xs font-black uppercase tracking-widest"
            style={{
              background: orangeCtaGradient,
              color: colors2000s.text.onOrangeSelection
            }}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  )
}

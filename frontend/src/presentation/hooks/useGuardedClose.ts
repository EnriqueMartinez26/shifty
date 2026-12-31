import type { ReactNode } from 'react'

import { useConfirm } from './useConfirm'

interface GuardedCloseOptions {
  /** Hay un envio en curso: cerrar perderia su resultado y la clave de idempotencia. */
  busy: boolean
  /** Hay cambios sin guardar. */
  dirty: boolean
  message: string
  confirmLabel?: string
  cancelLabel?: string
  onClose: () => void
}

/**
 * Cierre de un formulario en un dialogo, el mismo para Escape, el fondo, la X
 * y Cancelar: no cierra con un envio en curso y pregunta antes de descartar.
 */
export const useGuardedClose = ({
  busy,
  dirty,
  message,
  confirmLabel = 'Descartar',
  cancelLabel = 'Seguir editando',
  onClose
}: GuardedCloseOptions): { requestClose: () => void; confirmDialog: ReactNode } => {
  const { confirm, confirmDialog } = useConfirm({ stackAboveDialogs: true })

  const requestClose = () => {
    if (busy) return
    if (!dirty) {
      onClose()
      return
    }
    void confirm(message, { confirmLabel, cancelLabel }).then((discard) => {
      if (discard) onClose()
    })
  }

  return { requestClose, confirmDialog }
}

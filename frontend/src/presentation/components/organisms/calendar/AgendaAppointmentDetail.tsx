import React, { useEffect, useRef } from 'react'

import { X } from 'lucide-react'

import { formatArgentinaDateDisplay, formatArgentinaTime } from '@shared/utils/argentinaTime'

import { buttonStyles2000s, colors2000s } from '../../../../theme/colors'
import { bookingStatusLabel } from '../../../lib/bookingStatusLabel'
import { toInstantIso, type UnifiedCalendarEvent } from '../../../lib/calendarEvents'

interface AgendaAppointmentDetailProps {
  event: Extract<UnifiedCalendarEvent, { type: 'appointment' | 'absence' }>
  actions: React.ReactNode
  onClose: () => void
}

const getFocusableElements = (root: HTMLElement): HTMLElement[] =>
  Array.from(
    root.querySelectorAll<HTMLElement>(
      'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
    )
  ).filter((element) => element.getAttribute('aria-hidden') !== 'true')

export const AgendaAppointmentDetail: React.FC<AgendaAppointmentDetailProps> = ({
  event,
  actions,
  onClose
}) => {
  const dialogRef = useRef<HTMLDivElement>(null)
  const closeButtonRef = useRef<HTMLButtonElement>(null)
  const previousFocusRef = useRef<HTMLElement | null>(null)

  useEffect(() => {
    previousFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null
    closeButtonRef.current?.focus()
    return () => {
      if (previousFocusRef.current?.isConnected) {
        previousFocusRef.current.focus()
        return
      }
      const fallback =
        document.querySelector<HTMLElement>('[data-agenda-detail-focus-fallback]') ??
        document.querySelector<HTMLElement>('[data-agenda-detail-focus-heading]') ??
        document.querySelector<HTMLElement>('[data-agenda-detail-focus-toolbar]')
      fallback?.focus()
    }
  }, [])

  // Repara el foco despues de cada render (#387): cancelar, confirmar o liberar
  // desmonta o inhabilita la accion enfocada al refrescar la agenda, el foco
  // caia en body y Escape ya no llegaba al dialogo. Vuelve al boton de cierre,
  // salvo que haya otro dialogo modal encima (la confirmacion, reprogramar):
  // el foco no puede quedar debajo de el.
  useEffect(() => {
    const coveredByAnotherModal = Array.from(document.querySelectorAll('[aria-modal="true"]')).some(
      (modal) => modal !== dialogRef.current
    )
    if (coveredByAnotherModal) return
    const active = document.activeElement
    const lost =
      !active ||
      active === document.body ||
      !active.isConnected ||
      (active instanceof HTMLButtonElement &&
        active.disabled &&
        Boolean(dialogRef.current?.contains(active)))
    if (lost) closeButtonRef.current?.focus()
  })

  const handleKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault()
      onClose()
      return
    }
    if (event.key !== 'Tab' || !dialogRef.current) return
    const focusable = getFocusableElements(dialogRef.current)
    if (focusable.length === 0) {
      event.preventDefault()
      return
    }
    const first = focusable[0]
    const last = focusable[focusable.length - 1]
    if (!first || !last) return
    // -1: el foco esta en el propio dialogo (clic sobre texto) o en un control
    // que dejo de ser enfocable; los dos sentidos vuelven a los extremos.
    const index = focusable.indexOf(document.activeElement as HTMLElement)
    if (event.shiftKey && index <= 0) {
      event.preventDefault()
      last.focus()
    } else if (!event.shiftKey && (index === -1 || index === focusable.length - 1)) {
      event.preventDefault()
      first.focus()
    }
  }

  const startsAt = toInstantIso(event.startsAt)
  const endsAt = toInstantIso(event.endsAt)

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center overflow-y-auto bg-black/60 p-3 sm:p-6"
      onMouseDown={(mouseEvent) => {
        if (mouseEvent.target === mouseEvent.currentTarget) onClose()
      }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="agenda-appointment-detail-title"
        tabIndex={-1}
        onKeyDown={handleKeyDown}
        className="my-auto w-full max-w-xl rounded-[8px] border p-5 shadow-xl focus:outline-none sm:p-7"
        style={{ background: 'white', borderColor: colors2000s.border.default }}
      >
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <p
              className="text-sm font-black uppercase tracking-wide"
              style={{ color: colors2000s.text.secondary }}
            >
              Detalle del turno
            </p>
            <h2
              id="agenda-appointment-detail-title"
              className="mt-1 break-words text-2xl font-black"
              style={{ color: colors2000s.text.primary }}
            >
              {event.title}
            </h2>
          </div>
          <button
            ref={closeButtonRef}
            type="button"
            onClick={onClose}
            aria-label="Cerrar detalle del turno"
            className="min-h-12 min-w-12 flex-shrink-0 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]"
            style={buttonStyles2000s.default}
          >
            <X aria-hidden="true" size={20} className="mx-auto" />
          </button>
        </div>

        <dl className="mt-6 grid gap-4 text-base sm:grid-cols-2">
          <div>
            <dt className="font-bold" style={{ color: colors2000s.text.secondary }}>
              Servicio
            </dt>
            <dd className="mt-1 break-words font-black" style={{ color: colors2000s.text.primary }}>
              {event.subtitle}
            </dd>
          </div>
          <div>
            <dt className="font-bold" style={{ color: colors2000s.text.secondary }}>
              Profesional
            </dt>
            <dd className="mt-1 break-words font-black" style={{ color: colors2000s.text.primary }}>
              {event.staffName}
            </dd>
          </div>
          <div>
            <dt className="font-bold" style={{ color: colors2000s.text.secondary }}>
              Fecha
            </dt>
            <dd className="mt-1 break-words font-black" style={{ color: colors2000s.text.primary }}>
              {formatArgentinaDateDisplay(startsAt)}
            </dd>
          </div>
          <div>
            <dt className="font-bold" style={{ color: colors2000s.text.secondary }}>
              Horario
            </dt>
            <dd className="mt-1 font-black" style={{ color: colors2000s.text.primary }}>
              {formatArgentinaTime(startsAt)}–{formatArgentinaTime(endsAt)}
            </dd>
          </div>
          <div>
            <dt className="font-bold" style={{ color: colors2000s.text.secondary }}>
              Estado
            </dt>
            <dd
              aria-live="polite"
              className="mt-1 break-words font-black"
              style={{ color: colors2000s.text.primary }}
            >
              {bookingStatusLabel(event.status)}
            </dd>
          </div>
          {event.addonsLabel && (
            <div className="sm:col-span-2">
              <dt className="font-bold" style={{ color: colors2000s.text.secondary }}>
                Adicionales
              </dt>
              <dd
                className="mt-1 break-words font-black"
                style={{ color: colors2000s.text.primary }}
              >
                {event.addonsLabel}
              </dd>
            </div>
          )}
        </dl>

        <div
          className="mt-6 flex flex-wrap items-center gap-3 border-t pt-5"
          style={{ borderColor: colors2000s.border.light }}
        >
          {actions}
        </div>
      </div>
    </div>
  )
}

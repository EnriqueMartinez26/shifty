import React, { useEffect, useRef } from 'react'

import { X } from 'lucide-react'

import { formatArgentinaDateDisplay, formatArgentinaTime } from '@shared/utils/argentinaTime'
import { clientPhoneDigits } from '@shared/utils/clientPhone'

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

/** Con codigo de pais lleva `+`; sin el, se marca tal como esta guardado. */
const telHref = (phone: string): string => {
  const digits = clientPhoneDigits(phone)
  return `tel:${digits.startsWith('54') && digits.length >= 12 ? '+' : ''}${digits}`
}

const isCoveredByAnotherModal = (dialog: HTMLElement | null): boolean =>
  Array.from(document.querySelectorAll('[aria-modal="true"]')).some((modal) => modal !== dialog)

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
    if (isCoveredByAnotherModal(dialogRef.current)) return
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
    // Con otro dialogo encima, el teclado es de ese.
    if (isCoveredByAnotherModal(dialogRef.current)) return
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
    // m-0: la Agenda separa a sus hijos con `space-y-*` y ese margen, en un
    // elemento fijo, deja una franja sin oscurecer al pie de la pantalla.
    <div
      className="fixed inset-0 z-50 m-0 flex items-center justify-center bg-black/60 p-3 sm:p-6"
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
        className="flex max-h-full w-full max-w-xl flex-col rounded-[8px] border shadow-xl focus:outline-none"
        style={{ background: 'white', borderColor: colors2000s.border.default }}
      >
        <div className="flex flex-shrink-0 items-start justify-between gap-4 px-5 pt-5 pb-3 sm:px-7 sm:pt-7">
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

        <div className="min-h-0 overflow-y-auto overscroll-contain px-5 pt-2 pb-5 sm:px-7 sm:pb-7">
          <dl className="grid grid-cols-2 gap-4 text-base">
            {event.clientPhone && (
              <div className="col-span-2">
                <dt className="font-bold" style={{ color: colors2000s.text.secondary }}>
                  Teléfono
                </dt>
                <dd>
                  <a
                    href={telHref(event.clientPhone)}
                    className="flex min-h-11 items-center break-all font-black underline"
                    style={{ color: colors2000s.text.primary }}
                  >
                    {event.clientPhone}
                  </a>
                </dd>
              </div>
            )}
            <div className="min-w-0">
              <dt className="font-bold" style={{ color: colors2000s.text.secondary }}>
                Servicio
              </dt>
              <dd
                className="mt-1 break-words font-black"
                style={{ color: colors2000s.text.primary }}
              >
                {event.subtitle}
              </dd>
            </div>
            <div className="min-w-0">
              <dt className="font-bold" style={{ color: colors2000s.text.secondary }}>
                Profesional
              </dt>
              <dd
                className="mt-1 break-words font-black"
                style={{ color: colors2000s.text.primary }}
              >
                {event.staffName}
              </dd>
            </div>
            <div className="min-w-0">
              <dt className="font-bold" style={{ color: colors2000s.text.secondary }}>
                Fecha
              </dt>
              <dd
                className="mt-1 break-words font-black"
                style={{ color: colors2000s.text.primary }}
              >
                {formatArgentinaDateDisplay(startsAt)}
              </dd>
            </div>
            <div className="min-w-0">
              <dt className="font-bold" style={{ color: colors2000s.text.secondary }}>
                Horario
              </dt>
              <dd className="mt-1 font-black" style={{ color: colors2000s.text.primary }}>
                {formatArgentinaTime(startsAt)}–{formatArgentinaTime(endsAt)}
              </dd>
            </div>
            <div className="min-w-0">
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
              <div className="col-span-2">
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
            className="mt-6 flex flex-wrap items-center gap-3 border-t pt-5 empty:hidden"
            style={{ borderColor: colors2000s.border.light }}
          >
            {actions}
          </div>
        </div>
      </div>
    </div>
  )
}

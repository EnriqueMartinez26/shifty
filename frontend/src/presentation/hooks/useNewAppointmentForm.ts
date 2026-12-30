import { useRef, useState, type FormEvent } from 'react'

import { format } from 'date-fns'

import type { CreateBookingInput } from '@domain/repositories/IBookingRepository'

import { getErrorCode, getErrorMessage, getHttpStatus } from '@shared/errors/getErrorMessage'
import { argentinaLocalToUtcIso, formatArgentinaTime } from '@shared/utils/argentinaTime'
import { isValidClientPhone } from '@shared/utils/clientPhone'
import { createUuid } from '@shared/utils/uuid'

import { useAgendaAvailability } from './useAgendaAvailability'
import { useAppointmentClient } from './useAppointmentClient'
import { useCreateAppointment, useRefreshAgenda } from './useCalendarAgenda'
import { useGuardedClose } from './useGuardedClose'
import { useManagedServices } from './useManagedServices'
import { useManagedStaff } from './useManagedStaff'
import { useAuth } from '../context/AuthContext'
import { currentArgentinaDateKey } from '../lib/agendaDate'
import { appointmentNotice } from '../lib/appointmentNotice'

type BookingDraft = Omit<CreateBookingInput, 'idempotency_key'>

interface NewAppointmentFormOptions {
  onClose: () => void
  defaultDate?: Date
  isProfessional: boolean
}

/** Las fichas cambiaron desde la busqueda; el servidor no escribio nada. */
const CLIENT_CONFLICT_CODES = new Set(['CLIENT_PHONE_MISMATCH', 'CLIENT_PHONE_AMBIGUOUS'])

const UNRESOLVED_MESSAGE =
  'No sabemos si el turno se creó. Tocá Reintentar: si ya está creado, no se duplica.'
const STILL_UNRESOLVED_MESSAGE =
  'No pudimos confirmar si el turno se creó. Buscalo en la Agenda antes de cargarlo de nuevo.'

interface BookingAttempt {
  draft: BookingDraft
  fp: string
  key: string
  /** El turno pudo quedar creado y todavia no se sabe. */
  unresolved: boolean
}

/**
 * El servidor rechazo este pedido sin escribir nada. Sin respuesta, con un 5xx o
 * con la misma clave todavia en proceso, el turno pudo quedar creado igual.
 */
const isDefiniteRejection = (error: unknown): boolean => {
  const status = getHttpStatus(error) ?? 0
  return (
    status >= 400 &&
    status < 500 &&
    status !== 408 &&
    getErrorCode(error) !== 'IDEMPOTENCY_IN_PROGRESS'
  )
}

/**
 * Envio del alta con idempotencia por intento: un reintento con los MISMOS
 * datos reusa la clave y el backend devuelve el turno ya creado; si el
 * formulario cambio, clave nueva, porque reusarla devolveria el turno viejo
 * cacheado en vez de crear el pedido.
 *
 * Mientras no se sepa si un intento creo el turno, solo se repite ESE intento
 * (misma clave, mismos datos): otra clave podia crear dos turnos (2026-12-30).
 * Lo resuelve unicamente que el servidor lo confirme. Un rechazo al repetirlo no
 * alcanza: "horario ocupado" puede ser por ese mismo turno.
 */
const useNewAppointmentSubmit = (onClose: () => void, onClientConflict: () => void) => {
  const createAppointment = useCreateAppointment()
  const [error, setError] = useState<string | null>(null)
  const [unresolved, setUnresolved] = useState(false)
  // Guarda contra doble click antes de que `isPending` deshabilite el boton
  // (mismo fix que BookingStepConfirmation.tsx).
  const isSubmittingRef = useRef(false)
  const lastAttemptRef = useRef<BookingAttempt | null>(null)

  const submit = async (draft: BookingDraft) => {
    if (isSubmittingRef.current) return
    isSubmittingRef.current = true
    setError(null)

    const fp = JSON.stringify(draft)
    const last = lastAttemptRef.current
    const attempt: BookingAttempt =
      last && (last.unresolved || last.fp === fp)
        ? last
        : { draft, fp, key: createUuid(), unresolved: false }
    lastAttemptRef.current = attempt

    try {
      await createAppointment.mutateAsync({ ...attempt.draft, idempotency_key: attempt.key })
      onClose()
    } catch (err) {
      const rejected = isDefiniteRejection(err)
      if (rejected && !attempt.unresolved) {
        setError(getErrorMessage(err, 'No se pudo crear el turno.'))
        if (CLIENT_CONFLICT_CODES.has(getErrorCode(err) ?? '')) onClientConflict()
        return
      }
      attempt.unresolved = true
      setUnresolved(true)
      setError(rejected ? STILL_UNRESOLVED_MESSAGE : UNRESOLVED_MESSAGE)
    } finally {
      isSubmittingRef.current = false
    }
  }

  return { submit, error, unresolved, loading: createAppointment.isPending }
}

const isPastSchedule = (date: string, time: string): boolean =>
  Boolean(date && time) && new Date(argentinaLocalToUtcIso(date, time)).getTime() < Date.now()

export const useNewAppointmentForm = ({
  onClose,
  defaultDate,
  isProfessional
}: NewAppointmentFormOptions) => {
  const { user } = useAuth()
  // El modal se monta al abrirse: el estado inicial ya es el formulario limpio.
  const [serviceId, setServiceId] = useState('')
  const [staffId, setStaffId] = useState('')
  const [initialDate] = useState(() =>
    defaultDate ? format(defaultDate, 'yyyy-MM-dd') : currentArgentinaDateKey()
  )
  const [date, setDate] = useState(initialDate)
  const [time, setTime] = useState('')
  const [email, setEmail] = useState('')
  const [notes, setNotes] = useState('')
  const client = useAppointmentClient(() => setEmail(''))

  const services = useManagedServices()
  const staff = useManagedStaff()
  const availability = useAgendaAvailability(serviceId, date)
  const refreshAgenda = useRefreshAgenda()
  const { submit, error, unresolved, loading } = useNewAppointmentSubmit(
    onClose,
    client.searchAgain
  )
  const { requestClose, confirmDialog } = useGuardedClose({
    busy: loading,
    dirty:
      date !== initialDate ||
      [client.phone, client.name, serviceId, staffId, time, email, notes].some(Boolean),
    ...(unresolved
      ? {
          message: `El turno pudo haberse creado igual. Buscalo en la Agenda el ${date.split('-').reverse().join('/')} a las ${time} antes de cargarlo de nuevo.`,
          confirmLabel: 'Ver la Agenda',
          cancelLabel: 'Volver'
        }
      : { message: '¿Descartar los datos de este turno?' }),
    onClose: () => {
      if (unresolved) refreshAgenda()
      onClose()
    }
  })

  const activeServices = (services.data ?? []).filter((service) => service.isActive)
  // Mismo criterio que el wizard publico: activo + habilitado para el servicio.
  const qualifiedStaff = (staff.data ?? []).filter(
    (member) => member.isActive && (!serviceId || member.serviceIds.includes(serviceId))
  )
  // Un profesional elegido que deja de calificar al cambiar el servicio vuelve
  // a "Cualquiera" sin efecto: se deriva en el render.
  const effectiveStaffId = qualifiedStaff.some((member) => member.id === staffId) ? staffId : ''

  // La ficha del profesional comparte id con su usuario: solo ve su agenda.
  const slotStaffId = isProfessional ? user?.public_id : effectiveStaffId
  const freeTimes = [
    ...new Set(
      (availability.data ?? [])
        .filter((slot) => !slotStaffId || slot.staffId === slotStaffId)
        .map((slot) => formatArgentinaTime(slot.startsAt))
    )
  ].sort()

  // Sin resolver se repite el intento guardado: lo que hay en pantalla no viaja.
  const missing = unresolved
    ? []
    : [...client.missing, !serviceId && 'servicio', !date && 'fecha', !time && 'hora'].filter(
        (field): field is string => Boolean(field)
      )

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault()
    if (missing.length > 0) return
    void submit({
      service_id: serviceId,
      staff_id: effectiveStaffId || undefined,
      // El dueno tipea hora ARGENTINA (F11a-01): este es el conversor
      // sancionado para horas libres (reglas de tiempo de CLAUDE.md). Se
      // aceptan fechas pasadas para cargar turnos atrasados (D-20260925-01).
      starts_at: argentinaLocalToUtcIso(date, time),
      ...client.payload,
      client_email: email.trim() || undefined,
      notes: notes.trim() || undefined
    })
  }

  return {
    client,
    services,
    staff,
    availability,
    activeServices,
    qualifiedStaff,
    freeTimes,
    // Un dia pasado no tiene horarios para sugerir: se carga con hora manual.
    showFreeTimes: Boolean(serviceId) && date >= currentArgentinaDateKey(),
    values: { serviceId, staffId: effectiveStaffId, date, time, email, notes },
    setServiceId,
    setStaffId,
    setDate,
    setTime,
    setEmail,
    setNotes,
    missing,
    notice: appointmentNotice({
      typedEmail: email,
      selected: client.selected,
      isKnownToBeNew:
        client.search.status === 'done' && !client.search.truncated && !client.mustChoose,
      isUnknown:
        isValidClientPhone(client.phone) &&
        (!client.canSearch ||
          client.search.truncated ||
          ['forbidden', 'error'].includes(client.search.status)),
      isPast: isPastSchedule(date, time)
    }),
    error,
    /** El turno pudo quedar creado: no se edita, se reintenta o se busca en la Agenda. */
    unresolved,
    loading,
    requestClose,
    confirmDialog,
    handleSubmit
  }
}

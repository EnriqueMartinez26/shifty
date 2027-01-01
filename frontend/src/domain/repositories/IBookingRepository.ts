import { Appointment } from '../entities/Appointment'

/**
 * Alta de un turno para un cliente desde el panel (POST /appointments/, FF-04).
 * Vive en el dominio para que el puerto no dependa de una capa externa.
 * `idempotency_key` es obligatoria: la genera quien arma el formulario, que es
 * el unico que sabe si un envio es un reintento del mismo turno.
 */
export interface CreateBookingInput {
  service_id: string
  staff_id?: string
  starts_at: string
  client_name: string
  client_email?: string
  client_phone: string
  /** Ficha elegida; manda sobre el telefono. Solo la acepta de un administrador. */
  client_id?: string
  notes?: string
  idempotency_key: string
}

/**
 * Reprogramacion desde el panel. El backend recalcula el fin con la duracion
 * del servicio, asi que solo viaja el nuevo inicio. La clave de idempotencia
 * la genera el formulario (un reintento del mismo pedido reusa la suya).
 * `allowOutsideSchedule` es solo del administrador (D-20260929-04): para el
 * resto el backend responde 403.
 */
export interface RescheduleInput {
  newStartsAt: string
  idempotencyKey: string
  allowOutsideSchedule?: boolean
}

/**
 * Turnos de un rango. `total` es lo que el servidor dice que hay; si supera
 * `appointments.length`, la lista vino recortada por el tope de paginas y el
 * llamador tiene que avisarlo en vez de mostrarla como completa.
 */
export interface AppointmentRange {
  appointments: Appointment[]
  total: number
}

/** Un horario libre de un profesional, sugerido por la grilla de la tienda. */
export interface AgendaSlot {
  staffId: string
  /** Inicio en UTC (ISO). */
  startsAt: string
}

export interface IBookingRepository {
  searchByDateRange(fromDate: string, toDate: string, pageSize?: number): Promise<AppointmentRange>
  /**
   * Horarios libres de un dia (`yyyy-MM-dd`, hora argentina). Es una
   * sugerencia: la grilla aplica la antelacion minima y omite huecos que el
   * alta del panel si acepta. Quien decide es `create`.
   */
  listFreeSlots(serviceId: string, date: string, signal?: AbortSignal): Promise<AgendaSlot[]>
  /** Devuelve el `public_id` del turno creado. */
  create(payload: CreateBookingInput): Promise<string>
  confirm(id: string): Promise<void>
  complete(id: string): Promise<void>
  cancel(id: string): Promise<void>
  release(id: string): Promise<void>
  markAbsent(id: string): Promise<void>
  reschedule(id: string, input: RescheduleInput): Promise<void>
}

import { useQuery } from '@tanstack/react-query'

import type { AgendaSlot } from '@domain/repositories/IBookingRepository'

import { appointmentService } from '@application/services/AppointmentService'

import { currentArgentinaDateKey } from '../lib/agendaDate'

export const AGENDA_AVAILABILITY_KEY = ['agenda-availability'] as const

/**
 * Horarios libres para sugerir en el alta del panel. Un dia pasado no se
 * consulta: la grilla no ofrece nada ahi, y el turno se carga con hora manual
 * (D-20260925-01).
 */
export const useAgendaAvailability = (serviceId: string, date: string) =>
  useQuery<AgendaSlot[]>({
    queryKey: [...AGENDA_AVAILABILITY_KEY, serviceId, date],
    queryFn: ({ signal }) => appointmentService.listFreeSlots(serviceId, date, signal),
    enabled: Boolean(serviceId) && date >= currentArgentinaDateKey(),
    staleTime: 0,
    // Cancelar, reprogramar o bloquear pasa con el alta cerrada: al reabrirla
    // se veian los horarios de antes hasta que llegaban los nuevos.
    gcTime: 0
  })

import { BaseService } from './BaseService'
import type { Appointment } from '../../domain/entities/Appointment'
import type {
  AgendaSlot,
  AppointmentRange,
  CreateBookingInput,
  IBookingRepository,
  RescheduleInput
} from '../../domain/repositories/IBookingRepository'
import apiClient from '../../infrastructure/http/client'
import { HttpBookingRepository } from '../../infrastructure/repositories/HttpBookingRepository'

/**
 * Service to manage internal Appointment operations.
 * Extends BaseService<Appointment> to leverage template execute method, logging, and error handling.
 */
export class AppointmentService extends BaseService<Appointment> {
  protected repository: IBookingRepository

  /**
   * Initializes a new instance of the AppointmentService.
   *
   * @param repository The injected Booking repository implementation.
   */
  constructor(repository: IBookingRepository) {
    super()
    this.repository = repository
  }

  async getCalendarRange(
    fromDate: string,
    toDate: string,
    pageSize = 100
  ): Promise<AppointmentRange> {
    return await this.execute(async () => {
      return await this.repository.searchByDateRange(fromDate, toDate, pageSize)
    }, 'getCalendarRange')
  }

  /** Free slots suggested by the store's grid; see `IBookingRepository.listFreeSlots`. */
  async listFreeSlots(
    serviceId: string,
    date: string,
    signal?: AbortSignal
  ): Promise<AgendaSlot[]> {
    return await this.execute(
      () => this.repository.listFreeSlots(serviceId, date, signal),
      'listFreeSlots'
    )
  }

  /**
   * Books a new appointment from the internal administrative panel.
   *
   * @param data Raw booking parameters.
   * @returns A promise that resolves to the public_id of the new appointment.
   */
  async bookAppointment(data: CreateBookingInput): Promise<string> {
    return await this.execute(() => this.repository.create(data), 'bookAppointment')
  }

  /**
   * Confirms a pending appointment.
   *
   * @param id The unique identifier of the appointment.
   * @returns A promise resolving to void.
   */
  async confirm(id: string): Promise<void> {
    await this.execute(async () => {
      await this.repository.confirm(id)
    }, 'confirm')
  }

  /**
   * Completes an appointment.
   *
   * @param id The unique identifier of the appointment.
   * @returns A promise resolving to void.
   */
  async complete(id: string): Promise<void> {
    await this.execute(async () => {
      await this.repository.complete(id)
    }, 'complete')
  }

  /**
   * Cancels an appointment.
   *
   * @param id The unique identifier of the appointment.
   * @returns A promise resolving to void.
   */
  async cancel(id: string): Promise<void> {
    await this.execute(async () => {
      await this.repository.cancel(id)
    }, 'cancel')
  }

  async release(id: string): Promise<void> {
    await this.execute(async () => {
      await this.repository.release(id)
    }, 'release')
  }

  /**
   * Marks the client as absent for the appointment.
   *
   * @param id The unique identifier of the appointment.
   * @returns A promise resolving to void.
   */
  async markAbsent(id: string): Promise<void> {
    await this.execute(async () => {
      await this.repository.markAbsent(id)
    }, 'markAbsent')
  }

  /**
   * Moves an appointment to a new start time (the backend derives the end
   * from the service duration).
   *
   * @param id The unique identifier of the appointment.
   * @param input New start, idempotency key and the admin-only
   *   `allowOutsideSchedule` flag.
   */
  async reschedule(id: string, input: RescheduleInput): Promise<void> {
    await this.execute(async () => {
      await this.repository.reschedule(id, input)
    }, 'reschedule')
  }
}

export const appointmentService = new AppointmentService(new HttpBookingRepository(apiClient))

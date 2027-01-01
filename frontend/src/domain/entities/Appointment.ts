import type { AddonQuantity } from '../value-objects/AddonSelection'
import type { AppointmentChargeSnapshot } from '../value-objects/AppointmentCharge'
import { BookingTimeSpan } from '../value-objects/BookingTimeSpan'
import { UserId } from '../value-objects/UserId'

interface AppointmentProps {
  id: UserId
  serviceId: string
  serviceName: string
  staffId: string
  staffName: string | null
  clientName: string
  clientPhone: string | null
  /**
   * Recibe avisos por email. Una reserva sin email (propuesta por Mateo,
   * 2026-10-16) no: la agenda sugiere avisarle por WhatsApp al cancelar.
   */
  clientHasEmail: boolean
  timeSpan: BookingTimeSpan
  /**
   * Crudo a proposito: un estado que el front todavia no conoce no puede
   * tumbar la agenda entera. Las reglas viven en BookingStatus.ts
   * (isBookingStatus, bookingActionsFor) y un desconocido no ofrece acciones.
   */
  status: string
  notes: string | null
  /** Adicionales del turno (nombre y cantidad; la agenda no ve importes). */
  addons: readonly AddonQuantity[]
  /** "Corte + Barba" con varios servicios; si no, el nombre del servicio. */
  servicesLabel: string
  /** Ausente en payloads viejos; nulo en los campos de cobro puede ser legítimo. */
  charge?: AppointmentChargeSnapshot
}

export class Appointment {
  private props: AppointmentProps

  private constructor(props: AppointmentProps) {
    this.props = props
  }

  static fromPrimitives(props: {
    public_id: string
    service_id: string
    service_name: string
    staff_id: string
    staff_name?: string | null
    client_name: string
    client_phone?: string | null
    client_has_email?: boolean | null
    starts_at: string
    ends_at: string
    status: string
    notes: string | null
    addons?: readonly AddonQuantity[] | null
    services_label?: string | null
    price_amount?: number | string | null
    payment_status?: string | null
    payment_amount?: number | string | null
    remaining_amount?: number | string | null
    remainder_payment?: {
      amount: number | string
      method?: string | null
      created_at: string
    } | null
    addons_amount?: number | string | null
  }): Appointment {
    const chargeFields = [
      'price_amount',
      'payment_status',
      'payment_amount',
      'remaining_amount',
      'remainder_payment',
      'addons_amount'
    ] as const
    const hasChargeProjection = chargeFields.some((field) =>
      Object.prototype.hasOwnProperty.call(props, field)
    )

    return new Appointment({
      id: UserId.create(props.public_id),
      serviceId: props.service_id,
      serviceName: props.service_name,
      staffId: props.staff_id,
      staffName: props.staff_name ?? null,
      clientName: props.client_name,
      clientPhone: props.client_phone ?? null,
      // Sin el dato (respuesta vieja) no se sugiere nada: se asume que si.
      clientHasEmail: props.client_has_email !== false,
      timeSpan: BookingTimeSpan.create(props.starts_at, props.ends_at),
      status: props.status,
      notes: props.notes,
      addons: (props.addons ?? []).map((addon) => ({
        name: addon.name,
        quantity: addon.quantity
      })),
      // Una respuesta vieja no lo trae: el turno es de un solo servicio.
      servicesLabel: props.services_label || props.service_name,
      charge: hasChargeProjection
        ? {
            priceAmount: props.price_amount,
            paymentStatus: props.payment_status,
            paymentAmount: props.payment_amount,
            remainingAmount: props.remaining_amount,
            remainderPayment:
              props.remainder_payment === undefined || props.remainder_payment === null
                ? props.remainder_payment
                : {
                    amount: props.remainder_payment.amount,
                    method: props.remainder_payment.method,
                    createdAt: props.remainder_payment.created_at
                  },
            addonsAmount: props.addons_amount
          }
        : undefined
    })
  }

  // Getters
  get id() {
    return this.props.id.getValue()
  }
  get serviceId() {
    return this.props.serviceId
  }
  get serviceName() {
    return this.props.serviceName
  }
  get staffId() {
    return this.props.staffId
  }
  get staffName() {
    return this.props.staffName
  }
  get clientName() {
    return this.props.clientName
  }
  get clientPhone(): string | null {
    return this.props.clientPhone
  }
  get clientHasEmail(): boolean {
    return this.props.clientHasEmail
  }
  get timeSpan() {
    return this.props.timeSpan
  }
  get status(): string {
    return this.props.status
  }
  get notes() {
    return this.props.notes
  }
  get addons() {
    return this.props.addons
  }
  get servicesLabel(): string {
    return this.props.servicesLabel
  }
  get charge(): AppointmentChargeSnapshot | undefined {
    return this.props.charge
  }

  // Los mutadores confirm() / markAbsent() / complete() / reschedule() se
  // eliminaron a proposito: mutaban el estado a mano (reschedule() forzaba
  // 'pending', una transicion que ni siquiera existe en
  // ALLOWED_STATUS_TRANSITIONS para 'confirmed') sin replicar el grafo real
  // del backend, y eran una tercera fuente de verdad divergente esperando a
  // que alguien la cableara a un boton. Las transiciones se piden a la API,
  // que es la unica autoridad sobre el estado del turno.

  toPrimitives() {
    const charge = this.props.charge
    return {
      public_id: this.props.id.getValue(),
      service_id: this.props.serviceId,
      service_name: this.props.serviceName,
      staff_id: this.props.staffId,
      staff_name: this.props.staffName,
      client_name: this.props.clientName,
      client_phone: this.props.clientPhone,
      client_has_email: this.props.clientHasEmail,
      starts_at: this.props.timeSpan.getStartsAt().toISOString(),
      ends_at: this.props.timeSpan.getEndsAt().toISOString(),
      status: this.props.status,
      notes: this.props.notes,
      addons: this.props.addons.map((addon) => ({ ...addon })),
      services_label: this.props.servicesLabel,
      ...(charge?.priceAmount !== undefined ? { price_amount: charge.priceAmount } : {}),
      ...(charge?.paymentStatus !== undefined ? { payment_status: charge.paymentStatus } : {}),
      ...(charge?.paymentAmount !== undefined ? { payment_amount: charge.paymentAmount } : {}),
      ...(charge?.remainingAmount !== undefined
        ? { remaining_amount: charge.remainingAmount }
        : {}),
      ...(charge?.remainderPayment !== undefined
        ? {
            remainder_payment:
              charge.remainderPayment === null
                ? null
                : {
                    amount: charge.remainderPayment.amount,
                    method: charge.remainderPayment.method,
                    created_at: charge.remainderPayment.createdAt
                  }
          }
        : {}),
      ...(charge?.addonsAmount !== undefined ? { addons_amount: charge.addonsAmount } : {})
    }
  }
}

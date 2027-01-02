import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  paymentsService,
  type AppointmentSearchItem,
  type AppointmentSearchFilters,
  type GatewayConfig,
  type MercadoPagoOAuthStart,
  type OutboxStats,
  type PaymentPreference,
  type PaymentRecord,
  type PromotionPayload,
  type PromotionRecord,
  type ProcessOutboxResult,
  type ReconciliationSummary,
  type RemainderPaymentInput,
  type RemainderPaymentRecord
} from '@application/services/PaymentsService'

export const useGatewayConfig = () =>
  useQuery<GatewayConfig>({
    queryKey: ['payments-gateway-config'],
    queryFn: () => paymentsService.getGatewayConfig()
  })

export const useStartMercadoPagoOAuth = () =>
  useMutation<MercadoPagoOAuthStart, Error>({
    mutationFn: () => paymentsService.startMercadoPagoOAuth()
  })

export const useRefreshMercadoPagoOAuth = () => {
  const queryClient = useQueryClient()
  return useMutation<GatewayConfig, Error>({
    mutationFn: () => paymentsService.refreshMercadoPagoOAuth(),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['payments-gateway-config'] })
    }
  })
}

export const useDisconnectMercadoPagoOAuth = () => {
  const queryClient = useQueryClient()
  return useMutation<{ disconnected: boolean }, Error>({
    mutationFn: () => paymentsService.disconnectMercadoPagoOAuth(),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['payments-gateway-config'] })
    }
  })
}

export const usePaymentsAppointments = () =>
  useQuery<AppointmentSearchItem[]>({
    queryKey: ['payments-appointments'],
    queryFn: () => paymentsService.getAppointments()
  })

export const usePendingDepositAppointments = (
  enabled: boolean,
  filters: AppointmentSearchFilters = {}
) =>
  useInfiniteQuery({
    queryKey: ['payments-pending-deposits', filters],
    queryFn: ({ pageParam }) => paymentsService.getPendingDepositsPage(pageParam, filters),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    enabled
  })

// El link crea (o reabre) el cobro del turno: la tarjeta de Cobros y el
// resumen de pendientes quedan viejos (revision de la PR #131, S3).
const PAYMENT_LINK_QUERIES = [
  ['payments-reconciliation-summary'],
  ['payments-appointments'],
  ['payments-pending-deposits']
] as const

export const useCreatePaymentPreference = () => {
  const queryClient = useQueryClient()
  return useMutation<PaymentPreference, Error, string>({
    mutationFn: (appointmentId) => paymentsService.createPreference(appointmentId),
    onSuccess: () => {
      PAYMENT_LINK_QUERIES.forEach((queryKey) => {
        void queryClient.invalidateQueries({ queryKey: [...queryKey] })
      })
    }
  })
}

export const usePromotions = (enabled = true, includeInactive = true) =>
  useQuery<PromotionRecord[]>({
    queryKey: ['payments-promotions', includeInactive],
    queryFn: () => paymentsService.listPromotions(includeInactive),
    enabled
  })

export const useCreatePromotion = () => {
  const queryClient = useQueryClient()
  return useMutation<PromotionRecord, Error, PromotionPayload>({
    mutationFn: (payload) => paymentsService.createPromotion(payload),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['payments-promotions'] })
    }
  })
}

export const useUpdatePromotion = () => {
  const queryClient = useQueryClient()
  return useMutation<
    PromotionRecord,
    Error,
    { promotionId: string; payload: Partial<PromotionPayload> }
  >({
    mutationFn: ({ promotionId, payload }) => paymentsService.updatePromotion(promotionId, payload),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['payments-promotions'] })
    }
  })
}

// Confirmar a mano o devolver cambia el estado del cobro, lo sincroniza al
// turno y publica un evento en el outbox (`payments/application.py`): todo lo
// que se lee de esas tres cosas queda viejo.
const PAYMENT_STATE_QUERIES = [
  ['payments-reconciliation-summary'],
  ['payments-appointments'],
  ['payments-pending-deposits'],
  ['payments-outbox-stats'],
  ['calendar-agenda']
] as const

const REFUND_STATE_QUERIES = [
  ...PAYMENT_STATE_QUERIES,
  ['reports-summary'],
  ['reports-professionals'],
  ['dashboard-summary']
] as const

export const useManualConfirmPayment = () => {
  const queryClient = useQueryClient()
  return useMutation<
    PaymentRecord,
    Error,
    { appointmentId: string; amount?: number; notes?: string }
  >({
    mutationFn: ({ appointmentId, amount, notes }) =>
      paymentsService.manualConfirm(appointmentId, amount, notes),
    onSuccess: () => {
      PAYMENT_STATE_QUERIES.forEach((queryKey) => {
        void queryClient.invalidateQueries({ queryKey: [...queryKey] })
      })
    }
  })
}

// El resto de un turno (D-20261008-01) cambia lo pagado en Cobros y el
// ingreso que suman la conciliacion, los reportes y el panel.
const REMAINDER_QUERIES = [
  ['payments-reconciliation-summary'],
  ['payments-appointments'],
  ['payments-pending-deposits'],
  ['reports-summary'],
  ['reports-professionals'],
  ['dashboard-summary']
] as const

const invalidateRemainderQueries = (queryClient: ReturnType<typeof useQueryClient>) => {
  REMAINDER_QUERIES.forEach((queryKey) => {
    void queryClient.invalidateQueries({ queryKey: [...queryKey] })
  })
}

export const useRecordRemainingPayment = () => {
  const queryClient = useQueryClient()
  return useMutation<
    RemainderPaymentRecord,
    Error,
    RemainderPaymentInput & { appointmentId: string }
  >({
    mutationFn: ({ appointmentId, ...input }) =>
      paymentsService.recordRemainingPayment(appointmentId, input),
    onSuccess: () => invalidateRemainderQueries(queryClient)
  })
}

export const useRevertRemainingPayment = () => {
  const queryClient = useQueryClient()
  return useMutation<RemainderPaymentRecord, Error, string>({
    mutationFn: (appointmentId) => paymentsService.revertRemainingPayment(appointmentId),
    onSuccess: () => invalidateRemainderQueries(queryClient)
  })
}

export const useRefundPayment = () => {
  const queryClient = useQueryClient()
  return useMutation<
    PaymentRecord,
    Error,
    { paymentId: string; amount?: number; reason?: string; manual?: boolean }
  >({
    mutationFn: ({ paymentId, amount, reason, manual }) =>
      paymentsService.refund(paymentId, amount, reason, manual),
    onSuccess: () => {
      REFUND_STATE_QUERIES.forEach((queryKey) => {
        void queryClient.invalidateQueries({ queryKey: [...queryKey] })
      })
    }
  })
}

export const useReconciliationSummary = (enabled = true) =>
  useQuery<ReconciliationSummary>({
    queryKey: ['payments-reconciliation-summary'],
    enabled,
    queryFn: () => paymentsService.getReconciliationSummary()
  })

export const useOutboxStats = (enabled = true) =>
  useQuery<OutboxStats>({
    queryKey: ['payments-outbox-stats'],
    enabled,
    queryFn: () => paymentsService.getOutboxStats()
  })

export const useProcessOutbox = () => {
  const queryClient = useQueryClient()
  return useMutation<ProcessOutboxResult, Error, number | undefined>({
    mutationFn: (limit) => paymentsService.processOutbox(limit),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['payments-outbox-stats'] })
      void queryClient.invalidateQueries({ queryKey: ['payments-reconciliation-summary'] })
    }
  })
}

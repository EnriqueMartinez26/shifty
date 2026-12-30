import { useQuery } from '@tanstack/react-query'

import {
  userService,
  type ClientCandidate,
  type ClientPhoneMatches
} from '@application/services/UserService'

import { ForbiddenError } from '@shared/errors/ForbiddenError'
import { clientPhoneDigits, isValidClientPhone } from '@shared/utils/clientPhone'

import { useDebouncedValue } from './useDebouncedValue'
import { useAuth } from '../context/AuthContext'

const SEARCH_DEBOUNCE_MS = 400

type ClientSearchStatus = 'idle' | 'searching' | 'done' | 'forbidden' | 'error'

interface ClientPhoneSearch {
  status: ClientSearchStatus
  candidates: ClientCandidate[]
  truncated: boolean
  sameUnresolved: boolean
  retry: () => void
}

/**
 * Busca clientes por telefono mientras se escribe. Solo muestra resultados del
 * telefono que esta en pantalla: mientras espera, los del anterior no se ven.
 * Son datos personales, asi que no quedan en cache al dejar de usarse
 * (`gcTime: 0`) ni se vuelven a pedir solos al enfocar la ventana. La clave
 * lleva usuario, tienda y rol: la respuesta que pidio una sesion no puede verse
 * en otra. `staleTime: 0`: soltar una ficha vuelve a preguntar, porque pudo
 * haber cambiado.
 */
export const useClientPhoneSearch = (phone: string, enabled: boolean): ClientPhoneSearch => {
  const { user } = useAuth()
  const digits = isValidClientPhone(phone) ? clientPhoneDigits(phone) : ''
  const settledDigits = useDebouncedValue(digits, SEARCH_DEBOUNCE_MS)
  const active = enabled && digits !== ''
  const settled = digits === settledDigits

  const query = useQuery<ClientPhoneMatches>({
    queryKey: [
      'client-phone-search',
      user?.public_id,
      user?.store_id,
      user?.role,
      user?.is_global_admin,
      settledDigits
    ],
    queryFn: ({ signal }) => userService.findClientsByPhone(settledDigits, signal),
    enabled: active && settled,
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false
  })

  const status = ((): ClientSearchStatus => {
    if (!active) return 'idle'
    if (!settled || query.isFetching) return 'searching'
    if (query.isError) return query.error instanceof ForbiddenError ? 'forbidden' : 'error'
    return query.data ? 'done' : 'searching'
  })()

  return {
    status,
    candidates: status === 'done' ? (query.data?.candidates ?? []) : [],
    truncated: status === 'done' && Boolean(query.data?.truncated),
    sameUnresolved: status === 'done' && Boolean(query.data?.sameUnresolved),
    retry: () => {
      if (active) void query.refetch()
    }
  }
}

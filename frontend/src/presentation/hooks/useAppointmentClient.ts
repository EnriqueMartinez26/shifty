import { useState } from 'react'

import type { ClientCandidate } from '@application/services/UserService'

import { clientPhoneDigits, isValidClientPhone } from '@shared/utils/clientPhone'

import { useClientPhoneSearch } from './useClientPhoneSearch'
import { useAuth } from '../context/AuthContext'
import { hasAnyRole, ROLES_ADMIN_SUPER } from '../context/roles'

/** `AppointmentCreate.client_name` del backend. */
const MAX_CLIENT_NAME = 100

/**
 * Cliente del turno: lo tipeado y, si se eligio una, la ficha existente.
 * `onClientChange` corre al elegir o soltar una ficha: el email cargado para una
 * persona no puede quedar en el turno de otra.
 */
export const useAppointmentClient = (onClientChange: () => void) => {
  const { user } = useAuth()
  const [phone, setPhone] = useState('')
  const [name, setName] = useState('')
  const [selected, setSelected] = useState<ClientCandidate | null>(null)
  const [newClientDigits, setNewClientDigits] = useState<string | null>(null)
  // `GET /users/` es solo de administradores: al resto le responde 403, asi
  // que ni se pide y cargan los datos a mano.
  const canSearch = hasAnyRole(user?.role, ROLES_ADMIN_SUPER, user?.is_global_admin)
  const search = useClientPhoneSearch(phone, canSearch && selected === null)

  const samePhone = search.candidates.filter((candidate) => candidate.match === 'same')
  const isNewClient = newClientDigits === clientPhoneDigits(phone)
  const mustChoose = !selected && samePhone.length > 0 && !isNewClient

  const release = () => {
    if (!selected) return
    if (selected.name) setName('')
    setSelected(null)
    onClientChange()
  }

  return {
    phone,
    name,
    selected,
    canSearch,
    search,
    /** Hay fichas con ese telefono y falta decir cual es, o que no es ninguna. */
    mustChoose,
    /** Si para el servidor es el mismo telefono, usa esa ficha: no puede ser otro. */
    canBeNewClient: mustChoose && !samePhone.some((candidate) => candidate.sameIdentity),
    missing: [
      !selected && !isValidClientPhone(phone) && 'teléfono',
      search.status === 'searching' && 'terminar de buscar el teléfono',
      mustChoose && 'elegir el cliente',
      !name.trim() && 'nombre'
    ],
    payload: {
      // El de una ficha puede pasar el tope del alta; el servidor usa el guardado.
      client_name: selected ? name.trim().slice(0, MAX_CLIENT_NAME) : name.trim(),
      // Una ficha puede tener simbolos que el alta no acepta: viajan los digitos.
      client_phone: selected ? selected.phone.replace(/\D/g, '') : phone.trim(),
      client_id: selected?.id
    },
    setName,
    /** Otro telefono es otra persona: la ficha elegida y su nombre se sueltan. */
    changePhone: (value: string) => {
      setPhone(value)
      release()
    },
    select: (candidate: ClientCandidate) => {
      setSelected(candidate)
      setPhone(candidate.phone)
      if (candidate.name) setName(candidate.name)
      onClientChange()
    },
    clearSelection: release,
    confirmNewClient: () => setNewClientDigits(clientPhoneDigits(phone))
  }
}

export type AppointmentClient = ReturnType<typeof useAppointmentClient>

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
  const mayBeNew = search.candidates.some((candidate) => candidate.match === 'likely')
  const isNewClient = newClientDigits === clientPhoneDigits(phone)
  const mustChoose = !selected && (samePhone.length > 0 || (mayBeNew && !isNewClient))

  // Sin ver la ficha de ese telefono no se puede decir que no existe: el alta la
  // usaria sin avisar.
  const isUnresolved = !selected && search.sameUnresolved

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
    /** Hay fichas que son o pueden ser de ese telefono y falta decir cual. */
    mustChoose,
    /** No se sabe si hay una ficha con ese telefono: no se crea sin elegir. */
    isUnresolved,
    /** Con el mismo telefono el servidor usa esa ficha: no puede ser otro. */
    canBeNewClient: mustChoose && samePhone.length === 0 && !isUnresolved,
    /** Mas de una ficha con ese telefono: sin elegir, el servidor lo rechaza. */
    isAmbiguous: samePhone.length > 1,
    missing: [
      !selected && !isValidClientPhone(phone) && 'teléfono',
      search.status === 'searching' && 'terminar de buscar el teléfono',
      mustChoose && 'elegir el cliente',
      isUnresolved && !mustChoose && 'teléfono completo',
      !name.trim() && 'nombre'
    ],
    payload: {
      // El de una ficha puede pasar el tope del alta; el servidor usa el guardado.
      client_name: selected ? name.trim().slice(0, MAX_CLIENT_NAME) : name.trim(),
      client_phone: phone.trim(),
      client_id: selected?.id
    },
    setName,
    /** Otro telefono es otra persona: la ficha elegida y su nombre se sueltan. */
    changePhone: (value: string) => {
      setPhone(value)
      release()
    },
    select: (candidate: ClientCandidate) => {
      if (!candidate.phoneDigits) return
      setSelected(candidate)
      // Una ficha puede tener simbolos que el alta no acepta: van los digitos.
      setPhone(candidate.phoneDigits)
      if (candidate.name) setName(candidate.name)
      onClientChange()
    },
    clearSelection: release,
    /** El servidor vio otras fichas que esta pantalla: se vuelve a buscar. */
    searchAgain: () => {
      release()
      search.retry()
    },
    confirmNewClient: () => setNewClientDigits(clientPhoneDigits(phone))
  }
}

export type AppointmentClient = ReturnType<typeof useAppointmentClient>

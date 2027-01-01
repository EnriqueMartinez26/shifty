import React from 'react'

import type { ClientCandidate } from '@application/services/UserService'

import { appointmentSecondaryButtonClass } from './AppointmentField'
import { buttonStyles2000s, colors2000s } from '../../../../theme/colors'
import type { AppointmentClient } from '../../../hooks/useAppointmentClient'

interface ClientLookupProps {
  client: AppointmentClient
  onFocusPhone: () => void
  onFocusName: () => void
}

const Notice: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <p className="text-sm font-bold" style={{ color: colors2000s.text.secondary }}>
    {children}
  </p>
)

const displayName = (candidate: ClientCandidate) => candidate.name ?? 'Cliente sin nombre'

const SelectedClient: React.FC<{ client: ClientCandidate; onClear: () => void }> = ({
  client,
  onClear
}) => (
  <div
    className="flex flex-wrap items-center justify-between gap-3 rounded-md border p-3"
    style={{
      background: colors2000s.status.success.bg,
      borderColor: colors2000s.status.success.border
    }}
  >
    <div className="min-w-0 text-sm" style={{ color: colors2000s.text.primary }}>
      <p className="break-words font-black">Cliente elegido: {displayName(client)}</p>
      {!client.isActive && <p>Este cliente está inactivo.</p>}
    </div>
    <button
      type="button"
      autoFocus
      onClick={onClear}
      aria-label="Cambiar cliente"
      className={appointmentSecondaryButtonClass}
      style={buttonStyles2000s.default}
    >
      Cambiar
    </button>
  </div>
)

const MATCH_LABELS: Record<ClientCandidate['match'], string> = {
  same: 'Mismo teléfono',
  likely: 'Puede ser el mismo teléfono',
  partial: 'Teléfono parecido'
}

const CandidateInfo: React.FC<{ candidate: ClientCandidate }> = ({ candidate }) => (
  <>
    <span className="block break-words font-black">{displayName(candidate)}</span>
    <span className="block break-words" style={{ color: colors2000s.text.secondary }}>
      {candidate.phone} · {MATCH_LABELS[candidate.match]}
      {!candidate.isActive && ' · Inactivo'}
    </span>
  </>
)

const Candidates: React.FC<{
  candidates: ClientCandidate[]
  onSelect: (candidate: ClientCandidate) => void
}> = ({ candidates, onSelect }) => (
  <ul className="max-h-60 space-y-2 overflow-y-auto" aria-label="Clientes encontrados">
    {candidates.map((candidate) => (
      <li key={candidate.id}>
        {candidate.phoneDigits ? (
          <button
            type="button"
            onClick={() => onSelect(candidate)}
            className={`${appointmentSecondaryButtonClass} w-full text-left`}
            style={buttonStyles2000s.default}
          >
            <CandidateInfo candidate={candidate} />
          </button>
        ) : (
          <div className="px-4 py-2 text-sm" style={{ color: colors2000s.text.primary }}>
            <CandidateInfo candidate={candidate} />
            Para elegirlo, corregí su teléfono en Usuarios.
          </div>
        )}
      </li>
    ))}
  </ul>
)

const resultMessage = ({
  search,
  mustChoose,
  canBeNewClient,
  isAmbiguous,
  isUnresolved
}: AppointmentClient): string => {
  if (isAmbiguous) return 'Hay más de un cliente con ese teléfono. Elegí cuál es.'
  if (isUnresolved) {
    return 'No podemos saber si ese teléfono ya es de un cliente: hay demasiados parecidos. Elegilo de la lista o escribí el teléfono completo, con código de área.'
  }
  if (mustChoose) {
    return canBeNewClient
      ? 'Ese teléfono parece ser de un cliente. Elegilo, o confirmá que es otro.'
      : 'Ese teléfono ya es de un cliente. Elegilo para seguir.'
  }
  if (search.truncated) {
    return 'Hay demasiadas coincidencias para mostrarlas todas. Completá el teléfono o cargá los datos a mano.'
  }
  if (search.candidates.length > 0) {
    return 'Encontramos teléfonos parecidos. Elegí uno o completá el nombre para un cliente nuevo.'
  }
  return 'No encontramos clientes con ese teléfono. Completá el nombre para cargarlo.'
}

/** Resultado de buscar el telefono: nunca elige solo, ni con una coincidencia. */
export const ClientLookup: React.FC<ClientLookupProps> = ({
  client,
  onFocusPhone,
  onFocusName
}) => {
  const { search, selected } = client
  if (selected) {
    return (
      <SelectedClient
        client={selected}
        onClear={() => {
          client.clearSelection()
          onFocusPhone()
        }}
      />
    )
  }
  return (
    <div className="space-y-2">
      <div role="status">
        {search.status === 'idle' && (
          <Notice>Escribí el teléfono y buscamos si ya es cliente.</Notice>
        )}
        {search.status === 'searching' && <Notice>Buscando clientes…</Notice>}
        {search.status === 'forbidden' && (
          <Notice>Tu usuario no puede buscar clientes. Completá los datos a mano.</Notice>
        )}
        {search.status === 'error' && (
          <Notice>No pudimos buscar clientes. Reintentá o completá los datos a mano.</Notice>
        )}
        {search.status === 'done' && <Notice>{resultMessage(client)}</Notice>}
      </div>
      {search.status === 'error' && (
        <button
          type="button"
          onClick={() => {
            search.retry()
            onFocusPhone()
          }}
          className={appointmentSecondaryButtonClass}
          style={buttonStyles2000s.default}
        >
          Reintentar búsqueda
        </button>
      )}
      {search.candidates.length > 0 && (
        <Candidates candidates={search.candidates} onSelect={client.select} />
      )}
      {client.canBeNewClient && (
        <button
          type="button"
          onClick={() => {
            client.confirmNewClient()
            onFocusName()
          }}
          className={appointmentSecondaryButtonClass}
          style={buttonStyles2000s.default}
        >
          Es otro cliente
        </button>
      )}
    </div>
  )
}

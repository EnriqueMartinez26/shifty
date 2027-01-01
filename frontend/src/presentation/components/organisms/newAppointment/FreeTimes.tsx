import React, { useState } from 'react'

import { appointmentSecondaryButtonClass } from './AppointmentField'
import { buttonStyles2000s, colors2000s } from '../../../../theme/colors'

const COLLAPSED_COUNT = 8

interface FreeTimesProps {
  /** `HH:mm` en hora argentina, ya sin repetidos. */
  times: string[]
  selectedTime: string
  loading: boolean
  failed: boolean
  onSelect: (time: string) => void
}

/**
 * Horarios libres como ayuda. La hora manual sigue disponible: la grilla omite
 * horarios que el alta del panel acepta (antelacion, huecos, turnos pasados).
 */
export const FreeTimes: React.FC<FreeTimesProps> = ({
  times,
  selectedTime,
  loading,
  failed,
  onSelect
}) => {
  const [expanded, setExpanded] = useState(false)

  if (loading || failed || times.length === 0) {
    return (
      <p role="status" className="text-sm font-bold" style={{ color: colors2000s.text.secondary }}>
        {loading
          ? 'Buscando horarios libres…'
          : failed
            ? 'No pudimos cargar los horarios libres. Escribí la hora.'
            : 'No hay horarios libres para sugerir ese día. Podés escribir otra hora.'}
      </p>
    )
  }

  return (
    <div className="space-y-2">
      <div
        role="group"
        aria-label="Horarios libres"
        className="grid grid-cols-3 gap-2 min-[380px]:grid-cols-4"
      >
        {(expanded ? times : times.slice(0, COLLAPSED_COUNT)).map((time) => (
          <button
            key={time}
            type="button"
            aria-pressed={time === selectedTime}
            onClick={() => onSelect(time)}
            className={`${appointmentSecondaryButtonClass} rounded !px-1`}
            style={time === selectedTime ? buttonStyles2000s.selected : buttonStyles2000s.default}
          >
            {time}
          </button>
        ))}
      </div>
      {times.length > COLLAPSED_COUNT && (
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
          className={appointmentSecondaryButtonClass}
          style={buttonStyles2000s.default}
        >
          {expanded ? 'Ver menos horarios' : `Ver los ${times.length} horarios`}
        </button>
      )}
    </div>
  )
}

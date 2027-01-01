import React, { useState } from 'react'

import { Plus } from 'lucide-react'

import { appointmentSecondaryButtonClass } from './AppointmentField'
import { buttonStyles2000s } from '../../../../theme/colors'

interface OptionalFieldProps {
  openLabel: string
  /** El campo enfocado al abrirse; una vez abierto no se vuelve a plegar. */
  children: React.ReactNode
}

/**
 * Campo opcional plegado. No se puede volver a plegar a proposito: un email
 * invalido escondido frenaria el envio sin que se vea por que.
 */
export const OptionalField: React.FC<OptionalFieldProps> = ({ openLabel, children }) => {
  const [open, setOpen] = useState(false)
  if (open) return <>{children}</>
  return (
    <button
      type="button"
      onClick={() => setOpen(true)}
      className={`${appointmentSecondaryButtonClass} flex items-center gap-1.5`}
      style={buttonStyles2000s.default}
    >
      <Plus size={16} aria-hidden="true" /> {openLabel}
    </button>
  )
}

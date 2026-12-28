import React from 'react'

import { colors2000s } from '../../../../theme/colors'

export const appointmentFieldClass =
  'w-full min-w-0 min-h-11 rounded-md px-4 py-3 text-base font-bold outline-none'

/** Accion secundaria con la misma altura tactil y foco visible en todo el alta. */
export const appointmentSecondaryButtonClass =
  'min-h-11 px-4 py-2 text-sm font-bold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-brand-accent)]'

interface AppointmentFieldProps {
  icon?: React.ReactNode
  label: string
  children: React.ReactNode
}

export const AppointmentField: React.FC<AppointmentFieldProps> = ({ icon, label, children }) => (
  <label className="block min-w-0 space-y-1.5">
    <span
      className="ml-1 flex items-center gap-1.5 text-sm font-bold"
      style={{ color: colors2000s.text.secondary }}
    >
      {icon} {label}
    </span>
    {children}
  </label>
)

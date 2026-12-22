import { fireEvent, render, screen } from '@testing-library/react'

import { AgendaAppointmentDetail } from './AgendaAppointmentDetail'
import type { UnifiedCalendarEvent } from '../../../lib/calendarEvents'

const appointment: UnifiedCalendarEvent = {
  id: 'apt-1',
  type: 'appointment',
  staffId: 'staff-1',
  staffName: 'Ana Gómez',
  title: 'Carla Ruiz',
  subtitle: 'Corte y barba',
  startsAt: new Date('2026-09-15T13:00:00.000Z'),
  endsAt: new Date('2026-09-15T13:45:00.000Z'),
  status: 'confirmed',
  clientPhone: null,
  clientHasEmail: true,
  serviceId: 'service-1',
  addonsLabel: 'Diseño x1'
}

describe('AgendaAppointmentDetail', () => {
  it('shows loaded appointment details, closes on Escape, and restores focus', () => {
    const onClose = jest.fn()
    const opener = document.createElement('button')
    document.body.appendChild(opener)
    opener.focus()

    const { unmount } = render(
      <AgendaAppointmentDetail
        event={appointment}
        actions={<button type="button">Confirmar</button>}
        onClose={onClose}
      />
    )

    const dialog = screen.getByRole('dialog', { name: 'Carla Ruiz' })
    expect(screen.getByText('Corte y barba')).toBeInTheDocument()
    expect(screen.getByText('Ana Gómez')).toBeInTheDocument()
    expect(screen.getByText('Diseño x1')).toBeInTheDocument()
    expect(screen.getByText('Confirmado')).toBeInTheDocument()
    expect(document.activeElement).toBe(
      screen.getByRole('button', { name: 'Cerrar detalle del turno' })
    )

    fireEvent.keyDown(dialog, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
    unmount()
    expect(document.activeElement).toBe(opener)
    opener.remove()
  })

  it('restores focus to the attended section when completion removes the original opener', () => {
    const onClose = jest.fn()
    const opener = document.createElement('button')
    const attendedDetails = document.createElement('details')
    const attendedSummary = document.createElement('summary')
    attendedSummary.setAttribute('data-agenda-detail-focus-fallback', '')
    attendedDetails.appendChild(attendedSummary)
    document.body.append(opener, attendedDetails)
    opener.focus()

    const { unmount } = render(
      <AgendaAppointmentDetail
        event={appointment}
        actions={<button type="button">Confirmar</button>}
        onClose={onClose}
      />
    )

    opener.remove()
    unmount()

    expect(document.activeElement).toBe(attendedSummary)
    attendedDetails.remove()
  })
})

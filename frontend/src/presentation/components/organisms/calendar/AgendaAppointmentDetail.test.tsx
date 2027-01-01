import { fireEvent, render, screen, within } from '@testing-library/react'

import { AgendaAppointmentDetail } from './AgendaAppointmentDetail'
import { colors2000s } from '../../../../theme/colors'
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
    // El naranja es relleno, nunca texto: el rotulo usa la tinta secundaria.
    expect(colors2000s.text.secondary).toBe('#5c5c5c')
    expect(screen.getByText('Detalle del turno').style.color).toBe('rgb(92, 92, 92)')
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

  // QA 2026-12 (#387): cancelar desde el detalle desmontaba "Cancelar turno",
  // el foco caia en body y Escape dejaba de cerrar el detalle.
  it('keeps focus inside the detail when the focused action unmounts, and Escape still closes', () => {
    const onClose = jest.fn()
    const { rerender } = render(
      <AgendaAppointmentDetail
        event={appointment}
        actions={<button type="button">Cancelar turno</button>}
        onClose={onClose}
      />
    )
    const dialog = screen.getByRole('dialog', { name: 'Carla Ruiz' })
    within(dialog).getByRole('button', { name: 'Cancelar turno' }).focus()

    rerender(
      <AgendaAppointmentDetail
        event={{ ...appointment, status: 'cancelled' }}
        actions={null}
        onClose={onClose}
      />
    )

    expect(document.activeElement).toBe(
      within(dialog).getByRole('button', { name: 'Cerrar detalle del turno' })
    )
    fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('moves focus to the close button when the focused action becomes disabled', () => {
    const { rerender } = render(
      <AgendaAppointmentDetail
        event={appointment}
        actions={<button type="button">Confirmar turno</button>}
        onClose={jest.fn()}
      />
    )
    screen.getByRole('button', { name: 'Confirmar turno' }).focus()

    rerender(
      <AgendaAppointmentDetail
        event={appointment}
        actions={
          <button type="button" disabled>
            Confirmar turno
          </button>
        }
        onClose={jest.fn()}
      />
    )

    expect(document.activeElement).toBe(
      screen.getByRole('button', { name: 'Cerrar detalle del turno' })
    )
  })

  it('announces the status change politely', () => {
    const { rerender } = render(
      <AgendaAppointmentDetail event={appointment} actions={null} onClose={jest.fn()} />
    )
    rerender(
      <AgendaAppointmentDetail
        event={{ ...appointment, status: 'cancelled' }}
        actions={null}
        onClose={jest.fn()}
      />
    )

    const status = screen.getByText('Cancelado')
    expect(status).toHaveAttribute('aria-live', 'polite')
  })

  it('wraps Tab and Shift+Tab inside the detail, also from the dialog itself', () => {
    render(
      <AgendaAppointmentDetail
        event={appointment}
        actions={<button type="button">Confirmar turno</button>}
        onClose={jest.fn()}
      />
    )
    const dialog = screen.getByRole('dialog', { name: 'Carla Ruiz' })
    const close = screen.getByRole('button', { name: 'Cerrar detalle del turno' })
    const action = screen.getByRole('button', { name: 'Confirmar turno' })

    fireEvent.keyDown(close, { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(action)
    fireEvent.keyDown(action, { key: 'Tab' })
    expect(document.activeElement).toBe(close)

    // Un clic sobre texto deja el foco en el propio dialogo (tabIndex -1):
    // Shift+Tab desde ahi tampoco sale al fondo.
    dialog.focus()
    expect(document.activeElement).toBe(dialog)
    fireEvent.keyDown(dialog, { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(action)
    dialog.focus()
    fireEvent.keyDown(dialog, { key: 'Tab' })
    expect(document.activeElement).toBe(close)
  })

  it('falls back to the day heading when neither the opener nor the attended section exist', () => {
    const opener = document.createElement('button')
    const heading = document.createElement('h3')
    heading.tabIndex = -1
    heading.setAttribute('data-agenda-detail-focus-heading', '')
    document.body.append(opener, heading)
    opener.focus()

    const { unmount } = render(
      <AgendaAppointmentDetail event={appointment} actions={null} onClose={jest.fn()} />
    )
    opener.remove()
    unmount()

    expect(document.activeElement).toBe(heading)
    heading.remove()
  })

  // Review de #387 (2026-12-22): un clic sobre el texto de la confirmacion deja
  // el foco en body; el siguiente render lo traia al cierre del detalle, debajo
  // de la confirmacion, y Escape cerraba el detalle en vez de la confirmacion.
  it('does not pull focus under another modal dialog that is open on top', () => {
    const { rerender } = render(
      <AgendaAppointmentDetail event={appointment} actions={null} onClose={jest.fn()} />
    )
    const confirmation = document.createElement('div')
    confirmation.setAttribute('role', 'alertdialog')
    confirmation.setAttribute('aria-modal', 'true')
    document.body.appendChild(confirmation)
    ;(document.activeElement as HTMLElement | null)?.blur()
    expect(document.activeElement).toBe(document.body)

    rerender(<AgendaAppointmentDetail event={appointment} actions={null} onClose={jest.fn()} />)

    expect(document.activeElement).toBe(document.body)
    confirmation.remove()
  })

  it('falls back to the Agenda heading in the range views, which have no day heading', () => {
    const opener = document.createElement('button')
    const agendaHeading = document.createElement('h2')
    agendaHeading.tabIndex = -1
    agendaHeading.setAttribute('data-agenda-detail-focus-toolbar', '')
    document.body.append(opener, agendaHeading)
    opener.focus()

    const { unmount } = render(
      <AgendaAppointmentDetail event={appointment} actions={null} onClose={jest.fn()} />
    )
    opener.remove()
    unmount()

    expect(document.activeElement).toBe(agendaHeading)
    agendaHeading.remove()
  })

  it('muestra el telefono autorizado como enlace y el estado sin prefijo', () => {
    render(
      <AgendaAppointmentDetail
        event={{ ...appointment, clientPhone: '5491155550001' }}
        actions={null}
        onClose={jest.fn()}
      />
    )

    expect(screen.getByRole('link', { name: '5491155550001' })).toHaveAttribute(
      'href',
      'tel:+5491155550001'
    )
    expect(screen.getByText('Confirmado')).toBeInTheDocument()
    expect(screen.queryByText(/Turno:/)).not.toBeInTheDocument()
  })

  it('sin telefono autorizado no muestra la fila', () => {
    render(<AgendaAppointmentDetail event={appointment} actions={null} onClose={jest.fn()} />)

    expect(screen.queryByText('Teléfono')).not.toBeInTheDocument()
  })

  it('con otro dialogo encima, Escape no cierra el detalle de abajo', () => {
    const onClose = jest.fn()
    render(
      <>
        <AgendaAppointmentDetail
          event={appointment}
          actions={<button type="button">Reprogramar turno</button>}
          onClose={onClose}
        />
        <div role="dialog" aria-modal="true" aria-label="Reprogramar" />
      </>
    )

    fireEvent.keyDown(screen.getByRole('button', { name: 'Reprogramar turno' }), { key: 'Escape' })

    expect(onClose).not.toHaveBeenCalled()
  })
})

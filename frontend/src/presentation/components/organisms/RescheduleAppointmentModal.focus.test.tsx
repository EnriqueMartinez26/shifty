import { fireEvent, render, screen } from '@testing-library/react'

import { RescheduleAppointmentModal } from './RescheduleAppointmentModal'

it('toma el foco al abrirse, Escape lo cierra y el foco vuelve a quien lo abrio', () => {
  // Abierto desde el detalle del turno, el foco quedaba en el detalle: Escape
  // cerraba el dialogo de abajo y dejaba este abierto.
  const onClose = jest.fn()
  const opener = document.createElement('button')
  document.body.appendChild(opener)
  opener.focus()

  const { unmount } = render(
    <RescheduleAppointmentModal
      clientName="Ana"
      serviceName="Corte"
      staffName="Lucia"
      currentStartsAt="2026-10-01T13:00:00.000Z"
      canOverrideSchedule={false}
      busy={false}
      error={null}
      onSubmit={jest.fn()}
      onClose={onClose}
    />
  )

  expect(screen.getByLabelText('Nueva fecha')).toHaveFocus()
  fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
  expect(onClose).toHaveBeenCalledTimes(1)

  unmount()
  expect(opener).toHaveFocus()
  opener.remove()
})

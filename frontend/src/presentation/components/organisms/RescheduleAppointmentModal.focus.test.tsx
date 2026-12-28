import { fireEvent, render, screen, waitFor } from '@testing-library/react'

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

describe('cerrar la reprogramacion', () => {
  const abrir = (busy: boolean) => {
    const onClose = jest.fn()
    render(
      <RescheduleAppointmentModal
        clientName="Ana"
        serviceName="Corte"
        staffName="Lucia"
        currentStartsAt="2026-10-01T13:00:00.000Z"
        canOverrideSchedule={false}
        busy={busy}
        error={null}
        onSubmit={jest.fn()}
        onClose={onClose}
      />
    )
    return onClose
  }
  const cierres: [string, () => void][] = [
    ['Escape', () => fireEvent.keyDown(document.body, { key: 'Escape' })],
    ['Cerrar', () => fireEvent.click(screen.getByRole('button', { name: 'Cerrar' }))],
    ['Volver', () => fireEvent.click(screen.getByRole('button', { name: 'Volver' }))],
    [
      'el fondo',
      () => {
        const fondo = screen.getByRole('dialog').previousElementSibling
        if (fondo) fireEvent.click(fondo)
      }
    ]
  ]

  // Cerrar con el pedido en vuelo escondia el 409 y perdia la clave; si salia
  // bien, su respuesta cerraba el dialogo de OTRO turno abierto despues.
  it.each(cierres)('%s no cierra con el envio en curso', (_como, cerrar) => {
    const onClose = abrir(true)
    cerrar()
    expect(onClose).not.toHaveBeenCalled()
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })

  it.each(cierres)('%s pregunta si se cambio el horario', async (_como, cerrar) => {
    const onClose = abrir(false)
    fireEvent.change(screen.getByLabelText('Nueva hora'), { target: { value: '11:00' } })
    cerrar()
    expect(onClose).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Descartar' }))
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
  })
})

import { useState } from 'react'

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'

import { ConflictError, NetworkError } from '@shared/errors'

import { NewAppointmentModal } from './NewAppointmentModal'

const mockCrearTurno = jest.fn()
let mockPending = false

jest.mock('@presentation/hooks/useManagedServices', () => ({
  useManagedServices: () => ({ data: [{ id: 'svc-1', name: 'Corte', isActive: true }] })
}))
jest.mock('@presentation/hooks/useManagedStaff', () => ({
  useManagedStaff: () => ({ data: [] })
}))
jest.mock('@presentation/hooks/useCalendarAgenda', () => ({
  useCreateAppointment: () => ({ mutateAsync: mockCrearTurno, isPending: mockPending }),
  useRefreshAgenda: () => jest.fn()
}))
jest.mock('@presentation/hooks/useAgendaAvailability', () => ({
  useAgendaAvailability: () => ({ data: undefined, isFetching: false, isError: false })
}))
jest.mock('@presentation/hooks/useClientPhoneSearch', () => ({
  useClientPhoneSearch: () => ({
    status: 'idle',
    candidates: [],
    truncated: false,
    sameUnresolved: false,
    retry: jest.fn()
  })
}))
jest.mock('@presentation/context/AuthContext', () => ({
  useAuth: () => ({ user: { public_id: 'u-1', role: 'store_admin' } })
}))

const Agenda = () => {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        Abrir alta
      </button>
      {open && <NewAppointmentModal onClose={() => setOpen(false)} />}
    </>
  )
}

const abrir = () => {
  render(<Agenda />)
  const opener = screen.getByRole('button', { name: 'Abrir alta' })
  opener.focus()
  fireEvent.click(opener)
  return opener
}

describe('NewAppointmentModal como dialogo', () => {
  beforeEach(() => {
    mockPending = false
  })

  it('es un dialogo modal con nombre y arranca en el telefono, el primer campo', () => {
    abrir()

    const dialog = screen.getByRole('dialog', { name: 'Nuevo turno' })
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    const phone = screen.getByLabelText('Teléfono')
    expect(phone).toHaveFocus()
    expect(dialog.querySelector('form input, form select')).toBe(phone)
  })

  it('Escape cierra y el foco vuelve al boton que lo abrio', () => {
    const opener = abrir()

    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(opener).toHaveFocus()
  })

  it('Tab da la vuelta sin salir del dialogo', () => {
    abrir()
    const close = screen.getByRole('button', { name: 'Cerrar nuevo turno' })
    // Sin datos, "Crear Turno" esta deshabilitado: el ultimo es Cancelar.
    const last = screen.getByRole('button', { name: 'Cancelar' })

    last.focus()
    fireEvent.keyDown(last, { key: 'Tab' })
    expect(close).toHaveFocus()

    fireEvent.keyDown(close, { key: 'Tab', shiftKey: true })
    expect(last).toHaveFocus()
  })

  it('con el envio en curso no se cierra y el boton conserva su nombre', async () => {
    // Cerrar con el pedido en vuelo perdia el error y la clave de
    // idempotencia: repetir el alta podia crear dos turnos.
    mockPending = true
    abrir()

    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
    fireEvent.click(screen.getByRole('button', { name: 'Cancelar' }))

    await waitFor(() => expect(screen.getByRole('dialog')).toBeInTheDocument())
    expect(screen.getByRole('button', { name: 'Creando turno…' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Cancelar' })).toBeDisabled()
    expect(screen.getByLabelText('Teléfono').matches(':disabled')).toBe(true)
  })

  describe('con datos cargados pregunta antes de cerrar', () => {
    const escribir = () =>
      fireEvent.change(screen.getByLabelText('Teléfono'), { target: { value: '1155550001' } })
    const confirmacion = () => screen.queryByRole('alertdialog')
    const tecla = (key: string) =>
      fireEvent.keyDown(document.activeElement ?? document.body, { key })

    it.each([
      ['Escape', () => tecla('Escape')],
      ['la X', () => fireEvent.click(screen.getByRole('button', { name: 'Cerrar nuevo turno' }))],
      ['Cancelar', () => fireEvent.click(screen.getByRole('button', { name: 'Cancelar' }))],
      [
        'el fondo',
        () => {
          const fondo = screen.getByRole('dialog').previousElementSibling
          if (fondo) fireEvent.click(fondo)
        }
      ]
    ])('%s: seguir editando conserva los datos; descartar cierra', async (_como, cerrar) => {
      const opener = abrir()
      escribir()

      cerrar()
      expect(confirmacion()).toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: 'Seguir editando' }))
      expect(confirmacion()).not.toBeInTheDocument()
      expect(screen.getByLabelText<HTMLInputElement>('Teléfono').value).toBe('1155550001')

      cerrar()
      fireEvent.click(screen.getByRole('button', { name: 'Descartar' }))
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
      expect(opener).toHaveFocus()
    })

    it('Escape en la pregunta solo la cierra y Tab no sale de ella', async () => {
      abrir()
      const phone = screen.getByLabelText('Teléfono')
      escribir()
      tecla('Escape')
      expect(screen.getByRole('button', { name: 'Seguir editando' })).toHaveFocus()

      tecla('Tab')
      expect(screen.getByRole('button', { name: 'Descartar' })).toHaveFocus()
      await act(async () => {
        tecla('Escape')
        await Promise.resolve()
      })

      expect(confirmacion()).not.toBeInTheDocument()
      expect(screen.getByRole('dialog')).toBeInTheDocument()
      expect(phone).toHaveFocus()
    })

    it('volver al valor inicial o abrir un opcional vacio no es un cambio', () => {
      abrir()
      escribir()
      fireEvent.change(screen.getByLabelText('Teléfono'), { target: { value: '' } })
      fireEvent.click(screen.getByRole('button', { name: 'Agregar notas' }))

      tecla('Escape')

      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })

    it.each([
      ['sin respuesta', new NetworkError('x'), /pudo haberse creado igual/],
      ['409', new ConflictError('x', { statusCode: 409 }), /^¿Descartar los datos/]
    ])('despues de un error (%s) la pregunta dice lo que paso', async (_caso, error, texto) => {
      mockCrearTurno.mockRejectedValue(error)
      abrir()
      escribir()
      fireEvent.change(screen.getByLabelText('Nombre del cliente'), { target: { value: 'Ana' } })
      fireEvent.change(screen.getByLabelText('Servicio'), { target: { value: 'svc-1' } })
      fireEvent.change(screen.getByLabelText('Hora'), { target: { value: '10:00' } })
      fireEvent.click(screen.getByRole('button', { name: 'Crear Turno' }))
      await screen.findByRole('alert')
      expect(screen.getByLabelText<HTMLInputElement>('Hora').value).toBe('10:00')

      tecla('Escape')

      expect(screen.getByRole('alertdialog', { name: texto })).toBeInTheDocument()
    })
  })
})

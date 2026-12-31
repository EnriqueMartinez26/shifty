import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'

import type { ClientCandidate, ClientPhoneMatches } from '@application/services/UserService'

import { ConflictError, ForbiddenError, NetworkError } from '@shared/errors'

import { NewAppointmentModal } from './NewAppointmentModal'

const mockBuscar = jest.fn()
const mockCrearTurno = jest.fn()
let mockUser = { public_id: 'u-1', store_id: 's-1', role: 'store_admin' }

jest.mock('@application/services/UserService', () => ({
  userService: { findClientsByPhone: (...args: unknown[]) => mockBuscar(...args) as unknown }
}))
jest.mock('@presentation/hooks/useManagedServices', () => ({
  useManagedServices: () => ({ data: [{ id: 'svc-1', name: 'Corte', isActive: true }] })
}))
jest.mock('@presentation/hooks/useManagedStaff', () => ({
  useManagedStaff: () => ({ data: [] })
}))
jest.mock('@presentation/hooks/useCalendarAgenda', () => ({
  useCreateAppointment: () => ({ mutateAsync: mockCrearTurno, isPending: false }),
  useRefreshAgenda: () => jest.fn()
}))
jest.mock('@presentation/hooks/useAgendaAvailability', () => ({
  useAgendaAvailability: () => ({ data: [], isFetching: false, isError: false })
}))
jest.mock('@presentation/context/AuthContext', () => ({
  useAuth: () => ({ user: mockUser })
}))

const ana: ClientCandidate = {
  id: 'c-1',
  name: 'Ana Gómez',
  phone: '5491155550001',
  email: 'ana@example.com',
  isActive: true,
  match: 'likely',
  phoneDigits: '5491155550001'
}
const beto: ClientCandidate = {
  ...ana,
  id: 'c-2',
  name: 'Beto Ruiz',
  match: 'partial',
  email: 'beto@example.com'
}
const encontrados = (...candidates: ClientCandidate[]): ClientPhoneMatches => ({
  candidates,
  truncated: false,
  sameUnresolved: false
})
const sinResolver = (...candidates: ClientCandidate[]): ClientPhoneMatches => ({
  candidates,
  truncated: true,
  sameUnresolved: true
})

const abrir = (props: { isProfessional?: boolean } = {}) => {
  // El staleTime de la app (main.tsx): la busqueda no puede heredarlo.
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 30_000 } }
  })
  const pantalla = () => (
    <QueryClientProvider client={queryClient}>
      <NewAppointmentModal onClose={jest.fn()} {...props} />
    </QueryClientProvider>
  )
  const { rerender } = render(pantalla())
  return () => rerender(pantalla())
}
const telefono = () => screen.getByLabelText('Teléfono')
const nombre = () => screen.getByLabelText<HTMLInputElement>('Nombre del cliente')
const escribir = (value: string) => fireEvent.change(telefono(), { target: { value } })
// Un paso para la espera del tipeo y otro para que react-query avise.
const dejarDeTipear = async () => {
  await act(() => jest.advanceTimersByTimeAsync(400))
  await act(() => jest.advanceTimersByTimeAsync(10))
}

describe('NewAppointmentModal: cliente por telefono', () => {
  beforeEach(() => {
    jest.useFakeTimers()
    mockUser = { public_id: 'u-1', store_id: 's-1', role: 'store_admin' }
    mockBuscar.mockReset()
    mockCrearTurno.mockReset().mockResolvedValue('appt-1')
  })
  afterEach(() => jest.useRealTimers())

  it('una coincidencia no se elige sola; al elegirla viaja esa ficha', async () => {
    mockBuscar.mockResolvedValue(encontrados(ana))
    abrir()
    escribir('11 5555-0001')
    await dejarDeTipear()

    expect(nombre().value).toBe('')
    fireEvent.click(screen.getByRole('button', { name: /Ana Gómez/ }))

    expect(nombre().value).toBe('Ana Gómez')
    expect(nombre()).toHaveAttribute('readonly')
    expect(screen.getByRole('button', { name: 'Cambiar cliente' })).toHaveFocus()

    fireEvent.change(screen.getByLabelText('Servicio'), { target: { value: 'svc-1' } })
    fireEvent.change(screen.getByLabelText('Hora'), { target: { value: '10:00' } })
    fireEvent.click(screen.getByRole('button', { name: 'Crear Turno' }))
    // Sin email tipeado, el servidor usa el de la ficha.
    await waitFor(() =>
      expect(mockCrearTurno).toHaveBeenCalledWith(
        expect.objectContaining({
          client_id: 'c-1',
          client_phone: '5491155550001',
          client_name: 'Ana Gómez',
          client_email: undefined
        })
      )
    )
  })

  it('cambiar el telefono suelta la ficha elegida y su nombre', async () => {
    mockBuscar.mockResolvedValue(encontrados(ana, beto))
    abrir()
    escribir('1155550001')
    await dejarDeTipear()
    expect(screen.getByText(/Teléfono parecido/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Beto Ruiz/ }))

    escribir('1155550009')

    expect(screen.queryByText(/Cliente elegido/)).not.toBeInTheDocument()
    expect(nombre().value).toBe('')
    expect(nombre()).not.toHaveAttribute('readonly')
  })

  it('Cambiar suelta la ficha y devuelve el foco al telefono', async () => {
    mockBuscar.mockResolvedValue(encontrados(ana))
    abrir()
    escribir('1155550001')
    await dejarDeTipear()
    fireEvent.click(screen.getByRole('button', { name: /Ana Gómez/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Cambiar cliente' }))

    expect(telefono()).toHaveFocus()
    expect(nombre().value).toBe('')
  })

  it('una respuesta tardia de otro telefono no se muestra', async () => {
    let responderPrimera: (value: ClientPhoneMatches) => void = () => undefined
    mockBuscar
      .mockReturnValueOnce(new Promise((resolve) => (responderPrimera = resolve)))
      .mockResolvedValueOnce(encontrados(beto))
    abrir()
    escribir('1155550001')
    await dejarDeTipear()
    const primeraSenal = mockBuscar.mock.calls[0]?.[1] as AbortSignal
    escribir('1155550002')
    await dejarDeTipear()
    await act(async () => {
      responderPrimera(encontrados(ana))
      await jest.advanceTimersByTimeAsync(10)
    })

    expect(primeraSenal.aborted).toBe(true)
    expect(screen.getByRole('button', { name: /Beto Ruiz/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Ana Gómez/ })).not.toBeInTheDocument()
  })

  it('mientras se tipea otro telefono no quedan a la vista los clientes del anterior', async () => {
    mockBuscar.mockResolvedValue(encontrados(ana))
    abrir()
    escribir('1155550001')
    await dejarDeTipear()

    escribir('11555500012')

    expect(screen.queryByRole('button', { name: /Ana Gómez/ })).not.toBeInTheDocument()
    expect(screen.getByText('Buscando clientes…')).toBeInTheDocument()
  })

  it.each([
    ['sin coincidencias', () => Promise.resolve(encontrados()), /No encontramos clientes/, false],
    ['403', () => Promise.reject(new ForbiddenError('no')), /Tu usuario no puede buscar/, false],
    ['error de red', () => Promise.reject(new NetworkError('x')), /No pudimos buscar/, true]
  ])('%s: mensaje propio y se puede cargar a mano', async (_caso, responder, texto, reintenta) => {
    mockBuscar.mockImplementation(responder)
    abrir()
    escribir('1155550001')
    await dejarDeTipear()

    expect(screen.getByText(texto)).toBeInTheDocument()
    expect(Boolean(screen.queryByRole('button', { name: 'Reintentar búsqueda' }))).toBe(reintenta)
    fireEvent.change(nombre(), { target: { value: 'Carla' } })
    expect(nombre().value).toBe('Carla')
  })

  it.each(['receptionist', 'professional'])('%s no dispara la busqueda', async (role) => {
    mockUser = { public_id: 'u-2', store_id: 's-1', role }
    abrir({ isProfessional: role === 'professional' })
    escribir('1155550001')
    await dejarDeTipear()

    expect(mockBuscar).not.toHaveBeenCalled()
    expect(screen.queryByText(/buscamos si ya es cliente/)).not.toBeInTheDocument()
  })

  it('avisa si la ficha elegida esta inactiva', async () => {
    mockBuscar.mockResolvedValue(encontrados({ ...ana, isActive: false }))
    abrir()
    escribir('1155550001')
    await dejarDeTipear()
    fireEvent.click(screen.getByRole('button', { name: /Ana Gómez/ }))

    expect(screen.getByText('Este cliente está inactivo.')).toBeInTheDocument()
  })

  const completarTurno = () => {
    if (!nombre().readOnly) fireEvent.change(nombre(), { target: { value: 'Carla' } })
    fireEvent.change(screen.getByLabelText('Servicio'), { target: { value: 'svc-1' } })
    fireEvent.change(screen.getByLabelText('Fecha'), { target: { value: '2099-10-01' } })
    fireEvent.change(screen.getByLabelText('Hora'), { target: { value: '10:00' } })
  }
  const crear = () => screen.getByRole('button', { name: 'Crear Turno' })
  const abrirEmail = () => fireEvent.click(screen.getByRole('button', { name: 'Agregar email' }))
  const email = () => screen.getByLabelText<HTMLInputElement>('Email para avisos de este turno')

  describe('no se duplica a un cliente conocido (2026-12-27)', () => {
    it('no se crea mientras se busca el telefono, y si la busqueda falla si', async () => {
      let fallar: (reason: Error) => void = () => undefined
      mockBuscar.mockReturnValue(new Promise((_, reject) => (fallar = reject)))
      abrir()
      escribir('1155550001')
      await dejarDeTipear()
      completarTurno()
      expect(crear()).toBeDisabled()
      expect(screen.getByText(/terminar de buscar el teléfono/)).toBeInTheDocument()

      await act(async () => {
        fallar(new NetworkError('x'))
        await jest.advanceTimersByTimeAsync(10)
      })
      expect(crear()).not.toBeDisabled()
    })

    it('si puede ser el mismo telefono hay que elegir la ficha o decir que es otro', async () => {
      mockBuscar.mockResolvedValue(encontrados(ana))
      abrir()
      escribir('1155550001')
      await dejarDeTipear()
      completarTurno()
      expect(crear()).toBeDisabled()
      expect(screen.getByText(/Falta completar: elegir el cliente/)).toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: 'Es otro cliente' }))
      expect(nombre()).toHaveFocus()
      fireEvent.click(crear())
      await waitFor(() => expect(mockCrearTurno).toHaveBeenCalled())
      expect(mockCrearTurno.mock.calls[0]?.[0]).toMatchObject({
        client_name: 'Carla',
        client_phone: '1155550001',
        client_id: undefined
      })
    })

    it('decir que es otro vale solo para ese telefono', async () => {
      mockBuscar.mockResolvedValue(encontrados(ana))
      abrir()
      escribir('1155550001')
      await dejarDeTipear()
      fireEvent.click(screen.getByRole('button', { name: 'Es otro cliente' }))
      escribir('01155550001')
      await dejarDeTipear()
      completarTurno()

      expect(crear()).toBeDisabled()
    })

    it.each([
      ['con una ficha que puede ser', sinResolver(ana)],
      ['con telefonos parecidos', sinResolver({ ...beto, match: 'partial' })],
      ['sin ninguna a la vista', sinResolver()]
    ])('sin saber si hay una ficha con ese telefono no se crea: %s', async (_c, resultado) => {
      // 2026-12-30: con mas de 50 coincidencias la ficha exacta quedaba afuera
      // de la lista, se ofrecia "Es otro cliente" y el servidor la usaba igual.
      mockBuscar.mockResolvedValue(resultado)
      abrir()
      escribir('5550001')
      await dejarDeTipear()
      completarTurno()

      expect(screen.queryByRole('button', { name: 'Es otro cliente' })).not.toBeInTheDocument()
      expect(
        screen.getByText(/No podemos saber si ese teléfono ya es de un cliente/)
      ).toBeInTheDocument()
      expect(crear()).toBeDisabled()

      mockBuscar.mockResolvedValue(encontrados())
      escribir('11 5555-0001')
      await dejarDeTipear()
      expect(crear()).not.toBeDisabled()
    })

    it('haber dicho que es otro no alcanza si despues no se puede saber', async () => {
      mockBuscar.mockResolvedValueOnce(encontrados(ana))
      mockCrearTurno.mockRejectedValue(
        new ConflictError('x', { errorCode: 'CLIENT_PHONE_AMBIGUOUS', statusCode: 409 })
      )
      abrir()
      escribir('1155550001')
      await dejarDeTipear()
      fireEvent.click(screen.getByRole('button', { name: 'Es otro cliente' }))
      completarTurno()
      mockBuscar.mockResolvedValue(sinResolver(ana))
      fireEvent.click(crear())
      await dejarDeTipear()

      expect(crear()).toBeDisabled()
    })

    it('sin resolver se puede elegir una ficha de la lista', async () => {
      mockBuscar.mockResolvedValue(sinResolver(beto))
      abrir()
      escribir('5550001')
      await dejarDeTipear()
      completarTurno()
      fireEvent.click(screen.getByRole('button', { name: /Beto Ruiz/ }))

      expect(crear()).not.toBeDisabled()
    })

    it('con el mismo telefono no se ofrece "otro": el servidor usa esa ficha igual', async () => {
      mockBuscar.mockResolvedValue(encontrados({ ...ana, match: 'same' }))
      abrir()
      escribir('5491155550001')
      await dejarDeTipear()
      completarTurno()

      expect(screen.getByText(/ya es de un cliente. Elegilo para seguir/)).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Es otro cliente' })).not.toBeInTheDocument()
      expect(crear()).toBeDisabled()
    })

    it('con dos fichas del mismo telefono no se crea sin elegir, ni la de texto exacto', async () => {
      mockBuscar.mockResolvedValue(
        encontrados(
          { ...ana, match: 'same' },
          { ...beto, match: 'same', phone: '011 15 5555-0001' }
        )
      )
      abrir()
      escribir('5491155550001')
      await dejarDeTipear()
      expect(screen.getByText(/Hay más de un cliente con ese teléfono/)).toBeInTheDocument()
      expect(screen.getAllByText(/Mismo teléfono/)).toHaveLength(2)
      expect(crear()).toBeDisabled()
      expect(screen.queryByRole('button', { name: 'Es otro cliente' })).not.toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: /Beto Ruiz/ }))
      completarTurno()
      fireEvent.click(crear())
      await waitFor(() => expect(mockCrearTurno).toHaveBeenCalled())
      expect(mockCrearTurno.mock.calls[0]?.[0]).toMatchObject({ client_id: 'c-2' })
    })

    it('una ficha con un telefono que el alta no acepta se puede usar igual', async () => {
      mockBuscar.mockResolvedValue(
        encontrados({ ...ana, phone: '011.5555.0001', phoneDigits: '01155550001' })
      )
      abrir()
      escribir('01155550001')
      await dejarDeTipear()
      fireEvent.click(screen.getByRole('button', { name: /Ana Gómez/ }))
      completarTurno()

      fireEvent.click(crear())
      await waitFor(() => expect(mockCrearTurno).toHaveBeenCalled())
      expect(mockCrearTurno.mock.calls[0]?.[0]).toMatchObject({ client_phone: '01155550001' })
    })

    it('una ficha con un interno no se puede elegir, y dice donde corregirla', async () => {
      mockBuscar.mockResolvedValue(
        encontrados({ ...ana, match: 'partial', phone: '5555-0001 int 2', phoneDigits: null })
      )
      abrir()
      escribir('55550001')
      await dejarDeTipear()

      expect(screen.getByText('Ana Gómez')).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /Ana Gómez/ })).not.toBeInTheDocument()
      expect(screen.getByText(/corregí su teléfono en Usuarios/)).toBeInTheDocument()
    })
  })

  describe('las fichas cambiaron desde la busqueda (2026-12-29)', () => {
    const conflicto = (errorCode: string) =>
      new ConflictError('Las fichas cambiaron.', { errorCode, statusCode: 409 })

    it('CLIENT_PHONE_MISMATCH suelta la ficha y vuelve a buscar, sin perder el turno', async () => {
      mockBuscar.mockResolvedValue(encontrados({ ...ana, match: 'same' }))
      mockCrearTurno.mockRejectedValue(conflicto('CLIENT_PHONE_MISMATCH'))
      abrir()
      escribir('5491155550001')
      await dejarDeTipear()
      fireEvent.click(screen.getByRole('button', { name: /Ana Gómez/ }))
      completarTurno()
      mockBuscar.mockResolvedValue(encontrados({ ...beto, match: 'same' }))
      fireEvent.click(crear())
      await dejarDeTipear()

      expect(screen.getByRole('alert')).toHaveTextContent('Las fichas cambiaron.')
      expect(screen.queryByText(/Cliente elegido/)).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /Ana Gómez/ })).not.toBeInTheDocument()
      expect(screen.getByRole('button', { name: /Beto Ruiz/ })).toBeInTheDocument()
      expect(screen.getByLabelText<HTMLInputElement>('Hora').value).toBe('10:00')
      expect(mockCrearTurno).toHaveBeenCalledTimes(1)
    })

    it('CLIENT_PHONE_AMBIGUOUS vuelve a buscar y pide elegir', async () => {
      mockBuscar.mockResolvedValueOnce(encontrados())
      mockCrearTurno.mockRejectedValue(conflicto('CLIENT_PHONE_AMBIGUOUS'))
      abrir()
      escribir('5491155550001')
      await dejarDeTipear()
      completarTurno()
      mockBuscar.mockResolvedValue(
        encontrados({ ...ana, match: 'same' }, { ...beto, match: 'same' })
      )
      fireEvent.click(crear())
      await dejarDeTipear()

      expect(screen.getByText(/Hay más de un cliente con ese teléfono/)).toBeInTheDocument()
      expect(crear()).toBeDisabled()
    })

    it('quien no puede buscar no busca tampoco despues del conflicto', async () => {
      mockUser = { public_id: 'u-2', store_id: 's-1', role: 'receptionist' }
      mockCrearTurno.mockRejectedValue(conflicto('CLIENT_PHONE_AMBIGUOUS'))
      abrir()
      escribir('5491155550001')
      completarTurno()
      fireEvent.click(crear())
      await dejarDeTipear()

      expect(screen.getByRole('alert')).toBeInTheDocument()
      expect(mockBuscar).not.toHaveBeenCalled()
    })
  })

  it.each([
    ['otra tienda', { public_id: 'u-9', store_id: 's-2', role: 'store_admin' }],
    ['otro usuario de la tienda', { public_id: 'u-9', store_id: 's-1', role: 'store_admin' }]
  ])(
    '%s con el mismo telefono: solo ve lo suyo, responda cuando responda la otra',
    async (_c, b) => {
      let responderA: (value: ClientPhoneMatches) => void = () => undefined
      mockBuscar.mockReturnValueOnce(new Promise((resolve) => (responderA = resolve)))
      const actualizar = abrir()
      escribir('5491155550001')
      await dejarDeTipear()

      mockUser = b
      mockBuscar.mockResolvedValue(encontrados(beto))
      actualizar()
      await dejarDeTipear()
      await act(async () => {
        responderA(encontrados(ana))
        await jest.advanceTimersByTimeAsync(10)
      })
      expect(screen.getByRole('button', { name: /Beto Ruiz/ })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /Ana Gómez/ })).not.toBeInTheDocument()

      mockUser = { public_id: 'u-1', store_id: 's-1', role: 'receptionist' }
      actualizar()
      expect(screen.queryByRole('button', { name: /Beto Ruiz/ })).not.toBeInTheDocument()
    }
  )

  describe('a donde van los avisos', () => {
    it('una busqueda recortada no asegura que el cliente sea nuevo', async () => {
      mockBuscar.mockResolvedValue({ ...encontrados(), truncated: true })
      abrir()
      escribir('1155550001')
      await dejarDeTipear()

      expect(screen.getByText(/Hay demasiadas coincidencias/)).toBeInTheDocument()
      expect(screen.getByText(/Si ya es cliente, los avisos van/)).toBeInTheDocument()
      expect(screen.queryByText(/Sin email, el cliente no recibe/)).not.toBeInTheDocument()
    })

    it('manda el email tipeado, y borrarlo vuelve al de la ficha', async () => {
      mockBuscar.mockResolvedValue(encontrados(ana))
      abrir()
      escribir('1155550001')
      await dejarDeTipear()
      fireEvent.click(screen.getByRole('button', { name: /Ana Gómez/ }))
      expect(screen.getByText(/van a ana@example.com/)).toBeInTheDocument()

      abrirEmail()
      fireEvent.change(email(), { target: { value: 'otra@example.com' } })
      expect(screen.getByText(/van a otra@example.com/)).toBeInTheDocument()
      expect(screen.queryByText(/van a ana@example.com/)).not.toBeInTheDocument()

      fireEvent.change(email(), { target: { value: '' } })
      expect(screen.getByText(/van a ana@example.com/)).toBeInTheDocument()
    })

    it('un email tipeado antes de elegir la ficha no viaja con ella', async () => {
      mockBuscar.mockResolvedValue(encontrados(ana))
      abrir()
      abrirEmail()
      fireEvent.change(email(), { target: { value: 'otra@example.com' } })
      escribir('1155550001')
      await dejarDeTipear()
      fireEvent.click(screen.getByRole('button', { name: /Ana Gómez/ }))

      expect(email().value).toBe('')
      expect(screen.getByText(/van a ana@example.com/)).toBeInTheDocument()
    })

    it('una ficha con nombre mas largo que el tope del alta se puede usar igual', async () => {
      mockBuscar.mockResolvedValue(
        encontrados({ ...ana, name: `${'A'.repeat(70)} ${'B'.repeat(70)}` })
      )
      abrir()
      escribir('1155550001')
      await dejarDeTipear()
      fireEvent.click(screen.getByRole('button', { name: /AAAA/ }))
      completarTurno()
      fireEvent.click(screen.getByRole('button', { name: 'Crear Turno' }))

      await waitFor(() => expect(mockCrearTurno).toHaveBeenCalled())
      const [enviado] = mockCrearTurno.mock.calls[0] as [{ client_name: string; client_id: string }]
      expect(enviado.client_id).toBe('c-1')
      expect(enviado.client_name).toHaveLength(100)
    })

    it('un nombre tipeado viaja entero: si es muy largo lo rechaza el servidor', async () => {
      mockBuscar.mockResolvedValue(encontrados())
      abrir()
      escribir('1155550001')
      await dejarDeTipear()
      completarTurno()
      fireEvent.change(nombre(), { target: { value: 'C'.repeat(120) } })
      fireEvent.click(crear())

      await waitFor(() => expect(mockCrearTurno).toHaveBeenCalled())
      const [enviado] = mockCrearTurno.mock.calls[0] as [{ client_name: string }]
      expect(enviado.client_name).toHaveLength(120)
    })

    it('el email cargado para una ficha no pasa al turno de otra', async () => {
      mockBuscar.mockResolvedValue(encontrados(ana, beto))
      abrir()
      escribir('1155550001')
      await dejarDeTipear()
      fireEvent.click(screen.getByRole('button', { name: /Ana Gómez/ }))
      abrirEmail()
      fireEvent.change(email(), { target: { value: 'ana.trabajo@example.com' } })

      fireEvent.click(screen.getByRole('button', { name: 'Cambiar cliente' }))
      await dejarDeTipear()
      expect(email().value).toBe('')
      fireEvent.click(screen.getByRole('button', { name: /Beto Ruiz/ }))
      expect(screen.getByText(/van a beto@example.com/)).toBeInTheDocument()
    })
  })
})

import { mdiStore } from '@mdi/js'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'

import LoginPage from './Login'
import { cssValue } from '../../test/cssValue'
import { colors2000s } from '../../theme/colors'
import { arrivedFromLogin } from '../lib/returnPath'

/**
 * 2026-09-28 (FF-36, D-20260928-06). Sintoma: al vencer la sesion el login
 * mandaba siempre a la ruta por defecto del rol y se perdia donde estaba.
 */

const mockMutateAsync = jest.fn()

jest.mock('../hooks/useLogin', () => ({
  useLogin: () => ({ mutateAsync: mockMutateAsync, isPending: false })
}))

/** Sonda de ubicación: el destino se lee completo (ruta, query y hash). */
const Ubicacion = () => {
  const { pathname, search, hash, state } = useLocation()
  return (
    <p
      data-testid="ubicacion"
      data-despues-del-login={String(arrivedFromLogin(state, 'usr-a'))}
      data-marca-ajena={String(arrivedFromLogin(state, 'usr-b'))}
    >
      {`${pathname}${search}${hash}`}
    </p>
  )
}

type Usuario = { role: string; is_global_admin?: boolean }

const STORE_ADMIN: Usuario = { role: 'store_admin' }

/** `from` ausente es entrar al login sin destino (sin `state`). */
const entrarDesde = (from: string | undefined, usuario: Usuario = STORE_ADMIN) => {
  mockMutateAsync.mockResolvedValue({
    access_token: 't',
    user: { email: 'a@x.com', store_id: 's1', public_id: 'usr-a', ...usuario }
  })
  render(
    <MemoryRouter
      initialEntries={[from === undefined ? '/login' : { pathname: '/login', state: { from } }]}
    >
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          path="/dashboard"
          element={
            <>
              <p>inicio</p>
              <Ubicacion />
            </>
          }
        />
        <Route
          path="/dashboard/calendar"
          element={
            <>
              <p>agenda</p>
              <Ubicacion />
            </>
          }
        />
        <Route path="*" element={<Ubicacion />} />
      </Routes>
    </MemoryRouter>
  )
  fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'a@x.com' } })
  fireEvent.change(screen.getByLabelText('Contraseña'), { target: { value: 'clave' } })
  fireEvent.click(screen.getByRole('button', { name: /Entrar al Panel/ }))
}

describe('LoginPage shell', () => {
  /** F11b-14: fija el markup de `AuthShell` tal como lo renderiza esta pagina. */
  it('renders the branding, card, forgot-password link and footer', () => {
    render(
      <MemoryRouter>
        <LoginPage />
      </MemoryRouter>
    )

    const heading = screen.getByRole('heading', { level: 1, name: 'Shifty' })
    expect(heading.className).toBe('text-3xl font-bold tracking-tight mb-1')
    expect(heading.style.color).toBe(cssValue('color', colors2000s.orange.accent))

    const subtitle = screen.getByText('Gestiona tus turnos, clientes y equipo')
    expect(subtitle.tagName).toBe('P')
    expect(subtitle.className).toBe('text-sm font-medium')
    expect(subtitle.style.color).toBe(cssValue('color', colors2000s.text.secondary))

    // 2026-10-01: Login unified with the recovery pages by owner decision; it
    // gained `text-center` on the header and `px-4` on the outer div (below).
    const header = heading.parentElement as HTMLElement
    expect(header.className).toBe('flex flex-col items-center mb-8 text-center')

    const iconBox = header.firstElementChild as HTMLElement
    expect(iconBox.className).toBe(
      'w-16 h-16 rounded-2xl flex items-center justify-center mb-4 rotate-3 relative overflow-hidden'
    )
    expect(iconBox.style.border).toBe(cssValue('border', `1px solid ${colors2000s.orange.accent}`))
    expect((iconBox.firstElementChild as HTMLElement).className).toBe(
      'absolute top-0 left-0 right-0 h-1/2 bg-white/20 pointer-events-none'
    )
    const icon = iconBox.querySelector('svg') as SVGElement
    expect(icon).toHaveAttribute('aria-hidden', 'true')
    expect(icon).toHaveAttribute('width', '30')
    expect(icon.querySelector('path')).toHaveAttribute('d', mdiStore)

    const column = header.parentElement as HTMLElement
    expect(column.className).toBe('w-full max-w-md p-8 relative z-10')
    expect((column.parentElement as HTMLElement).className).toBe(
      'min-h-screen w-full flex items-center justify-center relative overflow-hidden px-4'
    )

    const form = screen.getByLabelText('Email').closest('form') as HTMLFormElement
    const card = form.parentElement as HTMLElement
    expect(card.className).toBe('p-8 rounded-3xl')
    expect(card.style.border).toBe(cssValue('border', `1px solid ${colors2000s.border.default}`))
    expect(card.lastElementChild).toBe(form)

    const forgot = screen.getByRole('link', { name: '¿Olvidaste tu contraseña?' })
    expect(forgot).toHaveAttribute('href', '/forgot-password')
    expect(forgot).toHaveClass('min-h-11')
    expect(forgot.style.color).toBe(cssValue('color', colors2000s.orange.accent))
    expect(screen.getByRole('link', { name: /términos y condiciones/i })).toHaveClass('min-h-11')
    expect(screen.queryByRole('link', { name: 'Volver a iniciar sesión' })).not.toBeInTheDocument()

    const copyright = screen.getByText('Copyright 2026 Shifty SaaS. Todos los derechos reservados.')
    expect(copyright.className).toBe('mt-8 text-center text-xs')
    expect(copyright.style.color).toBe(cssValue('color', colors2000s.text.secondary))
    // Debajo del copyright cierran la columna los enlaces legales.
    expect(column.lastElementChild).toBe(copyright.nextElementSibling)
    expect(column.lastElementChild?.textContent).toBe('Términos y condiciones·Privacidad')
  })
})

describe('LoginPage', () => {
  it('vuelve a la ruta interna donde estaba', async () => {
    entrarDesde('/dashboard/calendar')

    expect(await screen.findByText('agenda')).toBeInTheDocument()
  })

  // 2026-12-21: el destino de respaldo de un rol de tienda pasa del Dashboard
  // a la Agenda (antes esperaba 'inicio').
  it('ignora un destino externo y va a la entrada del rol', async () => {
    entrarDesde('//evil.com/dashboard')

    expect(await screen.findByText('agenda')).toBeInTheDocument()
    expect(screen.getByTestId('ubicacion')).toHaveTextContent(/^\/dashboard\/calendar$/)
  })
})

/**
 * 2026-12-21. Entrar sin destino explícito abre la Agenda para los roles de
 * tienda; la superadministración global sigue en /control-global y el
 * cliente, sin Agenda, en /dashboard. Un destino explícito y seguro se
 * respeta completo; uno inválido cae en la entrada del rol.
 */
describe('LoginPage: destino después de autenticar', () => {
  const destino = async () => (await screen.findByTestId('ubicacion')).textContent

  it.each([
    ['store_admin', { role: 'store_admin' }],
    ['admin heredado', { role: 'admin' }],
    ['professional', { role: 'professional' }],
    ['staff heredado', { role: 'staff' }],
    ['receptionist', { role: 'receptionist' }]
  ])('sin destino, %s abre la Agenda', async (_nombre, usuario) => {
    entrarDesde(undefined, usuario)

    expect(await destino()).toBe('/dashboard/calendar')
  })

  it.each([
    ['super_admin', { role: 'super_admin', is_global_admin: true }],
    ['admin con llave global', { role: 'admin', is_global_admin: true }]
  ])('sin destino, %s va a /control-global', async (_nombre, usuario) => {
    entrarDesde(undefined, usuario)

    expect(await destino()).toBe('/control-global')
  })

  it('sin destino, el cliente (sin Agenda) va a /dashboard', async () => {
    entrarDesde(undefined, { role: 'client' })

    expect(await destino()).toBe('/dashboard')
  })

  it('con la raíz como destino abre la Agenda, sin volver a /', async () => {
    entrarDesde('/')

    expect(await destino()).toBe('/dashboard/calendar')
  })

  it('con /dashboard explícito abre el Dashboard, no la Agenda', async () => {
    entrarDesde('/dashboard')

    expect(await screen.findByText('inicio')).toBeInTheDocument()
    expect(screen.getByTestId('ubicacion')).toHaveTextContent(/^\/dashboard$/)
    expect(screen.queryByText('agenda')).not.toBeInTheDocument()
  })

  it('una ruta hermana permitida vuelve con query y hash intactos', async () => {
    entrarDesde('/dashboard/reports?rango=semana#top')

    expect(await destino()).toBe('/dashboard/reports?rango=semana#top')
  })

  it.each([
    ['de otro rol', '/control-global'],
    ['externa', '//evil.com/dashboard'],
    ['disfrazada con ..', '/dashboard/../control-global'],
    ['absoluta', 'https://evil.com/dashboard']
  ])('una ruta %s cae en la Agenda', async (_tipo, from) => {
    entrarDesde(from)

    expect(await destino()).toBe('/dashboard/calendar')
  })

  it('la superadministración global no vuelve a una ruta de tienda', async () => {
    entrarDesde('/dashboard/calendar', { role: 'super_admin', is_global_admin: true })

    expect(await destino()).toBe('/control-global')
  })
  // 2026-12-22 (revision de #381): la guarda solo manda a la entrada del rol
  // una ruta de otro rol si la abrio el login; por eso la navegacion del login
  // va marcada, con retorno valido o sin el.
  it.each([
    ['con retorno', '/dashboard/settings'],
    ['sin retorno', undefined]
  ])('la navegación %s lleva la marca del login', async (_caso, from) => {
    entrarDesde(from, { role: 'receptionist' })

    await destino()
    expect(screen.getByTestId('ubicacion')).toHaveAttribute('data-despues-del-login', 'true')
  })

  it('la marca es de quien inició sesión y no vale para otra persona', async () => {
    entrarDesde('/dashboard/settings', { role: 'receptionist' })

    await destino()
    const ubicacion = screen.getByTestId('ubicacion')
    expect(ubicacion).toHaveAttribute('data-despues-del-login', 'true')
    expect(ubicacion).toHaveAttribute('data-marca-ajena', 'false')
  })
})

/**
 * 2026-10-01, D-20261001-01: el login NO cambia de contrato (1 a 128
 * caracteres, sin regla de composición) y una clave viaja exactamente como se
 * tipeó. Un maxLength de 64 dejaría afuera a quien ya tiene una clave de 65 a
 * 128 caracteres.
 */
describe('LoginPage: atributos y clave sin recortar', () => {
  // El destino lo fijan los casos de arriba; aca solo importa que el login
  // salio (cualquier ruta cae en la sonda).
  const renderLogin = () =>
    render(
      <MemoryRouter initialEntries={['/login']}>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="*" element={<Ubicacion />} />
        </Routes>
      </MemoryRouter>
    )

  it('el email es username y la clave current-password con tope de 128, sin mínimo', () => {
    renderLogin()

    expect(screen.getByLabelText('Email')).toHaveAttribute('autocomplete', 'username')
    const password = screen.getByLabelText('Contraseña')
    expect(password).toHaveAttribute('type', 'password')
    expect(password).toHaveAttribute('autocomplete', 'current-password')
    expect(password).toHaveAttribute('maxlength', '256')
    expect(password).not.toHaveAttribute('minlength')
  })

  it('permite mostrar u ocultar la contraseña desde un control accesible', () => {
    renderLogin()

    const password = screen.getByLabelText('Contraseña')
    const toggle = screen.getByRole('button', { name: 'Mostrar contraseña' })

    expect(toggle).toHaveAttribute('type', 'button')
    expect(toggle).toHaveAttribute('aria-controls', 'login-password')
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(toggle)

    expect(password).toHaveAttribute('type', 'text')
    expect(screen.getByRole('button', { name: 'Ocultar contraseña' })).toHaveAttribute(
      'aria-pressed',
      'true'
    )
    fireEvent.click(screen.getByRole('button', { name: 'Ocultar contraseña' }))
    expect(password).toHaveAttribute('type', 'password')
  })

  it('rechaza 129 code points sin enviar el login', () => {
    mockMutateAsync.mockClear()
    renderLogin()
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'a@x.com' } })
    fireEvent.change(screen.getByLabelText('Contraseña'), { target: { value: '😀'.repeat(129) } })
    fireEvent.submit(screen.getByLabelText('Contraseña').closest('form')!)
    expect(mockMutateAsync).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent('más de 128 caracteres')
  })

  it('manda 128 code points astrales completos (256 unidades UTF-16)', async () => {
    mockMutateAsync.mockClear()
    mockMutateAsync.mockResolvedValue({ user: { role: 'store_admin', public_id: 'usr-a' } })
    renderLogin()
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'a@x.com' } })
    const password = '😀'.repeat(128)
    fireEvent.change(screen.getByLabelText('Contraseña'), { target: { value: password } })
    fireEvent.submit(screen.getByLabelText('Contraseña').closest('form')!)
    expect(await screen.findByTestId('ubicacion')).toBeInTheDocument()
    expect(mockMutateAsync).toHaveBeenCalledWith({ email: 'a@x.com', password })
  })

  it('manda la clave tal cual: con espacios en los extremos y sin recortar', async () => {
    mockMutateAsync.mockClear()
    mockMutateAsync.mockResolvedValue({
      access_token: 't',
      user: { email: 'a@x.com', role: 'store_admin', store_id: 's1', public_id: 'usr-a' }
    })
    renderLogin()

    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'a@x.com' } })
    fireEvent.change(screen.getByLabelText('Contraseña'), { target: { value: ' abc ' } })
    fireEvent.click(screen.getByRole('button', { name: /Entrar al Panel/ }))

    expect(await screen.findByTestId('ubicacion')).toBeInTheDocument()
    expect(mockMutateAsync).toHaveBeenCalledTimes(1)
    expect(mockMutateAsync).toHaveBeenCalledWith({ email: 'a@x.com', password: ' abc ' })
  })
})

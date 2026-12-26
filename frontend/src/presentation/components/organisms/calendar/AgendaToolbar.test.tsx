import { fireEvent, render, screen } from '@testing-library/react'

import { AgendaToolbar } from './AgendaToolbar'
import { buttonStyles2000s, orangeCtaGradient } from '../../../../theme/colors'

type View = 'daily' | 'day' | 'week' | 'month' | 'list'

const renderToolbar = (
  options: {
    mobile?: boolean
    view?: View
    mobileSingleDay?: boolean
  } = {}
) => {
  const handlers = {
    onPrev: jest.fn(),
    onNext: jest.fn(),
    onToday: jest.fn(),
    onTomorrow: jest.fn(),
    onDateChange: jest.fn(),
    onViewChange: jest.fn(),
    onNewAppointment: jest.fn(),
    onToggleMobileRange: jest.fn()
  }
  render(
    <AgendaToolbar
      view={options.view ?? 'week'}
      selectedDate={new Date(2026, 8, 15, 12)}
      todayKey="2026-09-15"
      mobileList={options.mobile ?? false}
      mobileSingleDay={options.mobileSingleDay ?? false}
      {...handlers}
    />
  )
  return handlers
}

describe('AgendaToolbar', () => {
  it('muestra la vista activa y la fecha elegida en escritorio', () => {
    renderToolbar()
    expect(screen.getByRole('heading', { name: 'Agenda' })).toBeInTheDocument()
    expect(screen.getByText('martes 15 de septiembre de 2026')).toBeInTheDocument()
    expect(screen.getAllByText('Semana')).toHaveLength(2)
  })

  it('nombra las flechas y notifica navegación, vista y turno nuevo', () => {
    const handlers = renderToolbar()
    fireEvent.click(screen.getByRole('button', { name: 'Anterior' }))
    fireEvent.click(screen.getByRole('button', { name: 'Siguiente' }))
    fireEvent.click(screen.getByRole('button', { name: 'Mes' }))
    fireEvent.click(screen.getByRole('button', { name: 'Hoy' }))
    fireEvent.click(screen.getByRole('button', { name: 'Mañana' }))
    fireEvent.change(screen.getByLabelText('Otra fecha'), { target: { value: '2026-10-02' } })
    fireEvent.click(screen.getByRole('button', { name: /Nuevo turno/ }))

    expect(handlers.onPrev).toHaveBeenCalledTimes(1)
    expect(handlers.onNext).toHaveBeenCalledTimes(1)
    expect(handlers.onToday).toHaveBeenCalledTimes(1)
    expect(handlers.onTomorrow).toHaveBeenCalledTimes(1)
    expect(handlers.onDateChange).toHaveBeenCalledWith('2026-10-02')
    expect(handlers.onViewChange).toHaveBeenCalledWith('month')
    expect(handlers.onNewAppointment).toHaveBeenCalledTimes(1)
  })

  it('mantiene los controles de escritorio en objetivos táctiles de al menos 44 px', () => {
    renderToolbar()

    expect(screen.getByRole('button', { name: 'Anterior' })).toHaveClass('min-w-12', 'min-h-12')
    expect(screen.getByRole('button', { name: 'Siguiente' })).toHaveClass('min-w-12', 'min-h-12')
    for (const label of ['Agenda del día', 'Día', 'Semana', 'Mes', 'Lista']) {
      expect(screen.getByRole('button', { name: label })).toHaveClass('min-h-12')
    }
    expect(screen.getByRole('button', { name: /Nuevo turno/ })).toHaveClass('min-h-12')
  })

  it('ofrece accesos móviles y el selector conserva las cuatro vistas', () => {
    const handlers = renderToolbar({ mobile: true, view: 'list' })
    const listShortcut = screen.getByRole('button', { name: 'Lista' })
    const dayShortcut = screen.getByRole('button', { name: 'Agenda del día' })
    expect(listShortcut).toHaveAttribute('aria-pressed', 'true')
    expect(dayShortcut).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(listShortcut)
    fireEvent.click(dayShortcut)

    const select = screen.getByRole('combobox', { name: 'Vista de agenda' })
    expect(Array.from((select as HTMLSelectElement).options).map((option) => option.value)).toEqual(
      ['daily', 'day', 'week', 'month', 'list']
    )
    for (const view of ['daily', 'day', 'week', 'month', 'list'] as const) {
      fireEvent.change(select, { target: { value: view } })
      expect(handlers.onViewChange).toHaveBeenLastCalledWith(view)
    }
    expect(handlers.onViewChange).toHaveBeenNthCalledWith(1, 'list')
    expect(handlers.onViewChange).toHaveBeenNthCalledWith(2, 'daily')
    expect(screen.getByRole('status')).toHaveTextContent('Lista en móvil · 14 días')
    expect(screen.queryByRole('group', { name: 'Vista de agenda' })).not.toBeInTheDocument()
  })

  it('mantiene el selector móvil y el cambio del rango de lista', () => {
    const handlers = renderToolbar({ mobile: true, view: 'list', mobileSingleDay: true })
    expect(screen.getByRole('status')).toHaveTextContent('Lista en móvil · 1 día')
    fireEvent.click(screen.getByRole('button', { name: 'Ver 14 días' }))
    expect(handlers.onToggleMobileRange).toHaveBeenCalledTimes(1)
  })

  it('impide crear turnos cuando la tienda está suspendida', () => {
    const onNewAppointment = jest.fn()
    render(
      <AgendaToolbar
        view="list"
        selectedDate={new Date(2026, 8, 15, 12)}
        onPrev={jest.fn()}
        onNext={jest.fn()}
        onViewChange={jest.fn()}
        onNewAppointment={onNewAppointment}
        readOnlyReason="Tienda suspendida"
      />
    )
    const button = screen.getByRole('button', { name: /Nuevo turno/ })
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('title', 'Tienda suspendida')
    fireEvent.click(button)
    expect(onNewAppointment).not.toHaveBeenCalled()
  })
})

// 2026-12-26: la Agenda pintaba sus botones con un naranja propio (#BC4B09 a
// #A53C06, #386) y dejaba de parecerse al resto del panel. Usa el estilo
// canonico; el contraste del par aprobado lo mide colors.contrast.test.ts.
describe('AgendaToolbar: controles naranjas canonicos', () => {
  // El navegador normaliza los valores: se compara contra un boton pintado con
  // el estilo canonico, no contra el texto del token.
  const canonical = document.createElement('button')
  Object.assign(canonical.style, buttonStyles2000s.selected)

  const expectCanonicalSelection = (button: HTMLElement) => {
    expect(button.style.background).toBe(orangeCtaGradient)
    expect(button.style.border).toBe(canonical.style.border)
    expect(button.style.color).toBe(canonical.style.color)
    expect(button.style.boxShadow).toBe(canonical.style.boxShadow)
  }

  it.each([
    ['escritorio', false, ['Hoy', 'Agenda del día', 'Nuevo turno']],
    ['movil', true, ['Hoy', 'Agenda del día', 'Nuevo turno']]
  ] as const)('usa buttonStyles2000s.selected en %s', (_name, mobile, names) => {
    renderToolbar({ view: 'daily', mobile })
    for (const name of names) expectCanonicalSelection(screen.getByRole('button', { name }))
  })

  it('usa el mismo estilo en la vista Lista de telefono', () => {
    renderToolbar({ view: 'list', mobile: true })
    expectCanonicalSelection(screen.getByRole('button', { name: 'Lista' }))
  })
})

describe('AgendaToolbar: Mañana elegido', () => {
  it('marca Mañana como presionado, con el mismo naranja que Hoy', () => {
    render(
      <AgendaToolbar
        view="daily"
        selectedDate={new Date(2026, 8, 16, 12)}
        todayKey="2026-09-15"
        onPrev={jest.fn()}
        onNext={jest.fn()}
        onViewChange={jest.fn()}
        onNewAppointment={jest.fn()}
      />
    )

    const tomorrow = screen.getByRole('button', { name: 'Mañana' })
    expect(tomorrow).toHaveAttribute('aria-pressed', 'true')
    expect(tomorrow.style.background).toBe(orangeCtaGradient)
    expect(screen.getByRole('button', { name: 'Hoy' })).toHaveAttribute('aria-pressed', 'false')
  })
})

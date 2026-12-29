import { fireEvent, render, screen } from '@testing-library/react'

import { AgendaToolbar } from './AgendaToolbar'
import { buttonStyles2000s, colors2000s, orangeCtaGradient } from '../../../../theme/colors'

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
    expect(screen.getAllByText('Semana')).toHaveLength(1)
  })

  it('mantiene Agenda y Nuevo turno en la misma fila móvil sin subtítulo redundante', () => {
    renderToolbar({ mobile: true })
    const headerRow = screen.getByTestId('agenda-header-row')
    const agendaHeading = screen.getByRole('heading', { name: 'Agenda' })
    const createButton = screen.getByRole('button', { name: /Nuevo turno/ })

    expect(headerRow).toHaveClass('flex', 'items-center', 'justify-between')
    expect(headerRow.contains(agendaHeading)).toBe(true)
    expect(headerRow.contains(createButton)).toBe(true)
    expect(screen.getByText('Mar. 15/09/26')).toBeInTheDocument()
    expect(screen.queryByText(/Agenda diaria, día, semana, mes y lista/)).not.toBeInTheDocument()
  })

  it('integra fecha y selector accesible en una sola fila compacta de navegación móvil', () => {
    const handlers = renderToolbar({ mobile: true, view: 'daily' })
    const dateNavigation = screen.getByRole('group', { name: 'Navegación de fecha' })
    const datePicker = screen.getByLabelText(/Otra fecha/)
    expect(datePicker).toHaveAttribute('aria-label', 'Otra fecha: martes 15 de septiembre de 2026')

    expect(screen.getByText('Mar. 15/09/26')).toBeInTheDocument()
    expect(dateNavigation.contains(screen.getByRole('button', { name: 'Anterior' }))).toBe(true)
    expect(dateNavigation.contains(datePicker)).toBe(true)
    expect(dateNavigation.contains(screen.getByRole('button', { name: 'Siguiente' }))).toBe(true)
    expect(screen.queryByRole('button', { name: 'Mañana' })).not.toBeInTheDocument()
    const today = screen.getByRole('button', { name: 'Hoy' })
    expect(today).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(today)
    expect(handlers.onToday).toHaveBeenCalledTimes(1)
    expect(screen.getByText('Mar. 15/09/26')).not.toHaveClass('truncate')

    fireEvent.change(datePicker, { target: { value: '2026-09-20' } })
    expect(handlers.onDateChange).toHaveBeenCalledWith('2026-09-20')
  })

  it('abre el selector nativo desde el control de fecha visible en el layout móvil', () => {
    renderToolbar({ mobile: true })
    const datePicker = screen.getByLabelText(/Otra fecha/)
    const showPicker = jest.fn()
    Object.defineProperty(datePicker, 'showPicker', { configurable: true, value: showPicker })

    fireEvent.click(screen.getByRole('button', { name: /Elegir fecha/ }))

    expect(showPicker).toHaveBeenCalledTimes(1)
  })

  it('expone un input nativo visible y enfocado si el navegador no ofrece showPicker', () => {
    renderToolbar({ mobile: true })
    const datePicker = screen.getByLabelText(/Otra fecha/)

    fireEvent.click(screen.getByRole('button', { name: /Elegir fecha/ }))

    expect(datePicker).not.toHaveClass('sr-only')
    expect(datePicker).toHaveFocus()
  })

  it('shows an unambiguous compact date and retains Today away from today', () => {
    render(
      <AgendaToolbar
        view="daily"
        selectedDate={new Date(2027, 4, 28, 12)}
        todayKey="2027-05-27"
        mobileList
        onPrev={jest.fn()}
        onNext={jest.fn()}
        onViewChange={jest.fn()}
        onNewAppointment={jest.fn()}
      />
    )
    expect(screen.getByText('Vie. 28/05/27')).not.toHaveClass('truncate')
    expect(screen.getByLabelText('Otra fecha: viernes 28 de mayo de 2027')).toHaveAttribute(
      'type',
      'date'
    )
    expect(screen.getByRole('button', { name: 'Hoy' })).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByTestId('agenda-header-row').querySelector('.lucide-calendar')).toBeNull()
    for (const name of ['Anterior', 'Siguiente', 'Hoy', 'Día', 'Semana', 'Mes', 'Nuevo turno']) {
      expect(screen.getByRole('button', { name }).style.minHeight).toBe('48px')
    }
  })

  it('nombra las flechas y notifica navegación, vista y turno nuevo', () => {
    const handlers = renderToolbar()
    fireEvent.click(screen.getByRole('button', { name: 'Anterior' }))
    fireEvent.click(screen.getByRole('button', { name: 'Siguiente' }))
    fireEvent.click(screen.getByRole('button', { name: 'Mes' }))
    fireEvent.click(screen.getByRole('button', { name: 'Hoy' }))
    fireEvent.click(screen.getByRole('button', { name: 'Mañana' }))
    fireEvent.change(screen.getByLabelText(/Otra fecha/), { target: { value: '2026-10-02' } })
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

  it('usa Día, Semana y Mes como vistas principales y conserva grilla/Lista en otras vistas', () => {
    const handlers = renderToolbar({ mobile: true, view: 'daily' })
    const dailyView = screen.getByRole('button', { name: 'Día' })
    expect(dailyView).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Semana' })).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByRole('button', { name: 'Mes' })).toHaveAttribute('aria-pressed', 'false')
    expect(screen.queryByRole('button', { name: 'Agenda del día' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Lista' })).not.toBeInTheDocument()

    fireEvent.click(dailyView)
    fireEvent.click(screen.getByRole('button', { name: 'Semana' }))
    fireEvent.click(screen.getByRole('button', { name: 'Mes' }))

    const select = screen.getByRole('combobox', { name: 'Otras vistas' })
    expect(screen.getByRole('group', { name: 'Vista de agenda' }).contains(select)).toBe(true)
    expect(select).toHaveTextContent('Más')
    expect(Array.from((select as HTMLSelectElement).options).map((option) => option.value)).toEqual(
      ['', 'day', 'list']
    )
    fireEvent.change(select, { target: { value: 'day' } })
    expect(handlers.onViewChange).toHaveBeenLastCalledWith('day')
    fireEvent.change(select, { target: { value: 'list' } })
    expect(handlers.onViewChange).toHaveBeenLastCalledWith('list')
    expect(handlers.onViewChange).toHaveBeenNthCalledWith(1, 'daily')
    expect(handlers.onViewChange).toHaveBeenNthCalledWith(2, 'week')
    expect(handlers.onViewChange).toHaveBeenNthCalledWith(3, 'month')
    expect(screen.getByRole('group', { name: 'Vista de agenda' })).toBeInTheDocument()
  })

  it('mantiene el selector móvil y el cambio del rango de lista', () => {
    const handlers = renderToolbar({ mobile: true, view: 'list', mobileSingleDay: true })
    const viewSelect = screen.getByRole('combobox', { name: 'Otras vistas' }) as HTMLSelectElement
    expect(viewSelect.value).toBe('list')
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
    ['movil', true, ['Día', 'Nuevo turno']]
  ] as const)('usa buttonStyles2000s.selected en %s', (_name, mobile, names) => {
    renderToolbar({ view: 'daily', mobile })
    for (const name of names) expectCanonicalSelection(screen.getByRole('button', { name }))
  })

  it('usa el estilo canónico al elegir Lista en el selector móvil secundario', () => {
    renderToolbar({ view: 'list', mobile: true })
    expectCanonicalSelection(screen.getByRole('combobox', { name: 'Otras vistas' }))
  })

  it('mantiene el borde neutro de los controles vecinos en reposo para la fecha móvil', () => {
    renderToolbar({ view: 'daily', mobile: true })
    const input = screen.getByLabelText('Otra fecha: martes 15 de septiembre de 2026')
    const date = input.closest('[data-testid="agenda-mobile-date-control"]')
    expect(date).not.toBeNull()
    expect((date as HTMLElement | null)?.style.border).toBe(`1px solid ${colors2000s.border.light}`)
    expect(date).toHaveClass('rounded-md')
    expect(date).toHaveClass('focus-within:outline', 'focus-within:outline-2')
    expect(input).toHaveAttribute('type', 'date')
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

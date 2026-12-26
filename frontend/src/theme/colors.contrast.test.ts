import { buttonStyles2000s, colors2000s, orangeCtaGradient } from './colors'

declare const __dirname: string

const { readFileSync } = jest.requireActual<{
  readFileSync: (path: string, encoding: 'utf8') => string
}>('node:fs')
const { resolve } = jest.requireActual<{ resolve: (...paths: string[]) => string }>('node:path')

// Los tokens neutrales y semánticos deben cumplir WCAG 2.1 AA sobre superficies
// claras. El naranja de marca se usa como relleno, pero el texto claro pedido
// sobre #ff8c42/#e67e22 da 2.31:1/2.85:1: se mide explícitamente y no se declara AA.
// text.disabled queda fuera a propósito: solo se usa en controles deshabilitados.

const AA_NORMAL = 4.5
const AA_LARGE = 3

const channel = (hex: string, offset: number): number => {
  const value = parseInt(hex.slice(offset, offset + 2), 16) / 255
  return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4
}

/** Luminancia relativa de WCAG 2.1 de un color `#rrggbb`. */
const luminance = (hex: string): number => {
  if (!/^#[0-9a-f]{6}$/i.test(hex)) throw new Error(`se esperaba #rrggbb: ${hex}`)
  return 0.2126 * channel(hex, 1) + 0.7152 * channel(hex, 3) + 0.0722 * channel(hex, 5)
}

const contrast = (a: string, b: string): number => {
  const [la, lb] = [luminance(a), luminance(b)]
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
}

// Superficies claras donde se apoya el texto: tarjetas y botones (degradado
// bg.button -> bg.buttonBottom), el fondo de página (bg.primary ->
// bg.secondary, el pie cae sobre el extremo más oscuro), el hover y surface.white.
const LIGHT_SURFACES = {
  'surface.white': colors2000s.surface.white,
  'bg.button': colors2000s.bg.button,
  'bg.buttonBottom': colors2000s.bg.buttonBottom,
  'bg.primary': colors2000s.bg.primary,
  'bg.secondary': colors2000s.bg.secondary,
  'bg.disabled': colors2000s.bg.disabled,
  'states.hover': colors2000s.states.hover,
  'states.hoverBottom': colors2000s.states.hoverBottom
}

const TEXT_ON_LIGHT = {
  'text.primary': colors2000s.text.primary,
  'text.secondary': colors2000s.text.secondary,
  'orange.heading': colors2000s.orange.heading,
  'orange.accent': colors2000s.orange.accent,
  'status.success.text': colors2000s.status.success.text,
  'status.danger.text': colors2000s.status.danger.text,
  'status.warning.text': colors2000s.status.warning.text,
  'status.info.text': colors2000s.status.info.text
}

const lightPairs = Object.entries(TEXT_ON_LIGHT).flatMap(([text, fg]) =>
  Object.entries(LIGHT_SURFACES).map(([surface, bg]) => [text, fg, surface, bg] as const)
)

// Se mide el interior del glifo sin asumir una contribución del borde del botón.
// No hay contorno ni halo; el par de texto y relleno queda por debajo de AA.
const brandOrangePairs = [
  [
    'text.onOrangeSelection',
    colors2000s.text.onOrangeSelection,
    'orange.light',
    colors2000s.orange.light
  ],
  [
    'text.onOrangeSelection',
    colors2000s.text.onOrangeSelection,
    'orange.dark',
    colors2000s.orange.dark
  ]
] as const

const statusPairs = (['success', 'danger', 'warning', 'info'] as const).flatMap((tone) => {
  const color = colors2000s.status[tone]
  return [
    [`status.${tone}.text`, color.text, `status.${tone}.bg`, color.bg] as const,
    [`status.${tone}.text`, color.text, `status.${tone}.border`, color.border] as const
  ]
})

// Tarjetas de turno de la Agenda: el texto va sobre el fondo del estado.
const appointmentStatusPairs = Object.entries(colors2000s.appointmentStatus).map(
  ([status, { text, background }]) =>
    [
      `appointmentStatus.${status}.text`,
      text,
      `appointmentStatus.${status}.background`,
      background
    ] as const
)

/**
 * La UNICA excepcion de contraste (D-20261029-01, docs/ACCESSIBILITY_EXCEPTIONS.md):
 * texto blanco sobre la rampa de marca, en controles de accion y seleccion de
 * Shifty. No cumple AA y no se declara que cumpla. No se agrega otra entrada para
 * poner en verde un par nuevo: eso lo aprueba el dueño del producto (DESIGN.md).
 */
const APPROVED_EXCEPTION = {
  text: '#ffffff',
  background: 'linear-gradient(180deg, #ff8c42 0%, #e67e22 100%)',
  ratios: [2.31, 2.85]
} as const

const gradientStops = (background: string): string[] =>
  [...background.matchAll(/#[0-9a-f]{6}/gi)].map(([hex]) => hex)

// Los avatares azules de admin, recurso y agenda llevan iniciales blancas.
// Usan los extremos oscuros del degradado; `status.info.light` no alcanza AA.
const infoAvatarPairs = [
  ['white initials', colors2000s.text.onOrange, 'status.info.dark', colors2000s.status.info.dark],
  [
    'white initials',
    colors2000s.text.onOrange,
    'status.info.accent',
    colors2000s.status.info.accent
  ]
] as const

describe('contraste de los tokens de texto (WCAG 2.1 AA)', () => {
  it('calcula la razón de contraste como WCAG', () => {
    expect(contrast('#ffffff', '#000000')).toBeCloseTo(21, 5)
    expect(contrast('#777777', '#ffffff')).toBeCloseTo(4.48, 2)
    expect(() => luminance('#fff')).toThrow()
  })

  it.each([...lightPairs, ...statusPairs, ...appointmentStatusPairs, ...infoAvatarPairs])(
    '%s (%s) sobre %s (%s) llega a 4.5:1',
    (_text, fg, _surface, bg) => {
      expect(contrast(fg, bg)).toBeGreaterThanOrEqual(AA_NORMAL)
    }
  )

  // Recorre TODOS los estilos: una variante nueva en buttonStyles2000s se mide
  // sola, en los dos extremos de su degradado.
  it('todo boton habilitado cumple AA en cada extremo, salvo la excepcion exacta', () => {
    const exceptions = Object.entries(buttonStyles2000s).flatMap(([name, style]) => {
      if (name === 'disabled') return []
      const stops = gradientStops(style.background)
      expect(stops).toHaveLength(2)
      const ratios = stops.map((stop) => contrast(style.color, stop))
      if (ratios.every((ratio) => ratio >= AA_NORMAL)) return []
      return [
        {
          name,
          text: style.color,
          background: style.background,
          ratios: ratios.map((ratio) => Number(ratio.toFixed(2)))
        }
      ]
    })
    expect(exceptions).toEqual([{ name: 'selected', ...APPROVED_EXCEPTION }])
    expect(orangeCtaGradient).toBe(APPROVED_EXCEPTION.background)
  })

  it('el borde de cada estado de turno se distingue del blanco (3:1)', () => {
    for (const { accent } of Object.values(colors2000s.appointmentStatus)) {
      expect(contrast(accent, colors2000s.surface.white)).toBeGreaterThanOrEqual(AA_LARGE)
    }
  })

  // Un grupo de tokens nuevo tiene que declarar sus pares en este archivo.
  it('no hay grupos de tokens sin revisar aca', () => {
    expect(Object.keys(colors2000s).sort()).toEqual([
      'appointmentStatus',
      'bg',
      'border',
      'orange',
      'shadows',
      'states',
      'status',
      'surface',
      'text'
    ])
    expect(Object.keys(colors2000s.orange).sort()).toEqual([
      'accent',
      'cta',
      'ctaEnd',
      'dark',
      'heading',
      'light'
    ])
  })

  it('mantiene contraste AA para títulos grandes sobre el fondo de página', () => {
    expect(contrast(colors2000s.orange.heading, colors2000s.bg.primary)).toBeGreaterThanOrEqual(
      AA_LARGE
    )
    expect(contrast(colors2000s.orange.heading, colors2000s.bg.secondary)).toBeGreaterThanOrEqual(
      AA_LARGE
    )
  })

  it.each(brandOrangePairs)(
    '%s (%s) interior sobre %s (%s) queda documentado bajo AA',
    (_text, fg, _surface, bg) => {
      const ratio = contrast(fg, bg)
      expect(ratio).toBeCloseTo(bg === colors2000s.orange.light ? 2.31 : 2.85, 2)
      expect(ratio).toBeLessThan(AA_NORMAL)
    }
  )

  it('mantiene texto blanco sin contorno en los botones naranjas seleccionados', () => {
    expect(colors2000s.text.onOrangeSelection).toBe('#ffffff')
    expect(buttonStyles2000s.selected.color).toBe('#ffffff')
    expect(buttonStyles2000s.selected).not.toHaveProperty('WebkitTextStroke')
    expect(buttonStyles2000s.selected).not.toHaveProperty('textShadow')
    expect(buttonStyles2000s.selected).not.toHaveProperty('paintOrder')
  })

  // Se comparan las dos listas enteras: un `--color-*` nuevo en index.css, o uno
  // que cambie de un solo lado, falla aunque nadie lo agregue aca.
  it('el tema de Tailwind es exactamente el de los tokens canónicos', () => {
    const activeTheme = readFileSync(resolve(__dirname, '../index.css'), 'utf8')
    const tailwindTheme = Object.fromEntries(
      [...activeTheme.matchAll(/--color-([\w-]+):\s*([^;]+);/g)].map((match) => [
        match[1],
        match[2]?.trim().toLowerCase()
      ])
    )

    expect(tailwindTheme).toEqual({
      primary: colors2000s.orange.light,
      'primary-foreground': colors2000s.text.onOrangeSelection,
      background: colors2000s.bg.primary,
      'background-end': colors2000s.bg.secondary,
      foreground: colors2000s.text.primary,
      'card-foreground': colors2000s.text.primary,
      card: colors2000s.surface.white,
      'brand-light': colors2000s.orange.light,
      brand: colors2000s.orange.dark,
      'brand-accent': colors2000s.orange.accent,
      surface: colors2000s.bg.button,
      'surface-subtle': colors2000s.bg.buttonBottom,
      success: colors2000s.status.success.text,
      'success-background': colors2000s.status.success.bg,
      warning: colors2000s.status.warning.text,
      'warning-background': colors2000s.status.warning.bg,
      danger: colors2000s.status.danger.text,
      'danger-background': colors2000s.status.danger.bg,
      info: colors2000s.status.info.text,
      'info-background': colors2000s.status.info.bg,
      'orange-400': colors2000s.orange.accent,
      'orange-500': colors2000s.orange.accent,
      'orange-600': colors2000s.orange.accent,
      'orange-700': colors2000s.orange.accent,
      'orange-900': colors2000s.orange.accent,
      'red-50': colors2000s.status.danger.bg,
      'red-200': colors2000s.status.danger.border,
      'red-600': colors2000s.status.danger.text,
      'red-700': colors2000s.status.danger.text,
      'green-500': colors2000s.status.success.text,
      'green-600': colors2000s.status.success.text,
      'green-700': colors2000s.status.success.text,
      'green-900': colors2000s.status.success.text,
      'emerald-200': colors2000s.status.success.border,
      'emerald-500': colors2000s.status.success.text,
      'emerald-600': colors2000s.status.success.text,
      'emerald-700': colors2000s.status.success.text,
      'amber-500': colors2000s.status.warning.text,
      'amber-700': colors2000s.status.warning.text,
      'amber-800': colors2000s.status.warning.text,
      'amber-900': colors2000s.status.warning.text,
      'blue-500': colors2000s.status.info.text
    })
    expect(contrast(colors2000s.text.onOrangeSelection, colors2000s.orange.light)).toBeCloseTo(
      2.31,
      2
    )
  })
})

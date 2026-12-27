/**
 * Color System - Early Smartphone 2000s Theme
 * Naranja + Gris con degradados y sombras 2000s
 */

export const colors2000s = {
  // Fondos
  bg: {
    primary: '#e5e5e5', // Fondo principal degradado top
    secondary: '#d9d9d9', // Fondo principal degradado bottom
    button: '#f5f5f5', // Botones sin seleccionar - top
    buttonBottom: '#ebebeb', // Botones sin seleccionar - bottom
    disabled: '#e8e8e8', // Botones deshabilitados - top
    disabledBottom: '#dcdcdc' // Botones deshabilitados - bottom
  },

  surface: {
    white: '#ffffff' // Tarjetas y superficies blancas
  },

  // Naranja de marca de Shifty. Los alias heredados para tinta son grises
  // neutrales por contraste; el naranja vivo se usa como relleno, no como texto.
  orange: {
    light: '#ff8c42', // Marca - top
    dark: '#e67e22', // Marca - bottom (theme-color)
    heading: '#404040', // Alias legacy neutro para títulos; no es un color de marca
    accent: '#5c5c5c', // Alias legacy neutro para texto y acentos sobre claro
    cta: '#ff8c42', // Alias del extremo superior de la rampa canónica de marca
    ctaEnd: '#e67e22' // Alias del extremo inferior de la rampa canónica de marca
  },

  // Textos
  text: {
    primary: '#404040', // Texto normal
    secondary: '#5c5c5c', // Labels, headers, ayudas y pies (AA sobre bg.secondary)
    disabled: '#b0b0b0', // SOLO controles deshabilitados (1.72:1): nunca contenido
    onOrange: '#ffffff', // Blanco sobre rellenos oscuros (info.dark); se mide en cada par nuevo
    onOrangeSelection: '#ffffff' // Blanco sobre la rampa de marca: excepcion D-20261029-01, no es AA
  },

  // Bordes
  border: {
    default: 'rgba(0, 0, 0, 0.15)',
    light: 'rgba(0, 0, 0, 0.12)',
    hover: 'rgba(230, 126, 34, 0.3)'
  },

  // Sombras 2000s (inset + exterior)
  shadows: {
    insetLight: 'inset 0 1px 0 rgba(255, 255, 255, 0.6)',
    insetDark: 'inset 0 1px 2px rgba(0, 0, 0, 0.15)',
    insetPressed: 'inset 0 1px 2px rgba(0, 0, 0, 0.2), inset 0 -1px 0 rgba(0, 0, 0, 0.1)',
    outer: '0 1px 2px rgba(0, 0, 0, 0.08)',
    outerMedium: '0 2px 4px rgba(0, 0, 0, 0.1)',
    outerOrange: '0 2px 4px rgba(230, 126, 34, 0.25)'
  },

  // Estados específicos
  states: {
    hover: '#f9f9f9', // Hover background - top
    hoverBottom: '#f0f0f0' // Hover background - bottom
  },

  // Paleta semántica de estado (success/warning/danger/info)
  // Reemplaza los hex sueltos que se repetían ad-hoc en booking, cards y badges.
  status: {
    success: {
      light: '#10b981',
      dark: '#0f9f6e',
      accent: '#166534',
      bg: '#ecfdf5',
      border: '#bbf7d0',
      text: '#166534'
    },
    danger: {
      light: '#ef4444',
      dark: '#d13b3b',
      accent: '#b91c1c',
      bg: '#fef2f2',
      border: '#fecaca',
      text: '#7f1d1d'
    },
    warning: {
      light: '#eab308',
      dark: '#b76a00',
      accent: '#92400e',
      bg: '#fffbeb',
      border: '#fde68a',
      text: '#92400e'
    },
    info: {
      light: '#3b82f6',
      dark: '#2563eb',
      accent: '#1d4ed8',
      bg: '#eff6ff',
      border: '#bfdbfe',
      text: '#1d4ed8'
    }
  },

  // Estado de un turno (Agenda y vista Dia). No es `status`: son siete estados
  // de negocio que se distinguen entre si; "pendiente" (confirmar) y "seña
  // pendiente" (cobrar) no son lo mismo. `accent` es borde, `text` va sobre
  // `background`; la etiqueta y el icono dicen el estado sin depender del color.
  appointmentStatus: {
    confirmed: { accent: '#31834b', background: '#dcf5e1', text: '#153b20' },
    pending: { accent: '#a55a00', background: '#ffe6c7', text: '#4a2900' },
    pending_payment: { accent: '#9b5b00', background: '#fff0d5', text: '#452800' },
    cancelled: { accent: '#b64848', background: '#ffdada', text: '#4c1d1d' },
    completed: { accent: '#39775a', background: '#ddf1e7', text: '#183c2b' },
    absent: { accent: '#9b4545', background: '#f9e1dc', text: '#451d1d' },
    expired: { accent: '#65717d', background: '#e7ebef', text: '#28333d' },
    unknown: { accent: '#67727d', background: '#f1f3f5', text: '#303943' }
  }
} as const

// CTA y selección de TODO el panel usan esta rampa con texto blanco; ninguna
// pantalla define la suya (DESIGN.md, lo exige design-system/).
export const orangeCtaGradient = `linear-gradient(180deg, ${colors2000s.orange.cta} 0%, ${colors2000s.orange.ctaEnd} 100%)`

// Estilos CSS reutilizables
export const buttonStyles2000s = {
  default: {
    background: `linear-gradient(180deg, ${colors2000s.bg.button} 0%, ${colors2000s.bg.buttonBottom} 100%)`,
    border: `1px solid ${colors2000s.border.default}`,
    color: colors2000s.text.primary,
    boxShadow: `${colors2000s.shadows.insetLight}, ${colors2000s.shadows.outer}`,
    // A diferencia de sus hermanos (.hover/.selected/.disabled, que no
    // declaran radio y dejan que la clase Tailwind del que llama decida),
    // `.default` SI fija un radio propio, y por especificidad gana por
    // encima de cualquier `rounded-*` que el consumidor le ponga al lado.
    // Es intencional: varios botones alternan entre este estado y
    // `.selected` (que si respeta la clase del consumidor), asi que el
    // radio visible cambia segun el estado - no es un bug, es como quedo
    // pensado. Si alguna vez se quiere el mismo radio en los dos estados,
    // hay que decidirlo ahi explicitamente, no borrar esta linea a ciegas.
    borderRadius: '4px',
    transition: 'all 0.15s',
    cursor: 'pointer'
  },
  hover: {
    background: `linear-gradient(180deg, ${colors2000s.states.hover} 0%, ${colors2000s.states.hoverBottom} 100%)`,
    borderColor: colors2000s.border.hover,
    color: colors2000s.orange.accent
  },
  selected: {
    background: orangeCtaGradient,
    border: `1px solid ${colors2000s.orange.dark}`,
    color: colors2000s.text.onOrangeSelection,
    boxShadow: `${colors2000s.shadows.insetLight}, ${colors2000s.shadows.outerOrange}`
  },
  disabled: {
    background: `linear-gradient(180deg, ${colors2000s.bg.disabled} 0%, ${colors2000s.bg.disabledBottom} 100%)`,
    border: `1px solid ${colors2000s.border.light}`,
    color: colors2000s.text.disabled,
    cursor: 'not-allowed'
  }
} as const

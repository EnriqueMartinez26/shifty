/**
 * The palette as the product owner approved it: every export of
 * src/theme/colors.ts, with its exact value. The lock compares both, so a new
 * token, variant or value cannot enter through colors.ts alone.
 *
 * This is a record of approval, not a second source: nothing in the app imports
 * it. Changing it is a design system change and follows DESIGN.md, section 8,
 * with the decision id of docs/DECISIONES.md in the pull request.
 */
export const approvedPalette = {
  buttonStyles2000s: {
    default: {
      background: 'linear-gradient(180deg, #f5f5f5 0%, #ebebeb 100%)',
      border: '1px solid rgba(0, 0, 0, 0.15)',
      color: '#404040',
      boxShadow: 'inset 0 1px 0 rgba(255, 255, 255, 0.6), 0 1px 2px rgba(0, 0, 0, 0.08)',
      borderRadius: '4px',
      transition: 'all 0.15s',
      cursor: 'pointer'
    },
    hover: {
      background: 'linear-gradient(180deg, #f9f9f9 0%, #f0f0f0 100%)',
      borderColor: 'rgba(230, 126, 34, 0.3)',
      color: '#5c5c5c'
    },
    selected: {
      background: 'linear-gradient(180deg, #ff8c42 0%, #e67e22 100%)',
      border: '1px solid #e67e22',
      color: '#ffffff',
      boxShadow: 'inset 0 1px 0 rgba(255, 255, 255, 0.6), 0 2px 4px rgba(230, 126, 34, 0.25)'
    },
    disabled: {
      background: 'linear-gradient(180deg, #e8e8e8 0%, #dcdcdc 100%)',
      border: '1px solid rgba(0, 0, 0, 0.12)',
      color: '#b0b0b0',
      cursor: 'not-allowed'
    }
  },
  colors2000s: {
    bg: {
      primary: '#e5e5e5',
      secondary: '#d9d9d9',
      button: '#f5f5f5',
      buttonBottom: '#ebebeb',
      disabled: '#e8e8e8',
      disabledBottom: '#dcdcdc'
    },
    surface: {
      white: '#ffffff'
    },
    orange: {
      light: '#ff8c42',
      dark: '#e67e22',
      heading: '#404040',
      accent: '#5c5c5c',
      cta: '#ff8c42',
      ctaEnd: '#e67e22'
    },
    text: {
      primary: '#404040',
      secondary: '#5c5c5c',
      disabled: '#b0b0b0',
      onOrange: '#ffffff',
      onOrangeSelection: '#ffffff'
    },
    border: {
      default: 'rgba(0, 0, 0, 0.15)',
      light: 'rgba(0, 0, 0, 0.12)',
      hover: 'rgba(230, 126, 34, 0.3)'
    },
    shadows: {
      insetLight: 'inset 0 1px 0 rgba(255, 255, 255, 0.6)',
      insetDark: 'inset 0 1px 2px rgba(0, 0, 0, 0.15)',
      insetPressed: 'inset 0 1px 2px rgba(0, 0, 0, 0.2), inset 0 -1px 0 rgba(0, 0, 0, 0.1)',
      outer: '0 1px 2px rgba(0, 0, 0, 0.08)',
      outerMedium: '0 2px 4px rgba(0, 0, 0, 0.1)',
      outerOrange: '0 2px 4px rgba(230, 126, 34, 0.25)'
    },
    states: {
      hover: '#f9f9f9',
      hoverBottom: '#f0f0f0'
    },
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
    appointmentStatus: {
      confirmed: {
        accent: '#31834b',
        background: '#dcf5e1',
        text: '#153b20'
      },
      pending: {
        accent: '#a55a00',
        background: '#ffe6c7',
        text: '#4a2900'
      },
      pending_payment: {
        accent: '#9b5b00',
        background: '#fff0d5',
        text: '#452800'
      },
      cancelled: {
        accent: '#b64848',
        background: '#ffdada',
        text: '#4c1d1d'
      },
      completed: {
        accent: '#39775a',
        background: '#ddf1e7',
        text: '#183c2b'
      },
      absent: {
        accent: '#9b4545',
        background: '#f9e1dc',
        text: '#451d1d'
      },
      expired: {
        accent: '#65717d',
        background: '#e7ebef',
        text: '#28333d'
      },
      unknown: {
        accent: '#67727d',
        background: '#f1f3f5',
        text: '#303943'
      }
    }
  },
  orangeCtaGradient: 'linear-gradient(180deg, #ff8c42 0%, #e67e22 100%)'
}

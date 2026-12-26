import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'

import { parseBackground, parseColor } from './css-color.mjs'

const require = createRequire(import.meta.url)

const declarationsOf = (css) =>
  [...css.matchAll(/--color-([\w-]+):\s*([^;]+);/g)].map(([, name, value]) => [name, value.trim()])

const BREAKPOINT = /^(sm|md|lg|xl|2xl)$/
const TOKEN = /^((?:[\w-]+(?:\[[^\]]*\])?:)*)!?(.+?)!?$/

const parseToken = (token) => {
  const [, prefix = '', utility] = TOKEN.exec(token) ?? []
  const variants = prefix.split(':').filter((variant) => variant && !BREAKPOINT.test(variant))
  return { state: variants.join(':') || 'base', utility }
}

/** `base` and every state the classes name: `hover`, `group-hover`, `aria-pressed`... */
export const statesOf = (classes) => {
  const states = new Set(['base', ...classes.split(/\s+/).map((token) => parseToken(token).state)])
  // WCAG 1.4.3 does not apply to disabled controls.
  return [...states].filter((state) => !/(^|:)(group-|peer-|aria-)?disabled(:|$)/.test(state))
}

/** Reads colors of Tailwind classes and `var()` with the theme of `stylesheet` (index.css). */
export const createTheme = (stylesheet) => {
  const theme = Object.fromEntries([
    ...declarationsOf(readFileSync(require.resolve('tailwindcss/theme.css'), 'utf8')),
    ...declarationsOf(stylesheet)
  ])

  /** `var(--color-x)` by its value, `var(--brand-fill, x)` by its fallback; null if neither. */
  const resolveVariables = (value) => {
    let text = value
    while (text.includes('var(')) {
      const next = text.replace(
        /var\((--[\w-]+)(?:,\s*((?:[^()]|\([^()]*\))*))?\)/,
        (_, name, fallback) => theme[name.replace(/^--color-/, '')] ?? fallback ?? '\0'
      )
      if (next === text || next.includes('\0')) return null
      text = next
    }
    return text
  }

  const readColor = (value) => {
    const text = resolveVariables(value)
    return text === null ? null : parseColor(text)
  }
  const readBackground = (value) => {
    const text = resolveVariables(value)
    return text === null ? null : parseBackground(text)
  }

  /** undefined: the class is not a color (`text-sm`); null: a color that cannot be read. */
  const colorOfClass = (value) => {
    const [, name, alpha] = /^(\[[^\]]*\]|\([^)]*\)|[\w-]+)(?:\/(.+))?$/.exec(value) ?? []
    if (!name) return undefined
    const isArbitrary = /^[[(]/.test(name)
    if (isArbitrary && !/^(\[(#|rgb|color|var|oklch)|\()/.test(name)) return undefined
    const color = isArbitrary
      ? readColor(
          name.startsWith('(')
            ? `var(${name.slice(1, -1)})`
            : name
                .slice(1, -1)
                .replace(/^color:/, '')
                .replaceAll('_', ' ')
        )
      : parseColor(theme[name] ?? name)
    if (color === null) return isArbitrary ? null : undefined
    if (!alpha) return color
    const opacity = Number(/^\[?([\d.]+)%?\]?$/.exec(alpha)?.[1])
    if (Number.isNaN(opacity)) return null
    return [...color.slice(0, 3), color[3] * (opacity > 1 ? opacity / 100 : opacity)]
  }

  /** Text, background and opacity the classes apply in `state`; `changes`: only that state does. */
  const readClasses = (classes, state) => {
    const applied = { changes: state === 'base' }
    const stops = {}
    for (const token of classes.split(/\s+/)) {
      const { state: own, utility } = parseToken(token)
      if (own !== 'base' && own !== state) continue
      const [, kind, value] = /^(bg|text|opacity|from|via|to)-(.+)$/.exec(utility ?? '') ?? []
      if (!kind) continue
      const read = kind === 'opacity' ? Number(value) / 100 : colorOfClass(value)
      if (read === undefined || Number.isNaN(read)) continue
      if (kind === 'text') applied.text = read
      else if (kind === 'opacity') applied.opacity = read
      else if (kind === 'bg') applied.background = read && [[read]]
      else stops[kind] = read
      if (own !== 'base') applied.changes = true
    }
    if (stops.from && stops.to) {
      applied.background = [[stops.from, stops.via, stops.to].filter(Boolean)]
    }
    return applied
  }

  return { readBackground, readClasses, readColor }
}

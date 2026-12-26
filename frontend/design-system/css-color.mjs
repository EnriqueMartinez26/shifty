/** CSS color math: parsing, alpha compositing and WCAG contrast. A color is [r, g, b, alpha]. */

const KEYWORDS = { white: [255, 255, 255, 1], black: [0, 0, 0, 1], transparent: [0, 0, 0, 0] }
export const WHITE = KEYWORDS.white

const fromHex = (digits) => {
  const full = digits.length <= 4 ? [...digits].map((digit) => digit + digit).join('') : digits
  if (full.length !== 6 && full.length !== 8) return null
  const [r, g, b, alpha = 255] = full.match(/../g).map((pair) => parseInt(pair, 16))
  return [r, g, b, alpha / 255]
}

const fromRgb = (args) => {
  const parts = args
    .split(/[\s,/]+/)
    .filter(Boolean)
    .map((part) => (part.endsWith('%') ? parseFloat(part) / 100 : parseFloat(part)))
  if (parts.length < 3 || parts.some(Number.isNaN)) return null
  return [parts[0], parts[1], parts[2], parts[3] ?? 1]
}

// Tailwind writes its default palette in oklch (https://www.w3.org/TR/css-color-4/#ok-lab).
const fromOklch = (lightness, chroma, hue) => {
  const angle = (hue * Math.PI) / 180
  const a = chroma * Math.cos(angle)
  const b = chroma * Math.sin(angle)
  const l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
  const m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
  const s = (lightness - 0.0894841775 * a - 1.291485548 * b) ** 3
  const channels = [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s
  ].map((channel) => {
    const linear = Math.min(1, Math.max(0, channel))
    const encoded = linear <= 0.0031308 ? 12.92 * linear : 1.055 * linear ** (1 / 2.4) - 0.055
    return Math.round(255 * encoded)
  })
  return [...channels, 1]
}

/** null when the value is not a color this module can read. */
export const parseColor = (text) => {
  const value = text.trim().toLowerCase()
  if (KEYWORDS[value]) return KEYWORDS[value]
  const hex = /^#([0-9a-f]{3,8})$/.exec(value)
  if (hex) return fromHex(hex[1])
  const rgb = /^rgba?\(([^)]*)\)$/.exec(value)
  if (rgb) return fromRgb(rgb[1])
  const oklch = /^oklch\(([\d.]+)% ([\d.]+) ([\d.]+|none)\)$/.exec(value)
  return oklch ? fromOklch(oklch[1] / 100, Number(oklch[2]), Number(oklch[3]) || 0) : null
}

const splitArguments = (text) => {
  const parts = ['']
  let depth = 0
  for (const character of text) {
    if (character === '(') depth += 1
    if (character === ')') depth -= 1
    if (character === ',' && depth === 0) parts.push('')
    else parts[parts.length - 1] += character
  }
  return parts.map((part) => part.trim()).filter(Boolean)
}

const DIRECTION = /^(to |-?[\d.]+(deg|turn|rad)|circle|ellipse|from |at )/i

/** Layers of a background, top first, each one as its list of stops; null when unreadable. */
export const parseBackground = (text) => {
  if (/^\s*(none|inherit)?\s*$/.test(text)) return []
  const layers = splitArguments(text).map((layer) => {
    const gradient = /^(?:repeating-)?(?:linear|radial|conic)-gradient\((.*)\)$/is.exec(layer)
    if (!gradient) return [parseColor(layer)]
    return splitArguments(gradient[1])
      .filter((part) => !DIRECTION.test(part))
      .map((stop) => parseColor(stop.replace(/\s+-?[\d.]+(%|px).*$/, '')))
  })
  return layers.some((layer) => layer.length === 0 || layer.includes(null)) ? null : layers
}

export const isOpaque = (layer) => layer.every(([, , , alpha]) => alpha === 1)

const over = (top, bottom) =>
  [0, 1, 2].map((i) => top[i] * top[3] + bottom[i] * (1 - top[3])).concat(1)

const luminance = (color) => {
  const [r, g, b] = color.map((channel) => {
    const value = channel / 255
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

const contrast = (a, b) => {
  const [dark, light] = [luminance(a), luminance(b)].sort((x, y) => x - y)
  return (light + 0.05) / (dark + 0.05)
}

export const toHex = (color) =>
  `#${color
    .slice(0, 3)
    .map((channel) => Math.round(channel).toString(16).padStart(2, '0'))
    .join('')}`

/**
 * Contrast of a text over what is painted behind it, one entry per gradient stop.
 *
 * `levels` are the elements from the outermost to the one with the text, as
 * `{ background: layers, opacity }`. The opacity of an element fades its background,
 * its text and everything inside it. Behind the first one there is white, the
 * lightest surface of the app.
 */
export const measure = (text, levels) => {
  const count = Math.max(1, ...levels.flatMap(({ background }) => background.map((l) => l.length)))
  return Array.from({ length: count }, (_, i) => {
    const paint = ([level, ...inside], behind, last) => {
      if (!level) return last ? over(last, behind) : behind
      const own = level.background.reduceRight(
        (below, layer) => over(layer[Math.min(i, layer.length - 1)], below),
        behind
      )
      return over([...paint(inside, own, last).slice(0, 3), level.opacity], behind)
    }
    const background = paint(levels, WHITE)
    return {
      background: toHex(background),
      ratio: contrast(paint(levels, WHITE, text), background)
    }
  })
}

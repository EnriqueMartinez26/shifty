import { createValueSources, keyName, unwrap } from './value-sources.mjs'

/**
 * Design System Lock: the one place that decides what a static color is.
 *
 * `findStaticColors` reads a text and `noStaticColor` is the ESLint rule that
 * feeds it the strings of the AST. Comments, regexes and test fixtures never
 * reach it, so `#386` in a comment is not a color. Runtime values
 * (`service.color`, `store.primary_color`, `` `${style.accent}55` ``) are not
 * strings of the code and are never reported.
 *
 * A hex or `rgb()` is a color anywhere. A name such as `coral` is a color only
 * where a color goes: a visual property, or a constant that reaches one.
 *
 * Contract and procedure: DESIGN.md.
 */

const CSS_COLOR_NAMES = new Set(
  `aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue blueviolet
  brown burlywood cadetblue chartreuse chocolate coral cornflowerblue cornsilk crimson cyan darkblue
  darkcyan darkgoldenrod darkgray darkgreen darkgrey darkkhaki darkmagenta darkolivegreen darkorange
  darkorchid darkred darksalmon darkseagreen darkslateblue darkslategray darkslategrey darkturquoise
  darkviolet deeppink deepskyblue dimgray dimgrey dodgerblue firebrick floralwhite forestgreen
  fuchsia gainsboro ghostwhite gold goldenrod gray green greenyellow grey honeydew hotpink indianred
  indigo ivory khaki lavender lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan
  lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon lightseagreen
  lightskyblue lightslategray lightslategrey lightsteelblue lightyellow lime limegreen linen magenta
  maroon mediumaquamarine mediumblue mediumorchid mediumpurple mediumseagreen mediumslateblue
  mediumspringgreen mediumturquoise mediumvioletred midnightblue mintcream mistyrose moccasin
  navajowhite navy oldlace olive olivedrab orange orangered orchid palegoldenrod palegreen
  paleturquoise palevioletred papayawhip peachpuff peru pink plum powderblue purple rebeccapurple
  red rosybrown royalblue saddlebrown salmon sandybrown seagreen seashell sienna silver skyblue
  slateblue slategray slategrey snow springgreen steelblue tan teal thistle tomato turquoise violet
  wheat whitesmoke yellow yellowgreen`.split(/\s+/)
)

// Opaque white is `surface.white`, the third color of the identity: it cannot
// drift, so every spelling of it is allowed. Translucent white is not.
const isOpaqueWhite = (color) => /^(white|#fff|#ffff|#ffffff|#ffffffff)$/.test(color)

const TAILWIND_COLOR_UTILITY =
  'bg|text|border(?:-[lrtbxyse])?|from|to|via|ring|ring-offset|fill|stroke|outline|divide|shadow|text-shadow|inset-shadow|inset-ring|drop-shadow|accent|caret|decoration|placeholder'
const TAILWIND_PALETTE =
  'slate|gray|zinc|neutral|stone|mauve|olive|mist|taupe|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose'
const PALETTE_CLASS = new RegExp(
  `(?<![\\w-])(?:${TAILWIND_COLOR_UTILITY})-((?:${TAILWIND_PALETTE})-\\d{2,3}|black)(?:/[\\w.%[\\]-]+)?(?![\\w-])`,
  'g'
)
const WHITE_ALPHA_CLASS = new RegExp(
  `(?<![\\w-])(?:${TAILWIND_COLOR_UTILITY})-white/[\\w.%[\\]-]+`,
  'g'
)
// Tailwind's own palette read as a variable: `bg-(--color-purple-500)`,
// `var(--color-purple-500)`, `theme(colors.purple.500)`.
const PALETTE_REFERENCE = new RegExp(
  `(?:--color-|\\bcolors\\.)((?:${TAILWIND_PALETTE})[-.]\\d{2,3}|black)(?![\\w-])`,
  'g'
)
// Values where a word can only be a CSS color name: the inside of an arbitrary
// class (`text-[red]`, `[color:red]`, `shadow-[0_0_4px_red]`) and of a gradient.
const ARBITRARY_VALUE = /\[(?:[\w-]+:)?([^\s[\]='"]+)\]/g
const GRADIENT_VALUE = /gradient\(((?:[^()]|\([^()]*\))*)/gi

const HEX = /(?<![\w&/#-])#([0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{4}|[0-9a-f]{3})(?![\w-])/gi
// A short hex, or one made of digits, inside a sentence ("Turno #123") is a number:
// it only counts alone or next to CSS syntax.
const CSS_SYNTAX = /gradient\(|\bsolid\b|\bdashed\b|\binset\b|\d(?:px|rem|em)\b|\[|:\s*#|;/i
// Only static arguments: `rgba(${rgb}, 0.25)` and `rgb(var(--x))` are computed.
const COLOR_FUNCTION =
  /\b((?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\([\s_]*(?:from\b|[\d.+-])[^)]*\)?|(?:color|color-mix)\([\s_]*(?:[a-z])[^)]*\)?)/gi

// One separator is kept: `rgb(142 51 5)` and `rgb(14 25 15)` are different colors.
// One separator is kept: `rgb(142 51 5)` and `rgb(14 25 15)` are different colors.
const normalize = (color) =>
  color
    .toLowerCase()
    .replace(/[\s_]+/g, ' ')
    .replace(/ ?([(),/]) ?/g, '$1')

const isColor = (color) => !isOpaqueWhite(color)

/** Codes and Tailwind classes: `#abc`, `rgb()`, `bg-purple-500`, `--color-purple-500`. */
const findCodes = (text, { cssValue, themeColors }) => {
  const found = []
  const isWholeValue = /^\s*#[0-9a-f]{3,8}\s*$/i.test(text)
  for (const match of text.matchAll(HEX)) {
    const isNumberLike = match[1].length <= 4 || /^\d+$/.test(match[1])
    if (text.slice(0, match.index).endsWith('url(')) continue
    if (isNumberLike && !cssValue && !isWholeValue && !CSS_SYNTAX.test(text)) continue
    found.push(normalize(match[0]))
  }
  for (const [color] of text.matchAll(COLOR_FUNCTION)) found.push(normalize(color))
  for (const [utility, name] of text.matchAll(PALETTE_CLASS)) {
    if (!themeColors.has(name)) found.push(normalize(utility))
  }
  for (const [utility] of text.matchAll(WHITE_ALPHA_CLASS)) found.push(normalize(utility))
  for (const [, reference] of text.matchAll(PALETTE_REFERENCE)) {
    const name = reference.replace('.', '-')
    if (!themeColors.has(name)) found.push(name)
  }
  return found.filter(isColor)
}

const namesIn = (value) =>
  // Function names, custom properties and url() are not color names.
  (value.replace(/url\([^)]*\)|--[\w-]+|#[0-9a-f]+|[\w-]+(?=\()/gi, ' ').match(/[a-z-]+/gi) ?? [])
    .map((word) => word.toLowerCase())
    .filter((word) => CSS_COLOR_NAMES.has(word) && isColor(word))

const COLOR_PROPERTY =
  /^(--.*|.*color|background|backgroundImage|border(Top|Right|Bottom|Left|Block|Inline)?(Start|End)?|borderImage|outline|fill|stroke|fillStyle|strokeStyle|boxShadow|textShadow|filter|backdropFilter|textDecoration|columnRule|webkitTextStroke)$/i
const camelCase = (name) =>
  name.startsWith('--')
    ? name
    : name.replace(/^-/, '').replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())
export const isColorProperty = (name) => COLOR_PROPERTY.test(camelCase(name))

const DECLARATION = /(?<![\w-])(--[\w-]+|-?[a-z][a-z-]*)\s*:\s*([^;{}]+)/gi
/** Color names in the declarations of a stylesheet, with or without a final `;`. */
export const findDeclaredNames = (css) =>
  [...css.matchAll(DECLARATION)].flatMap(([, property, value]) =>
    isColorProperty(property) ? namesIn(value) : []
  )

// `1px solid coral` cannot be a sentence.
const BORDER_VALUE = /\d(?:px|rem|em)\s+(?:solid|dashed|dotted|double)\s+(\w+)/g
// CSS or markup written inside a string: a rule, two declarations or an attribute.
const EMBEDDED_CSS = /[{;]|style=/

const findNames = (text, { cssValue }) => {
  if (cssValue) return namesIn(text)
  const names = [
    ...[...text.matchAll(ARBITRARY_VALUE)].map(([, value]) => value.replaceAll('_', ' ')),
    ...[...text.replace(/\[[^\s\]]*\]/g, ' ').matchAll(GRADIENT_VALUE)].map(([, value]) => value),
    ...[...text.matchAll(BORDER_VALUE)].map(([, value]) => value)
  ].flatMap(namesIn)
  if (names.length > 0 || !EMBEDDED_CSS.test(text)) return names
  return findDeclaredNames(text.replace(/["'<>]/g, ';'))
}

/**
 * Static colors written in `text`, normalized, one entry per occurrence.
 *
 * - `cssValue`: the text is known to be a color value (style property, SVG
 *   attribute), so CSS names such as `red` count too.
 * - `themeColors`: Tailwind palette names remapped by the active theme.
 */
export const findStaticColors = (text, { cssValue = false, themeColors = new Set() } = {}) => [
  ...findCodes(text, { cssValue, themeColors }),
  ...findNames(text, { cssValue })
]

// A constant or prop whose name says it holds a color, also when it is exported.
const COLOR_HOLDER = /(colou?r|accent|background|gradient|fill|stroke|tint|swatch)$/i
const COLOR_KEY = /^(bg|fg|ink|hue|accent|tint|gradient|swatch)$/i
const NOT_A_COLOR_ATTRIBUTE = /^(href|to|id|htmlFor|key|xlinkHref|aria-.*|data-.*)$/
const SELECTOR_CALL = /^(querySelector|querySelectorAll|closest|matches|getElementById|locator)$/

export const noStaticColor = {
  meta: {
    type: 'problem',
    docs: { description: 'Colors come from src/theme/colors.ts (DESIGN.md)' },
    schema: [
      {
        type: 'object',
        properties: {
          // Exact number of authorized occurrences: { '#c85a0f': 1 }.
          allowed: { type: 'object', additionalProperties: { type: 'integer', minimum: 1 } },
          themeColors: { type: 'array', items: { type: 'string' } }
        },
        additionalProperties: false
      }
    ],
    messages: {
      unauthorized:
        'Unauthorized static color "{{color}}". Use a token from src/theme/colors.ts; a new color needs the approval described in DESIGN.md.',
      stale:
        'design-system/color-exceptions.mjs authorizes {{allowed}} use(s) of "{{color}}" here and there are {{used}}. Lower the exception: the list only shrinks.'
    }
  },
  create(context) {
    const { allowed = {}, themeColors = [] } = context.options[0] ?? {}
    const theme = new Set(themeColors)
    const valuesOf = createValueSources(context.sourceCode)
    const strings = []
    /** Strings that end up in a visual property: there `coral` is a color. */
    const cssValues = new Set()

    const receive = (name, value) => {
      if (!name || !value) return
      if (isColorProperty(name)) {
        for (const source of valuesOf(value)) cssValues.add(source)
      } else if (COLOR_KEY.test(name) || COLOR_HOLDER.test(name)) {
        const node = unwrap(value)
        if (node.type === 'Literal' && /^\s*[a-z]+\s*$/i.test(node.value)) cssValues.add(node)
      }
    }

    /** Links, ids and selectors: `#fade` there is an anchor. */
    const isReference = ({ parent }) => {
      const owner = parent.type === 'JSXExpressionContainer' ? parent.parent : parent
      if (owner.type === 'JSXAttribute') return NOT_A_COLOR_ATTRIBUTE.test(keyName(owner.name))
      // Only links: `{ from, to }` in an object can be the two ends of a gradient.
      if (owner.type === 'Property') return /^(href|xlinkHref)$/.test(keyName(owner.key) ?? '')
      if (owner.type !== 'CallExpression') return false
      return SELECTOR_CALL.test(keyName(owner.callee.property ?? owner.callee) ?? '')
    }

    const colorsOf = (node) => {
      const options = { cssValue: cssValues.has(node), themeColors: theme }
      if (node.type === 'Literal') return findStaticColors(node.value, options)
      const parts = node.quasis.map(({ value }) => value.cooked ?? value.raw)
      // Names are read with the parts joined: an interpolation does not close a gradient.
      return [
        ...parts.flatMap((part) => findCodes(part, options)),
        ...findNames(parts.join('0'), options)
      ]
    }

    const report = (program) => {
      const seen = new Map()
      for (const node of strings) {
        for (const color of colorsOf(node)) {
          const used = (seen.get(color) ?? 0) + 1
          seen.set(color, used)
          if (used > (allowed[color] ?? 0)) {
            context.report({ node, messageId: 'unauthorized', data: { color } })
          }
        }
      }
      for (const [color, count] of Object.entries(allowed)) {
        const used = seen.get(color) ?? 0
        if (used < count) {
          context.report({
            node: program,
            messageId: 'stale',
            data: { color, allowed: String(count), used: String(used) }
          })
        }
      }
    }

    return {
      Literal(node) {
        if (typeof node.value === 'string' && !isReference(node)) strings.push(node)
      },
      TemplateLiteral(node) {
        if (!isReference(node)) strings.push(node)
      },
      Property(node) {
        if (node.parent.type === 'ObjectExpression') receive(keyName(node.key), node.value)
      },
      JSXAttribute(node) {
        const name = keyName(node.name)
        if (!NOT_A_COLOR_ATTRIBUTE.test(name)) receive(name, node.value)
      },
      VariableDeclarator(node) {
        const name = keyName(node.id)
        if (name && COLOR_HOLDER.test(name)) receive('tint', node.init)
      },
      AssignmentExpression(node) {
        if (node.left.type === 'MemberExpression') receive(keyName(node.left.property), node.right)
      },
      CallExpression(node) {
        const [first, second] = node.arguments
        const method = keyName(node.callee.property)
        if (method === 'setProperty' || method === 'setAttribute') receive(keyName(first), second)
        if (method === 'addColorStop') receive('color', second)
      },
      'Program:exit': report
    }
  }
}

/**
 * Design System Lock: the one place that decides what a static color is.
 *
 * `findStaticColors` reads text (a string of a component, a stylesheet) and
 * `noStaticColor` is the ESLint rule that feeds it the string literals of the
 * AST. Comments, regexes and test fixtures never reach it, so `#386` in a
 * comment is not a color. Runtime values (`service.color`, `store.primary_color`,
 * `` `${style.accent}55` ``) are not literals and are never reported.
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
  `(?:--color-|\\bcolors\\.)((?:${TAILWIND_PALETTE})[-.]\\d{2,3})(?![\\w-])`,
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
const normalize = (color) =>
  color
    .toLowerCase()
    .replace(/[\s_]+/g, ' ')
    .replace(/ ?([(),/]) ?/g, '$1')

/**
 * Static colors written in `text`, normalized, one entry per occurrence.
 *
 * - `cssValue`: the text is known to be a color value (style property, SVG
 *   attribute), so CSS names such as `red` count too.
 * - `themeColors`: Tailwind palette names remapped by the active theme.
 */
export const findStaticColors = (text, { cssValue = false, themeColors = new Set() } = {}) => {
  const found = []
  const add = (color) => {
    if (!isOpaqueWhite(color)) found.push(color)
  }

  const isWholeValue = /^\s*#[0-9a-f]{3,8}\s*$/i.test(text)
  for (const match of text.matchAll(HEX)) {
    const isNumberLike = match[1].length <= 4 || /^\d+$/.test(match[1])
    if (text.slice(0, match.index).endsWith('url(')) continue
    if (isNumberLike && !cssValue && !isWholeValue && !CSS_SYNTAX.test(text)) continue
    add(normalize(match[0]))
  }
  for (const [color] of text.matchAll(COLOR_FUNCTION)) add(normalize(color))
  for (const [utility, name] of text.matchAll(PALETTE_CLASS)) {
    if (!themeColors.has(name)) add(normalize(utility))
  }
  for (const [utility] of text.matchAll(WHITE_ALPHA_CLASS)) add(normalize(utility))
  for (const [, name] of text.matchAll(PALETTE_REFERENCE)) {
    if (!themeColors.has(name.replace('.', '-'))) add(normalize(name.replace('.', '-')))
  }
  const valuesWithNames = cssValue
    ? [text]
    : [
        ...[...text.matchAll(ARBITRARY_VALUE)].map(([, value]) => value.replaceAll('_', ' ')),
        ...[...text.replace(/\[[^\s\]]*\]/g, ' ').matchAll(GRADIENT_VALUE)].map(
          ([, value]) => value
        )
      ]
  for (const value of valuesWithNames) {
    // Function names, custom properties and url() are not color names.
    const words = value.replace(/url\([^)]*\)|--[\w-]+|#[0-9a-f]+/gi, ' ').match(/[a-z-]+/gi) ?? []
    for (const word of words) {
      if (CSS_COLOR_NAMES.has(word.toLowerCase())) add(word.toLowerCase())
    }
  }
  return found
}

const COLOR_PROPERTY =
  /^(--.*|.*color|background|backgroundImage|border(Top|Right|Bottom|Left|Block|Inline)?|outline|fill|stroke|boxShadow|textShadow|filter|backdropFilter|textDecoration|columnRule)$/i
const NOT_A_COLOR_ATTRIBUTE = /^(href|to|id|htmlFor|key|xlinkHref|aria-.*|data-.*)$/
const SELECTOR_CALL = /^(querySelector|querySelectorAll|closest|matches|getElementById|locator)$/

const keyName = (node) => {
  if (!node) return undefined
  if (node.type === 'Identifier' || node.type === 'JSXIdentifier') return node.name
  if (node.type === 'Literal') return String(node.value)
  if (node.type === 'JSXNamespacedName') return `${node.namespace.name}:${node.name.name}`
  return undefined
}

/** Name of the property, attribute or assignment target that receives the string. */
const receiverOf = (node) => {
  let child = node
  let parent = node.parent
  while (parent) {
    switch (parent.type) {
      case 'ConditionalExpression':
        if (parent.test === child) return {}
        break
      case 'LogicalExpression':
      case 'TemplateLiteral':
      case 'TSAsExpression':
      case 'TSSatisfiesExpression':
      case 'TSNonNullExpression':
      case 'JSXExpressionContainer':
        break
      case 'BinaryExpression':
        if (parent.operator !== '+') return {}
        break
      case 'Property':
        return parent.value === child ? { property: keyName(parent.key) } : {}
      case 'JSXAttribute':
        return { attribute: keyName(parent.name) }
      case 'AssignmentExpression':
        return parent.right === child && parent.left.type === 'MemberExpression'
          ? { property: keyName(parent.left.property) }
          : {}
      case 'CallExpression': {
        const method = keyName(parent.callee.property ?? parent.callee)
        if (method === 'setProperty') return { property: keyName(parent.arguments[0]) }
        return { method }
      }
      default:
        return {}
    }
    child = parent
    parent = parent.parent
  }
  return {}
}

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
    const seen = new Map()

    const check = (node, text) => {
      const { property, attribute, method } = receiverOf(node)
      if (attribute && NOT_A_COLOR_ATTRIBUTE.test(attribute)) return
      // Only links: `{ from, to }` in an object can be the two ends of a gradient.
      if (property === 'href' || property === 'xlinkHref') return
      if (method && SELECTOR_CALL.test(method)) return
      const cssValue = COLOR_PROPERTY.test(property ?? attribute ?? '')
      for (const color of findStaticColors(text, { cssValue, themeColors: theme })) {
        const used = (seen.get(color) ?? 0) + 1
        seen.set(color, used)
        if (used > (allowed[color] ?? 0)) {
          context.report({ node, messageId: 'unauthorized', data: { color } })
        }
      }
    }

    return {
      Literal(node) {
        if (typeof node.value === 'string') check(node, node.value)
      },
      TemplateElement(node) {
        check(node, node.value.cooked ?? node.value.raw)
      },
      'Program:exit'(node) {
        for (const [color, count] of Object.entries(allowed)) {
          const used = seen.get(color) ?? 0
          if (used < count) {
            context.report({
              node,
              messageId: 'stale',
              data: { color, allowed: String(count), used: String(used) }
            })
          }
        }
      }
    }
  }
}

import assert from 'node:assert/strict'
import test from 'node:test'

import { reported } from './lint-snippet.mjs'
import { findSurfaceColors } from './surface-colors.mjs'

// What counts as an invented color, form by form. The repository scan and the
// approved palette are in design-lock.test.mjs.

const RULE = 'design-system/no-static-color'
const theme = { themeColors: new Set(['red-600']) }

for (const [name, code, expected] of [
  // 2026-12-26: a constant hid the name from the property that used it.
  [
    'a name in a constant used by a style',
    `const ACCENT = 'coral'; const a = <a style={{ color: ACCENT }} />`,
    ['coral']
  ],
  [
    'a name in a constant used by an SVG prop',
    `const LINE = 'coral'; const a = <path stroke={LINE} />`,
    ['coral']
  ],
  ['a constant named after a color', `export const cardBackground = 'coral'`, ['coral']],
  [
    'a name in a style map',
    `const T = { on: { ink: 'x', back: 'coral' } }; const a = <a style={{ background: T.on.back }} />`,
    ['coral']
  ],
  [
    'a name in a map read by a dynamic key',
    `const T = { on: 'coral', off: 'tomato' }; const a = (s) => <a style={{ background: T[s] }} />`,
    ['coral', 'tomato']
  ],
  [
    'a name in a list rendered with map',
    `const L = [{ c: 'coral' }]; const a = L.map((x) => <a style={{ color: x.c }} />)`,
    ['coral']
  ],
  [
    'a default prop',
    `const Dot = ({ shade = 'coral' }) => <i style={{ background: shade }} />`,
    ['coral']
  ],
  [
    'a name returned by a helper',
    `const pick = (on) => { if (on) return 'coral'; return token }; const a = <a style={{ color: pick(1) }} />`,
    ['coral']
  ],
  ['a color prop with another name', `<Icon tint="tomato" />`, ['tomato']],
  [
    'names in a gradient with interpolated parts',
    'const s = `linear-gradient(${d}, darkorange, ${x}, orangered)`',
    ['darkorange', 'orangered']
  ],
  ['a border shorthand in a constant', `const s = '1px solid coral'`, ['coral']],
  ['a logical border', `const s = { borderBlockStart: '1px solid coral' }`, ['coral']],
  ['a canvas fill', `ctx.fillStyle = 'coral'`, ['coral']],
  ['a canvas gradient stop', `g.addColorStop(0, 'coral')`, ['coral']],
  ['an attribute set by script', `el.setAttribute('fill', 'coral')`, ['coral']],
  ['CSS text in a string', `el.style.cssText = 'padding: 0; color: coral'`, ['coral']],
  [
    'markup in a string',
    `const a = <a dangerouslySetInnerHTML={{ __html: '<b style="color: coral">x</b>' }} />`,
    ['coral']
  ],
  ['Tailwind black read as a variable', `<a className="bg-(--color-black)" />`, ['black']]
]) {
  test(`TypeScript: rejects ${name}`, () => {
    assert.deepEqual(reported(RULE, code), expected)
  })
}

for (const [name, code] of [
  ['a union type', `type Tone = 'red' | 'gold'; const t: Tone = 'gold'`],
  ['a comparison', `const a = <a style={{ color: plan === 'gold' ? tokenA : tokenB }} />`],
  ['a key of a map of tokens', `const a = <a style={{ color: tones['red'] }} />`],
  ['an argument of an imported helper', `const a = <a style={{ color: colorOf('red') }} />`],
  [
    'data beside a color',
    `const T = [{ status: 'red', c: token }]; const a = T.map((x) => <a style={{ color: x.c }} title={x.status} />)`
  ],
  ['text, ids and links', `const a = <a id="gold" title="coral" to="/red">Orange</a>`],
  ['a constant that is not a color', `const plan = 'gold', next = 'violet'`],
  ['the color of a service', `const c = service.color; const a = <a style={{ background: c }} />`],
  [
    'the color of a merchant with a token as fallback',
    `const c = store.primary_color || colors2000s.orange.light; const a = <a style={{ color: c }} />`
  ]
]) {
  test(`TypeScript: accepts ${name}`, () => {
    assert.deepEqual(reported(RULE, code), [])
  })
}

for (const [name, file, content, expected] of [
  // 2026-12-26: reported by the reviewer of #394.
  ['a last declaration without semicolon', 'a.css', '.card { background-color: coral }', ['coral']],
  ['the same with semicolon', 'a.css', '.card { background-color: coral; }', ['coral']],
  ['a custom property', 'a.css', ':root{--x: coral}', ['coral']],
  ['a nested rule', 'a.css', '.a { .b { color: coral } }', ['coral']],
  ['a name inside a function', 'a.css', '.a { filter: drop-shadow(0 0 2px coral) }', ['coral']],
  ['a fallback', 'a.css', '.a { color: var(--x, coral) }', ['coral']],
  ['a gradient', 'a.css', '.a{background:linear-gradient(coral,tomato)}', ['coral', 'tomato']],
  [
    'hex and functions',
    'a.css',
    '.a{color:#abc;fill:hsl(22 91% 39%)}',
    ['#abc', 'hsl(22 91% 39%)']
  ],
  ['oklch', 'a.css', '.a{color:oklch(0.6 0.15 50)}', ['oklch(0.6 0.15 50)']],
  ['@apply outside the theme', 'a.css', '.a{@apply bg-purple-500}', ['bg-purple-500']],
  ['the Tailwind palette', 'a.css', '.a{color:var(--color-purple-500)}', ['purple-500']],
  ['SCSS', 'a.scss', '.a{color:coral}', ['coral']],
  ['an SVG fill', 'a.svg', '<svg><path fill="coral"/></svg>', ['coral']],
  ['an SVG stroke', 'a.svg', "<svg><path stroke='coral'/></svg>", ['coral']],
  ['an SVG stop', 'a.svg', '<stop stop-color="coral"/>', ['coral']],
  ['an SVG hex', 'a.svg', '<path fill="#bc4b09"/>', ['#bc4b09']],
  ['an SVG style attribute', 'a.svg', '<path style="fill:coral"/>', ['coral']],
  ['an SVG style element', 'a.svg', '<style>.a{fill:coral}</style>', ['coral']],
  ['an HTML style attribute', 'a.html', '<p style="color: coral">x</p>', ['coral']],
  ['an HTML theme color', 'a.html', '<meta name="theme-color" content="coral" />', ['coral']],
  ['a manifest', 'a.webmanifest', '{"theme_color":"coral"}', ['coral']]
]) {
  test(`${file}: rejects ${name}`, () => {
    assert.deepEqual(findSurfaceColors(file, content, theme), expected)
  })
}

for (const [name, file, content] of [
  ['comments', 'a.css', '/* color: coral; #bc4b09 */ .a { color: inherit }'],
  ['theme variables', 'a.css', '.a { color: var(--color-red-600); @apply text-red-600 }'],
  ['names that are not colors', 'a.css', '.gold { animation: gold 1s; font-family: "Red Hat" }'],
  ['white and keywords', 'a.css', '.a { color: white; background: transparent }'],
  ['text and ids', 'a.svg', '<svg id="red"><title>coral</title><use href="#fade"/></svg>'],
  ['currentColor', 'a.svg', '<path fill="currentColor" stroke="none" mask="url(#fade)"/>'],
  ['text', 'a.html', '<p title="coral">Color: el que elija tu negocio</p>'],
  ['data', 'a.json', '{"phone":"#123456 int. 4","plan":"gold"}']
]) {
  test(`${file}: accepts ${name}`, () => {
    assert.deepEqual(findSurfaceColors(file, content, theme), [])
  })
}

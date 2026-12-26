import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

import { findLowContrast } from './applied-contrast.mjs'

// A color can be a valid token and still be unreadable where it is applied.

const read = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8')
const stylesheet = read('index.css')
const analyze = (code, extra = {}) =>
  findLowContrast(
    new Map([
      ['theme/colors.ts', read('theme/colors.ts')],
      ...Object.entries(extra),
      [
        'a.tsx',
        `import { buttonStyles2000s, colors2000s, orangeCtaGradient } from './theme/colors'\n${code}`
      ]
    ]),
    stylesheet
  )
const lowIn = (code, extra) =>
  analyze(code, extra)
    .low.filter(({ file }) => file === 'a.tsx')
    .map(({ pair }) => pair)

const WHITE_ON_WARNING = '#ffffff on #eab308 = 1.92'

for (const [name, code, expected, extra] of [
  [
    'two tokens in a style',
    `const A = () => <button style={{ background: colors2000s.status.warning.light, color: colors2000s.surface.white }}>x</button>`,
    [`<button> ${WHITE_ON_WARNING}`]
  ],
  [
    'two tokens through a constant',
    `const s = { background: colors2000s.status.warning.light, color: colors2000s.surface.white }; const A = () => <p style={s}>x</p>`,
    [`style object ${WHITE_ON_WARNING}`, `<p> ${WHITE_ON_WARNING}`]
  ],
  [
    'two tokens of another file',
    `import { s } from './styles'; const A = () => <p style={s}>x</p>`,
    [`<p> ${WHITE_ON_WARNING}`],
    {
      'styles.ts': `import { colors2000s as c } from './theme/colors'; export const s = { background: c.status.warning.light, color: c.surface.white }`
    }
  ],
  [
    'an override of a shared button style',
    `const A = () => <button style={{ ...buttonStyles2000s.default, color: colors2000s.status.warning.light }}>x</button>`,
    ['<button> #eab308 on #f5f5f5>#ebebeb = 1.61']
  ],
  [
    'one branch of a conditional',
    `const A = ({ on }) => <p style={{ background: on ? colors2000s.status.warning.light : colors2000s.text.primary, color: colors2000s.surface.white }}>x</p>`,
    [`<p> ${WHITE_ON_WARNING}`]
  ],
  [
    'theme classes',
    `const A = () => <p className="p-2 bg-white text-gray-400">x</p>`,
    ['<p> #99a1af on #ffffff = 2.60']
  ],
  [
    'a hover state',
    `const A = () => <p className="bg-white text-foreground hover:text-gray-400">x</p>`,
    ['<p>:hover #99a1af on #ffffff = 2.60']
  ],
  [
    'a class with its own opacity',
    `const A = () => <p className="bg-white text-black/50">x</p>;\nconst B = () => <p className="bg-white text-black/[0.5]">x</p>`,
    ['<p> #000000/0.5 on #ffffff = 3.98', '<p> #000000/0.5 on #ffffff = 3.98']
  ],
  [
    'text with no background in its file, over white',
    `const A = () => <p style={{ color: colors2000s.text.disabled }}>x</p>; const B = () => <Panel><p className="text-primary">x</p></Panel>`,
    ['<p> #b0b0b0 on #ffffff = 2.17', '<p> #ff8c42 on #ffffff = 2.31']
  ],
  [
    'the brand pair inside a translucent container',
    `const A = () => <div className="opacity-60"><button style={buttonStyles2000s.selected}>x</button></div>`,
    ['<button> #ffffff on #ffba8e>#f0b27a at 0.6 = 1.66']
  ],
  [
    'a background that fades with its text',
    `const A = () => <p style={{ background: colors2000s.status.info.accent, color: colors2000s.surface.white, opacity: 0.8 }}>x</p>`,
    ['<p> #ffffff on #4a71e0 at 0.8 = 4.42']
  ],
  [
    'a state of the group or of an attribute',
    `const A = () => <p className="bg-white text-foreground group-hover:text-gray-400 aria-selected:text-gray-400">x</p>`,
    ['<p>:group-hover #99a1af on #ffffff = 2.60', '<p>:aria-selected #99a1af on #ffffff = 2.60']
  ],
  [
    'the brand pair with less opacity',
    `const A = () => <p style={{ ...buttonStyles2000s.selected, opacity: 0.8 }}>x</p>`,
    ['<p> #ffffff on #ffa368>#eb984e at 0.8 = 1.96']
  ],
  [
    'a color for the enabled state only',
    `const A = () => <button className="bg-white not-disabled:text-primary">x</button>`,
    ['<button>:not-disabled #ff8c42 on #ffffff = 2.31']
  ],
  [
    'only one end of the brand ramp as a flat fill',
    `const A = () => <p style={{ background: colors2000s.orange.light, color: colors2000s.surface.white }}>x</p>`,
    ['<p> #ffffff on #ff8c42 = 2.31']
  ],
  [
    'text over the background of its container',
    `const A = () => <div style={{ background: orangeCtaGradient }}><p style={{ color: colors2000s.text.primary }}>x</p></div>`,
    ['<p> #404040 on #ff8c42>#e67e22 = 3.64']
  ]
]) {
  test(`rejects ${name}`, () => {
    assert.deepEqual(lowIn(code, extra), expected)
  })
}

for (const [name, code] of [
  ['the approved pair', `const A = () => <button style={buttonStyles2000s.selected}>x</button>`],
  [
    'the approved pair by class',
    `const A = () => <i className="text-white" style={{ background: orangeCtaGradient }}>x</i>`
  ],
  [
    'selected and unselected, each with its own text',
    `const A = ({ on }) => <button style={{ background: on ? orangeCtaGradient : colors2000s.surface.white, color: on ? colors2000s.surface.white : colors2000s.text.primary }}>x</button>`
  ],
  [
    'a state computed in a constant',
    `const A = ({ day, today }) => { const on = day !== null && day.id === today; return <button style={{ background: on ? orangeCtaGradient : colors2000s.surface.white, color: on ? colors2000s.surface.white : colors2000s.text.primary }}>x</button> }`
  ],
  [
    'shared styles by state',
    `const A = ({ on }) => <button style={on ? buttonStyles2000s.selected : buttonStyles2000s.default}>x</button>`
  ],
  [
    'every state of an appointment',
    `const A = ({ s }) => { const t = colors2000s.appointmentStatus[s]; return <p style={{ background: t.background, color: t.text }}>x</p> }`
  ],
  [
    'the state of a disabled control',
    `const A = () => <button disabled className="bg-white text-foreground disabled:text-gray-400">x</button>`
  ],
  [
    'a size that shares the text- prefix',
    `const A = () => <p className="bg-white text-sm text-[10px]">x</p>`
  ]
]) {
  test(`accepts ${name}`, () => {
    assert.deepEqual(lowIn(code), [])
    assert.deepEqual(analyze(code).unreadable, [])
  })
}

test('white text whose background is in another file is reported as unreadable', () => {
  const code = `const A = () => <Banner><p className="text-white">x</p></Banner>`
  assert.deepEqual(lowIn(code), [])
  assert.deepEqual(analyze(code).unreadable, [{ file: 'a.tsx', line: 2, pair: '<p>' }])
})

test('a color only known at runtime is reported as unreadable, not as correct', () => {
  const code = `const A = ({ service }) => <p style={{ background: service.color, color: colors2000s.surface.white }}>x</p>`
  assert.deepEqual(lowIn(code), [])
  assert.deepEqual(analyze(code).unreadable, [{ file: 'a.tsx', line: 2, pair: '<p>' }])
})

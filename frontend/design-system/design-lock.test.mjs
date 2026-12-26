import assert from 'node:assert/strict'
import { existsSync, globSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import tsParser from '@typescript-eslint/parser'
import { ESLint, Linter } from 'eslint'

import { approvedPalette } from './approved-palette.mjs'
import { colorExceptionGroups, staticSurfaceExceptions } from './color-exceptions.mjs'
import { allowedByFile, designLockConfigs, RULE_ID, themeColors } from './lock-config.mjs'
import { findStaticColors } from './static-color-rule.mjs'
import * as tokens from '../src/theme/colors.ts'

const { buttonStyles2000s, colors2000s, orangeCtaGradient } = tokens

// Design System Lock (DESIGN.md). Runs in `npm run check`, so it gates the
// pre-commit hook and the `standards` job of CI.
//
// 2026-12-26: Agenda shipped its own orange (#BC4B09 to #A53C06, #386) with
// every check green. These tests make that class of change fail.

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (file) => readFileSync(join(root, file), 'utf8')
const languageOptions = {
  parser: tsParser,
  parserOptions: { ecmaVersion: 2023, sourceType: 'module', ecmaFeatures: { jsx: true } }
}

/** Colors the lock reports for a snippet placed in `file`. */
const reported = (code, file = 'src/presentation/components/Example.tsx') =>
  new Linter({ cwd: root })
    .verify(code, [{ files: ['**/*.{ts,tsx}'], languageOptions }, ...designLockConfigs], {
      filename: join(root, file)
    })
    .map(({ ruleId, message }) => {
      assert.equal(ruleId, RULE_ID, message)
      return /"([^"]+)"/.exec(message)[1]
    })

test('two colors with the same digits are not the same color', () => {
  assert.notDeepEqual(findStaticColors('rgb(142 51 5)'), findStaticColors('rgb(14 25 15)'))
})

test('the approved Shifty brand ramp and its white text do not change', () => {
  assert.equal(colors2000s.orange.light, '#ff8c42')
  assert.equal(colors2000s.orange.dark, '#e67e22')
  assert.equal(colors2000s.text.onOrangeSelection, '#ffffff')
  assert.equal(orangeCtaGradient, 'linear-gradient(180deg, #ff8c42 0%, #e67e22 100%)')
  assert.equal(buttonStyles2000s.selected.background, orangeCtaGradient)
  assert.equal(buttonStyles2000s.selected.color, '#ffffff')
})

// Without this, a screen-specific orange written inside colors.ts would pass:
// it is a token, and a dark orange even meets AA.
test('colors.ts exports exactly the approved palette', () => {
  assert.deepEqual({ ...tokens }, approvedPalette)
})

for (const [name, code, expected] of [
  [
    'the removed Agenda orange',
    `const s = { background: 'linear-gradient(180deg, #BC4B09 0%, #A53C06 100%)' }`,
    ['#bc4b09', '#a53c06']
  ],
  ['an invented hex in a style', `<a style={{ color: '#7c3aed' }} />`, ['#7c3aed']],
  ['a copy of a token value', `<a style={{ color: '#e67e22' }} />`, ['#e67e22']],
  ['a hex passed to a helper', `box('#123456')`, ['#123456']],
  ['a hex inside a template', 'const s = `1px solid #abc`', ['#abc']],
  ['rgb()', `const s = { color: 'rgb(188, 75, 9)' }`, ['rgb(188,75,9)']],
  ['modern rgb with alpha', `const s = 'rgb(188 75 9 / 50%)'`, ['rgb(188 75 9/50%)']],
  ['rgba() with a dynamic alpha', 'const s = `rgba(188, 75, 9, ${alpha})`', ['rgba(188,75,9,']],
  [
    'both ends of a gradient held in an object',
    `const ramp = { from: '#bc4b09', to: '#a53c06' }`,
    ['#bc4b09', '#a53c06']
  ],
  ['hsl()', `const s = 'hsl(22 91% 39%)'`, ['hsl(22 91% 39%)']],
  ['oklch()', `const s = 'oklch(0.6 0.15 50)'`, ['oklch(0.6 0.15 50)']],
  ['a CSS color name', `<a style={{ background: 'orangered' }} />`, ['orangered']],
  ['a name in one branch', `<a style={{ color: on ? 'tomato' : token }} />`, ['tomato']],
  ['a name assigned to a node', `el.style.color = 'red'`, ['red']],
  ['a name set as a variable', `el.style.setProperty('--brand-fill', 'red')`, ['red']],
  ['inline SVG', `<path fill="#bc4b09" stroke="red" />`, ['#bc4b09', 'red']],
  ['an arbitrary Tailwind hex', `<a className="hover:bg-[#bc4b09]" />`, ['#bc4b09']],
  ['an arbitrary Tailwind rgb', `<a className="bg-[rgb(188_75_9)]" />`, ['rgb(188 75 9)']],
  ['an arbitrary Tailwind name', `<a className="text-[red]" />`, ['red']],
  ['an arbitrary property', `<a className="[color:tomato]" />`, ['tomato']],
  ['a palette class outside the theme', `<a className="bg-purple-500" />`, ['bg-purple-500']],
  [
    'a class built in a template',
    '<a className={`p-2 ${x} text-sky-700/50`} />',
    ['text-sky-700/50']
  ],
  [
    'names in a gradient held by a constant',
    `const s = 'linear-gradient(180deg, darkorange 0%, orangered)'`,
    ['darkorange', 'orangered']
  ],
  [
    'names inside a compound arbitrary value',
    `<a className="bg-[linear-gradient(180deg,tomato,red)] shadow-[0_0_4px_red]" />`,
    ['tomato', 'red', 'red']
  ],
  [
    'the Tailwind palette read as a variable',
    `<a className="bg-(--color-purple-500) text-[theme(colors.sky.500)]" />`,
    ['purple-500', 'sky-500']
  ]
]) {
  test(`rejects ${name}`, () => {
    assert.deepEqual(reported(code), expected)
  })
}

for (const [name, code] of [
  [
    'a canonical token',
    `<a style={{ background: orangeCtaGradient, color: colors2000s.text.primary }} />`
  ],
  ['the configured color of a service', `<a style={{ borderColor: service.color }} />`],
  ['a tint of a configured color', '<a style={{ background: `${service.color}22` }} />'],
  ['a computed color', 'const s = `rgba(${toRgb(theme.fill).join(", ")}, 0.25)`'],
  ['theme variables', `<a className="outline-[var(--color-brand-accent)] bg-primary" />`],
  [
    'a palette class remapped by the theme',
    `<a className="text-red-600 bg-white fill-(--color-red-600)" />`
  ],
  ['opaque white', `<a style={{ background: 'white', color: '#ffffff' }} />`],
  ['keywords', `<a style={{ background: 'transparent', color: 'currentColor' }} />`],
  ['comments', `// review of #386\n/* #bc4b09 */\nconst a = 1`],
  [
    'ids, anchors and numbers',
    `<a href="#fade" id="#123" title="Turno #123" aria-label="Pedido #123456" />`
  ],
  ['anchors in objects', `const link = { href: '#fade' }`],
  ['selectors and SVG references', `document.querySelector('#abc'); const s = 'url(#fade)'`],
  ['words that are also color names', `const label = 'red de contactos', plan = 'gold'`],
  ['sizes in arbitrary classes', `<a className="text-[10px] stroke-[3px] border-l-[6px]" />`]
]) {
  test(`accepts ${name}`, () => {
    assert.deepEqual(reported(code), [])
  })
}

test('an exception covers an exact color and count, never the whole file', () => {
  const file = 'src/presentation/components/legacy/Icon2000s.tsx'
  assert.ok(allowedByFile[file]['#c85a0f'])
  assert.ok(reported(`const a = '#bc4b09'`, file).includes('#bc4b09'))
  const twice = reported(`const a = ['#c85a0f', '#c85a0f']`, file)
  assert.equal(twice.filter((color) => color === '#c85a0f').length, 1)
})

test('src has no unauthorized or stale color, even behind eslint-disable', async () => {
  const eslint = new ESLint({
    cwd: root,
    overrideConfigFile: true,
    allowInlineConfig: false,
    overrideConfig: [{ files: ['src/**/*.{ts,tsx,js,jsx}'], languageOptions }, ...designLockConfigs]
  })
  const results = await eslint.lintFiles(['src/**/*.{ts,tsx,js,jsx}'])
  assert.ok(results.length > 300, `only ${results.length} files were checked`)
  const problems = results.flatMap(({ filePath, messages }) =>
    messages.map(({ line, message }) => `${filePath.slice(root.length)}:${line} ${message}`)
  )
  assert.deepEqual(problems, [])
})

test('every exception names an existing file and its reason', () => {
  for (const { kind, reason, files } of colorExceptionGroups) {
    assert.match(kind, /^(data|debt)$/)
    assert.ok(reason.length > 40, `explain why: "${reason}"`)
    for (const file of Object.keys(files)) {
      assert.ok(existsSync(join(root, file)), `${file} does not exist: remove its exception`)
    }
  }
})

test('Tailwind does not turn the forbidden examples of the lock into CSS', () => {
  const css = read('src/index.css')
  for (const source of ['../design-system', '../DESIGN.md']) {
    assert.ok(css.includes(`@source not '${source}';`), source)
  }
})

test('stylesheets, HTML shells and the manifest only repeat canonical values', () => {
  const canonical = new Set(
    [...read('src/theme/colors.ts').matchAll(/#[0-9a-f]{6}\b/gi)].map(([hex]) => hex.toLowerCase())
  )
  const theme = { themeColors: new Set(themeColors) }
  const files = globSync('{src/**/*.{css,svg},*.html,public/*.{webmanifest,svg}}', {
    cwd: root
  }).map((file) => file.replaceAll('\\', '/'))
  assert.ok(files.includes('src/index.css') && files.includes('public/manifest.webmanifest'))
  for (const file of files) {
    const content = read(file).replace(/\/\*[\s\S]*?\*\//g, '')
    // `prop: value` pairs of CSS: the only place where a color name is a color.
    const names = file.endsWith('.css')
      ? [...content.matchAll(/[\w-]+\s*:\s*([^;{}]+);/g)].flatMap(([, value]) =>
          findStaticColors(value.replace(/#[0-9a-f]+|\w+\([^)]*\)/gi, ' '), { cssValue: true })
        )
      : []
    const unauthorized = [...findStaticColors(content, theme), ...names].filter(
      (color) => !canonical.has(color)
    )
    assert.deepEqual(unauthorized, staticSurfaceExceptions[file] ?? [], file)
  }
})

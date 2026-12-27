import { readFileSync } from 'node:fs'

import { colorExceptionGroups } from './color-exceptions.mjs'
import { noStaticColor } from './static-color-rule.mjs'

export const RULE_ID = 'design-system/no-static-color'
/** The only TypeScript file where a color may be written. */
export const TOKEN_SOURCE = 'src/theme/colors.ts'

const stylesheet = readFileSync(new URL('../src/index.css', import.meta.url), 'utf8')
// Palette names such as `red-600` that `@theme` remaps to a canonical token. Only
// real declarations of that block count, not a comment that mentions one.
const activeTheme = /@theme\s*\{([^}]*)\}/.exec(stylesheet.replace(/\/\*[\s\S]*?\*\//g, ''))[1]
export const themeColors = [...activeTheme.matchAll(/--color-([a-z]+-\d+)\s*:/g)].map(
  ([, name]) => name
)

/** Authorized occurrences per file, `{ file: { color: count } }`. */
export const allowedByFile = {}
for (const { files } of colorExceptionGroups) {
  for (const [file, colors] of Object.entries(files)) {
    const allowed = (allowedByFile[file] ??= {})
    for (const [color, count] of Object.entries(colors)) {
      allowed[color] = (allowed[color] ?? 0) + count
    }
  }
}

const withExceptions = (allowed) => ({ [RULE_ID]: ['error', { allowed, themeColors }] })

/** ESLint blocks of the lock; `eslint.config.mjs` and the lock test share them. */
export const designLockConfigs = [
  {
    files: ['src/**/*.{ts,tsx,mts,cts,js,jsx,mjs,cjs}'],
    ignores: ['src/**/*.test.{ts,tsx}', 'src/test/**', TOKEN_SOURCE],
    plugins: { 'design-system': { rules: { 'no-static-color': noStaticColor } } },
    rules: withExceptions({})
  },
  ...Object.entries(allowedByFile).map(([file, colors]) => ({
    files: [file],
    rules: withExceptions(colors)
  }))
]

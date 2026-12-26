import { readFileSync } from 'node:fs'

import { colorExceptionGroups } from './color-exceptions.mjs'
import { noStaticColor } from './static-color-rule.mjs'

export const RULE_ID = 'design-system/no-static-color'
/** The only TypeScript file where a color may be written. */
export const TOKEN_SOURCE = 'src/theme/colors.ts'

const activeTheme = readFileSync(new URL('../src/index.css', import.meta.url), 'utf8')
// Palette names such as `red-600` that `@theme` remaps to a canonical token.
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
    files: ['src/**/*.{ts,tsx,js,jsx}'],
    ignores: ['src/**/*.test.{ts,tsx,js,jsx}', 'src/test/**', TOKEN_SOURCE],
    plugins: { 'design-system': { rules: { 'no-static-color': noStaticColor } } },
    rules: withExceptions({})
  },
  ...Object.entries(allowedByFile).map(([file, colors]) => ({
    files: [file],
    rules: withExceptions(colors)
  }))
]

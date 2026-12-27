import assert from 'node:assert/strict'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

import tsParser from '@typescript-eslint/parser'
import { Linter } from 'eslint'

import { designLockConfigs } from './lock-config.mjs'

export const root = fileURLToPath(new URL('..', import.meta.url))
export const languageOptions = {
  parser: tsParser,
  parserOptions: { ecmaVersion: 2023, sourceType: 'module', ecmaFeatures: { jsx: true } }
}

/** What `ruleId` reports for a snippet placed in `file`: the quoted part of each message. */
export const reported = (ruleId, code, file = 'src/presentation/components/Example.tsx') =>
  new Linter({ cwd: root })
    .verify(code, [{ files: ['**/*.{ts,tsx}'], languageOptions }, ...designLockConfigs], {
      filename: join(root, file)
    })
    .filter((message) => {
      assert.ok(message.ruleId, message.message)
      return message.ruleId === ruleId
    })
    .map(({ message }) => /"([^"]+)"/.exec(message)[1])

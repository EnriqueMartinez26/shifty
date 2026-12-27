import assert from 'node:assert/strict'
import test from 'node:test'

import { contrastDebt, inactiveControls, unreadablePairs } from './contrast-debt.mjs'
import { compareWithBaseline, inventoryOf } from './contrast-inventory.mjs'
import { root } from './lint-snippet.mjs'

const mergeBaselines = (a, b) => {
  const merged = { ...a }
  for (const [file, pairs] of Object.entries(b)) merged[file] = { ...merged[file], ...pairs }
  return merged
}

test('src applies no new pair below AA, nor one that cannot be read', () => {
  const { fileCount, low, unreadable } = inventoryOf(root)
  assert.ok(fileCount > 300, `only ${fileCount} files were read`)
  assert.deepEqual(compareWithBaseline(low, mergeBaselines(contrastDebt, inactiveControls)), [])
  assert.deepEqual(compareWithBaseline(unreadable, unreadablePairs), [])
})

test('the baseline neither hides one more use nor keeps a fixed one', () => {
  const pair = '<p> #99a1af on #ffffff = 2.60'
  const found = [3, 9].map((line) => ({ file: 'src/A.tsx', line, pair }))
  assert.deepEqual(compareWithBaseline(found, { 'src/A.tsx': { [pair]: 2 } }), [])
  assert.deepEqual(compareWithBaseline(found, { 'src/A.tsx': { [pair]: 1 } }), [
    `src/A.tsx:3,9 ${pair} (1 known, 2 found)`
  ])
  assert.deepEqual(compareWithBaseline(found, {}).length, 1)
  assert.match(compareWithBaseline([], { 'src/A.tsx': { [pair]: 1 } })[0], /was fixed/)
})

test('the approved brand pair is not in the debt, and nothing there is called approved', () => {
  for (const pairs of Object.values(contrastDebt)) {
    for (const pair of Object.keys(pairs)) {
      assert.doesNotMatch(pair, /#ffffff on #ff8c42>#e67e22 =/)
    }
  }
})

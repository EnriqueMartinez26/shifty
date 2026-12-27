import assert from 'node:assert/strict'
import test from 'node:test'

import { findDesignDecisions, findGrowth, findPaletteChanges } from './design-debt.mjs'

const base = { 'src/Old.tsx': ['#c85a0f', '#c85a0f', 'text-gray-500'] }
const baseItemsOf = (file) => base[file] ?? []

test('an exception for what the base already had is accepted', () => {
  assert.deepEqual(
    findGrowth({ 'src/Old.tsx': { '#c85a0f': 2, 'text-gray-500': 1 } }, baseItemsOf),
    []
  )
})

test('less debt, or none, is accepted', () => {
  assert.deepEqual(findGrowth({ 'src/Old.tsx': { '#c85a0f': 1 } }, baseItemsOf), [])
  assert.deepEqual(findGrowth({}, baseItemsOf), [])
})

for (const [name, head] of [
  ['one more use of a tolerated color', { 'src/Old.tsx': { '#c85a0f': 3 } }],
  ['an invented color in a file with debt', { 'src/Old.tsx': { '#bc4b09': 1 } }],
  ['an exception for a new file', { 'src/New.tsx': { '#c85a0f': 1 } }]
]) {
  test(`${name} is growth, even when the list authorizes it`, () => {
    assert.equal(findGrowth(head, baseItemsOf).length, 1)
  })
}

test('the palette can lose a token, but not gain or change one', () => {
  const before = { orange: { light: '#ff8c42' }, old: '#111111' }
  assert.deepEqual(findPaletteChanges({ orange: { light: '#FF8C42' } }, before), [])
  assert.deepEqual(findPaletteChanges({ orange: { light: '#bc4b09' } }, before), [
    'orange.light: #ff8c42 -> #bc4b09'
  ])
  assert.deepEqual(findPaletteChanges({ agenda: '#bc4b09' }, before), ['agenda: (new) -> #bc4b09'])
})

test('the introduction of the lock can name colors the base used, not invent or change one', () => {
  const before = { orange: '#ff8c42' }
  const known = new Set(['#31834b'])
  assert.deepEqual(findPaletteChanges({ status: '#31834B' }, before, known), [])
  assert.equal(findPaletteChanges({ status: '#bc4b09' }, before, known).length, 1)
  assert.equal(findPaletteChanges({ orange: '#31834b' }, before, known).length, 1)
})

test('only a new row, adopted by the owner and about the design, is a decision', () => {
  const row = (id, who, where) => `| ${id} | 2027-01-02 | Un color. | Mateo | ${who} | ${where} |`
  const old = row('D-20261029-01', 'dueño (Enrique)', '`frontend/DESIGN.md`')
  const decisions = (...rows) => findDesignDecisions([old, ...rows].join('\n'), old)
  assert.deepEqual(decisions(), [])
  assert.deepEqual(decisions(row('D-20270102-01', 'pendiente', '`frontend/DESIGN.md`')), [])
  assert.deepEqual(decisions(row('D-20270102-01', 'dueño (Enrique)', '#400')), [])
  assert.deepEqual(decisions(row('D-20270102-01', 'dueño (Enrique)', '`frontend/DESIGN.md`')), [
    'D-20270102-01'
  ])
})

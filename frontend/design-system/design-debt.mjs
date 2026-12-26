/**
 * Compares the exceptions and the palette of this branch with the real base of
 * the pull request (`npm run design:debt`, DESIGN.md section 9).
 *
 * design-lock.test.mjs checks the code against lists that the same commit can
 * edit. This one does not trust them: it runs the detectors over the base
 * version of each file. An exception is legitimate only for what the base
 * already had; more than that is a design change, and needs a decision of the
 * product owner registered in docs/DECISIONES.md in the same pull request.
 */

const countOf = (items) => {
  const counts = new Map()
  for (const item of items) counts.set(item, (counts.get(item) ?? 0) + 1)
  return counts
}

/** Exceptions of `head` ({ file: { item: count } }) that the base code does not back. */
export const findGrowth = (head, baseItemsOf) =>
  Object.entries(head).flatMap(([file, allowed]) => {
    const inBase = countOf(baseItemsOf(file))
    return Object.entries(allowed)
      .filter(([item, count]) => count > (inBase.get(item) ?? 0))
      .map(([item, count]) => `${file}: "${item}" ${inBase.get(item) ?? 0} -> ${count}`)
  })

const flatten = (value, path = '') =>
  value !== null && typeof value === 'object'
    ? Object.entries(value).flatMap(([key, item]) => flatten(item, path ? `${path}.${key}` : key))
    : [[path, String(value).toLowerCase()]]

/**
 * Tokens that are new or have another value. Removing one is always fine.
 * `known`, only for the pull request that introduces the lock: colors the base
 * already used outside colors.ts, which that pull request moves into tokens.
 */
export const findPaletteChanges = (head, base, known = new Set()) => {
  const before = new Map(flatten(base))
  return flatten(head)
    .filter(([path, value]) => before.get(path) !== value)
    .filter(([path, value]) => before.has(path) || !known.has(value))
    .map(([path, value]) => `${path}: ${before.get(path) ?? '(new)'} -> ${value}`)
}

/** Ids of the rows of DECISIONES.md that are new, adopted by the owner and about the design. */
export const findDesignDecisions = (head, base) => {
  const previous = new Set(base.split(/\r?\n/))
  return head
    .split(/\r?\n/)
    .filter((line) => !previous.has(line) && line.includes('frontend/DESIGN.md'))
    .map((line) => line.split('|').map((cell) => cell.trim()))
    .filter((cells) => /^D-\d{8}-\d{2}$/.test(cells[1] ?? '') && /^dueño\b/.test(cells[5] ?? ''))
    .map((cells) => cells[1])
}

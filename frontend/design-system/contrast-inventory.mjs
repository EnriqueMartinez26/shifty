import { globSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

import { findLowContrast } from './applied-contrast.mjs'

const NOT_INTERFACE = /\.test\.tsx?$|\.d\.ts$|^test\//

/** `src` of `directory` as findLowContrast reads it: Map of path to text. */
const readSource = (directory) => {
  const src = join(directory, 'src')
  const paths = globSync('**/*.{ts,tsx}', { cwd: src })
    .map((path) => path.replaceAll('\\', '/'))
    .filter((path) => !NOT_INTERFACE.test(path))
    .sort()
  return new Map(paths.map((path) => [path, readFileSync(join(src, path), 'utf8')]))
}

/** Pairs below AA, and pairs that cannot be read, in the frontend at `directory`. */
export const inventoryOf = (directory) => {
  const files = readSource(directory)
  const { low, unreadable } = findLowContrast(
    files,
    readFileSync(join(directory, 'src/index.css'), 'utf8')
  )
  const withRoot = (found) => found.map((item) => ({ ...item, file: `src/${item.file}` }))
  return { fileCount: files.size, low: withRoot(low), unreadable: withRoot(unreadable) }
}

/** What was found and is not in `allowed` ({ file: { pair: count } }), or is there and is gone. */
export const compareWithBaseline = (found, allowed) => {
  const problems = []
  const lines = new Map()
  for (const { file, line, pair } of found) {
    const key = JSON.stringify([file, pair])
    lines.set(key, [...(lines.get(key) ?? []), line])
  }
  for (const [key, at] of lines) {
    const [file, pair] = JSON.parse(key)
    const expected = allowed[file]?.[pair] ?? 0
    if (at.length > expected) {
      problems.push(`${file}:${at.join(',')} ${pair} (${expected} known, ${at.length} found)`)
    }
  }
  for (const [file, pairs] of Object.entries(allowed)) {
    for (const [pair, expected] of Object.entries(pairs)) {
      const count = lines.get(JSON.stringify([file, pair]))?.length ?? 0
      if (count < expected) {
        problems.push(`${file} ${pair} was fixed: lower its count from ${expected} to ${count}`)
      }
    }
  }
  return problems
}

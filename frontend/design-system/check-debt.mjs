/** `npm run design:debt`: fails when this branch adds design debt to its base. */
import { execFileSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { extname, join } from 'node:path'
import { pathToFileURL } from 'node:url'

import { staticSurfaceExceptions } from './color-exceptions.mjs'
import { contrastDebt, inactiveControls, unreadablePairs } from './contrast-debt.mjs'
import { inventoryOf } from './contrast-inventory.mjs'
import { findDesignDecisions, findGrowth, findPaletteChanges } from './design-debt.mjs'
import { reported, root } from './lint-snippet.mjs'
import { allowedByFile, RULE_ID, themeColors, TOKEN_SOURCE } from './lock-config.mjs'
import { findStaticColors } from './static-color-rule.mjs'
import { findSurfaceColors } from './surface-colors.mjs'
import * as tokens from '../src/theme/colors.ts'

const DECISIONS = 'docs/DECISIONES.md'
const APPOINTMENT_STYLES = 'src/presentation/lib/appointmentStatusStyle.ts'
const git = (args, env = {}) =>
  execFileSync('git', args, {
    cwd: root,
    encoding: 'utf8',
    env: { ...process.env, ...env },
    maxBuffer: 64 * 1024 * 1024
  }).trim()

// An unknown base throws here: without it there is nothing to compare, and no pass.
const base = git([
  'rev-parse',
  '--verify',
  `${process.env.DESIGN_BASE_SHA || git(['merge-base', 'HEAD', 'origin/main'])}^{commit}`
])

const directory = mkdtempSync(join(tmpdir(), 'design-debt-'))
try {
  // Writes the frontend of the base without touching the index or the working tree.
  const index = { GIT_INDEX_FILE: join(directory, 'index') }
  git(['read-tree', `${base}:frontend`], index)
  const baseRoot = join(directory, 'frontend')
  const top = git(['rev-parse', '--show-toplevel'])
  execFileSync('git', ['checkout-index', '--all', `--prefix=${baseRoot.replaceAll('\\', '/')}/`], {
    cwd: top,
    env: { ...process.env, ...index }
  })

  const renamedFrom = new Map(
    git(['diff', '-M', '--diff-filter=R', '--name-status', '--relative', base])
      .split('\n')
      .filter(Boolean)
      .map((line) => line.split('\t').slice(1).reverse())
  )
  const inBase = (file) => renamedFrom.get(file) ?? file
  const readBase = (file) => {
    const path = join(baseRoot, inBase(file))
    return existsSync(path) ? readFileSync(path, 'utf8') : ''
  }

  const contrast = inventoryOf(baseRoot)
  const pairsOf = (found) => (file) =>
    found.filter((item) => item.file === inBase(file)).map(({ pair }) => pair)
  const surfaces = Object.fromEntries(
    Object.entries(staticSurfaceExceptions).map(([file, colors]) => [
      file,
      Object.fromEntries(
        colors.map((color) => [color, colors.filter((other) => other === color).length])
      )
    ])
  )

  const baseTokens = { ...(await import(pathToFileURL(join(baseRoot, TOKEN_SOURCE)).href)) }
  // Only the pull request that introduces the lock: the colors of the appointment
  // states already existed, in the style file, and it moves them into tokens.
  const isIntroduced = !existsSync(join(baseRoot, 'design-system/approved-palette.mjs'))
  const movedIntoTokens = isIntroduced ? findStaticColors(readBase(APPOINTMENT_STYLES)) : []

  const changes = {
    'color exceptions': findGrowth(allowedByFile, (file) =>
      reported(RULE_ID, readBase(file), `src/version-of-the-base${extname(file)}`)
    ),
    'exceptions of stylesheets, HTML and manifest': findGrowth(surfaces, (file) =>
      findSurfaceColors(file, readBase(file), { themeColors: new Set(themeColors) })
    ),
    'pairs below AA': findGrowth(contrastDebt, pairsOf(contrast.low)),
    'pairs of disabled controls': findGrowth(inactiveControls, pairsOf(contrast.low)),
    'pairs that cannot be read': findGrowth(unreadablePairs, pairsOf(contrast.unreadable)),
    palette: findPaletteChanges({ ...tokens }, baseTokens, new Set(movedIntoTokens))
  }
  const grown = Object.entries(changes).filter(([, items]) => items.length > 0)
  for (const [name, items] of grown) {
    console.log(`New in ${name}, compared with ${base}:\n  ${items.join('\n  ')}`)
  }

  const decisions = findDesignDecisions(
    readFileSync(join(root, '..', DECISIONS), 'utf8'),
    git(['show', `${base}:${DECISIONS}`])
  )
  if (grown.length === 0) {
    console.log(`No design debt or palette change compared with ${base}.`)
  } else if (decisions.length > 0) {
    console.log(
      `Backed by ${decisions.join(', ')}. The reviewer checks that it covers all of this.`
    )
  } else {
    console.log(`No new decision of the owner in ${DECISIONS} backs it (frontend/DESIGN.md, 8).`)
    process.exitCode = 1
  }
} finally {
  rmSync(directory, { recursive: true, force: true })
}

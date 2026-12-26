import ts from 'typescript'

import { isOpaque, measure, toHex } from './css-color.mjs'
import {
  chain,
  createStaticValues,
  HOLE,
  isFunction,
  merge,
  readMember,
  UNKNOWN,
  unwrap
} from './static-values.mjs'
import { createTheme, STATES } from './tailwind-colors.mjs'

const AA_NORMAL = 4.5
/** D-20261029-01: this exact pair, at full opacity. It is not AA and no other pair enters here. */
const isApprovedException = (text, stops, opacity) =>
  toHex(text) === '#ffffff' &&
  text[3] === 1 &&
  opacity === 1 &&
  stops.map(({ background }) => background).join() === '#ff8c42,#e67e22'

const STYLE_KEYS = ['background', 'backgroundColor', 'color', 'opacity']
const FORM_TAGS = new Set(['input', 'textarea', 'select', 'option'])
const KEEPS_PARENT = /^(inherit|currentcolor)$/i
const MAX_COMBINATIONS = 400
/** Outside any element: no text color, no background. */
const PAGE = [{ when: {}, text: undefined, background: [], opacity: 1 }]

const attributeOf = (element, name) =>
  unwrap(
    element.attributes.properties.find(
      (attribute) => ts.isJsxAttribute(attribute) && attribute.name.getText() === name
    )?.initializer
  )

const isMarkup = (expression) => {
  const node = unwrap(expression)
  if (!node || node.kind === ts.SyntaxKind.NullKeyword) return true
  if (ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node) || ts.isJsxFragment(node)) {
    return true
  }
  if (ts.isConditionalExpression(node)) return isMarkup(node.whenTrue) && isMarkup(node.whenFalse)
  if (ts.isBinaryExpression(node)) return isMarkup(node.right)
  return ts.isCallExpression(node) && /\.map$/.test(node.expression.getText())
}
const hasText = (node) =>
  ts.isJsxElement(node) &&
  node.children.some((child) =>
    ts.isJsxText(child) ? child.text.trim() !== '' : ts.isJsxExpression(child) && !isMarkup(child)
  )

/**
 * Text and background pairs below AA that the components apply, whatever the
 * origin of their colors: two valid tokens can also be unreadable together.
 *
 * Reads `style` and `className` of each element, with its opacity and the
 * nearest background of its own file. `files`: Map of path from src to text.
 *
 * Returns `{ low, unreadable }`, each one `[{ file, line, pair }]`.
 */
export const findLowContrast = (files, stylesheet) => {
  const { readBackground, readClasses, readColor } = createTheme(stylesheet)
  const { decide, evaluate, moduleOf } = createStaticValues(files)
  const low = new Map()
  const unreadable = new Map()

  const place = (node) => {
    const source = node.getSourceFile()
    const { line } = source.getLineAndCharacterOfPosition(node.getStart())
    return { file: source.fileName, line: line + 1 }
  }

  const check = (node, label, { text, background, opacity }) => {
    const stops = measure(text, background, opacity)
    const worst = Math.min(...stops.map(({ ratio }) => ratio))
    if (worst >= AA_NORMAL || isApprovedException(text, stops, opacity)) return
    const alpha = text[3] < 1 ? `/${text[3]}` : ''
    const surface = [...new Set(stops.map((stop) => stop.background))].join('>')
    const faded = opacity < 1 ? ` at ${opacity}` : ''
    const pair = `${label} ${toHex(text)}${alpha} on ${surface}${faded} = ${worst.toFixed(2)}`
    const { file, line } = place(node)
    low.set(`${file}:${line} ${pair}`, { file, line, pair })
  }

  const styleOf = (values, classes, state) => {
    const [background, backgroundColor, color, opacity] = values
    const fromClass = readClasses(classes, state)
    const fill = backgroundColor.kind === 'absent' ? background : backgroundColor
    const read = (value, fallback, parse) => {
      if (value.kind === 'absent') return fallback
      if (value.kind !== 'literal' || String(value.value).includes(HOLE)) return null
      return parse(String(value.value))
    }
    return {
      changes: fromClass.changes,
      background: read(fill, fromClass.background, readBackground),
      text: read(color, fromClass.text, (value) =>
        KEEPS_PARENT.test(value) ? undefined : readColor(value)
      ),
      opacity: opacity.kind === 'literal' ? Number(opacity.value) : (fromClass.opacity ?? 1)
    }
  }

  /** What the element itself declares, one entry per combination of its conditions and state. */
  const ownStyles = (element) => {
    const style = attributeOf(element, 'style')
    const className = attributeOf(element, 'className')
    const styles = style ? evaluate(style) : [{ when: {}, value: { kind: 'object', parts: [] } }]
    const classes = className ? evaluate(className) : [{ when: {}, value: { kind: 'absent' } }]
    const combinations = STYLE_KEYS.reduce(
      (alternatives, key) =>
        alternatives
          .flatMap(({ when, object, values }) =>
            (object.kind === 'absent' ? [{ when: {}, value: object }] : readMember(object, key))
              .map((next) => ({
                when: merge(when, next.when),
                object,
                values: [...values, next.value]
              }))
              .filter((next) => next.when)
          )
          .slice(0, MAX_COMBINATIONS),
      styles.map(({ when, value }) => ({ when, object: value, values: [] }))
    )
    const own = combinations.flatMap(({ when, values }) =>
      classes.flatMap((alternative) => {
        const both = merge(when, alternative.when)
        if (!both) return []
        const text = alternative.value.kind === 'literal' ? String(alternative.value.value) : ''
        const readable = text
          .split(/\s+/)
          .filter((token) => !token.includes(HOLE))
          .join(' ')
        return STATES.map((state) => ({ when: both, state, ...styleOf(values, readable, state) }))
      })
    )
    const unique = new Map(own.filter(({ changes }) => changes).map((x) => [JSON.stringify(x), x]))
    return [...unique.values()].slice(0, MAX_COMBINATIONS)
  }

  /** The element over its parent: colors not declared are inherited, backgrounds are stacked. */
  const combine = (own, parent) => {
    const when = merge(own.when, parent.when)
    if (!when) return null
    const covers = own.background?.some(isOpaque)
    const stacked = parent.background && [...(own.background ?? []), ...parent.background]
    return {
      when,
      state: own.state,
      text: own.text === undefined ? parent.text : own.text,
      background: own.background === null ? null : covers ? own.background : stacked,
      opacity: own.opacity * (own.background?.length ? 1 : parent.opacity)
    }
  }

  const visitElement = (node, element, parents) => {
    const tag = element.tagName.getText()
    const isText = hasText(node) || FORM_TAGS.has(tag)
    const inside = new Map()
    for (const own of ownStyles(element)) {
      const paints =
        own.background === null || own.background?.some((layer) => layer.some((c) => c[3] > 0))
      const isPair = own.text !== undefined && paints
      for (const parent of parents) {
        const applied = combine(own, parent)
        if (!applied) continue
        const state = own.state === 'base' ? '' : `:${own.state}`
        const label = `<${tag}>${state}${isText ? '' : ' (icon or container)'}`
        // text-transparent hides the text on purpose: there is nothing to read.
        if (applied.text?.[3] === 0) continue
        if (applied.text && applied.background) {
          if (isPair || (isText && applied.background.length > 0)) check(element, label, applied)
        } else if (isPair) {
          const { file, line } = place(element)
          unreadable.set(`${file}:${line}`, { file, line, pair: `<${tag}>` })
        }
        if (own.state === 'base') inside.set(JSON.stringify(applied), applied)
      }
    }
    return [...inside.values()].slice(0, MAX_COMBINATIONS)
  }

  /** Style objects outside JSX: a constant can be painted by a component of another file. */
  const visitStyleObject = (node) => {
    const names = node.properties.map((property) => property.name?.text)
    if (!names.includes('color') || !names.some((name) => /^background(Color)?$/.test(name))) return
    const pairs = chain(evaluate(node), (object) =>
      chain(readMember(object, 'background'), (background) =>
        chain(readMember(object, 'backgroundColor'), (backgroundColor) =>
          chain(readMember(object, 'color'), (color) => [
            { when: {}, value: { kind: 'pair', values: [background, backgroundColor, color] } }
          ])
        )
      )
    )
    for (const { value } of pairs) {
      if (value === UNKNOWN) continue
      const applied = styleOf([...value.values, { kind: 'absent' }], '', 'base')
      if (applied.text && applied.background?.length) check(node, 'style object', applied)
      else if (applied.text === null || applied.background === null) {
        const { file, line } = place(node)
        unreadable.set(`${file}:${line}`, { file, line, pair: 'style object' })
      }
    }
  }

  /** The parents that can still be there when `condition` is `expected`. */
  const narrow = (parents, condition, expected) => {
    const possible = decide(condition)
      .filter(({ value }) => value === expected)
      .flatMap(({ when }) =>
        parents.map((parent) => ({ ...parent, when: merge(parent.when, when) }))
      )
      .filter(({ when }) => when)
    return possible.length > 0 ? possible.slice(0, MAX_COMBINATIONS) : parents
  }

  const visit = (node, parents, isStyle = false) => {
    if (ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node)) {
      const element = ts.isJsxElement(node) ? node.openingElement : node
      const inside = visitElement(node, element, parents)
      for (const attribute of element.attributes.properties) {
        visit(attribute, PAGE, attribute.name?.getText() === 'style')
      }
      if (ts.isJsxElement(node)) node.children.forEach((child) => visit(child, inside))
      return
    }
    if (parents !== PAGE && ts.isConditionalExpression(node)) {
      visit(node.whenTrue, narrow(parents, node.condition, true))
      visit(node.whenFalse, narrow(parents, node.condition, false))
      return
    }
    if (
      parents !== PAGE &&
      ts.isBinaryExpression(node) &&
      node.operatorToken.kind === ts.SyntaxKind.AmpersandAmpersandToken
    ) {
      visit(node.right, narrow(parents, node.left, true))
      return
    }
    if (ts.isObjectLiteralExpression(node) && !isStyle) visitStyleObject(node)
    node.forEachChild((child) => visit(child, parents, isStyle && !isFunction(child)))
  }

  for (const path of files.keys()) visit(moduleOf(path), PAGE)
  return { low: [...low.values()], unreadable: [...unreadable.values()] }
}

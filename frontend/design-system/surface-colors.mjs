import { findDeclaredNames, findStaticColors, isColorProperty } from './static-color-rule.mjs'

// Colors of the files that are not TypeScript: stylesheets, SVG, HTML shells and JSON.

const STYLESHEET = /\.(css|scss|sass|less|pcss)$/
const MARKUP = /\.(svg|html|xml)$/
const withoutLinks = (text) => text.replace(/href\s*=\s*(["'])#.*?\1/g, '')

const ATTRIBUTE = /(?<![\w-])([a-z][a-z-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')/gi
const namesOfMarkup = (text) => {
  const attributes = [...text.matchAll(ATTRIBUTE)].flatMap(([, name, double, single]) => {
    const value = double ?? single
    if (name.toLowerCase() === 'style') return findDeclaredNames(value)
    return isColorProperty(name) ? findDeclaredNames(`color: ${value}`) : []
  })
  const themeColor = (text.match(/<meta\b[^>]*>/gi) ?? [])
    .filter((tag) => /\btheme-color\b/.test(tag))
    .flatMap((tag) => findDeclaredNames(`color: ${/content\s*=\s*["']([^"']*)/i.exec(tag)?.[1]}`))
  // What is left between tags: the rules of a <style> element.
  const rules = text.replace(/<[^>]*>/g, '\n').match(/\{[^{}]*\}/g) ?? []
  return [...attributes, ...themeColor, ...rules.flatMap(findDeclaredNames)]
}

const namesOfJson = (value) => {
  if (value === null || typeof value !== 'object') return []
  return Object.entries(value).flatMap(([key, item]) =>
    /colou?r$/i.test(key) && typeof item === 'string'
      ? findDeclaredNames(`color: ${item}`)
      : namesOfJson(item)
  )
}

/** Static colors of a file served to the browser or compiled into its CSS. */
export const findSurfaceColors = (file, content, { themeColors } = {}) => {
  if (STYLESHEET.test(file)) {
    const css = content.replace(/\/\*[\s\S]*?\*\//g, '')
    return [...findCodesOf(css, themeColors), ...findDeclaredNames(css)]
  }
  if (MARKUP.test(file)) {
    const markup = withoutLinks(content)
    return [...findCodesOf(markup, themeColors), ...namesOfMarkup(markup)]
  }
  return [...findCodesOf(content, themeColors), ...namesOfJson(JSON.parse(content))]
}

/** Hex, functions and Tailwind classes; the names are read by property. */
const findCodesOf = (text, themeColors) =>
  findStaticColors(text, { themeColors }).filter((color) => !/^[a-z]+$/.test(color))

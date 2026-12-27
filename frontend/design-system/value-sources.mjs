/** Name of a property key, attribute or identifier; undefined when it is computed. */
export const keyName = (node) => {
  if (!node) return undefined
  if (node.type === 'Identifier' || node.type === 'JSXIdentifier') return node.name
  if (node.type === 'Literal') return String(node.value)
  if (node.type === 'JSXNamespacedName') return `${node.namespace.name}:${node.name.name}`
  return undefined
}

const TRANSPARENT =
  /^(TSAsExpression|TSSatisfiesExpression|TSNonNullExpression|ChainExpression|JSXExpressionContainer)$/
export const unwrap = (node) => {
  let current = node
  while (current && TRANSPARENT.test(current.type)) current = current.expression
  return current
}

/**
 * Expressions of this file where a value may come from: `ACCENT`, `tones[state]`,
 * a default prop, an item of `list.map(...)` or what a local helper returns.
 * Imports are not followed: ESLint sees one file at a time.
 */
export const createValueSources = (sourceCode) => {
  const definitionOf = (identifier) => {
    for (let scope = sourceCode.getScope(identifier); scope; scope = scope.upper) {
      const variable = scope.set.get(identifier.name)
      if (variable) return variable.defs[0]
    }
    return undefined
  }

  const membersOf = (object, key, seen) =>
    valuesOf(object, seen).flatMap((value) => {
      if (value.type === 'ArrayExpression') return itemsOf(value, seen)
      if (value.type !== 'ObjectExpression') return []
      return value.properties
        .filter((property) => property.type === 'Property')
        .filter((property) => key === undefined || keyName(property.key) === key)
        .flatMap((property) => valuesOf(property.value, seen))
    })

  const itemsOf = (array, seen) => array.elements.flatMap((element) => valuesOf(element, seen))

  const fromVariable = ({ name, node }, seen) => {
    if (node.id.type === 'Identifier') return valuesOf(node.init, seen)
    if (node.id.type !== 'ObjectPattern') return []
    return fromPattern(node.id, name, node.init, seen)
  }

  const fromPattern = (pattern, name, object, seen) => {
    const property = pattern.properties.find(
      ({ value }) => value === name || (value?.type === 'AssignmentPattern' && value.left === name)
    )
    if (!property) return []
    const fallback = property.value.type === 'AssignmentPattern' ? property.value.right : null
    return [
      ...valuesOf(fallback, seen),
      ...(object ? membersOf(object, keyName(property.key), seen) : [])
    ]
  }

  const fromParameter = ({ name, node }, seen) => {
    const pattern = node.params.find(
      (param) =>
        param === name || (param.range[0] <= name.range[0] && name.range[1] <= param.range[1])
    )
    if (!pattern) return []
    if (pattern.type === 'AssignmentPattern' && pattern.left === name) {
      return valuesOf(pattern.right, seen)
    }
    const call = node.parent
    const isItem =
      pattern === node.params[0] &&
      call?.type === 'CallExpression' &&
      call.callee.type === 'MemberExpression' &&
      /^(map|flatMap|forEach)$/.test(keyName(call.callee.property) ?? '')
    if (pattern.type === 'ObjectPattern') {
      return fromPattern(pattern, name, isItem ? call.callee.object : null, seen)
    }
    if (!isItem) return []
    return valuesOf(call.callee.object, seen).flatMap((list) =>
      list.type === 'ArrayExpression' ? itemsOf(list, seen) : []
    )
  }

  const returnsOf = (node, seen) => {
    if (!node || typeof node.type !== 'string') return []
    if (node.type === 'ReturnStatement') return valuesOf(node.argument, seen)
    if (/Function/.test(node.type)) return []
    return (sourceCode.visitorKeys[node.type] ?? []).flatMap((key) =>
      [node[key]].flat().flatMap((child) => returnsOf(child, seen))
    )
  }

  const fromCall = (node, seen) => {
    const definition = node.callee.type === 'Identifier' ? definitionOf(node.callee) : undefined
    const fn = definition?.type === 'FunctionName' ? definition.node : unwrap(definition?.node.init)
    if (!fn || !/Function/.test(fn.type)) return []
    return fn.body.type === 'BlockStatement' ? returnsOf(fn.body, seen) : valuesOf(fn.body, seen)
  }

  const valuesOf = (expression, seen = new Set()) => {
    const node = unwrap(expression)
    if (!node || seen.has(node)) return []
    seen.add(node)
    switch (node.type) {
      case 'Literal':
      case 'ObjectExpression':
      case 'ArrayExpression':
        return [node]
      case 'TemplateLiteral':
        return [node, ...node.expressions.flatMap((part) => valuesOf(part, seen))]
      case 'ConditionalExpression':
        return [...valuesOf(node.consequent, seen), ...valuesOf(node.alternate, seen)]
      case 'LogicalExpression':
        return [...valuesOf(node.left, seen), ...valuesOf(node.right, seen)]
      case 'BinaryExpression':
        return node.operator === '+'
          ? [...valuesOf(node.left, seen), ...valuesOf(node.right, seen)]
          : []
      case 'MemberExpression': {
        const isDynamic = node.computed && node.property.type !== 'Literal'
        return membersOf(node.object, isDynamic ? undefined : keyName(node.property), seen)
      }
      case 'CallExpression':
        return fromCall(node, seen)
      case 'Identifier': {
        const definition = definitionOf(node)
        if (definition?.type === 'Variable') return fromVariable(definition, seen)
        if (definition?.type === 'Parameter') return fromParameter(definition, seen)
        return []
      }
      default:
        return []
    }
  }
  return valuesOf
}

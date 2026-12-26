import { posix } from 'node:path'

import ts from 'typescript'

/**
 * Values an expression of the source can take, without running it.
 *
 * Each alternative is `{ when, value }`. `when` holds the conditions it assumes
 * (`{ isSelected: true }`), so the background of the selected state is never
 * compared with the text of the other one. Follows constants, imports, spreads,
 * conditionals, lookups by key and calls to functions of the source.
 */

const { SyntaxKind } = ts
export const UNKNOWN = { kind: 'unknown' }
export const ABSENT = { kind: 'absent' }
const literal = (value) => ({ kind: 'literal', value })
const always = (value) => [{ when: {}, value }]
/** Part of a string that cannot be known: `p-2 ${className}`. */
export const HOLE = '\u0001'
export const NO_SCOPE = { id: '' }

const MAX_ALTERNATIVES = 96
const MAX_CALLS = 5

/** Both sets of assumptions together; null when they contradict each other. */
export const merge = (a, b) => {
  const merged = { ...a }
  for (const [condition, value] of Object.entries(b)) {
    if (condition in merged && merged[condition] !== value) return null
    merged[condition] = value
  }
  return merged
}

const compact = (alternatives) => {
  const unique = new Map()
  for (const alternative of alternatives) {
    const { value, when } = alternative
    const isSimple = typeof value === 'boolean' || ['literal', 'absent'].includes(value.kind)
    if (value === UNKNOWN) unique.set('unknown', always(UNKNOWN)[0])
    else unique.set(isSimple ? JSON.stringify([value, when]) : unique.size, alternative)
  }
  const kept = [...unique.values()]
  // Too many states to follow: what is left out is unknown, never assumed correct.
  return kept.length > MAX_ALTERNATIVES
    ? [...kept.slice(0, MAX_ALTERNATIVES), ...always(UNKNOWN)]
    : kept
}

/** Continues each alternative with those of `next(value)`. */
export const chain = (alternatives, next) =>
  compact(
    alternatives.flatMap((first) =>
      next(first.value).flatMap((second) => {
        const when = merge(first.when, second.when)
        return when ? [{ when, value: second.value }] : []
      })
    )
  )

export const isFunction = (node) =>
  ts.isArrowFunction(node) || ts.isFunctionExpression(node) || ts.isFunctionDeclaration(node)

export const unwrap = (node) => {
  let current = node
  while (
    current &&
    (ts.isParenthesizedExpression(current) ||
      ts.isAsExpression(current) ||
      ts.isSatisfiesExpression(current) ||
      ts.isNonNullExpression(current) ||
      ts.isJsxExpression(current))
  ) {
    current = current.expression
  }
  return current
}

const isBinding = (pattern, name) =>
  ts.isIdentifier(pattern)
    ? pattern.text === name
    : pattern.elements.some((element) => element.name && isBinding(element.name, name))

/** Alternatives of a property of an object value. */
export const readMember = (object, name) => {
  if (object.kind !== 'object') return always(UNKNOWN)
  for (const part of object.parts.toReversed()) {
    if (part.name === name) return part.read()
    if (part.name === undefined) return always(UNKNOWN)
  }
  return always(ABSENT)
}

/** `files`: Map of path from src to source text. */
export const createStaticValues = (files) => {
  const modules = new Map()
  const moduleOf = (path) => {
    if (!modules.has(path)) {
      modules.set(path, ts.createSourceFile(path, files.get(path), ts.ScriptTarget.Latest, true))
    }
    return modules.get(path)
  }
  const resolveImport = (from, specifier) => {
    const base = specifier.startsWith('.')
      ? posix.join(posix.dirname(from), specifier)
      : specifier.replace(/^@/, '')
    return ['.ts', '.tsx', '/index.ts', '/index.tsx']
      .map((suffix) => base + suffix)
      .find((path) => files.has(path))
  }

  const memo = new Map()
  let calls = 0

  const evaluate = (expression, scope = NO_SCOPE) => {
    const node = unwrap(expression)
    if (!node) return always(UNKNOWN)
    if (scope.variables) return evaluateNode(node, scope)
    if (!memo.has(node)) {
      memo.set(node, always(UNKNOWN)) // A cycle reads this.
      memo.set(node, evaluateNode(node, scope))
    }
    return memo.get(node)
  }

  const fromImport = (statement, name, path) => {
    const bindings = statement.importClause?.namedBindings
    if (!bindings || !ts.isNamedImports(bindings)) return undefined
    const element = bindings.elements.find((candidate) => candidate.name.text === name)
    if (!element) return undefined
    const target = resolveImport(path, statement.moduleSpecifier.text)
    const anchor = target && moduleOf(target).statements[0]
    return anchor
      ? lookup((element.propertyName ?? element.name).text, anchor, NO_SCOPE)
      : always(UNKNOWN)
  }

  const fromDeclaration = ({ name: pattern, initializer }, name, scope) => {
    if (!initializer) return always(UNKNOWN)
    if (ts.isIdentifier(pattern)) return evaluate(initializer, scope)
    if (!ts.isObjectBindingPattern(pattern)) return always(UNKNOWN)
    const element = pattern.elements.find(
      (candidate) => ts.isIdentifier(candidate.name) && candidate.name.text === name
    )
    if (!element) return always(UNKNOWN)
    if (element.dotDotDotToken) return evaluate(initializer, scope)
    const key = (element.propertyName ?? element.name).getText()
    return chain(evaluate(initializer, scope), (object) => readMember(object, key))
  }

  const fromStatement = (statement, name, scope) => {
    if (ts.isImportDeclaration(statement)) {
      return fromImport(statement, name, statement.getSourceFile().fileName)
    }
    if (ts.isFunctionDeclaration(statement) && statement.name?.text === name) {
      return always({ kind: 'function', node: statement })
    }
    if (!ts.isVariableStatement(statement)) return undefined
    const { declarations, flags } = statement.declarationList
    const declaration = declarations.find((candidate) => isBinding(candidate.name, name))
    if (!declaration) return undefined
    return flags & ts.NodeFlags.Const ? fromDeclaration(declaration, name, scope) : always(UNKNOWN)
  }

  const lookup = (name, from, scope) => {
    for (let node = from; node; node = node.parent) {
      if (isFunction(node)) {
        if (scope.fn === node && name in scope.variables) return scope.variables[name]
        if (node.parameters.some((parameter) => isBinding(parameter.name, name))) {
          return always(UNKNOWN)
        }
      }
      const isModule = ts.isSourceFile(node)
      const statements =
        isModule || ts.isBlock(node) || ts.isCaseClause(node) ? node.statements : []
      for (const statement of statements) {
        const found = fromStatement(statement, name, isModule ? NO_SCOPE : scope)
        if (found) return found
      }
    }
    return always(name === 'undefined' ? ABSENT : UNKNOWN)
  }

  const assume = (condition, scope) => {
    const key = scope.id + condition.getText()
    return [true, false].map((value) => ({ when: { [key]: value }, value }))
  }

  const compare = (node, isEqual, scope) =>
    chain(evaluate(node.left, scope), (left) =>
      chain(evaluate(node.right, scope), (right) => {
        if (left.kind === 'literal' && right.kind === 'literal') {
          return always((left.value === right.value) === isEqual)
        }
        if (right.kind !== 'literal') {
          return assume(node, scope)
        }
        // `x === 'a'` and `x === 'b'` exclude each other: the assumption is the value of x.
        const subject = scope.id + node.left.getText()
        return [
          {
            when: { [subject]: right.value, [`${subject} is ${right.value}`]: true },
            value: isEqual
          },
          { when: { [`${subject} is ${right.value}`]: false }, value: !isEqual }
        ]
      })
    )

  /** Alternatives of a condition, as booleans. */
  const decide = (expression, scope = NO_SCOPE) => {
    const node = unwrap(expression)
    if (ts.isPrefixUnaryExpression(node) && node.operator === SyntaxKind.ExclamationToken) {
      return decide(node.operand, scope).map(({ when, value }) => ({ when, value: !value }))
    }
    if (ts.isBinaryExpression(node)) {
      const operator = node.operatorToken.kind
      if (operator === SyntaxKind.AmpersandAmpersandToken) {
        return chain(decide(node.left, scope), (left) =>
          left ? decide(node.right, scope) : always(false)
        )
      }
      if (operator === SyntaxKind.BarBarToken) {
        return chain(decide(node.left, scope), (left) =>
          left ? always(true) : decide(node.right, scope)
        )
      }
      if (operator === SyntaxKind.EqualsEqualsEqualsToken) return compare(node, true, scope)
      if (operator === SyntaxKind.ExclamationEqualsEqualsToken) return compare(node, false, scope)
    }
    // Remembering the name keeps `isSelected` consistent in all the properties that read it.
    const known = (value) => [
      { when: ts.isIdentifier(node) ? { [scope.id + node.text]: value } : {}, value }
    ]
    return chain(evaluate(node, scope), (value) => {
      if (value.kind === 'literal') return known(Boolean(value.value))
      if (value.kind === 'absent') return known(false)
      return value === UNKNOWN ? assume(node, scope) : known(true)
    })
  }

  const readObject = (node, scope) =>
    node.properties.reduce(
      (alternatives, property) => {
        const append = (parts) =>
          chain(alternatives, (object) =>
            always({ kind: 'object', parts: [...object.parts, ...parts] })
          )
        if (ts.isSpreadAssignment(property)) {
          return chain(alternatives, (object) =>
            chain(evaluate(property.expression, scope), (spread) => {
              if (spread.kind === 'absent') return always(object)
              const parts =
                spread.kind === 'object' ? spread.parts : [{ read: () => always(UNKNOWN) }]
              return always({ kind: 'object', parts: [...object.parts, ...parts] })
            })
          )
        }
        const name = ts.isComputedPropertyName(property.name) ? undefined : property.name.text
        if (ts.isPropertyAssignment(property)) {
          return append([{ name, read: () => evaluate(property.initializer, scope) }])
        }
        if (ts.isShorthandPropertyAssignment(property)) {
          return append([{ name, read: () => lookup(name, node, scope) }])
        }
        return append([{ name, read: () => always(UNKNOWN) }])
      },
      always({ kind: 'object', parts: [] })
    )

  const readKey = (node, scope) =>
    chain(evaluate(node.expression, scope), (object) =>
      chain(evaluate(node.argumentExpression, scope), (key) => {
        if (key.kind === 'literal') return readMember(object, String(key.value))
        if (object.kind !== 'object' || object.parts.some(({ name }) => name === undefined)) {
          return always(UNKNOWN)
        }
        // `tones[state]`: one alternative per entry.
        return object.parts.flatMap(({ name, read }) =>
          read().map(({ when, value }) => ({
            when: { ...when, [scope.id + node.getText()]: name },
            value
          }))
        )
      })
    )

  const asText = (value) => (value.kind === 'literal' ? String(value.value) : HOLE)
  const concatenate = (parts, scope) =>
    parts.reduce(
      (alternatives, part) =>
        chain(alternatives, (before) =>
          typeof part === 'string'
            ? always(literal(before.value + part))
            : chain(evaluate(part, scope), (value) => always(literal(before.value + asText(value))))
        ),
      always(literal(''))
    )

  const run = (statements, scope) => {
    for (const [i, statement] of statements.entries()) {
      if (ts.isReturnStatement(statement)) {
        return statement.expression ? evaluate(statement.expression, scope) : always(ABSENT)
      }
      if (ts.isIfStatement(statement)) {
        const continueWith = (branch) => {
          const own = branch ? (ts.isBlock(branch) ? branch.statements : [branch]) : []
          return run([...own, ...statements.slice(i + 1)], scope)
        }
        return chain(decide(statement.expression, scope), (isTrue) =>
          continueWith(isTrue ? statement.thenStatement : statement.elseStatement)
        )
      }
      // Its constants are found by lookup. A loop or a switch is not followed.
      if (!ts.isVariableStatement(statement)) return always(UNKNOWN)
    }
    return always(ABSENT)
  }

  const bindParameters = (node, values, scope) => {
    const withDefault = (alternatives, initializer) =>
      chain(alternatives, (value) =>
        value.kind === 'absent' && initializer ? evaluate(initializer, scope) : always(value)
      )
    node.parameters.forEach((parameter, i) => {
      const value = withDefault(values[i] ?? always(ABSENT), parameter.initializer)
      if (ts.isIdentifier(parameter.name)) {
        scope.variables[parameter.name.text] = value
      } else if (ts.isObjectBindingPattern(parameter.name)) {
        for (const element of parameter.name.elements) {
          if (!ts.isIdentifier(element.name)) continue
          const key = (element.propertyName ?? element.name).getText()
          scope.variables[element.name.text] = withDefault(
            chain(value, (object) => readMember(object, key)),
            element.initializer
          )
        }
      }
    })
  }

  const call = (node, scope) => {
    const callee = unwrap(node.expression)
    if (ts.isPropertyAccessExpression(callee)) {
      const list = unwrap(callee.expression)
      if (callee.name.text === 'trim') return evaluate(list, scope)
      if (callee.name.text === 'join' && ts.isArrayLiteralExpression(list)) {
        const separator = node.arguments[0]?.text ?? ','
        const parts = list.elements.flatMap((element, i) => (i ? [separator, element] : [element]))
        return concatenate(parts, scope)
      }
    }
    return chain(evaluate(callee, scope), ({ kind, node: fn }) => {
      const isHook = /^use[A-Z]/.test(callee.getText())
      if (kind !== 'function' || !fn.body || isHook || calls >= MAX_CALLS) return always(UNKNOWN)
      calls += 1
      try {
        const values = node.arguments.map((argument) => evaluate(argument, scope))
        const inner = { id: `${scope.id}${node.getText()} > `, fn, variables: {} }
        bindParameters(fn, values, inner)
        return ts.isBlock(fn.body) ? run([...fn.body.statements], inner) : evaluate(fn.body, inner)
      } finally {
        calls -= 1
      }
    })
  }

  const evaluateBinary = (node, scope) => {
    switch (node.operatorToken.kind) {
      case SyntaxKind.PlusToken:
        return concatenate([node.left, node.right], scope)
      case SyntaxKind.AmpersandAmpersandToken:
        return chain(decide(node.left, scope), (isTrue) =>
          isTrue ? evaluate(node.right, scope) : always(ABSENT)
        )
      case SyntaxKind.QuestionQuestionToken:
      case SyntaxKind.BarBarToken:
        return chain(evaluate(node.left, scope), (value) => {
          if (value === UNKNOWN) return [...always(UNKNOWN), ...evaluate(node.right, scope)]
          const isEmpty = value.kind === 'absent' || value.value === ''
          return isEmpty ? evaluate(node.right, scope) : always(value)
        })
      default:
        return always(UNKNOWN)
    }
  }

  const evaluateNode = (node, scope) => {
    if (ts.isStringLiteralLike(node)) return always(literal(node.text))
    if (ts.isNumericLiteral(node)) return always(literal(Number(node.text)))
    if (node.kind === SyntaxKind.TrueKeyword) return always(literal(true))
    if (node.kind === SyntaxKind.FalseKeyword) return always(literal(false))
    if (node.kind === SyntaxKind.NullKeyword) return always(ABSENT)
    if (ts.isIdentifier(node)) return lookup(node.text, node, scope)
    if (ts.isTemplateExpression(node)) {
      const spans = node.templateSpans.flatMap((span) => [span.expression, span.literal.text])
      return concatenate([node.head.text, ...spans], scope)
    }
    if (ts.isConditionalExpression(node)) {
      return chain(decide(node.condition, scope), (isTrue) =>
        evaluate(isTrue ? node.whenTrue : node.whenFalse, scope)
      )
    }
    if (ts.isBinaryExpression(node)) return evaluateBinary(node, scope)
    if (ts.isObjectLiteralExpression(node)) return readObject(node, scope)
    if (ts.isPropertyAccessExpression(node)) {
      return chain(evaluate(node.expression, scope), (object) => readMember(object, node.name.text))
    }
    if (ts.isElementAccessExpression(node)) return readKey(node, scope)
    if (isFunction(node)) return always({ kind: 'function', node })
    if (ts.isCallExpression(node)) return call(node, scope)
    return always(UNKNOWN)
  }

  return { decide, evaluate, moduleOf }
}

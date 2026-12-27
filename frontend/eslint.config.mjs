import path from 'node:path'
import { fileURLToPath } from 'node:url'

import js from '@eslint/js'
import tsParser from '@typescript-eslint/parser'
import typescriptPlugin from '@typescript-eslint/eslint-plugin'
import importPlugin from 'eslint-plugin-import'
import reactPlugin from 'eslint-plugin-react'
import reactHooksPlugin from 'eslint-plugin-react-hooks'

import { designLockConfigs } from './design-system/lock-config.mjs'

const __dirname = path.dirname(fileURLToPath(import.meta.url))

const commonLanguageOptions = {
  parser: tsParser,
  parserOptions: {
    ecmaVersion: 2023,
    sourceType: 'module',
    project: './tsconfig.json',
    tsconfigRootDir: __dirname,
    ecmaFeatures: {
      jsx: true
    }
  },
  globals: {
    console: 'readonly',
    crypto: 'readonly',
    document: 'readonly',
    fetch: 'readonly',
    localStorage: 'readonly',
    performance: 'readonly',
    sessionStorage: 'readonly',
    setTimeout: 'readonly',
    window: 'readonly'
  }
}

const commonPlugins = {
  '@typescript-eslint': typescriptPlugin,
  import: importPlugin,
  react: reactPlugin,
  'react-hooks': reactHooksPlugin
}

// Reglas de calidad que valen para todo TypeScript del repo: `src` y tambien
// E2E, scripts y configs (F12-04). Las de React y dead-code son solo de `src`.
const sharedRules = {
  ...js.configs.recommended.rules,

  'import/order': [
    'warn',
    {
      groups: [['builtin', 'external'], 'internal', ['parent', 'sibling', 'index']],
      pathGroups: [
        { pattern: 'react', group: 'external', position: 'before' },
        { pattern: 'react-dom', group: 'external', position: 'before' },
        { pattern: '@tanstack/**', group: 'external', position: 'before' },
        { pattern: 'axios', group: 'external', position: 'before' },
        { pattern: '@domain/**', group: 'internal', position: 'after' },
        { pattern: '@application/**', group: 'internal', position: 'after' },
        { pattern: '@infrastructure/**', group: 'internal', position: 'after' },
        { pattern: '@presentation/**', group: 'internal', position: 'after' },
        { pattern: '@shared/**', group: 'internal', position: 'after' }
      ],
      pathGroupsExcludedImportTypes: ['react'],
      'newlines-between': 'always',
      alphabetize: {
        order: 'asc',
        caseInsensitive: true
      }
    }
  ],
  '@typescript-eslint/await-thenable': 'error',
  '@typescript-eslint/explicit-function-return-type': 'off',
  '@typescript-eslint/explicit-module-boundary-types': 'off',
  '@typescript-eslint/no-explicit-any': [
    'error',
    {
      fixToUnknown: false,
      ignoreRestArgs: false
    }
  ],
  '@typescript-eslint/no-floating-promises': 'warn',
  '@typescript-eslint/no-misused-promises': 'warn',
  '@typescript-eslint/no-unused-expressions': [
    'error',
    {
      allowShortCircuit: true,
      allowTernary: true,
      allowTaggedTemplates: true
    }
  ],
  '@typescript-eslint/no-unused-vars': [
    'error',
    {
      argsIgnorePattern: '^_',
      caughtErrorsIgnorePattern: '^_'
    }
  ],

  curly: ['error', 'multi-line'],
  eqeqeq: ['error', 'always'],
  'no-console': ['warn', { allow: ['warn', 'error'] }],
  'no-else-return': 'warn',
  'no-implicit-coercion': 'warn',
  'no-nested-ternary': 'off',
  'no-unneeded-ternary': 'warn',
  'no-unused-vars': 'off',
  'no-var': 'error',
  'prefer-arrow-callback': 'warn',
  'prefer-const': 'error'
}

// Globales de Node para lo que corre fuera del navegador (E2E, scripts,
// configs). Se listan a mano, igual que los de `src`.
const nodeGlobals = {
  __dirname: 'readonly',
  __filename: 'readonly',
  console: 'readonly',
  module: 'writable',
  process: 'readonly',
  require: 'readonly',
  URL: 'readonly'
}

export default [
  {
    ignores: [
      'node_modules',
      'dist',
      'build',
      '.vite',
      'coverage',
      'playwright-report',
      'test-results'
    ]
  },
  {
    files: ['src/**/*.{ts,tsx}'],
    languageOptions: commonLanguageOptions,
    plugins: commonPlugins,
    settings: {
      react: {
        version: 'detect'
      },
      // Sin estas dos claves, `import/no-unused-modules` arma su lista de
      // archivos con las extensiones por defecto (.js, .mjs, .cjs) y no evalua
      // NI UNO de un proyecto TypeScript: el job `dead-code` que CLAUDE.md
      // declara como compuerta (regla 26) daba verde sobre cero archivos
      // (F12-01, 2026-09-20).
      'import/extensions': ['.ts', '.tsx'],
      'import/parsers': { '@typescript-eslint/parser': ['.ts', '.tsx'] },
      'import/resolver': {
        typescript: {
          project: './tsconfig.json'
        },
        node: true
      }
    },
    rules: {
      ...sharedRules,

      'import/no-cycle': ['error', { maxDepth: 2 }],
      'import/no-default-export': 'off',
      'import/no-unused-modules': [
        'error',
        {
          unusedExports: true,
          missingExports: false,
          ignoreExports: ['src/main.tsx', 'src/test/**', 'src/**/*.test.ts']
        }
      ],
      'import/prefer-default-export': 'off',

      'react/display-name': 'warn',
      'react/jsx-key': 'error',
      'react/jsx-uses-react': 'off',
      'react/prop-types': 'off',
      'react/react-in-jsx-scope': 'off',
      'react-hooks/exhaustive-deps': 'warn',
      'react-hooks/rules-of-hooks': 'error'
    }
  },
  {
    files: ['src/**/*.test.{ts,tsx}', 'src/test/**/*.{ts,tsx}'],
    languageOptions: {
      globals: {
        afterEach: 'readonly',
        beforeAll: 'readonly',
        beforeEach: 'readonly',
        describe: 'readonly',
        expect: 'readonly',
        it: 'readonly',
        jest: 'readonly'
      }
    },
    rules: {
      'import/no-unused-modules': 'off'
    }
  },
  {
    // F12-04: E2E, scripts y configs TS quedaban fuera de ESLint y de tsc.
    // Mismas reglas de calidad que `src`, con el tsconfig de Node.
    files: ['e2e/**/*.ts', 'scripts/**/*.ts', '*.config.ts'],
    languageOptions: {
      parser: tsParser,
      parserOptions: {
        ecmaVersion: 2023,
        sourceType: 'module',
        project: './tsconfig.node.json',
        tsconfigRootDir: __dirname
      },
      // `document` solo aparece dentro de page.evaluate(), que corre en el navegador.
      globals: { ...nodeGlobals, document: 'readonly' }
    },
    plugins: {
      '@typescript-eslint': typescriptPlugin,
      import: importPlugin
    },
    settings: {
      'import/extensions': ['.ts'],
      'import/parsers': { '@typescript-eslint/parser': ['.ts'] },
      'import/resolver': {
        typescript: {
          project: './tsconfig.node.json'
        },
        node: true
      }
    },
    rules: sharedRules
  },
  {
    // Configs en JS (este archivo, jest): sin tipos, solo las reglas base.
    files: ['*.{js,mjs,cjs}', 'design-system/**/*.mjs'],
    languageOptions: {
      ecmaVersion: 2023,
      sourceType: 'module',
      globals: nodeGlobals
    },
    rules: {
      ...js.configs.recommended.rules,
      curly: ['error', 'multi-line'],
      eqeqeq: ['error', 'always'],
      'no-var': 'error',
      'prefer-const': 'error'
    }
  },
  {
    files: ['*.cjs'],
    languageOptions: { sourceType: 'commonjs' }
  },
  // Design System Lock: los colores salen de src/theme/colors.ts (DESIGN.md).
  ...designLockConfigs,
  {
    files: ['src/domain/**/*.{ts,tsx}'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: [
                '@application/**',
                '@infrastructure/**',
                '@presentation/**',
                '**/application/**',
                '**/infrastructure/**',
                '**/presentation/**'
              ],
              message: 'Domain cannot depend on application, infrastructure, or presentation.'
            }
          ],
          paths: [
            {
              name: 'react',
              message: 'Domain must stay free of React dependencies.'
            },
            {
              name: '@tanstack/react-query',
              message: 'React Query belongs outside the domain layer.'
            },
            {
              name: 'axios',
              message: 'HTTP clients belong outside the domain layer.'
            }
          ]
        }
      ]
    }
  },
  {
    files: ['src/infrastructure/**/*.{ts,tsx}'],
    // Infrastructure adapts to application contracts: it may only take the
    // `dtos` and `mappers` from application (D-20260930-17, F12-03). A regex
    // with a negative lookahead is used because gitignore-style `!` entries
    // cannot re-include a folder whose parent (`application/**`) is excluded.
    // It covers the alias and the relative form in one pattern.
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: ['@presentation/**', '**/presentation/**'],
              message: 'Infrastructure cannot depend on presentation.'
            },
            {
              regex: '(^@application|/application)/(?!(dtos|mappers)(/|$))',
              message: 'Infrastructure can only import application dtos and mappers.'
            }
          ]
        }
      ]
    }
  },
  {
    // Presentation consumes application services; the repositories are
    // infrastructure adapters that only application wires up (D-20260930-17,
    // F12-03). Other infrastructure modules (http client, session sync) stay
    // allowed: AuthContext and the login hook need them.
    files: ['src/presentation/**/*.{ts,tsx}'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: ['@infrastructure/repositories/**', '**/infrastructure/repositories/**'],
              message: 'Presentation cannot import infrastructure repositories.'
            }
          ]
        }
      ]
    }
  },
  {
    // Theme holds design tokens only, so it sits next to shared at the bottom
    // of the stack: no layer may be imported (D-20260930-17, F12-03).
    files: ['src/theme/**/*.{ts,tsx}'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: [
                '@domain/**',
                '@application/**',
                '@infrastructure/**',
                '@presentation/**',
                '**/domain/**',
                '**/application/**',
                '**/infrastructure/**',
                '**/presentation/**'
              ],
              message:
                'Theme cannot depend on domain, application, infrastructure, or presentation.'
            }
          ]
        }
      ]
    }
  },
  {
    // Shared is the bottom of the stack: every layer imports it, so it may not
    // import any of them back. Relative paths are covered too, otherwise
    // `../../infrastructure/...` walks around the alias ban (F12-03).
    files: ['src/shared/**/*.{ts,tsx}'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: [
                '@domain/**',
                '@application/**',
                '@infrastructure/**',
                '@presentation/**',
                '**/domain/**',
                '**/application/**',
                '**/infrastructure/**',
                '**/presentation/**'
              ],
              message:
                'Shared cannot depend on domain, application, infrastructure, or presentation.'
            }
          ]
        }
      ]
    }
  },
  {
    // Application orchestrates; it must never reach up into the UI. Importing
    // infrastructure is still allowed on purpose (CLAUDE.md section 2: no DI
    // container, services are module singletons that take the axios client
    // directly), so banning it here would be a refactor, not a guard. Every
    // layer block also bans the relative form (`**/presentation/**`): with only
    // the alias banned, `../../presentation/...` walked around the rule.
    files: ['src/application/**/*.{ts,tsx}'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: ['@presentation/**', '**/presentation/**'],
              message: 'Application cannot depend on presentation.'
            }
          ],
          paths: [
            {
              name: 'react',
              message: 'Application must stay free of React dependencies.'
            }
          ]
        }
      ]
    }
  }
]

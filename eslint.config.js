'use strict';

const lwcRecommended = require('@salesforce/eslint-config-lwc/recommended');
const jsdocPlugin = require('eslint-plugin-jsdoc');

module.exports = [
  {
    ignores: [
      'node_modules/**',
      '.qwen-home/**',
      '.qwen/**',
      '.supervisor/**',
      'coverage/**'
    ]
  },
  ...lwcRecommended.map((config) => ({
    ...config,
    files: config.files || ['src/**/*.js']
  })),
  {
    files: ['src/**/*.js'],
    ignores: ['src/**/__tests__/**'],
    plugins: {
      jsdoc: jsdocPlugin.default || jsdocPlugin
    },
    settings: {
      jsdoc: {
        mode: 'typescript'
      }
    },
    rules: {
      // Hard max <= 10 matches WORKBENCH.md cyclomatic complexity limit
      complexity: ['error', { max: 10 }],
      // Mandatory JSDoc type annotations on exported functions & public component methods
      'jsdoc/require-jsdoc': [
        'error',
        {
          publicOnly: false,
          require: {
            FunctionDeclaration: false,
            FunctionExpression: false,
            ArrowFunctionExpression: false,
            ClassDeclaration: false,
            MethodDefinition: false
          },
          contexts: [
            'ExportNamedDeclaration > FunctionDeclaration',
            'ExportNamedDeclaration:has(VariableDeclarator[init.type="ArrowFunctionExpression"])',
            'ExportDefaultDeclaration > FunctionDeclaration',
            'MethodDefinition[kind="method"]:not([key.name=/^(_|constructor|connectedCallback|disconnectedCallback|renderedCallback|errorCallback)$/])'
          ]
        }
      ],
      'jsdoc/check-param-names': 'error',
      'jsdoc/check-property-names': 'error',
      'jsdoc/check-tag-names': 'error',
      'jsdoc/require-param': 'error',
      'jsdoc/require-param-type': 'error',
      'jsdoc/require-returns': ['error', { checkGetters: false }],
      'jsdoc/require-returns-type': 'error',
      'jsdoc/valid-types': 'error'
    }
  },
  {
    files: ['src/**/__tests__/**/*.js'],
    rules: {
      complexity: ['error', { max: 10 }]
    }
  }
];

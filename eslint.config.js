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
    plugins: {
      jsdoc: jsdocPlugin.default || jsdocPlugin
    },
    rules: {
      // Hard max <= 10 matches WORKBENCH.md cyclomatic complexity limit
      complexity: ['error', { max: 10 }],
      // JSDoc drift & type-syntax guards (do not force JSDoc on trivial private methods)
      'jsdoc/check-param-names': 'error',
      'jsdoc/check-property-names': 'error',
      'jsdoc/check-tag-names': 'error',
      'jsdoc/require-param-type': 'error',
      'jsdoc/require-returns-type': 'error',
      'jsdoc/valid-types': 'error'
    }
  }
];

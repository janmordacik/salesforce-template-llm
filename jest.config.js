const { jestConfig } = require('@salesforce/sfdx-lwc-jest/config');

module.exports = {
  ...jestConfig,
  modulePathIgnorePatterns: ['<rootDir>/.qwen-home', '<rootDir>/.supervisor', '<rootDir>/lib/', '<rootDir>/examples/'],
  testPathIgnorePatterns: [
    ...(jestConfig.testPathIgnorePatterns || []),
    '<rootDir>/.supervisor/',
    '<rootDir>/examples/'
  ],
  setupFilesAfterEnv: [
    ...(jestConfig.setupFilesAfterEnv || []),
    '<rootDir>/test/jest/labels.setup.js'
  ],
  collectCoverageFrom: [
    'src/main/default/lwc/**/*.js',
    '!**/__tests__/**'
  ]
};

'use strict';

/**
 * Compatibility wrapper delegating to the universal Python verification runner (`scripts/verify.py`),
 * which reads `verify.steps[]` from `harness.json`.
 */

const { spawnSync } = require('node:child_process');
const path = require('node:path');

function main() {
  const verifyPy = path.join(__dirname, 'verify.py');
  const pythonBin = process.env.PYTHON || 'python';
  const result = spawnSync(pythonBin, [verifyPy, ...process.argv.slice(2)], {
    cwd: process.cwd(),
    env: process.env,
    stdio: 'inherit',
  });
  if (result.error) {
    console.error(`Failed to launch ${pythonBin} ${verifyPy}: ${result.error.message}`);
    process.exitCode = 1;
    return;
  }
  process.exitCode = result.status ?? 1;
}

if (require.main === module) {
  main();
}

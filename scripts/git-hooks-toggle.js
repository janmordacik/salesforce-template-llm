'use strict';

const { existsSync, mkdirSync, unlinkSync, writeFileSync } = require('node:fs');
const { join } = require('node:path');
const { spawnSync } = require('node:child_process');

const root = process.cwd();
const supervisorDir = join(root, '.supervisor');
const flagFile = join(supervisorDir, 'pre-commit.disabled');
const action = (process.argv[2] || 'status').toLowerCase();

function getHooksPath() {
  const res = spawnSync('git', ['config', '--get', 'core.hooksPath'], {
    cwd: root,
    encoding: 'utf8',
  });
  return res.status === 0 ? res.stdout.trim() : '';
}

if (action === 'off') {
  mkdirSync(supervisorDir, { recursive: true });
  writeFileSync(flagFile, `Disabled by operator at ${new Date().toISOString()}\n`, 'utf8');
  console.log("[hooks] DISABLED (.supervisor/pre-commit.disabled). Run 'npm run hooks:on' to re-enable.");
} else if (action === 'on') {
  if (existsSync(flagFile)) {
    unlinkSync(flagFile);
  }
  const res = spawnSync('git', ['config', 'core.hooksPath', 'scripts/githooks'], {
    cwd: root,
    encoding: 'utf8',
  });
  if (res.status !== 0) {
    console.error('[hooks] ERROR: failed to set git core.hooksPath=scripts/githooks:', res.stderr);
    process.exit(1);
  }
  console.log('[hooks] ENABLED (core.hooksPath=scripts/githooks).');
} else if (action === 'status') {
  const hp = getHooksPath();
  const bypassed = existsSync(flagFile);
  if (!hp) {
    console.log("[hooks] NOT CONFIGURED (core.hooksPath is unset). Run 'npm run hooks:on' to enable.");
  } else if (bypassed) {
    console.log(`[hooks] DISABLED (core.hooksPath=${hp}, flag=.supervisor/pre-commit.disabled).`);
  } else {
    console.log(`[hooks] ENABLED (core.hooksPath=${hp}).`);
  }
} else {
  console.error('Usage: node scripts/git-hooks-toggle.js <on|off|status>');
  process.exit(2);
}

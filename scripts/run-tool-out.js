'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const INLINE_MAX_LINES = 25;
const INLINE_MAX_CHARS = 2500;
const PREVIEW_MAX_LINES = 8;
const PREVIEW_LINE_CHARS = 220;
const MAX_RETAINED_FILES = 50;
const MAX_BUFFER_BYTES = 50 * 1024 * 1024;

const ERROR_LINE_RE =
  /(?:\bFAIL\b|\bERROR\b(?=:|\s+TS\d+|\s*\[|\s+in\b)|^ERROR\b|\b[A-Za-z]*Error:|AssertionError|\bAssertion\s+Failed\b|\b[A-Za-z]*Exception\b:|Exception\s+thrown|error\s+TS\d+|\bexit\s+[1-9]\d*\b|^\s*●\s|^\s*[×✕]\s+|✗|✖|\bTests:\s+[1-9]\d*\s+failed\b|\bSeverity\b|FAILED|ThresholdExceeded|^\s*Expected:|^\s*Received:|^\s*Class\.[A-Za-z0-9_.]+\s*:\s*line\s+\d+)/i;
const ERROR_NOISE_RE = /(?:^\s*at\s+.*(?:node_modules|internal)[/\\]|^\s*[√✓]\s+|^\s*\d+\s*\|\s*\/\/)/i;

function pad2(num) {
  return String(num).padStart(2, '0');
}

function formatTimestamp(date = new Date()) {
  return (
    String(date.getFullYear()) +
    pad2(date.getMonth() + 1) +
    pad2(date.getDate()) +
    pad2(date.getHours()) +
    pad2(date.getMinutes()) +
    pad2(date.getSeconds())
  );
}

function sanitizeToolName(name) {
  const cleaned = String(name || 'tool')
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 32);
  return cleaned || 'tool';
}

function getToolOutDir(cwd = process.cwd()) {
  const override = process.env.HARNESS_TOOL_OUT_DIR;
  if (override && override.trim()) {
    return path.resolve(override.trim());
  }
  return path.join(cwd, '.tool-out');
}

function rotateToolOutDir(outDir, keep = MAX_RETAINED_FILES) {
  if (!fs.existsSync(outDir)) return;
  let entries;
  try {
    entries = fs
      .readdirSync(outDir)
      .filter((name) => name.endsWith('.out'))
      .map((name) => {
        const full = path.join(outDir, name);
        let mtimeMs = 0;
        try {
          mtimeMs = fs.statSync(full).mtimeMs;
        } catch {
          mtimeMs = 0;
        }
        return { name, full, mtimeMs };
      })
      .sort((a, b) => b.mtimeMs - a.mtimeMs || b.name.localeCompare(a.name));
  } catch {
    return;
  }
  for (const stale of entries.slice(keep)) {
    try {
      fs.unlinkSync(stale.full);
    } catch {
      // Ignore concurrent cleanup errors.
    }
  }
}

function allocateOutFile(outDir, toolName, date = new Date()) {
  fs.mkdirSync(outDir, { recursive: true });
  const safeTool = sanitizeToolName(toolName);
  const ts = formatTimestamp(date);
  let candidate = path.join(outDir, `${safeTool}-${ts}.out`);
  let seq = 1;
  while (fs.existsSync(candidate) && seq < 100) {
    candidate = path.join(outDir, `${safeTool}-${ts}-${pad2(seq)}.out`);
    seq += 1;
  }
  return candidate;
}

function writeToolOutFile({ toolName, status, exitCode, content, cwd = process.cwd(), date = new Date() }) {
  const outDir = getToolOutDir(cwd);
  const filePath = allocateOutFile(outDir, toolName, date);
  const normalized = String(content || '').replace(/\r\n/g, '\n');
  const bodyLines = normalized ? normalized.split('\n') : [];
  if (bodyLines.length > 0 && bodyLines[bodyLines.length - 1] === '') {
    bodyLines.pop();
  }
  const totalLines = bodyLines.length + 1;
  const header = `# tool=${sanitizeToolName(toolName)} status=${status} exit=${exitCode} lines=${totalLines}`;
  const fullText = bodyLines.length > 0 ? `${header}\n${bodyLines.join('\n')}\n` : `${header}\n`;
  fs.writeFileSync(filePath, fullText, 'utf8');
  rotateToolOutDir(outDir);
  const rel = path.relative(cwd, filePath).replace(/\\/g, '/');
  return {
    filePath,
    fileName: path.basename(filePath),
    relPath: rel.startsWith('..') ? filePath.replace(/\\/g, '/') : rel,
    totalLines,
    totalBytes: Buffer.byteLength(fullText, 'utf8'),
    bodyLines,
  };
}

function truncatePreviewLine(line, maxChars = PREVIEW_LINE_CHARS) {
  const clean = String(line || '').replace(/\r/g, '');
  if (clean.length <= maxChars) return clean;
  return `${clean.slice(0, maxChars)}... [+${clean.length - maxChars} chars]`;
}

function extractFailurePreview(bodyLines, maxLines = PREVIEW_MAX_LINES) {
  const picked = [];
  const seenIdx = new Set();
  for (let i = 0; i < bodyLines.length && picked.length < maxLines; i += 1) {
    const line = bodyLines[i];
    if (line.trim() && !ERROR_NOISE_RE.test(line) && ERROR_LINE_RE.test(line)) {
      picked.push({ lineNo: i + 2, text: truncatePreviewLine(line) });
      seenIdx.add(i);
    }
  }
  if (picked.length < maxLines) {
    for (let i = Math.max(0, bodyLines.length - maxLines); i < bodyLines.length && picked.length < maxLines; i += 1) {
      if (!seenIdx.has(i) && bodyLines[i].trim()) {
        picked.push({ lineNo: i + 2, text: truncatePreviewLine(bodyLines[i]) });
        seenIdx.add(i);
      }
    }
  }
  return picked;
}

function quoteWinArg(arg) {
  const str = String(arg);
  if (str === '') return '""';
  if (!/[\s"&|<>^()%*?]/.test(str)) return str;
  return `"${str.replace(/(["\\])/g, '\\$1')}"`;
}

function needsWinShell(cmd, cwd) {
  if (process.platform !== 'win32') return false;
  const lower = String(cmd || '').toLowerCase();
  if (lower.endsWith('.cmd') || lower.endsWith('.bat')) return true;
  if (lower.endsWith('.exe')) return false;
  if (['python', 'python3', 'node', 'git', 'gitleaks'].includes(lower)) return false;
  const localBinCmd = path.join(cwd, 'node_modules', '.bin', `${cmd}.cmd`);
  if (fs.existsSync(localBinCmd)) return true;
  return true;
}

function runCommandCaptured({ cmd, args, useShell, cwd, env }) {
  const mergedEnv = { ...process.env, ...env };
  const opts = {
    cwd,
    env: mergedEnv,
    encoding: 'utf8',
    maxBuffer: MAX_BUFFER_BYTES,
  };
  if (useShell) {
    const commandString = args.length > 0 ? `${cmd} ${args.join(' ')}` : cmd;
    return spawnSync(commandString, { ...opts, shell: true });
  }
  if (needsWinShell(cmd, cwd)) {
    const commandString = [quoteWinArg(cmd), ...args.map(quoteWinArg)].join(' ');
    return spawnSync(commandString, { ...opts, shell: true });
  }
  return spawnSync(cmd, args, { ...opts, shell: false });
}

function runCommandInherited({ cmd, args, useShell, cwd, env }) {
  const mergedEnv = { ...process.env, ...env };
  const opts = {
    cwd,
    env: mergedEnv,
    stdio: 'inherit',
  };
  if (useShell) {
    const commandString = args.length > 0 ? `${cmd} ${args.join(' ')}` : cmd;
    return spawnSync(commandString, { ...opts, shell: true });
  }
  if (needsWinShell(cmd, cwd)) {
    const commandString = [quoteWinArg(cmd), ...args.map(quoteWinArg)].join(' ');
    return spawnSync(commandString, { ...opts, shell: true });
  }
  return spawnSync(cmd, args, { ...opts, shell: false });
}

function parseCliArgs(argv) {
  const sepIndex = argv.indexOf('--');
  if (sepIndex < 1 || sepIndex === argv.length - 1) {
    throw new Error('Usage: node scripts/run-tool-out.js <tool-name> [--always-spill] [--shell] -- <cmd> [args...]');
  }
  const head = argv.slice(0, sepIndex);
  const tail = argv.slice(sepIndex + 1);
  let toolName = '';
  let alwaysSpill = false;
  let useShell = false;
  for (const token of head) {
    if (token === '--always-spill') {
      alwaysSpill = true;
    } else if (token === '--shell') {
      useShell = true;
    } else if (!toolName) {
      toolName = token;
    } else {
      throw new Error(`Unexpected option before '--': ${token}`);
    }
  }
  if (!toolName) {
    throw new Error('Missing <tool-name> before --');
  }
  return {
    toolName,
    alwaysSpill,
    useShell,
    cmd: tail[0],
    args: tail.slice(1),
  };
}

function main(argv = process.argv.slice(2)) {
  let parsed;
  try {
    parsed = parseCliArgs(argv);
  } catch (err) {
    console.error(`[run-tool-out ERROR] ${err.message}`);
    return 2;
  }

  const cwd = process.cwd();
  if (process.env.HARNESS_TOOL_OUT_RAW === '1') {
    const rawRes = runCommandInherited({
      cmd: parsed.cmd,
      args: parsed.args,
      useShell: parsed.useShell,
      cwd,
      env: {},
    });
    if (rawRes.error) {
      console.error(`[run-tool-out ERROR] ${rawRes.error.message}`);
      return 1;
    }
    return rawRes.status ?? 1;
  }

  const res = runCommandCaptured({
    cmd: parsed.cmd,
    args: parsed.args,
    useShell: parsed.useShell,
    cwd,
    env: {},
  });
  const code = res.status ?? 1;
  const status = code === 0 ? 'PASS' : 'FAIL';
  const combinedParts = [];
  if (res.stdout) combinedParts.push(res.stdout);
  if (res.stderr) combinedParts.push(res.stderr);
  if (res.error) combinedParts.push(`[spawn error] ${res.error.message}\n`);
  const combined = combinedParts.join('');
  const normalized = combined.replace(/\r\n/g, '\n');
  const lineCount = normalized ? normalized.split('\n').length : 0;

  const shouldSpill =
    parsed.alwaysSpill ||
    lineCount > INLINE_MAX_LINES ||
    normalized.length > INLINE_MAX_CHARS;

  if (!shouldSpill) {
    if (combined) {
      process.stdout.write(combined.endsWith('\n') ? combined : `${combined}\n`);
    }
    return code;
  }

  const record = writeToolOutFile({
    toolName: parsed.toolName,
    status,
    exitCode: code,
    content: combined,
    cwd,
  });

  console.log(
    `[TOOL-OUT] tool=${sanitizeToolName(parsed.toolName)} status=${status} exit=${code} lines=${record.totalLines} bytes=${record.totalBytes}`
  );
  console.log(`file=${record.relPath}`);
  if (code !== 0) {
    const preview = extractFailurePreview(record.bodyLines);
    if (preview.length > 0) {
      console.log('preview:');
      for (const item of preview) {
        console.log(`  L${String(item.lineNo).padStart(4, '0')}: ${item.text}`);
      }
    }
  }
  console.log(
    `inspect: npm run out -- errors ${record.fileName}  (one subcommand per call; also: sections, tail, slice ${record.fileName} <from> [count], grep ${record.fileName} <regex>)`
  );
  return code;
}

if (require.main === module) {
  process.exitCode = main();
}

module.exports = {
  INLINE_MAX_LINES,
  INLINE_MAX_CHARS,
  PREVIEW_MAX_LINES,
  PREVIEW_LINE_CHARS,
  MAX_RETAINED_FILES,
  ERROR_LINE_RE,
  formatTimestamp,
  sanitizeToolName,
  getToolOutDir,
  rotateToolOutDir,
  writeToolOutFile,
  truncatePreviewLine,
  extractFailurePreview,
  main,
};

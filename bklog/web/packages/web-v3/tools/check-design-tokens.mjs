/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

/**
 * Read-only design token conformance checker for BKLog Web V3.
 * SSOT: packages/web-v3/ai-native/design-tokens-standard.json
 */
import { execFileSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { extname, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const PACKAGE_ROOT = fileURLToPath(new URL('../', import.meta.url));
const DEFAULT_STANDARD_PATH = resolve(PACKAGE_ROOT, 'ai-native/design-tokens-standard.json');
const FEATURES_DIR = resolve(PACKAGE_ROOT, 'src/features');
const TARGET_EXTENSIONS = new Set(['.scss', '.css', '.vue']);
const IGNORE_MARKER = 'design-token-ignore';

export function loadDesignTokensStandard(standardPath = DEFAULT_STANDARD_PATH) {
  return JSON.parse(readFileSync(standardPath, 'utf8'));
}

function stripLineCommentsPreserveLines(source) {
  const lines = source.split(/\r?\n/);
  const cleaned = [];
  let inBlockComment = false;

  for (const rawLine of lines) {
    let line = rawLine;
    const hasIgnore = line.includes(IGNORE_MARKER);
    let out = '';
    let i = 0;

    while (i < line.length) {
      if (inBlockComment) {
        const endIdx = line.indexOf('*/', i);
        if (endIdx === -1) {
          i = line.length;
        } else {
          inBlockComment = false;
          i = endIdx + 2;
        }
        continue;
      }

      if (line[i] === '/' && line[i + 1] === '*') {
        inBlockComment = true;
        i += 2;
        continue;
      }

      if (line[i] === '/' && line[i + 1] === '/') {
        const prev = i > 0 ? line[i - 1] : '';
        if (prev !== ':') {
          break;
        }
      }

      out += line[i];
      i += 1;
    }

    cleaned.push({ text: out, ignored: hasIgnore });
  }

  return cleaned;
}

export function getVueStyleLineSet(content) {
  const lineSet = new Set();
  const styleBlockRegex = /<style\b[^>]*>([\s\S]*?)<\/style>/gi;
  for (const match of content.matchAll(styleBlockRegex)) {
    const startOffset = match.index + match[0].indexOf('>') + 1;
    const before = content.slice(0, startOffset);
    const startLine = before.split(/\r?\n/).length;
    const bodyLines = match[1].split(/\r?\n/).length;
    for (let offset = 0; offset < bodyLines; offset += 1) {
      lineSet.add(startLine + offset);
    }
  }
  return lineSet;
}

export function extractStyleLineEntries(filePath, content) {
  const ext = extname(filePath).toLowerCase();
  if (!TARGET_EXTENSIONS.has(ext)) {
    return [];
  }

  const stripped = stripLineCommentsPreserveLines(content);
  if (ext !== '.vue') {
    return stripped.map((item, idx) => ({
      line: idx + 1,
      text: item.text,
      ignored: item.ignored,
    }));
  }

  const styleLines = getVueStyleLineSet(content);
  const entries = [];
  for (let idx = 0; idx < stripped.length; idx += 1) {
    const lineNo = idx + 1;
    if (styleLines.has(lineNo)) {
      entries.push({
        line: lineNo,
        text: stripped[idx].text,
        ignored: stripped[idx].ignored,
      });
    }
  }
  return entries;
}

export function scanLinesForViolations(filePath, lineEntries, standard) {
  const legacyMap = standard.legacyHexReplacementMap || {};
  const legacyEntries = new Map(
    Object.entries(legacyMap).map(([hex, meta]) => [hex.toLowerCase(), meta]),
  );

  const violations = [];

  for (const entry of lineEntries) {
    if (entry.ignored) continue;
    const text = entry.text;
    if (!text || !text.trim()) continue;

    // 1. Forbidden legacy MagicBox hex colors (error)
    for (const match of text.matchAll(/#([0-9a-f]{6})\b/gi)) {
      const hex = `#${match[1].toLowerCase()}`;
      const replacement = legacyEntries.get(hex);
      if (replacement) {
        const suggested = replacement.replacement || replacement.recommended || '';
        const note = replacement.note || replacement.usage || '';
        violations.push({
          file: filePath,
          line: entry.line,
          rule: 'legacy-magicbox-hex',
          severity: 'error',
          found: match[0],
          suggestion: suggested,
          usage: note,
          message: `Legacy MagicBox color ${match[0]} found; replace with ${suggested} (${note}).`,
        });
      }
    }

    // 2. Raw font-family declarations in business styles (warn)
    const fontFamilyMatch = text.match(/\bfont-family\s*:\s*([^;{}]+)/i);
    if (fontFamilyMatch) {
      const val = fontFamilyMatch[1].trim();
      const isAllowed =
        /^inherit\b/i.test(val) ||
        val.includes('var(--') ||
        /\b(?:menlo|monaco|consolas|monospace|bklog|bk-icon)\b/i.test(val);
      if (!isAllowed) {
        violations.push({
          file: filePath,
          line: entry.line,
          rule: 'raw-font-family',
          severity: 'warn',
          found: val,
          suggestion: 'inherit root typography (or use Menlo/monospace for code/log)',
          message: `Avoid hardcoded font-family "${val}" in business styles; inherit root typography or use standard tokens.`,
        });
      }
    }

    // 3. font-weight: 700 / bold in business styles (warn)
    const boldMatch = text.match(/\bfont-weight\s*:\s*(700|bold)\b/i);
    if (boldMatch) {
      violations.push({
        file: filePath,
        line: entry.line,
        rule: 'bold-font-weight',
        severity: 'warn',
        found: boldMatch[0],
        suggestion: 'font-weight: 500 (for headers/tabs/chrome; add /* design-token-ignore */ if whitelisted KPI/badge/highlight)',
        message: `Prefer font-weight: 500 over "${boldMatch[0]}" for UI chrome, table headers, tabs, and overlays.`,
      });
    }

    // 4. Raw border-radius: 2px (warn)
    const radiusMatch = text.match(/\bborder-radius\s*:\s*([^;{}]+)/i);
    if (radiusMatch) {
      const val = radiusMatch[1].trim();
      if (/\b2px\b/.test(val) && !val.includes('--bklog-radius-control')) {
        violations.push({
          file: filePath,
          line: entry.line,
          rule: 'legacy-2px-radius',
          severity: 'warn',
          found: `border-radius: ${val}`,
          suggestion: 'var(--bklog-standard-control-radius) (4px) or var(--bklog-panel-radius) (6px); use var(--bklog-radius-control) only for compact triggers',
          message: `Raw 2px border-radius found; use var(--bklog-standard-control-radius) (4px) for standard controls.`,
        });
      }
    }
  }

  return violations;
}

export function scanFileContent(filePath, content, standard) {
  const entries = extractStyleLineEntries(filePath, content);
  return scanLinesForViolations(filePath, entries, standard);
}

export function parseUnifiedDiffAddedLines(diffText) {
  const addedByFile = new Map();
  let currentFile = null;
  let currentLine = 0;

  for (const line of diffText.split(/\r?\n/)) {
    if (line.startsWith('+++ b/')) {
      currentFile = line.slice(6).trim();
      if (!addedByFile.has(currentFile)) {
        addedByFile.set(currentFile, new Set());
      }
      continue;
    }

    if (line.startsWith('@@ ')) {
      const hunkMatch = line.match(/\+(\d+)(?:,(\d+))?/);
      if (hunkMatch) {
        currentLine = Number.parseInt(hunkMatch[1], 10);
      }
      continue;
    }

    if (!currentFile) continue;

    if (line.startsWith('+') && !line.startsWith('+++')) {
      addedByFile.get(currentFile).add(currentLine);
      currentLine += 1;
    } else if (!line.startsWith('-') && !line.startsWith('\\')) {
      currentLine += 1;
    }
  }

  return addedByFile;
}

function walkStyleFiles(dir) {
  if (!existsSync(dir)) return [];
  const results = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = resolve(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...walkStyleFiles(full));
    } else if (entry.isFile() && TARGET_EXTENSIONS.has(extname(entry.name).toLowerCase())) {
      results.push(full);
    }
  }
  return results;
}

function isTargetFeatureFile(packageRelPath) {
  const normalized = packageRelPath.replaceAll('\\', '/');
  return (
    normalized.startsWith('src/features/') &&
    TARGET_EXTENSIONS.has(extname(normalized).toLowerCase())
  );
}

function runGit(args, cwd) {
  return execFileSync('git', args, { cwd, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
}

function collectDiffViolations(standard, baseRef) {
  const repoRoot = runGit(['rev-parse', '--show-toplevel'], PACKAGE_ROOT).trim();
  const pkgPrefix = `${relative(repoRoot, PACKAGE_ROOT).replaceAll('\\', '/')}/`;
  const addedLineMap = new Map();

  const mergeDiffOutput = output => {
    const parsed = parseUnifiedDiffAddedLines(output);
    for (const [repoRel, lineSet] of parsed.entries()) {
      if (!repoRel.startsWith(pkgPrefix)) continue;
      const pkgRel = repoRel.slice(pkgPrefix.length);
      if (!isTargetFeatureFile(pkgRel)) continue;
      if (!addedLineMap.has(pkgRel)) {
        addedLineMap.set(pkgRel, new Set());
      }
      const targetSet = addedLineMap.get(pkgRel);
      for (const lineNo of lineSet) targetSet.add(lineNo);
    }
  };

  if (baseRef) {
    mergeDiffOutput(runGit(['diff', '--unified=0', baseRef, '--', `${pkgPrefix}src/features`], repoRoot));
  } else {
    mergeDiffOutput(runGit(['diff', '--unified=0', '--', `${pkgPrefix}src/features`], repoRoot));
    mergeDiffOutput(runGit(['diff', '--cached', '--unified=0', '--', `${pkgPrefix}src/features`], repoRoot));
  }

  // Also check untracked new files under src/features
  const untracked = runGit(
    ['ls-files', '--others', '--exclude-standard', '--', `${pkgPrefix}src/features`],
    repoRoot,
  )
    .split(/\r?\n/)
    .map(item => item.trim())
    .filter(Boolean);

  const violations = [];
  const inspectedFiles = new Set();

  for (const [pkgRel, lineSet] of addedLineMap.entries()) {
    const absPath = resolve(PACKAGE_ROOT, pkgRel);
    if (!existsSync(absPath)) continue;
    inspectedFiles.add(pkgRel);
    const content = readFileSync(absPath, 'utf8');
    const styleEntries = extractStyleLineEntries(pkgRel, content).filter(entry =>
      lineSet.has(entry.line),
    );
    violations.push(...scanLinesForViolations(pkgRel, styleEntries, standard));
  }

  for (const repoRel of untracked) {
    if (!repoRel.startsWith(pkgPrefix)) continue;
    const pkgRel = repoRel.slice(pkgPrefix.length);
    if (!isTargetFeatureFile(pkgRel) || inspectedFiles.has(pkgRel)) continue;
    const absPath = resolve(PACKAGE_ROOT, pkgRel);
    if (!existsSync(absPath)) continue;
    inspectedFiles.add(pkgRel);
    const content = readFileSync(absPath, 'utf8');
    violations.push(...scanFileContent(pkgRel, content, standard));
  }

  return { inspectedFiles: [...inspectedFiles].sort(), violations };
}

function collectFullScanViolations(standard, explicitFiles = []) {
  const filePaths = explicitFiles.length
    ? explicitFiles.map(item => resolve(PACKAGE_ROOT, item)).filter(existsSync)
    : walkStyleFiles(FEATURES_DIR);

  const violations = [];
  const inspectedFiles = [];

  for (const absPath of filePaths) {
    const pkgRel = relative(PACKAGE_ROOT, absPath).replaceAll('\\', '/');
    inspectedFiles.push(pkgRel);
    const content = readFileSync(absPath, 'utf8');
    violations.push(...scanFileContent(pkgRel, content, standard));
  }

  return { inspectedFiles: inspectedFiles.sort(), violations };
}

function summarizeViolations(violations) {
  const byRule = {};
  const bySeverity = { error: 0, warn: 0 };
  const byModule = {};

  for (const item of violations) {
    byRule[item.rule] = (byRule[item.rule] || 0) + 1;
    bySeverity[item.severity] = (bySeverity[item.severity] || 0) + 1;
    const parts = item.file.split('/');
    const mod = parts.length >= 3 ? `${parts[1]}/${parts[2]}` : parts[0];
    if (!byModule[mod]) {
      byModule[mod] = { error: 0, warn: 0 };
    }
    byModule[mod][item.severity] += 1;
  }

  return { byRule, bySeverity, byModule };
}

function parseArgs(argv) {
  const options = {
    diff: false,
    strict: false,
    json: false,
    base: null,
    files: [],
  };

  for (const arg of argv) {
    if (arg === '--diff') options.diff = true;
    else if (arg === '--strict') options.strict = true;
    else if (arg === '--json') options.json = true;
    else if (arg.startsWith('--base=')) options.base = arg.slice('--base='.length);
    else if (arg.startsWith('--files=')) {
      options.files = arg
        .slice('--files='.length)
        .split(',')
        .map(item => item.trim())
        .filter(Boolean);
    }
  }

  return options;
}

function main() {
  process.stdout.on('error', err => {
    if (err?.code === 'EPIPE') process.exit(0);
    throw err;
  });
  const options = parseArgs(process.argv.slice(2));
  const standard = loadDesignTokensStandard();

  const { inspectedFiles, violations } = options.diff
    ? collectDiffViolations(standard, options.base)
    : collectFullScanViolations(standard, options.files);

  const summary = summarizeViolations(violations);
  const mode = options.diff ? 'diff' : options.files.length ? 'files' : 'full-audit';
  const shouldFail = (options.diff || options.strict) && summary.bySeverity.error > 0;

  if (options.json) {
    process.stdout.write(
      `${JSON.stringify(
        {
          mode,
          inspectedFileCount: inspectedFiles.length,
          summary,
          passed: !shouldFail,
          violations,
        },
        null,
        2,
      )}\n`,
    );
  } else {
    console.log(`[design-tokens] mode=${mode} files=${inspectedFiles.length} errors=${summary.bySeverity.error} warnings=${summary.bySeverity.warn}`);
    if (Object.keys(summary.byRule).length) {
      console.log(`[design-tokens] byRule=${JSON.stringify(summary.byRule)}`);
    }
    if (options.diff || options.files.length) {
      for (const item of violations) {
        console.log(
          `  [${item.severity.toUpperCase()}] ${item.file}:${item.line} (${item.rule}) ${item.message}`,
        );
      }
    } else if (Object.keys(summary.byModule).length) {
      const sortedModules = Object.entries(summary.byModule).sort(
        (a, b) => b[1].error + b[1].warn - (a[1].error + a[1].warn),
      );
      console.log('[design-tokens] residual debt by module (top 15):');
      for (const [mod, counts] of sortedModules.slice(0, 15)) {
        console.log(`  - ${mod}: errors=${counts.error}, warnings=${counts.warn}`);
      }
    }
    if (shouldFail) {
      console.error('[design-tokens] FAILED: new legacy MagicBox hex colors detected. Replace them using ai-native/design-tokens-standard.json.');
    }
  }

  if (shouldFail) {
    process.exitCode = 1;
  }
}

const isEntrypoint =
  process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url);

if (isEntrypoint) {
  main();
}

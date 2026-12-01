/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { environmentTemplate } from '../packages/web-v3/tools/production-delivery.mjs';

const scriptDir = dirname(fileURLToPath(import.meta.url));
const chooserSource = resolve(scriptDir, 'index-web-version.html');

function toRelativeAsset(url) {
  if (!url) return '';
  return String(url)
    .replace(/^\$\{BK_STATIC_URL\}\/?/, '')
    .replace(/^\.\//, '')
    .replace(/^\/+/, '');
}

export function extractEntryAssets(html) {
  const css = [];
  const js = [];
  const links = [];

  for (const match of html.matchAll(/<link\b([^>]*?)\/?>/gi)) {
    const attrs = match[1];
    const href = (attrs.match(/\bhref=["']([^"']+)["']/i) || [])[1];
    const rel = ((attrs.match(/\brel=["']([^"']+)["']/i) || [])[1] || '').toLowerCase();
    const path = toRelativeAsset(href);
    if (!path || path.includes('${')) continue;
    const item = {
      href: path,
      rel: rel || 'stylesheet',
      as: ((attrs.match(/\bas=["']([^"']+)["']/i) || [])[1] || ''),
      crossorigin: /\bcrossorigin\b/i.test(attrs),
      type: ((attrs.match(/\btype=["']([^"']+)["']/i) || [])[1] || ''),
    };
    if (item.rel.includes('stylesheet')) css.push(item);
    else links.push(item);
  }

  for (const match of html.matchAll(/<script\b([^>]*)>(?:<\/script>)?/gi)) {
    const attrs = match[1];
    const src = (attrs.match(/\bsrc=["']([^"']+)["']/i) || [])[1];
    if (!src) continue;
    const path = toRelativeAsset(src);
    if (!path || path.includes('${')) continue;
    js.push({
      src: path,
      module: /type=["']module["']/i.test(attrs),
      crossorigin: /\bcrossorigin\b/i.test(attrs),
    });
  }

  return { css, js, links };
}

export function assembleWebIndex(distRoot) {
  mkdirSync(distRoot, { recursive: true });
  const versions = ['v2', 'v3'];
  const catalog = {};
  for (const version of versions) {
    const versionIndex = resolve(distRoot, version, 'index.html');
    const assets = extractEntryAssets(readFileSync(versionIndex, 'utf8'));
    if (!assets.css.length && !assets.js.length) {
      throw new Error(`No entry assets found in ${versionIndex}`);
    }
    catalog[version] = assets;
    writeFileSync(
      resolve(distRoot, version, 'entry-assets.json'),
      `${JSON.stringify(assets, null, 2)}\n`,
    );
  }

  const shell = readFileSync(chooserSource, 'utf8')
    .replace('<!--BKLOG_RUNTIME_ENV-->', environmentTemplate)
    .replace('{/*BKLOG_VERSION_CATALOG*/}', JSON.stringify(catalog));
  writeFileSync(resolve(distRoot, 'index.html'), shell);
  writeFileSync(
    resolve(distRoot, 'run-web-version.js'),
    "window.RUN_WEB_VERSION = window.RUN_WEB_VERSION || 'V3';\n",
  );
  writeFileSync(
    resolve(distRoot, '.web-versions.json'),
    `${JSON.stringify({ versions, chooser: 'index.html', switch: 'window.RUN_WEB_VERSION' }, null, 2)}\n`,
  );
  return { versions, catalog };
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const distRoot = resolve(process.env.BKLOG_DIST_ROOT || resolve(scriptDir, '../../static/dist'));
  const result = assembleWebIndex(distRoot);
  console.log(JSON.stringify({ status: 'ASSEMBLED', distRoot, versions: result.versions }, null, 2));
}

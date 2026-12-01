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

import { existsSync, readFileSync } from 'node:fs';
import path from 'node:path';

import { findWebRoot, packageRootFromMeta } from './paths.mjs';

const PKG_ROOT = packageRootFromMeta(import.meta.url);

/**
 * Resolve e2e-launch.json (scene/task only; paths come from .aafe.config.json / env).
 * Prefer BKLOG_E2E_LAUNCH_CONFIG, then e2e-skills config, then scripts/architecture-chema compat.
 */
export function resolveLaunchFile(webRoot = findWebRoot(), env = process.env) {
  if (env.BKLOG_E2E_LAUNCH_CONFIG) return path.resolve(env.BKLOG_E2E_LAUNCH_CONFIG);
  const candidates = [
    path.join(PKG_ROOT, 'config', 'e2e-launch.json'),
    path.join(webRoot, 'scripts', 'architecture-chema', 'e2e-launch.json'),
  ];
  for (const file of candidates) {
    if (existsSync(file)) return file;
  }
  return candidates[0];
}

export function launchFile(webRoot = findWebRoot(), env = process.env) {
  const file = resolveLaunchFile(webRoot, env);
  if (!existsSync(file)) return { file, config: {} };
  try {
    return { file, config: JSON.parse(readFileSync(file, 'utf8')) };
  } catch {
    return { file, config: {} };
  }
}

export function launchConfig(webRoot = findWebRoot(), env = process.env) {
  return launchFile(webRoot, env).config || {};
}

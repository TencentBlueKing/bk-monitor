/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */
import { computed } from 'vue';

import dayjs from 'dayjs';
import { useI18n } from 'vue-i18n';

import { queryAppToken } from '../rum-app-config/services/app-config';
import { getDefaultEndpoint, getLatestRumRecord } from '../services/access';
import { RUM_CHECK_MINUTES } from '../utils/integration-check';
import { useRumRequest } from './use-rum-request';

import type { RumAccessApp } from '../typings/access';

export function useIntegrationCheck(options: { app: RumAccessApp }) {
  const { t } = useI18n();
  const { app } = options;
  // 两个页签共享当前侧栏的请求。切换业务或应用时，旧实例卸载并取消请求。
  const access = useRumRequest(signal => getDefaultEndpoint(app.bk_biz_id, signal), '');
  void access.run();

  const canCopyToken = computed(() => options.app.permission?.manage_rum_application_v2 !== false);
  async function getToken(signal: AbortSignal) {
    if (signal.aborted || !canCopyToken.value) return;
    const { app_name, bk_biz_id } = app;
    const value = await queryAppToken({ app_name, bk_biz_id }, { signal, needMessage: false });
    if (signal.aborted || !canCopyToken.value) return;
    return typeof value === 'string' && value.trim() ? value : '';
  }

  const collector = computed(() =>
    access.data.value ? `\`${access.data.value}\`` : t('请向管理员获取 Collector 根地址。')
  );
  function buildPrompt(token = '') {
    const includeToken = canCopyToken.value && !!token.trim();
    const tokenRequirement = includeToken
      ? t('将上方的上报 Token 写入环境变量或运行时配置，禁止在源码中硬编码。')
      : t('从环境变量或运行时配置中读取上报 Token，缺失时提醒我补充，禁止在源码中硬编码。');
    return [
      t('请使用 `bk-rum-web` Skill，在当前前端项目中接入蓝鲸真实用户监控（RUM）。'),
      '',
      `## ${t('接入配置')}`,
      '',
      `- ${t('应用名（`application.name`）：`{0}`', [app.app_name])}`,
      `- ${t('上报地址（`transport.endpoint`）：{0}', [collector.value])}`,
      ...(includeToken ? [`- ${t('上报 Token（`transport.token`）：`{0}`', [token])}`] : []),
      '',
      `## ${t('接入要求')}`,
      '',
      `1. ${t('阅读 `.agents/skills/bk-rum-web/SKILL.md` 及相关参考文档，若未安装，请提醒我按指引安装并重新开启会话。')}`,
      `2. ${t('识别项目框架、路由和环境配置，优先复用已有的 RUM 配置，确保 SDK 仅在浏览器端初始化一次。')}`,
      `3. ${tokenRequirement}`,
      `4. ${t('优先在测试环境接入，遵循项目现有规范，尽量减少代码改动。')}`,
      '',
      `## ${t('接入验证')}`,
      '',
      t('访问页面并切换路由，确认 `POST /v1/rum` 请求返回 `2xx`，再提醒我在蓝鲸单击「检测数据」。'),
      '',
      t('完成后，列出修改的文件、待确认的配置和验证步骤。'),
    ].join('\n');
  }

  const check = useRumRequest(signal => getLatestRumRecord(app, signal), undefined);

  const status = computed(() => {
    if (check.loading.value) return { theme: 'info', message: t('正在查询当前应用的上报数据…') } as const;
    if (check.error.value) {
      return {
        theme: 'danger',
        message: t('数据查询失败，请稍后重试。若仍失败，请确认你有当前应用的查看权限。'),
      } as const;
    }
    const record = check.data.value;
    if (record === undefined) return null;
    if (record === null) {
      return {
        theme: 'warning',
        message: t('最近 {0} 分钟未查到上报数据。请访问应用后稍等片刻，再重新检测。', [RUM_CHECK_MINUTES]),
      } as const;
    }
    // 记录时间为微秒，按 RUM 检索使用的平台时区展示。时间字段缺失不影响有数据的判断。
    const startTime = Number(record.start_time);
    const message =
      Number.isFinite(startTime) && startTime > 0
        ? t('已检测到应用上报数据，最新记录时间为 {0}。', [dayjs.tz(startTime / 1000).format('HH:mm:ss')])
        : t('已检测到应用上报数据。');
    return { theme: 'success', message } as const;
  });

  return {
    appName: app.app_name,
    access,
    canCopyToken,
    getToken,
    buildPrompt,
    status,
    checking: check.loading,
    detect: check.run,
  };
}

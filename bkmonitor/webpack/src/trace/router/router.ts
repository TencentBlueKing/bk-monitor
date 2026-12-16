/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition):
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
import { createRouter, createWebHashHistory } from 'vue-router';

import aiConfigRoutes from './modules/ai-config';
import alarmCenterRoutes from './modules/alarm-center';
import alarmGovernanceRoutes from './modules/alarm-governance';
import alarmShield from './modules/alarm-shield';
import Report from './modules/email-subscription';
import failureRoutes from './modules/failure';
import homeRoutes from './modules/home';
import hostRoutes from './modules/host';
import profilingRoutes from './modules/profiling';
import rotationRoutes from './modules/rotation';
import rumRoutes from './modules/rum';
const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    ...[
      ...homeRoutes,
      ...alarmShield,
      ...rotationRoutes,
      ...profilingRoutes,
      ...rumRoutes,
      ...Report,
      ...failureRoutes,
      ...alarmCenterRoutes,
      ...alarmGovernanceRoutes,
      ...hostRoutes,
      ...aiConfigRoutes,
    ].map(item => ({
      ...item,
      path: `${window.__BK_WEWEB_DATA__?.parentRoute || '/'}${item.path}`.replace(/\/\//gim, '/'),
    })),
    {
      path: '/:pathMatch(.*)',
      redirect: {
        name: 'home',
      },
    },
  ],
});
router.onError(e => {
  console.error('router error: ', e);
});

export default router;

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
export interface IRouteConfig {
  children?: any[];
  id: string;
  name: string;
  route: string;
}
export const allRouteConfig: IRouteConfig[] = [
  {
    id: 'home',
    name: 'route-首页',
    route: 'home',
  },
  {
    id: 'trace-old',
    name: 'Trace 检索',
    route: 'trace-old',
  },
  {
    id: 'alarm-governance',
    name: 'route-告警治理',
    route: 'alarm-governance',
  },
  {
    id: 'rotation',
    name: '轮值',
    route: 'rotation',
  },
  {
    id: 'alarm-shield',
    name: 'route-屏蔽',
    route: 'alarm-shield',
  },
  {
    id: 'incident-detail',
    name: 'route-故障',
    route: 'incident-detail',
  },
  {
    id: 'profiling-explore',
    name: 'Profiling 检索',
    route: 'profiling-explore',
  },
  {
    id: 'rum',
    name: 'RUM',
    route: 'rum',
  },
  {
    id: 'rum-explore',
    name: 'RUM 检索',
    route: 'rumExplore',
  },
  {
    id: 'report',
    name: 'route-订阅配置',
    route: 'report',
  },
  {
    id: 'alarm-center',
    name: 'route-告警中心',
    route: 'alarm-center',
  },
  {
    id: 'host',
    name: 'route-主机监控',
    route: 'host',
  },
  {
    id: 'rum',
    name: 'route-RUM',
    route: 'rum',
  },
  {
    id: 'ai-config',
    name: 'route-AI设置',
    route: 'ai-config',
  },
];

export const createRouteConfig = () => allRouteConfig;

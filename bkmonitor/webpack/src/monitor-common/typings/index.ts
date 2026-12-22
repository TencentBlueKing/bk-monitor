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

import type { DocLinkType } from '@/utils/docs';

// 业务
export interface IBizItem {
  id: string;
  is_demo: boolean;
  text: string;
}
// 文档链接
export interface IDocLinkData {
  type: DocLinkType;
  value: string;
}

export interface IRumRuntimeConfig {
  enabled?: boolean;
  endpoint?: string;
  /** 由当前部署环境提供给业务应用的上报地址，独立于监控平台自身的 endpoint。 */
  platform_endpoint?: string;
  sdk?: string;
  token?: string;
}

// 项目空间
export interface ISpaceItem {
  bk_biz_id: number;
  id: number;
  /** 业务 id 字符串，供大列表搜索复用，避免循环内反复模板转换 */
  id_str?: string;
  is_demo: boolean;
  is_hidden_tag?: boolean;
  name?: string;
  py_text?: string; // 拼音全拼
  pyf_text?: string; // 拼音首字母
  space_code: string;
  space_id: string;
  /** space_id 小写缓存，供大列表搜索复用 */
  space_id_lc?: string;
  space_name: string;
  /** space_name 小写缓存，供大列表搜索复用 */
  space_name_lc?: string;
  space_type_id: string;
  space_uid: string;
  status: string;
  text: string;
  type_name: string;
}

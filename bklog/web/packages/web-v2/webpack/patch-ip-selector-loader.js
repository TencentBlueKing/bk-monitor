/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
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

const staticTopoDescendantsAttrFrom = '"display-matched-node-descendants": "",';
const staticTopoDescendantsAttrTo =
  '"display-matched-node-descendants": Boolean(_setup.filterKey) && !Object.values(_setup.filterWithCountMap).some(Boolean),';

/**
 * 修复 @blueking/ip-selector 静态拓扑开启「隐藏没有主机的节点」未生效问题：
 * bk-big-tree 固定传入 display-matched-node-descendants 会让匹配到的根节点无条件展示所有子节点（含 0 主机节点），
 * 改为仅在存在关键词搜索且未开启隐藏空节点时启用。
 */
function patchIpSelectorSource(source) {
  if (typeof source !== 'string') {
    return source;
  }
  return source.replace(staticTopoDescendantsAttrFrom, staticTopoDescendantsAttrTo);
}

module.exports = patchIpSelectorSource;
module.exports.patchIpSelectorSource = patchIpSelectorSource;

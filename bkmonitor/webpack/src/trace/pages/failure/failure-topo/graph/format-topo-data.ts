export type Edge = { source: string; target: string };

export type NodeArgs = {
  combos: {
    id: string;
    parentId?: string;
  }[];
  edges: Edge[];
  maxGroupSize?: number;
  nodes: VirtaulNode[];
};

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
export type VirtaulNode = Record<string, any> & {
  children?: (undefined | VirtaulNode)[];
  comboId?: string;
  height?: number;
  id: string;
  isCombo?: boolean;
  isVirtual?: boolean;
  parentVid?: string;
  subComboId?: string;
  width?: number;
  x?: number;
  y?: number;
};

/** 保留真实节点和边，不再把根容器串成假边，也不把成员边收成虚拟边 */
export default ({ combos, nodes, edges }: NodeArgs) => {
  const comboById = new Map((combos ?? []).map(combo => [String(combo.id), combo]));
  const childrenById = new Map<string, VirtaulNode[]>();
  const addChild = (parentId: string, child: VirtaulNode) => {
    if (!childrenById.has(parentId)) childrenById.set(parentId, []);
    childrenById.get(parentId)!.push(child);
  };

  for (const combo of combos ?? []) {
    if (combo.parentId)
      addChild(String(combo.parentId), { ...combo, id: String(combo.id), isCombo: true, children: [] });
  }
  for (const node of nodes ?? []) {
    const parentId =
      node.subComboId && comboById.has(String(node.subComboId)) ? String(node.subComboId) : String(node.comboId);
    addChild(parentId, node);
  }

  const attach = (combo: VirtaulNode): VirtaulNode => {
    const children = (childrenById.get(String(combo.id)) ?? []).map(child => (child.isCombo ? attach(child) : child));
    return { ...combo, children, isCombo: true };
  };

  return {
    edges: edges ?? [],
    layoutNodes: (combos ?? [])
      .filter(combo => !combo.parentId)
      .map(combo => attach({ ...combo, id: String(combo.id) })),
    nodes: nodes ?? [],
  };
};

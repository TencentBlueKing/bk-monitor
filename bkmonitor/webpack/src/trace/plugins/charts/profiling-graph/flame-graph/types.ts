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
import type { HierarchyNode } from 'd3-hierarchy';

export const RootId = '___root___';
export interface BaseDataType {
  c?: BaseDataType[];
  children: this[];
  depth?: number;
  end_time?: number;
  hide?: boolean;
  id: number | string;
  last_sibling_id?: string;
  n?: string;
  name: string;
  start_time?: number;
  v?: number;
  value?: number;
  diff_info?: {
    baseline: number;
    comparison: number;
    diff: number;
    mark: 'added' | 'changed' | 'removed' | 'unchanged';
  };
  status?: {
    code: 1 | 2 | 3;
    message: string;
  };
}
export interface BaseRect {
  clickDepth?: number;
  clickId?: number | string;
  endTime?: number;
  highlightId?: number;
  highlightName?: string;
  keywords?: string[];
  preDepth?: number;
  startTime?: number;
  value?: number;
}
export interface ICommonMenuItem {
  icon: string; // 菜单图标
  id: string; // 菜单 id
  name: string; // 菜单名称
}
export interface IFlameChartOptions<D extends BaseDataType> {
  c?: number;
  direction?: 'ltr' | 'rtl';
  h?: number;
  keywords?: string[];
  minHeight?: number;
  transitionDuration?: number;
  unit?: string;
  w?: number;
  getFillColor?: (d: D) => string;
  onContextMenu?: (e: MouseEvent, d: HierarchyNode<D>) => void;
  onDetail?: (e: MouseEvent, d: HierarchyNode<D>, c?: IOtherData) => void;
  onMouseDown?: (e: MouseEvent) => void;
  onMouseMove?: (e: MouseEvent, c?: IOtherData) => void;
  onMouseOut?: (e: MouseEvent) => void;
}
export interface IFlameData<D extends BaseDataType> {
  main: D;
  threads: D[];
}
export interface ILineData<D extends BaseDataType> {
  data: D;
  tag: 'from' | 'to';
  x: number;
  y: number;
}
export interface IOtherData {
  rootValue?: number;
  xAxisValue?: number;
}

export interface ThreadPos {
  x: number;
  y: number;
}
export const createFlameMenu = (t: (key: string) => string): ICommonMenuItem[] => [
  {
    id: 'copy',
    name: t('复制函数名称'),
    icon: 'icon-mc-copy',
  },
  {
    id: 'reset',
    name: t('重置图表'),
    icon: 'icon-zhongzhi1',
  },
  {
    id: 'highlight',
    name: t('高亮相似 Node'),
    icon: 'icon-beauty',
  },
];
export interface IAxisRect {
  bottom?: number;
  left?: number;
  title?: string;
  top?: number;
  visibility?: 'hidden' | 'visible';
}
export interface IContextMenuRect {
  left: number;
  spanId: number | string;
  spanName: string;
  top: number;
}
// 用于标识根节点
export interface ITipsDetail {
  data?: number | string;
  dataText?: string;
  diffData?: number | string;
  diffDuration?: string;
  diffValue?: number | string;
  duration?: string;
  id?: number | string;
  left?: number; // 提示框左边距离画布左边的距离
  mark?: BaseDataType['diff_info']['mark'];
  proportion?: number | string;
  title?: string;
  top?: number; // 提示框上边距离画布上边的距离
}
/**
 * 表示一个缩放矩形的接口
 */
export interface IZoomRect {
  left: number; // 矩形左边距离画布左边的距离
  width: number; // 矩形的宽度
}

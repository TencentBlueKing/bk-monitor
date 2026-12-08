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

/**
 * IP 选择器节点转换工具（无 UI / CSS 依赖）
 * 供 Step2 首屏与其它业务在不拉起 BkIpSelector 大 chunk 时复用。
 */

export type INodeType = 'DYNAMIC_GROUP' | 'INSTANCE' | 'SERVICE_TEMPLATE' | 'SET_TEMPLATE' | 'TOPO';

export interface IMeta {
  bk_biz_id: number;
  scope_id: string;
  scope_type: 'biz';
}

export interface ICloudArea {
  id: number;
  name: string;
}

export interface INode {
  id?: number;
  instance_id: number;
  object_id: 'biz' | 'module' | 'set';
  meta: IMeta;
}

export interface IHost {
  host_id: number;
  ip: string;
  cloud_area: ICloudArea;
  meta: IMeta;
}

export interface ITarget {
  // node_type = 'INSTANCE' => bk_host_id  ||  'TOPO' => bk_obj_id && bk_inst_id
  bk_biz_id: number;
  bk_obj_id?: 'module' | 'set';
  bk_inst_id?: number;
  bk_host_id?: number;
  biz_inst_id?: string;
  path?: string;
  children?: ITarget[];
  meta?: IMeta;
  ip?: string;
  bk_cloud_id?: number;
}

/**
 * 转换成标准的 IP 选择器选中数据
 */
export function toSelectorNode(
  nodes: { bk_host_id?: number; ip?: string; bk_cloud_id?: number; bk_obj_id?: string; bk_inst_id?: number }[],
  nodeType: INodeType,
) {
  if (!nodeType) {
    return nodes;
  }

  switch (nodeType) {
    case 'INSTANCE':
      return nodes.map(item => {
        // 增量数据只需使用 host_id
        if (item.bk_host_id) {
          return { host_id: item.bk_host_id };
        }
        // 兼容旧数据：没有 bk_host_id 时把 ip 和 cloud_id 传给组件，供组件内部定位 host_id
        return { host_id: undefined, ip: item.ip, cloud_area: { id: item.bk_cloud_id } };
      });
    case 'TOPO':
      return nodes.map(item => ({
        object_id: item.bk_obj_id,
        instance_id: item.bk_inst_id,
      }));
    case 'SERVICE_TEMPLATE':
    case 'SET_TEMPLATE':
    case 'DYNAMIC_GROUP':
      return nodes.map(item => ({
        id: item.bk_inst_id,
      }));
    default:
      return [];
  }
}

/**
 * 转换为具体场景需要的选中数据
 * needIpAndCloudArea 需要同时返回 ip 和 cloud_id
 */
export function toTransformNode(nodes: Array<IHost | INode>, nodeType: INodeType, needIpAndCloudArea = false) {
  if (!nodeType) {
    return [];
  }

  switch (nodeType) {
    case 'INSTANCE':
      return nodes.map((item: IHost) => {
        if (needIpAndCloudArea) {
          // 部分场景需要同时返回 host_id、ip、cloud_id，其中 ip、cloud_id 用于展示
          return {
            bk_host_id: item.host_id,
            ip: item.ip,
            bk_cloud_id: item.cloud_area.id,
          };
        }
        return { bk_host_id: item.host_id };
      });
    case 'TOPO':
      return nodes.map((item: INode) => ({
        bk_obj_id: item.object_id,
        bk_inst_id: item.instance_id,
      }));
    case 'SERVICE_TEMPLATE':
    case 'SET_TEMPLATE':
      return nodes.map((item: INode) => ({
        bk_obj_id: nodeType,
        bk_inst_id: item.id,
      }));
    case 'DYNAMIC_GROUP':
      return nodes.map((item: INode) => ({
        bk_obj_id: 'host',
        bk_inst_id: item.id,
      }));
    default:
      return [];
  }
}

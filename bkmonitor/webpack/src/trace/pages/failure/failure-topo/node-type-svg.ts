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

import Alert from '../../../static/img/failure/icon-alert.svg';
import NodeHostRaw from '../../../static/img/failure/icon-BCSNode.svg?raw';
import BcsService from '../../../static/img/failure/icon-BCSService.svg';
import BcsWorkload from '../../../static/img/failure/icon-BCSWorkload.svg';
import Service from '../../../static/img/failure/icon-fuwu.svg';
import Http from '../../../static/img/failure/icon-http.svg';
import Other from '../../../static/img/failure/icon-mc-service-unknown.svg';
import IdcSvg from '../../../static/img/failure/icon-mc-target-cloud.svg';
import PodSvg from '../../../static/img/failure/icon-Pod.svg';
import RackSvg from '../../../static/img/failure/icon-Rack.svg';
import AsyncBackend from '../../../static/img/failure/icon-renwu.svg';
import Db from '../../../static/img/failure/icon-shujuku.svg';
import Messaging from '../../../static/img/failure/icon-xiaoxizhongjianjian.svg';
import Rpc from '../../../static/img/failure/icon-yuanchengfuwu.svg';

/** 主机图标体积超过内联阈值，外链地址在页面里解码失败，改成 data URI */
const nodeHostIcon = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(NodeHostRaw)}`;

export const NODE_TYPE_SVG = {
  Idc: IdcSvg,
  IdcUnit: IdcSvg,
  Rack: RackSvg,
  BcsService,
  BcsWorkload,
  BkModule: Service,
  Service,
  Unknown: BcsService,
  BkNodeHost: nodeHostIcon,
  BcsNode: nodeHostIcon,
  BcsPod: PodSvg,
  Alert: Alert,
  http: Http,
  rpc: Rpc,
  db: Db,
  async_backend: AsyncBackend,
  messaging: Messaging,
  other: Other,
};

export const NODE_TYPE_ICON = {
  Idc: 'icon-mc-target-cloud',
  IdcUnit: 'icon-mc-target-cloud',
  Rack: 'icon-mc-rack',
  BkNodeHost: 'icon-mc-bcs-node',
  BcsNode: 'icon-mc-bcs-node',
  BcsPod: 'icon-mc-pod',
  BcsService: 'icon-mc-bcs-service',
  BcsWorkload: 'icon-mc-bcs-workload',
  BkModule: 'icon-fuwumokuai',
  Unknown: 'icon-mc-bcs-service',
  http: 'icon-wangye',
  rpc: 'icon-yuanchengfuwu',
  Service: 'icon-fuwumokuai',
  db: 'icon-shujuku',
  messaging: 'icon-xiaoxizhongjianjian',
  async_backend: 'icon-renwu',
  other: 'icon-mc-service-unknown',
};

/** 类型未进入上面两张表时，侧栏 / tooltip 使用的字体图标 */
export const NODE_TYPE_ICON_FALLBACK = 'icon-mc-custom-scene';
/** 与 icon-mc-custom-scene 相同字形，画布没有对应 svg */
export const NODE_TYPE_ICON_FALLBACK_TEXT = '\ue6fb';

const nodeTypeSvgMap = NODE_TYPE_SVG as Record<string, string>;
const nodeTypeIconMap = NODE_TYPE_ICON as Record<string, string>;

export const getNodeTypeSvg = (type: string) => nodeTypeSvgMap[type];

export const getNodeTypeIconClass = (type: string) => nodeTypeIconMap[type] || NODE_TYPE_ICON_FALLBACK;

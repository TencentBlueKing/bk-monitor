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

import { Component, Emit, Prop, Watch } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import { bulkEditStrategy, getTargetDetail } from 'monitor-api/modules/strategies';
import { deepClone } from 'monitor-common/utils';

import MonitorIpSelector from '../../../components/monitor-ip-selector/monitor-ip-selector';
import {
  getPanelListByObjectType,
  transformMonitorToValue,
  transformValueToMonitor,
} from '../../../components/monitor-ip-selector/utils';

import type {
  CountInstanceName,
  IIpV6Value,
  INodeType,
  TargetObjectType,
} from '../../../components/monitor-ip-selector/typing';

interface IStrategyIpv6Events {
  onChange: { nodeType: INodeType; objectType: TargetObjectType; value: IIpV6Value };
  onCloseDialog: boolean;
  onSave: boolean;
}
interface IStrategyIpv6Props {
  bizId?: number | string;
  cachePanelRequests?: boolean;
  checkedNodes?: any[];
  nodeType?: INodeType;
  objectType?: TargetObjectType;
  showDialog: boolean;
  strategyIds?: string[];
}
const HostTargetFieldMap = {
  TOPO: 'host_topo_node',
  INSTANCE: 'ip',
  SERVICE_TEMPLATE: 'host_service_template',
  SET_TEMPLATE: 'host_set_template',
  DYNAMIC_GROUP: 'dynamic_group',
};
const ServiceTargetFieldMap = {
  TOPO: 'service_topo_node',
  SERVICE_TEMPLATE: 'service_service_template',
  SET_TEMPLATE: 'service_set_template',
  DYNAMIC_GROUP: 'dynamic_group',
};

function resolveTargetField(objectType: TargetObjectType, nodeType: INodeType): string {
  return objectType === 'SERVICE' ? ServiceTargetFieldMap[nodeType] : HostTargetFieldMap[nodeType];
}

/** Only SERVICE is service-instance topology. null / NONE / HOST all persist as host targets. */
function resolveTargetObjectType(objectType?: string): TargetObjectType {
  return objectType === 'SERVICE' ? 'SERVICE' : 'HOST';
}

@Component
export default class StrategyIpv6 extends tsc<IStrategyIpv6Props, IStrategyIpv6Events> {
  // 是否显示弹窗
  @Prop({ default: false, type: Boolean }) showDialog: boolean;
  @Prop({ default: false, type: Boolean }) cachePanelRequests: boolean;
  // 策略id
  @Prop({ type: Array, default: () => [] }) strategyIds: string[];
  @Prop({ type: Array, default: () => [] }) checkedNodes: any[];

  @Prop({ type: String }) objectType: TargetObjectType;
  @Prop({ type: String }) nodeType: INodeType;
  @Prop({ type: [String, Number] }) bizId: number | string;
  ipCheckValue: IIpV6Value = {};
  panelList: string[] = [];
  ipNodeType: INodeType = 'TOPO';
  ipObjectType: TargetObjectType = null;
  loading = false;
  initialized = false;
  originValue: IIpV6Value = undefined;
  countInstanceType: CountInstanceName = 'host';
  /** True only after getTargetDetail returned a record for the first strategy. */
  targetDetailReady = false;
  private dialogController?: AbortController;
  private initTimer?: ReturnType<typeof setTimeout>;
  get hasStrategy() {
    return this.strategyIds?.length > 0;
  }
  // created() {
  //   if (this.objectType) {
  //     this.panelList = getPanelListByObjectType(this.objectType);
  //   }
  // }
  get serviceInstanceColumnList() {
    if (this.countInstanceType === 'service_instance') {
      return [
        {
          renderHead: h => h('span', this.$t('服务实例数')),
          renderCell: (h, row) => h('span', row.node.count || '--'),
        },
      ];
    }
    return undefined;
  }
  get dialogScope() {
    if (!this.showDialog) return '';
    // 获取目标详情期间仍可点选其他策略，此时 showDialog 可能始终为 true。
    return this.cachePanelRequests
      ? JSON.stringify([this.$store.getters.bizId, this.strategyIds, this.objectType])
      : 'dialog';
  }
  @Watch('dialogScope', { immediate: true })
  async onShowDialogChange(scope: string) {
    this.resetDialog();
    if (scope) {
      const controller = new AbortController();
      this.dialogController = controller;
      const { signal } = controller;
      if (this.hasStrategy) {
        // 策略增删目标
        const loaded = await this.getStrategyConfigTargets(signal);
        if (!loaded || signal.aborted) return;
      } else {
        // 新增策略
        this.ipNodeType = this.nodeType || 'TOPO';
        this.ipObjectType = resolveTargetObjectType(this.objectType);
        this.targetDetailReady = true;
      }
      if (this.checkedNodes?.length) {
        this.ipCheckValue = transformMonitorToValue(this.checkedNodes, this.ipNodeType) as IIpV6Value;
        this.originValue = deepClone(this.ipCheckValue);
      }
      this.countInstanceType = this.ipObjectType === 'SERVICE' ? 'service_instance' : 'host';
      this.panelList = getPanelListByObjectType(this.ipObjectType);
      this.initTimer = setTimeout(() => {
        this.initialized = true;
      }, 100);
    }
  }
  beforeDestroy() {
    this.resetDialog();
  }
  private resetDialog() {
    clearTimeout(this.initTimer);
    this.dialogController?.abort();
    this.loading = false;
    this.ipCheckValue = {};
    this.originValue = undefined;
    this.panelList = [];
    this.targetDetailReady = false;
    this.initialized = false;
  }
  @Emit('closeDialog')
  closeDialog(v: boolean) {
    this.resetDialog();
    return v;
  }
  failToLoadTargetDetail() {
    this.targetDetailReady = false;
    this.$bkMessage({ theme: 'error', message: this.$t('获取监控目标失败') });
    this.closeDialog(false);
    return false;
  }
  async getStrategyConfigTargets(signal: AbortSignal) {
    this.loading = true;
    this.targetDetailReady = false;
    const [strategyId] = this.strategyIds;
    if (typeof strategyId === 'undefined') {
      this.loading = false;
      return this.failToLoadTargetDetail();
    }
    try {
      const data = await getTargetDetail({ strategy_ids: [strategyId] }, { signal });
      if (signal.aborted) return false;
      const detail = data?.[strategyId];
      // Missing record: do not default to HOST or allow save.
      if (!detail) {
        return this.failToLoadTargetDetail();
      }
      const { target_detail, node_type, instance_type } = detail;
      // 单策略增删目标
      if (this.strategyIds.length === 1) {
        this.ipCheckValue = transformMonitorToValue(target_detail, node_type) as any;
        this.originValue = deepClone(this.ipCheckValue);
      }
      this.ipNodeType = node_type || 'TOPO';
      this.ipObjectType = resolveTargetObjectType(instance_type);
      this.targetDetailReady = true;
      return true;
    } catch {
      if (signal.aborted) return false;
      return this.failToLoadTargetDetail();
    } finally {
      if (!signal.aborted) this.loading = false;
    }
  }
  async handleIpChange(v: IIpV6Value) {
    this.ipCheckValue = v;
    if (this.hasStrategy) {
      if (!this.targetDetailReady) {
        this.$bkMessage({ theme: 'error', message: this.$t('获取监控目标失败') });
        return;
      }
      const data = transformValueToMonitor(v, this.ipNodeType);
      const nodeType = !data.length ? this.nodeType || this.ipNodeType : this.ipNodeType;
      const objectType = resolveTargetObjectType(this.ipObjectType);
      const success = await bulkEditStrategy({
        id_list: this.strategyIds,
        edit_data: {
          target: data.length
            ? [
                [
                  {
                    field: resolveTargetField(objectType, nodeType),
                    method: 'eq',
                    value: data,
                  },
                ],
              ]
            : [],
        },
      })
        .then(() => true)
        .catch(() => false);
      success && this.$bkMessage({ theme: 'success', message: this.$t('修改成功') });
      this.$emit('save', success);
    } else {
      this.$emit('change', {
        value: v,
        nodeType: this.ipNodeType,
        objectType: resolveTargetObjectType(this.ipObjectType),
      });
    }
  }
  render() {
    return (
      <div v-bkloading={{ isLoading: this.loading }}>
        {this.panelList.length > 0 && (
          <MonitorIpSelector
            key={this.dialogScope}
            class={this.countInstanceType === 'service_instance' ? 'service-instance-selector' : ''}
            countInstanceType={this.countInstanceType}
            mode={'dialog'}
            originalValue={this.originValue}
            panelList={this.panelList}
            panelRequestSignal={this.cachePanelRequests ? this.dialogController.signal : undefined}
            showDialog={this.initialized && this.showDialog}
            showViewDiff={!!this.originValue}
            value={this.ipCheckValue}
            onChange={this.handleIpChange}
            onCloseDialog={this.closeDialog}
            onTargetTypeChange={v => {
              this.ipNodeType = v;
            }}
          />
        )}
      </div>
    );
  }
}

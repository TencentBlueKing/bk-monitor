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

import { CheckboxGroup as TCheckboxGroup, Checkbox as TCheckbox, DatePicker as TDatePicker } from 'tdesign-vue-next';

import { MessagePlugin as TDesignMessage, Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

import { Component, Emit, Prop, Ref, Watch } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';


import dayjs from 'dayjs';
import isSameOrAfter from 'dayjs/plugin/isSameOrAfter';



import type { AngleType, EditModel, ResourceId, ResourceOption } from './authorization-list';

import './authorization-dialog.scss';

const { $i18n } = window.mainComponent;

interface IProps {
  modelValue?: boolean;
  rowData?: EditModel | null;
  spaceUid: number | string;
  viewType: AngleType;
  authorizer: string;

  // Public props/events already installed by the source decorators.
  "actionList": { id: string; name: string }[];
  'onUpdate:modelValue'?: (value: boolean) => void;
}

interface IEvents {
  onSuccess: boolean;
}

type AddType = 'alone' | 'batch';
interface ActionSelection { id: string; name: string; select: ResourceId[]; list: ResourceOption[]; }
interface UserAuthorization { authorized_user: string; action_id: string; resources: ResourceId[]; }

@Component({ emits: ['update:modelValue'] })
export default class AuthorizationDialog extends tsc<IProps, IEvents> {
  @Prop({ type: Boolean, default: false }) modelValue!: boolean;
  @Prop({ required: true, type: [Number, String] }) spaceUid!: number | string;
  @Prop({ required: true, type: String }) viewType!: AngleType;
  @Prop({ required: true, type: String }) authorizer!: string;
  @Prop({ required: false, type: Object, default: null }) rowData!: EditModel | null;
  @Prop({ required: true, type: Array, default: [] }) actionList!: { id: string; name: string }[];
  @Ref() formRef!: any;
  @Ref() actionFormRef!: any;

  resourceList: ResourceOption[] = [];
  /** 点开编辑时的被授权用户列表 */
  baseUserList: ((string))[] = [];
  exportUser = '';
  actionCatchSelectObj: Record<string, ResourceId[]> = {};
  actionSelectListObj: Record<string, ResourceOption[]> = {};
  authorizedUsersList: UserAuthorization[] = [];
  actionData = {
    actionShowList: [] as ActionSelection[],
  };
  loading = false;
  addType: AddType = 'alone';

  formData: EditModel = {
    action_id: '',
    authorized_users: [],
    resources: [],
    expire_time: '',
    action_multiple: [],
  };

  rules = {
    authorized_users: [{ required: true, message: $i18n.t('必填项'), trigger: 'all' }],
    action_id: [{ required: true, message: $i18n.t('必填项'), trigger: 'all' }],
    action_multiple: [{ required: true, message: $i18n.t('必填项'), trigger: 'all' }],
    resources: [{ required: true, message: $i18n.t('必填项'), trigger: 'all' }],
    expire_time: [{ required: true, message: $i18n.t('必填项'), trigger: 'change' }],
  };

  actionRules = {
    select: [{ required: true, message: $i18n.t('必填项'), trigger: 'all' }],
  };

  /** 编辑授权且为操作实例的弹窗 */
  get isResource() {
    return this.viewType === 'resource' && this.rowData;
  }

  get isAloneAddForm() {
    return this.addType === 'alone';
  }

  get authorizedFilterUsersList() {
    const userSet = new Set();
    return this.authorizedUsersList
      .map(item => {
        if (!userSet.has(item.authorized_user)) {
          userSet.add(item.authorized_user);
          return {
            id: item.authorized_user,
            name: item.authorized_user,
          };
        }
        return null;
      })
      .filter((item): item is NonNullable<typeof item> => Boolean(item));
  }

  get authorizedShowUsersList() {
    const userList = [
      {
        id: '__all__',
        name: window.mainComponent.$t('所有人'),
      },
    ];
    if (!this.formData.authorized_users.includes('__all__')) {
      userList.push(...this.authorizedFilterUsersList);
    }
    return userList;
  }

  @Watch('modelValue')
  async handleValueChange(val: boolean) {
    if (val) {
      this.authorizedUsersList = await this.getAuthListData();
      if (this.rowData) {
        for (const key of Object.keys(this.rowData ?? {})) {
          if (Array.isArray(this.rowData[key])) {
            this.formData[key].splice(0, this.formData[key].length, ...this.rowData[key]); // 清空数组
          } else {
            this.$set(this.formData, key, this.rowData[key]);
          }
        }

        await this.$nextTick(() => {
          this.formData.resources.splice(0, this.formData.resources.length, ...(this.rowData.resources || []));
        });
      } else {
        Object.assign(this.formData, {
          action_id: '',
          authorized_users: [],
          resources: [],
          expire_time: '',
          action_multiple: [],
        });
      }
      await this.clearInitializedValidation();
    }
  }

  async clearInitializedValidation() {
    await this.$nextTick();
    // change 校验是异步的，等待本轮校验完成后再清除，避免错误状态被写回。
    await Promise.allSettled([
      this.formRef?.validate(),
      this.actionFormRef?.validate(),
    ]);
    this.formRef?.clearValidate();
    this.actionFormRef?.clearValidate();
  }

  async handleActionChange(val: string) {
    if (!val || val === '-') {
      return;
    }
    this.formData.resources = [];
    this.resourceList = await this.getActionSelectList(val);
  }

  handleClickActionList(newVal: string[]) {
    this.actionData.actionShowList = newVal.map(item => {
      const newObj = {
        name: this.actionList.find(aItem => aItem.id === item)?.name ?? '',
        id: item,
        select: this.actionCatchSelectObj[item] ?? [],
        list: this.actionSelectListObj[item] ?? [],
      };
      return newObj;
    });
    for (const item of this.actionList) {
      if (!newVal.includes(item.id)) {
        this.actionCatchSelectObj[item.id] = [];
      }
      this.handleQuestAction(item.id);
    }
    this.formData.action_multiple = newVal;
  }

  async handleQuestAction(actionID: string) {
    const actionIndex = this.actionData.actionShowList.findIndex(item => item.id === actionID);
    if (!this.actionSelectListObj[actionID] && actionIndex >= 0) {
      this.actionData.actionShowList[actionIndex].list = await this.getActionSelectList(actionID);
      this.actionSelectListObj[actionID] = this.actionData.actionShowList[actionIndex].list;
    }
  }

  handleSelectExportConfig(user: unknown) {
    const userAuthorized = this.authorizedUsersList.filter(item => item.authorized_user === user);
    this.formData.action_multiple = [];
    for (const item of userAuthorized) {
      this.actionCatchSelectObj[item.action_id] = item.resources;
    }
    this.handleClickActionList(userAuthorized.map(item => item.action_id));
  }

  handleSelectAction(val: ResourceId[], action: ActionSelection) {
    this.actionCatchSelectObj[action.id] = val;
  }

  async getActionSelectList(val: string): Promise<any> {
    try {
      const res = await ServicesInstance.authorization.getByAction({
        query: {
          space_uid: this.spaceUid,
          action_id: val,
        },
      });
      return res?.data;
    } catch {
      return [];
    }
  }

  disabledDate(val: string|number|Date|dayjs.Dayjs|null|undefined) {
    const startDate = new Date(); // 当天
    const endDate = dayjs(startDate).add(1, 'year'); // 一年
    dayjs.extend(isSameOrAfter);
    // 小于当天或者大于一年的禁用
    return dayjs(val).isBefore(startDate, 'day') || dayjs(val).isSameOrAfter(endDate, 'day');
  }

  handleDateChange(val: string|number|Date|dayjs.Dayjs|null|undefined) {
    this.formData.expire_time = dayjs(val).format('YYYY-MM-DD 23:59:59');
  }

  @Emit('update:modelValue')
  handleCancel(val?: boolean) {
    this.loading = false;
    setTimeout(() => {
      this.addType = 'alone';
      this.actionSelectListObj = {};
      this.actionCatchSelectObj = {};
      this.actionData.actionShowList = [];
      this.authorizedUsersList = [];
      this.exportUser = '';
    }, 300);
    return val ?? !this.modelValue;
  }

  async handleConfirm() {
    try {
      const needsActionValidation = !this.isAloneAddForm && this.actionData.actionShowList.length > 0;
      const actionsValid = !needsActionValidation || (await this.actionFormRef?.validate()) === true;
      if (this.isAloneAddForm) {
        this.formData.action_multiple = ['-'];
      } else {
        this.formData.resources = [0];
        this.formData.action_id = '-';
      }
      if ((await this.formRef.validate()) !== true || !actionsValid) return;

      this.loading = true;
      let res: Record<string, any> | null = null;
      try {
        if (this.isAloneAddForm) {
          res = await this.authorizedRequest(this.formData);
        } else {
          const { action_multiple: actionMultiple, ...reset } = this.formData;
          const requestData = (actionMultiple ?? []).map(item => ({
            ...reset,
            action_id: item,
            resources: this.actionData.actionShowList.find(aItem => aItem.id === item)?.select || [],
          }));
          const resList = await Promise.all(requestData.map(item => this.authorizedRequest(item)));
          res = resList[0];
        }
        TDesignMessage('info', { content: res?.need_approval ? this.$t('已提交审批') : this.$t('操作成功') });
        this.handleCancel(false);
        this.$emit('success', res?.need_approval);
      } catch {
        // 授权失败时保留当前弹窗，错误由请求层统一处理
      } finally {
        this.loading = false;
      }
    } catch (error) {
      console.info(error);
    }
  }

  async authorizedRequest(formData: EditModel) {
    const { expire_time: expireTime, ...rest } = formData;
    return await ServicesInstance.authorization.createOrUpdateExternalPermission({
      data: {
        space_uid: this.spaceUid,
        ...rest,
        authorized_users: rest.authorized_users.map((val: string) => val.replace(/[\r\n]/g, '').trim()),

        ...(expireTime ? { expire_time: expireTime } : {}),
        authorizer: this.authorizer,
        operate_type: this.rowData ? 'update' : 'create',
        view_type: this.viewType === 'approval' ? 'user' : this.viewType,
      },
    });
  }

  handleUsersChange(val: string[]) {
    const lastCheck = val.at(-1);
    if (lastCheck === '__all__') {
      this.formData.authorized_users.splice(0, val.length, '__all__');
    } else if (val.includes('__all__')) {
      this.formData.authorized_users = val.filter(item => item !== '__all__');
    }
    // if (this.isResource) {
    //   // 若是编辑操作实例 不允许新增新的被授权人 只能删除
    //   this.formData.authorized_users = val.filter(item => this.baseUserList.includes(item));
    // }
  }

  /** 操作实例点开编辑时初始化授权人 */
  initUsersVal(val: unknown) {
    this.baseUserList = val ? this.formData.authorized_users : [];
  }

  async handleSelectAloneType(authorizeType: AddType) {
    this.addType = authorizeType;
    if (this.isAloneAddForm) {
      this.formData.action_id = '';
      this.formData.resources = [];
    } else {
      this.formData.action_multiple = [];
      this.actionCatchSelectObj = {};
      this.actionData.actionShowList = [];
    }
    await this.clearInitializedValidation();
  }

  // 获取被授权人，操作实例tab栏的列表数据
  async getAuthListData(): Promise<any> {
    try {
      const res = await ServicesInstance.authorization.getExternalPermissionList({
        query: {
          space_uid: this.spaceUid,
          view_type: 'user',
        },
      });
      return res?.data ?? [];
    } catch {
      return [];
    }
  }

  render() {
    const aloneAuthorizeSlot = () => {
      return (
        <div class='alone-authorize-fields'>
          <t-form-item required-mark={false}
            v-show={this.isAloneAddForm}
            name='authorized_users'
          >
            <div class='custom-label'>
              <span class='label required'>{this.$t('被授权人')}</span>
              <span class='hint'>({this.$t('批量粘贴请使用;进行分隔')})</span>
            </div>
            <bk-tag-input
              v-model={this.formData.authorized_users}
              minCollapsedNum={1}
              allow-create={true}
              disabled={!!this.rowData && this.viewType === 'user'}
              list={this.authorizedShowUsersList}
              separator=';'
              trigger='focus'
              free-paste
              has-delete-icon
              onChange={this.handleUsersChange}
            />
          </t-form-item>

          <t-form-item required-mark={false}
            v-show={this.isAloneAddForm}
            name='action_id'
          >
            <div class='custom-label'>
              <span class='label required'>{this.$t('操作权限')}</span>
              <span class='hint'>
                ({this.$t('来源于授权人:')} {this.authorizer})
              </span>
            </div>
            <t-select
              popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
              v-model={this.formData.action_id}
              clearable={false}
              disabled={!!this.rowData}
              onChange={this.handleActionChange}
            >
              {() => this.actionList.map(item => (
                <t-option
                  value={item.id}
                  key={item.id}
                  label={String(item.name ?? item.id ?? '')}
                />
              ))}
            </t-select>
          </t-form-item>

          <t-form-item required-mark={false}
            v-show={this.isAloneAddForm}
            name='resources'
          >
            <div class='custom-label'>
              <span class='label required'>{this.$t('操作实例')}</span>
              <span class='hint'>
                ({this.$t('来源于授权人:')} {this.authorizer})
              </span>
            </div>
            <t-select
              clearable
              popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
              v-model={this.formData.resources}
              minCollapsedNum={1}
              disabled={!!this.rowData && this.viewType === 'resource'}
              multiple
              filterable
            >
              {() => this.resourceList.map(item => (
                <t-option
                  value={item.uid}
                  key={item.uid}
                  label={String(item.text ?? item.uid ?? '')}
                />
              ))}
            </t-select>
          </t-form-item>
        </div>
      );
    };

    const batchAuthorizeSlot = () => {
      return (
        <div
          class={{
            'batch-authorize-fields': true,
            'has-action-fields': !this.isAloneAddForm && !this.rowData && this.actionData.actionShowList.length > 0,
          }}
          style='margin-bottom: 8px;'
        >
          <i18n
            class='import-user-content'
            v-show={!(this.isAloneAddForm || this.rowData)}
            path='导入{0}的权限配置'
          >
            <t-select
              clearable
              style='width: 120px; display: inline-block; vertical-align: middle;'
              v-model={this.exportUser}
              placeholder={this.$t('请选择')}
              size='small'
              popupProps={{ overlayClassName: 'bklog-native-select-popup', overlayInnerStyle: { minWidth: '200px' } }}
              filterable
              onChange={this.handleSelectExportConfig}
            >
              {() => this.authorizedFilterUsersList.map(item => (
                <t-option
                  value={item.id}
                  key={item.id}
                  label={String(item.name ?? item.id ?? '')}
                />
              ))}
            </t-select>
          </i18n>

          <t-form-item required-mark={false}
            v-show={!this.isAloneAddForm}
            name='authorized_users'
          >
            <div class='custom-label'>
              <span class='label required'>{this.$t('被授权人')}</span>
              <span class='hint'>({this.$t('批量粘贴请使用;进行分隔')})</span>
            </div>
            <bk-tag-input
              v-model={this.formData.authorized_users}
              minCollapsedNum={1}
              allow-create={true}
              disabled={!!this.rowData && this.viewType === 'user'}
              list={this.authorizedShowUsersList}
              separator=';'
              trigger='focus'
              free-paste
              has-delete-icon
              onChange={this.handleUsersChange}
            />
          </t-form-item>

          <t-form-item required-mark={false}
            v-show={!(this.isAloneAddForm || this.rowData)}
            name='action_multiple'
          >
            <div class='custom-label'>
              <span class='label required'>{this.$t('操作权限')}</span>
              <span class='hint'>({this.$t('至少选择一个操作权限')})</span>
            </div>
            <TCheckboxGroup
              v-model={this.formData.action_multiple}
              onChange={(value) => { if (value.every(item => typeof item === 'string')) (this.handleClickActionList)(value); }}
            >
              {this.actionList.map(item => (
                <TCheckbox
                  key={item.id}
                  value={item.id}
                >
                  {item.name}
                </TCheckbox>
              ))}
            </TCheckboxGroup>
          </t-form-item>

          <t-form required-mark-position='right'
            ref='actionFormRef'
            label-align='top'
            {...{
              ...{
                data: this.actionData,
              },
            }}
          >
            {this.actionData.actionShowList.map((action, index) => (
              <t-form-item required-mark={false}
                key={action.name}
                v-show={!(this.isAloneAddForm || this.rowData)}
                name={`actionShowList.${index}.select`}
                rules={this.actionRules.select}
              >
                <div class='custom-label'>
                  <span class='label required'>{action.name}</span>
                </div>
                <t-select
                  clearable
                  popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                  v-model={action.select}
                  minCollapsedNum={1}
                  disabled={!!this.rowData && this.viewType === 'resource'}
                  multiple
                  filterable
                  onChange={(v: ResourceId[]) => this.handleSelectAction(v, action)}
                >
                  {() => action.list.map((item: { uid: any; text: any; }) => (
                    <t-option
                      value={item.uid}
                      key={item.uid}
                      label={String(item.text ?? item.uid ?? '')}
                    />
                  ))}
                </t-select>
              </t-form-item>
            ))}
          </t-form>
        </div>
      );
    };

    return (
      <t-dialog
        v-slots={{
          footer: () => (
            <div>
              <TButton
                style='margin-right: 8px'
                loading={this.loading}
                theme='primary'
                onClick={this.handleConfirm}
              >
                {this.$t('确认')}
              </TButton>
              <TButton
                theme='default'
                onClick={() => this.handleCancel(false)}
              >
                {this.$t('取消')}
              </TButton>
            </div>
          ),
        }}
        draggable={false}
        closeOnOverlayClick={false}
        closeOnEscKeydown={true}
        confirmLoading={this.loading}
        width={480}
        attach={'body'}
        visible={this.modelValue}
        header={this.$t(this.rowData ? '编辑授权' : '添加授权')}
        onClose={() => { (this.initUsersVal)(false); (this.handleCancel)(); }}
      >
        <t-form required-mark-position='right'
          ref='formRef'
          class='authorization-form'
          label-align='top'
          {...{
            ...{
              data: this.formData,
              rules: this.rules,
            },
          }}
        >
          {!this.rowData && (
            <div class='select-group bk-button-group' data-bklog-button-group='connected'>
              <TButton
                aria-pressed={this.isAloneAddForm}
                theme='default'
                variant='base'
                onClick={() => this.handleSelectAloneType('alone')}
              >
                {$i18n.t('单独授权')}
              </TButton>
              <TButton
                aria-pressed={!this.isAloneAddForm}
                theme='default'
                variant='base'
                onClick={() => this.handleSelectAloneType('batch')}
              >
                {$i18n.t('批量授权')}
              </TButton>
            </div>
          )}

          {aloneAuthorizeSlot()}
          {batchAuthorizeSlot()}

          {!this.isResource && (
            <t-form-item required-mark={false}
              name='expire_time'
            >
              <div class='custom-label'>
                <span class='label required'>{this.$t('截止时间')}</span>
              </div>
              <TDatePicker
                clearable={false}
                format='YYYY-MM-DD HH:mm:ss'
                valueType='YYYY-MM-DD HH:mm:ss'
                disableDate={date => this.disabledDate(date instanceof Date ? date : new Date(date))}
                value={this.formData.expire_time}
                onChange={value => {
                  if (typeof value === 'string') this.handleDateChange(value);
                }}
              />
            </t-form-item>
          )}
        </t-form>
      </t-dialog>
    );
  }
}

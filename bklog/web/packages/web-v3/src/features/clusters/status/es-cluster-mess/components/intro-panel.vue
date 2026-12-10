<!-- eslint-disable vue/no-v-html -->
<!--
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
-->

<template>
  <div class="illustrate-panel">
    <div :class="`right-window ${isOpenWindow ? 'window-active' : ''}`">
      <!-- <span class="bk-icon icon-more"></span> -->
      <div
        class="create-btn details"
        @click="handleActiveDetails(null)"
      >
        <span
          :style="`color:${isOpenWindow ? 'var(--bklog-brand-primary);' : ''}`"
          class="bk-icon icon-text-file"
        ></span>
      </div>
      <div class="top-title">
        <p>{{ $t('说明文档') }}</p>
        <div
          class="create-btn close"
          @click="handleActiveDetails(false)"
        >
          <span class="bk-icon icon-minus-line"></span>
        </div>
      </div>
      <div class="help-main">
        <div
          v-for="(item, index) of customTypeIntro"
          :key="index"
          class="help-md-container"
        >
          <div
            class="help-md"
            v-html="$xss(item.help_md)"
          ></div>
          <template v-if="item.button_list.length">
            <div
              v-for="(sItem, sIndex) of item.button_list"
              :key="sIndex"
            >
              <a
                v-if="sItem.type === 'blank'"
                class="help-a-link"
                :href="sItem.url"
                target="_blank"
              >
                {{ $t('跳转至') }}{{ item.name }}
                <span class="bklog-icon bklog-tiaozhuan"></span>
              </a>
              <t-button :variant="(true) ? 'outline' : 'base'"
                v-else
                class="wx-button"

                size="small"
                theme="primary"
                @click="handleCreateAGroup(sItem)"
                >{{ $t('一键拉群') }}</t-button
              >
            </div>
          </template>
        </div>
      </div>
    </div>
    <t-dialog
      :close-on-overlay-click="false"
      :close-on-esc-keydown="true"
      :width="'600'"
      :footer="true"
      :attach="'body'"
      :visible="isShowDialog"
      :header="$t('一键拉群')"
      @close="() => { isShowDialog = false; (handleCancelQWGroup)(); }"
      @confirm="async () => { isShowDialog = false; await (handleSubmitQWGroup)(); }"
    >
      <div class="group-container">
        <div class="group-title-container">
          <div class="qw-icon">
            <span class="bklog-icon bklog-qiyeweixin"></span>
          </div>
          <div class="hint">
            <p>{{ $t('一键拉群功能') }}</p>
            <p>{{ $t('可以通过企业微信将需求的相关人员邀请到一个群里进行讨论') }}</p>
          </div>
        </div>
        <div class="group-body-container">
          <bk-user-selector
            :api="userApi"
            :empty-text="$t('无匹配人员')"
            :placeholder="$t('请选择群成员')"
            :tag-clearable="false"
            :value="formDataAdmin"
            @change="handleChangePrincipal"
          >
          </bk-user-selector>
        </div>
      </div>
    </t-dialog>
  </div>
</template>

<script>
import { mapState as mapPiniaState } from 'pinia';
import { useApplicationStore } from '@/app/state/domains/application-store';

import { MessagePlugin as TDesignMessage } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

  import BkUserSelector from '@/shared/ui/user-selector/legacy-contract';


  export default {
  emits: ["handle-active-details","handleActiveDetails"],

    components: {
      BkUserSelector,
    },
    props: {
      isOpenWindow: {
        type: Boolean,
        default: true,
      },
    },
    data() {
      return {
        isShowDialog: false,
        formDataAdmin: [], // 用户数据名
        baseAdmin: [], // 本人和列表里的人物，不能够进行删除操作
        chatName: '', // 群聊名称
        userApi: window.BK_LOGIN_URL,
      };
    },
    computed: {
      ...mapPiniaState(useApplicationStore, {
        userMeta: state => state.userMeta,
      }),
      ...mapPiniaState(useApplicationStore, {
        globalsData: state => state.globals.globalsData,
      }),
      esSourceList() {
        const { es_source_type: esSourceList } = this.globalsData;
        return esSourceList || [];
      },
      customTypeIntro() {
        return this.filterSourceShow(this.esSourceList) || [];
      },
    },
    methods: {
      filterSourceShow(list) {
        const filterList = list.filter(item => item.help_md || item.button_list.length);
        // help_md赋值标题
        const showList = filterList.reduce((pre, cur) => {
          const helpMd = `<h1>${cur.name}</h1>\n${cur.help_md}`;
          pre.push({
            ...cur,
            help_md: helpMd,
          });
          return pre;
        }, []);
        return showList || [];
      },
      handleActiveDetails(state) {
        this.$emit('handle-active-details', state ? state : !this.isOpenWindow);
      },
      handleCreateAGroup(adminList) {
        this.isShowDialog = true;
        this.chatName = adminList.chat_name;
        // 创建新的群聊时带上本人和默认人员
        this.formDataAdmin = adminList.users.concat([this.userMeta.username]);
        // 用于存储本人和默认人员 不能进行删除
        this.baseAdmin = structuredClone(this.formDataAdmin);
      },
      handleSubmitQWGroup() {
        const data = {
          user_list: this.formDataAdmin,
          name: this.chatName,
        };
        ServicesInstance.collect.createWeWork({
            data,
          })
          .then(res => {
            if (res.data) {
              TDesignMessage("success", { content: this.$t('创建成功') });
            }
          })
          .catch(() => {
            TDesignMessage("error", { content: this.$t('创建失败') });
          });
      },
      handleCancelQWGroup() {
        this.formDataAdmin = [];
        this.baseAdmin = [];
        this.chatName = '';
      },
      handleChangePrincipal(val) {
        // 删除操作时保留原来的基础人员
        const setList = new Set([...this.baseAdmin, ...val]);
        this.formDataAdmin = [...setList];
      },
    },
  };
</script>

<style lang="scss">
@use '@/shared/styles/mixins/flex' as *;
  @use '@/shared/styles/mixins/scroller' as *;
  .illustrate-panel {
    width: 100%;
    height: 100%;

    .right-window {
      position: absolute;
      width: 100%;
      height: 100vh;
      padding: 16px 0 0 24px;
      color: var(--bk-text-body);
      background: var(--bklog-surface);
      border-left: 1px solid var(--bk-border-strong);

      .top-title {
        height: 28px;
      }

      h1 {
        margin: 26px 0 10px;
        font-size: 12px;
        font-weight: 700;

        &:first-child {
          margin-top: 0;
        }
      }

      ul {
        margin-left: 10px;

        li {
          margin-top: 8px;
          font-size: 12px;
          list-style: inside;
        }
      }

      p {
        font-size: 12px;
      }

      pre {
        padding: 10px 14px;
        margin: 0;
        margin-top: 6px;
        overflow-x: auto;
        background: #f4f4f7;

        @include scroller;
      }

      code {
        color: #bf6f84;
        background: #f4eaee;
      }

      .help-main {
        height: calc(100vh - 180px);
        padding-right: 24px;
        overflow-y: auto;
      }

      .help-md-container {
        padding: 16px 0;
        border-bottom: 1px solid #eaebf0;

        .help-md {
          a {
            display: inline-block;
            color: var(--bklog-brand-primary);
          }
        }

        .help-a-link {
          display: inline-block;
          margin: 10px 0;
          font-size: 12px;
          color: var(--bklog-brand-primary);

          span {
            display: inline-block;
            transform: translateY(-1px);
          }
        }

        .wx-button {
          margin: 10px 0;
        }
      }
    }

    .create-btn {
      position: absolute;
      z-index: var(--bklog-z-dropdown);
      width: 24px;
      height: 24px;

      @include flex-center;

      &.details {
        position: fixed;
        top: 64px;
        right: 16px;
        transform: rotateZ(360deg) rotateX(180deg);

        @include flex-center;
      }

      &.close {
        top: 10px;
        right: 16px;
      }

      &:hover {
        color: var(--bklog-brand-primary);
        cursor: pointer;
        background: #f0f1f5;
        border-radius: 2px;
      }
    }
  }

  .group-container {
    .group-title-container {
      display: flex;
      align-items: center;
      padding: 0 2px 10px;

      .qw-icon {
        margin-right: 10px;
        font-size: 38px;
        color: var(--bklog-brand-primary);
      }
    }

    .group-body-container {
      height: 100px;

      & .user-selector {
        width: 100%;

        /* stylelint-disable-next-line declaration-no-important */
        height: 100% !important;
      }

      .user-selector-input {
        /* stylelint-disable-next-line declaration-no-important */
        height: 100% !important;
      }
    }
  }
</style>

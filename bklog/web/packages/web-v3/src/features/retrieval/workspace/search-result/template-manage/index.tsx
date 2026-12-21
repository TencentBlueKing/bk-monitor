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

import { MessagePlugin as TDesignMessage, Button as TButton, Popup as TPopup } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

import { defineComponent, onMounted, ref } from 'vue';

import OtherImport from '@/features/index-sets/import-from-other/index';
import RuleConfigOperate from '@/features/cleaning/rule-config/index';
import RuleTable from '@/features/cleaning/rule-table/index';
import useLocale from '@/shared/composables/use-locale';
import { type RuleTemplate } from '@/features/retrieval/services/log-clustering';

import dayjs from 'dayjs';
import { useRoute, useRouter } from 'vue-router';


import CreateTemplate from './create-template/index';
import IndexSetList from './index-set-list/index';
import TemplateList from './template-list/index';

import './index.scss';

export type TemplateItem = RuleTemplate & { ruleList: Record<string, any>[] };

export default defineComponent({
  name: 'TemplateManage',
  components: {
    CreateTemplate,
    RuleConfigOperate,
    RuleTable,
    OtherImport,
    IndexSetList,
    TemplateList,
  },
  setup() {
    const { t } = useLocale();
    const route = useRoute();
    const router = useRouter();

    const templateListRef = ref<any>(null);
    const ruleConfigOperateRef = ref<any>(null);
    const ruleTableRef = ref<any>(null);
    const isShowOtherImport = ref(false);
    const searchPlaceholderValue = ref('');
    const currentRuleList = ref<TemplateItem['ruleList']>([]);
    const currentTemplate = ref<TemplateItem>();

    const { collectorConfigId, templateId } = route.query;

    let inputDocument: HTMLInputElement;

    const handleChooseTemplate = (item: TemplateItem) => {
      currentTemplate.value = item;
      currentRuleList.value = item.ruleList;
    };

    const inputFileEvent = () => {
      // 检查文件是否选择:
      if (!inputDocument.value) return;
      const file = inputDocument.files![0];
      // 读取文件:
      const reader = new FileReader();
      reader.onload = (e: any) => {
        try {
          const list = Object.values(JSON.parse(e.target.result)).map((item: any, index: number) => {
            if (!item.placeholder || !String(item.rule)) throw new Error('无效的json');
            return {
              [item.placeholder]: String([item.rule]),
              __Index__: index,
            };
          });
          currentRuleList.value = list;
        } catch (err) {
          console.error(err);
          TDesignMessage("error", { content: t('不是有效的json文件') });
        }
      };
      // 以Text的形式读取文件:
      reader.readAsText(file);
    };

    const handleSearchPlaceholder = () => {
      ruleTableRef.value.search(searchPlaceholderValue.value);
    };

    const handleReset = () => {
      currentRuleList.value = currentTemplate.value!.ruleList;
    };

    /** 导出规则 */
    const handleExportRule = () => {
      const ruleList = ruleTableRef.value.getRuleList();
      if (!ruleList.length) {
        TDesignMessage("error", { content: t('聚类规则为空，无法导出规则') });
        return;
      }
      const eleLink = document.createElement('a');
      const time = `${dayjs().format('YYYYMMDDHHmmss')}`;
      eleLink.download = `bk_log_search_download_${time}.json`;
      eleLink.style.display = 'none';
      const jsonStr = ruleList.reduce((pre: { [x: string]: { placeholder: string; rule: unknown; }; }, cur: { [s: string]: unknown; }|ArrayLike<unknown>, index: string|number) => {
        const entriesArr = Object.entries(cur);
        pre[index] = {
          placeholder: entriesArr[0][0],
          rule: entriesArr[0][1],
        };
        return pre;
      }, {});
      // 字符内容转变成blob地址
      const blob = new Blob([JSON.stringify(jsonStr, null, 4)]);
      eleLink.href = URL.createObjectURL(blob);
      // 触发点击
      document.body.appendChild(eleLink);
      eleLink.click();
      document.body.removeChild(eleLink);
    };

    const initInputType = () => {
      const uploadEl = document.createElement('input');
      uploadEl.type = 'file';
      uploadEl.style.display = 'none';
      uploadEl.addEventListener('change', inputFileEvent);
      inputDocument = uploadEl;
    };

    const handleConfirmFromOtherIndexSet = (list: any) => {
      currentRuleList.value = list;
    };

    const handleClickRouteBack = () => {
      router.push({
        name: 'retrieve',
        query: {
          tab: 'clustering',
        },
      });
    };

    const handleSubmit = () => {
      ServicesInstance.logClustering.updateTemplateName({
          params: {
            regex_template_id: currentTemplate.value?.id,
          },
          data: {
            predefined_varibles: ruleTableRef.value.getRuleListBase64(),
            template_name: currentTemplate.value?.template_name,
          },
        })
        .then(res => {
          if (res.code === 0) {
            TDesignMessage("success", { content: t('更新成功') });
            handleTemplateListRefresh();
          }
        })
        .catch(err => {
          console.error(err);
        })
        .finally(() => {
          ruleConfigOperateRef.value?.setSaveLoading(false);
        });
    };

    const handleTemplateListRefresh = () => {
      templateListRef.value.refresh();
    };

    onMounted(() => {
      initInputType();
    });

    return () => (
      <div class='retrieve-template-manage-page'>
        <div class='header-main'>
          <span onClick={handleClickRouteBack}>
            <log-icon
              class='back-icon'
              type='arrows-left'
              common
            />
          </span>
          <span class='title'>{t('模板管理')}</span>
        </div>
        <div class='content-main'>
          <TemplateList
            ref={templateListRef}
            defaultId={Number(templateId)}
            onChooseTemplate={handleChooseTemplate}
          />
          <div class='config-main'>
            <div class='template-config-main'>
              <div class='rule-config-main'>
                <div class='config-title'>
                  <div class='title'>{t('模板配置')}</div>
                  <div class='split-line'></div>
                  <div class='template-name'>{currentTemplate.value?.template_name}</div>
                </div>
                <div class='rule-operate-main'>
                  <div class='operate-btns'>
                    <TPopup
                      attach='body'
                      placement='bottom-left'
                      popperOptions={{ strategy: 'fixed' }}
                      overlayClassName='bklog-dropdown-popup'
                      v-slots={{
                        default: () => (
                          <div>
                            <TButton theme='default' variant='outline'
                              class='operate-btn'
                              data-test-id='LogCluster_button_addNewRules'
                            >
                              {t('导入')}
                            </TButton>
                          </div>
                        ),
                        content: () => (
                          <ul class='bk-dropdown-list'>
                            <li>
                              <a
                                href='javascript:;'
                                onClick={() => inputDocument.click()}
                              >
                                {t('本地导入')}
                              </a>
                            </li>
                            <li>
                              <a
                                href='javascript:;'
                                onClick={() => (isShowOtherImport.value = true)}
                              >
                                {t('其他索引集导入')}
                              </a>
                            </li>
                          </ul>
                        ),
                      }}
                    />
                    <TButton theme='default' variant='outline'
                      class='operate-btn'
                      onClick={handleExportRule}
                    >
                      {t('导出')}
                    </TButton>
                  </div>
                  <t-input
                    style='width: 480px'
                    placeholder={t('搜索 占位符')}
                    v-slots={{ suffix: () => <i class='bk-icon icon-search' onClick={() => handleSearchPlaceholder()} /> }}
                    value={searchPlaceholderValue.value}
                    clearable
                    onChange={(value: string) => (searchPlaceholderValue.value = value)}
                    onClear={() => handleSearchPlaceholder()}
                    onEnter={handleSearchPlaceholder}
                  />
                </div>
                <rule-table
                  ref={ruleTableRef}
                  ruleList={currentRuleList.value}
                  onRuleListChange={(list: Record<string,any>[]) => (currentRuleList.value = list)}
                />
              </div>
              <index-set-list
                list={currentTemplate.value?.related_index_set_list}
                onRefresh={handleTemplateListRefresh}
              />
            </div>
            <rule-config-operate
              ref={ruleConfigOperateRef}
              collectorConfigId={collectorConfigId}
              ruleList={currentRuleList.value}
              onReset={handleReset}
              onSubmit={handleSubmit}
            />
          </div>
        </div>
        <other-import
          isShow={isShowOtherImport.value}
          onShowChange={(value: boolean) => (isShowOtherImport.value = value)}
          onSuccess={handleConfirmFromOtherIndexSet}
        />
      </div>
    );
  },
});

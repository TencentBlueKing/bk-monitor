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


import { useApplicationStore } from '@/app/state/domains/application-store';
import { Button as TButton, Dialog as TDialog, Input as TInput } from 'tdesign-vue-next';
import { defineComponent, ref, computed, watch, nextTick, onUnmounted, toRaw, markRaw } from 'vue';

import $http from '@/platform/http/index';
import useLocale from '@/shared/composables/use-locale';
import { useNavMenu } from '@/shared/composables/use-nav-menu';
import { getAllSpaceList } from '@/app/bootstrap/preload';
import { SPACE_TYPE_MAP } from '@/app/state/constant';
import { BK_LOG_STORAGE } from '@/app/state/store.type.ts';
import { debounce } from 'throttle-debounce';
import { useRouter, useRoute } from 'vue-router';

import * as authorityMap from '../../lib/authority-map';

import useListSort, { isExactHiddenMatch, isExactSearchFieldMatch } from '../../composables/use-list-sort';
import { useUserConfiguration } from '@/shared/composables/use-user-configuration';
import List from './list';
import { buildSpaceChoiceRows } from './space-choice-list';
import { buildSpaceRecoveryLocation, buildSpaceSwitchQuery, omitRouteIndexId } from './space-switch-route';

import './index.scss';
import NavigationSkeleton from '@/shared/ui/loading/navigation-skeleton';
import { useOverlayZIndex } from '@/shared/global/overlay/use-overlay-z-index';


export type ThemeType = 'dark' | 'light';

export default defineComponent({
  emits: ["space-change","spaceChange"],

  name: 'BkSpaceChoice',
  props: {
    isExpand: { type: Boolean, default: true },
    theme: { type: String, default: 'dark' },
    isExternalAuth: { type: Boolean, default: false },
    canSetDefaultSpace: { type: Boolean, default: false },
  },
  setup(props, { emit }) {
    const userConfiguration = useUserConfiguration();
    const { t } = useLocale();
    const BIZ_SELECTOR_COMMON_MAX = 5; // 常用业务缓存最大个数

    const store = useApplicationStore();
    const route = useRoute();
    const router = useRouter();
    const navMenu = useNavMenu({ t });

    const mySpaceList = navMenu.mySpaceList;
    const checkSpaceChange = navMenu.checkSpaceChange;
    const spaceBgColor = ref('#3799BA');
    const showBizList = ref(false);
    const bizListZIndex = useOverlayZIndex(showBizList, 'DROPDOWN');
    const searchInputValue = ref('');
    const keyword = ref('');
    const searchTypeId = ref('');
    const exterlAuthSpaceName = ref('');
    const showDialog = ref(false);
    const defaultSpace = ref(null); // 当前弹窗中选中的业务
    const isSetBizIdDefault = ref(true); // 设为默认or取消默认
    const setDefaultBizIdLoading = ref(false); // 设置默认业务时的 loading 状态
    const DEFAULT_BIZ_ID_KEY = 'DEFAULT_BIZ_ID';
    const refRootElement = ref<HTMLElement>(null);

    const isExternal = computed(() => store.isExternal);
    // 首屏只加载当前空间，全量空间列表由 getAllSpaceList 异步补齐
    const spaceListLoading = computed(() => !store.spaceListLoaded);
    const rawSpaceList = computed(() => toRaw(mySpaceList.value));

    const menuSearchInput = ref();
    const spaceTypeListElement = ref<HTMLUListElement | null>(null);
    const bizBoxWidth = ref(418);
    const selectedIndex = ref(-1); // 当前键盘选中的索引

    const commonListIdsLog = computed(() => store.storage[BK_LOG_STORAGE.COMMON_SPACE_ID_LIST] ?? []);
    const spaceUid = computed(() => store.storage[BK_LOG_STORAGE.BK_SPACE_UID]);

    // 业务名称和首字母
    const bizName = computed(() => {
      if (props.isExternalAuth && !!exterlAuthSpaceName.value) {
        return exterlAuthSpaceName.value;
      }
      if (store.spaceResolveFailed && !props.isExternalAuth) {
        return t('请选择业务');
      }
      return rawSpaceList.value.find(item => item.space_uid === spaceUid.value)?.space_name ?? t('请选择业务');
    });
    const bizNameIcon = computed(() => {
      return bizName.value?.[0]?.toLocaleUpperCase() ?? '';
    });
    // A resolved current space can render immediately; the full dropdown list loads independently.
    const spaceLabelLoading = computed(() => spaceListLoading.value && !store.spaceResolveFailed
      && !(props.isExternalAuth && exterlAuthSpaceName.value)
      && !mySpaceList.value.some(item => item.space_uid === spaceUid.value && item.space_name));

    // 是否展示空间类型列表
    const showSpaceTypeIdList = computed(() => !isExternal.value && spaceTypeIdList.value.length > 1);
    // The store replaces this snapshot on load and on item patches. Keep the
    // O(n) permission pass off the dropdown's render path.
    const spaceChoices = computed(() => {
      const typeIds = new Set<string>();
      const permitted: typeof rawSpaceList.value = [];
      const demoUid = isExternal.value ? '' : store.demoUid;
      const demoId = isExternal.value || demoUid ? '' : String((window as any).DEMO_BIZ_ID ?? '').trim();
      let demo: (typeof permitted)[number] | undefined;
      for (const item of rawSpaceList.value) {
        typeIds.add(String(item.space_type_id));
        if (item.space_type_id === 'bkci' && item.space_code) {
          typeIds.add('bcs');
        }
        if (item.permission?.[authorityMap.VIEW_BUSINESS]) permitted.push(item);
        if (!demo && (demoUid
          ? item.space_uid === demoUid
          : demoId && (item.bk_biz_id === demoId || item.space_id === demoId || String(item.id) === demoId))) {
          demo = item;
        }
      }
      return { typeIds, permitted: markRaw(permitted), demo };
    });
    const demoSpace = computed(() => spaceChoices.value.demo);
    const spaceTypeIdList = computed(() => Array.from(spaceChoices.value.typeIds, key => {
      const type = SPACE_TYPE_MAP[key as keyof typeof SPACE_TYPE_MAP];
      return {
        id: key,
        name: type?.name || t('未知'),
        styles: (props.theme === 'dark' ? type?.dark : type?.light) || {},
      };
    }));

    // 点击下拉框外内容，收起下拉框
    const handleGlobalClick = (e: MouseEvent) => {
      const target = e.target as HTMLElement;
      const isInside = refRootElement.value?.contains(target);
      if (!isInside) {
        handleClickOutSide();
      }
    };

    // 监听showBizList
    watch(showBizList, async val => {
      if (val) {
        document.addEventListener('click', handleGlobalClick);
        document.addEventListener('keydown', handleKeyDown);
        selectedIndex.value = -1; // 重置选中索引
        await nextTick();
        if (!showBizList.value) return;
        bizBoxWidth.value = Math.max(394, spaceTypeListElement.value?.clientWidth ?? 394) + 24;
        menuSearchInput.value?.focus();
      } else {
        document.removeEventListener('click', handleGlobalClick);
        document.removeEventListener('keydown', handleKeyDown);
        selectedIndex.value = -1; // 重置选中索引
      }
    });

    // 在组件卸载时清除监听
    onUnmounted(() => {
      document.removeEventListener('click', handleGlobalClick);
      document.removeEventListener('keydown', handleKeyDown);
      debounceUpdateRouter.cancel?.();
      handleBizSearchDebounce.cancel();
    });

    const baseFilteredList = computed(() => {
      const type = searchTypeId.value;
      const { permitted } = spaceChoices.value;
      if (!type) return permitted;
      return markRaw(permitted.filter(item =>
        type === 'bcs' ? item.space_type_id === 'bkci' && !!item.space_code : item.space_type_id === type,
      ));
    });

    // 文本匹配：space_name, py_text, space_uid。任一字段与搜索词完全相等时置顶。
    // 业务 ID（bk_biz_id，忽略负号）和展示用空间 ID（space_id）同样完全相等置顶。
    // 模糊匹配的分数和常用分组顺序保持不变。
    const matchKeys = ['space_name', 'py_text', 'space_uid'];
    const hiddenMatchKeys = ['bk_biz_id', 'space_id'];
    const {
      sortList: authorizedList,
      updateList,
      updateSearchText,
    } = useListSort(baseFilteredList.value, matchKeys, hiddenMatchKeys);

    watch(baseFilteredList, updateList);
    watch(keyword, updateSearchText);

    const choiceRows = computed(() => {
      const search = keyword.value.trim();
      return buildSpaceChoiceRows<typeof rawSpaceList.value[number]>(
        authorizedList.value,
        commonListIdsLog.value,
        search
          ? item => isExactHiddenMatch(item, search, hiddenMatchKeys) || isExactSearchFieldMatch(item, search, matchKeys)
          : undefined,
      );
    });
    // Keep grouping warm when inputs change, including while the menu is closed.
    watch(choiceRows, () => { selectedIndex.value = -1; });

    // 键盘事件处理
    const handleKeyDown = (e: KeyboardEvent) => {
      // 只在组件展开时处理键盘事件
      if (!showBizList.value) {
        return;
      }

      // 对于上下键、回车键和ESC键进行处理
      if (['ArrowUp', 'ArrowDown', 'Enter', 'Escape'].includes(e.key)) {
        const rows = choiceRows.value;
        const itemCount = spaceListLoading.value ? 0 : rows.itemCount;
        switch (e.key) {
          case 'ArrowDown':
            e.preventDefault();
            e.stopPropagation();
            if (itemCount > 0) {
              selectedIndex.value = selectedIndex.value < itemCount - 1 ? selectedIndex.value + 1 : 0;
            }
            break;
          case 'ArrowUp':
            e.preventDefault();
            e.stopPropagation();
            if (itemCount > 0) {
              selectedIndex.value = selectedIndex.value > 0 ? selectedIndex.value - 1 : itemCount - 1;
            }
            break;
          case 'Enter':
            // 阻止默认行为，避免表单提交等
            e.preventDefault();
            e.stopPropagation();

            // 如果没有选中项，选择第一项；否则选择当前选中项
            if (itemCount > 0) {
              let targetIndex = selectedIndex.value;

              // 如果还没有选中项，选择第一项
              if (targetIndex < 0 || targetIndex >= itemCount) {
                targetIndex = 0;
                selectedIndex.value = 0;
              }

              const selectedItem = rows.itemAt(targetIndex);
              if (selectedItem) {
                handleClickMenuItem(selectedItem);
              }
            }
            break;
          case 'Escape':
            e.preventDefault();
            e.stopPropagation();
            showBizList.value = false;
            selectedIndex.value = -1;
            break;
          default:
            break;
        }
      }
    };

    // 点击业务名称时触发，切换下拉框显示并聚焦搜索框
    const handleClickBizSelect = () => {
      showBizList.value = !showBizList.value;
      if (showBizList.value && spaceListLoading.value) {
        getAllSpaceList($http, store);
      }
    };

    // 受控输入框需要同步回显，仅对列表过滤和排序防抖。
    const handleBizSearchDebounce = debounce(300, (v: string) => {
      keyword.value = v;
    });
    watch(searchInputValue, handleBizSearchDebounce);

    // 点击下拉框外部，收起下拉框
    const handleClickOutSide = () => {
      showBizList.value = false;
      selectedIndex.value = -1; // 重置选中索引
    };

    // 打开设置/取消默认弹窗
    const openDialog = (data: any, isSetDefault: boolean) => {
      showDialog.value = true;
      defaultSpace.value = null; // 先清空再赋值，确保弹窗能正确响应
      setTimeout(() => {
        defaultSpace.value = data;
        isSetBizIdDefault.value = isSetDefault;
      });
    };

    // 设置/取消默认业务
    const handleDefaultId = () => {
      setDefaultBizIdLoading.value = true;
      // 如果是设置默认，取当前选中的业务ID，否则传 'undefined'
      const bizId = isSetBizIdDefault.value ? Number(defaultSpace.value?.id) : 'undefined';
      userConfiguration
        .handleSetUserConfig(DEFAULT_BIZ_ID_KEY, `${bizId}`, '')
        .then(result => {
          if (result) {
            store.SET_APP_STATE({
              defaultBizId: bizId,
            });
          }
        })
        .catch(e => {
          console.log(e);
        })
        .finally(() => {
          setDefaultBizIdLoading.value = false;
          showDialog.value = false;
          defaultSpace.value = null;
        });
    };

    // 单例 debounce：每次点击复用同一实例，连续切业务才真正防抖
    const debounceUpdateRouter = debounce(60, async (space: any) => {
      store.updateSpace(space.space_uid);
      store.updateStorage({
        [BK_LOG_STORAGE.BK_SPACE_UID]: space.space_uid,
        [BK_LOG_STORAGE.BK_BIZ_ID]: space.bk_biz_id,
      });

      if (store.spaceResolveFailed && !props.isExternalAuth) {
        const location = buildSpaceRecoveryLocation({
          routeName: route.name as string,
          params: route.params,
          query: route.query,
          space,
        });
        await router.push(location);
        // 导航成功后才挂载检索页；失败或已选择其他空间时保留恢复态。
        if (
          route.name === 'retrieve' &&
          route.query.spaceUid === space.space_uid &&
          route.query.bizId === `${space.bk_biz_id}` &&
          store.spaceUid === space.space_uid
        ) {
          store.updateState({ spaceResolveFailed: false, tenantMismatch: null });
        }
        return;
      }

      if (`${space.bk_biz_id}` !== route.query.bizId || space.space_uid !== route.query.spaceUid) {
        const routeName = route.name === 'un-authorized' ? (route.query.page_from as string) : undefined;
        const appendOptions = routeName ? { name: routeName } : {};
        const nextParams =
          route.name === 'retrieve'
            ? omitRouteIndexId(route.params ?? {})
            : { ...(route.params ?? {}), indexId: undefined };

        router.push({
          ...appendOptions,
          params: nextParams,
          query: buildSpaceSwitchQuery({
            routeName: route.name as string,
            query: route.query ?? {},
            storeRetrieveType: store.indexItem?.retrieve_type,
            space,
          }),
        });
      }
    });

    // 点击空间类型选项
    const handleSearchType = (typeId: string) => {
      searchTypeId.value = typeId === searchTypeId.value ? '' : typeId;
    };

    // 点击业务选项
    const handleClickMenuItem = (space: any) => {
      try {
        if (props.isExternalAuth) {
          debounceUpdateRouter(space);
          exterlAuthSpaceName.value = space.space_name;
          emit('space-change', space.space_uid);
          return;
        }
        navMenu.isFirstLoad.value = false;
        checkSpaceChange(space.space_uid, () => {
          // needBack 由导航栏直接返回列表，不能再调度一次当前页的路由更新。
          if (!route.meta.needBack || store.spaceResolveFailed) debounceUpdateRouter(space);
          if (space.id) updateCacheBizId(Number(space.id));
        });
      } catch (error) {
        console.warn(error);
      } finally {
        showBizList.value = false;
        selectedIndex.value = -1; // 重置选中索引
      }
    };

    // 更新缓存的常用业务ids
    const updateCacheBizId = (id: number) => {
      const maxLen = BIZ_SELECTOR_COMMON_MAX;
      // 移除已存在的 id
      const cacheIds = commonListIdsLog.value.filter(item => item !== id);
      // 将当前 id 插入第一位
      cacheIds.unshift(id);

      store.updateStorage({ [BK_LOG_STORAGE.COMMON_SPACE_ID_LIST]: cacheIds.slice(0, maxLen) });
    };

    // 下拉框内容渲染
    const dropdownContent = () => {
      return (
        props.isExpand && (
          <div
            style={{ zIndex: bizListZIndex.value }}
            class='menu-select-list'
            data-testid='space-selector-panel'
          >
            {/* 搜索框 */}
            <TInput
              ref={menuSearchInput}
              class='menu-select-search'
              clearable={false}
              placeholder={t('输入关键字')}
              value={searchInputValue.value}
              prefixIcon={() => <span class='bk-icon icon-search left-icon' />}
              onChange={value => {
                searchInputValue.value = String(value ?? '');
              }}
            />
            {/* 空间列表 */}
            {showSpaceTypeIdList.value && (
              <ul
                ref={spaceTypeListElement}
                class='space-type-list'
              >
                {spaceTypeIdList.value.map((item: any) => (
                  <li
                    key={item.id}
                    style={{
                      ...item.styles,
                      borderColor: item.id === searchTypeId.value ? item.styles.color : 'transparent',
                    }}
                    class='space-type-item'
                    onClick={() => handleSearchType(item.id)}
                  >
                    {item.name}
                  </li>
                ))}
              </ul>
            )}
            {/* 业务列表 */}
            <div
              style={{ width: `${bizBoxWidth.value}px` }}
              class='biz-list'
            >
              <List
                canSetDefaultSpace={props.canSetDefaultSpace as boolean}
                checked={spaceUid.value}
                rows={choiceRows.value}
                loading={spaceListLoading.value}
                theme={props.theme as ThemeType}
                selectedIndex={selectedIndex.value}
                onHandleClickMenuItem={handleClickMenuItem}
                onHandleClickOutSide={handleClickOutSide}
                onOpenDialog={openDialog}
              />
            </div>
            {!isExternal.value && demoSpace.value?.space_uid && (
              <div class='menu-select-extension'>
                <div
                  class='menu-select-extension-item'
                  onMousedown={e => {
                    e.stopPropagation();
                    handleClickMenuItem(demoSpace.value);
                  }}
                >
                  <span class='icon bklog-icon bklog-app-store' />
                  {t('体验DEMO')}
                </div>
              </div>
            )}
          </div>
        )
      );
    };

    // 渲染主入口
    return () => (
      <div
        ref={refRootElement}
        class={['biz-menu-select', { 'light-theme': props.theme === 'light' }]}
      >
        {props.theme === 'dark' && <NavigationSkeleton loading={spaceLabelLoading.value} />}
        {/* 图标+业务名称 */}
        <div class='menu-select'>
          {/* 图标 */}
          <span
            style={{ backgroundColor: spaceBgColor.value }}
            class='menu-title'
          >
            {bizNameIcon.value}
          </span>
          {/* 业务名称 */}
          {props.isExpand && (
            <span
              class='menu-select-name'
              tabindex={0}
              onMousedown={handleClickBizSelect}
            >
              {bizName.value}
              <i
                style={{
                  transform: `rotate(${showBizList.value ? '-180deg' : '0deg'})`,
                }}
                class='bk-select-angle bk-icon icon-angle-up-fill select-icon'
              />
            </span>
          )}
          {/* 设置默认弹窗内容 */}
          <TDialog
            attach='body'
            class='confirm-dialog__set-default'
            visible={showDialog.value}
            header={isSetBizIdDefault.value ? '是否将该业务设为默认业务？' : '是否取消默认业务？'}
            width={480}
            closeOnOverlayClick={false}
            onClose={() => {
              defaultSpace.value = null;
              showDialog.value = false;
            }}
            v-slots={{
              footer: () => (
                <div>
                  <TButton
                    class='btn-confirm'
                    loading={setDefaultBizIdLoading.value}
                    theme='primary'
                    onClick={handleDefaultId}
                  >
                    确认
                  </TButton>
                  <TButton theme="default"
                    class='btn-cancel'
                    onClick={() => {
                      defaultSpace.value = null;
                      showDialog.value = false;
                    }}
                  >
                    取消
                  </TButton>
                </div>
              ),
            }}
          >
            <div class='confirm-dialog__bd'>
              业务名称：<span class='confirm-dialog__bd-name'>{defaultSpace.value?.name || ''}</span>
            </div>
            <div class='confirm-dialog__ft'>
              {isSetBizIdDefault.value
                ? '设为默认后，每次进入日志平台将会默认选中该业务'
                : '取消默认业务后，每次进入日志平台将会默认选中最近使用的业务而非当前默认业务'}
            </div>
          </TDialog>
        </div>
        {/* 下拉框内容 */}
        {showBizList.value && dropdownContent()}
      </div>
    );
  },
});

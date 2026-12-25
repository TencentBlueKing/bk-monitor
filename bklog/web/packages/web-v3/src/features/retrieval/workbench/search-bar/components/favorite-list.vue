<script setup>

import { useApplicationStore } from '@/app/state/domains/application-store';
import { computed } from 'vue';

  // @ts-ignore


  const props = defineProps({
    searchValue: {
      type: String,
      default: '',
    },
  });

  const store = useApplicationStore();
  const emit = defineEmits(['change']);

  const indexSetItemIdList = computed(() => store.indexItem.ids);
  const favoriteGroupList = computed(() => store.favoriteList.map(f => f.favorites).flat());

  const separator = /\s+(AND\s+NOT|OR|AND)\s+/i; // 区分查询语句条件
  const regFormat = str => `${str}`.replace(/[-[\]{}()*+?.,\\^$|#\s]/g, '\\$&');

  const regExpStringList = computed(() =>
    (props.searchValue ?? '')
      .split(separator)
      .filter(item => item.length)
      .map(k => new RegExp(regFormat(k).replace(':', '\\s*:\\s*'), 'ig')),
  );

  const isSqlMode = item => {
    return item.search_mode === 'sql' && !(item.params.chart_params?.type ?? false);
  };

  // 数据格式: [{ group_id: '', group_name: '', group_type: '' }]
  const favoriteList = computed(() => {
    const filter = favoriteGroupList.value
      .filter(item => {
        return (
          (isSqlMode(item) && indexSetItemIdList.value.includes(`${item.index_set_id}`)) ||
          item.index_set_ids?.some(id => indexSetItemIdList.value.includes(`${id}`))
        );
      })
      .filter(child => {
        if (child.favorite_type === 'chart') {
          return (
            regExpStringList.value.length &&
            regExpStringList.value.every(reg => reg.test(child.params?.chart_params?.sql))
          );
        }

        return (
          child.params?.keyword === '*' ||
          (regExpStringList.value.length && regExpStringList.value.every(reg => reg.test(child.params?.keyword)))
        );
      });

    return filter;
  });

  const handleClickFavorite = item => {
    emit('change', item);
  };
</script>
<template>
  <div class="favorite-footer">
    <!-- 收藏查询列表 -->
    <div :class="['favorite-query-list', { 'no-data': !favoriteList.length }]">
      <div
        v-if="favoriteList.length"
        class="query-list-title"
      >
        {{ $t('联想到以下') }}
        <span class="count">{{ favoriteList.length || 0 }}</span>
        {{ $t('个收藏') }}:
      </div>
      <div class="favorite-list">
        <template v-if="favoriteList.length">
          <div
            v-for="(item, index) in favoriteList"
            :key="index"
            class="list-item"
            @click="handleClickFavorite(item)"
          >
            <div><span class="active bklog-icon bklog-table-2" /></div>
            <div class="list-item-type">
              {{ item.full_name || $t('检索语句') }}
            </div>
            <div class="list-item-information">
              {{ item.params?.keyword }}
            </div>
          </div>
        </template>
        <template v-else>
          <log-illustrated-exception
            class="exception-wrap-item exception-part exception-gray"
            scene="part"
            type="search-empty"
          >
            <span class="favorite-empty-text">{{ $t('暂无匹配的收藏项') }}</span>
          </log-illustrated-exception>
        </template>
      </div>
    </div>
  </div>
</template>
<style lang="scss" scoped>
  .favorite-footer {
    /* 收藏查询列表 样式 */
    .favorite-query-list {
      position: relative;
      min-height: 95px;
      max-height: 200px;
      overflow: auto;
      border-top: 1px solid var(--bk-border-weak);

      .query-list-title {
        padding: 0 12px;
        margin-top: 7px;
        margin-bottom: 10px;
        font-size: 12px;
        line-height: 22px;
        color: var(--bk-text-strong);

        .count {
          font-weight: 500;
          color: var(--bklog-brand-primary);
        }
      }

      .favorite-list {
        margin-bottom: 8px;

        :deep(.bk-exception) {
          .t-empty__image {
            margin-block-start: var(--bklog-space-8);
          }

          .t-empty__image,
          .exception-image {
            width: calc(var(--bklog-exception-image-part-width) / 2);
            height: calc(var(--bklog-exception-image-part-height) / 2);
            min-block-size: calc(var(--bklog-exception-image-part-height) / 2);
          }

          .t-empty__title,
          .bk-exception-text,
          .favorite-empty-text {
            color: var(--bk-text-caption);
            font-size: var(--bklog-font-body);
          }
        }
      }

      .list-item {
        display: flex;
        align-items: center;
        padding: 0 12px;
        line-height: 26px;

        .active {
          font-size: 14px;
          // color: var(--bk-color-warning-03);
        }

        .list-item-type {
          min-width: 64px;
          margin-left: 4px;
          font-size: 12px;
          font-weight: 500;
          // color: var(--bklog-brand-primary);
          color: var(--bk-text-strong);
          text-align: center;

          // background: var(--bk-color-brand-07);
        }

        .list-item-information {
          margin: 0 8px;
          font-family: 'Roboto Mono', Consolas, Menlo, Courier, monospace;
          font-size: 12px;
          color: var(--bk-text-body);
        }

        .list-item-text {
          color: var(--bk-text-caption);
        }

        &:hover,
        &.active {
          background-color: var(--bk-bg-page);
        }

        &:hover {
          cursor: pointer;
          background-color: var(--bklog-brand-tint);
        }
      }

      &.no-data {
        .favorite-list {
          height: calc(95px + var(--bklog-space-8));
          margin-bottom: 0;

          .bk-exception {
            justify-content: center;
            height: 100%;
          }
        }
      }
    }
  }
</style>

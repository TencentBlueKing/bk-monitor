import { type Ref, computed, shallowRef, watch } from 'vue';

import { useI18n } from 'vue-i18n';

import { type RumAppRow, SORTABLE_METRIC_KEYS, type SortableMetricKey } from '../typings/home';

import type { FilterValue } from '@blueking/tdesign-ui';
import type { ISearchValue } from 'bkui-vue/lib/search-select/utils';
import type { EmptyStatusOperationType } from '@/components/empty-status/empty-status';

const SEARCH_FIELDS = ['appName', 'appAlias', 'appStatus'] as const;
const FILTER_FIELDS = ['appStatus', 'dataStatus'] as const;

type SearchField = (typeof SEARCH_FIELDS)[number];
type Criteria = Partial<Record<SearchField | 'dataStatus' | 'keywords', string[]>>;

function matches(row: RumAppRow, criteria: Criteria) {
  // 指定维度的选项精确匹配。直接输入的关键词可命中任一搜索维度。
  if (criteria.dataStatus && !criteria.dataStatus.includes(row.dataStatus)) return false;
  if (SEARCH_FIELDS.some(key => criteria[key] && !criteria[key].includes(row[key]))) return false;
  return !criteria.keywords || criteria.keywords.every(word =>
    SEARCH_FIELDS.some(key => row[key]?.toLowerCase().includes(word.toLowerCase()))
  );
}

export function useRumTable(tableData: Ref<RumAppRow[]>) {
  const { t } = useI18n();
  const criteria = shallowRef<Criteria>({});
  const tableSort = shallowRef('');
  const currentPage = shallowRef(1);
  const pageSize = shallowRef(10);
  const emptyType = computed(() => Object.keys(criteria.value).length ? 'search-empty' : 'empty');

  const labels = { appName: t('应用名称'), appAlias: t('应用别名'), appStatus: t('应用状态') };
  const searchSelectDataSource = computed(() =>
    SEARCH_FIELDS.map(id => {
      const names = new Set(tableData.value.map(row => row[id]).filter(Boolean));
      return {
        id,
        name: labels[id],
        children: [...names].sort((a, b) => a.localeCompare(b)).map(name => ({ id: name, name })),
      };
    })
  );
  const appStatusFilters = computed(() =>
    searchSelectDataSource.value.find(item => item.id === 'appStatus').children.map(({ name }) => ({
      label: name,
      value: name,
    }))
  );

  // 搜索框和表头共用应用状态。各入口只能替换自身管理的筛选项。
  const searchValues = computed(() => {
    const values: ISearchValue[] = [];
    for (const id of SEARCH_FIELDS) {
      const selected = criteria.value[id];
      if (selected?.length) {
        values.push({ id, name: labels[id], values: selected.map(name => ({ id: name, name })) });
      }
    }
    for (const word of criteria.value.keywords || []) values.push({ id: word, name: word, type: 'text' });
    return values;
  });

  function handleSearchSelectUpdate(values: ISearchValue[]) {
    const next: Criteria = {};
    if (criteria.value.dataStatus) next.dataStatus = criteria.value.dataStatus;
    for (const item of values) {
      if (item.type === 'text') {
        const word = item.name.trim();
        if (word) (next.keywords ??= []).push(word);
        continue;
      }
      const key = item.id as SearchField;
      if (SEARCH_FIELDS.includes(key) && item.values?.length) {
        const selected = item.values.map(value => value.id);
        next[key] = [...new Set([...(next[key] || []), ...selected])];
      }
    }
    criteria.value = next;
  }

  const filterValue = computed<FilterValue>(() => {
    const value: FilterValue = {};
    for (const key of FILTER_FIELDS) {
      if (criteria.value[key]) value[key] = criteria.value[key];
    }
    return value;
  });

  function handleTableFilterChange(value: FilterValue) {
    const next = { ...criteria.value };
    for (const key of FILTER_FIELDS) {
      if (!Object.hasOwn(value, key)) continue;
      const selected = value[key];
      if (Array.isArray(selected) && selected.length) next[key] = selected as string[];
      else delete next[key];
    }
    criteria.value = next;
  }

  const filteredRows = computed(() => {
    const rows = tableData.value.filter(row => matches(row, criteria.value));
    const descending = tableSort.value.startsWith('-');
    const field = tableSort.value.replace(/^-/, '') as SortableMetricKey;
    if (!SORTABLE_METRIC_KEYS.includes(field)) return rows;
    return rows.sort((a, b) => {
      // 指标按统一单位比较，未上报的数据在两个方向都排到末尾。
      const left = a[field].value;
      const right = b[field].value;
      if (left == null) return right == null ? 0 : 1;
      if (right == null) return -1;
      return descending ? right - left : left - right;
    });
  });

  watch([criteria, tableSort, pageSize], () => {
    currentPage.value = 1;
  });
  watch(() => filteredRows.value.length, total => {
    currentPage.value = Math.min(currentPage.value, Math.max(1, Math.ceil(total / pageSize.value)));
  });

  // 列表接口返回全量应用，分页必须在筛选、排序之后进行。
  const tablePageData = computed(() => {
    const rows = filteredRows.value;
    const start = (currentPage.value - 1) * pageSize.value;
    return {
      rows: rows.slice(start, start + pageSize.value) as (RumAppRow & Record<string, unknown>)[],
      pagination: { currentPage: currentPage.value, pageSize: pageSize.value, total: rows.length },
    };
  });

  function handleEmptyOperation(type: EmptyStatusOperationType) {
    if (type === 'clear-filter') criteria.value = {};
  }

  function handleSortChange(sort: string | string[]) {
    tableSort.value = Array.isArray(sort) ? sort[0] || '' : sort;
  }

  function handleCurrentPageChange(page: number) {
    currentPage.value = page;
  }

  function handlePageSizeChange(size: number) {
    pageSize.value = size;
  }

  return {
    tableSort, tablePageData, searchValues, filterValue, searchSelectDataSource, appStatusFilters, emptyType,
    handleCurrentPageChange, handlePageSizeChange, handleSortChange, handleSearchSelectUpdate,
    handleTableFilterChange, handleEmptyOperation,
  };
}

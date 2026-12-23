import { type ObjectDirective, type Ref, computed, onBeforeUnmount, watch } from 'vue';

import type { ResultRow } from '../typings';

const bufferRows = 2;

/** 登记真正进入视口的告警行，并预取上下各两行。 */
export function useVisibleResultRows(rows: Ref<ResultRow[]>, setRows: (rows: ResultRow[]) => void) {
  const rowsByElement = new Map<Element, ResultRow>();
  const visibleElements = new Set<Element>();
  const indexByKey = computed(() => new Map(rows.value.map((row, index) => [row.key, index])));
  let observer: IntersectionObserver | undefined;

  function publish() {
    const indexes = [...visibleElements]
      .map(element => {
        const row = rowsByElement.get(element);
        return row && indexByKey.value.get(row.key);
      })
      .filter(index => index !== undefined);
    const detailRows = new Set(indexes.map(index => rows.value[index]));
    for (const index of indexes) {
      const start = Math.max(0, index - bufferRows);
      const end = Math.min(rows.value.length, index + bufferRows + 1);
      for (const row of rows.value.slice(start, end)) detailRows.add(row);
    }
    setRows([...detailRows]);
  }

  const directive: ObjectDirective<HTMLElement, ResultRow> = {
    mounted(element, { value }) {
      const tableRow = element.closest('tr');
      if (!tableRow) return;
      // 使用浏览器视口，交集同时受抽屉和表格内层滚动容器裁剪。
      observer ??= new IntersectionObserver(entries => {
        for (const { target, intersectionRatio } of entries) {
          if (!rowsByElement.has(target)) continue;
          if (intersectionRatio > 0) visibleElements.add(target);
          else visibleElements.delete(target);
        }
        publish();
      });
      rowsByElement.set(tableRow, value);
      observer.observe(tableRow);
    },
    updated(element, { value, oldValue }) {
      if (value === oldValue) return;
      const tableRow = element.closest('tr');
      if (!tableRow || !rowsByElement.has(tableRow)) return;
      rowsByElement.set(tableRow, value);
      if (visibleElements.has(tableRow)) publish();
    },
    beforeUnmount(element) {
      const tableRow = element.closest('tr');
      if (!tableRow || !rowsByElement.delete(tableRow)) return;
      observer?.unobserve(tableRow);
      if (visibleElements.delete(tableRow)) publish();
    },
  };

  watch(
    rows,
    () => {
      if (!observer) return;
      observer.disconnect();
      observer.takeRecords();
      visibleElements.clear();
      setRows([]);
      for (const element of rowsByElement.keys()) observer.observe(element);
    },
    { flush: 'post' }
  );

  onBeforeUnmount(() => {
    observer?.disconnect();
    rowsByElement.clear();
    visibleElements.clear();
  });

  return directive;
}

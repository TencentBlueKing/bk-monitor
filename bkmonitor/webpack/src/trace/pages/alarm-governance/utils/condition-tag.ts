import { methodNames } from './rules';
import { type IFilterItem, ECondition } from '@/components/retrieval-filter/typing';

import type { Condition } from '../typings';

/** 展示态可以用别名，编辑器要保留原始字段键。组内多个值只有 issuperset 用 AND。 */
export function conditionTag(
  item: Condition,
  alias?: string,
  values?: ReadonlyMap<string, string>,
  display = true
): IFilterItem {
  const name = alias || item.field;
  const join = item.join === 'or' ? ECondition.or : ECondition.and;
  return {
    key: { id: display ? name : item.field, name },
    method: { id: item.method, name: methodNames[item.method] ?? item.method },
    condition: { id: join, name: join.toUpperCase() },
    value: item.values.map(id => ({ id, name: values?.get(id) ?? id })),
    options: { group_relation: item.method === 'issuperset' ? 'AND' : 'OR' },
  };
}

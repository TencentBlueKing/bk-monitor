const COLLECTOR_NAME_PREFIX = /(\[采集项(?:目)?\])(?=\S)/;

/** Display-only: insert a space after [采集项] / [采集项目]. Does not mutate source data. */
export const formatIndexSetDisplayName = (name = '') => name.replace(COLLECTOR_NAME_PREFIX, '$1 ');

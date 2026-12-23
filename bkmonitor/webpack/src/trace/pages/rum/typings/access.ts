import type { IRumAppConfig } from './rum-app-config';

export type RumAccessApp = Pick<IRumAppConfig, 'app_alias' | 'app_name' | 'bk_biz_id' | 'permission'>;

export type AccessMode = 'ai' | 'manual';

/** 已有应用直接进入指引，避免因详情数据尚未返回而误入创建流程。 */
export type RumAccessEntry = { app: RumAccessApp; type: 'guide' } | { mode: AccessMode; type: 'create' };

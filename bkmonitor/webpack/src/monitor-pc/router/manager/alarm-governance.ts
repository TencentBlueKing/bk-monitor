import type { RouteConfig } from 'vue-router';

const AlarmGovernance = () => import('../../pages/alarm-governance/alarm-governance');
const authority = { VIEW_AUTH: 'view_rule_v2', MANAGE_AUTH: 'manage_rule_v2' };

export default [
  ['', 'alarm-governance', '告警治理'],
  ['/add', 'alarm-governance-add', '新建规则组'],
  ['/edit/:id', 'alarm-governance-edit', '编辑规则组'],
].map(([suffix, name, title]): RouteConfig => ({
  path: '/trace/alarm-governance' + suffix,
  name,
  components: { noCache: AlarmGovernance },
  meta: {
    title,
    navId: 'alarm-governance',
    noChangeLoading: true,
    noNavBar: true,
    needClearQuery: true,
    route: { parent: suffix ? 'alarm-governance' : 'manager' },
    // 本地治理页面只读写内存样本，规则权限也由对应场景提供。主站登录和空间准入仍走原守卫。
    authority: process.env.NODE_ENV === 'development' ? undefined :
      { map: authority, page: suffix ? authority.MANAGE_AUTH : authority.VIEW_AUTH },
  },
}));

import type { RouteRecordRaw } from 'vue-router';

const page = () => import('../../pages/alarm-governance/alarm-governance');

export default [
  { path: '/alarm-governance', name: 'alarm-governance', component: page },
  { path: '/alarm-governance/add', name: 'alarm-governance-add', component: page },
  { path: '/alarm-governance/edit/:id', name: 'alarm-governance-edit', component: page },
] as RouteRecordRaw[];

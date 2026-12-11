/* Copyright (C) 2026 Tencent. BlueKing PaaS, MIT License. */

import { DialogPlugin } from 'tdesign-vue-next';
import { h } from 'vue';

import { createInfoService } from '@/platform/compat/tdesign/info-box-contract';
import { t } from '@/shared/composables/use-locale';
import { allocateOverlayZIndex } from '@/shared/global/overlay/use-overlay-z-index';
import { Loading } from '@/shared/ui/loading/native';

import 'tdesign-vue-next/es/dialog/style/index.css';
import 'tdesign-vue-next/es/loading/style/index.css';

export const showConfirmation = createInfoService((options, presentation) => {
  const props = {
    ...options,
    dialogClassName: ['bklog-info-box', options.dialogClassName].filter(Boolean).join(' '),
    zIndex: options.zIndex ?? allocateOverlayZIndex('DIALOG'),
  };
  if (presentation.icon || presentation.type === 'loading') {
    const body = props.body;
    return DialogPlugin({
      ...props,
      theme: 'default',
      body: () => h('div', { class: 'bklog-info-box-content' }, [
        presentation.icon ? h('i', { class: presentation.icon }) : h(Loading, { size: '32px' }),
        typeof body === 'function' ? body(h) : body,
      ]),
    });
  }
  if (presentation.type === 'warning') {
    const header = props.header;
    return DialogPlugin({
      ...props,
      theme: 'default',
      header: () => h('div', { class: 'bklog-info-box-heading' }, [
        h('span', { class: 'bklog-info-box-warning', 'aria-hidden': 'true' }, '!'),
        header ? h('div', null, [typeof header === 'function' ? header(h) : header]) : null,
      ]),
    });
  }
  return DialogPlugin(props);
}, t);

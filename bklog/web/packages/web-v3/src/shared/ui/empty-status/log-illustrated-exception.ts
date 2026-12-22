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
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
 * and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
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

import { Empty, type EmptyProps } from 'tdesign-vue-next';
import { defineComponent, h } from 'vue';

import forbidden from '@/shared/assets/exception/403.svg';
import notFound from '@/shared/assets/exception/404.svg';
import serverError from '@/shared/assets/exception/500.svg';
import building from '@/shared/assets/exception/building.svg';
import empty from '@/shared/assets/exception/empty.svg';
import login from '@/shared/assets/exception/login.svg';
import searchEmpty from '@/shared/assets/exception/search-empty.svg';
import useLocale from '@/shared/composables/use-locale';

const emptyIllustration = { type: 'empty', text: '暂无数据', image: empty } as const;
const illustrations = new Map<string, { type: EmptyProps['type']; text: string; image: string }>([
  ['empty', emptyIllustration],
  ['search-empty', { type: 'empty', text: '搜索无结果', image: searchEmpty }],
  ['login', { type: 'empty', text: '请先登录', image: login }],
  ['403', { type: 'fail', text: '无业务权限', image: forbidden }],
  ['404', { type: 'fail', text: '页面不存在', image: notFound }],
  ['500', { type: 'fail', text: '服务异常', image: serverError }],
  ['503', { type: 'maintenance', text: '服务异常', image: serverError }],
  ['building', { type: 'maintenance', text: '建设中', image: building }],
]);

export default defineComponent({
  name: 'LogIllustratedException',
  compatConfig: { MODE: 3 },
  inheritAttrs: false,
  props: {
    type: { type: String, default: 'empty' },
    scene: { type: String, default: 'part' },
  },
  setup(props, { attrs, slots }) {
    const { t } = useLocale();

    return () => {
      const scene = props.scene === 'page' ? 'page' : 'part';
      const illustration = illustrations.get(props.type) ?? emptyIllustration;
      const content = slots.default?.();
      const title = content?.some(node => node != null)
        ? h('div', { class: ['bk-exception-text', `${scene}-text`] }, content)
        : t(illustration.text);

      return h(
        Empty,
        {
          ...attrs,
          class: ['bk-exception', `bk-exception-${scene}`, attrs.class],
          'data-bklog-exception-layout': 'illustrated',
          type: illustration.type,
          size: scene === 'page' ? 'large' : 'medium',
        },
        {
          title: () => title,
          image: () => h('img', { src: illustration.image, class: 'exception-image', alt: '' }),
        },
      );
    };
  },
});

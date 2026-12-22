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
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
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

import { Loading, LoadingPlugin, LoadingDirective } from '@/shared/ui/loading/native';

import { ServicesInstance } from '@/platform/services';
import {
  Alert,
  Badge,
  Button,
  Checkbox,
  CheckboxGroup,
  Dialog,
  Form,
  Input,
  InputAdornment,
  Option,
  OptionGroup,
  Popconfirm,
  Progress,
  Radio,
  RadioButton,
  RadioGroup,
  Select,
  Switch,
  Table,
  Tag,
  Textarea,
} from 'tdesign-vue-next';
import 'tdesign-vue-next/es/loading/style/index.css';

import VueVirtualScroller from 'vue-virtual-scroller';
import BkSearchSelect from '@/shared/ui/bk-search-select';
import BkSelect from '@/shared/ui/bk-select';
import BkTagInput from '@/shared/ui/bk-tag-input';
import LogIllustratedException from '@/shared/ui/empty-status/log-illustrated-exception';
import { LogFormItem } from '@/shared/ui/form/feedback';
import { LogDrawer } from '@/shared/ui/log-drawer';
import LogButton from '@/shared/ui/log-button/index.vue';
import LogIcon from '@/shared/ui/log-icon/index';
import { useDocLinks } from '@/shared/composables/use-doc-links';
import { renderHeader, xssFilter } from '../../shared/lib/util';
import JsonFormatWrapper from '../../shared/global/json-format-wrapper.vue';
import methods from '../../platform/plugins/methods';
import SourceTranslation from '../../platform/i18n/translation';
import { installHttp } from '@/platform/http';
import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';
import { messageError, messageInfo, messageSuccess, messageWarn } from '@/shared/lib/message';

const registerComponent = (app: import('vue').App, name: string, component: import('vue').Component) => {
  if (!app.component(name)) app.component(name, component);
};

export function configureApp(app: import('vue').App) {
  // 运行时模板沿用现有空白保留策略，避免 CONFIG_WHITESPACE 在每次编译时告警。
  app.config.compilerOptions.whitespace = 'preserve';
  registerComponent(app, 'TButton', Button);
  registerComponent(app, 'TCheckbox', Checkbox);
  registerComponent(app, 'TCheckboxGroup', CheckboxGroup);
  registerComponent(app, 'TRadio', Radio);
  registerComponent(app, 'TRadioButton', RadioButton);
  registerComponent(app, 'TRadioGroup', RadioGroup);
  registerComponent(app, 'TSwitch', Switch);
  registerComponent(app, 'TLoading', Loading);
  registerComponent(app, 'TAlert', Alert);
  registerComponent(app, 'TTag', Tag);
  registerComponent(app, 'TProgress', Progress);
  registerComponent(app, 'TBadge', Badge);
  registerComponent(app, 'TInput', Input);
  registerComponent(app, 'TInputAdornment', InputAdornment);
  registerComponent(app, 'TTextarea', Textarea);
  registerComponent(app, 'TSelect', Select);
  registerComponent(app, 'TOption', Option);
  registerComponent(app, 'TOptionGroup', OptionGroup);
  registerComponent(app, 'TDialog', Dialog);
  registerComponent(app, 'TDrawer', LogDrawer);
  registerComponent(app, 'TTable', Table);
  registerComponent(app, 'TPopconfirm', Popconfirm);
  registerComponent(app, 'TForm', Form);
  registerComponent(app, 'TFormItem', LogFormItem);
  registerComponent(app, 'bk-search-select', BkSearchSelect);
  registerComponent(app, 'bk-select', BkSelect);
  registerComponent(app, 'bk-tag-input', BkTagInput);
  registerComponent(app, 'log-illustrated-exception', LogIllustratedException);
  app.config.globalProperties.$services = ServicesInstance;
  app.component('i18n', SourceTranslation);
  app.use(LoadingPlugin);
  if (!app.directive('loading')) app.directive('loading', LoadingDirective);
  app.config.globalProperties.$bkInfo = showConfirmation;
  app.config.globalProperties.messageError = messageError;
  app.config.globalProperties.messageSuccess = messageSuccess;
  app.config.globalProperties.messageInfo = messageInfo;
  app.config.globalProperties.messageWarn = messageWarn;
  app.config.globalProperties.$renderHeader = renderHeader;
  app.config.globalProperties.$xss = xssFilter;
  app.component('JsonFormatWrapper', JsonFormatWrapper);
  app.component('LogButton', LogButton);
  app.component('LogIcon', LogIcon);
  app.config.globalProperties.handleGotoLink = useDocLinks().handleGotoLink;
  app.use(methods);
  app.use(VueVirtualScroller);
  installHttp(app);
}

/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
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
import { computed, unref } from 'vue';
import type { MaybeRef } from 'vue';

import { SPAN_TYPE_META_ICON } from '../../constants';
import { formatUnitValue } from '../../utils';
import { getRumSpanTypeLabel } from '../../utils/span-type-formatter';
import {
  ACTIVE_BADGE_FIELD,
  BADGE_COLOR,
  DURATION_BADGE_FIELDS,
  EXCEPTION_TYPE_BADGE_FIELD,
  OVERVIEW_DATETIME_FIELDS,
  OVERVIEW_DERIVED_LINK_FIELDS,
  OVERVIEW_ISOLATED_LINK_FIELDS,
  OVERVIEW_LINK_FIELDS,
  RATING_FALLBACK_META,
  RATING_META,
  SPAN_TYPE_THEME_COLOR,
  STATUS_CODE_META,
  TYPE_BADGE_FIELDS,
} from '../constants';

import type { IRumField } from '../../typings';
import type { IRumBadgeVM, IRumDetailHeaderVM, IRumDetailItem, IRumRecordDetail } from '../typings';

const t = (text: string) => window.i18n.t(text) as string;

/** HTTP 状态码徽标按百位分组着色，与表格状态码列语义一致 */
const HTTP_STATUS_BADGE_COLOR: Record<number, string> = {
  2: '#21A380',
  3: '#3A84FF',
  4: '#F59500',
  5: '#EA3636',
};

/**
 * @description 标题区视图模型：把 overview 的 badges / items 翻译成可直接渲染的结构
 *
 * badges 的配色规则按字段语义分派（耗时 / 类型 / HTTP 状态码 / 结果状态 / 评级），
 * 新增徽标字段时在 constants 的字段集合里登记即可。
 * @param detail 接口返回的详情
 * @param spanType 当前 span 类型，决定左侧 LOGO 图标
 * @param formatField 字段格式化函数，来自 useDetailFormatter
 * @param getField 获取字段对应的别名，来自 useDetailFormatter
 * @param retrievalFieldNames 当前视角的可检索字段名，公共信息项是否为链接据此判定
 */
export function useDetailOverview(
  detail: MaybeRef<IRumRecordDetail | null>,
  spanType: MaybeRef<string>,
  formatField: (fieldName: string, value: unknown) => string,
  getField: (fieldName: string) => IRumField,
  retrievalFieldNames: MaybeRef<string[]>
) {
  /** 当前视角可检索字段集合：只有这些字段点击后才能生成该视角可解析的检索条件 */
  const retrievalFieldSet = computed(() => new Set(unref(retrievalFieldNames)));
  /** span 类型主题色：类型徽标底色随类型联动；未登记的类型返回空串，渲染层沿用默认主蓝 */
  const spanTypeThemeColor = computed(() => SPAN_TYPE_THEME_COLOR[unref(spanType)] || '');
  /** 单个 badge 的配色与文案推导；返回 null 表示该字段当前无值，不渲染徽标 */
  function resolveBadge(badge: IRumDetailItem): IRumBadgeVM | null {
    const { field_name: fieldName, value } = badge;
    if (DURATION_BADGE_FIELDS.has(fieldName)) {
      /** 耗时字段以微秒存储，vital 指标值以毫秒存储 */
      const unit = fieldName === 'attributes.vital.value' ? 'ms' : 'us';
      return {
        key: fieldName,
        text: badge.alias || formatUnitValue(value, unit),
        icon: 'icon-monitor icon-jishiqi',
        ...BADGE_COLOR.duration,
      };
    }
    if (fieldName === ACTIVE_BADGE_FIELD) {
      /** is_active 为 null 表示生命周期未知，按协议不展示徽标 */
      if (value === null || value === undefined) return null;
      const active = !!value;
      return {
        key: fieldName,
        text: active ? t('活跃') : t('关闭'),
        /** 状态圆点配色由渲染层按 active 判定，与统计卡片、时间轴 View 状态胶囊同口径 */
        status: { active },
        ...(active ? BADGE_COLOR.active : BADGE_COLOR.closed),
      };
    }
    if (TYPE_BADGE_FIELDS.has(fieldName)) {
      return {
        key: fieldName,
        text: badge.alias || String(value ?? ''),
        bgColor: spanTypeThemeColor.value || BADGE_COLOR.type.bgColor,
        color: BADGE_COLOR.type.color,
      };
    }
    if (fieldName === 'attributes.http.response.status_code') {
      const bgColor = HTTP_STATUS_BADGE_COLOR[Math.floor(Number(value) / 100)] || BADGE_COLOR.default.bgColor;
      return { key: fieldName, text: String(value ?? ''), bgColor, color: '#FFFFFF' };
    }
    if (fieldName === EXCEPTION_TYPE_BADGE_FIELD) {
      /** 异常类型按设计稿展示实色红底标签，字重 500 */
      return {
        key: fieldName,
        text: badge.alias || String(value ?? ''),
        className: 'is-exception',
        ...BADGE_COLOR.exception,
      };
    }
    if (fieldName === 'status.code') {
      const meta = STATUS_CODE_META[value as number] || STATUS_CODE_META[0];
      return { key: fieldName, ...meta };
    }
    if (fieldName === 'display.rating_level') {
      const meta = RATING_META[String(value)] || RATING_FALLBACK_META;
      return { key: fieldName, text: badge.alias || meta.alias, bgColor: meta.barColor, color: '#FFFFFF' };
    }
    return { key: fieldName, text: badge.alias || String(value ?? ''), ...BADGE_COLOR.default };
  }

  const headerVM = computed<IRumDetailHeaderVM | null>(() => {
    const data = unref(detail);
    if (!data) return null;
    const { overview } = data;
    /** 会话 / 页面 ID 已上移到抽屉标题栏作为跳转入口，公共信息区不再重复展示 */
    const items = (overview?.items || []).reduce<IRumDetailHeaderVM['items']>((result, item) => {
      if (OVERVIEW_ISOLATED_LINK_FIELDS.has(item.field_name)) return result;
      /** 后端拼装项（服务 / 终端）需映射回可检索字段，并按分隔符截出可检索的那一段 */
      const derived = OVERVIEW_DERIVED_LINK_FIELDS[item.field_name];
      const derivedKey = derived?.field;
      const rawText = String(item.value ?? '');
      const derivedRawValue = derived ? rawText.split(derived.separator)[0].trim() : undefined;
      const isSpanType = item.field_name === 'display.span_type';
      /** 时间类型字段（与格式化器的日期时间判定口径一致）不支持点击跳转 */
      const isDateTimeField =
        OVERVIEW_DATETIME_FIELDS.has(item.field_name) || getField(item.field_name)?.field_display_type === 'datetime';
      result.push({
        key: item.field_name,
        label: item.field_alias || getField(item.field_name)?.alias || item.field_name,
        value: isSpanType
          ? formatSpanTypeValue(item, data.span_type ?? data.origin_data?.attributes?.span_type, unref(spanType))
          : (item.alias ?? formatField(item.field_name, item.value)),
        /** 点击回传原始值：value 是展示文本，可能已经过单位换算或枚举别名 */
        rawValue: derivedRawValue ?? item.value,
        /** 拼装项回传映射后的检索字段，其余仍用自身字段名 */
        searchKey: derivedKey ?? item.field_name,
        /** 登记的可跳转字段、当前视角检索字段，或拼装后映射到可检索字段的项；时间类型不支持跳转 */
        isLink:
          !isDateTimeField &&
          (OVERVIEW_LINK_FIELDS.has(item.field_name) ||
            retrievalFieldSet.value.has(item.field_name) ||
            (!!derivedKey && retrievalFieldSet.value.has(derivedKey))),
      });
      return result;
    }, []);
    return {
      title: overview?.title || '',
      logo: SPAN_TYPE_META_ICON[unref(spanType)]?.icon || '',
      themeColor: spanTypeThemeColor.value,
      /** 无值字段（如状态未知的 is_active）不渲染徽标 */
      badges: (overview?.badges || []).map(resolveBadge).filter((badge): badge is IRumBadgeVM => !!badge),
      items,
    };
  });

  return { headerVM };
}

/**
 * span 类型的展示文案，按类型做归一：
 * - vital：接口下发 `Web Vital`，统一展示为 `Vital`；
 * - resource：`Resource(fetch)` 这类接口拼装值拆成 `Resource - fetch`；
 * - 其余类型沿用接口文案。
 * @param item display.span_type 项
 * @param rawValue 原始 span 类型
 * @param fallbackSpanType rawValue 缺失时回退的 span 类型
 */
function formatSpanTypeValue(item: IRumDetailItem, rawValue: unknown, fallbackSpanType: string): string {
  const text = item.alias ?? String(item.value ?? '');
  const spanType = String(rawValue ?? fallbackSpanType);
  if (spanType === 'vital') return getRumSpanTypeLabel('vital');
  if (spanType !== 'resource') return text;
  const resourceType = text.match(/^Resource\((.+)\)$/)?.[1];
  if (resourceType) return `${getRumSpanTypeLabel('resource')} - ${resourceType}`;
  if (/^Resource$/i.test(text)) return getRumSpanTypeLabel('resource');
  return text;
}

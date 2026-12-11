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

export const SPACE_CHOICE_ROW_HEIGHT = 32;
export const SPACE_CHOICE_VIEWPORT_HEIGHT = 240;
const OVERSCAN_ROWS = 4;

/** Search ranking is already applied to source. Only extract exact hits and move recent items. */
export function buildSpaceChoiceRows<T extends { id: number | string }>(
  source: readonly T[],
  commonIds: readonly number[],
  isExactMatch?: (_item: T) => boolean,
) {
  const pinned: T[] = [];
  const common: T[] = [];
  let general: readonly T[] = source;

  if (commonIds.length || isExactMatch) {
    const recent = new Set(commonIds);
    const found = new Map<number, T>();
    const remaining: T[] = [];
    for (const item of source) {
      if (isExactMatch?.(item)) {
        pinned.push(item);
      } else {
        const id = Number(item.id);
        if (recent.has(id)) {
          if (!found.has(id)) found.set(id, item);
        } else {
          remaining.push(item);
        }
      }
    }
    for (const id of commonIds) {
      const item = found.get(id);
      if (item) common.push(item);
    }
    general = remaining;
  }

  const groupTitleIndex = common.length ? pinned.length : -1;
  const itemCount = pinned.length + common.length + general.length;
  const rowCount = itemCount + Number(groupTitleIndex >= 0);

  function itemAt(index: number): T | undefined {
    if (index < pinned.length) return pinned[index];
    if (index < pinned.length + common.length) return common[index - pinned.length];
    return general[index - pinned.length - common.length];
  }

  return {
    itemCount,
    rowCount,
    groupTitleIndex,
    lastCommonRowIndex: common.length ? groupTitleIndex + common.length : -1,
    itemAt,
    itemAtRow: (index: number) => index === groupTitleIndex ? undefined : itemAt(
      groupTitleIndex >= 0 && index > groupTitleIndex ? index - 1 : index,
    ),
    rowIndexForItem: (index: number) => index >= 0 && groupTitleIndex >= 0 && index >= groupTitleIndex ? index + 1 : index,
  };
}

export type SpaceChoiceRows<T extends { id: number | string }> = ReturnType<typeof buildSpaceChoiceRows<T>>;

export function getSpaceChoiceWindow(scrollTop: number, rowCount: number) {
  const height = rowCount * SPACE_CHOICE_ROW_HEIGHT;
  const top = Math.max(0, Math.min(scrollTop, height - SPACE_CHOICE_VIEWPORT_HEIGHT));
  const start = Math.max(0, Math.floor(top / SPACE_CHOICE_ROW_HEIGHT) - OVERSCAN_ROWS);
  const end = Math.min(rowCount, Math.ceil((top + SPACE_CHOICE_VIEWPORT_HEIGHT) / SPACE_CHOICE_ROW_HEIGHT) + OVERSCAN_ROWS);
  return { start, end, height, offset: start * SPACE_CHOICE_ROW_HEIGHT };
}

export function getSpaceChoiceScrollTop(rowIndex: number, scrollTop: number, viewportHeight: number) {
  const top = rowIndex * SPACE_CHOICE_ROW_HEIGHT;
  if (top < scrollTop) return top;
  return Math.max(scrollTop, top + SPACE_CHOICE_ROW_HEIGHT - viewportHeight);
}

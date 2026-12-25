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
import { type PropType, computed, defineComponent, onScopeDispose, shallowRef, watch } from 'vue';

import { useI18n } from 'vue-i18n';

import whaleLogo from '../../static/img/ai-whale/whale-logo.svg';
import { MinimizeIcon, RestoreIcon } from './icons';
import { usePointerDrag } from './use-pointer-drag';
import { isMac, readPreferences, savePreferences } from './window-preferences';

import type { AiWhaleNimbusPosition, AiWhaleSettings } from 'monitor-pc/components/ai-whale/types';

const SIZES = { small: 40, normal: 48, large: 56 };
const clamp = (n: number, max: number) => Math.max(0, Math.min(Math.round(n), max));

const toPixels = (value: number | string | undefined, extent: number) => {
  if (typeof value === 'number') return Number.isFinite(value) ? value : undefined;
  const match = value?.trim().match(/^([+-]?(?:\d+\.?\d*|\.\d+))(px|%)?$/i);
  if (!match) return undefined;
  const amount = Number(match[1]);
  return match[2] === '%' ? (extent * amount) / 100 : amount;
};

/** 位置以宿主的锚点为基准。只存用户拖动的纵向偏移，换屏时重新计算百分比。 */
export default defineComponent({
  name: 'AiWhaleNimbus',
  props: {
    position: Object as PropType<AiWhaleNimbusPosition>,
    size: [Number, String] as PropType<AiWhaleSettings['nimbusSize']>,
    defaultMinimize: Boolean,
    zIndex: {
      type: Number as PropType<number>,
      required: true,
    },
  },
  emits: {
    click: () => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const stored = readPreferences();
    const pointer = usePointerDrag();
    const offset = shallowRef(Number.isFinite(stored.nimbusOffsetY) ? stored.nimbusOffsetY : 0);
    const minimized = shallowRef(stored.minimized ?? Boolean(props.defaultMinimize));
    const shortcut = isMac() ? 'Meta+I' : 'Control+I';
    const title = `${t('AI 小鲸')} (${isMac() ? 'Cmd' : 'Ctrl'} + I)`;
    const dragging = shallowRef(false);
    let moved = false;
    const dimensions = () => ({ width: window.innerWidth, height: window.innerHeight });
    const viewport = shallowRef(dimensions());
    const resize = () => {
      viewport.value = dimensions();
    };
    window.addEventListener('resize', resize);
    onScopeDispose(() => window.removeEventListener('resize', resize));

    const layout = computed(() => {
      const { width, height } = viewport.value;
      const preset = typeof props.size === 'number' ? props.size : SIZES[props.size ?? 'normal'];
      const size = Number.isFinite(preset) ? Math.max(28, clamp(preset, 120)) : SIZES.normal;
      const pos = props.position ?? {};
      const x = toPixels(pos.left, width) ?? width - size - (toPixels(pos.right, width) ?? 16);
      const y = toPixels(pos.top, height) ?? height - size - (toPixels(pos.bottom, height) ?? 40);
      const left = clamp(x, width - size);
      const dockLeft = left + size / 2 < width / 2;
      const base = clamp(y, height - size);
      const top = clamp(base + offset.value, height - size);
      return { base, top, dockLeft, size, inset: dockLeft ? left : Math.max(0, width - size - left) };
    });
    const bottom = computed(() => Math.max(0, viewport.value.height - layout.value.size - layout.value.top));
    watch(
      () => props.position,
      () => {
        pointer.stop();
        offset.value = 0;
        savePreferences({ nimbusOffsetY: 0 });
      },
      { deep: true }
    );

    const handlePointerdown = (event: PointerEvent) => {
      if ((event.target as Element).closest('[data-nimbus-mini]')) return;
      const origin = layout.value.top;
      moved = false;
      pointer.start(
        event,
        (_, dy) => {
          if (!moved && Math.abs(dy) < 3) return;
          moved = true;
          dragging.value = true;
          offset.value = clamp(origin + dy, viewport.value.height - layout.value.size) - layout.value.base;
        },
        () => {
          if (moved) savePreferences({ nimbusOffsetY: offset.value });
          dragging.value = false;
        }
      );
    };

    const handleClick = () => {
      if (!moved) emit('click');
      moved = false;
    };

    return { bottom, dragging, handleClick, handlePointerdown, layout, minimized, shortcut, t, title };
  },
  render() {
    const miniLabel = this.minimized ? this.t('恢复默认大小') : this.t('最小化，将缩成锚点');
    const { dockLeft, inset, size } = this.layout;
    return (
      <div
        style={{
          bottom: `${this.bottom}px`,
          [dockLeft ? 'left' : 'right']: `${this.minimized ? 0 : inset}px`,
          width: `${size}px`,
          height: `${size}px`,
          zIndex: this.zIndex,
        }}
        class={[
          'ai-whale-nimbus',
          { 'is-left': dockLeft, 'is-minimize': this.minimized, 'is-dragging': this.dragging },
        ]}
        aria-keyshortcuts={this.shortcut}
        aria-label={this.t('AI 小鲸')}
        role='button'
        tabindex={0}
        title={this.title}
        onClick={this.handleClick}
        onKeydown={(event: KeyboardEvent) => {
          if (event.target === event.currentTarget && (event.key === 'Enter' || event.key === ' ')) {
            event.preventDefault();
            this.$emit('click');
          }
        }}
        onPointerdown={this.handlePointerdown}
      >
        <span class='ai-whale-nimbus__wrapper'>
          <img
            alt=''
            draggable={false}
            src={whaleLogo}
          />
        </span>
        <button
          class='ai-whale-nimbus__mini'
          aria-label={miniLabel}
          title={miniLabel}
          type='button'
          data-nimbus-mini
          onClick={(event: MouseEvent) => {
            event.stopPropagation();
            this.minimized = !this.minimized;
            savePreferences({ minimized: this.minimized });
          }}
        >
          {this.minimized ? <RestoreIcon /> : <MinimizeIcon />}
        </button>
      </div>
    );
  },
});

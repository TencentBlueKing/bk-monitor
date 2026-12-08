import { type PropType, defineComponent, shallowRef } from 'vue';

import { useI18n } from 'vue-i18n';

import whaleLogo from '../../static/img/ai-whale/whale-logo.svg';
import { MinimizeIcon, RestoreIcon } from './icons';

const BALL_SIZE = 48;
/** 避开主站右下角的告警机器人（64px，距底 20px） */
const DEFAULT_BOTTOM = 100;
/** 移动超过该距离视为拖动，不触发点击 */
const DRAG_THRESHOLD = 3;

/** 小鲸悬浮球：贴右侧，可上下拖动，可最小化成右侧锚点 */
export default defineComponent({
  name: 'AiWhaleNimbus',
  props: {
    zIndex: {
      type: Number as PropType<number>,
      required: true,
    },
  },
  emits: {
    click: () => true,
  },
  setup(_, { emit }) {
    const { t } = useI18n();
    const bottom = shallowRef(DEFAULT_BOTTOM);
    const minimized = shallowRef(false);
    const dragging = shallowRef(false);
    let moved = false;

    const handlePointerdown = (event: PointerEvent) => {
      if (event.button !== 0 || (event.target as Element).closest('[data-nimbus-mini]')) return;
      event.preventDefault();
      moved = false;
      const { clientY } = event;
      const origin = bottom.value;
      const handleMove = (moveEvent: PointerEvent) => {
        const dy = moveEvent.clientY - clientY;
        if (!moved && Math.abs(dy) < DRAG_THRESHOLD) return;
        moved = true;
        dragging.value = true;
        bottom.value = Math.min(Math.max(origin - dy, 0), window.innerHeight - BALL_SIZE);
      };
      const handleUp = () => {
        dragging.value = false;
        window.removeEventListener('pointermove', handleMove);
        window.removeEventListener('pointerup', handleUp);
        window.removeEventListener('pointercancel', handleUp);
      };
      window.addEventListener('pointermove', handleMove);
      window.addEventListener('pointerup', handleUp);
      window.addEventListener('pointercancel', handleUp);
    };

    const handleClick = () => {
      // 拖动结束时同样会触发 click
      if (moved) {
        moved = false;
        return;
      }
      emit('click');
    };

    return { bottom, dragging, handleClick, handlePointerdown, minimized, t };
  },
  render() {
    const miniLabel = this.minimized ? this.t('恢复默认大小') : this.t('最小化，将缩成锚点');
    return (
      <div
        style={{ bottom: `${this.bottom}px`, zIndex: this.zIndex }}
        class={['ai-whale-nimbus', { 'is-minimize': this.minimized, 'is-dragging': this.dragging }]}
        aria-label={this.t('AI 小鲸')}
        role='button'
        tabindex={0}
        title={this.t('AI 小鲸')}
        onClick={this.handleClick}
        onKeydown={(event: KeyboardEvent) => {
          if (event.key === 'Enter') this.$emit('click');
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
          data-nimbus-mini
          title={miniLabel}
          type='button'
          onClick={(event: MouseEvent) => {
            event.stopPropagation();
            this.minimized = !this.minimized;
          }}
        >
          {this.minimized ? <RestoreIcon /> : <MinimizeIcon />}
        </button>
      </div>
    );
  },
});
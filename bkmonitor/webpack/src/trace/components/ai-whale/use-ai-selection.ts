import { computed, nextTick, onScopeDispose, shallowRef, watch } from 'vue';

const EDITABLE = 'input, textarea, [contenteditable]:not([contenteditable="false"])';
const EXCLUDED = [
  EDITABLE,
  'button, [role="button"], [role="menu"], [role="menuitem"]',
  '.ai-selection-popover, .ai-whale-menu, .ai-whale-history, .ai-whale-nimbus',
  '.ai-diagnosis-interactive-value__menu, .ai-diagnosis-interactive-value__trigger, .ai-whale-window a',
  '.message-group-enabled-selection, .ai-whale-window .code-content-header',
];
const EXCLUDED_SELECTOR = EXCLUDED.join(',');
const BLOCKED = ['*'];

/** Chromium 在文档中把微前端内的选区折叠到宿主节点前。仅沿选区所在的开放根向内查找。 */
function selectionRange(doc: Document) {
  const selection = doc.getSelection();
  if (!selection?.rangeCount) return;
  let range = selection.getRangeAt(0);
  const roots: ShadowRoot[] = [];
  while (range.collapsed) {
    const host = range.startContainer.childNodes[range.startOffset] as Element | undefined;
    const root = host?.shadowRoot;
    if (!root || roots.includes(root)) return;
    roots.push(root);
    const inner = (root as ShadowRoot & { getSelection?: () => null | Selection }).getSelection?.();
    if (inner?.rangeCount) {
      range = inner.getRangeAt(0);
      continue;
    }
    const span = selection.getComposedRanges?.({ shadowRoots: roots })[0];
    if (!span || span.startContainer.getRootNode() !== root || span.endContainer.getRootNode() !== root) return;
    range = doc.createRange();
    range.setStart(span.startContainer, span.startOffset);
    range.setEnd(span.endContainer, span.endOffset);
    // 尚未传入的内层根会被 getComposedRanges 表示为整个宿主元素。
    if (range.startContainer === range.endContainer && range.endOffset === range.startOffset + 1 &&
      (range.startContainer.childNodes[range.startOffset] as Element | undefined)?.shadowRoot) range.collapse(true);
  }
  return { range, roots };
}

const elementOf = (node: Node) => (node.nodeType === 1 ? (node as Element) : node.parentElement);

/** 小鲸内只接受同一条助手正文；普通页面仍可跨段落选取。 */
export function allowAiSelection(range: Range) {
  // 整页全选以及跨越业务和小鲸挂载点的选区没有可用的单一上下文。
  if (elementOf(range.commonAncestorContainer)?.matches('body, html')) return false;
  const start = elementOf(range.startContainer);
  const end = elementOf(range.endContainer);
  if (!start || !end || start.closest(EXCLUDED_SELECTOR) || end.closest(EXCLUDED_SELECTOR)) return false;
  if (!start.closest('.ai-whale-window') && !end.closest('.ai-whale-window')) return true;
  return Boolean(start.closest('.ai-assistant-message-content')?.contains(end));
}

/** 复用 chat-x 的选区防抖、快捷菜单和点击事件。仅在原生文档取不到坐标时补齐定位。 */
export function useAiSelection(doc: Document, enabled: () => boolean) {
  const selectionVisible = shallowRef(false);
  const selectionText = shallowRef('');
  const selectionKey = shallowRef(0);
  const blocked = shallowRef(false);
  const selectors = shallowRef<string[]>([]);
  const selectionExcludes = computed(() => (blocked.value ? BLOCKED : selectors.value));
  const close = () => {
    selectionVisible.value = false;
  };
  const dismissSelection = () => {
    // 与 chat-x 点击外部关闭一致，仅清理当前菜单对应的选区。否则下次点击卡片会再次弹出旧菜单。
    const selection = doc.getSelection();
    if (selectionVisible.value && selectionText.value && selection?.toString().trim() === selectionText.value) {
      selection.removeAllRanges();
    }
    close();
  };
  const handleSelectionVisible = (visible: boolean) => {
    selectionVisible.value = visible;
    // chat-x 在 body 处停止检查 excludeSelectors，并会在 nextTick 读取浮层尺寸。
    // 测量后直接卸下越界选区的菜单，避免透明的退场动画挡住页面点击，保留原有文本选区。
    if (visible && blocked.value) {
      void nextTick(() => {
        if (!selectionVisible.value || !blocked.value) return;
        close();
        selectionKey.value++;
      });
    }
  };
  watch([enabled, selectionKey], ([active], _, cleanup) => {
    if (!active) return;
    const excludes = [...EXCLUDED];
    selectors.value = excludes;
    const check = () => {
      const current = selectionRange(doc);
      const root = current?.roots.at(-1) ?? doc;
      blocked.value = Boolean(
        root.activeElement?.matches(EDITABLE) ||
        (current &&
          (!allowAiSelection(current.range) || doc.querySelector('.ai-whale-window .message-group-enabled-selection')))
      );
      if (!current || blocked.value) close();
    };
    check();
    doc.addEventListener('selectionchange', check);
    cleanup(() => {
      doc.removeEventListener('selectionchange', check);
      // chat-x 卸载时仍可能有未执行的划词防抖。让旧实例跳过定位，避免操作已销毁的浮层。
      excludes.push('*');
    });
  }, { immediate: true, flush: 'sync' });

  let tracking: AbortController | undefined;
  onScopeDispose(() => tracking?.abort());
  watch(selectionVisible, visible => {
    if (visible) return;
    tracking?.abort();
    // AiSelection 只对变化的文本触发 selectionChange。先把 visible=false 传给旧实例，再重置同词缓存，
    // 否则它上一次 mouseup 的延迟回调可能在下一次划词时清除新的选区。
    if (selectionText.value) selectionKey.value++;
    selectionText.value = '';
  }, { flush: 'post' });

  const handleSelectionChange = async (text: string) => {
    if (!enabled() || blocked.value) return;
    const current = selectionRange(doc);
    if (!current || !allowAiSelection(current.range)) return;
    selectionText.value = text;
    if (!current.roots.length) return;
    const rect = current.range.getBoundingClientRect();
    if (!rect.width && !rect.height) return;
    selectionVisible.value = true;
    await nextTick();
    if (!selectionVisible.value || selectionText.value !== text) return;
    const popup = doc.querySelector<HTMLElement>('.ai-selection-popover:not(.ai-fade-leave-active)');
    if (!popup) return;
    const { clientWidth, clientHeight } = doc.documentElement;
    const { offsetWidth, offsetHeight } = popup;
    const left = rect.left + (rect.width - offsetWidth) / 2;
    const above = rect.top - offsetHeight - 10;
    popup.style.left = `${Math.max(8, Math.min(left, clientWidth - offsetWidth - 8))}px`;
    popup.style.top = `${above >= 8 ? above : Math.min(rect.bottom + 10, clientHeight - offsetHeight - 8)}px`;
    // 阴影树内的滚动不会冒泡到文档，关联的菜单应随选区一起收起。
    tracking?.abort();
    tracking = new AbortController();
    const { signal } = tracking;
    // 点“更多”时保留原选区，避免 chat-x 再次以文档的空坐标判定选区已失效。
    popup.addEventListener('mouseup', event => event.stopPropagation(), { signal });
    for (const root of current.roots) {
      root.addEventListener('scroll', dismissSelection, { capture: true, signal });
    }
  };

  return { dismissSelection, handleSelectionChange, handleSelectionVisible, selectionExcludes, selectionKey, selectionText, selectionVisible };
}

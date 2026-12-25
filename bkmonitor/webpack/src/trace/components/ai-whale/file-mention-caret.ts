const FILE_TAG = '.ai-mention-tag[data-tag-type="artifact"]';

/** chat-x 选中菜单项后会异步将选区重置到文档末尾。保留文件后的实际输入位置。 */
function focusAfterFile(editor: HTMLElement, tag: HTMLElement, controller: AbortController) {
  const doc = editor.ownerDocument;
  const selection = doc.getSelection();
  const space = tag.nextElementSibling?.firstChild;
  if (!selection || space?.nodeType !== Node.TEXT_NODE || !space.textContent?.startsWith(' ')) {
    controller.abort();
    return;
  }

  // 复用编辑器插入的分隔空格，不改写标签、正文或用户已有的换行。
  editor.focus({ preventScroll: true });
  selection.collapse(space, 1);
  let caret = selection.getRangeAt(0).cloneRange();
  const stop = () => controller.abort();
  const { signal } = controller;
  const restore = () => {
    if (!selection.isCollapsed || !editor.contains(selection.anchorNode)) return stop();
    if (selection.anchorNode !== editor || selection.anchorOffset !== editor.childNodes.length) {
      // 用户可能在组件延迟聚焦前已经继续打字。
      caret = selection.getRangeAt(0).cloneRange();
      return;
    }
    stop();
    if (editor.contains(caret.startContainer)) selection.collapse(caret.startContainer, caret.startOffset);
  };
  doc.addEventListener('selectionchange', restore, { signal });
  doc.addEventListener('pointerdown', stop, { capture: true, signal });
  editor.addEventListener('blur', stop, { signal });
}

/** 仅在输入 @ 后观察当前编辑器，按文件标识区分菜单新增项与已有引用的重新渲染。 */
export function trackFileMention(editor: HTMLElement) {
  const controller = new AbortController();
  const { signal } = controller;
  const tags = () => Array.from(editor.querySelectorAll<HTMLElement>(FILE_TAG));
  const existing = new Set(tags().map(tag => tag.dataset.tagValue));
  const cancelMenu = (event: KeyboardEvent) => {
    if (event.key === 'Escape' || event.key === ' ') controller.abort();
  };
  const observer = new MutationObserver(() => {
    const file = tags().find(tag => !existing.has(tag.dataset.tagValue));
    if (file) {
      observer.disconnect();
      editor.removeEventListener('keydown', cancelMenu);
      focusAfterFile(editor, file, controller);
    } else if (!editor.textContent?.includes('@')) {
      controller.abort();
    }
  });
  observer.observe(editor, { childList: true, subtree: true });
  signal.addEventListener('abort', () => observer.disconnect(), { once: true });
  editor.addEventListener('keydown', cancelMenu, { signal });
  // 鼠标选择时焦点会先移到弹出的菜单，等标签写入后再交还给编辑器。
  editor.addEventListener('blur', event => {
    const target = event.relatedTarget;
    if (!(target instanceof Element && target.closest('[data-theme~="ai-input-menu"]'))) controller.abort();
  }, { signal, once: true });
  return controller;
}

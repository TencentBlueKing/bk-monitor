/* Copyright (C) 2026 Tencent. BlueKing PaaS, MIT License. */

import type { Content, Instance, Placement, Props } from 'tippy.js';

import { createRawTippyOverlay } from './adapters/tippy-adapter';

type PopoverContent = Content | { $el: Element } | (() => PopoverContent);
type AnchorPopoverOptions = Omit<Partial<Props>, 'content' | 'placement' | 'offset'> & {
  content?: PopoverContent;
  boundary?: 'viewport' | 'window';
  distance?: number;
  extCls?: string;
  offset?: number;
  placement?: Placement | 'top-center' | 'bottom-center';
};

function resolveContent(content?: PopoverContent): Content {
  if (typeof content === 'function') return resolveContent((content as () => PopoverContent)());
  if (content && typeof content === 'object' && '$el' in content) return content.$el;
  return content || '';
}

let sequence = 0;

export function createAnchorPopover(target: EventTarget | string | null, options: AnchorPopoverOptions = {}): Instance {
  const anchor = typeof target === 'string' ? document.querySelector(target) : target;
  if (!(anchor instanceof Element)) throw new TypeError('Popover requires an element anchor');
  const distance = Number(options.distance ?? 8);
  const themes = String(options.theme || '').split(/\s+/).filter(Boolean);
  const placement = options.placement === 'top-center' ? 'top'
    : options.placement === 'bottom-center' ? 'bottom' : options.placement;
  const instance = createRawTippyOverlay([anchor], {
    content: resolveContent(options.content),
    placement: placement ?? 'top',
    trigger: options.trigger || 'manual',
    interactive: options.interactive !== false,
    arrow: options.arrow ?? true,
    hideOnClick: options.hideOnClick ?? true,
    allowHTML: options.allowHTML ?? false,
    duration: options.duration,
    maxWidth: options.maxWidth ?? 'none',
    zIndex: options.zIndex,
    offset: [Number(options.offset) || 0, Number.isFinite(distance) ? distance : 8],
    popperOptions: {
      strategy: 'fixed',
      modifiers: options.boundary ? [
        { name: 'flip', options: { rootBoundary: 'viewport' } },
        { name: 'preventOverflow', options: { rootBoundary: 'viewport' } },
      ] : [],
    },
    onCreate(instance) {
      themes.forEach(theme => instance.popper.classList.add(`${theme}-theme`));
      String(options.extCls ?? '').split(/\s+/).filter(Boolean).forEach(name => instance.popper.classList.add(name));
    },
    onShow: options.onShow,
    onHidden: options.onHidden,
  }, { id: `anchor-popover-${++sequence}`, type: 'popover' })[0];
  if (!instance) throw new TypeError('Unable to create an anchored popover');
  return instance;
}

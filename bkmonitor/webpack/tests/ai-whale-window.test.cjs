const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');
const root = path.resolve(__dirname, '../src/trace');
const vue = require(require.resolve('vue', { paths: [root] }));

function eventTarget() {
  const listeners = new Map();
  return {
    addEventListener(name, cb) {
      if (!listeners.has(name)) listeners.set(name, new Set());
      listeners.get(name).add(cb);
    },
    removeEventListener(name, cb) {
      listeners.get(name)?.delete(cb);
    },
    emit(name, event) {
      listeners.get(name)?.forEach(cb => cb(event));
    },
    count(name) {
      return listeners.get(name)?.size || 0;
    },
  };
}

const compiled = new Map();
function setup() {
  const items = new Map();
  const navigator = { platform: 'MacIntel' };
  const window = {
    ...eventTarget(),
    innerHeight: 900,
    innerWidth: 1600,
    clearTimeout,
    setTimeout,
    requestAnimationFrame: () => 1,
    cancelAnimationFrame() {},
    getComputedStyle: () => ({ zIndex: 1 }),
    localStorage: {
      getItem: key => items.get(key) ?? null,
      setItem: (key, value) => items.set(key, value),
    },
  };
  const document = { ...eventTarget(), fullscreenElement: null };
  const deps = {
    vue,
    '@blueking/chat-x': { CHAT_Z_INDEX: 10 },
    './icons': { MinimizeIcon: 'i', RestoreIcon: 'i' },
    'vue-i18n': { useI18n: () => ({ t: key => key }) },
  };
  function load(name) {
    const file = path.join(root, 'components/ai-whale', name);
    if (!compiled.has(file)) {
      const { outputText } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
        fileName: file,
        compilerOptions: {
          module: ts.ModuleKind.CommonJS,
          target: ts.ScriptTarget.ES2022,
          jsx: ts.JsxEmit.React,
          jsxFactory: 'h',
        },
      });
      compiled.set(file, new Function('exports', 'require', 'window', 'document', 'navigator', 'h', outputText));
    }
    const mod = {};
    compiled.get(file)(mod, id => deps[id] || {}, window, document, navigator, vue.h);
    return mod;
  }
  deps['./use-pointer-drag'] = load('use-pointer-drag.ts');
  const prefs = load('window-preferences.ts');
  deps['./window-preferences'] = prefs;
  return { window, document, navigator, load, prefs };
}

test('快捷键按平台区分，输入控件、编辑器、输入法、重复键与已消费事件不拦截', () => {
  const { navigator, prefs } = setup();
  const check = patch => prefs.isWhaleShortcut({ key: 'i', metaKey: true, ctrlKey: false, ...patch });
  assert.equal(check({}), true);
  for (const patch of [
    { key: 'a' },
    { repeat: true },
    { isComposing: true },
    { shiftKey: true },
    { altKey: true },
    { defaultPrevented: true },
    { ctrlKey: true },
    { metaKey: false },
    { target: { isContentEditable: true } },
    { target: { closest: () => ({}) } },
    { composedPath: () => [{ isContentEditable: true }] },
  ])
    assert.equal(check(patch), false);
  navigator.platform = 'Win32';
  assert.equal(check({}), false);
  assert.equal(check({ ctrlKey: true, metaKey: false, key: 'I' }), true);
  navigator.platform = 'Linux x86_64';
  assert.equal(check({ ctrlKey: true, metaKey: false }), true);
});

test('悬浮球拖动和最小化可恢复，视口过小时仍可操作，销毁时解除拖动监听', () => {
  const { window, load, prefs } = setup();
  const Nimbus = load('nimbus.tsx').default;
  const mount = () => {
    const scope = vue.effectScope();
    const vm = vue.proxyRefs(scope.run(() => Nimbus.setup({ position: { bottom: 100 } }, { emit() {} })));
    return { vm, stop: () => scope.stop() };
  };
  const start = instance => instance.vm.handlePointerdown(pointer(100, 400));
  const first = mount();
  start(first);
  window.emit('pointermove', { pointerId: 1, clientY: 100 });
  window.emit('pointerup', { pointerId: 1 });
  assert.equal(first.vm.bottom, 400);
  const view = Nimbus.render.call(first.vm);
  assert.equal(view.props['aria-keyshortcuts'], 'Meta+I');
  view.children[1].props.onClick({ stopPropagation() {} });
  first.stop();
  const second = mount();
  assert.equal(second.vm.minimized, true);
  assert.equal(second.vm.bottom, 400);
  window.innerHeight = 180;
  window.emit('resize');
  assert.equal(second.vm.bottom, 132);
  window.innerHeight = 20;
  window.emit('resize');
  assert.equal(second.vm.bottom, 0);
  window.innerHeight = 900;
  window.emit('resize');
  assert.equal(second.vm.bottom, 400);
  start(second);
  second.stop();
  for (const name of ['resize', 'pointermove', 'pointerup', 'pointercancel']) assert.equal(window.count(name), 0);
  assert.deepEqual(prefs.readPreferences(), { minimized: true, nimbusOffsetY: -300 });
  window.localStorage.getItem = () => {
    throw new Error('不可读');
  };
  window.localStorage.setItem = () => {
    throw new Error('不可写');
  };
  prefs.savePreferences({ minimized: true });
  assert.deepEqual(prefs.readPreferences(), {});
});

test('内容侧栏全屏随用户退出而关闭偏好，收起窗口保留偏好，不退出其他元素全屏', async () => {
  const { document, prefs } = setup();
  let calls = 0;
  const target = {
    async requestFullscreen() {
      calls++;
      document.fullscreenElement = target;
      document.emit('fullscreenchange');
    },
  };
  document.exitFullscreen = async () => {
    document.fullscreenElement = null;
    document.emit('fullscreenchange');
  };
  const sync = prefs.createAsideFullscreen(() => ({ querySelector: () => target }));
  sync.start();
  await sync.restore(assert.fail);
  await target.requestFullscreen();
  assert.equal(prefs.readPreferences().asideFullscreen, true);
  sync.close();
  assert.equal(document.fullscreenElement, null);
  assert.equal(prefs.readPreferences().asideFullscreen, true);
  await sync.restore(() => {});
  assert.equal(calls, 2);
  await document.exitFullscreen();
  assert.equal(prefs.readPreferences().asideFullscreen, false);
  prefs.savePreferences({ asideFullscreen: true });
  const other = {};
  document.fullscreenElement = other;
  await sync.restore(assert.fail);
  sync.close();
  assert.equal(document.fullscreenElement, other);
  sync.dispose();
  assert.equal(document.count('fullscreenchange'), 0);
  assert.equal(document.count('webkitfullscreenchange'), 0);
});

test('全屏请求被浏览器拒绝或在打开之前关闭时，窗口可用且不反复抢全屏', async () => {
  const { prefs } = setup();
  let calls = 0;
  const target = {
    async requestFullscreen() {
      calls++;
      throw new Error('无用户动作');
    },
  };
  const sync = prefs.createAsideFullscreen(() => ({ querySelector: () => target }));
  prefs.savePreferences({ asideFullscreen: true });
  const pending = sync.restore(() => {});
  sync.close();
  await pending;
  assert.equal(calls, 0);
  await sync.restore(() => {});
  assert.equal(calls, 1);
  assert.equal(prefs.readPreferences().asideFullscreen, true);
});

test('宿主调整浮窗位置和宽高只在可见区域生效，停靠期间不覆盖原浮窗', () => {
  const { window, load } = setup();
  const scope = vue.effectScope();
  const frame = scope.run(() => load('use-window-frame.ts').useWindowFrame());
  frame.updateFrame({ width: 600, height: 500, left: 100, top: 100 });
  const original = { ...frame.style.value };
  assert.deepEqual(original, { width: '600px', height: '500px', left: '100px', top: '100px', zIndex: 10 });
  frame.updateFrame({ width: NaN });
  assert.deepEqual(frame.style.value, original);
  frame.updateFrame({ left: 5000, top: -10, width: 300, height: 1200 });
  assert.equal(frame.style.value.height, '900px');
  assert.equal(frame.style.value.width, '400px');
  assert.equal(frame.style.value.top, '0px');
  assert.ok(parseInt(frame.style.value.left, 10) <= 1200);
  const fitted = { ...frame.style.value };
  frame.follow({
    isConnected: true,
    style: {},
    parentElement: null,
    getRootNode: () => ({}),
    getBoundingClientRect: () => ({ top: 40, left: 1000, height: 520, width: 472 }),
  });
  frame.updateFrame({ left: 0, top: 0, width: 800 });
  frame.stopFollow();
  assert.deepEqual(frame.style.value, fitted);
  scope.stop();
  assert.equal(window.count('resize'), 0);
});

function pointer(x = 200, y = 150) {
  const target = {
    ...eventTarget(),
    closest: () => null,
    setPointerCapture(id) {
      this.active = id;
    },
    hasPointerCapture(id) {
      return this.active === id;
    },
    releasePointerCapture() {
      this.active = undefined;
    },
  };
  return { button: 0, clientX: x, clientY: y, pointerId: 1, target, currentTarget: target, preventDefault() {} };
}

function setupFrame(t) {
  const { window, load } = setup();
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const events = [];
  const { RESIZE_EDGES, useWindowFrame } = load('use-window-frame.ts');
  const frame = scope.run(() => useWindowFrame(event => events.push(event)));
  const rect = () =>
    Object.fromEntries(['left', 'top', 'width', 'height'].map(key => [key, parseFloat(frame.style.value[key])]));
  const move = (x, y, id = 1) => window.emit('pointermove', { pointerId: id, clientX: 200 + x, clientY: 150 + y });
  const up = () => window.emit('pointerup', { pointerId: 1 });
  return { frame, window, events, scope, rect, move, up, edges: RESIZE_EDGES };
}

test('停靠把手独占聊天框左侧的间距，拖动不挤占详情和聊天的最小宽度', t => {
  const { frame, window, rect, move, up } = setupFrame(t);
  let refresh;
  window.requestAnimationFrame = cb => {
    refresh = cb;
    return 1;
  };
  const holder = {
    style: {},
    parentElement: { clientWidth: 1100, getRootNode: () => ({}) },
    getBoundingClientRect() {
      const width = parseFloat(this.style.flexBasis);
      return { top: 52, left: 1100 - width, height: 600, width };
    },
  };
  frame.follow(holder);
  const check = (detailWidth, chatWidth) => {
    refresh();
    assert.equal(holder.getBoundingClientRect().left, detailWidth);
    assert.equal(rect().left, detailWidth + 12);
    assert.equal(rect().width, chatWidth);
    assert.equal(rect().left + rect().width, 1100);
  };
  check(672, 416);
  frame.startDockResize(pointer());
  move(-100, 0);
  check(572, 516);
  move(-900, 0);
  check(400, 688);
  move(900, 0);
  check(728, 360);
  up();
});

test('浮窗八向缩放固定对边，捕获指针，移动和结束各回传可见几何', t => {
  const { frame, rect, events, edges, move, up } = setupFrame(t);
  const cases = {
    top: [200, 180, 600, 470],
    bottom: [200, 150, 600, 530],
    left: [240, 150, 560, 500],
    right: [200, 150, 640, 500],
    'top-left': [240, 180, 560, 470],
    'top-right': [200, 180, 640, 470],
    'bottom-left': [240, 150, 560, 530],
    'bottom-right': [200, 150, 640, 530],
  };
  assert.deepEqual([...edges].sort(), Object.keys(cases).sort());
  for (const edge of edges) {
    frame.updateFrame({ left: 200, top: 150, width: 600, height: 500 });
    const event = pointer();
    frame.startResize(edge, event);
    assert.equal(event.target.active, 1);
    move(40, 30);
    up();
    assert.equal(event.target.active, undefined);
    assert.deepEqual(Object.values(rect()), cases[edge], edge);
    assert.deepEqual(events.splice(0), [
      { type: 'resizing', rect: rect() },
      { type: 'resize-stop', rect: rect() },
    ]);
  }
});

test('缩放触边限制最小尺寸和最大宽度，不响应其他指针，失焦和销毁时释放捕获', t => {
  const { frame, window, scope, rect, move, up } = setupFrame(t);
  frame.updateFrame({ left: 200, top: 150, width: 600, height: 500 });
  const first = pointer();
  frame.startResize('top-left', first);
  move(9999, 9999, 2);
  assert.deepEqual(Object.values(rect()), [200, 150, 600, 500]);
  move(9999, 9999);
  assert.deepEqual(Object.values(rect()), [400, 250, 400, 400]);
  move(-9999, -9999);
  assert.deepEqual(Object.values(rect()), [0, 0, 800, 650]);
  window.emit('blur');
  assert.equal(first.target.active, undefined);
  frame.startResize('bottom-right', pointer());
  move(9999, 9999);
  up();
  assert.deepEqual(Object.values(rect()), [0, 0, 1280, 900]);
  const last = pointer();
  frame.startDrag(last);
  scope.stop();
  assert.equal(last.target.active, undefined);
  for (const key of ['pointermove', 'pointerup', 'pointercancel', 'blur', 'resize']) assert.equal(window.count(key), 0);
});

test('浮窗拖动、换屏、关闭恢复不会将输入区移出视口，保留距右侧的偏移', t => {
  const { frame, window, rect, move, up, events } = setupFrame(t);
  window.innerHeight = 600;
  window.emit('resize');
  assert.ok(rect().top + rect().height <= 600);
  frame.updateFrame({ left: 800, top: 10, width: 500, height: 450 });
  frame.startDrag(pointer());
  move(100, 2000);
  up();
  assert.deepEqual(Object.values(rect()), [900, 150, 500, 450]);
  assert.deepEqual(
    events.map(event => event.type),
    ['dragging', 'drag-stop']
  );
  window.innerWidth = 1000;
  window.emit('resize');
  assert.equal(rect().left, 300);
  frame.hide();
  window.localStorage.setItem(
    'monitor-ai-whale-frame',
    JSON.stringify({
      rect: { left: 830, top: 570, width: 660, height: 400 },
    })
  );
  frame.restore();
  assert.deepEqual(Object.values(rect()), [340, 200, 660, 400]);
  window.innerWidth = 300;
  window.innerHeight = 280;
  window.emit('resize');
  assert.deepEqual(Object.values(rect()), [0, 0, 300, 280]);
});

test('展开侧栏后调宽、拖动分隔线和顶边，关闭重开保留主栏几何及分隔线宽度', t => {
  const { frame, window, rect, move, up } = setupFrame(t);
  window.innerHeight = 1200;
  window.emit('resize');
  frame.updateFrame({ width: 550, height: 1000, left: 400, top: 80 });
  frame.expandAside(() => {});
  frame.updateFrame({ width: 1200, left: 120 });
  frame.setAsideWidth(700);
  frame.startResize('top', pointer());
  move(0, 200);
  up();
  assert.deepEqual(Object.values(rect()), [120, 280, 1200, 800]);
  frame.hide();
  assert.equal(frame.animating.value, false);
  frame.restore();
  assert.deepEqual(Object.values(rect()), [120, 280, 500, 800]);
  assert.equal(frame.resizeProps.value.initialDivide, 700);
  frame.expandAside(() => {});
  frame.collapseAside(() => {});
  assert.equal(rect().width, 500);
  assert.equal(rect().left, 120);
});

test('悬浮球支持预设和自定义尺寸、百分比与像素定位，最小化贴最近的边，拖动不误点', async t => {
  const { window, load } = setup();
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const Nimbus = load('nimbus.tsx').default;
  const props = vue.shallowReactive({ size: 'small', position: { top: '10%', left: '20%' }, defaultMinimize: true });
  const clicks = [];
  const vm = vue.proxyRefs(scope.run(() => Nimbus.setup(props, { emit: event => clicks.push(event) })));
  const style = () => Nimbus.render.call(vm).props.style;
  assert.equal(style().width, '40px');
  assert.equal(style().left, '0px');
  assert.equal(vm.bottom, 770);
  vm.minimized = false;
  assert.equal(style().left, '320px');
  props.size = 180;
  assert.equal(style().width, '120px');
  props.size = 10;
  assert.equal(style().width, '28px');
  props.size = 'large';
  props.position = { right: '25px', bottom: '15%' };
  await vue.nextTick();
  assert.equal(style().right, '25px');
  assert.equal(vm.bottom, 135);
  vm.handlePointerdown(pointer(50, 400));
  window.emit('pointermove', { pointerId: 1, clientY: 300 });
  window.emit('pointerup', { pointerId: 1 });
  vm.handleClick();
  assert.equal(clicks.length, 0);
  assert.equal(vm.bottom, 235);
  window.innerHeight = 1000;
  window.emit('resize');
  assert.equal(vm.bottom, 250);
  props.position = { right: 'oops', bottom: '10em' };
  await vue.nextTick();
  assert.equal(vm.bottom, 40);
  assert.equal(style().right, '16px');
  vm.handleClick();
  assert.deepEqual(clicks, ['click']);
});

test('原本足够宽的浮窗展开侧栏没有扩宽，横向移动后收起也不额外扣减宽度', t => {
  const { frame, rect, move, up } = setupFrame(t);
  frame.updateFrame({ width: 1020, left: 80, top: 40, height: 600 });
  frame.expandAside(() => {});
  frame.startDrag(pointer());
  move(100, 30);
  up();
  frame.collapseAside(() => {});
  assert.deepEqual(Object.values(rect()), [180, 70, 1020, 600]);
});

test('短屏手动拖动底边后，换屏和重开保留高度、顶部位置与右侧间距', t => {
  const { frame, window, rect, move, up } = setupFrame(t);
  window.innerHeight = 768;
  window.emit('resize');
  frame.updateFrame({ width: 416, left: 1176, top: 56, height: 704 });
  frame.startResize('bottom', pointer());
  move(0, -144);
  up();
  const saved = JSON.parse(window.localStorage.getItem('monitor-ai-whale-frame'));
  assert.deepEqual(saved.rect, { width: 416, left: 1176, top: 56, height: 560 });
  assert.equal(Object.hasOwn(saved, 'compressed'), false);
  frame.hide();
  window.innerHeight = 900;
  window.innerWidth = 1366;
  window.emit('resize');
  frame.restore();
  assert.deepEqual(Object.values(rect()), [942, 56, 416, 560]);
});

test('按下位置被页面替换导致捕获失败时仍能在当前页面收尾，失去捕获也只发一次结束事件', t => {
  const { frame, window, events, move, up } = setupFrame(t);
  const first = pointer();
  first.currentTarget.setPointerCapture = () => {
    throw new DOMException('已脱离文档', 'InvalidStateError');
  };
  frame.startDrag(first);
  move(-20, 0);
  up();
  assert.deepEqual(
    events.map(event => event.type),
    ['dragging', 'drag-stop']
  );
  const second = pointer();
  frame.startResize('top', second);
  move(0, 10);
  second.target.emit('lostpointercapture', { pointerId: 1 });
  up();
  assert.deepEqual(
    events.slice(2).map(event => event.type),
    ['resizing', 'resize-stop']
  );
  assert.equal(window.count('pointermove'), 0);
});

test('分隔线调整后立即销毁也记住宽度，窄屏压缩不会覆盖分隔线偏好', t => {
  const { frame, window, scope } = setupFrame(t);
  frame.expandAside(() => {});
  frame.setAsideWidth(420);
  window.innerWidth = 720;
  window.emit('resize');
  frame.setAsideWidth(288);
  assert.equal(frame.resizeProps.value.initialDivide, 420);
  window.innerWidth = 1600;
  window.emit('resize');
  frame.setAsideWidth(450);
  scope.stop();
  const saved = JSON.parse(window.localStorage.getItem('monitor-ai-whale-frame'));
  assert.equal(saved.asideWidth, 450);
});

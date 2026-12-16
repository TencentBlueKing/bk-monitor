const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

const source = fs.readFileSync(path.join(__dirname, '../src/monitor-ui/directive/watermark.ts'), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
});
const load = new Function('exports', 'require', 'document', outputText);
const profiling = {
  text: 'demo',
  font: '12px Arial',
  textColor: 'rgba(0, 0, 0, 0.045)',
  width: 240,
  height: 160,
  rotate: -30,
  staggered: true,
};

function render(options, textWidth = 42) {
  const draws = [];
  const el = { style: {} };
  let measuredFont;
  let saved;
  const initial = { font: '10px sans-serif', fillStyle: '#000', globalAlpha: 1, x: 0, y: 0, angle: 0 };
  const ctx = {
    ...initial,
    measureText() {
      measuredFont = this.font;
      return { width: textWidth, actualBoundingBoxAscent: 9, actualBoundingBoxDescent: 3 };
    },
    save() { saved = { ...this }; },
    restore() { Object.assign(this, saved); },
    translate(x, y) { this.x += x; this.y += y; },
    rotate(angle) { this.angle += angle; },
    fillText(text, x, y) {
      draws.push({ text, x: this.x + x, y: this.y + y, angle: this.angle, font: this.font, color: this.fillStyle, alpha: this.globalAlpha });
    },
  };
  // 浏览器在设置 width 或 height 时会重置字体、颜色、透明度和变换。
  const canvas = new Proxy({ getContext: () => ctx, toDataURL: () => 'data:image/png;base64,tile' }, {
    set(target, key, value) {
      Object.assign(ctx, initial);
      return Reflect.set(target, key, value);
    },
  });
  ctx.canvas = canvas;
  const exports = {};
  load(exports, () => ({ getUserCacheName: id => id && 'display-name' }), { createElement: () => canvas });
  exports.default.install({ directive: (_, directive) => directive.bind(el, { value: options }) });
  return { draws, measuredFont, width: canvas.width, height: canvas.height, background: el.style.backgroundImage };
}

test('Profiling 水印按配置字体测量，重置画布后仍以指定颜色和角度隔行交错', () => {
  const { draws, measuredFont, width, height, background } = render(profiling);
  assert.equal(measuredFont, profiling.font);
  assert.deepEqual([width, height], [240, 320]);
  assert.equal(background, 'url(data:image/png;base64,tile)');
  const stamp = { text: 'display-name', angle: -Math.PI / 6, font: profiling.font, color: profiling.textColor, alpha: 1 };
  assert.deepEqual(draws, [{ ...stamp, x: 60, y: 80 }, { ...stamp, x: 180, y: 240 }]);
});

test('长用户名旋转后仍完整落在各自的平铺区域内', () => {
  const { draws, width, height } = render(profiling, 420);
  assert.equal(draws.length, 2);
  for (const [index, { x, y, angle }] of draws.entries()) {
    for (const dx of [-210, 210]) {
      for (const dy of [-6, 6]) {
        const px = x + dx * Math.cos(angle) - dy * Math.sin(angle);
        const py = y + dx * Math.sin(angle) + dy * Math.cos(angle);
        assert.ok(px > 0 && px < width);
        assert.ok(py > index * height / 2 && py < (index + 1) * height / 2);
      }
    }
  }
});

test('显式指定零旋转且关闭交错时仅居中绘制一次', () => {
  const { draws, width, height } = render({ ...profiling, rotate: 0, staggered: false, width: 180, height: 90 });
  assert.deepEqual([width, height], [180, 90]);
  assert.deepEqual(draws.map(({ x, y, angle }) => [x, y, angle]), [[90, 45, 0]]);
});

test('普通图表沿用旧版水印的尺寸、绘制位置和颜色，无用户名时不生成水印', () => {
  const { draws, width, height, measuredFont } = render({ text: 'demo' });
  assert.deepEqual([width, height, measuredFont], [126, 126, '10px sans-serif']);
  assert.deepEqual(draws, [
    { text: 'display-name', x: 0, y: 65, angle: -Math.PI / 6, font: '14px Arial', color: '#f1f1f1', alpha: 1 },
  ]);
  assert.equal(render({ text: '' }).background, undefined);
});

/** biome-ignore-all lint/complexity/noStaticOnlyClass: <explanation> */
/** biome-ignore-all lint/correctness/noInvalidUseBeforeDeclaration: <explanation> */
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

import type { VueConstructor } from 'vue';

import { getUserCacheName } from 'monitor-pc/common/user-display-name';

interface WatermarkOptions {
  font: string; // canvas font
  text: string; // 文本
  textColor: string; // 文本颜色
  width?: number; // 同一行相邻水印的中心间距
  height?: number; // 行距
  rotate?: number; // 旋转角度，单位为度
  staggered?: boolean; // 隔行错开半个间距
}

function drawWatermark(ctx: CanvasRenderingContext2D, text: string, options: WatermarkOptions) {
  const { canvas } = ctx;
  const { font, textColor, width, height, rotate, staggered } = options;
  if (width == null && height == null && rotate == null && !staggered) {
    // 未指定布局的图表沿用原有的测量字体、间距和绘制原点。
    const size = Math.ceil(ctx.measureText(text).width * 3);
    canvas.width = size;
    canvas.height = size;
    ctx.rotate(-Math.PI / 6);
    ctx.font = font;
    ctx.fillStyle = textColor;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    ctx.fillText(text, 0, 65);
    return;
  }

  const angle = ((rotate ?? -30) * Math.PI) / 180;
  const cos = Math.abs(Math.cos(angle));
  const sin = Math.abs(Math.sin(angle));
  ctx.font = font;
  const metrics = ctx.measureText(text);
  const textHeight = metrics.actualBoundingBoxAscent + metrics.actualBoundingBoxDescent || parseFloat(font) || 14;
  // 交错时两行分别居于 1/4 和 3/4 处。按旋转后的包围盒留出边距，避免长用户名在平铺边界被裁切。
  const minWidth = metrics.width * cos + textHeight * sin + 16;
  const minHeight = metrics.width * sin + textHeight * cos + 16;
  const rowHeight = Math.ceil(Math.max(height ?? 160, minHeight));
  canvas.width = Math.ceil(Math.max(width ?? 240, staggered ? minWidth * 2 : minWidth));
  canvas.height = staggered ? rowHeight * 2 : rowHeight;

  // 设置画布尺寸会重置绘图状态，透明度由 textColor 一次性指定。
  ctx.font = font;
  ctx.fillStyle = textColor;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  function drawAt(x: number, y: number) {
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle);
    ctx.fillText(text, 0, 0);
    ctx.restore();
  }
  drawAt(canvas.width / (staggered ? 4 : 2), rowHeight / 2);
  if (staggered) drawAt((canvas.width * 3) / 4, rowHeight * 1.5);
}

export default class WatermarkDirective {
  public static install(Vue: VueConstructor): void {
    Vue.directive('watermark', {
      bind(el: HTMLElement, binding: { value: Partial<WatermarkOptions> }): void {
        if (!binding.value) return;
        // 默认值
        const defaults: WatermarkOptions = {
          text: '',
          font: '14px Arial',
          textColor: '#f1f1f1',
        };
        const options: WatermarkOptions = { ...defaults, ...binding.value };
        const userName = getUserCacheName(options.text);
        if (!userName) return;
        const canvas = document.createElement('canvas');
        const ctx = canvas.getContext('2d');
        if (!ctx) return;
        drawWatermark(ctx, userName, options);
        el.style.backgroundImage = `url(${canvas.toDataURL('image/png')})`;
      },
    });
  }
}

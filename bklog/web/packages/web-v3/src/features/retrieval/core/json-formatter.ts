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
/**
 * 检索结果JSON格式化辅助类
 * 用于处理JSON格式化时的展开节点点击事件
 */
export default class JsonFormatter {
  isExpandNodeClick: boolean;
  private abortController: AbortController | null = null;
  private timeoutId: ReturnType<typeof setTimeout> | null = null;

  constructor() {
    this.isExpandNodeClick = false;
  }

  /**
   * 设置是否展开节点点击
   * @param isExpandNodeClick
   */
  setIsExpandNodeClick(isExpandNodeClick: boolean) {
    this.isExpandNodeClick = isExpandNodeClick;

    // 取消之前未执行的任务
    if (this.abortController) {
      this.abortController.abort();
    }
    if (this.timeoutId !== null) {
      clearTimeout(this.timeoutId);
      this.timeoutId = null;
    }

    this.abortController = new AbortController();
    void this.resetAfterClick(this.abortController.signal);
  }

  private async resetAfterClick(signal: AbortSignal) {
    const reset = () => {
      if (!signal.aborted) this.isExpandNodeClick = false;
    };
    if (window.scheduler?.postTask) {
      try {
        // 连续展开/收起时，取消前一次 postTask 会异步拒绝，必须等待并识别原任务的信号。
        await window.scheduler.postTask(reset, { priority: 'background', delay: 100, signal });
        return;
      } catch (error) {
        if (signal.aborted) return;
        console.warn('JsonFormatter: Error scheduling task:', error);
      }
    }

    this.timeoutId = setTimeout(() => {
      reset();
      this.timeoutId = null;
    }, 100);
  }
}

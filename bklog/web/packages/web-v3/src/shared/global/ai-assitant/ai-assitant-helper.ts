import { Ref, ref } from 'vue';
import type { IAssitantInstance, IAssitantOptions, IAssitantOptionsType, IQueryStringSendData, IRowSendData } from './index';
import { requestAIResult } from './ai-request';
import { TextToQueryResponse } from './interface';

/**
 * AI 助手工具类
 */
class AiAssitantHelper {
  aiAssitantRef: Ref<IAssitantInstance | null>;
  activePosition: 'search-bar' | 'row-box' | 'text-selection';
  private loadInstance?: () => Promise<void>;
  private pendingPosition?: [number?, number?, number?, number?];

  setAiAssitantLoader(loader: () => Promise<void>) {
    this.loadInstance = loader;
    return () => { if (this.loadInstance === loader) this.loadInstance = undefined; };
  }

  /**
   * 空闲/悬停时幂等预加载 AI 助手异步组件与 SDK，消除首次点击等待
   */
  preloadAiAssitant() {
    if (this.aiAssitantRef.value || !this.loadInstance) {
      return Promise.resolve();
    }
    return this.loadInstance().catch(() => {});
  }

  constructor() {
    this.aiAssitantRef = ref<IAssitantInstance>(null);
    this.activePosition = 'search-bar';
  }

  /**
   * 获取 AI 助手实例
   * 这里返回的是一个 Ref 对象，对象为AI助手组件实例
   * @returns
   */
  getAiAssitantInstance() {
    return this.aiAssitantRef;
  }

  /**
   * 设置 AI 助手实例
   * @param aiAssitantRef
   */
  setAiAssitantRef(aiAssitantRef: Ref<any | null>) {
    this.aiAssitantRef = aiAssitantRef;
  }

  /**
   * 搜索栏显示 AI 助手
   * @param options
   */
  showAiAssitant(options: Partial<IAssitantOptions> = {}, args: IQueryStringSendData) {
    return this.updateAiAssitantOptions(options, 'query_string_generate').then(() => {
      this.activePosition = 'search-bar';
      this.aiAssitantRef.value?.queryStringShowAiAssistant(args);
    });
  }

  /**
   * 更新 AI 助手实例的选项
   * @param options
   */
  async updateAiAssitantOptions(options: Partial<IAssitantOptions> = {}, type: IAssitantOptionsType = 'log_analysis') {
    if (!this.aiAssitantRef.value) await this.loadInstance?.();
    const result = await this.aiAssitantRef.value?.updateOptions(options, type);
    if (this.pendingPosition && this.aiAssitantRef.value) {
      this.aiAssitantRef.value.setPosition(...this.pendingPosition);
      this.pendingPosition = undefined;
    }
    return result;
  }

  /**
   * 打开 AI 助手并带有上下文信息
   * @param sendMsg
   * @param args
   */
  openAiAssitant(sendMsg: boolean, args: IRowSendData) {
    return this.updateAiAssitantOptions(undefined, 'log_analysis').then(() => {
      this.activePosition = 'row-box';
      this.aiAssitantRef.value?.open(sendMsg, args);
    });
  }

  /**
   * 设置引用文本
   * @param text
   */
  setCiteText(text: string) {
    return this.updateAiAssitantOptions(undefined, 'log_analysis').then(() => {
      this.activePosition = 'text-selection';
      this.aiAssitantRef.value?.setCiteText(text);
    });
  }

  /**
   * 判断是否点击了 AI 助手
   * @param e
   * @returns
   */
  isClickAiAssitant(e: MouseEvent) {
    const target = e.target as HTMLElement;
    const selector = '.ai-blueking-wrapper > .ai-blueking-container-wrapper > .ai-blueking-container';
    const aiBlueKineElement = document.querySelector(selector);
    return (
      aiBlueKineElement?.contains(target) ||
      target?.classList?.contains('ai-blueking-button-text') ||
      target?.closest('.ai-blueking-container-wrapper') ||
      target?.closest('.ai-blueking-form') ||
      target?.parentElement?.querySelector('.bkai-icon') !== null
    );
  }

  /**
   * 搜索栏使用AI助手时，点击其他位置关闭 AI 助手
   * @param e
   */
  closeAiAssitantWithSearchBar(e: MouseEvent) {
    if (this.aiAssitantRef.value?.isShown() && this.activePosition === 'search-bar' && !this.isClickAiAssitant(e)) {
      this.aiAssitantRef.value?.close();
    }
  }

  /**
   * 设置位置
   * @param x x轴坐标
   * @param y y轴坐标
   * @param width 宽度
   * @param height 高度
   */
  setPosition(x?: number, y?: number, width?: number, height?: number) {
    if (this.aiAssitantRef.value) this.aiAssitantRef.value.setPosition(x, y, width, height);
    else this.pendingPosition = [x, y, width, height];
  }

  /**
   * 判断 AI 助手是否显示
   * @returns
   */
  isShown() {
    return this.aiAssitantRef.value?.isShown();
  }

  /**
   * @description 请求自然语言转查询语句
   * @param args {IQueryStringSendData & { keyword: string }}
   * @returns {Promise<TextToQueryResponse>}
   */
  requestTextToQueryString(args: IQueryStringSendData & { keyword: string }): Promise<TextToQueryResponse> {
    return requestAIResult(args);
  }
}

/**
 * 单例
 */
export default new AiAssitantHelper();

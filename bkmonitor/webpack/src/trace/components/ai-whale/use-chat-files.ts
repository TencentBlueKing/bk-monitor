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
import { computed, shallowRef } from 'vue';

import { type IBinaryInputContent, type IRequestConfig, type IUserMessage, MessageType } from '@blueking/chat-helper';

import type { AiWhaleChatHelper } from './chat-client';
import type { createChatEvents } from './chat-events';
import type { OnArtifactClick, TagSchema, UploadFile } from '@blueking/chat-x';
import type { useI18n } from 'vue-i18n';

type Content = IUserMessage['content'];
type Upload = { cancelled: boolean; code: string; path?: string };
type UploadResult = { download_url?: string; error?: string; id?: string; path?: string; status: 'failed' | 'success' };

const isImage = (mime?: string, name?: string) =>
  mime?.startsWith('image/') || /\.(?:jpeg|jpg|png|gif|webp)$/i.test(name || '');
const binaries = (content: Content) => (Array.isArray(content) ? content.filter(item => item.type === 'binary') : []);
const paths = (schema?: TagSchema) =>
  new Set(
    schema?.flatMap(line =>
      line.flatMap(node =>
        node.type === 'tag' && ['artifact', 'file'].includes(node.data.type) ? [node.data.value] : []
      )
    )
  );

export const validContent = (value: unknown): value is Content =>
  typeof value === 'string'
    ? !!value.trim()
    : Array.isArray(value) &&
      value.length > 0 &&
      value.every(item =>
        item?.type === 'text'
          ? typeof item.text === 'string'
          : item?.type === 'binary' && typeof item.outputId === 'string' && item.outputId.trim()
      ) &&
      value.some(item => item.type === 'binary' || item.text.trim());

export const contentLabel = (content: Content) =>
  typeof content === 'string'
    ? content
    : content.map(item => (item.type === 'text' ? item.text : item.filename || item.outputId)).join(' ');

export const useChatFiles = (
  { http, message }: AiWhaleChatHelper,
  events: ReturnType<typeof createChatEvents>,
  options: {
    currentCode: () => string;
    enabled: () => boolean;
    ensureSession: () => Promise<null | string>;
    isActive: () => boolean;
    isLoading: () => boolean;
    supportsVision: () => boolean;
    t: ReturnType<typeof useI18n>['t'];
  }
) => {
  const { t } = options;
  // 同一业务下的不同会话也需要隔离输入框内的附件，不能仅用业务 ID 作为 ChatInput 的身份。
  const inputKey = shallowRef(Symbol('ai-whale-input'));
  const inputFiles = shallowRef<Partial<UploadFile>[]>([]);
  const uploads = new WeakMap<File, Upload>();
  // 仅暂存本地上传、还没落库的文件。历史文件从来不进入可删除集合。
  const staged = new Map<string, Map<string, IBinaryInputContent>>();
  const removals = new Set<string>();
  const enabled = computed(options.enabled);
  const imageError = () => t('当前模型不支持图片，请切换模型或移除图片');
  const unavailable = () => t('当前会话无法上传文件');
  const used = (code: string, path: string) =>
    code === options.currentCode() &&
    message.list.value.some(
      row =>
        row.role === 'user' &&
        (binaries(row.content).some(file => file.outputId === path) ||
          paths(row.property?.docSchema as TagSchema).has(path))
    );
  const remove = async (code: string, path: string) => {
    if (!staged.get(code)?.delete(path) || used(code, path)) return;
    const key = `session/${code}/pv_files/${path}`;
    removals.add(key);
    try {
      const receipt = (await http.session.deletePvFile(code, path)) as { deleted?: boolean };
      if (receipt?.deleted === false) throw new Error(t('文件删除失败'));
    } catch (error) {
      events.report(error, 'deleteFile', undefined, code === options.currentCode());
    } finally {
      removals.delete(key);
    }
  };
  const deleteFile = async (item: Partial<UploadFile>) => {
    if (!options.isActive()) return;
    const upload = item.file && uploads.get(item.file);
    if (!upload) return;
    upload.cancelled = true;
    if (upload.path) await remove(upload.code, upload.path);
  };

  const upload = async (files: File[]): Promise<UploadResult[]> => {
    const original = options.currentCode();
    const batch = files.map((file, index) => {
      const entry: Upload = { code: original, cancelled: false };
      uploads.set(file, entry);
      return { file, entry, index };
    });
    const result: UploadResult[] = files.map(() => ({ status: 'failed' }));
    try {
      if (!options.isActive() || options.isLoading() || !enabled.value) throw new Error(unavailable());
      const accepted = batch.filter(({ file }) => options.supportsVision() || !isImage(file.type, file.name));
      if (accepted.length !== batch.length) events.report(new Error(imageError()), 'upload');
      if (!accepted.length) return result;
      const code = original || (await options.ensureSession());
      if (!code || code !== options.currentCode() || !options.isActive() || options.isLoading() || !enabled.value)
        throw new Error(unavailable());
      const sending = accepted.filter(({ entry }) => !entry.cancelled);
      if (!sending.length) return result;
      const { results } = await http.session.uploadPvFiles(
        code,
        sending.map(item => item.file)
      );
      for (const [index, item] of sending.entries()) {
        const { file, entry } = item;
        const receipt = results?.[index];
        if (receipt?.status !== 'success' || !receipt.path) {
          result[item.index] = { status: 'failed', error: receipt?.error || t('文件上传失败') };
          continue;
        }
        entry.code = code;
        entry.path = receipt.path;
        const saved = staged.get(code) || new Map<string, IBinaryInputContent>();
        staged.set(code, saved);
        saved.set(receipt.path, {
          type: MessageType.Binary,
          outputId: receipt.path,
          id: receipt.id,
          filename: file.name,
          mimeType: receipt.mime_type || file.type,
          size: receipt.size,
          url: receipt.download_url,
        });
        // 用户可能已经移除文件，或已切换至另一会话。取消时始终按上传所属会话清理。
        if (entry.cancelled || code !== options.currentCode() || !options.isActive() || !enabled.value) {
          await remove(code, receipt.path);
          continue;
        }
        result[item.index] = receipt;
      }
      const failed = result.find(item => item.error);
      if (failed && code === options.currentCode()) events.report(new Error(failed.error), 'upload');
    } catch (error) {
      events.report(error, 'upload');
    }
    return result;
  };

  const artifactClick: OnArtifactClick = async file => {
    const code = options.currentCode();
    try {
      if (!code || !file.outputId || !options.isActive() || options.isLoading()) throw new Error(t('文件暂不可用'));
      const result = await http.session.getPvFileDownloadUrl(code, file.outputId);
      if (!options.isActive() || code !== options.currentCode()) return {};
      if (!result?.download_url && !result?.preview_url) throw new Error(t('文件暂不可用'));
      return { download_url: result.download_url, preview_url: result.preview_url };
    } catch (error) {
      events.report(error, 'downloadFile', undefined, code === options.currentCode());
      return {};
    }
  };

  // ChatInput 提交后立即清空文件列表。切会话或保存失败时，用标准 artifact 标签恢复，
  // 再次发送时只从当前会话的上传回执补全二进制块，绝不从标签推断文件地址。
  const restore = (draft: string | TagSchema, content: Content) => {
    const schema: TagSchema = typeof draft === 'string' ? [[{ type: 'text', text: draft }]] : draft;
    const existing = paths(schema);
    const tags = binaries(content)
      .filter(file => file.outputId && !existing.has(file.outputId))
      .map(file => ({
        type: 'tag' as const,
        data: {
          type: 'artifact',
          value: file.outputId,
          label: file.filename || file.outputId,
          icon: '',
          description: '',
        },
      }));
    return tags.length ? [...schema, tags] : draft;
  };
  const prepare = (content: Content, schema?: TagSchema): Content => {
    const saved = staged.get(options.currentCode());
    if (!saved?.size) return content;
    const parts =
      typeof content === 'string'
        ? [{ type: MessageType.Text as const, text: content }]
        : content.map(part => (part.type === 'binary' ? saved.get(part.outputId) || part : part));
    const referenced = [...paths(schema)].filter(path => !binaries(content).some(item => item.outputId === path));
    const restored = referenced.flatMap(path => (saved.has(path) ? [saved.get(path)] : []));
    return restored.length || Array.isArray(content) ? [...restored, ...parts] : content;
  };
  const validate = (content: Content) => {
    const files = binaries(content);
    if (!files.length) return true;
    if (!enabled.value) events.report(new Error(unavailable()), 'upload');
    else if (!options.supportsVision() && files.some(file => isImage(file.mimeType, file.filename)))
      events.report(new Error(imageError()), 'upload');
    else return true;
    return false;
  };
  const leave = (code: string, draft: string | TagSchema) => {
    const files = inputFiles.value;
    if (!files.length) return draft;
    // 组件内部保留 File 引用，只有离开带附件的输入框才需要重建。
    inputKey.value = Symbol('ai-whale-input');
    inputFiles.value = [];
    const saved = staged.get(code);
    const content = files.flatMap(item => {
      const entry = item.file && uploads.get(item.file);
      if (entry && !entry.path) entry.cancelled = true;
      return entry?.path && saved?.has(entry.path) ? [saved.get(entry.path)] : [];
    });
    return restore(draft, content);
  };
  const release = (code: string, content: Content) => {
    const saved = staged.get(code);
    for (const file of binaries(content)) saved?.delete(file.outputId);
    if (!saved?.size) staged.delete(code);
  };

  // 恢复草稿后附件显示为标签，删除标签不会触发 ChatInput 的 deleteFile。
  // 只响应编辑器发出的变更，切换会话、提交清空或恢复另一份草稿时不删除远端文件。
  const removeTags = (previous: string | TagSchema, next: string | TagSchema) => {
    const code = options.currentCode();
    if (!options.isActive() || options.isLoading() || !staged.get(code)?.size || typeof previous === 'string') return;
    const kept = paths(typeof next === 'string' ? undefined : next);
    for (const path of paths(previous)) {
      if (kept.has(path) || inputFiles.value.some(item => item.outputId === path)) continue;
      void remove(code, path);
    }
  };
  const discard = (code: string, content: Content) => {
    if (!options.isActive() || code !== options.currentCode()) return;
    for (const file of binaries(content)) void remove(code, file.outputId);
  };
  return {
    artifactClick,
    deleteFile,
    discard,
    enabled,
    hasFiles: computed(() => !!inputFiles.value.length),
    inputKey,
    // 旧实例唯一允许的收尾请求是其自身已上传、未发送且已登记撤销的文件。
    isRemoving: (request: IRequestConfig) =>
      request.method === 'DELETE' && removals.has(`${request.url}${request.params?.path}`),
    leave,
    prepare,
    release,
    removeTags,
    restore,
    upload,
    update: (files: Partial<UploadFile>[]) => {
      inputFiles.value = files;
    },
    validate,
    forget: (code: string) => staged.delete(code),
  };
};

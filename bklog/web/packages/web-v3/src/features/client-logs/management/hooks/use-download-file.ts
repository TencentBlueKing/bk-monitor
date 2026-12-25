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


import { useApplicationStore } from '@/app/state/domains/application-store';
import { blobDownload, readBlobRespToJson } from '@/shared/lib/util';
import { permissionScope, presentPermission, requestPermission } from '@/shared/lib/permission-actions';
import { parsePermissionFailure, type PermissionFailure } from '@/platform/http/permission';
import { axiosInstance } from '@/platform/http/index';
import { t } from '@/shared/composables/use-locale';

import { BK_LOG_STORAGE } from '@/app/state/store.type.ts';
import * as authorityMap from '../../../../shared/lib/authority-map';
import { showBatchDownloadFailures, showDownloadFailure } from '../download-message';

import type { DownloadFileFailure } from '../types';

/**
 * 从 Content-Disposition 响应头中解析文件名
 * 优先取 RFC 5987 编码格式（filename*=UTF-8''xxx），其次取普通格式（filename="xxx"）
 * @param contentDisposition Content-Disposition 响应头
 * @returns 解析出的文件名，解析失败时返回空字符串
 */
const parseFileNameFromHeader = (contentDisposition?: string): string => {
  if (!contentDisposition) return '';

  const encodedMatch = /filename\*\s*=\s*[^']*''([^;]+)/i.exec(contentDisposition);
  if (encodedMatch?.[1]) {
    try {
      return decodeURIComponent(encodedMatch[1].trim());
    } catch {
      // 编码不合法时忽略，继续尝试普通格式
    }
  }

  const match = /filename\s*=\s*("([^"]*)"|([^;]+))/i.exec(contentDisposition);
  if (!match) return '';

  return (match[2] ?? match[3] ?? '').trim();
};

/** 下载参数 */
interface DownloadFileOptions {
  /** 是否优先使用响应头 Content-Disposition 中的文件名，默认 false（使用入参 fileName） */
  useResponseFileName?: boolean;
}

/**
 * 文件下载 Hook
 * 用于统一处理表格中的文件下载逻辑（含权限校验）
 */
export const useDownloadFile = () => {
  const store = useApplicationStore();

  /**
   * 请求单个文件并触发浏览器保存；批量下载只返回失败记录，不逐条提示
   * @param fileName 文件名
   * @param bkBizId 业务ID
   * @param options 下载参数
   * @param showErrorMessage 是否逐条提示错误，批量下载时关闭
   */
  const requestFileDownload = async (
    fileName: string,
    bkBizId: number | string,
    options: DownloadFileOptions = {},
    showErrorMessage = true,
  ): Promise<DownloadFileFailure | PermissionFailure | null> => {
    const reportFailure = (message: string, code?: DownloadFileFailure['code']): DownloadFileFailure => {
      if (showErrorMessage) {
        showDownloadFailure(message);
      }
      return { file_name: fileName, message, ...(code === undefined ? {} : { code }) };
    };
    try {
      const res = await axiosInstance.get('/tgpa/task/download_file/', {
        params: {
          bk_biz_id: bkBizId,
          file_name: fileName,
        },
        responseType: 'blob',
        catchIsShowMessage: false,
      });
      const contentType = res.headers?.['content-type'] || '';
      if (!contentType.includes('application/zip')) {
        try {
          const jsonData = await readBlobRespToJson(res.data);
          const denied = parsePermissionFailure(jsonData);
          if (denied) return denied;
          if (jsonData?.code !== 0) {
            return reportFailure(jsonData?.message || String(t('文件不存在')), jsonData.code);
          }
        } catch {
          return reportFailure(String(t('文件不存在')));
        }
      }
      // 仅按需取响应头文件名（后端会按 openid/任务ID/创建人/创建时间生成），未开启或解析失败时使用入参文件名
      const responseFileName = options.useResponseFileName
        ? parseFileNameFromHeader(res.headers?.['content-disposition'])
        : '';
      blobDownload(res.data, responseFileName || fileName);
      return null;
    } catch (error) {
      const denied = parsePermissionFailure(error);
      if (denied) return denied;
      console.error('下载失败:', error);
      return reportFailure(String(t('文件下载失败，请稍后重试')));
    }
  };

  /** 无下载权限时弹出权限申请 */
  const requestApplyPermission = async () => {
    const paramData = {
      action_ids: [authorityMap.DOWNLOAD_FILE_AUTH],
      resources: [
        {
          type: 'space',
          id: store.spaceUid,
        },
      ],
    };
    await requestPermission(store, paramData);
  };

  /**
   * 下载文件
   * @param fileName 文件名
   * @param isAllowedDownload 是否有下载权限
   * @param options 下载参数
   */
  const downloadFile = async (fileName: string, isAllowedDownload: boolean, options: DownloadFileOptions = {}) => {
    if (isAllowedDownload) {
      const current = permissionScope(store);
      const failure = await requestFileDownload(fileName, store.storage[BK_LOG_STORAGE.BK_BIZ_ID], options);
      if (failure && 'kind' in failure && current()) presentPermission(store, failure);
    } else {
      await requestApplyPermission();
    }
  };

  /**
   * 按文件名去重后串行下载，结束后汇总失败；单个失败不影响后续文件，无权限时仅申请一次
   * @param fileNames 文件名列表
   * @param isAllowedDownload 是否有下载权限
   * @param options 下载参数
   */
  const downloadFiles = async (fileNames: string[], isAllowedDownload: boolean, options: DownloadFileOptions = {}) => {
    const uniqueFileNames = [...new Set(fileNames.filter((item): item is NonNullable<typeof item> => Boolean(item)))];
    if (!uniqueFileNames.length) return;
    if (!isAllowedDownload) {
      await requestApplyPermission();
      return;
    }
    const bkBizId = store.storage[BK_LOG_STORAGE.BK_BIZ_ID];
    const failedTasks: DownloadFileFailure[] = [];
    const current = permissionScope(store);
    let denied: PermissionFailure | undefined;
    for (const fileName of uniqueFileNames) {
      const failure = await requestFileDownload(fileName, bkBizId, options, false);
      if (!current()) return;
      if (failure && 'kind' in failure) denied ??= failure;
      else if (failure) failedTasks.push(failure);
    }
    if (denied) presentPermission(store, denied);
    showBatchDownloadFailures(failedTasks);
  };

  return {
    downloadFile,
    downloadFiles,
  };
};

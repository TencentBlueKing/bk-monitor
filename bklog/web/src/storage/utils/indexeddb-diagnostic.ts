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

export const INDEXEDDB_UNUSABLE_ERROR_MESSAGE = 'IndexedDB is not usable in WebWorker search';

export type IndexedDBFailureCategory =
  | 'blocked-or-version'
  | 'corrupted-or-open-failed'
  | 'none'
  | 'quota-exceeded'
  | 'security-restricted'
  | 'unknown'
  | 'unsupported';

export type IndexedDBFailureStage = 'none' | 'open' | 'support-check' | 'worker-write';

export interface IndexedDBDiagnosticInfo {
  usable: boolean | null;
  supported: boolean;
  category: IndexedDBFailureCategory;
  errorName: string;
  errorMessage: string;
  stage: IndexedDBFailureStage;
  isSecureContext: boolean | null;
  isInIframe: boolean;
  origin: string;
  userAgent: string;
  timestamp: number;
}

export interface IndexedDBCategoryMetadata {
  priorityStepIndex: 0 | 1 | 2;
  labelKey: string;
  summaryKey: string;
}

const extractErrorDetails = (error: unknown, explicitName?: string, explicitMessage?: string) => {
  const errObj = error as {
    inner?: { message?: string; name?: string };
    message?: string;
    name?: string;
  } | null;
  const innerName = typeof errObj?.inner?.name === 'string' ? errObj.inner.name : '';
  const innerMessage = typeof errObj?.inner?.message === 'string' ? errObj.inner.message : '';
  const baseName =
    explicitName ||
    (error instanceof Error ? error.name : typeof errObj?.name === 'string' ? errObj.name : '') ||
    innerName;
  const baseMessage =
    explicitMessage ||
    (error instanceof Error
      ? error.message
      : typeof errObj?.message === 'string'
        ? errObj.message
        : error
          ? String(error)
          : '') ||
    innerMessage;

  return {
    errorName: baseName.trim(),
    errorMessage: baseMessage.trim(),
    combinedText: `${baseName} ${innerName} ${baseMessage} ${innerMessage}`.toLowerCase(),
  };
};

export function classifyIndexedDBError(
  error: unknown,
  options: {
    errorMessage?: string;
    errorName?: string;
    supported?: boolean;
  } = {},
): {
  category: IndexedDBFailureCategory;
  errorMessage: string;
  errorName: string;
} {
  const { errorName, errorMessage, combinedText } = extractErrorDetails(error, options.errorName, options.errorMessage);

  if (
    options.supported === false ||
    /indexeddb is undefined|not supported|notsupportederror|does not support indexeddb/.test(combinedText)
  ) {
    return {
      category: 'unsupported',
      errorName: errorName || 'NotSupportedError',
      errorMessage,
    };
  }

  if (/quotaexceedederror|quota|storage limit|disk.*full|insufficient.*space/.test(combinedText)) {
    return {
      category: 'quota-exceeded',
      errorName: errorName || 'QuotaExceededError',
      errorMessage,
    };
  }

  if (
    /securityerror|incognito|private|third-party|storage.*disabled|access.*denied|permission.*denied|insecure/.test(
      combinedText,
    )
  ) {
    return {
      category: 'security-restricted',
      errorName: errorName || 'SecurityError',
      errorMessage,
    };
  }

  if (/blockederror|versionerror|blocked|version.*change|upgradeneeded/.test(combinedText)) {
    return {
      category: 'blocked-or-version',
      errorName: errorName || 'VersionOrBlockedError',
      errorMessage,
    };
  }

  if (
    /openfailederror|databaseclosederror|invalidstateerror|unknownerror|backing\s?store|corrupt|internal error|leveldb|sqlite|idbfactory|idbdatabase|object store/.test(
      combinedText,
    )
  ) {
    return {
      category: 'corrupted-or-open-failed',
      errorName: errorName || 'OpenFailedError',
      errorMessage,
    };
  }

  return {
    category: 'unknown',
    errorName,
    errorMessage,
  };
}

export function isIndexedDBUnavailableMessage(message?: string | null): boolean {
  if (!message) {
    return false;
  }

  const normalized = String(message).trim().toLowerCase();
  if (!normalized) {
    return false;
  }

  if (normalized.includes('indexeddb is not usable')) {
    return true;
  }

  if (
    normalized.includes('indexeddb') &&
    /not supported|unsupported|open failed|openfailederror|databaseclosederror|securityerror|quotaexceedederror|unknownerror|blockederror|versionerror|disabled|unavailable|不可用|不支持/.test(
      normalized,
    )
  ) {
    return true;
  }

  return (
    /^\[(write|indexeddb)\]/.test(normalized) &&
    /openfailederror|databaseclosederror|quotaexceedederror|securityerror|notsupportederror|versionerror|blockederror|unknownerror|invalidstateerror|idbfactory|idbdatabase|backing\s?store|dexie/.test(
      normalized,
    )
  );
}

export function getIndexedDBCategoryMetadata(category: IndexedDBFailureCategory): IndexedDBCategoryMetadata {
  switch (category) {
    case 'unsupported':
      return {
        priorityStepIndex: 2,
        labelKey: '浏览器未提供或已禁用 IndexedDB 接口',
        summaryKey:
          '当前浏览器环境未暴露 window.indexedDB 接口或内核版本过旧，建议在控制台验证后更新或改用最新版 Chrome / Edge。',
      };
    case 'security-restricted':
      return {
        priorityStepIndex: 0,
        labelKey: '隐私/无痕模式或站点存储权限受限',
        summaryKey:
          '常见于无痕浏览模式、站点被禁止保存本地数据、第三方 iframe 存储受限或浏览器隐私插件拦截了存储访问。',
      };
    case 'quota-exceeded':
      return {
        priorityStepIndex: 1,
        labelKey: '浏览器本地存储配额已满或磁盘空间不足',
        summaryKey: '当前站点本地存储配额耗尽或系统磁盘可用空间不足，建议清理该站点的 IndexedDB 缓存并释放空间后重试。',
      };
    case 'blocked-or-version':
      return {
        priorityStepIndex: 1,
        labelKey: '多标签页连接阻塞或数据库版本冲突',
        summaryKey: '可能存在其他标签页占用旧版本数据库升级，请关闭同站点的其他标签页或清理站点存储后刷新重试。',
      };
    case 'corrupted-or-open-failed':
      return {
        priorityStepIndex: 1,
        labelKey: '本地数据库打开失败或存储文件异常',
        summaryKey: '浏览器本地数据库文件可能损坏或内核目录无写入权限，建议在开发者工具清理站点数据后重新加载。',
      };
    default:
      return {
        priorityStepIndex: 0,
        labelKey: '当前浏览器环境下 IndexedDB 不可用',
        summaryKey: '请按顺序排查浏览器的无痕模式与站点存储权限、本地存储配额以及开发者工具控制台报错信息。',
      };
  }
}

export function collectRuntimeEnvironmentSnapshot(): Pick<
  IndexedDBDiagnosticInfo,
  'isInIframe' | 'isSecureContext' | 'origin' | 'supported' | 'userAgent'
> {
  if (typeof window === 'undefined') {
    return {
      supported: false,
      isSecureContext: null,
      isInIframe: false,
      origin: '',
      userAgent: '',
    };
  }

  let isInIframe = false;
  try {
    isInIframe = window.self !== window.top;
  } catch {
    isInIframe = true;
  }

  return {
    supported: typeof window.indexedDB !== 'undefined',
    isSecureContext: typeof window.isSecureContext === 'boolean' ? window.isSecureContext : null,
    isInIframe,
    origin: window.location?.origin || '',
    userAgent: typeof navigator !== 'undefined' ? navigator.userAgent || '' : '',
  };
}

export function formatIndexedDBDiagnosticReport(diagnostic: IndexedDBDiagnosticInfo, rawError?: string): string {
  const isoTime = diagnostic.timestamp ? new Date(diagnostic.timestamp).toISOString() : new Date().toISOString();
  const lines = [
    '=== BKLog IndexedDB Diagnostic ===',
    `Time: ${isoTime}`,
    `Category: ${diagnostic.category}`,
    `Stage: ${diagnostic.stage}`,
    `IndexedDB API Supported: ${diagnostic.supported ? 'yes' : 'no'}`,
    `IndexedDB Usable: ${diagnostic.usable === null ? 'unknown' : diagnostic.usable ? 'yes' : 'no'}`,
    `Secure Context: ${diagnostic.isSecureContext === null ? 'unknown' : diagnostic.isSecureContext ? 'yes' : 'no'}`,
    `Embedded In Iframe: ${diagnostic.isInIframe ? 'yes' : 'no'}`,
    `Origin: ${diagnostic.origin || 'N/A'}`,
    `Error Name: ${diagnostic.errorName || 'N/A'}`,
    `Error Message: ${diagnostic.errorMessage || rawError || 'N/A'}`,
    `User Agent: ${diagnostic.userAgent || 'N/A'}`,
  ];

  return lines.join('\n');
}

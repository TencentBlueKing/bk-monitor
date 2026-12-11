// 解析 bk-user-web 网关根地址，供用户展示信息接口拼接使用

export interface UserApiRootEnv {
  nodeEnv?: string;
  bkUserWebApiUrl?: string;
  bkPaasApiHost?: string;
  pageProtocol?: string;
}

const DEV_GATEWAY_ROOT = '/api/bk-user-web/prod';

function normalizeRoot(root: string, pageProtocol: string): string {
  const normalized = root.trim().replace(/\/+$/, '');
  if (!normalized || !pageProtocol) {
    return normalized;
  }
  return normalized.replace(/^http:/i, pageProtocol);
}

export function resolveUserWebApiRoot(env: UserApiRootEnv): string {
  if (env.nodeEnv === 'development') {
    return DEV_GATEWAY_ROOT;
  }

  const pageProtocol = env.pageProtocol || '';
  const configuredRoot = normalizeRoot(env.bkUserWebApiUrl || '', pageProtocol);
  if (configuredRoot) {
    return configuredRoot;
  }

  const paasHost = normalizeRoot(env.bkPaasApiHost || '', pageProtocol);
  if (paasHost) {
    return `${paasHost}${DEV_GATEWAY_ROOT}`;
  }

  throw new Error('bk-user-web gateway root is not configured');
}

import type { ApiFailure } from '@/pages/alarm-governance/typings';

export function isDetailForbidden(failure: unknown) {
  const error = failure as ApiFailure;
  return [403, 499].includes(error?.status) || [error?.code, error?.data?.code].some(code =>
    ['403', '9900403'].includes(String(code))
  );
}

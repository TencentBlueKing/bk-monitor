/* Copyright (C) 2026 Tencent. BlueKing PaaS, MIT License. */

import { shallowReactive } from 'vue';

const pending = shallowReactive(new WeakSet<() => unknown>());

export function isDialogConfirming(action: () => unknown) {
  return pending.has(action);
}

/**
 * A controlled TDesign dialog stays open until its action explicitly closes it.
 * Validation can reject with a field-error map. Allow retries after it settles.
 */
export async function runDialogConfirmation(action: () => unknown) {
  if (pending.has(action)) return;
  pending.add(action);
  try {
    await action();
  } catch (error) {
    if (error instanceof Error) console.error(error);
  } finally {
    pending.delete(action);
  }
}

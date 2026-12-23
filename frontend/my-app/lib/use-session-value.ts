"use client";

import { useMemo, useSyncExternalStore } from "react";

// The pages only read what the home page stored before navigating, so there is
// nothing to subscribe to.
const subscribe = () => () => {};

/**
 * Read a JSON value from sessionStorage.
 *
 * Returns `undefined` while the page is being rendered on the server, then the
 * stored value, or `null` when there is none.
 */
export function useSessionValue<T>(key: string): T | null | undefined {
  const raw = useSyncExternalStore(
    subscribe,
    () => sessionStorage.getItem(key),
    () => undefined
  );
  return useMemo(() => (raw ? (JSON.parse(raw) as T) : raw === undefined ? undefined : null), [raw]);
}

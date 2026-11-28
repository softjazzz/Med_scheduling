import { App } from "antd";
import { type DependencyList, useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "./api/client";

function depsEqual(a: DependencyList | null, b: DependencyList): boolean {
  if (a === null || a.length !== b.length) return false;
  for (let i = 0; i < b.length; i += 1) {
    if (!Object.is(a[i], b[i])) return false;
  }
  return true;
}

/** Load server data; the latest call wins, errors surface as a toast.
 *
 * P1-18: Binds each resolved snapshot to the `deps` that produced it and synchronously
 * marks `stale: true` and `loading: true` on the very render where `deps` change.
 */
export function useLoad<T>(
  load: () => Promise<T>,
  deps: DependencyList,
): { data: T | undefined; loading: boolean; stale: boolean; reload: () => Promise<T | undefined> } {
  const { message } = App.useApp();
  const [snapshot, setSnapshot] = useState<{ data: T | undefined; deps: DependencyList | null }>({
    data: undefined,
    deps: null,
  });
  const [fetching, setFetching] = useState(true);
  const seq = useRef(0);
  const depsRef = useRef<DependencyList>(deps);
  depsRef.current = deps;
  // `deps` stand in for the loader's identity, as with useEffect
  const run = useCallback(load, deps);

  const reload = useCallback(async () => {
    const id = ++seq.current;
    const targetDeps = [...depsRef.current];
    setFetching(true);
    try {
      const value = await run();
      if (id === seq.current) setSnapshot({ data: value, deps: targetDeps });
      return value;
    } catch (err) {
      if (id === seq.current && !(err instanceof ApiError && err.status === 401)) {
        message.error(err instanceof ApiError ? err.display : "加载失败，请稍后重试");
      }
      return undefined;
    } finally {
      if (id === seq.current) setFetching(false);
    }
  }, [run, message]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const stale = !depsEqual(snapshot.deps, deps);
  return { data: snapshot.data, loading: fetching || stale, stale, reload };
}

export function errorText(err: unknown): string {
  return err instanceof ApiError ? err.display : "操作失败，请稍后重试";
}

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

export interface LoadSnapshot<T> {
  data: T | undefined;
  dataDeps: DependencyList | null;
  settledDeps: DependencyList | null;
  error: string | null;
}

export function initialLoadSnapshot<T>(): LoadSnapshot<T> {
  return {
    data: undefined,
    dataDeps: null,
    settledDeps: null,
    error: null,
  };
}

export function settleLoadSuccess<T>(value: T, targetDeps: DependencyList): LoadSnapshot<T> {
  return {
    data: value,
    dataDeps: targetDeps,
    settledDeps: targetDeps,
    error: null,
  };
}

export function settleLoadFailure<T>(
  prev: LoadSnapshot<T>,
  targetDeps: DependencyList,
  error: string,
): LoadSnapshot<T> {
  return {
    data: prev.data,
    dataDeps: prev.dataDeps,
    settledDeps: targetDeps,
    error,
  };
}

export function deriveLoadState<T>(
  snapshot: LoadSnapshot<T>,
  fetching: boolean,
  deps: DependencyList,
): { data: T | undefined; loading: boolean; stale: boolean; error: string | null } {
  const stale = !depsEqual(snapshot.dataDeps, deps);
  const settledForDeps = depsEqual(snapshot.settledDeps, deps);
  const loading = fetching || !settledForDeps;
  const error = settledForDeps ? snapshot.error : null;
  return { data: snapshot.data, loading, stale, error };
}

export function loadErrorText(err: unknown): string {
  return err instanceof ApiError ? err.display : "加载失败，请稍后重试";
}

export async function runLoadRequest<T>(opts: {
  id: number;
  isCurrent: (id: number) => boolean;
  targetDeps: DependencyList;
  run: () => Promise<T>;
  onStart: () => void;
  onSuccess: (value: T, targetDeps: DependencyList) => void;
  onFailure: (targetDeps: DependencyList, errorText: string, err: unknown) => void;
  onFinish: () => void;
}): Promise<T | undefined> {
  opts.onStart();
  try {
    const value = await opts.run();
    if (opts.isCurrent(opts.id)) {
      opts.onSuccess(value, opts.targetDeps);
    }
    return value;
  } catch (err) {
    if (opts.isCurrent(opts.id)) {
      opts.onFailure(opts.targetDeps, loadErrorText(err), err);
    }
    return undefined;
  } finally {
    if (opts.isCurrent(opts.id)) {
      opts.onFinish();
    }
  }
}

/** Load server data; the latest call wins, errors surface as a toast.
 *
 * P1-18: Binds each resolved snapshot to the `deps` that produced it and synchronously
 * marks `stale: true` and `loading: true` on the very render where `deps` change.
 * R2-C: Tracks `settledDeps` and `error` independently from `dataDeps` so a failed
 * initial (or post-deps-change) request terminates `loading` (`loading === false`)
 * while preserving `stale` until fresh data for the current `deps` resolves.
 */
export function useLoad<T>(
  load: () => Promise<T>,
  deps: DependencyList,
): {
  data: T | undefined;
  loading: boolean;
  stale: boolean;
  error: string | null;
  reload: () => Promise<T | undefined>;
} {
  const { message } = App.useApp();
  const [snapshot, setSnapshot] = useState<LoadSnapshot<T>>(initialLoadSnapshot);
  const [fetching, setFetching] = useState(true);
  const seq = useRef(0);
  const depsRef = useRef<DependencyList>(deps);
  depsRef.current = deps;
  // `deps` stand in for the loader's identity, as with useEffect
  const run = useCallback(load, deps);

  const reload = useCallback(async () => {
    const id = ++seq.current;
    const targetDeps = [...depsRef.current];
    return runLoadRequest({
      id,
      isCurrent: (reqId) => reqId === seq.current,
      targetDeps,
      run,
      onStart: () => setFetching(true),
      onSuccess: (value, d) => setSnapshot(settleLoadSuccess(value, d)),
      onFailure: (d, msg, err) => {
        setSnapshot((prev) => settleLoadFailure(prev, d, msg));
        if (!(err instanceof ApiError && err.status === 401)) {
          message.error(msg);
        }
      },
      onFinish: () => setFetching(false),
    });
  }, [run, message]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const view = deriveLoadState(snapshot, fetching, deps);
  return { ...view, reload };
}

export function errorText(err: unknown): string {
  return err instanceof ApiError ? err.display : "操作失败，请稍后重试";
}

import { App } from "antd";
import { type DependencyList, useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "./api/client";

/** Load server data; the latest call wins, errors surface as a toast. */
export function useLoad<T>(
  load: () => Promise<T>,
  deps: DependencyList,
): { data: T | undefined; loading: boolean; reload: () => Promise<T | undefined> } {
  const { message } = App.useApp();
  const [data, setData] = useState<T>();
  const [loading, setLoading] = useState(true);
  const seq = useRef(0);
  // `deps` stand in for the loader's identity, as with useEffect
  const run = useCallback(load, deps);

  const reload = useCallback(async () => {
    const id = ++seq.current;
    setLoading(true);
    try {
      const value = await run();
      if (id === seq.current) setData(value);
      return value;
    } catch (err) {
      if (id === seq.current && !(err instanceof ApiError && err.status === 401)) {
        message.error(err instanceof ApiError ? err.display : "加载失败，请稍后重试");
      }
      return undefined;
    } finally {
      if (id === seq.current) setLoading(false);
    }
  }, [run, message]);

  useEffect(() => {
    void reload();
  }, [reload]);

  return { data, loading, reload };
}

export function errorText(err: unknown): string {
  return err instanceof ApiError ? err.display : "操作失败，请稍后重试";
}

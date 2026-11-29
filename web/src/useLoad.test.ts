import { describe, expect, it } from "vitest";

import { ApiError } from "./api/client";
import {
  deriveLoadState,
  initialLoadSnapshot,
  runLoadRequest,
  settleLoadFailure,
  settleLoadSuccess,
} from "./useLoad";

function createLoadHarness<T>(initialDeps: unknown[]) {
  let snapshot = initialLoadSnapshot<T>();
  let fetching = true;
  let seq = 0;
  let currentDeps = [...initialDeps];
  const toasts: string[] = [];

  return {
    setDeps(next: unknown[]) {
      currentDeps = [...next];
    },
    view() {
      return deriveLoadState(snapshot, fetching, currentDeps);
    },
    toasts() {
      return toasts;
    },
    load(run: () => Promise<T>) {
      const id = ++seq;
      const targetDeps = [...currentDeps];
      return runLoadRequest({
        id,
        isCurrent: (reqId) => reqId === seq,
        targetDeps,
        run,
        onStart: () => {
          fetching = true;
        },
        onSuccess: (value, d) => {
          snapshot = settleLoadSuccess(value, d);
        },
        onFailure: (d, msg, err) => {
          snapshot = settleLoadFailure(snapshot, d, msg);
          if (!(err instanceof ApiError && err.status === 401)) {
            toasts.push(msg);
          }
        },
        onFinish: () => {
          fetching = false;
        },
      });
    },
  };
}

describe("useLoad state machine (af3f97f P2 regression)", () => {
  it("sets loading=false and surfaces error after initial request rejects", async () => {
    const h = createLoadHarness<string>(["ward-1"]);
    expect(h.view()).toEqual({
      data: undefined,
      loading: true,
      stale: true,
      error: null,
    });

    await h.load(() =>
      Promise.reject(new ApiError(500, { code: "INTERNAL", title: "服务暂不可用" })),
    );

    const after = h.view();
    expect(after.data).toBeUndefined();
    expect(after.loading).toBe(false);
    expect(after.stale).toBe(true);
    expect(after.error).toBe("服务暂不可用");
    expect(h.toasts()).toEqual(["服务暂不可用"]);
  });

  it("sets loading=false on 401 initial failure without firing error toast", async () => {
    const h = createLoadHarness<string>(["ward-1"]);
    await h.load(() =>
      Promise.reject(new ApiError(401, { code: "UNAUTHORIZED", title: "登录已过期" })),
    );

    const after = h.view();
    expect(after.loading).toBe(false);
    expect(after.error).toBe("登录已过期");
    expect(h.toasts()).toEqual([]);
  });

  it("marks loading=true and stale=true synchronously on deps change and settles cleanly on failure or success", async () => {
    const h = createLoadHarness<string>(["ward-1"]);
    await h.load(() => Promise.resolve("ward-1-data"));
    expect(h.view()).toEqual({
      data: "ward-1-data",
      loading: false,
      stale: false,
      error: null,
    });

    // Synchronous deps switch before effect triggers reload
    h.setDeps(["ward-2"]);
    expect(h.view()).toEqual({
      data: "ward-1-data",
      loading: true,
      stale: true,
      error: null,
    });

    // New deps request rejects -> loading stops, stale stays true so old data is never trusted
    await h.load(() => Promise.reject(new Error("network down")));
    expect(h.view()).toEqual({
      data: "ward-1-data",
      loading: false,
      stale: true,
      error: "加载失败，请稍后重试",
    });

    // Retry succeeds -> data updates, stale clears, error clears
    await h.load(() => Promise.resolve("ward-2-data"));
    expect(h.view()).toEqual({
      data: "ward-2-data",
      loading: false,
      stale: false,
      error: null,
    });
  });

  it("ignores out-of-order rejection from a superseded request", async () => {
    const h = createLoadHarness<string>(["ward-1"]);
    let rejectSlow!: (err: unknown) => void;
    const slowPromise = new Promise<string>((_res, rej) => {
      rejectSlow = rej;
    });

    const p1 = h.load(() => slowPromise);
    h.setDeps(["ward-2"]);
    const p2 = h.load(() => Promise.resolve("fresh-ward-2"));
    await p2;

    rejectSlow(new ApiError(500, { code: "STALE_FAIL", title: "旧请求失败" }));
    await p1;

    expect(h.view()).toEqual({
      data: "fresh-ward-2",
      loading: false,
      stale: false,
      error: null,
    });
    expect(h.toasts()).toEqual([]);
  });
});

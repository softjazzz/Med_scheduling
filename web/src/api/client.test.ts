import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api, ApiError, setToken, setUnauthorizedHandler } from "./client";

class MemoryStorage implements Storage {
  private store = new Map<string, string>();
  get length(): number {
    return this.store.size;
  }
  clear(): void {
    this.store.clear();
  }
  getItem(key: string): string | null {
    return this.store.has(key) ? (this.store.get(key) ?? null) : null;
  }
  key(index: number): string | null {
    return Array.from(this.store.keys())[index] ?? null;
  }
  removeItem(key: string): void {
    this.store.delete(key);
  }
  setItem(key: string, value: string): void {
    this.store.set(key, String(value));
  }
}

describe("api client", () => {
  const originalFetch = globalThis.fetch;
  const originalSessionStorage = globalThis.sessionStorage;

  beforeEach(() => {
    Object.defineProperty(globalThis, "sessionStorage", {
      value: new MemoryStorage(),
      configurable: true,
      writable: true,
    });
    setToken("nst_test_token_123");
    setUnauthorizedHandler(() => undefined);
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    Object.defineProperty(globalThis, "sessionStorage", {
      value: originalSessionStorage,
      configurable: true,
      writable: true,
    });
    vi.restoreAllMocks();
  });

  it("api.del sends HTTP DELETE with Authorization and Idempotency-Key headers", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ id: "g1", revoked_at: "2026-12-01T00:00:00Z" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    const result = await api.del<{ id: string; revoked_at: string }>(
      "/departments/dept-1/support-wards/g1",
    );

    expect(result).toEqual({ id: "g1", revoked_at: "2026-12-01T00:00:00Z" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/departments/dept-1/support-wards/g1");
    expect(init.method).toBe("DELETE");
    expect(init.body).toBeUndefined();
    const headers = init.headers as Record<string, string>;
    expect(headers.Authorization).toBe("Bearer nst_test_token_123");
    expect(headers["Idempotency-Key"]).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i,
    );
    expect(headers["Content-Type"]).toBeUndefined();
  });

  it("api.del generates distinct Idempotency-Key values across consecutive calls", async () => {
    const fetchMock = vi.fn().mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await api.del("/departments/d1/support-wards/g1");
    await api.del("/departments/d1/support-wards/g2");

    const h1 = (fetchMock.mock.calls[0]?.[1] as RequestInit).headers as Record<string, string>;
    const h2 = (fetchMock.mock.calls[1]?.[1] as RequestInit).headers as Record<string, string>;
    expect(h1["Idempotency-Key"]).toBeTruthy();
    expect(h2["Idempotency-Key"]).toBeTruthy();
    expect(h1["Idempotency-Key"]).not.toBe(h2["Idempotency-Key"]);
  });

  it("api.del throws ApiError with server code and detail on 404/403", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          code: "SUPPORT_WARD_NOT_FOUND",
          title: "没有找到有效的跨区支援授权",
          detail: "授权可能已被撤销",
        }),
        { status: 404, headers: { "Content-Type": "application/problem+json" } },
      ),
    );
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await expect(api.del("/departments/d1/support-wards/missing")).rejects.toMatchObject({
      status: 404,
      code: "SUPPORT_WARD_NOT_FOUND",
      message: "没有找到有效的跨区支援授权",
      detail: "授权可能已被撤销",
    });
  });

  it("preserves existing api.get without Idempotency-Key and api.patch with JSON body and Idempotency-Key", async () => {
    const fetchMock = vi.fn().mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify({ version: 2 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await api.get("/wards/w1/staff");
    await api.patch("/wards/w1/staff/s1", { expected_version: 1, name: "张敏" });

    const getInit = fetchMock.mock.calls[0]?.[1] as RequestInit;
    const getHeaders = getInit.headers as Record<string, string>;
    expect(getInit.method).toBe("GET");
    expect(getHeaders["Idempotency-Key"]).toBeUndefined();

    const patchInit = fetchMock.mock.calls[1]?.[1] as RequestInit;
    const patchHeaders = patchInit.headers as Record<string, string>;
    expect(patchInit.method).toBe("PATCH");
    expect(patchHeaders["Idempotency-Key"]).toBeTruthy();
    expect(patchHeaders["Content-Type"]).toBe("application/json");
    expect(patchInit.body).toBe(JSON.stringify({ expected_version: 1, name: "张敏" }));
  });

  it("clears token and invokes unauthorized handler on 401", async () => {
    const on401 = vi.fn();
    setUnauthorizedHandler(on401);
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ code: "UNAUTHENTICATED", title: "请先登录" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      }),
    );
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await expect(api.del("/departments/d1/support-wards/g1")).rejects.toBeInstanceOf(ApiError);
    expect(on401).toHaveBeenCalledTimes(1);
    expect(globalThis.sessionStorage.getItem("nsched.token")).toBeNull();
  });
});

// HTTP client for nsched-api: bearer token, idempotency keys, problem+json errors.
// The server is the source of truth; this module never computes results itself.

import { resolveDownloadFilename } from "../printHelpers";

const TOKEN_KEY = "nsched.token";
const BASE = "/api/v1";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: string;
  readonly errors: { path?: string; message: string; row?: number; column?: string }[];
  readonly conflict?: Record<string, unknown>;

  constructor(status: number, body: Record<string, unknown>) {
    super(String(body.title ?? `请求失败（${status}）`));
    this.status = status;
    this.code = String(body.code ?? "UNKNOWN");
    this.detail = String(body.detail ?? "");
    this.errors = Array.isArray(body.errors) ? (body.errors as ApiError["errors"]) : [];
    if (body.conflict && typeof body.conflict === "object") {
      this.conflict = body.conflict as Record<string, unknown>;
    }
  }

  /** One line for a toast: title plus detail. */
  get display(): string {
    return this.detail ? `${this.message}：${this.detail}` : this.message;
  }
}

let onUnauthorized: () => void = () => undefined;

export function setUnauthorizedHandler(handler: () => void): void {
  onUnauthorized = handler;
}

export function getToken(): string | null {
  try {
    return sessionStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setToken(token: string | null): void {
  try {
    if (token) sessionStorage.setItem(TOKEN_KEY, token);
    else sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    // storage unavailable: the session simply does not persist across reloads
  }
}

function newKey(): string {
  return crypto.randomUUID();
}

function isMobilePortalRoute(): boolean {
  try {
    return typeof window !== "undefined" && window.location.hash.startsWith("#/mobile");
  } catch {
    return false;
  }
}

async function request<T>(
  method: string,
  path: string,
  body?: unknown,
  options: {
    write?: boolean;
    raw?: boolean;
    rawWithMeta?: boolean;
    form?: FormData;
    extraHeaders?: Record<string, string>;
  } = {},
): Promise<T> {
  const headers: Record<string, string> = {};
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  if (isMobilePortalRoute()) headers["X-Client-Channel"] = "h5";
  if (options.extraHeaders) Object.assign(headers, options.extraHeaders);
  if (options.write) headers["Idempotency-Key"] = newKey();
  let payload: BodyInit | undefined;
  if (options.form) payload = options.form;
  else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  const resp = await fetch(BASE + path, { method, headers, body: payload });
  if (resp.status === 401) {
    setToken(null);
    onUnauthorized();
  }
  if (!resp.ok) {
    let problem: Record<string, unknown> = {};
    try {
      problem = (await resp.json()) as Record<string, unknown>;
    } catch {
      problem = { title: `请求失败（${resp.status}）` };
    }
    throw new ApiError(resp.status, problem);
  }
  if (options.rawWithMeta) {
    return {
      blob: await resp.blob(),
      contentDisposition: resp.headers.get("Content-Disposition"),
    } as T;
  }
  if (options.raw) return (await resp.blob()) as T;
  if (resp.status === 204) return undefined as T;
  return (await resp.json()) as T;
}

export const api = {
  get: <T>(path: string) => request<T>("GET", path),
  /** Read-only POST (validation, previews): no idempotency key. */
  query: <T>(path: string, body: unknown) => request<T>("POST", path, body),
  post: <T>(path: string, body: unknown = {}) => request<T>("POST", path, body, { write: true }),
  put: <T>(path: string, body: unknown) => request<T>("PUT", path, body, { write: true }),
  patch: <T>(path: string, body: unknown) => request<T>("PATCH", path, body, { write: true }),
  del: <T>(path: string) => request<T>("DELETE", path, undefined, { write: true }),
  upload: <T>(path: string, form: FormData, write: boolean) =>
    request<T>("POST", path, undefined, { form, write }),
  blob: (path: string) => request<Blob>("GET", path, undefined, { raw: true }),
  blobWithMeta: (path: string) =>
    request<{ blob: Blob; contentDisposition: string | null }>("GET", path, undefined, {
      rawWithMeta: true,
    }),
};

/** Download a protected file (the token cannot go in a plain link). */
export async function download(
  path: string,
  filename: string,
  options: { preferServerFilename?: boolean } = {},
): Promise<void> {
  let blob: Blob;
  let effectiveFilename = filename;
  if (options.preferServerFilename) {
    const res = await api.blobWithMeta(path);
    blob = res.blob;
    effectiveFilename = resolveDownloadFilename(res.contentDisposition, filename);
  } else {
    blob = await api.blob(path);
  }
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = effectiveFilename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

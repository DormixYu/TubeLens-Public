export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json", ...(options.headers as Record<string, string> | undefined) };
  if (options.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
  let resp: Response;
  try {
    resp = await fetch(path, { ...options, headers });
  } catch (err) {
    throw new ApiError("无法连接本地服务，请确认 TubeLens 后端正在运行。", 0);
  }
  const text = await resp.text();
  let data: any = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }
  if (!resp.ok) {
    let detail = data?.detail;
    if (Array.isArray(detail)) {
      detail = detail.map((d: any) => d?.msg || JSON.stringify(d)).join("；");
    }
    throw new ApiError(detail || data?.message || `请求失败（${resp.status}）`, resp.status);
  }
  return data as T;
}

export const get = <T,>(path: string) => api<T>(path);
export const post = <T,>(path: string, body?: any) =>
  api<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
export const put = <T,>(path: string, body?: any) =>
  api<T>(path, { method: "PUT", body: JSON.stringify(body ?? {}) });
export const del = <T,>(path: string) => api<T>(path, { method: "DELETE" });
export const patch = <T,>(path: string, body?: any) =>
  api<T>(path, { method: "PATCH", body: JSON.stringify(body ?? {}) });

// The JSON API client: GET only, same-origin, parameters in the query string (arrays as comma-separated values).

export class ApiError extends Error {
  constructor(message, { status = 0, kind = 'request' } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.kind = kind;      // 'database' when the graph cannot be read (missing, rebuilt incompatibly), 'request' otherwise
  }
}

export function buildUrl(name, params = {}, base = '/api/') {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params || {})) {
    if (v === null || v === undefined || v === '') continue;
    if (Array.isArray(v)) {
      if (v.length) q.set(k, v.join(','));
    } else {
      q.set(k, typeof v === 'boolean' ? String(v) : String(v));
    }
  }
  const s = q.toString();
  return `${base}${encodeURIComponent(name)}${s ? `?${s}` : ''}`;
}

export function createApi(fetchFn = globalThis.fetch?.bind(globalThis), { base = '/api/' } = {}) {
  async function call(name, params = {}, { signal } = {}) {
    let res;
    try {
      res = await fetchFn(buildUrl(name, params, base), { method: 'GET', headers: { Accept: 'application/json' }, credentials: 'same-origin', cache: 'no-store', signal });
    } catch (e) {
      if (e && e.name === 'AbortError') throw e;
      throw new ApiError(`cannot reach the viewer server: ${e && e.message ? e.message : e}`, { kind: 'network' });
    }
    let body = null;
    try {
      body = await res.json();
    } catch {
      throw new ApiError(`the server answered ${res.status} without a JSON body`, { status: res.status });
    }
    if (!res.ok || (body && body.status === 'error')) {
      throw new ApiError((body && body.message) || `request failed (${res.status})`, { status: res.status, kind: (body && body.kind) || 'request' });
    }
    return body;
  }
  return { call };
}

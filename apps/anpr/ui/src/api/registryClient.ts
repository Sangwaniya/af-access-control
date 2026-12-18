import {
  LookupResult,
  RawRegistryResponseSchema,
  adaptRegistryResponse,
} from "./registrySchema";

export interface RegistryClientOptions {
  baseUrl: string;
  token?: string;
  timeoutMs?: number;
  cacheTtlMs?: number;
  cacheDenied?: boolean;
}

class CircuitBreaker {
  private failures = 0;
  private openUntil = 0;

  isOpen(): boolean {
    if (Date.now() < this.openUntil) return true;
    if (this.openUntil > 0) {
      this.openUntil = 0;
      this.failures = 0;
    }
    return false;
  }

  recordSuccess(): void {
    this.failures = 0;
    this.openUntil = 0;
  }

  recordFailure(): void {
    this.failures += 1;
    if (this.failures >= 3) {
      this.openUntil = Date.now() + 15_000;
    }
  }
}

export class RegistryClient {
  private readonly breaker = new CircuitBreaker();
  private readonly cache = new Map<string, { expiresAt: number; result: LookupResult }>();

  isBreakerOpen(): boolean {
    return this.breaker.isOpen();
  }

  clearCache(): void {
    this.cache.clear();
  }

  async lookupPlate(
    plate: string,
    opts: RegistryClientOptions,
    signal?: AbortSignal,
  ): Promise<LookupResult> {
    const clean = plate.trim().toUpperCase();
    const nowIso = new Date().toISOString();
    const ttlMs = opts.cacheTtlMs ?? 10_000;

    if (ttlMs > 0) {
      const hit = this.cache.get(clean);
      if (hit && hit.expiresAt > Date.now()) {
        return { ...hit.result, source: "cache" };
      }
    }

    if (this.breaker.isOpen()) {
      return {
        plate: clean,
        verdict: "ERROR",
        reasons: [{ code: "CIRCUIT_OPEN", text: "Registry unreachable (circuit breaker open). Check network or verify manually." }],
        documents: [],
        checkedAt: nowIso,
        source: "api",
      };
    }

    const reqId = `anpr-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    const timeoutMs = opts.timeoutMs ?? 3000;
    const url = `${opts.baseUrl.replace(/\/$/, "")}/${encodeURIComponent(clean)}`;

    for (let attempt = 0; attempt < 2; attempt++) {
      const ac = new AbortController();
      const timer = setTimeout(() => ac.abort(), timeoutMs);
      const onOuterAbort = () => ac.abort();
      signal?.addEventListener("abort", onOuterAbort);

      try {
        const headers: Record<string, string> = {
          Accept: "application/json",
          "X-Request-Id": reqId,
        };
        if (opts.token) {
          headers.Authorization = `Bearer ${opts.token}`;
        }
        const res = await fetch(url, { method: "GET", headers, signal: ac.signal });
        clearTimeout(timer);
        signal?.removeEventListener("abort", onOuterAbort);

        if (res.status === 404) {
          this.breaker.recordSuccess();
          return {
            plate: clean,
            verdict: "UNKNOWN",
            reasons: [{ code: "NOT_FOUND", text: "Vehicle not found in station registry" }],
            documents: [],
            checkedAt: nowIso,
            source: "api",
          };
        }
        if (res.status === 401 || res.status === 403) {
          return {
            plate: clean,
            verdict: "ERROR",
            reasons: [{ code: "AUTH_ERROR", text: "Registry authentication failed (401). Update token in Settings." }],
            documents: [],
            checkedAt: nowIso,
            source: "api",
          };
        }
        if (res.status === 429) {
          return {
            plate: clean,
            verdict: "ERROR",
            reasons: [{ code: "RATE_LIMIT", text: "Registry rate limit reached (429). Retry shortly." }],
            documents: [],
            checkedAt: nowIso,
            source: "api",
          };
        }
        if (!res.ok) {
          this.breaker.recordFailure();
          if (attempt === 0) continue;
          return {
            plate: clean,
            verdict: "ERROR",
            reasons: [{ code: `HTTP_${res.status}`, text: `Registry returned error ${res.status}. Verify pass manually.` }],
            documents: [],
            checkedAt: nowIso,
            source: "api",
          };
        }

        const json: unknown = await res.json();
        const parsed = RawRegistryResponseSchema.safeParse(json);
        if (!parsed.success) {
          return {
            plate: clean,
            verdict: "ERROR",
            reasons: [{ code: "SCHEMA_MISMATCH", text: "Unexpected response from registry API. Check schema/version." }],
            documents: [],
            checkedAt: nowIso,
            source: "api",
          };
        }
        this.breaker.recordSuccess();
        const adapted = adaptRegistryResponse(parsed.data, nowIso);
        if (ttlMs > 0 && (adapted.verdict !== "DENIED" || opts.cacheDenied)) {
          this.cache.set(clean, { expiresAt: Date.now() + ttlMs, result: adapted });
        }
        return adapted;
      } catch (err) {
        clearTimeout(timer);
        signal?.removeEventListener("abort", onOuterAbort);
        if (signal?.aborted) {
          throw err;
        }
        this.breaker.recordFailure();
        if (attempt === 1) {
          return {
            plate: clean,
            verdict: "ERROR",
            reasons: [{ code: "NETWORK_TIMEOUT", text: "Registry API timed out or is unreachable. Check connection." }],
            documents: [],
            checkedAt: nowIso,
            source: "api",
          };
        }
      }
    }

    return {
      plate: clean,
      verdict: "ERROR",
      reasons: [{ code: "UNKNOWN_ERROR", text: "Registry lookup failed." }],
      documents: [],
      checkedAt: nowIso,
      source: "api",
    };
  }
}

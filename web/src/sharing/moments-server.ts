// The two calls a player makes to the moments server (docs/contracts/play-moments.md), each
// reduced to what sharing should do next. Neither ever rejects.

/** A request with no answer after this long counts as failed. */
export const REQUEST_TIMEOUT_MS = 10_000;

/** The browser pieces used here, so tests can stand in for them. */
export interface NetworkDeps {
  fetch: (url: string, init: RequestInit) => Promise<Response>;
  setTimeout: (run: () => void, ms: number) => unknown;
  clearTimeout: (timer: unknown) => void;
}

/** What to do with a moment after the server answered (or did not). */
export type Outcome = 'done' | 'retry' | 'stop';

/** The server as sharing sees it. */
export interface MomentsServer {
  /** True when a server answers the health check. */
  isThere(): Promise<boolean>;
  post(momentJson: string, stop: AbortSignal): Promise<Outcome>;
}

/** The contract's answers: stored or known, rejected for good, full; anything else may pass. */
function outcomeOf(status: number): Outcome {
  if ([200, 201, 413, 422].includes(status)) {
    return 'done';
  }
  return status === 507 ? 'stop' : 'retry';
}

/** `ok` as plain text or JSON. A static host answering with its page does not count. */
function saysOk(body: string): boolean {
  return body.trim() === 'ok' || /"ok"\s*:\s*true/.test(body);
}

/** The server behind the same origin as the page. */
export function createMomentsServer(deps: NetworkDeps): MomentsServer {
  /** `fetch` that gives up after the timeout, or when `stop` aborts. */
  async function request(url: string, init: RequestInit, stop?: AbortSignal): Promise<Response> {
    const abort = new AbortController();
    const timer = deps.setTimeout(() => abort.abort(), REQUEST_TIMEOUT_MS);
    const onStop = () => abort.abort();
    stop?.addEventListener('abort', onStop);
    try {
      return await deps.fetch(url, { ...init, signal: abort.signal, credentials: 'omit' });
    } finally {
      deps.clearTimeout(timer);
      stop?.removeEventListener('abort', onStop);
    }
  }
  return {
    async isThere() {
      try {
        const response = await request('/api/health', {});
        return response.ok && saysOk(await response.text());
      } catch {
        return false;
      }
    },
    async post(momentJson, stop) {
      const headers = { 'Content-Type': 'application/json' };
      try {
        const init = { method: 'POST', body: momentJson, headers };
        return outcomeOf((await request('/api/moments', init, stop)).status);
      } catch {
        return 'retry';
      }
    },
  };
}

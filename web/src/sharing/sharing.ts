// Sharing crash moments with the project (docs/contracts/play-moments.md). Off until the player
// turns it on, and off in every tab as soon as it is turned off in one. Moments are posted one at
// a time in the background; trouble is retried with growing pauses and then dropped without a
// word, so play is never affected.
import { createMomentsServer, type MomentsServer, type NetworkDeps } from './moments-server.ts';

/** The localStorage key of the player's choice: `on`, or absent. */
export const SHARE_KEY = 'ninelives.share';
/** Pauses before each retry, in ms. One more failure after the last gives up for the visit. */
export const BACKOFF_MS = [5_000, 15_000, 45_000, 120_000];
/** Moments waiting to be sent; the oldest are dropped beyond this. */
const MAX_QUEUED = 50;

/** The browser pieces used here, so tests can stand in for them. */
export interface SharingDeps extends NetworkDeps {
  /** Null when the browser blocks storage. */
  storage: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'> | null;
}

/** The choice to share, and sending. */
export interface Sharing {
  /** Asks whether the server is there. A yes is kept for the visit; a no is asked again. */
  checkServer(): Promise<boolean>;
  /** The answer of the newest check that has finished. */
  serverFound(): boolean;
  isOn(): boolean;
  /** Remembers the choice. Turning it off stops everything waiting or being sent. */
  setOn(on: boolean): void;
  /** Queues one new moment's JSON, if sharing is on. */
  share(momentJson: string): void;
  /** Takes over the choice another tab made, when `key` is the choice (or all storage). */
  storageChanged(key: string | null): void;
}

/** The background queue of moments to post. */
interface Outbox {
  add(momentJson: string): void;
  /** Empties the queue and stops the request or pause in progress. */
  drop(): void;
  /** Lets it try again after it gave up. */
  revive(): void;
}

/** Resolves after `ms`, or at once when `stop` aborts. */
function pause(deps: NetworkDeps, ms: number, stop: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = deps.setTimeout(resolve, ms);
    stop.addEventListener('abort', () => {
      deps.clearTimeout(timer);
      resolve();
    });
  });
}

/** Posts the queue in order. False when the server is full or keeps failing. */
async function drain(
  deps: NetworkDeps,
  server: MomentsServer,
  queue: string[],
  stop: AbortSignal,
): Promise<boolean> {
  let failures = 0;
  while (!stop.aborted && queue.length > 0) {
    const json = queue[0] as string;
    const outcome = await server.post(json, stop);
    if (stop.aborted) {
      break;
    }
    if (outcome === 'done') {
      // The queue may have been trimmed while the request was out.
      if (queue[0] === json) {
        queue.shift();
      }
      failures = 0;
      continue;
    }
    const wait = BACKOFF_MS[failures];
    failures += 1;
    if (outcome === 'stop' || wait === undefined) {
      return false;
    }
    await pause(deps, wait, stop);
  }
  return true;
}

function createOutbox(
  deps: NetworkDeps,
  server: MomentsServer,
  checkServer: () => Promise<boolean>,
): Outbox {
  const queue: string[] = [];
  let gaveUp = false;
  /** The send loop now running; aborting it stops its request and its pause. */
  let sender: AbortController | null = null;

  async function send(stop: AbortSignal): Promise<void> {
    if (!(await checkServer())) {
      queue.length = 0;
    } else if (!(await drain(deps, server, queue, stop))) {
      gaveUp = true;
      queue.length = 0;
    }
  }
  function start(): void {
    if (sender) {
      return;
    }
    const mine = new AbortController();
    sender = mine;
    void send(mine.signal).finally(() => {
      if (sender === mine) {
        sender = null;
      }
    });
  }
  return {
    add(momentJson) {
      if (gaveUp) {
        return;
      }
      queue.push(momentJson);
      queue.splice(0, queue.length - MAX_QUEUED);
      start();
    },
    drop() {
      queue.length = 0;
      sender?.abort();
      sender = null;
    },
    revive() {
      gaveUp = false;
    },
  };
}

/** One health check at a time: callers share it, and only success is remembered. */
function createHealthCheck(server: MomentsServer): Pick<Sharing, 'checkServer' | 'serverFound'> {
  let found = false;
  let check: Promise<boolean> | null = null;
  return {
    checkServer() {
      check ??= server.isThere().then((there) => {
        found = there;
        if (!there) {
          check = null;
        }
        return there;
      });
      return check;
    },
    serverFound: () => found,
  };
}

/** The player's sharing choice and the queue it controls. */
export function createSharing(deps: SharingDeps): Sharing {
  const server = createMomentsServer(deps);
  const { checkServer, serverFound } = createHealthCheck(server);
  const outbox = createOutbox(deps, server, checkServer);
  let on = readChoice(deps.storage);
  const apply = (next: boolean) => {
    on = next;
    outbox.revive();
    if (!next) {
      outbox.drop();
    }
  };
  return {
    checkServer,
    serverFound,
    isOn: () => on,
    setOn(next) {
      writeChoice(deps.storage, next);
      apply(next);
    },
    share(momentJson) {
      if (on) {
        outbox.add(momentJson);
      }
    },
    storageChanged(key) {
      if (key === SHARE_KEY || key === null) {
        apply(readChoice(deps.storage));
      }
    },
  };
}

function readChoice(storage: SharingDeps['storage']): boolean {
  try {
    return storage?.getItem(SHARE_KEY) === 'on';
  } catch {
    return false;
  }
}

function writeChoice(storage: SharingDeps['storage'], on: boolean): void {
  try {
    if (on) {
      storage?.setItem(SHARE_KEY, 'on');
    } else {
      // Removing works when storage is full, so off always holds.
      storage?.removeItem(SHARE_KEY);
    }
  } catch {
    // storage may be blocked; the choice then lasts for this visit
  }
}

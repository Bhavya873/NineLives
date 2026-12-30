// The one IndexedDB database behind saved moments and the player's own policy. Every call
// settles with "it failed" instead of throwing, so blocked, full, damaged or missing storage
// never reaches the game.

/** The object stores, with the property that keys each one. */
const STORES = { moments: 'id', policy: 'key' } as const;
const DATABASE_NAME = 'ninelives.learning';
/** An open that neither succeeds nor fails is given up after this long. */
const OPEN_TIMEOUT_MS = 3000;

/** An object store of the database. */
export type StoreName = keyof typeof STORES;

/** Requests made on `store`; call `finish` with the result before the last one ends. */
export type StoreWork<T> = (store: IDBObjectStore, finish: (result: T) => void) => void;

/** The open database, or the lack of one. */
export interface Database {
  /** Runs `work` in one transaction. Undefined means nothing was read or written. */
  run<T>(name: StoreName, mode: IDBTransactionMode, work: StoreWork<T>): Promise<T | undefined>;
}

/** `factory` is `indexedDB`, or undefined where the browser has none or blocks it. */
export function createDatabase(
  factory: IDBFactory | undefined,
  openTimeoutMs = OPEN_TIMEOUT_MS,
): Database {
  let opened: Promise<IDBDatabase> | null = null;
  const forget = () => {
    opened = null;
  };
  const open = () => {
    opened ??= openDatabase(factory, openTimeoutMs, forget);
    return opened;
  };
  return {
    async run(name, mode, work) {
      try {
        return await transact(await open(), name, mode, work);
      } catch {
        forget();
        return undefined;
      }
    },
  };
}

function openDatabase(
  factory: IDBFactory | undefined,
  timeoutMs: number,
  onClosed: () => void,
): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    if (!factory) {
      reject(new Error('IndexedDB is not available'));
      return;
    }
    const request = factory.open(DATABASE_NAME, 1);
    let givenUp = false;
    const giveUp = () => {
      givenUp = true;
      clearTimeout(timer);
      reject(new Error('IndexedDB did not open'));
    };
    const timer = setTimeout(giveUp, timeoutMs);
    request.onupgradeneeded = () => {
      for (const [name, keyPath] of Object.entries(STORES)) {
        request.result.createObjectStore(name, { keyPath });
      }
    };
    request.onblocked = giveUp;
    request.onerror = (event) => {
      event.preventDefault();
      giveUp();
    };
    request.onsuccess = () => {
      const database = request.result;
      clearTimeout(timer);
      if (givenUp) {
        database.close();
        return;
      }
      // Another tab wants a newer version: let go, and reopen on the next call.
      database.onversionchange = () => {
        database.close();
        onClosed();
      };
      resolve(database);
    };
  });
}

function transact<T>(
  database: IDBDatabase,
  name: StoreName,
  mode: IDBTransactionMode,
  work: StoreWork<T>,
): Promise<T | undefined> {
  return new Promise((resolve) => {
    const transaction = database.transaction(name, mode);
    let result: T | undefined;
    transaction.oncomplete = () => resolve(result);
    transaction.onabort = () => resolve(undefined);
    work(transaction.objectStore(name), (value) => {
      result = value;
    });
  });
}

// A small in-memory stand-in for IndexedDB, covering the calls the game makes. Writes are kept
// only when a transaction completes, transactions on a store run in turn, and `failure` makes
// it blocked, full or silent.
/* global queueMicrotask, structuredClone */

export function fakeIndexedDB() {
  const stores = new Map();
  const fake = {
    /** null, 'blocked', 'error', 'hang', 'throw' (on open) or 'full' (on write). */
    failure: null,
    /** The rows of one store, for looking at or damaging directly. */
    rows: (name) => stores.get(name)?.rows,
    open() {
      if (fake.failure === 'throw') {
        throw new Error('SecurityError');
      }
      const request = {};
      queueMicrotask(() => {
        if (fake.failure === 'blocked') {
          request.onblocked();
        } else if (fake.failure === 'error') {
          request.onerror({ preventDefault() {} });
        } else if (fake.failure !== 'hang') {
          const isNew = stores.size === 0;
          request.result = database(stores, fake);
          if (isNew) {
            request.onupgradeneeded();
          }
          request.onsuccess();
        }
      });
      return request;
    },
  };
  return fake;
}

function database(stores, fake) {
  return {
    createObjectStore: (name, { keyPath }) => stores.set(name, { keyPath, rows: new Map() }),
    transaction: (name) => transaction(stores.get(name), fake),
    close() {},
  };
}

/** Requests run one by one; the transaction commits once none is left. */
function transaction(store, fake) {
  if (!store) {
    throw new Error('NotFoundError');
  }
  let rows;
  const pending = [];
  let aborted = false;
  const request = (run) => {
    const made = {};
    pending.push(() => {
      made.result = run();
      made.onsuccess?.();
    });
    return made;
  };
  const write = (change) =>
    request(() => {
      aborted ||= fake.failure === 'full';
      change();
    });
  const made = {
    objectStore: () => ({
      getAll: () => request(() => structuredClone([...rows.values()])),
      get: (key) => request(() => structuredClone(rows.get(key))),
      put: (row) => write(() => rows.set(row[store.keyPath], structuredClone(row))),
      delete: (key) => write(() => rows.delete(key)),
      clear: () => write(() => rows.clear()),
    }),
  };
  const step = () => {
    if (aborted) {
      made.onabort();
      done();
    } else if (pending.length > 0) {
      pending.shift()();
      queueMicrotask(step);
    } else {
      store.rows = rows;
      made.oncomplete();
      done();
    }
  };
  let done;
  const before = store.busy ?? Promise.resolve();
  store.busy = new Promise((resolve) => (done = resolve));
  void before.then(() => {
    rows = new Map(store.rows);
    step();
  });
  return made;
}

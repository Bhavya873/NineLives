// The player's saved crash moments (docs/contracts/play-moments.md), kept in this browser.
// A moment is an id and an opaque JSON string: nothing here reads inside it.
import type { Database } from './indexed-db.ts';

/** How many moments are kept; the oldest go first. */
export const MAX_SAVED_MOMENTS = 50;

/** One crash moment as the wasm build wrote it. */
export interface Moment {
  id: string;
  json: string;
}

/** A stored row: `order` grows with each new moment. */
interface MomentRecord extends Moment {
  order: number;
}

/** `known`: already saved under this id. `unsaved`: the browser would not store it. */
export type AddResult = 'added' | 'known' | 'unsaved';

/** Saved moments. No method ever rejects. */
export interface MomentStore {
  add(moment: Moment): Promise<AddResult>;
  /** Oldest first, or null when storage cannot be read. */
  list(): Promise<Moment[] | null>;
  /** Deletes every moment; false when they could not be deleted. */
  clear(): Promise<boolean>;
}

/** The store over `database`. */
export function createMomentStore(database: Database): MomentStore {
  return {
    async add({ id, json }) {
      const result = await database.run<AddResult>('moments', 'readwrite', (store, finish) => {
        const all = store.getAll();
        all.onsuccess = () => {
          const saved = oldestFirst(all.result);
          if (saved.some((record) => record.id === id)) {
            finish('known');
            return;
          }
          const order = (saved.at(-1)?.order ?? 0) + 1;
          store.put({ id, json, order });
          const excess = Math.max(0, saved.length + 1 - MAX_SAVED_MOMENTS);
          for (const oldest of saved.slice(0, excess)) {
            store.delete(oldest.id);
          }
          finish('added');
        };
      });
      return result ?? 'unsaved';
    },
    async list() {
      const records = await database.run<unknown[]>('moments', 'readonly', (store, finish) => {
        const all = store.getAll();
        all.onsuccess = () => finish(all.result);
      });
      return records ? oldestFirst(records).map(({ id, json }) => ({ id, json })) : null;
    },
    async clear() {
      const cleared = await database.run<true>('moments', 'readwrite', (store, finish) => {
        store.clear();
        finish(true);
      });
      return cleared ?? false;
    },
  };
}

/** The undamaged rows, in the order they were saved. */
function oldestFirst(rows: unknown[]): MomentRecord[] {
  return rows.filter(isMomentRecord).sort((a, b) => a.order - b.order);
}

function isMomentRecord(row: unknown): row is MomentRecord {
  const record = row as Partial<MomentRecord> | null;
  return (
    typeof record?.id === 'string' &&
    typeof record.json === 'string' &&
    Number.isFinite(record.order)
  );
}

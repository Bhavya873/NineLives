// The player's own copy of the policy, kept with the hash of the shipped policy it grew from.
// A new shipped policy makes the copy stale, so it is dropped rather than flown.
import type { Database } from './indexed-db.ts';

/** There is one copy, under this key. */
const KEY = 'player';

interface PolicyRecord {
  key: typeof KEY;
  shippedHash: string;
  policyJson: string;
}

/** The saved copy. No method ever rejects. */
export interface LearnedPolicyStore {
  /** The saved policy text, or null if there is none for this shipped policy. */
  load(shippedHash: string): Promise<string | null>;
  save(shippedHash: string, policyJson: string): Promise<boolean>;
  /** Deletes the copy; false when it could not be deleted. */
  reset(): Promise<boolean>;
}

/** The store over `database`. */
export function createLearnedPolicyStore(database: Database): LearnedPolicyStore {
  return {
    async load(shippedHash) {
      const json = await database.run<string | null>('policy', 'readwrite', (store, finish) => {
        const request = store.get(KEY);
        request.onsuccess = () => {
          const record = request.result as Partial<PolicyRecord> | undefined;
          if (record?.shippedHash === shippedHash && typeof record.policyJson === 'string') {
            finish(record.policyJson);
            return;
          }
          store.delete(KEY);
          finish(null);
        };
      });
      return json ?? null;
    },
    async save(shippedHash, policyJson) {
      const saved = await database.run<true>('policy', 'readwrite', (store, finish) => {
        const record: PolicyRecord = { key: KEY, shippedHash, policyJson };
        store.put(record);
        finish(true);
      });
      return saved ?? false;
    },
    async reset() {
      const deleted = await database.run<true>('policy', 'readwrite', (store, finish) => {
        store.delete(KEY);
        finish(true);
      });
      return deleted ?? false;
    },
  };
}

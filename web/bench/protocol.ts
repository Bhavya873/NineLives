// The messages between the bench page (main.ts) and its worker (worker.ts). The worker
// answers one request at a time.
import type { Speed, TimedRun } from './stepping.ts';

export type Request =
  | { type: 'load' }
  | { type: 'memory'; count: number }
  | { type: 'speed'; count: number; run: TimedRun }
  | { type: 'spin' }
  | { type: 'drive'; durationMs: number };

export type Answer<T extends Request['type']> = {
  load: null;
  /** Wasm heap bytes once `count` cars are loaded. */
  memory: number;
  speed: Speed;
  spin: number;
  /** Physics steps per wall-clock second that `drive` managed. */
  drive: number;
}[T];

/** One car's poses after a step, sent while driving. */
export interface PoseMessage {
  type: 'pose';
  chassis: Float32Array;
  wheels: Float32Array;
}

export type FromWorker =
  PoseMessage | { type: 'answer'; value: unknown } | { type: 'error'; message: string };

// The frame test: draws the worker's car with the game's own scene and camera while the
// worker steps it, and times each frame.
import { followCar, snapCamera } from '../src/render/chase-camera.ts';
import { newBlendedPose } from '../src/render/pose-blend.ts';
import { createGameScene, type PhysicsFrames, placeCar } from '../src/render/scene.ts';
import { summarizeTimes, type TimeSummary } from '../src/shared/frame-times.ts';
import type { PoseMessage } from './protocol.ts';

const WHEEL_COUNT = 4;
/** Frames thrown away while shaders compile. */
const WARM_UP_FRAMES = 30;

export interface FrameResult {
  frames: number;
  frames_per_s: number;
  /** Placing the car and camera and drawing, waiting for the GPU to finish. */
  work_ms: TimeSummary;
  /** Time between animation frames. */
  interval_ms: TimeSummary;
}

export interface FrameTest {
  /** Times `frames` animation frames, after the warm-up, once a pose has arrived. */
  measure(frames: number): Promise<FrameResult>;
  /** Draws this pose from the next frame on. */
  show(message: PoseMessage): void;
}

/** The scene, made once, and the newest poses to draw in it. */
export function createFrameTest(container: HTMLElement): FrameTest {
  const view = createGameScene(container, WHEEL_COUNT);
  let poses: PoseMessage | null = null;

  const measure = (frames: number): Promise<FrameResult> => {
    const gl = view.renderer.getContext();
    const pixel = new Uint8Array(4);
    const carPose = newBlendedPose();
    const work: number[] = [];
    const interval: number[] = [];
    let drawn = 0;
    let lastMs = 0;
    return new Promise((resolve, reject) => {
      const frame = (timeMs: number): void => {
        try {
          const startMs = performance.now();
          if (poses) {
            const physics: PhysicsFrames = {
              previousChassis: poses.chassis,
              latestChassis: poses.chassis,
              previousWheels: poses.wheels,
              latestWheels: poses.wheels,
            };
            placeCar(view, physics, 1, carPose);
            if (drawn === 0) {
              snapCamera(view.camera, carPose);
            } else {
              followCar(view.camera, carPose, (timeMs - lastMs) / 1000, false);
            }
            view.renderer.render(view.scene, view.camera);
            // Reading a pixel back makes the CPU wait until the GPU has drawn the frame.
            gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
            if (drawn >= WARM_UP_FRAMES) {
              work.push(performance.now() - startMs);
              interval.push(timeMs - lastMs);
            }
            drawn += 1;
          }
          lastMs = timeMs;
          if (work.length < frames) {
            requestAnimationFrame(frame);
            return;
          }
          const times = summarizeTimes(interval);
          resolve({
            frames,
            frames_per_s: Math.round(10_000 / times.mean) / 10,
            work_ms: summarizeTimes(work),
            interval_ms: times,
          });
        } catch (error) {
          reject(error);
        }
      };
      requestAnimationFrame(frame);
    });
  };

  return {
    measure,
    show(message: PoseMessage): void {
      poses = message;
    },
  };
}

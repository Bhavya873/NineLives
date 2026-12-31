// Quantities of a recorded run at a step (1 is the first), for the plots and the car.
import { STEPS_PER_S } from './clock.ts';
import { START_WIDTHS, WIDTHS, type Run } from './data.ts';

type StartName = keyof typeof START_WIDTHS;
type Name = keyof typeof WIDTHS | StartName;

/** The values of `name` at `step`; null past the end of what was recorded. */
export function valuesAt(run: Run, name: Name, step: number): number[] | null {
  const width =
    name in WIDTHS ? WIDTHS[name as keyof typeof WIDTHS] : START_WIDTHS[name as StartName];
  const values = run[name].slice((step - 1) * width, step * width);
  return values.length === width ? values : null;
}

const length = (values: number[]): number => Math.hypot(...values);

/** The angle between the car's up axis and the world's, in degrees. */
export function tiltDeg(run: Run, step: number): number | null {
  const q = valuesAt(run, 'rotation_xyzw', step);
  if (!q) return null;
  const [x = 0, , z = 0] = q;
  // The y component of the car's +Y axis turned into the world.
  const up = 1 - 2 * (x * x + z * z);
  return (Math.acos(Math.min(1, Math.max(-1, up))) * 180) / Math.PI;
}

export interface Series {
  name: string;
  unit: string;
  digits: number;
  at: (run: Run, step: number) => number | null;
}

const reduced =
  (name: Name, reduce: (values: number[]) => number) =>
  (run: Run, step: number): number | null => {
    const values = valuesAt(run, name, step);
    return values && reduce(values);
  };

export const SERIES: readonly Series[] = [
  { name: 'Tilt', unit: '°', digits: 0, at: tiltDeg },
  { name: 'Spin', unit: 'rad/s', digits: 1, at: reduced('angular_velocity_rad_s', length) },
  { name: 'Height', unit: 'm', digits: 2, at: reduced('position_m', ([, y = 0]) => y) },
  {
    name: 'Thrust',
    unit: 'kN',
    digits: 1,
    at: reduced('thrust_n', (thrust) => thrust.reduce((sum, n) => sum + n, 0) / 1000),
  },
  { name: 'Air left', unit: 'kg', digits: 0, at: reduced('air_kg', ([kg = 0]) => kg) },
  { name: 'Accel', unit: 'm/s²', digits: 0, at: reduced('accelerometer_m_s2', length) },
];

/** Each wheel's turn angle at every step, in radians. Only its spin rate is recorded, so
 * the angle is that rate added up, for drawing. */
export function wheelAngles(run: Run): number[][] {
  const angles = [0, 0, 0, 0];
  return Array.from({ length: run.steps }, (_, i) => {
    for (let wheel = 0; wheel < 4; wheel += 1) {
      angles[wheel] = angles[wheel]! + run.spin_rad_s[i * 4 + wheel]! / STEPS_PER_S;
    }
    return [...angles];
  });
}

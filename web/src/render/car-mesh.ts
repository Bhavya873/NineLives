// The car's materials (SPEC §11.4), one for each role a part of the model has
// (car-model.ts). The game's car is lacquered and glossy; the views with many cars, and
// phones, draw the same colours with materials that are cheap and faceted.
import { type Material, MeshPhysicalMaterial, MeshStandardMaterial } from 'three';

const PAINT_COLOUR = 0xd8441c;
const GLASS_COLOUR = 0x14191d;

/** `full` is the game's car on a computer; `light` is for crowds and phones. */
export type CarDetail = 'full' | 'light';

/** What a part of the car is made of. The model's meshes are named by these. */
export type CarRole = 'paint' | 'glass' | 'trim' | 'headlight' | 'taillight' | 'tyre' | 'rim';

/** Lacquered paint and glossy glass. Smooth shading, so they need the model's normals. */
export const glossyPaint = new MeshPhysicalMaterial({
  color: PAINT_COLOUR,
  roughness: 0.42,
  clearcoat: 1,
});
export const glossyGlass = new MeshPhysicalMaterial({
  color: GLASS_COLOUR,
  roughness: 0.08,
  clearcoat: 1,
});

const plainPaint = new MeshStandardMaterial({
  color: PAINT_COLOUR,
  flatShading: true,
  roughness: 0.4,
  metalness: 0.15,
});
const plainGlass = new MeshStandardMaterial({
  color: GLASS_COLOUR,
  flatShading: true,
  roughness: 0.55,
  metalness: 0.2,
});

const shared = {
  trim: new MeshStandardMaterial({ color: 0x23262b, flatShading: true, roughness: 0.75 }),
  headlight: new MeshStandardMaterial({
    color: 0xffffff,
    emissive: 0xfff2d0,
    emissiveIntensity: 0.5,
    flatShading: true,
  }),
  taillight: new MeshStandardMaterial({
    color: 0xff3020,
    emissive: 0xff1a10,
    emissiveIntensity: 0.4,
    flatShading: true,
  }),
  tyre: new MeshStandardMaterial({ color: 0x1b1b1b, flatShading: true, roughness: 0.9 }),
  rim: new MeshStandardMaterial({ color: 0x8a9099, flatShading: true, metalness: 0.7 }),
};

const MATERIALS: Record<CarDetail, Record<CarRole, Material>> = {
  full: { paint: glossyPaint, glass: glossyGlass, ...shared },
  light: { paint: plainPaint, glass: plainGlass, ...shared },
};

/** The material of each role, shared by every car of one detail. */
export function carMaterials(detail: CarDetail): Record<CarRole, Material> {
  return MATERIALS[detail];
}

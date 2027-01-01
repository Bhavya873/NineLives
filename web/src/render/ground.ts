// The concrete under every arena and course floor (SPEC §11.4): one tile drawn in code from a
// fixed seed, shared by every ground surface. Three.js objects only.
import {
  type BufferGeometry,
  CanvasTexture,
  type Material,
  MeshStandardMaterial,
  RepeatWrapping,
  SRGBColorSpace,
} from 'three';

/** Side of the square of ground one tile covers. */
export const GROUND_TILE_M = 20;
const TILE_PX = 2048;
/** Dark joints this far apart: what speed and position are read from. */
const JOINT_SPACING_M = 5;
const JOINT_WIDTH_PX = 6;
const JOINT_COLOUR = '#55585b';
const CONCRETE_COLOUR = '#86888a';
const BLOTCH_COUNT = 240;
const BLOTCH_OPACITY = 0.045;
const BLOTCH_MIN_RADIUS_PX = 50;
const BLOTCH_MAX_RADIUS_PX = 260;
/** How far the grain takes one pixel from its colour, in 8-bit levels either way. */
const GRAIN_LEVELS = 9;
const SEED = 20_261_231;

let material: MeshStandardMaterial | null = null;

/**
 * The one ground material, drawn the first time it is asked for (Node tests import the
 * renderer without a page). Every course shares it, so never dispose it with one (see
 * `isGroundMaterial`). Give its surfaces texture coordinates with `mapByMetres`.
 */
export function groundMaterial(): MeshStandardMaterial {
  if (!material) {
    material = new MeshStandardMaterial({ map: buildConcreteTexture(), roughness: 0.9 });
  }
  return material;
}

/** Whether `candidate` is the shared ground material. */
export function isGroundMaterial(candidate: Material): boolean {
  return candidate === material;
}

/**
 * Sets each face's texture coordinates from where its vertices are in metres, so the tile is
 * the same size on every surface. `originM` is where the geometry's centre stands, so joints
 * line up across neighbouring boxes.
 */
export function mapByMetres(geometry: BufferGeometry, originM = { x: 0, y: 0, z: 0 }): void {
  const positions = geometry.getAttribute('position');
  const normals = geometry.getAttribute('normal');
  const uvs = geometry.getAttribute('uv');
  for (let vertex = 0; vertex < positions.count; vertex += 1) {
    const x = positions.getX(vertex) + originM.x;
    const y = positions.getY(vertex) + originM.y;
    const z = positions.getZ(vertex) + originM.z;
    const facesX = Math.abs(normals.getX(vertex)) > 0.5;
    const facesY = Math.abs(normals.getY(vertex)) > 0.5;
    const u = facesX ? z : x;
    const v = facesY ? z : y;
    uvs.setXY(vertex, u / GROUND_TILE_M, v / GROUND_TILE_M);
  }
  uvs.needsUpdate = true;
}

function buildConcreteTexture(): CanvasTexture {
  const canvas = document.createElement('canvas');
  canvas.width = TILE_PX;
  canvas.height = TILE_PX;
  const context = canvas.getContext('2d');
  if (!context) {
    throw new Error('No 2D canvas to draw the ground on');
  }
  const random = seededRandom(SEED);
  context.fillStyle = CONCRETE_COLOUR;
  context.fillRect(0, 0, TILE_PX, TILE_PX);
  drawBlotches(context, random);
  addGrain(context, random);
  drawJoints(context);

  const texture = new CanvasTexture(canvas);
  texture.colorSpace = SRGBColorSpace;
  texture.wrapS = RepeatWrapping;
  texture.wrapT = RepeatWrapping;
  // Strong anisotropy keeps the far joints from shimmering.
  texture.anisotropy = 16;
  return texture;
}

/** Soft darker and lighter patches. One that crosses an edge is drawn again on the far side,
 * so the tile repeats without a seam. */
function drawBlotches(context: CanvasRenderingContext2D, random: () => number): void {
  for (let blotch = 0; blotch < BLOTCH_COUNT; blotch += 1) {
    const x = random() * TILE_PX;
    const y = random() * TILE_PX;
    const radius = BLOTCH_MIN_RADIUS_PX + random() * (BLOTCH_MAX_RADIUS_PX - BLOTCH_MIN_RADIUS_PX);
    const shade = random() < 0.5 ? '0 0 0' : '255 255 255';
    for (const shiftX of [-TILE_PX, 0, TILE_PX]) {
      for (const shiftY of [-TILE_PX, 0, TILE_PX]) {
        drawBlotch(context, x + shiftX, y + shiftY, radius, shade);
      }
    }
  }
}

function drawBlotch(
  context: CanvasRenderingContext2D,
  x: number,
  y: number,
  radius: number,
  shade: string,
): void {
  const offTile = x + radius < 0 || x - radius > TILE_PX || y + radius < 0 || y - radius > TILE_PX;
  if (offTile) {
    return;
  }
  const fade = context.createRadialGradient(x, y, 0, x, y, radius);
  fade.addColorStop(0, `rgb(${shade} / ${BLOTCH_OPACITY})`);
  fade.addColorStop(1, `rgb(${shade} / 0)`);
  context.fillStyle = fade;
  context.fillRect(x - radius, y - radius, 2 * radius, 2 * radius);
}

/** Fine grain: every pixel a little lighter or darker. */
function addGrain(context: CanvasRenderingContext2D, random: () => number): void {
  const image = context.getImageData(0, 0, TILE_PX, TILE_PX);
  const { data } = image;
  for (let pixel = 0; pixel < data.length; pixel += 4) {
    const shift = Math.round((random() * 2 - 1) * GRAIN_LEVELS);
    // The array clamps to 0..255 by itself; alpha stays as it is.
    data[pixel] = (data[pixel] ?? 0) + shift;
    data[pixel + 1] = (data[pixel + 1] ?? 0) + shift;
    data[pixel + 2] = (data[pixel + 2] ?? 0) + shift;
  }
  context.putImageData(image, 0, 0);
}

function drawJoints(context: CanvasRenderingContext2D): void {
  const spacingPx = (JOINT_SPACING_M / GROUND_TILE_M) * TILE_PX;
  context.fillStyle = JOINT_COLOUR;
  for (let at = 0; at < TILE_PX; at += spacingPx) {
    context.fillRect(at, 0, JOINT_WIDTH_PX, TILE_PX);
    context.fillRect(0, at, TILE_PX, JOINT_WIDTH_PX);
  }
}

/** The same numbers in [0, 1) on every visit (mulberry32). */
function seededRandom(seed: number): () => number {
  let state = seed;
  return () => {
    state = (state + 0x6d2b79f5) | 0;
    let mixed = Math.imul(state ^ (state >>> 15), 1 | state);
    mixed = (mixed + Math.imul(mixed ^ (mixed >>> 7), 61 | mixed)) ^ mixed;
    return ((mixed ^ (mixed >>> 14)) >>> 0) / 4_294_967_296;
  };
}

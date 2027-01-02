// The 3D scene: an outdoor test track in daylight (SPEC §11.4): a sky dome, sun with soft
// shadows and soft light from the sky, concrete ground, plus the car. Three.js objects only;
// no input or physics.
import {
  Color,
  DirectionalLight,
  Fog,
  Group,
  HemisphereLight,
  Mesh,
  NeutralToneMapping,
  PCFShadowMap,
  PerspectiveCamera,
  PlaneGeometry,
  PMREMGenerator,
  Scene,
  type Texture,
  WebGLRenderer,
} from 'three';

import {
  BACKDROP_HORIZON,
  BACKDROP_RADIUS_M,
  buildBackdropDome,
  skyFillColour,
} from './backdrop.ts';
import { type CarParts, disposeSimpleCar, simpleCar } from './car-model.ts';
import { gameCarDetail, gameCarSize, loadCar } from './car-source.ts';
import { groundMaterial, mapByMetres } from './ground.ts';
import { blendPose, type BlendedPose, newBlendedPose } from './pose-blend.ts';

const GROUND_SIZE_M = 4000;
/** The floor starts fading into the sky here and is pure horizon colour by the end. */
const FOG_START_M = 120;
const FOG_END_M = 900;
/** Warm white daylight. */
const SUN_COLOUR = 0xfff6ea;
const SUN_INTENSITY = 2.7;
/** The shadow map's side in pixels, and how far from the car it reaches. */
const SHADOW_MAP_PX = 4096;
const SHADOW_REACH_M = 45;
/** Moves shadow lookups off the surface, so lit faces do not stripe themselves. */
const SHADOW_NORMAL_BIAS_M = 0.03;
const SHADOW_SOFTNESS = 4;

/** The arena every view draws into (see `createArena`). */
interface Arena {
  renderer: WebGLRenderer;
  scene: Scene;
  camera: PerspectiveCamera;
  sun: DirectionalLight;
  /** The sky dome; the game moves it with the car. */
  backdrop: Mesh;
  /** The endless floor; hidden on a course, which brings its own floor. */
  ground: Mesh;
}

interface ArenaOptions {
  /** The viewer draws many see-through cars, so it asks for a lower one. */
  maxPixelRatio?: number;
  /** `flat` swaps the sky's environment map for a plain light from above, which is much
   * cheaper to draw. */
  skyLight?: 'environment' | 'flat';
  /** Smooths jagged edges; expensive without a GPU. */
  antialias?: boolean;
}

/** The game's view: the arena plus the one car. */
export interface GameScene extends Arena {
  carBody: Group;
  wheels: Group[];
  /** Resolves once the car model is shown, or with null if it did not load. */
  carModel: Promise<CarParts | null>;
}

/** The last two physics states, so each frame can blend between them (SPEC §11.2). */
export interface PhysicsFrames {
  previousChassis: Float32Array;
  latestChassis: Float32Array;
  previousWheels: Float32Array;
  latestWheels: Float32Array;
}

/** Where the sun sits relative to the car, so its shadow box always covers the car. */
const SUN_OFFSET_M = { x: 30, y: 60, z: 20 };

/** Reused for each wheel so placing the car allocates nothing per frame. */
const wheelPose = newBlendedPose();

/**
 * Moves the car, wheels and sun to the pose `blend` of the way between the previous
 * and latest physics tick. Writes the car's blended pose into `carPose` for the camera.
 */
export function placeCar(
  view: GameScene,
  frames: PhysicsFrames,
  blend: number,
  carPose: BlendedPose,
): void {
  blendPose(frames.previousChassis, frames.latestChassis, 0, blend, carPose);
  view.carBody.position.copy(carPose.position);
  view.carBody.quaternion.copy(carPose.rotation);

  view.wheels.forEach((wheel, index) => {
    blendPose(frames.previousWheels, frames.latestWheels, index, blend, wheelPose);
    wheel.position.copy(wheelPose.position);
    wheel.quaternion.copy(wheelPose.rotation);
  });

  view.sun.position.copy(carPose.position).add(SUN_OFFSET_M);
  view.sun.target.position.copy(carPose.position);
  view.backdrop.position.copy(carPose.position);
}

/** Shows or hides the car and its wheels, e.g. hidden while the wreck explodes. */
export function setCarVisible(view: GameScene, visible: boolean): void {
  view.carBody.visible = visible;
  for (const wheel of view.wheels) {
    wheel.visible = visible;
  }
}

/** Builds the scene and attaches its canvas to `container`. The car shows as its collision
 * shape until its model has loaded behind it. */
export function createGameScene(container: HTMLElement): GameScene {
  const arena = createArena(container);
  const detail = gameCarDetail();
  const size = gameCarSize();
  const simple = simpleCar(size, detail);
  // The body and each wheel hold what is drawn one level down, so that the model can take
  // the simple shape's place while poses, visibility and the flames stay on the holder.
  const shell = new Group().add(simple.body);
  const carBody = new Group().add(shell);
  const wheels = simple.wheels.map((wheel) => new Group().add(wheel));
  arena.scene.add(carBody, ...wheels);

  const carModel = loadCar(detail, size).then((model) => {
    if (model) {
      shell.clear().add(model.body);
      // A fitted model has a wheel for each of `size`'s, as the simple shape does.
      wheels.forEach((wheel, index) => wheel.clear().add(model.wheels[index]!));
      disposeSimpleCar(simple);
    }
    return model;
  });
  return { ...arena, carBody, wheels, carModel };
}

/** The test track without any car (SPEC §11.4): renderer, concrete floor fading into the
 * sky dome, sun and sky light, and a camera kept matched to the window. The game,
 * the training viewer and the crowd view all build on it. */
export function createArena(
  container: HTMLElement,
  { maxPixelRatio = 2, skyLight = 'environment', antialias = true }: ArenaOptions = {},
): Arena {
  const renderer = new WebGLRenderer({ antialias });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, maxPixelRatio));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = PCFShadowMap;
  // Keeps colours as chosen and only rolls off the brightest, so the sunlit car does not clip.
  renderer.toneMapping = NeutralToneMapping;
  container.appendChild(renderer.domElement);

  const scene = new Scene();
  scene.background = new Color(BACKDROP_HORIZON);
  // The floor fades into the dome's horizon colour, so ground and sky meet without a step.
  scene.fog = new Fog(new Color(BACKDROP_HORIZON), FOG_START_M, FOG_END_M);
  const backdrop = buildBackdropDome();
  if (skyLight === 'environment') {
    // Before the dome joins the scene: a three.js object has one parent at a time.
    scene.environment = buildSkyEnvironment(renderer, backdrop);
  } else {
    // π makes a matte surface facing up as bright as the environment map would.
    scene.add(new HemisphereLight(skyFillColour(), BACKDROP_HORIZON, Math.PI));
  }
  scene.add(backdrop);

  const camera = new PerspectiveCamera(60, 1, 0.1, BACKDROP_RADIUS_M + 100);
  const sun = buildSun();
  scene.add(sun, sun.target);
  const ground = buildGround();
  scene.add(ground);

  const arena = { renderer, scene, camera, sun, backdrop, ground };
  resizeToWindow(arena);
  window.addEventListener('resize', () => resizeToWindow(arena));
  return arena;
}

/** Redraws at `ratio` device pixels per CSS pixel (the viewer steps this down on a slow GPU). */
export function setArenaPixelRatio({ renderer }: Arena, ratio: number): void {
  renderer.setPixelRatio(ratio);
  renderer.setSize(window.innerWidth, window.innerHeight);
}

/** Keeps the canvas and camera matched to the window size. */
function resizeToWindow({ renderer, camera }: Arena): void {
  renderer.setSize(window.innerWidth, window.innerHeight);
  camera.aspect = window.innerWidth / window.innerHeight;
  camera.updateProjectionMatrix();
}

/** The soft light the whole sky gives, as an environment map rendered from `dome` alone. */
function buildSkyEnvironment(renderer: WebGLRenderer, dome: Mesh): Texture {
  const generator = new PMREMGenerator(renderer);
  const sky = new Scene();
  sky.add(dome);
  // The default far plane (100 m) would clip the whole dome away.
  const { texture } = generator.fromScene(sky, 0, 0.1, BACKDROP_RADIUS_M + 100);
  generator.dispose();
  return texture;
}

/** The sun: one directional light that casts soft shadows near the car. */
function buildSun(): DirectionalLight {
  const sun = new DirectionalLight(SUN_COLOUR, SUN_INTENSITY);
  sun.castShadow = true;
  sun.shadow.mapSize.set(SHADOW_MAP_PX, SHADOW_MAP_PX);
  sun.shadow.camera.left = -SHADOW_REACH_M;
  sun.shadow.camera.right = SHADOW_REACH_M;
  sun.shadow.camera.top = SHADOW_REACH_M;
  sun.shadow.camera.bottom = -SHADOW_REACH_M;
  sun.shadow.camera.far = 200;
  sun.shadow.normalBias = SHADOW_NORMAL_BIAS_M;
  sun.shadow.radius = SHADOW_SOFTNESS;
  return sun;
}

/** Flat ground at y = 0. */
function buildGround(): Mesh {
  const geometry = new PlaneGeometry(GROUND_SIZE_M, GROUND_SIZE_M);
  mapByMetres(geometry);
  const ground = new Mesh(geometry, groundMaterial());
  ground.rotation.x = -Math.PI / 2;
  ground.receiveShadow = true;
  return ground;
}

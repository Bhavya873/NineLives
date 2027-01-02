// Leaves one part of a built page's picture out, to see what that part costs. three.js tells
// `__THREE_DEVTOOLS__` of every renderer it makes, so the pages need nothing of their own.
/* global window, document, EventTarget -- the page callbacks run in the browser */

/** The parts the game can leave out; `nothing` draws all, as the measure to compare with. */
export const GAME_PARTS = ['nothing', 'car', 'rest_of_scene', 'shadows', 'hud'];
/** The viewer casts no shadows. */
export const VIEWER_PARTS = ['nothing', 'car', 'rest_of_scene', 'hud'];

/** Runs before the page's scripts: keeps hold of the renderers it makes. */
function keepRenderers() {
  window.threeRenderers = [];
  window.__THREE_DEVTOOLS__ = new EventTarget();
  window.__THREE_DEVTOOLS__.addEventListener('observe', ({ detail }) => {
    if (detail.isWebGLRenderer) window.threeRenderers.push(detail);
  });
}

/** In the page: takes `part` out of every frame drawn from now on. */
function leaveOut(part) {
  if (part === 'hud') {
    const style = document.createElement('style');
    style.textContent =
      'body * { visibility: hidden !important } canvas, :has(> canvas) { visibility: visible !important }';
    document.head.append(style);
  }
  // The roles of the car's meshes (src/render/car-mesh.ts).
  const carRoles = ['paint', 'glass', 'trim', 'headlight', 'taillight', 'tyre', 'rim'];
  const isOut = (object) => {
    if (!(object.isMesh || object.isSprite || object.isLine)) return false;
    const isCar = carRoles.includes(object.name);
    return (part === 'car' && isCar) || (part === 'rest_of_scene' && !isCar);
  };
  if (window.threeRenderers.length === 0) throw new Error('The page made no renderer');
  for (const renderer of window.threeRenderers) {
    const render = renderer.render.bind(renderer);
    renderer.render = (scene, camera) => {
      // Each frame, as a new course brings new meshes.
      scene.traverse((object) => {
        if (part === 'shadows' && object.isLight) object.castShadow = false;
        if (isOut(object)) object.layers.disableAll();
      });
      render(scene, camera);
    };
  }
}

/** Makes `page`, before it loads, ready to leave a part out; returns the call that does. */
export async function leavingOut(page, part) {
  await page.addInitScript(keepRenderers);
  return () => page.evaluate(leaveOut, part);
}

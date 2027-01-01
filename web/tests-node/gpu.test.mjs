// Unit tests for the no-GPU check the training viewer uses to skip antialiasing. Plain Node,
// with a stand-in for the page's canvas.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { drawsWithoutGpu } from '../src/render/gpu.ts';

const RENDERER = 0x1f01;
const UNMASKED_RENDERER_WEBGL = 0x9246;

/** A page whose WebGL renderer is called `name`; `debugInfo` says if the browser tells it
 * through the debug extension or only as `RENDERER`. Null `name` means no WebGL. */
function pageWithRenderer(name, { debugInfo = true } = {}) {
  const gl = {
    RENDERER,
    getExtension: (extension) =>
      extension === 'WEBGL_debug_renderer_info' && debugInfo ? { UNMASKED_RENDERER_WEBGL } : null,
    getParameter: (parameter) =>
      parameter === (debugInfo ? UNMASKED_RENDERER_WEBGL : RENDERER) ? name : 'WebKit WebGL',
  };
  return { createElement: () => ({ getContext: () => (name === null ? null : gl) }) };
}

function check(t, page) {
  globalThis.document = page;
  t.after(() => delete globalThis.document);
  return drawsWithoutGpu();
}

for (const name of [
  'ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (LLVM 10.0.0)), SwiftShader driver)',
  'llvmpipe (LLVM 15.0.7, 256 bits)',
  'softpipe',
  'ANGLE (Microsoft, Microsoft Basic Render Driver Direct3D11 vs_5_0 ps_5_0, D3D11)',
]) {
  test(`draws without a GPU on ${name}`, (t) => {
    assert.equal(check(t, pageWithRenderer(name)), true);
  });
}

for (const name of [
  'ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version)',
  'ANGLE (NVIDIA, NVIDIA GeForce RTX 4070 Direct3D11 vs_5_0 ps_5_0, D3D11)',
  'Mali-G78',
]) {
  test(`has a GPU on ${name}`, (t) => {
    assert.equal(check(t, pageWithRenderer(name)), false);
  });
}

test('reads the plain renderer name when the debug extension is missing', (t) => {
  assert.equal(check(t, pageWithRenderer('llvmpipe', { debugInfo: false })), true);
});

test('leaves a browser without WebGL to three.js', (t) => {
  assert.equal(check(t, pageWithRenderer(null)), false);
});

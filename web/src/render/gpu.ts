// Whether the browser draws WebGL without a GPU, so a view can ask for a cheaper picture.

/** Names of the CPU renderers browsers fall back to: SwiftShader (Chromium), llvmpipe and
 * softpipe (Linux), and Windows' basic render driver. */
const CPU_RENDERER = /swiftshader|llvmpipe|softpipe|basic render/i;

/**
 * True when WebGL runs on the CPU. The browser's own `failIfMajorPerformanceCaveat` still
 * hands out a SwiftShader context, so this reads the renderer's name. False when there is no
 * WebGL at all: three.js reports that itself.
 */
export function drawsWithoutGpu(): boolean {
  const gl = document.createElement('canvas').getContext('webgl2');
  if (!gl) {
    return false;
  }
  const info = gl.getExtension('WEBGL_debug_renderer_info');
  const name = String(gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER));
  // Browsers keep only a few contexts alive, so give this one back at once.
  gl.getExtension('WEBGL_lose_context')?.loseContext();
  return CPU_RENDERER.test(name);
}

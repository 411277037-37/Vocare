"use client";

/**
 * Sharper display of the live VoCare 陪伴員 video (2026-11-30, 「有辦法讓他動起來的時候解析度好一點嗎」).
 *
 * Anam streams at most 1152x768, and the home screen shows it full height, about 2.35x on a Retina screen. The
 * browser's own bilinear scaling softens it. Each new frame is instead drawn into a canvas over the video, on the
 * GPU, in two passes, the way game upscalers work:
 *   1. Catmull-Rom bicubic to the screen's real pixel size (nine bilinear taps), sharper than bilinear;
 *   2. contrast-adaptive sharpening (AMD FidelityFX CAS), which sharpens edges more where contrast is low and
 *      holds back where it is high, so it does not ring.
 * It cannot add detail Anam did not send; it only scales what arrives more carefully. The video keeps playing
 * (and keeps the sound) under the canvas; if WebGL is missing or the GPU drops the context, the canvas is removed
 * and the plain video shows again. Nothing is sent anywhere.
 */

const MAX_BACKING_PIXELS = 3200 * 2134; // about 2.8x the source; enough for a full-height Retina view
const SHARPNESS = 0.55; // CAS: 0 = gentle, 1 = strongest

const VERTEX = `
attribute vec2 position;
varying vec2 vUv;
void main() {
  vUv = position * 0.5 + 0.5;
  gl_Position = vec4(position, 0.0, 1.0);
}`;

// Pass 1: Catmull-Rom from nine bilinear taps (after Matt Pettineo's "Bicubic texture filtering using bilinear
// taps"), with object-fit: cover framing (uvScale, uvOffset) and the video's top-down rows flipped.
const UPSCALE = `
precision highp float;
varying vec2 vUv;
uniform sampler2D source;
uniform vec2 sourceSize;
uniform vec2 uvScale;
uniform vec2 uvOffset;
void main() {
  vec2 uv = vec2(vUv.x, 1.0 - vUv.y) * uvScale + uvOffset;
  vec2 samplePos = uv * sourceSize;
  vec2 texPos1 = floor(samplePos - 0.5) + 0.5;
  vec2 f = samplePos - texPos1;
  vec2 w0 = f * (-0.5 + f * (1.0 - 0.5 * f));
  vec2 w1 = 1.0 + f * f * (-2.5 + 1.5 * f);
  vec2 w2 = f * (0.5 + f * (2.0 - 1.5 * f));
  vec2 w3 = f * f * (-0.5 + 0.5 * f);
  vec2 w12 = w1 + w2;
  vec2 offset12 = w2 / w12;
  vec2 texPos0 = (texPos1 - 1.0) / sourceSize;
  vec2 texPos3 = (texPos1 + 2.0) / sourceSize;
  vec2 texPos12 = (texPos1 + offset12) / sourceSize;
  vec4 result = vec4(0.0);
  result += texture2D(source, vec2(texPos0.x, texPos0.y)) * w0.x * w0.y;
  result += texture2D(source, vec2(texPos12.x, texPos0.y)) * w12.x * w0.y;
  result += texture2D(source, vec2(texPos3.x, texPos0.y)) * w3.x * w0.y;
  result += texture2D(source, vec2(texPos0.x, texPos12.y)) * w0.x * w12.y;
  result += texture2D(source, vec2(texPos12.x, texPos12.y)) * w12.x * w12.y;
  result += texture2D(source, vec2(texPos3.x, texPos12.y)) * w3.x * w12.y;
  result += texture2D(source, vec2(texPos0.x, texPos3.y)) * w0.x * w3.y;
  result += texture2D(source, vec2(texPos12.x, texPos3.y)) * w12.x * w3.y;
  result += texture2D(source, vec2(texPos3.x, texPos3.y)) * w3.x * w3.y;
  gl_FragColor = vec4(clamp(result.rgb, 0.0, 1.0), 1.0);
}`;

// Pass 2: contrast-adaptive sharpening on the upscaled picture (cross-shaped neighbourhood, as in AMD's CAS).
const SHARPEN = `
precision highp float;
varying vec2 vUv;
uniform sampler2D source;
uniform vec2 texel;
uniform float peak;
void main() {
  vec3 b = texture2D(source, vUv + vec2(0.0, texel.y)).rgb;
  vec3 d = texture2D(source, vUv - vec2(texel.x, 0.0)).rgb;
  vec3 e = texture2D(source, vUv).rgb;
  vec3 f = texture2D(source, vUv + vec2(texel.x, 0.0)).rgb;
  vec3 h = texture2D(source, vUv - vec2(0.0, texel.y)).rgb;
  vec3 mn = min(min(min(d, e), min(f, b)), h);
  vec3 mx = max(max(max(d, e), max(f, b)), h);
  vec3 amp = sqrt(clamp(min(mn, 1.0 - mx) / max(mx, vec3(1.0 / 256.0)), 0.0, 1.0));
  vec3 w = amp * peak;
  vec3 color = (b * w + d * w + f * w + h * w + e) / (1.0 + 4.0 * w);
  gl_FragColor = vec4(clamp(color, 0.0, 1.0), 1.0);
}`;

type Program = { program: WebGLProgram; uniform: (name: string) => WebGLUniformLocation | null };

function compile(gl: WebGLRenderingContext, fragment: string): Program {
  const shader = (type: number, source: string) => {
    const object = gl.createShader(type)!;
    gl.shaderSource(object, source);
    gl.compileShader(object);
    if (!gl.getShaderParameter(object, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(object) ?? "shader");
    return object;
  };
  const program = gl.createProgram()!;
  gl.attachShader(program, shader(gl.VERTEX_SHADER, VERTEX));
  gl.attachShader(program, shader(gl.FRAGMENT_SHADER, fragment));
  gl.bindAttribLocation(program, 0, "position");
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program) ?? "program");
  const cache = new Map<string, WebGLUniformLocation | null>();
  return { program, uniform: (name) => {
    if (!cache.has(name)) cache.set(name, gl.getUniformLocation(program, name));
    return cache.get(name)!;
  } };
}

function texture(gl: WebGLRenderingContext) {
  const object = gl.createTexture()!;
  gl.bindTexture(gl.TEXTURE_2D, object);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  return object;
}

type VideoWithFrames = HTMLVideoElement & {
  requestVideoFrameCallback?: (callback: () => void) => number;
  cancelVideoFrameCallback?: (handle: number) => void;
};

/**
 * Draws `video` sharpened into a canvas placed right after it inside `host`. Returns the clean-up.
 * The canvas is transparent until the first frame is drawn, so whatever shows under it (the still picture) stays.
 */
export function attachSharpUpscale(video: HTMLVideoElement, host: HTMLElement): () => void {
  if (typeof window === "undefined") return () => undefined;
  const canvas = document.createElement("canvas");
  canvas.className = "companion-sharp-video";
  canvas.setAttribute("aria-hidden", "true");
  const gl = canvas.getContext("webgl", { alpha: true, antialias: false, depth: false, premultipliedAlpha: true, preserveDrawingBuffer: false });
  if (!gl) return () => undefined;

  let upscale: Program, sharpen: Program;
  try {
    upscale = compile(gl, UPSCALE);
    sharpen = compile(gl, SHARPEN);
  } catch {
    return () => undefined;
  }
  const quad = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, quad);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0);
  gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  const videoTexture = texture(gl);
  const middleTexture = texture(gl);
  const middle = gl.createFramebuffer();

  host.insertBefore(canvas, video.nextSibling);
  let width = 0, height = 0, drawn = false, stopped = false;
  let frameHandle = 0, animationHandle = 0;
  const frames = video as VideoWithFrames;

  const resize = () => {
    const dpr = window.devicePixelRatio || 1;
    const box = host.getBoundingClientRect();
    let w = Math.max(1, Math.round(box.width * dpr)), h = Math.max(1, Math.round(box.height * dpr));
    const scale = Math.min(1, Math.sqrt(MAX_BACKING_PIXELS / (w * h)));
    w = Math.round(w * scale); h = Math.round(h * scale);
    if (w === width && h === height) return;
    width = w; height = h;
    canvas.width = w; canvas.height = h;
    gl.bindTexture(gl.TEXTURE_2D, middleTexture);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    gl.bindFramebuffer(gl.FRAMEBUFFER, middle);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, middleTexture, 0);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    if (drawn) draw();
  };

  const draw = () => {
    const vw = video.videoWidth, vh = video.videoHeight;
    if (!vw || !vh || video.readyState < 2 || !width) return;
    gl.bindTexture(gl.TEXTURE_2D, videoTexture);
    try {
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, video);
    } catch {
      return; // a frame not ready yet
    }
    // object-fit: cover, centred
    const boxAspect = width / height, videoAspect = vw / vh;
    const uvScale = boxAspect > videoAspect ? [1, videoAspect / boxAspect] : [boxAspect / videoAspect, 1];
    const uvOffset = [(1 - uvScale[0]) / 2, (1 - uvScale[1]) / 2];

    gl.bindFramebuffer(gl.FRAMEBUFFER, middle);
    gl.viewport(0, 0, width, height);
    gl.useProgram(upscale.program);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, videoTexture);
    gl.uniform1i(upscale.uniform("source"), 0);
    gl.uniform2f(upscale.uniform("sourceSize"), vw, vh);
    gl.uniform2f(upscale.uniform("uvScale"), uvScale[0], uvScale[1]);
    gl.uniform2f(upscale.uniform("uvOffset"), uvOffset[0], uvOffset[1]);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, width, height);
    gl.useProgram(sharpen.program);
    gl.bindTexture(gl.TEXTURE_2D, middleTexture);
    gl.uniform1i(sharpen.uniform("source"), 0);
    gl.uniform2f(sharpen.uniform("texel"), 1 / width, 1 / height);
    gl.uniform1f(sharpen.uniform("peak"), -1 / (8 - 3 * SHARPNESS));
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    if (!drawn) { drawn = true; canvas.classList.add("is-drawn"); }
  };

  const loop = () => {
    if (stopped) return;
    draw();
    if (frames.requestVideoFrameCallback) frameHandle = frames.requestVideoFrameCallback(loop);
    else animationHandle = window.requestAnimationFrame(loop);
  };

  const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(resize);
  observer?.observe(host);
  resize();
  loop();

  const teardown = () => {
    if (stopped) return;
    stopped = true;
    observer?.disconnect();
    if (frameHandle && frames.cancelVideoFrameCallback) frames.cancelVideoFrameCallback(frameHandle);
    if (animationHandle) window.cancelAnimationFrame(animationHandle);
    canvas.removeEventListener("webglcontextlost", lost);
    canvas.remove();
    gl.getExtension("WEBGL_lose_context")?.loseContext();
  };
  // The GPU dropped the context: show the plain video again.
  const lost = (event: Event) => { event.preventDefault(); teardown(); };
  canvas.addEventListener("webglcontextlost", lost);
  return teardown;
}

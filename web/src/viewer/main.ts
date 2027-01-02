// The training viewer (SPEC §11.6): every stage at once, or one at a time on a phone.
// Each stage (the flat arena, Stage B,
// the obstacle arena, Stage D, Stage F) has its own panel; in each, every exported checkpoint
// of the newest training run flies eight drops, one labelled row of translucent cars per
// checkpoint, all on the same drops, so you can see the policy improve from row to row. Each
// stage is stepped by its own Web Worker (stage-worker.ts), so this page only draws: one
// renderer and one scene, with every stage drawn into its own rectangle of the canvas, and one
// pool of instanced meshes per stage. The stage tabs, the number keys, a click on a panel's
// title or `?arena=…` focus one panel; Esc or the All tab tiles them again. Where everything
// sits is viewer.css's business: the page draws into whatever box #viewer-panels and #viewer
// are given.
import type { Scene } from 'three';

import { type CarParts, disposeSimpleCar, simpleCar } from '../render/car-model.ts';
import { gameCarSize, loadCar } from '../render/car-source.ts';
import { requireElement, setText } from '../shared/dom.ts';
import {
  createPerfOverlay,
  recordFrame,
  recordTick,
  togglePerfOverlay,
} from '../ui/perf-overlay.ts';
import { drawsWithoutGpu } from '../render/gpu.ts';
import { createArena, setArenaPixelRatio } from '../render/scene.ts';
import { newQuality, recordQualityFrame } from './adaptive-quality.ts';
import {
  ARENAS,
  type ArenaKind,
  arenaFromUrl,
  PANEL_FAILED_TEXT,
  PANEL_STARTING_TEXT,
  panelCountsText,
  arenaName,
  followsCars,
  spreadsOnGrid,
  searchWithArena,
} from './arena-choice.ts';
import {
  type RunEntry,
  loadCheckpoint,
  loadCurve,
  loadNewestRun,
  loadShowcase,
} from './checkpoints.ts';
import { crowdCarRoles, setCrowdCar } from './crowd-view.ts';
import type { CurveFile } from './curve.ts';
import { PANEL_TITLE_PX, type Rect, layoutPanels } from './panel-layout.ts';
import { withObstacles } from './results.ts';
import { showcaseSeed, arenaTab } from './showcase.ts';
import { type Board, createBoard, showResults, stepsText, updateBoard } from './side-panel.ts';
import {
  type CameraMode,
  type StagePanel,
  aimStageCamera,
  createStagePanel,
  setStageRunning,
  setStageView,
  stageTotals,
  updateStagePanel,
  viewShare,
} from './stage-panel.ts';

/** Cars per checkpoint: 8 checkpoints × 8 cars is SPEC §11.6's crowd of about 64 per stage. */
const CARS_PER_CHECKPOINT = 8;
/** How long the final picture stays before the next round of drops, in ms. */
const PAUSE_BETWEEN_MS = 2500;
/** The crowd is many see-through cars, so the viewer draws at most this many pixels per CSS pixel. */
const VIEWER_MAX_PIXEL_RATIO = 1.5;
/** The dark surround that shows in the gaps between panels (--viewer-scene in theme.css). */
const GAP_COLOUR = '#16202b';
/** The longest frame the cars are moved for, in s, so a hidden tab does not jump the picture. */
const MAX_FRAME_S = 0.1;

/** A phone held upright shows one stage at a time (viewer.css has the same query). */
const PHONE_QUERY = '(max-width: 599px) and (orientation: portrait)';
/** The stage whose results show while every stage is on screen: the flip plate, where
 * training changes the most. */
const OVERVIEW_RESULTS: ArenaKind = 'flight';

/** The font of the car labels (crowd-view.ts), loaded before they are drawn. */
const CAR_LABEL_FONT = '700 40px "Barlow Condensed"';

/** Where the viewer is: the run, its stages' panels, the focus and the camera. */
interface ViewerState {
  run: RunEntry;
  panels: StagePanel[];
  /** The stage asked for, or null for them all. */
  focus: ArenaKind | null;
  /** True on a phone, where "all" shows the first stage. */
  phone: MediaQueryList;
  /** What the cameras of the course panels follow. */
  camera: CameraMode;
}

/** A stage panel's title on the page, and the rectangle it sits in. */
interface PanelLabel {
  element: HTMLElement;
  heading: HTMLElement;
  /** "38 of 64 landed". */
  landed: HTMLElement;
  /** "12 running", empty once every car has finished. */
  running: HTMLElement;
  /** The filled part of the thin progress bar under the counts. */
  barFill: HTMLElement;
}

/** What the viewer loads from the network before it can draw anything. */
interface ViewerData {
  run: RunEntry;
  curve: CurveFile | null;
  showcase: Awaited<ReturnType<typeof loadShowcase>> | null;
  policies: string[];
}

/** The frame timing the loop and the visibility handler share. */
interface FrameTiming {
  lastFrameStartMs: number;
  /** Total main-thread ms spent in frames since the last reset, and how many frames. */
  mainMsTotal: number;
  mainFrames: number;
}

async function start(): Promise<void> {
  const data = await loadViewerData();
  const arena = createViewerArena();
  const panels = createViewerPanels(arena.scene, data);
  const focus = arenaFromUrl(window.location.search);
  const state: ViewerState = {
    run: data.run,
    panels,
    focus,
    phone: window.matchMedia(PHONE_QUERY),
    camera:
      new URLSearchParams(window.location.search).get('camera') === 'leader' ? 'leader' : 'crowd',
  };
  const board = createBoard(data.run, CARS_PER_CHECKPOINT);
  const cameraButton = requireElement('camera-toggle');
  cameraButton.setAttribute('aria-keyshortcuts', 'L');
  const curve = data.curve ? withObstacles(data.curve) : null;
  const { setFocus, applyRunning, refresh } = wireFocus(state, curve);
  const panelLabels = createPanelLabels(state, setFocus);
  setFocus(focus);
  state.phone.addEventListener('change', refresh);
  showSteps(data.run);
  const toggleCamera = () => {
    state.camera = state.camera === 'crowd' ? 'leader' : 'crowd';
  };
  cameraButton.addEventListener('click', toggleCamera);
  const perf = createPerfOverlay(requireElement('hud-perf'), performance.now());
  const perfSteps = requireElement('hud-perf-steps');
  fitCanvas(arena);
  window.addEventListener('resize', () => fitCanvas(arena));
  new ResizeObserver(() => fitCanvas(arena)).observe(requireElement('viewer'));
  installKeys(toggleCamera, setFocus, perf);
  const timing = startFrameLoop(state, arena, panelLabels, board, perf, perfSteps, cameraButton);
  document.addEventListener('visibilitychange', () => {
    applyRunning();
    if (!document.hidden) {
      timing.lastFrameStartMs = performance.now();
    }
  });
  exposeTestHooks(state, arena, timing, data);
}

/** Loads the newest run, its curve, its showcase seeds, its checkpoints and the label font. */
async function loadViewerData(): Promise<ViewerData> {
  const run = await loadNewestRun();
  const curve = await loadCurve(run).catch((error: unknown) => {
    console.error(error);
    return null;
  });
  const showcase = await loadShowcase(run).catch(() => null);
  const policies = await Promise.all(run.checkpoints.map((entry) => loadCheckpoint(run, entry)));
  // The car labels are drawn once onto canvases, so the font must be there before they are.
  await document.fonts.load(CAR_LABEL_FONT).catch(() => []);
  return { run, curve, showcase, policies };
}

/** The renderer and scene of the page's canvas, set up for a crowd of see-through cars. */
function createViewerArena(): ReturnType<typeof createArena> {
  const arena = createArena(requireElement('viewer'), {
    maxPixelRatio: VIEWER_MAX_PIXEL_RATIO,
    // Sampling an environment map over five panels is too slow without a GPU.
    skyLight: 'flat',
    // Without a GPU, smoothing the edges of five panels takes most of each frame.
    antialias: !drawsWithoutGpu(),
  });
  // The sun's shadow box reaches only around the origin and the crowd casts no shadows, so
  // the viewer skips the shadow pass (it would run once per panel).
  arena.renderer.shadowMap.enabled = false;
  return arena;
}

/** The stage panels, drawn with the light car: its collision shape until the model loads. */
function createViewerPanels(scene: Scene, data: ViewerData): StagePanel[] {
  const size = gameCarSize();
  const simple = simpleCar(size, 'light');
  let car: CarParts = simple;
  const panels = createPanels(scene, data, () => car);
  void loadCar('light', size).then((model) => {
    if (!model) return;
    car = model;
    for (const panel of panels) {
      if (panel.view) setCrowdCar(panel.view, car);
    }
    disposeSimpleCar(simple);
  });
  return panels;
}

/** One stage panel (and its worker) per arena. */
function createPanels(scene: Scene, data: ViewerData, car: () => CarParts): StagePanel[] {
  const labels = rowLabels(data.run);
  return ARENAS.map((kind, index) =>
    createStagePanel(scene, {
      arena: kind,
      layer: index + 1,
      policies: data.policies,
      rowLabels: labels,
      carsPerCheckpoint: CARS_PER_CHECKPOINT,
      car,
      firstSeed: showcaseSeed(data.showcase, kind, 0, CARS_PER_CHECKPOINT),
      pauseBetweenMs: PAUSE_BETWEEN_MS,
    }),
  );
}

/** The second line under the title: how far apart in training the checkpoints are. */
function showSteps(run: RunEntry): void {
  const first = run.checkpoints[0]?.steps ?? 0;
  const last = run.checkpoints.at(-1)?.steps ?? 0;
  setText(requireElement('viewer-steps'), `From ${stepsText(first)} to ${stepsText(last)} steps.`);
}

/** The stage that fills the views, or null when they all show. */
function shownFocus(state: ViewerState): ArenaKind | null {
  return state.focus ?? (state.phone.matches ? (ARENAS[0] ?? null) : null);
}

/** Builds the stage tabs, and returns the focus setter and the run/stop switch. */
function wireFocus(
  state: ViewerState,
  curve: CurveFile | null,
): {
  setFocus: (next: ArenaKind | null) => void;
  applyRunning: () => void;
  refresh: () => void;
} {
  // A stage runs only while it can be seen: it is in the focus and the tab is showing.
  const applyRunning = () => {
    const focus = shownFocus(state);
    for (const panel of state.panels) {
      const shown = focus === null || focus === panel.arena;
      setStageRunning(panel, shown && !document.hidden);
    }
  };
  const markFocus = createStageTabs((next) => setFocus(next));
  const refresh = () => {
    const focus = shownFocus(state);
    applyRunning();
    markFocus(focus);
    showResults(curve, focus ?? OVERVIEW_RESULTS);
    requireElement('camera-toggle').hidden = focus !== null && !followsCars(focus);
  };
  const setFocus = (next: ArenaKind | null) => {
    state.focus = next;
    window.history.replaceState(
      null,
      '',
      `${window.location.pathname}${searchWithArena(window.location.search, next)}`,
    );
    refresh();
  };
  return { setFocus, applyRunning, refresh };
}

/** Said under the title of every view whose picture needs a word, in every layout. */
const VIEW_NOTES: Partial<Record<ArenaKind, string>> = {
  flat: 'Sideways travel is not shown.',
  side: 'Sideways travel is not shown.',
  driving: 'Same drives, so cars overlap.',
};

/** One clickable title per panel, added to the labels layer. */
function createPanelLabels(
  state: ViewerState,
  setFocus: (next: ArenaKind | null) => void,
): Map<ArenaKind, PanelLabel> {
  const labelsLayer = requireElement('viewer-panels');
  const panelLabels = new Map<ArenaKind, PanelLabel>();
  for (const panel of state.panels) {
    const heading = document.createElement('span');
    heading.className = 'panel-heading';
    const counts = document.createElement('span');
    counts.className = 'panel-detail';
    const landed = document.createElement('span');
    const running = document.createElement('span');
    running.className = 'panel-running';
    counts.append(landed, running);
    const bar = document.createElement('span');
    bar.className = 'panel-bar';
    const barFill = document.createElement('span');
    barFill.className = 'panel-bar-fill';
    bar.appendChild(barFill);
    const note = document.createElement('span');
    note.className = 'panel-note';
    note.textContent = VIEW_NOTES[panel.arena] ?? '';
    const toggle = () => setFocus(state.focus === panel.arena ? null : panel.arena);
    const makeStrip = () => titleStrip(panel.arena, !state.phone.matches, toggle);
    const label = { element: makeStrip(), heading, landed, running, barFill };
    label.element.append(heading, counts, note, bar);
    labelsLayer.appendChild(label.element);
    state.phone.addEventListener('change', () => {
      const next = makeStrip();
      next.append(...label.element.childNodes);
      label.element.replaceWith(next);
      label.element = next;
    });
    panelLabels.set(panel.arena, label);
  }
  return panelLabels;
}

/** An empty title strip: a button that focuses its stage, or plain text on a phone, where
 * one stage always shows and the tabs switch it. */
function titleStrip(arena: ArenaKind, pressable: boolean, onPress: () => void): HTMLElement {
  const strip = document.createElement(pressable ? 'button' : 'div');
  if (strip instanceof HTMLButtonElement) {
    strip.type = 'button';
    strip.addEventListener('click', onPress);
  }
  strip.className = 'panel-title';
  strip.dataset.arena = arena;
  return strip;
}

/** The keyboard: L camera, F3 perf overlay, Esc or 0 all stages, 1-9 one stage. */
function installKeys(
  toggleCamera: () => void,
  setFocus: (next: ArenaKind | null) => void,
  perf: ReturnType<typeof createPerfOverlay>,
): void {
  window.addEventListener('keydown', (event) => {
    if (event.code === 'KeyL') {
      toggleCamera();
    } else if (event.code === 'F3') {
      event.preventDefault();
      togglePerfOverlay(perf);
    } else if (event.code === 'Escape' || event.code === 'Digit0') {
      setFocus(null);
    } else if (/^Digit[1-9]$/.test(event.code)) {
      const kind = ARENAS[Number(event.code.slice(5)) - 1];
      if (kind) {
        setFocus(kind);
      }
    }
  });
}

const CAMERA_CROWD_TEXT = 'Camera: all cars';
const CAMERA_LEADER_TEXT = 'Camera: leading car';

/** Starts the frame loop and returns its timing (the visibility handler resets it). */
function startFrameLoop(
  state: ViewerState,
  arena: ReturnType<typeof createArena>,
  panelLabels: Map<ArenaKind, PanelLabel>,
  board: Board,
  perf: ReturnType<typeof createPerfOverlay>,
  perfSteps: HTMLElement,
  cameraButton: HTMLElement,
): FrameTiming {
  const status = requireElement('viewer-status');
  // On a slow GPU the resolution steps down by itself (adaptive-quality.ts).
  const quality = newQuality(arena.renderer.getPixelRatio());
  const timing: FrameTiming = {
    lastFrameStartMs: performance.now(),
    mainMsTotal: 0,
    mainFrames: 0,
  };
  const frame = (frameStartMs: number) => {
    // Ask for the next frame first, so one error cannot stop the viewer for good.
    requestAnimationFrame(frame);
    try {
      const realDtS = Math.min((frameStartMs - timing.lastFrameStartMs) / 1000, MAX_FRAME_S);
      drawFrame(state, arena, panelLabels, realDtS, perf, perfSteps);
      setText(cameraButton, state.camera === 'leader' ? CAMERA_LEADER_TEXT : CAMERA_CROWD_TEXT);
      setText(status, statusText(state));
      status.classList.toggle(
        'has-problem',
        state.panels.some((panel) => panel.error !== null),
      );
      updateBoard(board, state.panels, shownFocus(state));
      const frameEndMs = performance.now();
      timing.mainMsTotal += frameEndMs - frameStartMs;
      timing.mainFrames += 1;
      recordFrame(perf, frameEndMs - frameStartMs, frameEndMs);
      const lowerRatio = recordQualityFrame(quality, frameStartMs - timing.lastFrameStartMs);
      if (lowerRatio !== null) {
        setArenaPixelRatio(arena, lowerRatio);
        // that resized the canvas to the window
        fitCanvas(arena);
      }
      timing.lastFrameStartMs = frameStartMs;
    } catch (error) {
      console.error('Nine Lives viewer: error in the frame loop:', error);
    }
  };
  requestAnimationFrame(frame);
  return timing;
}

/** `window.ninelivesViewer`: the read-only handles the Playwright tests use. */
function exposeTestHooks(
  state: ViewerState,
  arena: ReturnType<typeof createArena>,
  timing: FrameTiming,
  data: ViewerData,
): void {
  const { panels } = state;
  Object.assign(window, {
    ninelivesViewer: {
      checkpointCount: () => data.run.checkpoints.length,
      carRoles: () => [
        ...new Set(panels.flatMap((panel) => (panel.view ? crowdCarRoles(panel.view) : []))),
      ],
      landed: () => panels.reduce((sum, panel) => sum + stageTotals(panel).landed, 0),
      focus: () => state.focus,
      /** The focused arena, or 'all'. */
      arena: () => shownFocus(state) ?? 'all',
      courseShapeCount: (kind?: ArenaKind) =>
        panels
          .filter((panel) => kind === undefined || panel.arena === kind)
          .reduce((sum, panel) => sum + panel.shapeCount, 0),
      stages: () =>
        panels.map((panel) => ({
          arena: panel.arena,
          round: panel.round,
          rows: panel.rows.length,
          landed: stageTotals(panel).landed,
          crashed: stageTotals(panel).crashed,
          shapeCount: panel.shapeCount,
          running: panel.running,
          stepping: panel.stepping,
          stepMs: panel.stepMs,
          visible: shownFocus(state) === null || shownFocus(state) === panel.arena,
          share: viewShare(panel, state.camera),
          lagM: panel.lagM,
        })),
      tab: () => arenaTab(shownFocus(state) ?? OVERVIEW_RESULTS),
      leaderCamera: () => state.camera === 'leader',
      pixelRatio: () => arena.renderer.getPixelRatio(),
      mainMsPerFrame: () => (timing.mainFrames > 0 ? timing.mainMsTotal / timing.mainFrames : 0),
      resetMainTiming: () => {
        timing.mainMsTotal = 0;
        timing.mainFrames = 0;
      },
      firstSeed: (kind: ArenaKind) => showcaseSeed(data.showcase, kind, 0, CARS_PER_CHECKPOINT),
    },
  });
}

/** The canvas fills the #viewer box, not the window (createArena sizes it to the window on
 * a resize, so this runs after it). */
function fitCanvas({ renderer }: ReturnType<typeof createArena>): void {
  const box = requireElement('viewer');
  renderer.setSize(box.clientWidth, box.clientHeight);
}

/** An element's box in page pixels. */
function boxOf(id: string): Rect {
  const { left, top, width, height } = requireElement(id).getBoundingClientRect();
  return { x: left, y: top, w: width, h: height };
}

/** Draws every visible stage panel into its rectangle of the canvas. */
function drawFrame(
  state: ViewerState,
  arena: ReturnType<typeof createArena>,
  panelLabels: Map<ArenaKind, PanelLabel>,
  realDtS: number,
  perf: ReturnType<typeof createPerfOverlay>,
  perfSteps: HTMLElement,
): void {
  const { renderer } = arena;
  const focus = shownFocus(state);
  const canvas = boxOf('viewer');
  const rects = layoutPanels(boxOf('viewer-panels'), focus);
  // The gaps show the clear colour. Set it every frame: rendering a panel replaces it with the
  // scene's sky colour.
  renderer.setClearColor(GAP_COLOUR);
  renderer.setScissorTest(false);
  renderer.setViewport(0, 0, canvas.w, canvas.h);
  renderer.clear();
  renderer.setScissorTest(true);
  let stepMsTotal = 0;
  for (const panel of state.panels) {
    const rect = rects.get(panel.arena);
    const label = panelLabels.get(panel.arena);
    if (label) {
      placeLabel(label, rect, panel, focus !== null);
    }
    if (!rect) {
      continue;
    }
    stepMsTotal += panel.stepMs;
    // The view is the panel under its title strip, in the canvas's own pixels.
    const view = {
      x: rect.x - canvas.x,
      y: rect.y + PANEL_TITLE_PX - canvas.y,
      w: rect.w,
      h: Math.max(1, rect.h - PANEL_TITLE_PX),
    };
    drawPanel(state, arena, panel, view, canvas.h, realDtS);
  }
  renderer.setScissorTest(false);
  // The workers' stepping cost is what the F3 "tick" figure shows: all stages together.
  recordTick(perf, stepMsTotal);
  showStepTimes(state.panels, perf, perfSteps);
}

const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

/** Moves one panel's cars and camera, then renders it into `view`. */
function drawPanel(
  state: ViewerState,
  arena: ReturnType<typeof createArena>,
  panel: StagePanel,
  view: Rect,
  canvasHeight: number,
  realDtS: number,
): void {
  const { renderer, scene } = arena;
  // Row labels need the room a focused drop grid has.
  const labels = shownFocus(state) === panel.arena && spreadsOnGrid(panel.arena);
  updateStagePanel(panel, realDtS);
  setStageView(panel, view.w, view.h, labels);
  aimStageCamera(panel, state.camera, labels, reducedMotion.matches ? 0 : realDtS);
  // A course brings its own floor; the endless floor is only for the drop arenas.
  arena.ground.visible = panel.shapeCount === 0;
  // three.js counts the viewport's y from the bottom of the canvas.
  const bottomY = canvasHeight - (view.y + view.h);
  renderer.setViewport(view.x, bottomY, view.w, view.h);
  renderer.setScissor(view.x, bottomY, view.w, view.h);
  renderer.render(scene, panel.camera);
}

/** The F3 line with each worker's ms per tick, shown only while the overlay is open. */
function showStepTimes(
  panels: StagePanel[],
  perf: ReturnType<typeof createPerfOverlay>,
  perfSteps: HTMLElement,
): void {
  perfSteps.hidden = perf.element.hidden;
  if (!perfSteps.hidden) {
    perfSteps.textContent = `worker ms per tick: ${panels
      .map((panel) => `${panel.arena} ${panel.stepMs.toFixed(2)}`)
      .join(' · ')}`;
  }
}

/** Puts a panel's title strip along the top of its rectangle, or hides it. */
function placeLabel(
  label: PanelLabel,
  rect: Rect | undefined,
  panel: StagePanel,
  alone: boolean,
): void {
  label.element.hidden = !rect;
  if (!rect) {
    return;
  }
  label.element.style.left = `${rect.x}px`;
  label.element.style.top = `${rect.y}px`;
  // A narrow panel shortens its title with an ellipsis instead of running over the next.
  label.element.style.width = `${rect.w}px`;
  label.element.classList.toggle('is-alone', alone);
  setText(label.heading, arenaName(panel.arena));
  showPanelProgress(label, panel);
}

/** Line 2 of a panel's title: "38 of 64 landed", "12 running" while cars are on their
 * way, and a thin bar that fills as cars land. */
function showPanelProgress(label: PanelLabel, panel: StagePanel): void {
  const cars = panel.rowLabels.length * CARS_PER_CHECKPOINT;
  if (panel.error !== null || panel.rows.length === 0) {
    setText(label.landed, panel.error !== null ? PANEL_FAILED_TEXT : PANEL_STARTING_TEXT);
    setText(label.running, '');
    return;
  }
  const { landed } = stageTotals(panel);
  const text = panelCountsText(landed, cars, panel.flying);
  setText(label.landed, text.landed);
  setText(label.running, text.running);
  const percent = cars > 0 ? Math.round((100 * landed) / cars) : 0;
  const width = `${percent}%`;
  if (label.barFill.style.width !== width) {
    label.barFill.style.width = width;
  }
}

/** The stage switch: All, then one button per stage. Returns how to mark the shown one. */
function createStageTabs(
  setFocus: (next: ArenaKind | null) => void,
): (focus: ArenaKind | null) => void {
  const tabs = requireElement('stage-tabs');
  const all = document.createElement('button');
  all.type = 'button';
  all.className = 'tab-all';
  all.textContent = 'All stages';
  all.setAttribute('aria-keyshortcuts', 'Escape');
  all.addEventListener('click', () => setFocus(null));
  tabs.appendChild(all);
  const buttons = new Map<ArenaKind, HTMLButtonElement>();
  for (const kind of ARENAS) {
    const button = createStageTab(kind);
    button.addEventListener('click', () => setFocus(kind));
    tabs.appendChild(button);
    buttons.set(kind, button);
  }
  installArrowKeys(tabs);
  return (focus) => {
    all.setAttribute('aria-pressed', String(focus === null));
    for (const [kind, button] of buttons) {
      button.setAttribute('aria-pressed', String(kind === focus));
    }
  };
}

/** The tab button of one stage, named in plain words. */
function createStageTab(kind: ArenaKind): HTMLButtonElement {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = arenaName(kind);
  // the number key that focuses this stage
  const key = String(ARENAS.indexOf(kind) + 1);
  button.dataset.key = key;
  button.setAttribute('aria-keyshortcuts', key);
  return button;
}

/** Left and Right move between the buttons of a tab strip (Tab still reaches each one). */
function installArrowKeys(strip: HTMLElement): void {
  strip.addEventListener('keydown', (event) => {
    if (event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) {
      return;
    }
    const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
    if (step === 0) {
      return;
    }
    const buttons = [...strip.querySelectorAll('button')].filter((b) => b.offsetParent !== null);
    const current = buttons.indexOf(document.activeElement as HTMLButtonElement);
    const next = buttons[(current + step + buttons.length) % buttons.length];
    if (current >= 0 && next) {
      event.preventDefault();
      next.focus();
    }
  });
}

/** Each checkpoint's label at the start of its row, e.g. "16M". */
function rowLabels(run: RunEntry): string[] {
  return run.checkpoints.map((entry) => stepsText(entry.steps));
}

/** The subtitle, e.g. "8 checkpoints · 5 stages" (or the focused stage's name). */
function statusText(state: ViewerState): string {
  const focus = shownFocus(state);
  const where = focus === null ? `${state.panels.length} stages` : arenaName(focus);
  const reasons = new Set(
    state.panels.flatMap((panel) => (panel.error === null ? [] : [panel.error])),
  );
  const failedCount = state.panels.filter((panel) => panel.error !== null).length;
  const problem =
    reasons.size > 0
      ? ` - ${failedCount === state.panels.length ? 'all stages' : `${failedCount} stage(s)`} failed: ${[...reasons].join('; ')}`
      : '';
  return `${state.run.checkpoints.length} checkpoints \u00b7 ${where}${problem}`;
}

start().catch((error: unknown) => {
  console.error(error);
  const status = document.getElementById('viewer-status');
  if (status) {
    status.textContent = String(error);
  }
});

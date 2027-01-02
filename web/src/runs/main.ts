// The Runs page: loads the data set, and keeps the list, the 3D view, the plots, the events
// and the readout on the chosen run and the clock's step.
import { requireElement, setText } from '../shared/dom.ts';
import { Clock } from './clock.ts';
import {
  COLUMNS,
  filterPairs,
  pairRows,
  percent,
  resultText,
  sortPairs,
  startText,
  totals,
  type Pair,
  type Show,
} from './compare.ts';
import {
  fetchFile,
  fetchJson,
  parseIndex,
  parseReport,
  parseRun,
  type DataIndex,
  type EvalEntry,
  type Row,
  type Run,
} from './data.ts';
import { drawInfo, drawMoments, markMoment } from './detail.ts';
import { element } from './dom.ts';
import { moments, type Moment } from './events.ts';
import { drawHead, drawRows, drawStarts, markPicked, type Labels, type Sort } from './list.ts';
import { drawPlots, stepAt } from './plots.ts';
import { createScene, type Scene, type ViewOptions } from './scene.ts';
import { parseUrdf } from '../shared/urdf.ts';

const DATA = './runs';

const select = (id: string) => requireElement(id) as HTMLSelectElement;
const sceneCanvas = requireElement('scene') as HTMLCanvasElement;
const plotCanvas = requireElement('plot') as HTMLCanvasElement;
const seedInput = requireElement('seed') as HTMLInputElement;
const body = requireElement('body');
const message = requireElement('message');

const clock = new Clock(render);
const reports = new Map<string, Promise<Row[]>>();
const options: ViewOptions = {
  ghost: true,
  plumes: true,
  forces: false,
  axes: false,
  path: true,
  follow: true,
  model: false,
};
let index: DataIndex;
let scene: Scene | null = null;
let sceneProblem = '';
let chosen: { base: EvalEntry; other: EvalEntry };
let pairs: Pair[] = [];
let shown: Pair[] = [];
let sort: Sort = { column: COLUMNS[0]!, direction: 1 };
let picked: number | null = null;
/** The selected seed's recordings: `run` flew the compared eval, `ghost` the base one. */
let run: Run | null = null;
let ghost: Run | null = null;
let events: Moment[] = [];
let loading = new AbortController();
let comparison = 0;

const labels = (): Labels => ({ base: chosen.base.label, other: chosen.other.label });

function link(seed: number): string {
  return `#${new URLSearchParams({ a: chosen.base.id, b: chosen.other.id, seed: String(seed) })}`;
}

function showMessage(text: string): void {
  message.textContent = text;
  message.hidden = text === '';
}

// ---- the selected run ----

function drawKey(): void {
  const notes = [];
  if (run) notes.push(`${chosen.other.label}: solid, blue path`);
  if (ghost && options.ghost) notes.push(`${chosen.base.label}: ghost, grey path`);
  if (options.axes) notes.push('Axes: X red forward, Y green up, Z blue right');
  if (run && options.forces && clock.step >= run.steps) {
    notes.push('Contact forces are not recorded at the last step');
  }
  setText(requireElement('key'), notes.join(' · '));
}

function render(): void {
  setText(requireElement('play'), clock.playing ? 'Pause' : 'Play');
  const readout = run ? `${clock.seconds.toFixed(3)} s · step ${clock.step} of ${clock.end}` : '';
  setText(requireElement('clock'), readout);
  markMoment(events, clock.step);
  drawKey();
  drawPlots(plotCanvas, {
    run,
    ghost,
    controller: chosen?.other.controller ?? '',
    moments: events,
    step: clock.step,
    end: clock.end,
  });
  if (run) scene?.show(clock.step, options);
}

/** Puts these recordings on the page, paused where they part, or else at the start. */
function present(main: Run | null, other: Run | null): void {
  run = main;
  ghost = other;
  events = run ? moments(run, ghost) : [];
  drawMoments(events, (step) => {
    clock.pause();
    clock.seek(step);
  });
  scene?.load(run, ghost);
  const parted = events.find((moment) => moment.name === 'Runs part');
  clock.load(Math.max(run?.steps ?? 1, ghost?.steps ?? 1), parted?.step ?? 1);
}

function readRecording(entry: EvalEntry, seed: number, signal: AbortSignal): Promise<Run> {
  return fetchJson(`${DATA}/runs/${entry.id}/seed_${seed}.json`, parseRun, signal);
}

/** Shows `seed`, loading its recording and then the other eval's. A reply for a seed that is
 * no longer selected is dropped. */
async function pick(seed: number): Promise<void> {
  const pair = pairs.find((candidate) => candidate.seed === seed);
  if (!pair) {
    showMessage(`Seed ${seed} is not in these evals.`);
    return;
  }
  picked = seed;
  loading.abort();
  loading = new AbortController();
  const { signal } = loading;
  history.replaceState(null, '', link(seed));
  markPicked(body, seed);
  drawInfo(pair);
  present(null, null);
  if (!index.recorded_seeds.includes(seed)) {
    showMessage(
      `No recording for seed ${seed}. Recorded: runs whose result changed, ` +
        'and some that failed in every eval.',
    );
    return;
  }
  showMessage('Loading recording…');
  let main: Run | null = null;
  try {
    main = await readRecording(chosen.other, seed, signal);
    const other = await readRecording(chosen.base, seed, signal);
    if (signal.aborted) return;
    showMessage(sceneProblem);
    present(main, other);
  } catch (error) {
    if (signal.aborted) return;
    present(main, null);
    showMessage([(error as Error).message, sceneProblem].filter(Boolean).join(' '));
  }
}

// ---- the list ----

function drawList(): void {
  // Nothing to list until two evals have loaded.
  if (!chosen) return;
  shown = sortPairs(
    filterPairs(pairs, {
      show: select('show').value as Show,
      start: select('start').value,
      result: select('result').value,
      seed: seedInput.value,
    }),
    sort.column,
    sort.direction,
  );
  drawHead(requireElement('head'), labels(), sort, (column) => {
    const direction = sort.column === column && sort.direction === 1 ? -1 : 1;
    sort = { column, direction };
    drawList();
  });
  drawRows(body, shown, link, picked);
  const landed = totals(shown).otherLanded;
  setText(
    requireElement('count'),
    shown.length
      ? `${shown.length} runs, ${landed} landed with ${chosen.other.label}`
      : 'No runs match these filters.',
  );
}

function fillFilter(id: string, any: string, values: string[]): void {
  const filter = select(id);
  const before = filter.value;
  const names = [...new Set(values)].sort();
  filter.replaceChildren(new Option(any, ''), ...names.map((name) => new Option(name)));
  filter.value = names.includes(before) ? before : '';
}

function drawSummary(): void {
  const { n, baseLanded, otherLanded, fixed, broken } = totals(pairs);
  const change = element('span', `Landed ${percent(baseLanded, n)} → ${percent(otherLanded, n)}, `);
  change.append(element('span', `${fixed} fixed`, 'good'), ', ');
  change.append(element('span', `${broken} broken`, 'bad'));
  requireElement('sum').replaceChildren(change);
  drawStarts(requireElement('starts'), pairs, labels());
  const what =
    `MuJoCo recordings: ${chosen.base.label} and ${chosen.other.label} fly the same drop. ` +
    `Stage ${index.stage}, ${index.mode}, seeds ${index.first_seed} to ` +
    `${index.first_seed + index.episodes - 1}.`;
  setText(requireElement('what'), what);
  const names: [string, string][] = [
    ['broken', `Broken in ${chosen.other.label}`],
    ['fixed', `Fixed in ${chosen.other.label}`],
    ['failing', `Failing in ${chosen.other.label}`],
  ];
  for (const [value, name] of names) {
    select('show').querySelector(`option[value="${value}"]`)!.textContent = name;
  }
}

// ---- the two evals ----

function report(entry: EvalEntry): Promise<Row[]> {
  const known = reports.get(entry.id);
  if (known) return known;
  const wanted = fetchJson(`${DATA}/evals/${entry.id}.json`, parseReport);
  reports.set(entry.id, wanted);
  // A failed load is asked for again next time.
  wanted.catch(() => reports.delete(entry.id));
  return wanted;
}

/** Compares two evals and shows `seed`, or else the first run in the list. A seed from the
 * page's address is listed even if it did not change; any other is left behind. */
async function compare(
  baseId: string,
  otherId: string,
  seed: number | null,
  linked: boolean,
): Promise<void> {
  const entry = (id: string) => index.evals.find((candidate) => candidate.id === id);
  const base = entry(baseId) ?? index.evals[0]!;
  const other = entry(otherId) ?? index.evals.find((candidate) => candidate.id !== base.id) ?? base;
  comparison += 1;
  const asked = comparison;
  select('base').value = base.id;
  select('other').value = other.id;
  try {
    const [first, second] = await Promise.all([report(base), report(other)]);
    if (asked !== comparison) return;
    chosen = { base, other };
    pairs = pairRows(first, second);
  } catch (error) {
    if (asked !== comparison) return;
    setText(requireElement('count'), `${(error as Error).message}. Reload to try again.`);
    present(null, null);
    showMessage('');
    return;
  }
  drawSummary();
  fillFilter(
    'start',
    'Any start',
    pairs.map((pair) => startText(pair.other)),
  );
  fillFilter(
    'result',
    'Any result',
    pairs.map((pair) => resultText(pair.other)),
  );
  picked = null;
  drawList();
  const listed = shown.some((pair) => pair.seed === seed);
  if (seed !== null && linked && !listed) {
    select('show').value = 'all';
    drawList();
  }
  const first = seed !== null && (linked || listed) ? seed : shown[0]?.seed;
  if (first === undefined) {
    present(null, null);
    showMessage('No run changed between these evals.');
    return;
  }
  await pick(first);
  markPicked(body, first);
}

/** The evals and seed the page's address names. */
async function followAddress(): Promise<void> {
  const address = new URLSearchParams(location.hash.slice(1));
  const seed = address.has('seed') ? Number(address.get('seed')) : null;
  const a = address.get('a') ?? '';
  const b = address.get('b') ?? '';
  if (chosen && a === chosen.base.id && b === chosen.other.id && seed !== null) {
    await pick(seed);
    return;
  }
  await compare(a, b, seed, true);
}

// ---- controls ----

/** The car model's switch: its button and its credit follow it. */
function setModelOption(on: boolean): void {
  options.model = on;
  requireElement('model-option').ariaPressed = String(on);
  requireElement('credit').hidden = !on;
  render();
}

function neighbour(by: number): void {
  if (shown.length === 0) return;
  const at = shown.findIndex((pair) => pair.seed === picked);
  const next = shown[Math.max(0, Math.min(shown.length - 1, at + by))]!;
  void pick(next.seed);
}

/** The next playback frame asked for; a new start cancels it, so only one loop runs. */
let frame = 0;

function tick(before_ms: number): void {
  frame = requestAnimationFrame((now_ms) => {
    if (!clock.playing) return;
    clock.advance(Math.max(0, now_ms - before_ms) / 1000);
    if (clock.playing) tick(now_ms);
  });
}

function togglePlay(): void {
  if (!run) return;
  cancelAnimationFrame(frame);
  clock.toggle();
  if (clock.playing) tick(performance.now());
}

function scrub(event: PointerEvent): void {
  if (run) clock.seek(stepAt(event.offsetX, clock.end, plotCanvas.clientWidth));
}

function onKey(event: KeyboardEvent): void {
  const target = event.target as HTMLElement;
  if (event.metaKey || event.ctrlKey || event.altKey) return;
  if (target.closest('input, select')) return;
  if (event.key === ' ' && target.closest('button')) return;
  const act: Record<string, () => void> = {
    j: () => neighbour(1),
    k: () => neighbour(-1),
    ArrowLeft: () => clock.nudge(-1),
    ArrowRight: () => clock.nudge(1),
    ' ': togglePlay,
  };
  const action = act[event.key];
  if (!action) return;
  event.preventDefault();
  action();
}

function wire(): void {
  requireElement('play').addEventListener('click', togglePlay);
  requireElement('back').addEventListener('click', () => clock.nudge(-1));
  requireElement('forward').addEventListener('click', () => clock.nudge(1));
  select('rate').addEventListener('change', () => {
    clock.rate = Number(select('rate').value);
  });
  for (const button of document.querySelectorAll<HTMLButtonElement>('[data-option]')) {
    button.addEventListener('click', () => {
      const name = button.dataset.option as keyof ViewOptions;
      if (name === 'model') {
        requireElement('model-problem').hidden = true;
        setModelOption(!options.model);
        return;
      }
      options[name] = !options[name];
      button.ariaPressed = String(options[name]);
      render();
    });
  }
  for (const id of ['show', 'start', 'result']) select(id).addEventListener('change', drawList);
  seedInput.addEventListener('input', drawList);
  for (const id of ['base', 'other']) {
    select(id).addEventListener('change', () => {
      let base = select('base').value;
      let other = select('other').value;
      // Choosing the eval already on the other side swaps the two.
      if (base === other) {
        if (id === 'base') other = chosen?.base.id ?? '';
        else base = chosen?.other.id ?? '';
      }
      void compare(base, other, picked, false);
    });
  }
  body.addEventListener('click', (event) => {
    const target = event.target as HTMLElement;
    const seed = target.closest('tr')?.dataset.seed;
    if (seed !== undefined && !target.closest('a')) void pick(Number(seed));
  });
  plotCanvas.addEventListener('pointerdown', (event) => {
    plotCanvas.setPointerCapture(event.pointerId);
    clock.pause();
    scrub(event);
  });
  plotCanvas.addEventListener('pointermove', (event) => {
    if (plotCanvas.hasPointerCapture(event.pointerId)) scrub(event);
  });
  new ResizeObserver(render).observe(plotCanvas);
  window.addEventListener('keydown', onKey);
  window.addEventListener('hashchange', () => void followAddress());
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
    scene?.paint();
    render();
  });
}

async function startScene(): Promise<void> {
  const xml = await (await fetchFile(`${DATA}/${index.car}`)).text();
  scene = createScene(sceneCanvas, parseUrdf(xml), () => {
    setModelOption(false);
    requireElement('model-problem').hidden = false;
  });
}

async function start(): Promise<void> {
  try {
    index = await fetchJson(`${DATA}/index.json`, parseIndex);
  } catch (error) {
    setText(requireElement('count'), `${(error as Error).message}. Reload to try again.`);
    showMessage('No data to show.');
    return;
  }
  for (const id of ['base', 'other']) {
    select(id).replaceChildren(...index.evals.map((entry) => new Option(entry.label, entry.id)));
  }
  try {
    await startScene();
  } catch (error) {
    sceneProblem = `The 3D view could not start: ${(error as Error).message}. The plots still work.`;
    (requireElement('model-option') as HTMLButtonElement).disabled = true;
  }
  wire();
  await followAddress();
}

void start();

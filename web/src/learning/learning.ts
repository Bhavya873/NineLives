// Learning from play in the browser (docs/contracts/play-moments.md): keeps each new crash
// moment, shares it if the player agreed, and runs the pause menu's controls. The learner
// that practises on the moments plugs in through `connectLearner` and `showPractice`.
import { createDatabase } from './indexed-db.ts';
import { createLearnedPolicyStore, type LearnedPolicyStore } from './learned-policy-store.ts';
import { createLearningPanel, type LearningPanel, type PanelActions } from './learning-panel.ts';
import { createMomentStore, type Moment, type MomentStore } from './moment-store.ts';
import type { PanelState, PracticeState } from './panel-state.ts';
import { createSharing, type Sharing } from './sharing.ts';

/** What the menu asks of the learner. */
export interface Learner {
  /** Go back to flying the shipped policy. */
  reset(): void | Promise<void>;
  /** The saved crashes were deleted: drop any copies. */
  forgetCrashes(): void;
}

/** The game's handle on learning from play. */
export interface Learning {
  /** Call once per crash with its moment. Never rejects. */
  addCrash(moment: Moment): Promise<void>;
  showPractice(practice: PracticeState): void;
  connectLearner(learner: Learner): void;
  /** Call when the pause menu opens: checks for the server and recounts. */
  menuOpened(): Promise<void>;
  menuClosed(): void;
  /** "Back" in the menu: closes a confirmation, or returns false. */
  cancelConfirm(): boolean;
  moments: MomentStore;
  policies: LearnedPolicyStore;
}

/** What `createLearning` joins, so tests can stand in for any of it. */
export interface LearningParts {
  moments: MomentStore;
  policies: LearnedPolicyStore;
  sharing: Sharing;
  createPanel: (actions: PanelActions) => LearningPanel;
}

/** What the panel's buttons act on. */
interface MenuParts extends Pick<LearningParts, 'moments' | 'policies' | 'sharing'> {
  learner: () => Learner | null;
  recount: () => Promise<void>;
  show: () => void;
}

function panelActions(menu: MenuParts): PanelActions {
  const { moments, policies, sharing } = menu;
  return {
    async reset() {
      try {
        await menu.learner()?.reset();
      } catch (error) {
        console.warn('Nine Lives: the AI could not be reset:', error);
      }
      return policies.reset();
    },
    async delete() {
      const cleared = await moments.clear();
      if (cleared) {
        sharing.dropQueued();
        menu.learner()?.forgetCrashes();
      }
      await menu.recount();
      return cleared;
    },
    setSharing(on) {
      sharing.setOn(on);
      menu.show();
    },
  };
}

/** Joins the stores, the sharing choice and the panel. */
export function createLearning(parts: LearningParts): Learning {
  const { moments, policies, sharing } = parts;
  let learner: Learner | null = null;
  let serverFound = false;
  const state: PanelState = {
    savedCrashes: 'loading',
    practice: { kind: 'off' },
    sharing: 'hidden',
  };
  const show = () => {
    state.sharing = serverFound ? (sharing.isOn() ? 'on' : 'off') : 'hidden';
    panel.render(state);
  };
  const recount = async () => {
    const saved = await moments.list();
    state.savedCrashes = saved ? saved.length : 'unavailable';
    show();
  };
  const menu = { moments, policies, sharing, recount, show, learner: () => learner };
  const panel = parts.createPanel(panelActions(menu));
  show();

  return {
    async addCrash(moment) {
      if ((await moments.add(moment)) !== 'known') {
        sharing.share(moment.json);
      }
      await recount();
    },
    showPractice(practice) {
      state.practice = practice;
      show();
    },
    connectLearner(next) {
      learner = next;
    },
    async menuOpened() {
      await recount();
      serverFound = await sharing.checkServer();
      show();
    },
    menuClosed: () => panel.clear(),
    cancelConfirm: () => panel.cancelConfirm(),
    moments,
    policies,
  };
}

/** `read` returns a browser feature that may be missing, or may throw when blocked. */
function allowed<T>(read: () => T): T | undefined {
  try {
    return read();
  } catch {
    return undefined;
  }
}

/** The learning section on the game page, on this browser's storage and network. */
export function startLearning(): Learning {
  const database = createDatabase(allowed(() => window.indexedDB));
  return createLearning({
    moments: createMomentStore(database),
    policies: createLearnedPolicyStore(database),
    sharing: createSharing({
      fetch: (url, init) => fetch(url, init),
      storage: allowed(() => window.localStorage) ?? null,
      setTimeout: (run, ms) => window.setTimeout(run, ms),
      clearTimeout: (timer) => window.clearTimeout(timer as number),
    }),
    createPanel: createLearningPanel,
  });
}

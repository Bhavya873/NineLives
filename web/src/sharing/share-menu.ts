// Sharing crashes, as the game uses it (docs/contracts/play-moments.md): posts a crash's
// moment if the player agreed, and keeps the pause menu's switch in step with the choice.
import { createSharePanel, type ShareView } from './share-panel.ts';
import { createSharing, type Sharing } from './sharing.ts';

/** The game's handle on sharing. */
export interface ShareMenu {
  /** Call on a crash. `takeMoment` is called only with sharing on. Never throws. */
  crashed(takeMoment: () => string | undefined): void;
  /** Call when the pause menu opens: checks for the server once and redraws. */
  menuOpened(): Promise<void>;
}

/** What `createShareMenu` joins, so tests can stand in for any of it. */
export interface ShareMenuParts {
  sharing: Sharing;
  createPanel: (setOn: (on: boolean) => void) => (view: ShareView) => void;
  /** Reports the storage keys other tabs change (null: all of them). */
  onStorage: (listener: (key: string | null) => void) => void;
}

/** Joins the choice, the switch and the other tabs. */
export function createShareMenu({ sharing, createPanel, onStorage }: ShareMenuParts): ShareMenu {
  let serverFound = false;
  const show = () => {
    if (sharing.isOn()) {
      // Shown even without a server, so it can always be turned off.
      draw('on');
    } else {
      draw(serverFound ? 'off' : 'hidden');
    }
  };
  const draw = createPanel((on) => {
    sharing.setOn(on);
    show();
  });
  onStorage((key) => {
    sharing.storageChanged(key);
    show();
  });
  show();
  return {
    crashed(takeMoment) {
      if (!sharing.isOn()) {
        return;
      }
      try {
        const moment = takeMoment();
        if (moment !== undefined) {
          sharing.share(moment);
        }
      } catch (error) {
        console.warn('Nine Lives: a crash could not be shared:', error);
      }
    },
    async menuOpened() {
      serverFound = await sharing.checkServer();
      show();
    },
  };
}

/** The browser's localStorage, or null when blocked. */
function localStore(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

/** The switch on the game page, on this browser's storage and network. */
export function startShareMenu(): ShareMenu {
  return createShareMenu({
    sharing: createSharing({
      fetch: (url, init) => fetch(url, init),
      storage: localStore(),
      setTimeout: (run, ms) => window.setTimeout(run, ms),
      clearTimeout: (timer) => window.clearTimeout(timer as number),
    }),
    createPanel: createSharePanel,
    onStorage: (listener) => window.addEventListener('storage', (event) => listener(event.key)),
  });
}

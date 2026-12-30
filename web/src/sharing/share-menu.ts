// Sharing crashes, as the game uses it (docs/contracts/play-moments.md): posts a crash's
// moment if the player agreed, and keeps the pause menu's switch in step with the choice.
import { createSharePanel, type ShareView } from './share-panel.ts';
import { createSharing, type Sharing } from './sharing.ts';

/** The game's handle on sharing. */
export interface ShareMenu {
  /** Call on a crash. `takeMoment` is called only with sharing on. Never throws. */
  crashed(takeMoment: () => string | undefined): void;
  /** Call when the pause menu opens: checks for the server and redraws. */
  menuOpened(): Promise<void>;
}

/** What `createShareMenu` joins, so tests can stand in for any of it. */
export interface ShareMenuParts {
  sharing: Sharing;
  createPanel: (setOn: (on: boolean) => void) => (view: ShareView) => void;
  /** The window: hears other tabs (`storage`) and its own return (`pageshow`). */
  page: Pick<EventTarget, 'addEventListener'>;
}

/** Joins the choice, the switch and the other tabs. */
export function createShareMenu({ sharing, createPanel, page }: ShareMenuParts): ShareMenu {
  const show = () => {
    if (sharing.isOn()) {
      // Shown even without a server, so it can always be turned off.
      draw('on');
    } else {
      draw(sharing.serverFound() ? 'off' : 'hidden');
    }
  };
  const draw = createPanel((on) => {
    sharing.setOn(on);
    show();
  });
  const follow = (key: string | null) => {
    sharing.storageChanged(key);
    show();
  };
  page.addEventListener('storage', (event) => follow((event as StorageEvent).key));
  // A page restored from the back/forward cache may have missed a `storage` event.
  page.addEventListener('pageshow', (event) => {
    if ((event as PageTransitionEvent).persisted) {
      follow(null);
    }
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
      await sharing.checkServer();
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
    page: window,
  });
}

// The sharing section of the pause menu (index.html `#sharing`): one switch and the sentence
// saying what it sends. It stores and sends nothing itself.
import { requireElement, setText } from '../shared/dom.ts';
import { SHARING_SENTENCE } from './share-text.ts';

/** `hidden`: there is no server and sharing is off, so there is nothing to choose. */
export type ShareView = 'hidden' | 'off' | 'on';

/** Wires the section in index.html. Returns the function that draws it. */
export function createSharePanel(setOn: (on: boolean) => void): (view: ShareView) => void {
  const section = requireElement('sharing');
  const toggle = requireElement('share-switch');
  const state = requireElement('share-state');
  requireElement('share-sentence').textContent = SHARING_SENTENCE;
  toggle.addEventListener('click', () => setOn(toggle.getAttribute('aria-checked') !== 'true'));
  return (view) => {
    const losesFocus = view === 'hidden' && section.contains(document.activeElement);
    section.hidden = view === 'hidden';
    toggle.setAttribute('aria-checked', String(view === 'on'));
    setText(state, view === 'on' ? 'On' : 'Off');
    // Keep focus inside the pause dialog when the focused switch goes away.
    if (losesFocus) {
      section.closest<HTMLElement>('[role="dialog"]')?.focus();
    }
  };
}

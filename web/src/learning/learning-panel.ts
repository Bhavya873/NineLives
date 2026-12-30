// The learning section of the pause menu (index.html `#learning`): draws a `PanelState` and
// asks before resetting the AI or deleting crashes. It stores and sends nothing itself.
import { requireElement, setText } from '../shared/dom.ts';
import type { PanelState, PracticeState } from './panel-state.ts';
import {
  CONFIRMATIONS,
  type ConfirmKind,
  crashCountText,
  NOTICES,
  practiceText,
  scoreText,
  SHARING_SENTENCE,
  verdictText,
} from './panel-text.ts';

/** What the buttons do. Reset and delete resolve to false when they fail. */
export interface PanelActions {
  reset(): Promise<boolean>;
  delete(): Promise<boolean>;
  setSharing(on: boolean): void;
}

/** The drawn section. */
export interface LearningPanel {
  render(state: PanelState): void;
  /** Closes an open confirmation; false when none was open. */
  cancelConfirm(): boolean;
  /** Forgets the open confirmation and the last notice (the menu closed). */
  clear(): void;
}

function button(id: string): HTMLButtonElement {
  return requireElement(id) as HTMLButtonElement;
}

function findElements() {
  return {
    count: requireElement('learning-count'),
    practice: requireElement('learning-practice'),
    status: requireElement('learning-status'),
    test: requireElement('learning-test'),
    before: requireElement('learning-before'),
    after: requireElement('learning-after'),
    verdict: requireElement('learning-verdict'),
    actions: requireElement('learning-actions'),
    triggers: { reset: button('learning-reset'), delete: button('learning-delete') },
    confirm: requireElement('learning-confirm'),
    question: requireElement('learning-question'),
    yes: button('learning-yes'),
    no: button('learning-no'),
    notice: requireElement('learning-notice'),
    sharing: requireElement('learning-sharing'),
    share: button('learning-share'),
    shareState: requireElement('learning-share-state'),
    sentence: requireElement('learning-sentence'),
  };
}

type Elements = ReturnType<typeof findElements>;

/** The "are you sure?" step in front of reset and delete. */
function createConfirmation(elements: Elements, actions: PanelActions) {
  let confirming: ConfirmKind | null = null;
  const close = () => {
    const closed = confirming;
    confirming = null;
    elements.confirm.hidden = true;
    elements.actions.hidden = false;
    return closed;
  };
  const ask = (kind: ConfirmKind) => {
    const words = CONFIRMATIONS[kind];
    confirming = kind;
    setText(elements.question, words.question);
    setText(elements.yes, words.yes);
    setText(elements.no, words.no);
    setText(elements.notice, '');
    elements.actions.hidden = true;
    elements.confirm.hidden = false;
    // The safe answer has the focus, so a second Enter or A changes nothing.
    elements.no.focus();
  };
  const cancel = () => {
    const kind = close();
    if (kind) {
      elements.triggers[kind].focus();
    }
    return kind !== null;
  };
  const accept = async () => {
    const kind = close();
    if (!kind) {
      return;
    }
    const worked = await actions[kind]();
    setText(elements.notice, NOTICES[kind][worked ? 'done' : 'failed']);
    focusAfter(elements, kind);
  };
  return { ask, cancel, accept, close };
}

/** Wires the section in index.html to `actions`. */
export function createLearningPanel(actions: PanelActions): LearningPanel {
  const elements = findElements();
  const confirmation = createConfirmation(elements, actions);
  elements.sentence.textContent = SHARING_SENTENCE;
  elements.triggers.reset.addEventListener('click', () => confirmation.ask('reset'));
  elements.triggers.delete.addEventListener('click', () => confirmation.ask('delete'));
  elements.no.addEventListener('click', confirmation.cancel);
  elements.yes.addEventListener('click', () => void confirmation.accept());
  elements.share.addEventListener('click', () => {
    actions.setSharing(elements.share.getAttribute('aria-checked') !== 'true');
  });
  return {
    render: (state) => render(elements, state),
    cancelConfirm: confirmation.cancel,
    clear() {
      confirmation.close();
      setText(elements.notice, '');
    },
  };
}

/** The used button may now be disabled or hidden: move focus to one that is not. */
function focusAfter(elements: Elements, used: ConfirmKind): void {
  const { triggers, share } = elements;
  const next = [triggers[used], triggers.reset, triggers.delete, share].find(
    (candidate) => !candidate.disabled && candidate.getClientRects().length > 0,
  );
  next?.focus();
}

function render(elements: Elements, state: PanelState): void {
  setText(elements.count, crashCountText(state.savedCrashes));
  elements.triggers.delete.disabled =
    typeof state.savedCrashes !== 'number' || state.savedCrashes === 0;
  renderPractice(elements, state.practice);
  elements.sharing.hidden = state.sharing === 'hidden';
  elements.share.setAttribute('aria-checked', String(state.sharing === 'on'));
  setText(elements.shareState, state.sharing === 'on' ? 'On' : 'Off');
}

function renderPractice(elements: Elements, practice: PracticeState): void {
  elements.practice.hidden = practice.kind === 'off';
  elements.triggers.reset.hidden = practice.kind === 'off';
  if (practice.kind === 'off') {
    return;
  }
  elements.triggers.reset.disabled = !practice.policyChanged;
  setText(elements.status, practiceText(practice));
  const { test } = practice;
  elements.test.hidden = test === null;
  if (test) {
    setText(elements.before, scoreText(test.savesBefore, test));
    setText(elements.after, scoreText(test.savesAfter, test));
    setText(elements.verdict, verdictText(test));
  }
}

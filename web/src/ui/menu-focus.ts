// Gamepad navigation of a menu: the d-pad or stick moves the focus between its controls and A
// presses the focused one, so a pad reaches everything Tab and Enter do.

/** The controls that can take focus right now, in page order. */
function controls(menu: HTMLElement): HTMLElement[] {
  return Array.from(menu.querySelectorAll<HTMLElement>('a[href], button:not(:disabled)')).filter(
    (element) => element.getClientRects().length > 0,
  );
}

/** Moves focus `step` controls along, wrapping at the ends. */
export function moveFocus(menu: HTMLElement, step: 1 | -1): void {
  const all = controls(menu);
  const at = all.indexOf(document.activeElement as HTMLElement);
  const from = at < 0 && step < 0 ? 0 : at;
  // `focusVisible` draws the ring even if a mouse was used last.
  const options: FocusOptions & { focusVisible: boolean } = { focusVisible: true };
  all[(from + step + all.length) % all.length]?.focus(options);
}

/** Presses the focused control; with none focused, focuses the first. */
export function pressFocused(menu: HTMLElement): void {
  const focused = controls(menu).find((element) => element === document.activeElement);
  if (focused) {
    focused.click();
  } else {
    moveFocus(menu, 1);
  }
}

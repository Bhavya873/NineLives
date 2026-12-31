/** A colour of the page's light or dark theme (runs.css), for canvas drawing. */
export function cssColour(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

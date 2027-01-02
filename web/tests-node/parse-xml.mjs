// Node has no DOMParser: this reads enough XML for the generated URDFs, for the tests.

/** The root element of `source`. */
export function parseXml(source) {
  const root = { children: [] };
  const open = [root];
  const tags = source.replace(/<!--[\s\S]*?-->|<\?[\s\S]*?\?>/g, '');
  for (const [, closing, tagName, attributes, empty] of tags.matchAll(
    /<(\/?)([\w:]+)([^<>]*?)(\/?)>/g,
  )) {
    if (closing) {
      open.pop();
      continue;
    }
    const values = new Map(
      [...attributes.matchAll(/(\w+)="([^"]*)"/g)].map(([, name, value]) => [name, value]),
    );
    const element = { tagName, children: [], getAttribute: (name) => values.get(name) ?? null };
    open.at(-1).children.push(element);
    if (!empty) open.push(element);
  }
  return root.children[0];
}

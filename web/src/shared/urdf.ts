// The parts of a URDF the pages draw: collision shapes, joints, their travel and frames.

/** What is read of an XML element; a browser's `Element` is one. */
export interface XmlElement {
  readonly tagName: string;
  readonly children: ArrayLike<XmlElement>;
  getAttribute(name: string): string | null;
}

export type Vector = [number, number, number];

export interface Origin {
  xyz: Vector;
  rpy: Vector;
}

export type Shape = { origin: Origin } & (
  { kind: 'box'; size: Vector } | { kind: 'cylinder'; radius: number; length: number }
);

export interface Joint {
  name: string;
  type: 'fixed' | 'prismatic' | 'revolute' | 'continuous';
  parent: string;
  child: string;
  origin: Origin;
  axis: Vector;
  /** How far the joint moves, in rad or m; null if the URDF gives no limit. */
  limit: { lower: number; upper: number } | null;
}

export interface Urdf {
  /** Each link's collision shapes; a frame has none. */
  links: Map<string, Shape[]>;
  joints: Joint[];
}

const JOINT_TYPES: readonly string[] = ['fixed', 'prismatic', 'revolute', 'continuous'];

const childrenOf = (element: XmlElement, tag: string): XmlElement[] =>
  Array.from(element.children).filter((child) => child.tagName === tag);

function child(element: XmlElement, tag: string): XmlElement {
  const [found] = childrenOf(element, tag);
  if (!found) throw new Error(`The URDF has a <${element.tagName}> without <${tag}>`);
  return found;
}

function attribute(element: XmlElement, name: string): string {
  const value = element.getAttribute(name);
  if (value === null) throw new Error(`The URDF has a <${element.tagName}> without ${name}`);
  return value;
}

function numbers(value: string, count: number): number[] {
  const parsed = value.trim().split(/\s+/).map(Number);
  if (parsed.length !== count || !parsed.every(Number.isFinite)) {
    throw new Error(`The URDF has "${value}" where it needs ${count} numbers`);
  }
  return parsed;
}

const vector = (value: string): Vector => numbers(value, 3) as Vector;

function origin(element: XmlElement): Origin {
  const [found] = childrenOf(element, 'origin');
  return {
    xyz: vector(found?.getAttribute('xyz') ?? '0 0 0'),
    rpy: vector(found?.getAttribute('rpy') ?? '0 0 0'),
  };
}

function shape(collision: XmlElement): Shape {
  const geometry = child(collision, 'geometry');
  const [box] = childrenOf(geometry, 'box');
  if (box) return { kind: 'box', origin: origin(collision), size: vector(attribute(box, 'size')) };
  const cylinder = child(geometry, 'cylinder');
  return {
    kind: 'cylinder',
    origin: origin(collision),
    radius: numbers(attribute(cylinder, 'radius'), 1)[0]!,
    length: numbers(attribute(cylinder, 'length'), 1)[0]!,
  };
}

function limit(element: XmlElement): Joint['limit'] {
  const [found] = childrenOf(element, 'limit');
  if (!found) return null;
  // URDF reads a bound that is left out as 0.
  const bound = (name: string) => numbers(found.getAttribute(name) ?? '0', 1)[0]!;
  return { lower: bound('lower'), upper: bound('upper') };
}

function joint(element: XmlElement): Joint {
  const type = attribute(element, 'type');
  if (!JOINT_TYPES.includes(type)) throw new Error(`The URDF has a ${type} joint`);
  const [axis] = childrenOf(element, 'axis');
  return {
    name: attribute(element, 'name'),
    type: type as Joint['type'],
    parent: attribute(child(element, 'parent'), 'link'),
    child: attribute(child(element, 'child'), 'link'),
    origin: origin(element),
    axis: vector(axis?.getAttribute('xyz') ?? '1 0 0'),
    limit: limit(element),
  };
}

export function readUrdf(robot: XmlElement): Urdf {
  if (robot.tagName !== 'robot') throw new Error('The URDF has no <robot>');
  const links = new Map(
    childrenOf(robot, 'link').map((link) => [
      attribute(link, 'name'),
      childrenOf(link, 'collision').map(shape),
    ]),
  );
  return { links, joints: childrenOf(robot, 'joint').map(joint) };
}

/** Reads a URDF from its text, with the browser's XML parser. */
export function parseUrdf(xml: string): Urdf {
  return readUrdf(new DOMParser().parseFromString(xml, 'application/xml').documentElement);
}

import { checkName, type EntityId } from "./fields.ts";
import { compareKeys, freezeJson, type Json } from "./json.ts";
import { type Activity, checkActivity, DEPTH, type Node, type Stored, type World } from "./world.ts";

type Table<V> = { readonly [key: string]: V };

export type RawGameState = {
  readonly seed: string;
  readonly clock: number;
  readonly sub: number;
  readonly playerId: EntityId;
  readonly actors: readonly EntityId[];
  readonly actions: Table<Activity>;
  readonly globals: Table<Json>;
  readonly entities: Table<Table<Json>>;
  readonly globalMaps: Table<Table<Json>>;
  readonly entityMaps: Table<Table<Table<Json>>>;
};

const SECTIONS = {
  globals: "globalField",
  entities: "entityField",
  globalMaps: "globalMap",
  entityMaps: "entityMap",
} as const satisfies Table<Stored["kind"]>;

type Section = keyof typeof SECTIONS;

const TOP = ["seed", "clock", "sub", "playerId", "actors", "actions", ...Object.keys(SECTIONS)];
const U64_MAX = (1n << 64n) - 1n;

function plain(node: Node | Json): Json {
  if (!(node instanceof Map)) return node;
  const sorted = [...node].sort((a, b) => compareKeys(a[0], b[0]));
  return Object.fromEntries(sorted.map(([key, child]) => [key, plain(child)]));
}

export function exportWorld(world: World): RawGameState {
  for (const [who, act] of world.actions) {
    if (act.start > world.clock || act.end <= world.clock) {
      throw new Error(`cannot export state while ${who} has an unsettled due action at clock ${world.clock}`);
    }
  }
  const sections: { [name: string]: { [id: string]: Json } } = {};
  for (const name of Object.keys(SECTIONS)) sections[name] = {};
  const sectionOf = Object.fromEntries(Object.entries(SECTIONS).map(([name, kind]) => [kind, name]));
  for (const [id, node] of [...world.tables].sort((a, b) => compareKeys(a[0], b[0]))) {
    const kind = world.registry.get(id)?.kind as Stored["kind"];
    (sections[sectionOf[kind] as Section] as { [key: string]: Json })[id] = plain(node);
  }
  return freezeJson({
    seed: world.seed.toString(),
    clock: world.clock,
    sub: world.sub,
    playerId: world.playerId,
    actors: [...world.actorList()],
    actions: plain(new Map(world.actions)),
    ...sections,
  } as Json) as RawGameState;
}

function fail(path: string, why: string): never {
  throw new TypeError(`raw state ${path}: ${why}`);
}

function record(value: Json | undefined, path: string): [string, Json][] {
  if (typeof value !== "object" || value === null || Array.isArray(value)) fail(path, "must be an object");
  const out = Object.entries(value as Table<Json>);
  for (const [key] of out) checkName(key, `${path} key`);
  return out;
}

function count(value: Json | undefined, path: string): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0)
    fail(path, "must be a non-negative integer");
  return value;
}

function tree(value: Json, depth: number, path: string): Node | Json | undefined {
  if (depth === 0) return value;
  const node: Node = new Map();
  for (const [key, child] of record(value, path)) {
    const inner = tree(child, depth - 1, `${path}.${key}`);
    if (inner !== undefined) node.set(key, inner);
  }
  return node.size === 0 ? undefined : node;
}

export function restoreWorld(world: World, input: Json): void {
  const raw = Object.fromEntries(record(freezeJson(input), "$"));
  if (Object.keys(raw).length !== TOP.length || !TOP.every((key) => Object.hasOwn(raw, key))) {
    fail("$", `needs exactly ${TOP.join(", ")}`);
  }
  const seedText = raw.seed;
  if (typeof seedText !== "string" || !/^(0|[1-9][0-9]*)$/.test(seedText) || BigInt(seedText) > U64_MAX) {
    fail("seed", "must be a decimal u64 string");
  }
  const clock = count(raw.clock, "clock");
  const sub = count(raw.sub, "sub");
  if (raw.playerId !== world.playerId) fail("playerId", `must be ${world.playerId}`);
  const actors = raw.actors;
  if (!Array.isArray(actors)) fail("actors", "must be an array");
  actors.forEach((who, i) => {
    if (typeof who !== "string" || who.length === 0) fail(`actors[${i}]`, "must be a non-empty string");
    if (i > 0 && compareKeys(actors[i - 1] as string, who) >= 0) fail("actors", "must be sorted and unique");
  });
  if (!actors.includes(world.playerId)) fail("actors", "must include the player");
  const actions = new Map<EntityId, Activity>();
  for (const [who, value] of record(raw.actions, "actions")) {
    if (!actors.includes(who)) fail(`actions.${who}`, "is not an actor");
    const activity = checkActivity(value as Activity);
    if (activity.start > clock || activity.end <= clock) fail(`actions.${who}`, "must span the clock");
    actions.set(who, activity);
  }
  const tables: Node = new Map();
  for (const [name, kind] of Object.entries(SECTIONS)) {
    for (const [id, value] of record(raw[name], name)) {
      const target = world.registry.get(id);
      if (target?.kind !== kind) fail(name, `${id} is not a registered ${kind}`);
      const node = tree(value, DEPTH[kind], `${name}.${id}`);
      if (node !== undefined) tables.set(id, node);
    }
  }
  world.seed = BigInt(seedText);
  world.clock = clock;
  world.sub = sub;
  world.replaceActors(actors as EntityId[]);
  world.actions = actions;
  world.tables = tables;
  world.journal = new Map();
  world.interrupted = [];
}

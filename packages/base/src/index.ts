declare const POINT_TYPE: unique symbol;
const POINT: unique symbol = Symbol("Point");
const CONTRIBUTION: unique symbol = Symbol("Contribution");

interface AnyPoint {
  readonly [POINT]: true;
  readonly id: string;
}

export interface Point<T> {
  readonly [POINT]: true;
  readonly [POINT_TYPE]?: (value: T) => T;
  readonly id: string;
}

export interface Contribution<out T = unknown> {
  readonly [CONTRIBUTION]: true;
  readonly point: AnyPoint;
  readonly key: string;
  readonly value: T;
}

export interface PluginDef {
  readonly id: string;
  readonly requires?: readonly PluginDef[];
  readonly contributions?: readonly Contribution[];
}

export interface OwnedContribution<out T = unknown> {
  readonly owner: string;
  readonly key: string;
  readonly value: T;
}

export interface Assembly {
  readonly plugins: readonly PluginDef[];
  entries<T>(point: Point<T>): readonly (readonly [key: string, value: T])[];
  contributions<T>(point: Point<T>): readonly OwnedContribution<T>[];
  get<T>(point: Point<T>, key: string): T | undefined;
}

interface PointTable {
  readonly byKey: Map<string, OwnedContribution>;
  readonly contributions: OwnedContribution[];
  readonly entries: (readonly [key: string, value: unknown])[];
}

const PLUGIN_ID_RE = /^[a-z][a-z0-9_]*$/;
const EMPTY_ENTRIES: readonly (readonly [key: string, value: unknown])[] = Object.freeze([]);
const EMPTY_CONTRIBUTIONS: readonly OwnedContribution[] = Object.freeze([]);

function assertNonEmptyToken(value: string, label: string): void {
  if (typeof value !== "string" || value.length === 0 || value.trim() !== value) {
    throw new Error(`Invalid ${label}: expected a non-empty trimmed string`);
  }
}

function assertPluginId(id: string): void {
  if (typeof id !== "string" || !PLUGIN_ID_RE.test(id)) {
    throw new Error(`Invalid plugin id "${String(id)}": must match ${PLUGIN_ID_RE.source}`);
  }
}

function assertPoint(point: AnyPoint): void {
  if (typeof point !== "object" || point === null || point[POINT] !== true) {
    throw new Error("Invalid point: must be created with definePoint()");
  }
  assertNonEmptyToken(point.id, "point id");
}

function assertContribution(contrib: Contribution): void {
  if (typeof contrib !== "object" || contrib === null || contrib[CONTRIBUTION] !== true) {
    throw new Error("Invalid contribution: must be created with contribute()");
  }
  assertPoint(contrib.point);
  assertNonEmptyToken(contrib.key, `contribution key on point "${contrib.point.id}"`);
}

export function definePoint<T>(id: string): Point<T> {
  assertNonEmptyToken(id, "point id");
  return Object.freeze({ [POINT]: true as const, id });
}

export function contribute<T>(point: Point<T>, key: string, value: NoInfer<T>): Contribution<T> {
  assertPoint(point);
  assertNonEmptyToken(key, `contribution key on point "${point.id}"`);
  return Object.freeze({ [CONTRIBUTION]: true as const, point, key, value });
}

export function definePlugin(def: PluginDef): PluginDef {
  assertPluginId(def.id);
  const requires = Object.freeze([...(def.requires ?? [])]);
  const contributions = def.contributions ?? [];
  for (const contrib of contributions) {
    assertContribution(contrib);
  }
  return Object.freeze({ id: def.id, requires, contributions: Object.freeze([...contributions]) });
}

export function assemble(enabled: readonly PluginDef[]): Assembly {
  const enabledSet = new Set<PluginDef>();
  const pluginsById = new Map<string, PluginDef>();

  for (const plugin of enabled) {
    assertPluginId(plugin.id);
    if (pluginsById.has(plugin.id)) {
      throw new Error(`Duplicate plugin id "${plugin.id}"`);
    }
    pluginsById.set(plugin.id, plugin);
    enabledSet.add(plugin);
  }

  const ordered: PluginDef[] = [];
  const visitState = new Map<PluginDef, 1 | 2>();

  function visit(plugin: PluginDef, stack: PluginDef[]): void {
    const state = visitState.get(plugin);
    if (state === 2) return;
    if (state === 1) {
      const cyclePath = [...stack.slice(stack.indexOf(plugin)), plugin].map((p) => p.id).join(" -> ");
      throw new Error(`Circular plugin dependency: ${cyclePath}`);
    }
    visitState.set(plugin, 1);
    stack.push(plugin);
    for (const req of plugin.requires ?? []) {
      if (!enabledSet.has(req)) {
        const detail = pluginsById.has(req.id)
          ? `different plugin instance than enabled "${req.id}"`
          : `plugin "${req.id}" is not enabled`;
        throw new Error(`Plugin "${plugin.id}" requires "${req.id}", but ${detail}`);
      }
      visit(req, stack);
    }
    stack.pop();
    visitState.set(plugin, 2);
    ordered.push(plugin);
  }

  for (const plugin of enabled) {
    visit(plugin, []);
  }

  const pointsById = new Map<string, { readonly point: AnyPoint; readonly owner: string }>();
  const tables = new Map<AnyPoint, PointTable>();

  for (const plugin of ordered) {
    for (const contrib of plugin.contributions ?? []) {
      assertContribution(contrib);

      const existingPoint = pointsById.get(contrib.point.id);
      if (existingPoint === undefined) {
        pointsById.set(contrib.point.id, { point: contrib.point, owner: plugin.id });
      } else if (existingPoint.point !== contrib.point) {
        throw new Error(
          `Duplicate point id "${contrib.point.id}" used by distinct Point objects in plugins "${existingPoint.owner}" and "${plugin.id}"`,
        );
      }

      let table = tables.get(contrib.point);
      if (table === undefined) {
        table = { byKey: new Map(), contributions: [], entries: [] };
        tables.set(contrib.point, table);
      }

      const prev = table.byKey.get(contrib.key);
      if (prev !== undefined) {
        throw new Error(
          `Duplicate key "${contrib.key}" for point "${contrib.point.id}" contributed by plugins "${prev.owner}" and "${plugin.id}"`,
        );
      }

      const owned = Object.freeze({ owner: plugin.id, key: contrib.key, value: contrib.value });
      table.byKey.set(contrib.key, owned);
      table.contributions.push(owned);
      table.entries.push(Object.freeze([contrib.key, contrib.value] as const));
    }
  }

  for (const table of tables.values()) {
    Object.freeze(table.contributions);
    Object.freeze(table.entries);
  }

  const frozenPlugins = Object.freeze(ordered);

  return Object.freeze({
    plugins: frozenPlugins,
    entries<T>(point: Point<T>): readonly (readonly [key: string, value: T])[] {
      return (tables.get(point)?.entries ?? EMPTY_ENTRIES) as readonly (readonly [key: string, value: T])[];
    },
    contributions<T>(point: Point<T>): readonly OwnedContribution<T>[] {
      return (tables.get(point)?.contributions ?? EMPTY_CONTRIBUTIONS) as readonly OwnedContribution<T>[];
    },
    get<T>(point: Point<T>, key: string): T | undefined {
      return tables.get(point)?.byKey.get(key)?.value as T | undefined;
    },
  });
}

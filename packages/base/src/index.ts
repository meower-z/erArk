declare const POINT: unique symbol;

export interface Point<T> {
  readonly id: string;
  readonly [POINT]?: (value: T) => T;
}

export interface PointRef<out T = unknown> {
  readonly id: string;
  readonly [POINT]?: (value: never) => T;
}

export interface Contribution<T = unknown> {
  readonly point: PointRef<T>;
  readonly key: string;
  readonly value: T;
}

export interface PluginDef {
  readonly id: string;
  readonly requires?: readonly PluginDef[];
  readonly contributions?: readonly Contribution[];
}

export interface Assembly {
  readonly plugins: readonly PluginDef[];
  entries<T>(point: Point<T>): readonly (readonly [key: string, value: T])[];
  get<T>(point: Point<T>, key: string): T | undefined;
}

interface FrozenPointTable {
  readonly entries: readonly (readonly [key: string, value: unknown])[];
  readonly lookup: Map<string, unknown>;
}

const PLUGIN_ID_RE = /^[a-z][a-z0-9_]*$/;
const EMPTY_ENTRIES: readonly (readonly [key: string, value: unknown])[] = Object.freeze([]);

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

function assertContribution(point: PointRef, key: string): void {
  assertNonEmptyToken(point.id, "point id");
  assertNonEmptyToken(key, `contribution key on point "${point.id}"`);
}

function freezeContribution<T>(contribution: Contribution<T>): Contribution<T> {
  assertContribution(contribution.point, contribution.key);
  return Object.isFrozen(contribution)
    ? contribution
    : Object.freeze({ point: contribution.point, key: contribution.key, value: contribution.value });
}

export function definePoint<T>(id: string): Point<T> {
  assertNonEmptyToken(id, "point id");
  return Object.freeze({ id });
}

export function contribute<T>(point: Point<T>, key: string, value: NoInfer<T>): Contribution<T> {
  assertContribution(point, key);
  return Object.freeze({ point, key, value });
}

export function definePlugin(def: PluginDef): PluginDef {
  assertPluginId(def.id);
  const requires = Object.freeze([...(def.requires ?? [])]);
  const contributions = Object.freeze((def.contributions ?? []).map(freezeContribution));
  return Object.freeze({ id: def.id, requires, contributions });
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

  const pointsById = new Map<string, { readonly point: PointRef; readonly owner: string }>();
  const tables = new Map<
    PointRef,
    {
      readonly owners: Map<string, string>;
      readonly lookup: Map<string, unknown>;
      readonly entries: (readonly [key: string, value: unknown])[];
    }
  >();

  for (const plugin of ordered) {
    for (const contrib of plugin.contributions ?? []) {
      assertContribution(contrib.point, contrib.key);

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
        table = { owners: new Map(), lookup: new Map(), entries: [] };
        tables.set(contrib.point, table);
      }

      const prevOwner = table.owners.get(contrib.key);
      if (prevOwner !== undefined) {
        throw new Error(
          `Duplicate key "${contrib.key}" for point "${contrib.point.id}" contributed by plugins "${prevOwner}" and "${plugin.id}"`,
        );
      }

      table.owners.set(contrib.key, plugin.id);
      table.lookup.set(contrib.key, contrib.value);
      table.entries.push(Object.freeze([contrib.key, contrib.value] as const));
    }
  }

  const byPoint = new Map<PointRef, FrozenPointTable>();
  for (const [point, table] of tables) {
    byPoint.set(point, { entries: Object.freeze(table.entries), lookup: table.lookup });
  }

  const frozenPlugins = Object.freeze(ordered);

  return Object.freeze({
    plugins: frozenPlugins,
    entries<T>(point: Point<T>): readonly (readonly [key: string, value: T])[] {
      return (byPoint.get(point)?.entries ?? EMPTY_ENTRIES) as readonly (readonly [key: string, value: T])[];
    },
    get<T>(point: Point<T>, key: string): T | undefined {
      return byPoint.get(point)?.lookup.get(key) as T | undefined;
    },
  });
}

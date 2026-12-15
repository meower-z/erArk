import {
  type ActionDef,
  createKernel,
  type DirtyChange,
  defineIndex,
  entityField,
  entityMap,
  globalField,
  globalMap,
  type InitHook,
  type Json,
  type KernelSpec,
  WATCH_ACTIONS,
  WATCH_CLOCK,
  WATCH_ROSTER,
  type WatchTarget,
  type WriteHandle,
} from "@erark/kernel";

export const LOCATION = entityField<string>("world.location", "office");
export const FAVOR = entityField<number>("favor.value", 0);
export const DAY = globalField<number>("world.day", 1);
export const NOTES = globalMap<{ text: string }>("world.notes");
export const BAG = entityMap<number>("items.bag");

export const calls = { rooms: 0, counts: 0, busy: 0 };

export const ROOMS = defineIndex<{ readonly [room: string]: readonly string[] }>({
  id: "world.rooms",
  owner: "world",
  sources: [LOCATION, WATCH_ROSTER],
  build(v) {
    calls.rooms++;
    const rooms: { [room: string]: string[] } = {};
    for (const who of v.actors()) {
      const room = v.getEntity(LOCATION, who);
      rooms[room] = [...(rooms[room] ?? []), who];
    }
    return rooms;
  },
});

export const COUNTS = defineIndex<{ readonly [room: string]: number }>({
  id: "world.counts",
  owner: "world",
  sources: [ROOMS],
  build(v) {
    calls.counts++;
    return Object.fromEntries(Object.entries(v.lookup(ROOMS)).map(([room, who]) => [room, who.length]));
  },
});

export const BUSY = defineIndex<readonly string[]>({
  id: "world.busy",
  owner: "world",
  sources: [WATCH_ACTIONS],
  build(v) {
    return v.actors().filter((who) => v.actionOf(who) !== undefined);
  },
  update(v, prev, changed) {
    calls.busy++;
    const next = new Set(prev);
    for (const change of changed) {
      if (change.who === undefined) continue;
      if (v.actionOf(change.who) === undefined) next.delete(change.who);
      else next.add(change.who);
    }
    return [...next].sort();
  },
});

export const WAIT: ActionDef = {
  id: "world.wait",
  owner: "world",
  duration: (_r, _who, args) => args as number,
  end() {},
};
export const MOVE: ActionDef = { id: "world.move", owner: "world", duration: () => 7, end() {} };

export function describe(changes: Iterable<DirtyChange>): string[] {
  return [...changes].map((c) => `${"id" in c.target ? c.target.id : c.target.kind}|${c.who ?? ""}|${c.key ?? ""}`);
}

export function harness(spec: Partial<KernelSpec> = {}, hooks: readonly InitHook[] = []) {
  const batches: string[][] = [];
  let triggers = 0;
  let body: ((w: WriteHandle) => void) | undefined;
  const watched: WatchTarget[] = [
    WATCH_CLOCK,
    WATCH_ROSTER,
    WATCH_ACTIONS,
    ...(spec.fields ?? []),
    ...(spec.maps ?? []),
    ...(spec.indexes ?? []),
  ];
  const probe = defineIndex<number>({
    id: "test.changes",
    owner: "test",
    sources: watched,
    build: () => 0,
    update(_v, prev, changed) {
      batches.push(describe(changed));
      return prev;
    },
  });
  const kernel = createKernel({
    playerId: "doctor",
    actions: [WAIT, MOVE],
    ...spec,
    indexes: [...(spec.indexes ?? []), probe],
    commands: [...(spec.commands ?? []), { id: "test.write", owner: "test", run: (w) => body?.(w) }],
    events: [
      ...(spec.events ?? []),
      {
        id: "test.watch",
        owner: "test",
        priority: 0,
        scope: "global",
        watch: watched,
        trigger: () => {
          triggers++;
          return false;
        },
        handle() {},
      },
    ],
  });
  kernel.setup(hooks);
  batches.length = 0;
  return {
    kernel,
    write(fn: (w: WriteHandle) => void) {
      body = fn;
      try {
        return kernel.runCommand("test.write");
      } finally {
        body = undefined;
      }
    },
    takeChanges(): string[] {
      const out = [...new Set(batches.flat())].sort();
      batches.length = 0;
      return out;
    },
    get triggers() {
      return triggers;
    },
  };
}

export function makeKernel(seed = 7n, extra: Partial<KernelSpec> = {}, hooks: readonly InitHook[] = []) {
  return harness(
    { seed, fields: [LOCATION, FAVOR, DAY], maps: [NOTES, BAG], indexes: [COUNTS, BUSY, ROOMS], ...extra },
    hooks,
  );
}

export function activity(start: number, end: number, args: Json = null) {
  return { action: "world.move", args, start, end };
}

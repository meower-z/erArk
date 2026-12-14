import {
  defineIndex,
  entityField,
  entityMap,
  globalField,
  globalMap,
  type Json,
  WATCH_ACTIONS,
  WATCH_ROSTER,
} from "@erark/kernel";
import { Store } from "../src/store.ts";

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

export function makeStore(seed = 7n): Store {
  return new Store({
    playerId: "doctor",
    seed,
    fields: [LOCATION, FAVOR, DAY],
    maps: [NOTES, BAG],
    indexes: [COUNTS, BUSY, ROOMS],
  });
}

export function activity(start: number, end: number, args: Json = null) {
  return { action: "world.move", args, start, end };
}

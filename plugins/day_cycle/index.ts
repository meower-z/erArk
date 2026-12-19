import { createHash, randomUUID } from "node:crypto";
import { type Assembly, contribute, definePlugin, definePoint, type PluginDef, type Point } from "@erark/base";
import { type Activity, globalField, type Json, type TriggerView, type WriteHandle } from "@erark/kernel";
import { locationOf, nameOf, resolveWorld, worldPlugin } from "@erark/plugin-world";
import {
  ACTIONS,
  COMMANDS,
  contributeView,
  FIELDS,
  INSTRUCTIONS,
  type Instruction,
  type LoadContext,
  NARRATE,
  NEW_GAME,
  ON_LOAD,
  ON_TURN,
  SAVE_SUMMARY,
} from "@erark/session";
import {
  DAY_CLOCK_VIEW,
  DIARY_COMMAND,
  DIARY_LABEL,
  DIARY_VIEW,
  type DiaryEntry,
  type DiaryView,
  formatDayClock,
  formatDiaryExport,
  getDayClock,
  WAIT_ACTION,
  WAIT_HOUR,
} from "./shared.ts";

export {
  DAY_CLOCK_VIEW,
  type DayClockView,
  DIARY_COMMAND,
  DIARY_LABEL,
  DIARY_VIEW,
  type DiaryEntry,
  type DiaryView,
  diaryExportFilename,
  formatDayClock,
  formatDiaryExport,
  formatDiaryTime,
  getDayClock,
} from "./shared.ts";

export const DIARY_ROOMS: Point<string> = definePoint<string>("day_cycle.diary_rooms");

type StoredDiaryEntry = DiaryEntry & {
  readonly move?: { readonly from: string; readonly to: string; readonly end: number };
};

type DiaryLogState = {
  readonly day: number;
  readonly entries: readonly StoredDiaryEntry[];
};

type ActionInstruction = Extract<Instruction, { readonly kind?: "action" }>;

const JOURNAL_ID = globalField<string>("day_cycle.journal_id", "");
const DIARY_LOG = globalField<DiaryLogState>("day_cycle.diary_log", { day: 0, entries: [] });

function inDiaryRoom(r: TriggerView, assembly: Assembly): boolean {
  if (!assembly.plugins.includes(worldPlugin)) return false;
  const roomId = locationOf(r, r.playerId);
  if (roomId.length === 0) return false;
  const startRoom = resolveWorld(assembly).playerStartRoom;
  if (startRoom.length > 0 && roomId === startRoom) return true;
  return assembly.entries(DIARY_ROOMS).some(([, id]) => id === roomId);
}

function jsonField(args: Json, key: string): string | undefined {
  if (typeof args !== "object" || args === null || Array.isArray(args)) return undefined;
  const value = (args as { readonly [k: string]: Json })[key];
  return typeof value === "string" && value.length > 0 ? value : undefined;
}

function displayActorName(r: TriggerView, assembly: Assembly, id: string): string | undefined {
  if (!assembly.plugins.includes(worldPlugin) || !r.hasActor(id)) return undefined;
  const name = nameOf(r, id).trim();
  if (name.length === 0) return undefined;
  if (name !== id) return name;
  const world = resolveWorld(assembly);
  return id === r.playerId ? world.playerName || undefined : world.characters.get(id)?.name;
}

function formatMoveText(from: string, to: string): string {
  return `${from} → ${to}`;
}

function buildDiaryEntry(
  w: WriteHandle,
  assembly: Assembly,
  instruction: ActionInstruction,
  activity: Activity,
  fromRoomId: string | undefined,
): StoredDiaryEntry | null {
  const { minuteOfDay } = getDayClock(activity.start);
  const hasWorld = assembly.plugins.includes(worldPlugin);
  if (activity.action === "world.move" && hasWorld) {
    const toId = jsonField(activity.args, "to");
    const world = resolveWorld(assembly);
    const from = fromRoomId ? world.rooms.get(fromRoomId)?.name : undefined;
    const to = toId ? world.rooms.get(toId)?.name : undefined;
    return from && to ? { minuteOfDay, text: formatMoveText(from, to), move: { from, to, end: activity.end } } : null;
  }
  const label = instruction.label.trim();
  if (label.length === 0) return null;
  const partnerId = hasWorld
    ? (jsonField(activity.args, "companion") ?? jsonField(activity.args, "target"))
    : undefined;
  const partner = partnerId && partnerId !== w.playerId ? displayActorName(w, assembly, partnerId) : undefined;
  return { minuteOfDay, text: partner ? `${label} · ${partner}` : label };
}

function recordPlayerActivity(
  w: WriteHandle,
  assembly: Assembly,
  instruction: ActionInstruction,
  activity: Activity,
  fromRoomId: string | undefined,
): void {
  const nextEntry = buildDiaryEntry(w, assembly, instruction, activity, fromRoomId);
  if (nextEntry === null) return;
  const { day } = getDayClock(activity.start);
  const stored = w.getGlobal(DIARY_LOG);
  const existing = stored.day === day ? stored.entries : [];
  const last = existing.at(-1);
  if (
    last?.move &&
    nextEntry.move &&
    last.move.end === activity.start &&
    last.move.to === nextEntry.move.from &&
    nextEntry.move.to !== last.move.from
  ) {
    const merged: StoredDiaryEntry = {
      minuteOfDay: last.minuteOfDay,
      text: formatMoveText(last.move.from, nextEntry.move.to),
      move: { from: last.move.from, to: nextEntry.move.to, end: nextEntry.move.end },
    };
    w.setGlobal(DIARY_LOG, { day, entries: [...existing.slice(0, -1), merged] });
    return;
  }
  w.setGlobal(DIARY_LOG, { day, entries: [...existing, nextEntry] });
}

function legacyJournalId(ctx: LoadContext): string {
  const digest = createHash("sha256")
    .update(JSON.stringify([ctx.slot, ctx.savedAt, ctx.now, ctx.summary]))
    .digest("hex")
    .slice(0, 32);
  return `legacy:${digest}`;
}

function buildDiaryView(r: TriggerView, assembly: Assembly): DiaryView {
  const { day } = getDayClock(r.clock);
  const stored = r.getGlobal(DIARY_LOG);
  const entries = stored.day === day ? stored.entries.map(({ minuteOfDay, text }) => ({ minuteOfDay, text })) : [];
  const playerName = displayActorName(r, assembly, r.playerId) ?? "";
  return {
    journalId: r.getGlobal(JOURNAL_ID),
    day,
    playerName,
    entries,
  };
}

export const dayCyclePlugin: PluginDef = definePlugin({
  id: "day_cycle",
  requires: [],
  contributions: [
    contribute(FIELDS, JOURNAL_ID.id, JOURNAL_ID),
    contribute(FIELDS, DIARY_LOG.id, DIARY_LOG),
    contribute(NEW_GAME, "day_cycle.journal_init", (w) => {
      w.setGlobal(JOURNAL_ID, randomUUID());
    }),
    contribute(ON_LOAD, "day_cycle.journal_init", (w, ctx) => {
      if (w.getGlobal(JOURNAL_ID).length === 0) w.setGlobal(JOURNAL_ID, legacyJournalId(ctx));
    }),
    contribute(SAVE_SUMMARY, "day_cycle.clock", (r) => formatDayClock(getDayClock(r.clock))),
    contributeView(DAY_CLOCK_VIEW, (r) => getDayClock(r.clock)),
    contributeView(DIARY_VIEW, buildDiaryView),
    contribute(ACTIONS, WAIT_ACTION, { duration: (_r, _actor, unit) => (unit === "hour" ? 60 : 5), end: () => {} }),
    contribute(COMMANDS, DIARY_COMMAND, { run: () => {} }),
    contribute(ON_TURN, "day_cycle.diary_record", {
      before(r, inst, assembly) {
        if (inst.kind === "command" || inst.action !== "world.move" || !assembly.plugins.includes(worldPlugin)) {
          return null;
        }
        return locationOf(r, r.playerId);
      },
      after(w, ctx, prepared, assembly) {
        if (ctx.instruction.kind === "command") return;
        const expected = ctx.instruction.action;
        const list = expected === "world.move" ? ctx.report.settled : ctx.report.started;
        const activity = list.find((item) => item.who === w.playerId && item.activity.action === expected)?.activity;
        if (activity === undefined) return;
        recordPlayerActivity(
          w,
          assembly,
          ctx.instruction,
          activity,
          typeof prepared === "string" ? prepared : undefined,
        );
      },
    }),
    contribute(INSTRUCTIONS, WAIT_ACTION, () => [
      { id: WAIT_ACTION, label: "等待五分钟", action: WAIT_ACTION },
      { id: WAIT_HOUR, label: "等待一个小时", action: WAIT_ACTION, args: "hour" },
    ]),
    contribute(INSTRUCTIONS, DIARY_COMMAND, (r, assembly) =>
      inDiaryRoom(r, assembly)
        ? [{ id: DIARY_COMMAND, label: DIARY_LABEL, kind: "command", command: DIARY_COMMAND }]
        : [],
    ),
    contribute(NARRATE, WAIT_ACTION, (r, ctx) => {
      if (!ctx.report.settled.some((s) => s.who === r.playerId && s.activity.action === WAIT_ACTION)) return null;
      return {
        kind: "story",
        facts: { now: ctx.afterNow, actor: r.playerId, action: WAIT_ACTION },
        notice: [{ kind: "text", text: "你在原地消磨了一会儿时间。" }],
      };
    }),
    contribute(NARRATE, DIARY_COMMAND, (r, ctx, assembly) => {
      if (ctx.instruction.kind !== "command" || ctx.instruction.command !== DIARY_COMMAND) return null;
      const text = formatDiaryExport(buildDiaryView(r, assembly), "").trimEnd();
      return {
        kind: "story",
        facts: { now: ctx.afterNow, actor: r.playerId, action: DIARY_COMMAND },
        notice: [{ kind: "text", text }],
      };
    }),
  ],
});

export default dayCyclePlugin;

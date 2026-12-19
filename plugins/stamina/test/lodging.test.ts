import assert from "node:assert/strict";
import test from "node:test";
import { assemble, contribute, definePlugin } from "@erark/base";
import { dayCyclePlugin, getDayClock } from "@erark/plugin-day-cycle";
import { ROOMS, worldPlugin } from "@erark/plugin-world";
import { createSession, type Session } from "@erark/session";
import { STAMINA_ROOMS, STAMINA_VIEW, type StaminaView, staminaPlugin } from "../index.ts";

const booking = "stamina.order_hotel_room";
const sleep = "stamina.sleep";
const hour = "day_cycle.wait_1_hour";

function play() {
  const rooms = definePlugin({
    id: "fixture",
    contributions: [
      contribute(ROOMS, "fixture.inn", { id: "inn", name: "旅舍", exits: [["hall", 5]] }),
      contribute(ROOMS, "fixture.hall", {
        id: "hall",
        name: "大厅",
        exits: [
          ["inn", 5],
          ["hotel", 5],
        ],
      }),
      contribute(ROOMS, "fixture.hotel", { id: "hotel", name: "酒店", exits: [["hall", 5]] }),
      contribute(STAMINA_ROOMS, "fixture.inn", { roomId: "inn", activities: ["hotel"] }),
      contribute(STAMINA_ROOMS, "fixture.hotel", { roomId: "hotel", activities: ["hotel"] }),
    ],
  });
  const slots = new Map<string, string>();
  const session = createSession({
    assembly: assemble([worldPlugin, dayCyclePlugin, staminaPlugin, rooms]),
    saveStorage: {
      read: (slot) => slots.get(slot) ?? null,
      write: (slot, content) => void slots.set(slot, content),
      delete: (slot) => slots.delete(slot),
    },
  });
  assert.equal(session.handle({ t: "new_game" }).status, 200);
  return session;
}

function act(session: Session, choice: string, times = 1) {
  let packets = "";
  for (let i = 0; i < times; i++) {
    const result = session.handle({ t: "act", rev: session.snapshot.rev, choice });
    assert.equal(result.status, 200, choice);
    packets += JSON.stringify(result.frame.packets);
  }
  return packets;
}

function label(session: Session, id: string) {
  return session.snapshot.choices.find((choice) => choice.id === id)?.label;
}

test("a booking works at other hotels, keeps normal sleep conditions and survives manual and pre-sleep saves", () => {
  const s = play();
  assert.equal(label(s, booking), "预定房间");
  assert.match(act(s, booking), /第2天12:00/);
  assert.equal(s.snapshot.now, 0);
  assert.equal(label(s, sleep), undefined);
  assert.equal(s.handle({ t: "save", slot: "slot-1" }).status, 200);
  act(s, hour, 12);
  act(s, "world.move.hall");
  assert.equal(label(s, booking), undefined);
  assert.equal(label(s, sleep), undefined);
  act(s, "world.move.hotel");
  assert.equal(label(s, sleep), "睡觉");
  act(s, sleep);
  assert.equal(s.snapshot.now, 1440);
  assert.equal((s.snapshot.views[STAMINA_VIEW.id] as StaminaView).energy, 100);
  assert.equal(s.handle({ t: "load", slot: "auto" }).status, 200);
  assert.equal(s.snapshot.now, 730);
  act(s, sleep);
  assert.equal(s.handle({ t: "load", slot: "slot-1" }).status, 200);
  act(s, hour, 12);
  assert.equal(label(s, sleep), "睡觉");
});

test("an unbooked hotel has no bed and checking a reservation never extends it past noon", () => {
  const s = play();
  act(s, hour, 12);
  act(s, "day_cycle.wait");
  assert.equal(label(s, sleep), undefined);
  assert.match(act(s, booking), /第2天12:00/);
  act(s, hour, 16);
  assert.match(act(s, booking), /第2天12:00/);
  act(s, "day_cycle.wait", 10);
  assert.equal(label(s, sleep), "睡觉");
  assert.match(act(s, "day_cycle.wait"), /自动退房/);
  assert.equal(getDayClock(s.snapshot.now).minuteOfDay, 720);
  assert.equal(label(s, sleep), undefined);
  assert.doesNotMatch(act(s, hour), /自动退房/);
  assert.match(act(s, booking), /第3天12:00/);
  assert.equal(label(s, sleep), "睡觉");
});

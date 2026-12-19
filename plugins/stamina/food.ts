import { type Assembly, contribute } from "@erark/base";
import { globalField, type Json, type TriggerView, type WriteHandle } from "@erark/kernel";
import { getDayClock } from "@erark/plugin-day-cycle";
import { locationOf, npcsInRoom } from "@erark/plugin-world";
import { companionChoiceId } from "@erark/plugin-world/shared";
import { COMMANDS, FIELDS, INSTRUCTIONS, NARRATE, ON_TIME_ELAPSE } from "@erark/session";

export type FoodFacility = "counter" | "fridge";
type Stock = Record<FoodFacility | "bag", number>;
type Room = { has(facility: FoodFacility): boolean } | undefined;
const DAILY_PORTIONS = 3;
const FOOD = globalField<Stock>("stamina.food", { bag: 0, counter: DAILY_PORTIONS, fridge: 0 });

export function canEatPackedMeal(r: TriggerView) {
  return r.getGlobal(FOOD).bag > 0;
}

export function finishMeal(w: WriteHandle, kind: "cook" | "eat") {
  const stock = w.getGlobal(FOOD);
  w.setGlobal(FOOD, { ...stock, bag: stock.bag + (kind === "cook" ? 1 : -1) });
}

function transfer(w: WriteHandle, from: keyof Stock, to: keyof Stock, portions = 1) {
  const stock = w.getGlobal(FOOD);
  w.setGlobal(FOOD, { ...stock, [from]: stock[from] - portions, [to]: stock[to] + portions });
}

function targetOf(params: Json | undefined): string | undefined {
  if (!params || typeof params !== "object" || Array.isArray(params)) return undefined;
  return "target" in params && typeof params.target === "string" ? params.target : undefined;
}

export function foodCommands(
  facilities: (r: TriggerView, assembly: Assembly) => Room,
  canEat: (r: TriggerView) => boolean,
) {
  const commands = [
    {
      id: "stamina.buy_food",
      label: "购买食物",
      available: (stock, here) => here?.has("counter") && stock.counter > 0,
      run: (w) => transfer(w, "counter", "bag"),
      notice: ({ bag, counter }) => `你把一份便当装进食物背包。背包里有${bag}份，取餐区还剩${counter}份。`,
    },
    {
      id: "stamina.food_bag",
      label: "食物背包",
      available: ({ bag }) => bag > 0,
      run: () => {},
      notice: ({ bag }, r) => `食物背包里有${bag}份便当。${canEat(r) ? "" : "你现在还不饿。"}`,
    },
    {
      id: "stamina.put_food",
      label: "放入正常食物",
      available: ({ bag }, here) => here?.has("counter") && bag > 0,
      run: (w) => transfer(w, "bag", "counter", w.getGlobal(FOOD).bag),
      notice: ({ counter }) => `你把背包里的便当都放回了食堂取餐区。架上共有${counter}份。`,
    },
    {
      id: "stamina.fridge",
      label: "查看冰箱",
      available: ({ bag, fridge }, here) => here?.has("fridge") && (bag > 0 || fridge > 0),
      run: () => {},
      notice: ({ fridge, bag }) => `冰箱里有${fridge}份便当，背包里有${bag}份。`,
    },
    {
      id: "stamina.store_food",
      label: "放入正常食物",
      available: ({ bag }, here) => here?.has("fridge") && bag > 0,
      run: (w) => transfer(w, "bag", "fridge"),
      notice: ({ fridge, bag }) => `你把一份便当放进冰箱。冰箱里有${fridge}份，背包里还剩${bag}份。`,
    },
    {
      id: "stamina.take_food",
      label: "带走",
      available: ({ fridge }, here) => here?.has("fridge") && fridge > 0,
      run: (w) => transfer(w, "fridge", "bag"),
      notice: ({ fridge, bag }) => `你从冰箱取出一份便当。冰箱里还剩${fridge}份，背包里有${bag}份。`,
    },
  ] satisfies {
    id: string;
    label: string;
    available: (stock: Stock, here: Room) => boolean | undefined;
    run: (w: WriteHandle) => void;
    notice: (stock: Stock, r: TriggerView) => string;
  }[];
  return [
    contribute(FIELDS, FOOD.id, FOOD),
    contribute(ON_TIME_ELAPSE, FOOD.id, (w, from, to) => {
      if (getDayClock(from).day === getDayClock(to).day) return;
      const stock = w.getGlobal(FOOD);
      if (stock.counter < DAILY_PORTIONS) w.setGlobal(FOOD, { ...stock, counter: DAILY_PORTIONS });
    }),
    contribute(INSTRUCTIONS, FOOD.id, (r, assembly) => {
      const stock = r.getGlobal(FOOD);
      const here = facilities(r, assembly);
      return commands.flatMap((c) => {
        if (!c.available(stock, here)) return [];
        const base = { id: c.id, label: c.label, kind: "command" as const, command: c.id };
        if (c.id !== "stamina.food_bag") return [base];
        return [
          base,
          ...npcsInRoom(r, locationOf(r, r.playerId)).map((target) => ({
            id: companionChoiceId(c.id, target),
            label: c.label,
            kind: "command" as const,
            command: c.id,
            params: { target },
          })),
        ];
      });
    }),
    ...commands.map(({ id, run }) => contribute(COMMANDS, id, { run })),
    contribute(NARRATE, FOOD.id, (r, { instruction }) => {
      if (instruction.kind !== "command") return null;
      const command = commands.find(({ id }) => instruction.command === id);
      if (!command) return null;
      const target = targetOf(instruction.params);
      return {
        kind: "story",
        facts: { now: r.clock, actor: r.playerId, action: command.id, ...(target && { target }) },
        notice: [{ kind: "text", text: command.notice(r.getGlobal(FOOD), r) }],
      };
    }),
  ];
}

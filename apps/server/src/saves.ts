import { randomUUID } from "node:crypto";
import { lstatSync, mkdirSync, readFileSync, renameSync, rmSync, unlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { SAVE_SLOTS, type SaveSlot } from "@erark/protocol";
import type { SlotStorage } from "@erark/session";

export function createFileSlotStorage(dir: string): SlotStorage {
  function path(slot: SaveSlot): string {
    if (!SAVE_SLOTS.includes(slot)) throw new RangeError("Invalid save slot");
    return join(dir, `${slot}.json`);
  }
  return {
    read(slot) {
      const target = path(slot);
      return lstatSync(target, { throwIfNoEntry: false })?.isFile() ? readFileSync(target, "utf8") : null;
    },
    write(slot, content) {
      const target = path(slot);
      mkdirSync(dir, { recursive: true });
      const temp = `${target}.${process.pid}.${randomUUID()}`;
      try {
        writeFileSync(temp, content, { flag: "wx", flush: true });
        renameSync(temp, target);
      } catch (err) {
        rmSync(temp, { force: true });
        throw err;
      }
    },
    delete(slot) {
      const target = path(slot);
      try {
        unlinkSync(target);
        return true;
      } catch (err) {
        if (err instanceof Error && "code" in err && err.code === "ENOENT") return false;
        throw err;
      }
    },
  };
}

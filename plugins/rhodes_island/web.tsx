import { contribute, definePlugin } from "@erark/base";
import {
  CHARACTER_PORTRAITS,
  ROOM_IMAGES,
  ROOM_MAPS,
  type RoomMapProps,
  worldWebPlugin,
} from "@erark/plugin-world/web";
import { FEATURED_STORIES } from "@erark/web-kit";
import { useRef, useState } from "preact/hooks";
import amiya from "./amiya.png";
import canteen from "./canteen.png";
import command from "./command.png";
import corridor from "./corridor.png";
import deck from "./deck.png";
import dorm from "./dorm.png";
import { events } from "./events.ts";
import games from "./games.png";
import garden from "./garden.png";
import greenhouse from "./greenhouse.png";
import gym from "./gym.png";
import kaltsit from "./kaltsit.png";
import lounge from "./lounge.png";
import lower from "./lower.png";
import medical from "./medical.png";
import office from "./office.png";
import { regions, rooms } from "./shared.ts";
import upper from "./upper.png";
import "./map.css";

const images: Record<string, string> = {
  canteen,
  command,
  corridor,
  deck,
  dorm,
  games,
  garden,
  greenhouse,
  gym,
  lounge,
  lower,
  medical,
  office,
  upper,
};
const shortcuts = ["dorm", "office", "canteen", "corridor"];

function ShipMap({ roomId, waiting, destination }: RoomMapProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const current = regions.find((region) => region.rooms.some((room) => room.id === roomId));
  const [selected, select] = useState<typeof current>();
  const here = rooms.get(roomId)?.name;

  function place(id: string, details: boolean) {
    const name = rooms.get(id)?.name;
    const trip = destination(id);
    const at = roomId === id;
    return (
      <button
        key={id}
        type="button"
        disabled={waiting || !trip}
        aria-current={at ? "location" : undefined}
        aria-label={trip ? `前往${name}，约 ${trip.minutes} 分钟` : `${name}，${at ? "当前位置" : "不可直达"}`}
        onClick={() => {
          dialog.current?.close();
          trip?.go();
        }}
      >
        {name}
        {details && trip && <small>{trip.minutes}分钟</small>}
      </button>
    );
  }

  return (
    <nav class="ri-map" aria-label="地图">
      {shortcuts.map((id) => place(id, false))}
      <button
        type="button"
        class="ri-open"
        aria-haspopup="dialog"
        aria-label="打开全舰地图"
        disabled={waiting}
        onClick={() => {
          select(current);
          dialog.current?.showModal();
        }}
      >
        {!shortcuts.includes(roomId) && <strong>{here}</strong>}全舰地图
      </button>
      <dialog class="ri-atlas" ref={dialog} aria-label="罗德岛全舰地图" onClose={() => select(undefined)}>
        <header>
          <h2>罗德岛全舰地图</h2>
          <button type="button" onClick={() => dialog.current?.close()}>
            关闭
          </button>
        </header>
        {selected && (
          <>
            <section class="ri-regions" aria-label="全舰地图">
              {regions.map((region) => {
                const at = current === region;
                const closed = !region.rooms.length;
                return (
                  <button
                    key={region.key}
                    type="button"
                    style={{ gridArea: region.key }}
                    disabled={closed || (!at && !region.rooms.some((room) => destination(room.id)))}
                    aria-current={at ? "location" : undefined}
                    aria-pressed={selected === region}
                    aria-label={
                      closed ? `${region.name}，暂不开放` : at ? `${region.name}，当前所在区域` : `查看${region.name}`
                    }
                    onClick={() => select(region)}
                  >
                    <span>{region.name}</span>
                  </button>
                );
              })}
            </section>
            <section key={selected.key} class="ri-places" aria-label={selected.name}>
              <h2>{selected.name}</h2>
              {selected.rooms.map((room) => place(room.id, true))}
              {selected.closed.length > 0 && <h3>暂不开放</h3>}
              {selected.closed.map((name) => (
                <button key={name} type="button" disabled aria-label={`${name}，暂不开放`}>
                  {name}
                </button>
              ))}
            </section>
          </>
        )}
      </dialog>
    </nav>
  );
}

const map = { rooms, Panel: ShipMap };

export default definePlugin({
  id: "rhodes_island",
  requires: [worldWebPlugin],
  contributions: [
    ...Object.keys(events).map((id) => contribute(FEATURED_STORIES, id, true)),
    ...Array.from(rooms.keys(), (id) => contribute(ROOM_MAPS, id, map)),
    ...Array.from(rooms.values(), ({ id, image }) => contribute(ROOM_IMAGES, id, (image && images[image]) || corridor)),
    contribute(CHARACTER_PORTRAITS, "amiya", amiya),
    contribute(CHARACTER_PORTRAITS, "kaltsit", kaltsit),
  ],
});

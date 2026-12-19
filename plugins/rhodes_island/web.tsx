import { contribute, definePlugin } from "@erark/base";
import {
  CHARACTER_PORTRAITS,
  ROOM_IMAGES,
  ROOM_MAPS,
  type RoomMapProps,
  worldWebPlugin,
} from "@erark/plugin-world/web";
import { FEATURED_STORIES } from "@erark/web-kit";
import type { ComponentChildren } from "preact";
import { useLayoutEffect, useRef, useState } from "preact/hooks";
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
import { districts, type Plan, ship } from "./plans.ts";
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

function drawing(plan: Plan, pin: (id: string, label: ComponentChildren) => ComponentChildren) {
  const { src, width, height, marks } = plan;
  return (
    <div key={src} class="ri-plan" style={{ "--w": width, "--h": height }}>
      <img src={src} width={width} height={height} alt="" draggable={false} />
      {marks.map(([x, y, label, target, offset]) => {
        const name = typeof target === "object" ? target.closed : label;
        return (
          <span key={`${x}.${y}`} style={{ left: `${(100 * x) / width}%`, top: `${(100 * y) / height}%` }}>
            {typeof target === "string" ? (
              pin(target, offset ? <span style={{ "--dx": offset[0], "--dy": offset[1] }}>{label}</span> : label)
            ) : (
              <button type="button" disabled title={name} aria-label={`${name}，暂不开放`}>
                {label}
              </button>
            )}
          </span>
        );
      })}
    </div>
  );
}

function Viewport({ zoom, children }: { zoom: boolean; children: ComponentChildren }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const view = ref.current;
    if (!view || !zoom) return;
    const focus = view.querySelector("[aria-pressed=true]") ?? view.querySelector("[aria-current]");
    const pins = focus ? [focus] : [...view.querySelectorAll("button:enabled, [aria-current]")];
    if (!pins.length) return;
    const bounds = pins.map((pin) => pin.getBoundingClientRect());
    const box = view.getBoundingClientRect();
    const left = Math.min(...bounds.map((b) => b.left));
    const right = Math.max(...bounds.map((b) => b.right));
    const top = Math.min(...bounds.map((b) => b.top));
    const bottom = Math.max(...bounds.map((b) => b.bottom));
    view.scrollBy((left + right - box.left - box.right) / 2, (top + bottom - box.top - box.bottom) / 2);
  }, [zoom]);
  return (
    <div
      class="ri-viewport"
      ref={ref}
      onPointerDown={(event) => {
        if (!zoom || (event.target instanceof Element && event.target.closest("button"))) return;
        if (event.pointerType === "mouse" && event.button === 0) {
          event.currentTarget.setPointerCapture(event.pointerId);
        }
      }}
      onPointerMove={(event) => {
        if (event.pointerType === "mouse" && event.currentTarget.hasPointerCapture(event.pointerId)) {
          event.currentTarget.scrollBy(-event.movementX, -event.movementY);
        }
      }}
    >
      {children}
    </div>
  );
}

function ShipMap({ roomId, waiting, destination }: RoomMapProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const current = regions.find((region) => region.rooms.some((room) => room.id === roomId));
  const [selected, select] = useState<typeof current>();
  const [zoom, setZoom] = useState(false);
  const here = rooms.get(roomId)?.name;

  function place(id: string, label?: ComponentChildren) {
    const name = rooms.get(id)?.name;
    const trip = destination(id);
    const at = roomId === id;
    return (
      <button
        key={id}
        title={name}
        type="button"
        disabled={waiting || !trip}
        aria-current={at ? "location" : undefined}
        aria-label={trip ? `前往${name}` : `${name}，${at ? "当前位置" : "不可直达"}`}
        onClick={() => {
          dialog.current?.close();
          trip?.go();
        }}
      >
        {label ?? name}
      </button>
    );
  }

  return (
    <nav class="ri-map" aria-label="地图">
      {shortcuts.map((id) => place(id))}
      <button
        type="button"
        class="ri-open"
        aria-haspopup="dialog"
        aria-label="打开全舰地图"
        disabled={waiting}
        onClick={() => {
          select(current);
          setZoom(false);
          dialog.current?.showModal();
        }}
      >
        {!shortcuts.includes(roomId) && <strong>{here}</strong>}全舰地图
      </button>
      <dialog class="ri-atlas" ref={dialog} aria-label="罗德岛全舰地图" onClose={() => select(undefined)}>
        <header>
          <h2>罗德岛全舰地图</h2>
          <button type="button" aria-pressed={zoom} onClick={() => setZoom(!zoom)}>
            {zoom ? "缩小" : "放大"}
          </button>
          <button type="button" onClick={() => dialog.current?.close()}>
            关闭
          </button>
        </header>
        {selected && (
          <div class="ri-charts" data-zoom={zoom || undefined}>
            <section class="ri-regions" aria-label="全舰地图">
              <Viewport zoom={zoom}>
                {drawing(ship, (key, label) => {
                  const region = regions.find((area) => area.key === key);
                  if (!region) return null;
                  const at = current === region;
                  return (
                    <button
                      type="button"
                      title={region.name}
                      disabled={!at && !region.rooms.some((room) => destination(room.id))}
                      aria-current={at ? "location" : undefined}
                      aria-pressed={selected === region}
                      aria-label={at ? `${region.name}，当前所在区域` : `查看${region.name}`}
                      onClick={() => select(region)}
                    >
                      {label}
                    </button>
                  );
                })}
              </Viewport>
            </section>
            <section key={selected.key} class="ri-places" aria-label={selected.name}>
              <h2>{selected.name}</h2>
              <Viewport zoom={zoom}>{districts[selected.key]?.map((plan) => drawing(plan, place))}</Viewport>
            </section>
          </div>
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

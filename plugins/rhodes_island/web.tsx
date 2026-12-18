import { contribute, definePlugin } from "@erark/base";
import { CHARACTER_PORTRAITS, ROOM_IMAGES, ROOM_MAPS, worldWebPlugin } from "@erark/plugin-world/web";
import amiya from "./amiya.png";
import canteen from "./canteen.png";
import corridor from "./corridor.png";
import dorm from "./dorm.png";
import kaltsit from "./kaltsit.png";
import office from "./office.png";
import { rooms } from "./shared.ts";
import "./map.css";

const floor = {
  className: "ri-map",
  rooms: new Map((["corridor", ...rooms.corridor.exits] as const).map((id) => [id, rooms[id]])),
};

export default definePlugin({
  id: "rhodes_island",
  requires: [worldWebPlugin],
  contributions: [
    ...Array.from(floor.rooms.keys(), (id) => contribute(ROOM_MAPS, id, floor)),
    ...Object.entries({ dorm, corridor, office, canteen }).map(([id, src]) => contribute(ROOM_IMAGES, id, src)),
    contribute(CHARACTER_PORTRAITS, "amiya", amiya),
    contribute(CHARACTER_PORTRAITS, "kaltsit", kaltsit),
  ],
});

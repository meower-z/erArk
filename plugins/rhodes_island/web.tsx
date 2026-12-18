import { contribute, definePlugin } from "@erark/base";
import { CHARACTER_PORTRAITS, ROOM_MAPS, RoomButton, worldWebPlugin } from "@erark/plugin-world/web";
import amiya from "./amiya.png";
import kaltsit from "./kaltsit.png";
import { rooms } from "./shared.ts";
import "./map.css";

function FloorMap() {
  return (
    <div class="ri-map">
      {rooms.corridor.exits.map((id) => (
        <RoomButton key={id} id={id} name={rooms[id].name} />
      ))}
      <RoomButton id="corridor" name={rooms.corridor.name} />
    </div>
  );
}

export default definePlugin({
  id: "rhodes_island",
  requires: [worldWebPlugin],
  contributions: [
    ...Object.keys(rooms).map((id) => contribute(ROOM_MAPS, id, FloorMap)),
    contribute(CHARACTER_PORTRAITS, "amiya", amiya),
    contribute(CHARACTER_PORTRAITS, "kaltsit", kaltsit),
  ],
});

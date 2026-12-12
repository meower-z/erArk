from bisect import bisect_left
from collections.abc import Mapping
from operator import itemgetter

from Script.Config import config_def


class ClothingPool:
    def __init__(self) -> None:
        self._common: list[int] = []
        self._personal: dict[int, list[tuple[int, int]]] = {}

    def add(self, owner: int, cid: int) -> None:
        if owner == 0:
            self._common.append(cid)
        else:
            personal = self._personal.setdefault(owner, [])
            personal.append((len(self._common) + len(personal), cid))

    def count(self, adv: int) -> int:
        return len(self._common) + len(self._personal.get(adv, ()))

    def at(self, adv: int, position: int) -> int:
        personal = self._personal.get(adv, ())
        i = bisect_left(personal, position, key=itemgetter(0))
        if i < len(personal) and personal[i][0] == position:
            return personal[i][1]
        return self._common[position - i]


class ClothingChoices:
    def __init__(self, templates: Mapping[int, config_def.ClothingTem]) -> None:
        self.by_part: dict[int, list[int]] = {6: [], 9: []}
        self.underwear = {
            (part, tag): ClothingPool()
            for part in self.by_part
            for tag in (0, 1, 2)
        }
        self.socks = ClothingPool()
        for cid, cloth in templates.items():
            part = cloth.clothing_type
            if part == 10:
                self.socks.add(cloth.npc, cid)
            elif part in self.by_part:
                self.by_part[part].append(cid)
                pool = self.underwear.get((part, cloth.tag))
                if pool is not None:
                    pool.add(cloth.npc, cid)

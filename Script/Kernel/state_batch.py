"""
内核单步状态批量提交构建器
==========================
基于瞬态 MapMutation 收集单步内对角色表、角色行动、角色数据与全局数据的多条写入，
在 finish() 时一次性产出不可变 GameState，保持未触碰分支路径共享且对象同一。
"""

from collections.abc import Mapping

from immutables import MapMutation

from Script.Kernel.state import (
    JSON,
    Action,
    Character,
    Characters,
    GameState,
    MapUpdate,
    _data_only_frames,
    _frozen_key,
    _inherit_verified,
    _record_data_only_chars,
    apply_map_updates,
    frozen,
    frozen_data,
    is_persistent_map,
)


class StateBatch:
    """基于瞬态 MapMutation 的单步状态批量提交构建器，finish 时一次性产出不可变 GameState"""

    __slots__ = (
        "_base",
        "_chars_mut",
        "_data_mut",
        "_char_data_muts",
        "_char_actions",
    )

    def __init__(self, base: GameState) -> None:
        """以 base 为起点初始化空批量提交构建器"""
        self._base = base
        self._chars_mut: MapMutation[str, Character] | None = None
        self._data_mut: MapMutation[str, JSON] | None = None
        self._char_data_muts: dict[str, MapMutation[str, JSON]] = {}
        self._char_actions: dict[str, Action] = {}

    @property
    def dirty(self) -> bool:
        """当前批次是否已记录尚未提交的改动"""
        return (
            self._chars_mut is not None
            or self._data_mut is not None
            or bool(self._char_data_muts)
            or bool(self._char_actions)
        )

    def _chars(self) -> Characters | MapMutation[str, Character]:
        mut = self._chars_mut
        return mut if mut is not None else self._base.characters

    def _base_character(self, who: str) -> Character:
        src = self._chars()
        if who not in src:
            raise RuntimeError(f"{who} is not in the game")
        return src[who]

    def action_of(self, who: str) -> Action:
        """读取批次内角色 who 当前最新的行动"""
        act = self._char_actions.get(who)
        return act if act is not None else self._base_character(who).action

    def value(self, who: str | None, key: str) -> JSON:
        """读取批次内指定键当前最新的值，缺失时为 None"""
        if who is None:
            mut = self._data_mut
            return (mut if mut is not None else self._base.data).get(key)
        char_mut = self._char_data_muts.get(who)
        if char_mut is not None:
            return char_mut.get(key)
        return self._base_character(who).data.get(key)

    def set_value(self, who: str | None, key: str, new: JSON) -> None:
        """在当前批次内写入一项数据，冻结后存入"""
        fixed_key = _frozen_key(key)
        item = frozen(new)
        if who is None:
            if self._data_mut is None:
                self._data_mut = self._base.data.mutate()
            self._data_mut[fixed_key] = item
            return
        char_mut = self._char_data_muts.get(who)
        if char_mut is None:
            char_mut = self._base_character(who).data.mutate()
            self._char_data_muts[who] = char_mut
        char_mut[fixed_key] = item

    def _update_map(
        self, who: str | None, key: str, updates: MapUpdate
    ) -> tuple[str, bool, bool, tuple[str, ...]]:
        fixed_key = _frozen_key(key)
        if not updates:
            return fixed_key, False, False, ()
        current = self.value(who, fixed_key)
        was_map = is_persistent_map(current)
        updated_map, subkeys, changed = apply_map_updates(current, updates)
        if not changed:
            return fixed_key, False, was_map, ()
        if who is None:
            if self._data_mut is None:
                self._data_mut = self._base.data.mutate()
            self._data_mut[fixed_key] = updated_map
        else:
            char_mut = self._char_data_muts.get(who)
            if char_mut is None:
                char_mut = self._base_character(who).data.mutate()
                self._char_data_muts[who] = char_mut
            char_mut[fixed_key] = updated_map
        return fixed_key, True, was_map, subkeys

    def update_map(self, who: str | None, key: str, updates: MapUpdate) -> None:
        """在当前批次内以 O(k log M) 对一层持久化映射做子键增改删"""
        self._update_map(who, key, updates)

    def set_action(self, who: str, act: Action) -> None:
        """在当前批次内更新角色 who 的行动"""
        self._base_character(who)
        self._char_actions[who] = act

    def add_character(
        self, who: str, act: Action, data: Mapping[str, JSON]
    ) -> None:
        """在当前批次内加入新角色"""
        if who in self._chars():
            raise RuntimeError(f"{who} is already in the game")
        if self._chars_mut is None:
            self._chars_mut = self._base.characters.mutate()
        self._chars_mut[who] = Character(act, frozen_data(data))

    def remove_character(self, who: str) -> None:
        """在当前批次内移除角色 who"""
        self._base_character(who)
        if self._chars_mut is None:
            self._chars_mut = self._base.characters.mutate()
        del self._chars_mut[who]
        self._char_data_muts.pop(who, None)
        self._char_actions.pop(who, None)

    def finish(self) -> GameState:
        """一次性冻结所有瞬态写入并产出新的 GameState，无改动时原样返回起点状态"""
        if not self.dirty:
            return self._base
        data_only = (
            self._chars_mut is None
            and not self._char_actions
            and bool(self._char_data_muts)
        )
        touched = set(self._char_data_muts) | set(self._char_actions)
        chars_mut = self._chars_mut
        if touched:
            if chars_mut is None:
                chars_mut = self._base.characters.mutate()
            for who in touched:
                cur = chars_mut[who]
                act = self._char_actions.get(who, cur.action)
                cm = self._char_data_muts.get(who)
                data = (
                    cur.data
                    if cm is None
                    else _inherit_verified(cur.data, cm.finish())
                )
                chars_mut[who] = Character(act, data)
        chars = (
            self._base.characters if chars_mut is None else chars_mut.finish()
        )
        if data_only and _data_only_frames:
            _record_data_only_chars(self._base.characters, chars)
        data = (
            self._base.data
            if self._data_mut is None
            else _inherit_verified(self._base.data, self._data_mut.finish())
        )
        return GameState(self._base.clock, chars, data, self._base.index)

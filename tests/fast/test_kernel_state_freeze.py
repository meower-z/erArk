# -*- coding: UTF-8 -*-
"""
内核持久化映射校验与严格标量冻结测试
====================================
- 未校验的外部 immutables.Map（含从已校验 Map 直接 .set() 派生的新对象）在冻结时仍递归校验
  字符串键并冻结嵌套可变字典与列表。
- MapBatch 仅校验冻结改动键值并产出已校验持久化 Map，支持 pop 与无改原样返回，
  临时表被 GC 回收后弱引用登记表自动释放无泄漏。
- 标量冻结原样放行原生标量、将 StrEnum/IntEnum 归一化为原生 str/int，
  并拒绝任意自定义标量子类与非标量 Enum。
"""

from collections import namedtuple
from enum import Enum, IntEnum, StrEnum
from fractions import Fraction
from typing import Any
from unittest import mock

from immutables import Map

from Script.Kernel import core, state as kernel_state
from plugins import working_buffer as working
from plugins.working_buffer import _values as working_values
from tests.fast.kernel_toys import KernelTestCase, game


class _DemoStrEnum(StrEnum):
    """测试用字符串枚举"""

    TAG = "tag"


class _DemoIntEnum(IntEnum):
    """测试用整数枚举"""

    LEVEL = 3


class _PlainEnum(Enum):
    """非标量子类的普通枚举"""

    ONLY = "only"


class _MutableStr(str):
    """携带可变属性的字符串子类"""

    bag: list[int]


class _MutableInt(int):
    """携带可变属性的整数子类"""

    bag: list[int]


class _MutableFloat(float):
    """携带可变属性的浮点数子类"""

    bag: list[int]


class _MutableFraction(Fraction):
    """携带可变属性的分数子类"""

    bag: list[int]


class KernelStateFreezeTest(KernelTestCase):
    """持久化映射递归校验、MapBatch 语义与严格标量冻结测试"""

    def test_frozen_validates_and_freezes_nested_maps(self) -> None:
        """未校验嵌套 Map（含直接 .set() 派生的对象）须校验键并递归冻结可变子值"""
        state = game(0, {"0": 0})
        bad_key: Any = Map({1: "x"})
        with self.assertRaises(TypeError):
            core.with_value(state, "0", "bad", bad_key)
        bad_val: Any = Map({"ok": object()})
        with self.assertRaises(TypeError):
            core.with_value(state, "0", "bad", bad_val)
        inner_dict: dict[str, Any] = {"items": [1, 2]}
        nested: Any = Map({"a": inner_dict, "b": Map({"c": [3, 4]})})
        after = core.with_value(state, "0", "nested", nested)
        stored = core.value(after, "0", "nested")
        assert kernel_state.is_persistent_map(stored)
        self.assertTrue(kernel_state.is_persistent_map(stored["a"]))
        self.assertEqual(stored["a"]["items"], (1, 2))
        self.assertTrue(kernel_state.is_persistent_map(stored["b"]))
        self.assertEqual(stored["b"]["c"], (3, 4))
        inner_dict["items"].append(99)
        self.assertEqual(stored["a"]["items"], (1, 2))
        raw_stored: Any = stored
        with self.assertRaises(TypeError):
            untrusted_key_ext: Any = raw_stored.set(1, "oops")
            core.with_value(after, "0", "nested", untrusted_key_ext)
        untrusted_val_ext: Any = raw_stored.set("fresh", [5, 6])
        after_ext = core.with_value(after, "0", "nested", untrusted_val_ext)
        stored_ext = core.value(after_ext, "0", "nested")
        assert kernel_state.is_persistent_map(stored_ext)
        self.assertEqual(stored_ext["fresh"], (5, 6))
        self.assertTrue(kernel_state.same_map(stored_ext["b"], stored["b"]))

    def test_map_batch_updates_and_gc_releases_verified_entries(self) -> None:
        """MapBatch 校验增改键值、支持 pop 与无改原样返回，临时表回收后弱引用表自动释放"""
        batch = kernel_state.MapBatch()
        raw_entry: Any = {"x": [1, 2]}
        batch["a"] = raw_entry
        batch[_DemoStrEnum.TAG] = _DemoIntEnum.LEVEL
        built = batch.finish()
        self.assertEqual(built["a"], Map({"x": (1, 2)}))
        self.assertEqual(built["tag"], 3)
        self.assertIs(type(built["tag"]), int)
        self.assertTrue(all(type(k) is str for k in built))
        noop = kernel_state.MapBatch(built)
        self.assertIs(noop.finish(), built)
        edit = kernel_state.MapBatch(built)
        self.assertEqual(edit.pop("missing", -1), -1)
        self.assertEqual(edit.pop("tag"), 3)
        self.assertNotIn("tag", edit)
        self.assertEqual(edit.get("a"), built["a"])
        edited = edit.finish()
        self.assertNotIn("tag", edited)
        bad_batch: Any = kernel_state.MapBatch(edited)
        with self.assertRaises(TypeError):
            bad_batch[1] = "bad"
        with self.assertRaises(TypeError):
            bad_batch["bad"] = object()
        before = len(kernel_state._VERIFIED_MAPS)
        for i in range(64):
            tmp = kernel_state.MapBatch()
            tmp["i"] = i
            tmp.finish()
        self.assertLessEqual(len(kernel_state._VERIFIED_MAPS), before)

    def test_map_set_and_delete_produce_verified_maps(self) -> None:
        """map_set 与 map_delete 校验单键读写、处理缺失键原样返回并产出已校验持久化 Map"""
        raw_val: Any = [1, _DemoIntEnum.LEVEL]
        updated = kernel_state.map_set(
            kernel_state.EMPTY_DATA, _DemoStrEnum.TAG, raw_val
        )
        self.assertTrue(kernel_state._is_verified_map(updated))
        tag_val = updated["tag"]
        assert isinstance(tag_val, tuple)
        self.assertEqual(tag_val, (1, 3))
        self.assertTrue(all(type(k) is str for k in updated))
        self.assertIs(type(tag_val[1]), int)
        self.assertIs(kernel_state.map_delete(updated, "missing"), updated)
        removed = kernel_state.map_delete(updated, "tag")
        self.assertTrue(kernel_state._is_verified_map(removed))
        self.assertNotIn("tag", removed)
        bad_key: Any = 1
        with self.assertRaises(TypeError):
            kernel_state.map_set(updated, bad_key, 1)
        bad_val: Any = object()
        with self.assertRaises(TypeError):
            kernel_state.map_set(updated, "bad", bad_val)

    def test_frozen_normalizes_enums_and_rejects_mutable_subclasses(
        self,
    ) -> None:
        """标量冻结将 StrEnum/IntEnum 归一化为原生标量，并拒绝任意标量子类与普通枚举"""
        state = game(0, {"0": 0})
        after = core.with_value(
            state,
            "0",
            "enum_payload",
            {
                "mode": _DemoStrEnum.TAG,
                "level": _DemoIntEnum.LEVEL,
                _DemoStrEnum.TAG: 1,
            },
        )
        payload = core.value(after, "0", "enum_payload")
        assert kernel_state.is_persistent_map(payload)
        self.assertEqual(payload["mode"], _DemoStrEnum.TAG)
        self.assertEqual(payload["level"], _DemoIntEnum.LEVEL)
        self.assertEqual(payload["tag"], 1)
        self.assertIs(type(payload["mode"]), str)
        self.assertIs(type(payload["level"]), int)
        self.assertTrue(all(type(k) is str for k in payload))
        enum_map_in: Any = Map({_DemoStrEnum.TAG: _DemoIntEnum.LEVEL})
        after_map = core.with_value(state, "0", "enum_map", enum_map_in)
        stored_map = core.value(after_map, "0", "enum_map")
        assert kernel_state.is_persistent_map(stored_map)
        self.assertTrue(all(type(k) is str for k in stored_map))
        self.assertIs(type(stored_map["tag"]), int)
        act = core.Action(
            "0",
            core.idle.name,
            {"mode": _DemoStrEnum.TAG, "rank": _DemoIntEnum.LEVEL},
            0,
            1,
        )
        frozen_act = kernel_state.frozen_action(act)
        assert kernel_state.is_persistent_map(frozen_act.action_data)
        self.assertEqual(frozen_act.action_data["mode"], _DemoStrEnum.TAG)
        self.assertEqual(frozen_act.action_data["rank"], _DemoIntEnum.LEVEL)
        self.assertIs(type(frozen_act.action_data["mode"]), str)
        self.assertIs(type(frozen_act.action_data["rank"]), int)

        mut_str = _MutableStr("s")
        mut_str.bag = [1]
        mut_int = _MutableInt(7)
        mut_int.bag = [2]
        mut_float = _MutableFloat(1.5)
        mut_float.bag = [3]
        mut_frac = _MutableFraction(3, 2)
        mut_frac.bag = [4]
        bad_scalars: tuple[Any, ...] = (
            mut_str,
            mut_int,
            mut_float,
            mut_frac,
            _PlainEnum.ONLY,
        )
        for bad_scalar in bad_scalars:
            with self.assertRaises(TypeError):
                core.with_value(state, "0", "bad", bad_scalar)
            with self.assertRaises(TypeError):
                kernel_state.frozen_action(
                    core.Action("0", core.idle.name, bad_scalar, 0, 1)
                )
        with self.assertRaises(TypeError):
            core.with_value(state, "0", mut_str, 1)
        with self.assertRaises(TypeError):
            core.with_value(state, "0", "bad_dict_key", {mut_str: 1})
        with self.assertRaises(TypeError):
            core.with_value(state, "0", "bad_map_key", Map({mut_str: 1}))
        with mock.patch.dict(working._keys):
            working.register("test.freeze.scalar", 0)
            with working.based_on(state):
                with self.assertRaises(TypeError):
                    working.put("0", "test.freeze.scalar", mut_int)
                working.put("0", "test.freeze.scalar", _DemoIntEnum.LEVEL)
                stored_val = working.get("0", "test.freeze.scalar")
                self.assertEqual(stored_val, 3)
                self.assertIs(type(stored_val), int)

    def test_working_put_validates_and_normalizes_mapping_keys(self) -> None:
        """经 working.put 写入原子值或嵌套值映射时，均须按内核规则拒绝非法键并归一化 StrEnum 键"""
        state = game(0, {"0": 0})
        mut_str = _MutableStr("k")
        mut_str.bag = [1]
        invalid_payloads: tuple[Any, ...] = (
            {mut_str: 1},
            {mut_str: [1, 2]},
            {1: 2},
            {1: [2, 3]},
            {"outer": {mut_str: 1}},
            {"outer": {1: 2}},
        )
        with mock.patch.dict(working._keys):
            working.register("test.freeze.mapping", {})
            with working.based_on(state):
                for bad_mapping in invalid_payloads:
                    with self.assertRaises(TypeError):
                        working.put("0", "test.freeze.mapping", bad_mapping)

            atom_enum_in: Any = {_DemoStrEnum.TAG: 1, "plain": "v"}
            with working.based_on(state) as buf_atom:
                working.put("0", "test.freeze.mapping", atom_enum_in)
                buffered_atom = working.get("0", "test.freeze.mapping")
                after_atom = core.preview(state, buf_atom.effects())
            committed_atom = core.value(after_atom, "0", "test.freeze.mapping")
            for view in (buffered_atom, committed_atom):
                assert kernel_state.is_persistent_map(view)
                self.assertEqual(view["tag"], 1)
                self.assertEqual(view["plain"], "v")
                self.assertTrue(all(type(k) is str for k in view))

            nested_list: list[Any] = [1, _DemoIntEnum.LEVEL]
            nested_enum_in: Any = {
                _DemoStrEnum.TAG: nested_list,
                "inner": {_DemoStrEnum.TAG: _DemoIntEnum.LEVEL},
            }
            with working.based_on(state) as buf_nested:
                working.put("0", "test.freeze.mapping", nested_enum_in)
                buffered_nested = working.get("0", "test.freeze.mapping")
                after_nested = core.preview(state, buf_nested.effects())
            nested_list.append(99)
            committed_nested = core.value(
                after_nested, "0", "test.freeze.mapping"
            )
            for view in (buffered_nested, committed_nested):
                assert kernel_state.is_persistent_map(view)
                self.assertTrue(all(type(k) is str for k in view))
                items = view["tag"]
                assert isinstance(items, tuple)
                self.assertEqual(items, (1, 3))
                self.assertIs(type(items[1]), int)
                inner = view["inner"]
                assert kernel_state.is_persistent_map(inner)
                self.assertTrue(all(type(k) is str for k in inner))
                self.assertEqual(inner["tag"], 3)
                self.assertIs(type(inner["tag"]), int)

            plain_dict: dict[str, Any] = {"a": 1, "b": "x"}
            with working.based_on(state) as buf_plain:
                working.put("0", "test.freeze.mapping", plain_dict)
                after_plain = core.preview(state, buf_plain.effects())
            plain_dict["a"] = 999
            committed_plain = core.value(
                after_plain, "0", "test.freeze.mapping"
            )
            assert kernel_state.is_persistent_map(committed_plain)
            self.assertEqual(committed_plain["a"], 1)
            self.assertEqual(committed_plain["b"], "x")
            self.assertTrue(all(type(k) is str for k in committed_plain))

    def test_frozen_fast_paths_preserve_identity_and_normalize_subclasses(
        self,
    ) -> None:
        """已校验 Map、纯标量/已冻结元组原样保同一，嵌套可变容器与元组子类归一化，same_fast 短元组区分类型"""
        verified = kernel_state.frozen_data({"a": 1, "b": "ok"})
        self.assertIs(kernel_state.frozen(verified), verified)
        self.assertIs(kernel_state.frozen_data(verified), verified)
        self.assertIs(kernel_state.frozen({}), kernel_state.EMPTY_DATA)
        self.assertIs(kernel_state.frozen(Map()), kernel_state.EMPTY_DATA)

        atom_tuple = (1, "x", True, None, Fraction(1, 2))
        self.assertIs(kernel_state.frozen(atom_tuple), atom_tuple)

        nested_frozen_tuple = (verified, atom_tuple)
        self.assertIs(
            kernel_state.frozen(nested_frozen_tuple), nested_frozen_tuple
        )

        nested_dirty_tuple: Any = (verified, [1, 2], {"k": _DemoIntEnum.LEVEL})
        cleaned = kernel_state.frozen(nested_dirty_tuple)
        self.assertIsNot(cleaned, nested_dirty_tuple)
        self.assertEqual(cleaned, (verified, (1, 2), Map({"k": 3})))

        pair_cls = namedtuple("Pair", ("x", "y"))
        pair_val: Any = pair_cls(1, 2)
        cleaned_pair = kernel_state.frozen(pair_val)
        self.assertIs(type(cleaned_pair), tuple)
        self.assertEqual(cleaned_pair, (1, 2))

        self.assertTrue(
            working_values.same_fast(tuple([1, "a", 2]), tuple([1, "a", 2]))
        )
        self.assertFalse(
            working_values.same_fast(tuple([1, "a"]), tuple([True, "a"]))
        )
        self.assertFalse(
            working_values.same_fast(
                tuple([1, 2, 3, 4, 5]), tuple([1, 2, 3, 4, 5])
            )
        )
        self.assertFalse(working_values.same_fast(pair_cls(1, 2), (1, 2)))
        self.assertTrue(working_values.same_fast((verified,), (verified,)))
        other_map = kernel_state.frozen_data({"a": 1, "b": "ok"})
        self.assertFalse(working_values.same_fast((verified,), (other_map,)))

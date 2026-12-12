from collections import Counter
from types import SimpleNamespace

from plugins.condition_filter import (
    AttrContains,
    AttrEq,
    ConditionFilter,
    IncrementalFilter,
    Pred,
)
from tests.fast.base import FastTestCase


class _Snapshot:
    def __init__(self) -> None:
        self.reads: Counter[str] = Counter()
        self.values: dict[str, int] = {}

    def __getattr__(self, name: str) -> int:
        self.reads[name] += 1
        return self.values.get(name, 0)


class IncrementalFilterTest(FastTestCase):
    def test_only_changed_inputs_are_read_again(self) -> None:
        for size in (1, 60, 120, 256):
            names = [str(i) for i in range(size)]
            index = IncrementalFilter(
                [((AttrEq(name, 2),), name) for name in names], names
            )
            match = index.bind()
            snap = _Snapshot()
            self.assertEqual(match.match(snap), [])
            self.assertEqual(snap.reads, Counter(names))
            snap.reads.clear()
            snap.values["0"] = 1
            self.assertEqual(match.match(snap, changed=["0"]), [])
            self.assertEqual(snap.reads, {"0": 1})
            snap.values["0"] = 2
            self.assertEqual(match.match(snap, changed=["0"]), ["0"])
            self.assertEqual(match.match(snap), ["0"])
            self.assertEqual(snap.reads, {"0": 2})
            self.assertEqual(index.bind().match(_Snapshot()), [])

    def test_shared_guards_and_live_predicates(self) -> None:
        a = AttrEq("a", 1)
        b = AttrEq("b", 2)
        rules = [
            ((), 0),
            ((a, a, b), 1),
            ((a, Pred("allow")), 2),
            ((a, b, AttrContains("live", 3)), 3),
            ((a, b, AttrEq("live_value", 4)), 4),
            ((b, AttrEq("a", 5)), 5),
            ((a, AttrEq("a", 5)), 6),
            ((b, a), 7),
        ]
        reference = ConditionFilter.build(rules)
        cursor = IncrementalFilter(rules, ["a", "b"]).bind()
        snap = SimpleNamespace(a=0, b=0)
        for x, y, allow in (
            (1, 2, True),
            (1, 2, False),
            (5, 2, True),
            (0, 0, True),
            (1, 0, False),
            (1, 2, True),
        ):
            changed = [
                k for k, v in (("a", x), ("b", y)) if getattr(snap, k) != v
            ]
            snap.a, snap.b, snap.allow = x, y, allow
            snap.live, snap.live_value = ([3], 4) if allow else ([], 2)
            self.assertCountEqual(
                cursor.match(snap, getattr, changed=changed),
                reference.match(snap, getattr),
            )

    def test_retry_after_incomplete_snapshot(self) -> None:
        rules = [((AttrEq("a", 1), AttrEq("b", 2)), "ok")]
        cursor = IncrementalFilter(rules, ("a", "b")).bind()
        snap = SimpleNamespace(a=1)
        with self.assertRaises(AttributeError):
            cursor.match(snap)
        snap.b = 2
        self.assertEqual(cursor.match(snap), ["ok"])

    def test_shared_switch_after_changes_in_hidden_branches(self) -> None:
        names = [str(i) for i in range(120)]
        rules = [
            ((AttrEq("on", 1), AttrEq(k, 1), Pred("ok")), k) for k in names
        ]
        cursor = IncrementalFilter(rules, ["on", *names]).bind()
        snap = _Snapshot()
        snap.values["ok"] = 1
        self.assertEqual(cursor.match(snap, getattr), [])
        snap.reads.clear()
        snap.values["on"] = 1
        self.assertEqual(cursor.match(snap, getattr, changed=["on"]), [])
        self.assertEqual(snap.reads, {"on": 1})
        snap.values.update({"on": 0, "42": 1})
        self.assertEqual(cursor.match(snap, getattr, changed=["on", "42"]), [])
        snap.values["on"] = 1
        self.assertEqual(cursor.match(snap, getattr, changed=["on"]), ["42"])
        self.assertEqual(snap.reads, {"on": 3, "42": 1, "ok": 1})

from typing import Any

from tests import legacy_save
from tests.fast.base import FastTestCase


class LegacySaveTest(FastTestCase):
    def test_legacy_save_restores_plugin_fields_before_unscaling(self) -> None:
        active = {"body.needs": {"tired": 30_000, "hunger": 0}}
        offstage: dict[str, Any] = {}
        payload = {
            "characters": {"0": {"hunger.level": 12_500}},
            "offstage": {"7": {"hunger.level": 20_000}},
        }
        doc: dict[str, Any] = {
            "characters": {"0": {"data": active}},
            "data": {"roster.offstage": {"7": offstage}},
            "plugins": {"hunger": {"version": 1, "data": payload}},
        }

        legacy_save.unscale_fixed_point_document(doc)

        self.assertNotIn("plugins", doc)
        self.assertEqual(
            active, {"body.needs": {"tired": 3, "hunger": {"$frac": "5/4"}}}
        )
        self.assertEqual(offstage, {"body.needs": {"hunger": 2}})

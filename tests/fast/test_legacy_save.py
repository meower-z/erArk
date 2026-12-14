from typing import Any
from unittest import mock

from tests import legacy_save
from tests.fast.base import FastTestCase
from tests.step_oracle_projections import (
    PLUGIN_PROJECTIONS,
    PluginProjection,
    StructFieldProjection,
    project_global_mapping,
)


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

    def test_legacy_save_folds_only_declared_plugins(self) -> None:
        rule = StructFieldProjection(
            "demo.shop.count", "stats", "visits", 0, {}
        )
        projection = PluginProjection(
            characters=(rule,),
            legacy_globals=lambda fields: {"stock": fields["demo.shop.items"]},
        )
        payload = {
            "global": {"demo.shop.items": {"1": 4}},
            "characters": {"0": {"demo.shop.count": 2}},
            "offstage": {"7": {"demo.shop.count": 0}},
        }
        doc: dict[str, Any] = {
            "characters": {"0": {"data": {}}},
            "data": {"roster.offstage": {"7": {}}},
            "plugins": {
                "demo.shop": {"version": 1, "data": payload},
                "demo": {"version": 3, "data": {"global": {"demo.x": 1}}},
            },
        }

        with mock.patch.dict(PLUGIN_PROJECTIONS, {"demo.shop": projection}):
            legacy_save.unscale_fixed_point_document(doc)

        self.assertEqual(doc["data"]["stock"], {"1": 4})
        self.assertEqual(
            doc["characters"]["0"]["data"], {"stats": {"visits": 2}}
        )
        self.assertEqual(
            doc["data"]["roster.offstage"]["7"], {"stats": {"visits": 0}}
        )
        self.assertEqual(
            doc["plugins"],
            {"demo": {"version": 3, "data": {"global": {"demo.x": 1}}}},
        )

    def test_global_projection_folds_only_declared_plugins(self) -> None:
        projection = PluginProjection(
            legacy_globals=lambda fields: {"stock": fields["demo.shop.items"]},
        )
        data = {"demo.shop.items": {"1": 4}, "demo.x": 1}

        with mock.patch.dict(PLUGIN_PROJECTIONS, {"demo.shop": projection}):
            out = project_global_mapping(data)

        self.assertEqual(out, {"stock": {"1": 4}, "demo.x": 1})
        unchanged = {"demo.x": 1}
        self.assertIs(project_global_mapping(unchanged), unchanged)

# -*- coding: UTF-8 -*-
"""
静态干员不带未初潮、未成年与萝莉素质的测试
==========================================
data/character/ 下的静态干员模板不带未初潮（T|6）、未成年（T|7）与萝莉（T|103）素质；
GIRL_OPERATOR_ADV_IDS 列出的 26 名干员带少女（T|104）素质。
本测试直接读模板文件，不启动游戏：模板文件里有 T|素质id 这一键，载入的模板就带这个素质（不看值）；
新游戏按这些模板生成静态干员。
"""

import csv
import os

from tests.static.base import StaticTestCase
from tests.world import ROOT

NO_MENARCHE_TALENT = 6
""" 未初潮素质 """
UNDERAGE_TALENT = 7
""" 未成年素质 """
LOLI_TALENT = 103
""" 萝莉素质 """
GIRL_TALENT = 104
""" 少女素质 """
GIRL_OPERATOR_ADV_IDS = (
    133,
    134,
    151,
    190,
    214,
    254,
    277,
    290,
    298,
    352,
    358,
    369,
    381,
    464,
    501,
    566,
    569,
    4100,
    4105,
    4163,
    4164,
    4207,
    4211,
    4224,
    4235,
    4236,
)
""" 须带少女素质的 26 名静态干员的剧情npc编号（模板文件名前缀） """
CHARACTER_DIR = os.path.join(ROOT, "data", "character")
""" 静态干员模板文件所在的目录 """


def template_talents() -> dict[int, set[int]]:
    """
    读 CHARACTER_DIR 下每个模板文件的剧情npc编号与素质
    Keyword arguments:
    无
    Return arguments:
    dict -- 剧情npc编号（AdvNpc）到模板带的素质id集合
    """
    talents = {}
    for name in sorted(os.listdir(CHARACTER_DIR)):
        if not name.endswith(".csv"):
            continue
        with open(
            os.path.join(CHARACTER_DIR, name), encoding="utf-8", newline=""
        ) as f:
            rows = list(csv.DictReader(f))[1:]
        values = {row["key"]: row["value"] for row in rows}
        talents[int(values["AdvNpc"])] = {
            int(key[2:]) for key in values if key.startswith("T|")
        }
    return talents


class StaticOperatorMinorTalentTest(StaticTestCase):
    """静态干员模板不带未初潮、未成年与萝莉素质"""

    def test_no_minor_talents(self) -> None:
        """没有静态干员模板带未初潮、未成年或萝莉素质"""
        talents = template_talents()
        for talent_id in (NO_MENARCHE_TALENT, UNDERAGE_TALENT, LOLI_TALENT):
            with self.subTest(talent_id=talent_id):
                holders = sorted(
                    adv_id
                    for adv_id, owned in talents.items()
                    if talent_id in owned
                )
                self.assertEqual(
                    holders, [], f"带素质 {talent_id} 的静态干员模板"
                )

    def test_operators_have_girl_talent(self) -> None:
        """这 26 名静态干员模板都带少女素质"""
        talents = template_talents()
        missing = [
            adv_id
            for adv_id in GIRL_OPERATOR_ADV_IDS
            if GIRL_TALENT not in talents[adv_id]
        ]
        self.assertEqual(missing, [])

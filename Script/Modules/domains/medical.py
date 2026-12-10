"""
基地医疗部的全局键 base.medical、base.medical_clinic 与 base.medical_ward
===========================================================================
base.medical_clinic 是今日门诊病人表，base.medical_ward 是住院病人表，都是 {病人id的字符串: 病人}，按表里的顺序存。
病人的存法见 domains.medical_patient。
base.medical 存其余的医疗部数据（收费系数、收入、计数、日志、医生分科选择、玩家诊疗记录等），键名见 SMALL。
日志与手术记录里的时间（time）存成内核时钟的分钟数。没有这些键时读 SMALL 的默认值与空表。
三个键都整值替换（working.put）。
写医疗部数据的代码在 editing() 里运行：块里 state() 都给同一个 Medical，离开最外层的块时把变了的键写进当前缓冲区。
块外 state() 给按当前缓冲区读出的视图（三个键没变时是同一个），对它的修改不写回。
"""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any, cast

from Script.Kernel import core, schema, state as kernel_state
from Script.Modules.domains import medical_patient
from plugins import working_buffer as working
from Script.Modules.save_load import migrate_medical
from Script.System.Medical_System import medical_constant as mc

KEY = "base.medical"
""" 医疗部除病人表以外的数据在全局数据里的键 """
CLINIC = "base.medical_clinic"
""" 今日门诊病人表在全局数据里的键 """
WARD = "base.medical_ward"
""" 住院病人表在全局数据里的键 """
SMALL: Mapping[str, core.JSON] = {
    "price_ratio_percent": 0,
    "new_price_ratio_percent": 0,
    "bed_modules": 0,
    "opened_milli": {},
    "surgery_records": (),
    "income_today": 0,
    "income_total": 0,
    "weekly_weighted_treatment": 0,
    "daily_counters": None,
    "recent_reports": (),
    "priority_mode": "",
    "player_patient_id": 0,
    "examined_patient_ids": (),
    "doctor_specializations": {},
}
""" base.medical 的项与没有这个键时读到的值 """
OLD_NAMES = {
    "medical_patients_today": "today",
    "medical_hospitalized": "hospitalized",
    "medical_price_ratio": "price_ratio_percent",
    "new_medical_price_ratio": "new_price_ratio_percent",
    "used_hospital_bed_modules": "bed_modules",
    "medical_surgery_records": "surgery_records",
    "medical_income_today": "income_today",
    "medical_income_total": "income_total",
    "medical_weekly_weighted_treatment": "weekly_weighted_treatment",
    "medical_daily_counters": "daily_counters",
    "medical_recent_reports": "recent_reports",
    "medical_patient_priority_mode": "priority_mode",
    "medical_player_current_patient_id": "player_patient_id",
    "player_examined_patient_ids": "examined_patient_ids",
    "medical_doctor_specializations": "doctor_specializations",
}
""" 罗德岛对象上旧的属性名到 Medical 的属性名 """
OLD_TABLES = ("medical_patients_today", "medical_hospitalized")
""" OLD_NAMES 里的两张病人表 """
DEAD_FIELDS = (
    "patient_now",
    "patient_cured",
    "patient_max",
    "patient_cured_all",
    "medical_bed_limit",
    "medical_clinic_doctor_ids",
    "medical_clinic_doctor_power",
    "medical_hospital_doctor_ids",
    "medical_hospital_doctor_power",
    "medical_inventory_accumulator",
)
""" 旧存档罗德岛对象上不导入的旧病人计数与医疗配员、床位属性，读档时删掉 """
working.register(KEY, cast(core.JSON, SMALL))
working.register(CLINIC, {})
working.register(WARD, {})
schema.declare_struct(
    KEY,
    "global",
    {
        "price_ratio_percent": schema.Int(0),
        "new_price_ratio_percent": schema.Int(0),
        "bed_modules": schema.Int(0),
        "opened_milli": schema.Bag(core.EMPTY_DATA),
        "surgery_records": schema.Bag(()),
        "income_today": schema.Int(0),
        "income_total": schema.Int(0),
        "weekly_weighted_treatment": schema.Int(0),
        "daily_counters": schema.Bag(None),
        "recent_reports": schema.Bag(()),
        "priority_mode": schema.Enum(""),
        "player_patient_id": schema.Int(0),
        "examined_patient_ids": schema.Vec(schema.ColumnKind.INT, None, ()),
        "doctor_specializations": schema.Bag(core.EMPTY_DATA),
    },
    default=cast(core.JSON, SMALL),
    sparse=False,
)
schema.declare_family(
    CLINIC, "global", schema.Bag(core.EMPTY_DATA), sparse=True
)
schema.declare_family(WARD, "global", schema.Bag(core.EMPTY_DATA), sparse=True)


class Medical:
    """医疗部的数据。病人表在第一次读时才建，属性名见 SMALL 与 today、hospitalized"""

    today: dict[int, medical_patient.MedicalPatient]
    """今日门诊病人，病人id:病人"""
    hospitalized: dict[int, medical_patient.MedicalPatient]
    """住院病人，病人id:病人"""
    price_ratio_percent: int
    """当前收费系数百分点，0 表示尚未初始化，其余为 20..300"""
    new_price_ratio_percent: int
    """下次日结算时生效的收费系数百分点，0 表示未调整，其余为 20..300"""
    bed_modules: int
    """已使用的住院病房基建模块数量"""
    opened_milli: dict[int, int]
    """调剂柜已开封余量，资源id:0..999 毫单位"""
    surgery_records: list[dict[str, Any]]
    """今日手术记录列表"""
    income_today: int
    """今日医疗板块龙门币收入"""
    income_total: int
    """累计医疗板块龙门币收入"""
    weekly_weighted_treatment: int
    """本周医疗区治疗加权量"""
    daily_counters: mc.MedicalDailyCounters | None
    """医疗系统当日统计数据"""
    recent_reports: list[dict[str, Any]]
    """医疗系统近期经营日志"""
    priority_mode: str
    """病人接诊优先策略"""
    player_patient_id: int
    """玩家诊疗面板当前占用的病人ID，0 表示无会话"""
    examined_patient_ids: list[int]
    """玩家本次诊疗过的病人id列表"""
    doctor_specializations: dict[str, dict[str, list[int]]]
    """医生分科配置，岗位:系统:医生id列表"""

    def __init__(
        self,
        game: working.StateView | None = None,
        editable: bool = False,
        *,
        _sources: tuple[core.JSON, core.JSON] | None = None,
        _key_token: object = None,
    ) -> None:
        """
        读出医疗部数据
        Keyword arguments:
        game -- 给出时只读这个状态，没有时读当前缓冲区，含还没套用的写入
        editable -- editing() 块的 Medical 为 True。为 False 时给属性赋值报 RuntimeError
        """
        raw: dict[str, core.JSON] = (
            {CLINIC: _sources[0], WARD: _sources[1]}
            if _sources is not None
            else {}
        )
        vars(self).update(
            _raw=raw,
            _game=game,
            _key_token=_key_token,
            _tables={},
            _editable=editable,
        )

    def __getattr__(self, name: str) -> Any:
        """
        第一次读一项时才从存的值解出它：SMALL 的项解出后记在自己身上，today 与 hospitalized 由存的表建出病人表
        Keyword arguments:
        name -- 属性名，别的名字报 AttributeError
        Return arguments:
        Any -- 值
        """
        key = {"today": CLINIC, "hospitalized": WARD}.get(name)
        tables = vars(self).get("_tables")
        if tables is None or (key is None and name not in SMALL):
            raise AttributeError(name)
        held = vars(self)
        if key is None:
            raw_val = working.get_field(
                None, KEY, name, SMALL[name], held["_game"]
            )
            decode = medical_patient.SMALL_DECODE.get(
                name, medical_patient.thaw
            )
            value = decode(raw_val)
            held[name] = value
            return value
        if name not in tables:
            raw_map = held["_raw"]
            if key not in raw_map:
                raw_map[key] = working.get(None, key, held["_game"])
            tables[name] = medical_patient.patients(raw_map[key])
        return tables[name]

    def __setattr__(self, name: str, value: object) -> None:
        """
        换掉一项数据，名字只能是 SMALL 的项或两张病人表。只读的视图（块外的 state()、of()）报 RuntimeError
        Keyword arguments:
        name -- 属性名，别的名字报 AttributeError
        value -- 新值
        """
        if not vars(self)["_editable"]:
            raise RuntimeError(f"medical.{name} 只在 editing() 块里能改")
        if name in ("today", "hospitalized"):
            vars(self)["_tables"][name] = value
        elif name in SMALL:
            vars(self)[name] = value
        else:
            raise AttributeError(f"Medical has no field {name}")

    def sources(self) -> tuple[core.JSON, ...]:
        """
        Return arguments:
        tuple -- 读出它时两张病人表键的值（CLINIC、WARD）
        """
        raw = vars(self)["_raw"]
        return (raw[CLINIC], raw[WARD])

    def encoded(self) -> dict[str, core.JSON]:
        """
        Return arguments:
        dict -- 每个键现在的 JSON。没建过的病人表不在里面，SMALL 的项一项也没读过、改过时 KEY 不在里面
        """
        out: dict[str, core.JSON] = {}
        held = vars(self)
        if any(name in held for name in SMALL):
            small = cast(
                Mapping[str, core.JSON], working.get(None, KEY, held["_game"])
            )
            out[KEY] = {
                name: (
                    medical_patient.plain(held[name])
                    if name in held
                    else small.get(name, default)
                )
                for name, default in SMALL.items()
            }
        tables = held["_tables"]
        for name, key in (("today", CLINIC), ("hospitalized", WARD)):
            if name in tables:
                out[key] = medical_patient.patients_json(tables[name])
        return out

    def as_fields(self) -> dict[str, Any]:
        """
        Return arguments:
        dict -- 罗德岛对象上旧的属性名到值
        """
        return {old: getattr(self, new) for old, new in OLD_NAMES.items()}


_open: list[Medical] = []
_view: list[Medical] = []


def _same_token(a: object, b: object) -> bool:
    if a is b:
        return True
    if isinstance(a, tuple) and isinstance(b, tuple) and len(a) == 3 == len(b):
        return (
            a[0] is b[0] and a[1] == b[1] and kernel_state.same_map(a[2], b[2])
        )
    return kernel_state.same_map(a, b)


def state() -> Medical:
    """
    医疗部的数据。在 editing() 块里时为块的 Medical，可以改；块外为按当前缓冲区读出的只读视图，属性赋值报错。
    三个键的值没变时块外各次调用复用同一视图，实时 World 上避免整表物化 base.medical
    Return arguments:
    Medical -- 医疗部的数据
    """
    if _open:
        return _open[-1]
    if core.world_read_view() is not None:
        return Medical()
    sources = (working.get(None, CLINIC), working.get(None, WARD))
    if working.is_live_path():
        world = core.world()
        key_token: object = (
            world,
            world.epoch,
            working.pending_values(KEY).get(None),
        )
    else:
        key_token = working.get(None, KEY)
    if (
        _view
        and _same_token(vars(_view[0])["_key_token"], key_token)
        and all(map(kernel_state.same_map, _view[0].sources(), sources))
    ):
        return _view[0]
    _view[:] = [Medical(_sources=sources, _key_token=key_token)]
    return _view[0]


def of(game: working.StateView) -> Medical:
    """
    只读 game 里的医疗部数据
    Keyword arguments:
    game -- 游戏状态
    Return arguments:
    Medical -- 医疗部的数据
    """
    return Medical(game)


@contextmanager
def editing() -> Iterator[Medical]:
    """
    改医疗部数据的块。嵌套的块共用最外层的 Medical。最外层的块结束时，把三个键里值变了的写进当前缓冲区（working.put）。
    块里抛出 Exception（出错）时什么也不写；抛出别的 BaseException（如玩家定下行动的 Chosen）时照常写
    Return arguments:
    Iterator -- 医疗部的数据
    """
    if _open:
        yield _open[-1]
        return
    medical = Medical(editable=True)
    _open.append(medical)
    try:
        yield medical
    except Exception:
        raise
    except BaseException:
        _write(medical)
        raise
    else:
        _write(medical)
    finally:
        _open.clear()


def _write(medical: Medical) -> None:
    wrote = False
    for key, new in medical.encoded().items():
        if not medical_patient.same(working.get(None, key), new):
            working.put(None, key, new)
            wrote = True
    if wrote:
        _view.clear()


def remap_doctors(old_to_new: Mapping[int, int]) -> None:
    """
    角色换 id 时，把医生分科配置里的旧 id 换成新 id
    Keyword arguments:
    old_to_new -- 旧 id 到新 id，表里没有的 id 不变
    """
    with editing() as m:
        for systems in m.doctor_specializations.values():
            for system, ids in systems.items():
                systems[system] = [old_to_new.get(i, i) for i in ids]


def forget_doctor(cid: int) -> None:
    """
    从各岗位的医生分科配置中移除指定角色 id。配置中未列出该 id 时不写入状态
    Keyword arguments:
    cid -- 要移除的角色 id
    """
    with editing() as m:
        for systems in m.doctor_specializations.values():
            for system, ids in systems.items():
                systems[system] = [i for i in ids if i != cid]


def adopt_island(loaded_dict: dict[str, Any]) -> None:
    """
    读档时，罗德岛对象带着 OLD_NAMES 里的医疗部属性（游戏写的存档里，只有版本 9 之前的带着它们）就把它们写进
    当前缓冲区的医疗部数据，再从对象上删掉这些属性与 DEAD_FIELDS。对象上没有这些属性时什么也不写
    Keyword arguments:
    loaded_dict -- 旧存档的属性表
    """
    island = loaded_dict.get("rhodes_island")
    attrs = vars(island) if island is not None else {}
    found = {name: attrs.pop(name) for name in OLD_NAMES if name in attrs}
    for name in DEAD_FIELDS:
        attrs.pop(name, None)
    if found:
        put_fields(found)


def put_fields(values: Mapping[str, Any]) -> None:
    """
    在 editing() 里把按旧属性名给出的值写进医疗部数据（读旧存档用）
    Keyword arguments:
    values -- 罗德岛对象上旧的属性名到值，病人表（OLD_TABLES）的病人是带 __dict__ 的对象。病人身上不是字段的属性不要
    """
    with editing() as m:
        for old, given in values.items():
            value = given
            if old in OLD_TABLES:
                value = {
                    pid: medical_patient.from_attrs(vars(p))
                    for pid, p in given.items()
                }
            elif old in ("medical_price_ratio", "new_medical_price_ratio"):
                value = migrate_medical.legacy_ratio_to_percent(given)
            elif OLD_NAMES[old] == "daily_counters" and given is not None:
                value = mc.MedicalDailyCounters.from_mapping(given)
            setattr(m, OLD_NAMES[old], value)

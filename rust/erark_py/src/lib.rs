mod action_history_bridge;
mod action_state_deltas_bridge;
mod character_activation_status_bridge;
mod character_location_bridge;
mod clock_timers_bridge;
mod commit_batch;
mod condition_filter_bridge;
mod engine_bridge;
mod expr_bridge;
mod graph_bridge;
mod interaction_target_bridge;
mod player_context_bridge;
mod runtime_bridge;
mod sampling_bridge;
mod seasonal_calendar_bridge;
mod state_bridge;
mod walking_movement_bridge;

use std::collections::BTreeMap;
use std::str::FromStr;
use std::sync::{Arc, OnceLock};

use erark_core::{
    Characters, CodecError, FieldType, IntVal, KeyScope, KeySpec, MapUpdateOp, PersistentMap,
    PersistentMapMutation, Rational, SchemaError, SchemaRegistry, Value,
    apply_map_updates_with_base, decode_json, encode_json,
};
use num_bigint::BigInt;
use pyo3::basic::CompareOp;
use pyo3::exceptions::{PyKeyError, PyRecursionError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::GILOnceCell;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PySet, PyString, PyTuple, PyType};

use crate::action_history_bridge::{
    action_history_append_from_data, action_history_count_recent_in_data,
    action_history_count_recent_state, action_history_has_recent_in_data,
    action_history_has_recent_state, action_history_last_from_data,
    action_history_last_id_from_data, action_history_last_id_state, action_history_last_state,
    action_history_on_end_action, action_history_plugin_info, action_history_recent_from_data,
    action_history_recent_ids_from_data, action_history_recent_ids_state,
    action_history_recent_state, action_history_record_state,
};
use crate::action_state_deltas_bridge::{
    action_state_deltas_apply_commit_state, action_state_deltas_diff_commit_state,
    action_state_deltas_diff_maps, action_state_deltas_filter_window,
    action_state_deltas_merge_commit_maps, action_state_deltas_numeric_delta,
    action_state_deltas_plugin_info, action_state_deltas_validate_key,
};
use crate::character_activation_status_bridge::{
    cas_apply_active_delta, cas_check_single_location, cas_sort_character_keys,
    cas_update_archived_field,
};
use crate::character_location_bridge::{
    character_location_apply_delta, character_location_build_index,
};
use crate::clock_timers_bridge::{clock_timers_clamp, clock_timers_next_stop};
use crate::commit_batch::PyNativeEffectBatch;
use crate::condition_filter_bridge::PyRustConditionFilter;
use crate::engine_bridge::{PyKernelEngine, PyRunContext};
use crate::expr_bridge::{
    PyRustBoolExpr, PyRustCharacterPredicate, PyRustCompiledHook, PyRustFormulaExpr,
    PyRustMapPatchRule, PyRustSymbolEngine, PyRustSymbolQuery, expr_register_action_end_hook,
    expr_register_map_patch_rule, expr_register_time_elapse_hook,
};
use crate::graph_bridge::dijkstra_shortest_paths;
use crate::interaction_target_bridge::{
    interaction_target_apply_holding_delta, interaction_target_apply_targeted_by_delta,
    interaction_target_build_holding, interaction_target_build_targeted_by,
    interaction_target_clear_pending, interaction_target_compute_hold_duration,
    interaction_target_holders_add, interaction_target_holders_remove,
    interaction_target_holders_remove_many,
};
use crate::player_context_bridge::{
    PyRustPlayerContextIndex, player_context_apply_delta, player_context_build_from_bucket,
    player_context_build_index,
};
use crate::runtime_bridge::{
    PyActionSchedulerCore, PyEventTableCore, PyHookIndex, PyPluginLifecycleCore,
    PyTriggerTrackerCore,
};
use crate::sampling_bridge::{PyRustSamplingRng, PyRustWeightedDistribution};
use crate::seasonal_calendar_bridge::PyRustSeasonalCalendar;
use crate::state_bridge::{
    PyCharacters, PyCharactersItemsView, PyCharactersIter, PyCharactersKeysView,
    PyCharactersMutation, PyCharactersValuesView, PyCommitRouter, PyRustAction, PyRustCharacter,
    PyRustGameState, PyRustStateBatch, register_action_status_type,
};
use crate::walking_movement_bridge::{
    PyWalkingRoutingTable, walking_movement_clear_pending,
    walking_movement_continuation_action_fast, walking_movement_make_walk_action_fast,
    walking_movement_plugin_info, walking_movement_set_active_table,
};

const ABI_VERSION: (u32, u32, u32) = (0, 25, 0);
pub(crate) const MAX_RECURSION_DEPTH: usize = 256;

struct PyRefs {
    fraction: Py<PyType>,
    fraction_from_coprime: Py<PyAny>,
    mapping: Py<PyType>,
    set_abc: Py<PyType>,
    enum_cls: Py<PyType>,
    builtins_int: Py<PyAny>,
    int_dunder: Py<PyAny>,
    str_dunder: Py<PyAny>,
    immutables_map: Option<Py<PyType>>,
    missing: Py<PyAny>,
    empty_map: Py<PyPersistentMap>,
    empty_characters: Py<PyCharacters>,
}

static PY_REFS: GILOnceCell<PyRefs> = GILOnceCell::new();

fn py_refs(py: Python<'_>) -> PyResult<&'static PyRefs> {
    PY_REFS.get_or_try_init(py, || {
        let builtins = py.import("builtins")?;
        let abc = py.import("collections.abc")?;
        let fraction = py.import("fractions")?.getattr("Fraction")?.downcast_into::<PyType>()?;
        let int_cls = builtins.getattr("int")?;
        let str_cls = builtins.getattr("str")?;
        Ok(PyRefs {
            fraction_from_coprime: fraction
                .getattr("_from_coprime_ints")
                .unwrap_or_else(|_| fraction.clone().into_any())
                .unbind(),
            fraction: fraction.unbind(),
            mapping: abc.getattr("Mapping")?.downcast_into::<PyType>()?.unbind(),
            set_abc: abc.getattr("Set")?.downcast_into::<PyType>()?.unbind(),
            enum_cls: py.import("enum")?.getattr("Enum")?.downcast_into::<PyType>()?.unbind(),
            int_dunder: int_cls.getattr("__int__")?.unbind(),
            builtins_int: int_cls.unbind(),
            str_dunder: str_cls.getattr("__str__")?.unbind(),
            immutables_map: py
                .import("immutables")
                .ok()
                .and_then(|m| m.getattr("Map").ok())
                .and_then(|o| o.downcast_into::<PyType>().ok())
                .map(Bound::unbind),
            missing: builtins.getattr("object")?.call0()?.unbind(),
            empty_map: Py::new(py, PyPersistentMap::from_inner(PersistentMap::empty()))?,
            empty_characters: Py::new(py, PyCharacters::from_inner(Characters::empty()))?,
        })
    })
}

pub(crate) fn fraction_type(py: Python<'_>) -> PyResult<&Bound<'_, PyType>> { Ok(py_refs(py)?.fraction.bind(py)) }
pub(crate) fn mapping_type(py: Python<'_>) -> PyResult<&Bound<'_, PyType>> { Ok(py_refs(py)?.mapping.bind(py)) }
pub(crate) fn set_abc_type(py: Python<'_>) -> PyResult<&Bound<'_, PyType>> { Ok(py_refs(py)?.set_abc.bind(py)) }
pub(crate) fn immutables_map_type(py: Python<'_>) -> PyResult<Option<&Bound<'_, PyType>>> {
    Ok(py_refs(py)?.immutables_map.as_ref().map(|t| t.bind(py)))
}
pub(crate) fn builtins_int(py: Python<'_>) -> PyResult<&Bound<'_, PyAny>> { Ok(py_refs(py)?.builtins_int.bind(py)) }
pub(crate) fn int_dunder_int(py: Python<'_>) -> PyResult<&Bound<'_, PyAny>> { Ok(py_refs(py)?.int_dunder.bind(py)) }
pub(crate) fn str_dunder_str(py: Python<'_>) -> PyResult<&Bound<'_, PyAny>> { Ok(py_refs(py)?.str_dunder.bind(py)) }
pub(crate) fn missing_sentinel(py: Python<'_>) -> PyResult<&Bound<'_, PyAny>> { Ok(py_refs(py)?.missing.bind(py)) }

pub(crate) fn wrap_persistent_map(py: Python<'_>, map: PersistentMap) -> PyResult<PyObject> {
    if map.is_empty() {
        return Ok(py_refs(py)?.empty_map.clone_ref(py).into_any());
    }
    Ok(Py::new(py, PyPersistentMap::from_inner(map))?.into_any())
}

pub(crate) fn wrap_characters(py: Python<'_>, chars: Characters) -> PyResult<PyObject> {
    if chars.is_empty() {
        return Ok(py_refs(py)?.empty_characters.clone_ref(py).into_any());
    }
    Ok(Py::new(py, PyCharacters::from_inner(chars))?.into_any())
}

pub(crate) fn extract_str_key(py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<Arc<str>> {
    if let Ok(s) = key.downcast_exact::<PyString>() {
        return Ok(Arc::from(s.to_str()?));
    }
    if let Ok(s) = key.downcast::<PyString>() {
        if key.is_instance(py_refs(py)?.enum_cls.bind(py))? {
            return Ok(Arc::from(s.to_str()?));
        }
    }
    Err(PyTypeError::new_err(format!(
        "JSON key {} is not a str",
        key.repr()?
    )))
}

#[inline]
pub(crate) fn lookup_str_key<'a>(key: &'a Bound<'a, PyAny>) -> PyResult<Option<&'a str>> {
    match key.downcast::<PyString>() {
        Ok(s) => Ok(Some(s.to_str()?)),
        Err(_) => Ok(None),
    }
}

#[inline]
pub(crate) fn key_err(key: &Bound<'_, PyAny>) -> PyErr {
    PyKeyError::new_err((key.clone().unbind(),))
}

pub(crate) fn py_int_to_intval(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<IntVal> {
    if let Ok(small) = obj.extract::<i64>() {
        return Ok(IntVal::Small(small));
    }
    let exact_int = if obj.is_exact_instance_of::<PyInt>() {
        obj.clone()
    } else {
        int_dunder_int(py)?.call1((obj,))?
    };
    let text = exact_int.str()?.extract::<String>()?;
    let big = BigInt::from_str(&text)
        .map_err(|e| PyValueError::new_err(format!("invalid integer {text:?}: {e}")))?;
    Ok(IntVal::from_bigint(big))
}

pub(crate) fn py_to_value(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Value> {
    py_to_value_depth(py, obj, 0)
}

fn py_to_value_depth(py: Python<'_>, obj: &Bound<'_, PyAny>, depth: usize) -> PyResult<Value> {
    if depth >= MAX_RECURSION_DEPTH {
        return Err(PyRecursionError::new_err(
            "maximum recursion depth exceeded while freezing value",
        ));
    }
    if obj.is_none() {
        return Ok(Value::Null);
    }
    if obj.is_exact_instance_of::<PyBool>() {
        return Ok(Value::Bool(obj.extract::<bool>()?));
    }
    if obj.is_exact_instance_of::<PyInt>() {
        return Ok(Value::Int(py_int_to_intval(py, obj)?));
    }
    if obj.is_exact_instance_of::<PyFloat>() {
        return Ok(Value::Float(obj.extract::<f64>()?));
    }
    if obj.is_exact_instance_of::<PyString>() {
        let s: &str = obj.extract()?;
        return Ok(Value::Str(Arc::from(s)));
    }
    if let Ok(pm) = obj.downcast::<PyPersistentMap>() {
        return Ok(Value::Map(pm.get().inner.clone()));
    }
    if obj.is_exact_instance_of::<PyDict>() {
        let dict = obj.downcast::<PyDict>()?;
        if dict.is_empty() {
            return Ok(Value::Map(PersistentMap::empty()));
        }
        let mut entries = Vec::with_capacity(dict.len());
        for (k, v) in dict.iter() {
            entries.push((
                extract_str_key(py, &k)?,
                py_to_value_depth(py, &v, depth + 1)?,
            ));
        }
        return Ok(Value::Map(PersistentMap::from_entries(entries)));
    }
    if let Ok(tup) = obj.downcast::<PyTuple>() {
        let items: PyResult<Vec<Value>> =
            tup.iter().map(|it| py_to_value_depth(py, &it, depth + 1)).collect();
        return Ok(Value::Seq(items?.into()));
    }
    if let Ok(list) = obj.downcast::<PyList>() {
        let items: PyResult<Vec<Value>> =
            list.iter().map(|it| py_to_value_depth(py, &it, depth + 1)).collect();
        return Ok(Value::Seq(items?.into()));
    }
    if obj.get_type().is(fraction_type(py)?) {
        let num_obj = obj.getattr("numerator")?;
        let den_obj = obj.getattr("denominator")?;
        let rational = match (
            py_int_to_intval(py, &num_obj)?,
            py_int_to_intval(py, &den_obj)?,
        ) {
            (IntVal::Small(n), IntVal::Small(d)) => Rational::new(n, d),
            (n, d) => Rational::from_big_parts(n.to_bigint(), d.to_bigint()),
        }
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        return Ok(Value::Rational(rational));
    }
    if obj.is_instance_of::<PyInt>() && obj.is_instance(py_refs(py)?.enum_cls.bind(py))? {
        let raw = int_dunder_int(py)?.call1((obj,))?;
        return Ok(Value::Int(py_int_to_intval(py, &raw)?));
    }
    if let Ok(s) = obj.downcast::<PyString>() {
        if obj.is_instance(py_refs(py)?.enum_cls.bind(py))? {
            return Ok(Value::Str(Arc::from(s.to_str()?)));
        }
    }
    if obj.is_instance(mapping_type(py)?)? {
        let items = obj.call_method0("items")?;
        let mut entries = Vec::new();
        for pair in items.try_iter()? {
            let pair = pair?;
            let (k, v): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
            entries.push((
                extract_str_key(py, &k)?,
                py_to_value_depth(py, &v, depth + 1)?,
            ));
        }
        return Ok(Value::Map(PersistentMap::from_entries(entries)));
    }
    Err(PyTypeError::new_err(format!("{} is not JSON", obj.repr()?)))
}

fn intval_to_py(py: Python<'_>, val: &IntVal) -> PyResult<PyObject> {
    match val {
        IntVal::Small(n) => Ok(n.into_pyobject(py)?.into_any().unbind()),
        IntVal::Big(b) => Ok(builtins_int(py)?.call1((b.to_string(),))?.unbind()),
    }
}

fn rational_to_py(py: Python<'_>, r: &Rational) -> PyResult<PyObject> {
    let ctor = py_refs(py)?.fraction_from_coprime.bind(py);
    match r {
        Rational::Small(n, d) => Ok(ctor.call1((*n, *d))?.unbind()),
        Rational::Big(big) => {
            let py_n = builtins_int(py)?.call1((big.numer().to_string(),))?;
            let py_d = builtins_int(py)?.call1((big.denom().to_string(),))?;
            Ok(ctor.call1((py_n, py_d))?.unbind())
        }
    }
}

pub(crate) fn value_to_py(py: Python<'_>, value: &Value) -> PyResult<PyObject> {
    match value {
        Value::Null => Ok(py.None()),
        Value::Bool(b) => Ok(PyBool::new(py, *b).to_owned().into_any().unbind()),
        Value::Int(i) => intval_to_py(py, i),
        Value::Float(f) => Ok(f.into_pyobject(py)?.into_any().unbind()),
        Value::Rational(r) => rational_to_py(py, r),
        Value::Str(s) => Ok(PyString::new(py, s.as_ref()).into_any().unbind()),
        Value::Seq(items) => {
            if items.is_empty() {
                Ok(PyTuple::empty(py).into_any().unbind())
            } else {
                let mut out = Vec::with_capacity(items.len());
                for item in items.iter() {
                    out.push(value_to_py(py, item)?);
                }
                Ok(PyTuple::new(py, out)?.into_any().unbind())
            }
        }
        Value::Map(map) => wrap_persistent_map(py, map.clone()),
    }
}

fn value_to_plain_py(py: Python<'_>, value: &Value) -> PyResult<PyObject> {
    match value {
        Value::Map(map) => Ok(map_to_py_dict(py, map)?.into_any()),
        Value::Seq(items) => {
            let mut out = Vec::with_capacity(items.len());
            for item in items.iter() {
                out.push(value_to_plain_py(py, item)?);
            }
            Ok(PyTuple::new(py, out)?.into_any().unbind())
        }
        other => value_to_py(py, other),
    }
}

fn map_to_py_dict(py: Python<'_>, map: &PersistentMap) -> PyResult<Py<PyDict>> {
    let dict = PyDict::new(py);
    for (k, v) in map.sorted_entries() {
        dict.set_item(k.as_ref(), value_to_plain_py(py, v)?)?;
    }
    Ok(dict.unbind())
}

#[inline]
pub(crate) fn shuffle_hash_bits(h: usize) -> usize {
    ((h ^ 89869747usize) ^ h.wrapping_shl(16)).wrapping_mul(3644798167usize)
}

fn compute_map_hash(py: Python<'_>, map: &PersistentMap) -> PyResult<isize> {
    let mut h: usize = 1927868237usize.wrapping_mul(map.len().wrapping_mul(2).wrapping_add(1));
    for (k, v) in map.iter() {
        let hk = PyString::new(py, k.as_ref()).hash()? as usize;
        let py_v = value_to_py(py, v)?;
        let hv = py_v.bind(py).hash()? as usize;
        h ^= shuffle_hash_bits(hk);
        h ^= shuffle_hash_bits(hv);
    }
    h ^= (h >> 11) ^ (h >> 25);
    h = h.wrapping_mul(69069usize).wrapping_add(907133923usize);
    let mut signed = h as isize;
    if signed == -1 {
        signed = 590923713;
    }
    Ok(signed)
}

enum MapIterKind {
    Keys(std::vec::IntoIter<Arc<str>>),
    Values(std::vec::IntoIter<Value>),
    Items(std::vec::IntoIter<(Arc<str>, Value)>),
}

#[pyclass(module = "Script.Kernel._erark_rust", name = "_PersistentMapIter")]
struct PyPersistentMapIter(MapIterKind);

impl PyPersistentMapIter {
    fn keys(map: &PersistentMap) -> Self {
        let mut keys: Vec<&Arc<str>> = map.keys().collect();
        keys.sort_unstable_by(|a, b| a.as_ref().cmp(b.as_ref()));
        Self(MapIterKind::Keys(keys.into_iter().cloned().collect::<Vec<_>>().into_iter()))
    }
    fn values(map: &PersistentMap) -> Self {
        let vals: Vec<Value> = map.sorted_entries().into_iter().map(|(_, v)| v.clone()).collect();
        Self(MapIterKind::Values(vals.into_iter()))
    }
    fn items(map: &PersistentMap) -> Self {
        let pairs: Vec<(Arc<str>, Value)> = map.sorted_entries().into_iter().map(|(k, v)| (k.clone(), v.clone())).collect();
        Self(MapIterKind::Items(pairs.into_iter()))
    }
}

#[pymethods]
impl PyPersistentMapIter {
    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }
    fn __next__(&mut self, py: Python<'_>) -> PyResult<Option<PyObject>> {
        match &mut self.0 {
            MapIterKind::Keys(it) => Ok(it.next().map(|k| PyString::new(py, k.as_ref()).into_any().unbind())),
            MapIterKind::Values(it) => it.next().map(|v| value_to_py(py, &v)).transpose(),
            MapIterKind::Items(it) => it.next().map(|(k, v)| {
                Ok(PyTuple::new(py, [PyString::new(py, k.as_ref()).into_any().unbind(), value_to_py(py, &v)?])?.into_any().unbind())
            }).transpose(),
        }
    }
}

fn map_view_to_set<'py>(py: Python<'py>, map: &PersistentMap, with_values: bool) -> PyResult<Bound<'py, PySet>> {
    let s = PySet::empty(py)?;
    for (k, v) in map.iter() {
        let py_k = PyString::new(py, k.as_ref()).into_any();
        if with_values {
            s.add(PyTuple::new(py, [py_k.unbind(), value_to_py(py, v)?])?)?;
        } else {
            s.add(py_k)?;
        }
    }
    Ok(s)
}

fn map_view_contains(py: Python<'_>, map: &PersistentMap, with_values: bool, item: &Bound<'_, PyAny>) -> PyResult<bool> {
    if !with_values {
        return Ok(lookup_str_key(item)?.is_some_and(|k| map.contains_key(k)));
    }
    let Ok(pair) = item.downcast::<PyTuple>() else { return Ok(false); };
    if pair.len() != 2 { return Ok(false); }
    let key_obj = pair.get_item(0)?;
    let Some(k) = lookup_str_key(&key_obj)? else { return Ok(false); };
    match map.get(k) {
        Some(v) => value_to_py(py, v)?.bind(py).eq(pair.get_item(1)?),
        None => Ok(false),
    }
}

fn set_view_cmp(py: Python<'_>, map: &PersistentMap, with_values: bool, other: &Bound<'_, PyAny>, op: CompareOp) -> PyResult<PyObject> {
    if !other.is_instance(py_refs(py)?.set_abc.bind(py))? {
        return Ok(py.NotImplemented());
    }
    let lhs = map_view_to_set(py, map, with_values)?;
    let res = match op {
        CompareOp::Eq => lhs.eq(other)?,
        CompareOp::Ne => lhs.ne(other)?,
        CompareOp::Le => lhs.le(other)?,
        CompareOp::Lt => lhs.lt(other)?,
        CompareOp::Ge => lhs.ge(other)?,
        CompareOp::Gt => lhs.gt(other)?,
    };
    Ok(PyBool::new(py, res).to_owned().into_any().unbind())
}

fn set_view_op(py: Python<'_>, map: &PersistentMap, with_values: bool, other: &Bound<'_, PyAny>, method: &str) -> PyResult<PyObject> {
    let iter = match other.try_iter() {
        Ok(it) => it,
        Err(err) if err.is_instance_of::<PyTypeError>(py) => return Ok(py.NotImplemented()),
        Err(err) => return Err(err),
    };
    let lhs = map_view_to_set(py, map, with_values)?;
    if method == "rdifference" {
        return Ok(py.get_type::<PySet>().call1((&iter,))?.call_method1("difference", (&lhs,))?.unbind());
    }
    Ok(lhs.call_method1(method, (&iter,))?.unbind())
}

macro_rules! define_set_view {
    ($cls:ident, $pyname:literal, $iter_fn:ident, $with_values:expr) => {
        #[pyclass(module = "Script.Kernel._erark_rust", frozen, name = $pyname)]
        struct $cls(PersistentMap);
        #[pymethods]
        impl $cls {
            fn __len__(&self) -> usize { self.0.len() }
            fn __bool__(&self) -> bool { !self.0.is_empty() }
            fn __iter__(&self) -> PyPersistentMapIter { PyPersistentMapIter::$iter_fn(&self.0) }
            fn __contains__(&self, py: Python<'_>, item: &Bound<'_, PyAny>) -> PyResult<bool> { map_view_contains(py, &self.0, $with_values, item) }
            fn isdisjoint(&self, py: Python<'_>, other: &Bound<'_, PyAny>) -> PyResult<bool> {
                for item in other.try_iter()? {
                    if map_view_contains(py, &self.0, $with_values, &item?)? { return Ok(false); }
                }
                Ok(true)
            }
            fn __richcmp__(&self, py: Python<'_>, other: &Bound<'_, PyAny>, op: CompareOp) -> PyResult<PyObject> {
                if let Ok(rhs) = other.downcast::<Self>() {
                    return set_view_cmp(py, &self.0, $with_values, map_view_to_set(py, &rhs.get().0, $with_values)?.as_any(), op);
                }
                set_view_cmp(py, &self.0, $with_values, other, op)
            }
            fn __and__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> { set_view_op(py, &self.0, $with_values, o, "intersection") }
            fn __rand__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> { set_view_op(py, &self.0, $with_values, o, "intersection") }
            fn __or__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> { set_view_op(py, &self.0, $with_values, o, "union") }
            fn __ror__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> { set_view_op(py, &self.0, $with_values, o, "union") }
            fn __sub__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> { set_view_op(py, &self.0, $with_values, o, "difference") }
            fn __rsub__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> { set_view_op(py, &self.0, $with_values, o, "rdifference") }
            fn __xor__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> { set_view_op(py, &self.0, $with_values, o, "symmetric_difference") }
            fn __rxor__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> { set_view_op(py, &self.0, $with_values, o, "symmetric_difference") }
        }
    };
}

define_set_view!(PyPersistentMapKeysView, "_PersistentMapKeysView", keys, false);
define_set_view!(PyPersistentMapItemsView, "_PersistentMapItemsView", items, true);

#[pyclass(module = "Script.Kernel._erark_rust", frozen, name = "_PersistentMapValuesView")]
struct PyPersistentMapValuesView(PersistentMap);

#[pymethods]
impl PyPersistentMapValuesView {
    fn __len__(&self) -> usize { self.0.len() }
    fn __bool__(&self) -> bool { !self.0.is_empty() }
    fn __iter__(&self) -> PyPersistentMapIter { PyPersistentMapIter::values(&self.0) }
    fn __contains__(&self, py: Python<'_>, value: &Bound<'_, PyAny>) -> PyResult<bool> {
        for (_, v) in self.0.iter() {
            if value_to_py(py, v)?.bind(py).eq(value)? { return Ok(true); }
        }
        Ok(false)
    }
}

#[pyclass(module = "Script.Kernel._erark_rust", frozen, weakref, name = "PersistentMap")]
pub(crate) struct PyPersistentMap {
    pub(crate) inner: PersistentMap,
    cached_hash: OnceLock<isize>,
}

impl PyPersistentMap {
    fn from_inner(inner: PersistentMap) -> Self {
        Self {
            inner,
            cached_hash: OnceLock::new(),
        }
    }
}

#[pymethods]
impl PyPersistentMap {
    #[new]
    #[pyo3(signature = (mapping=None))]
    fn new(py: Python<'_>, mapping: Option<&Bound<'_, PyAny>>) -> PyResult<Self> {
        let inner = match mapping {
            None => PersistentMap::empty(),
            Some(obj) if obj.is_none() => PersistentMap::empty(),
            Some(obj) => extract_py_map(py, obj)?,
        };
        Ok(Self::from_inner(inner))
    }

    fn __len__(&self) -> usize {
        self.inner.len()
    }

    fn __bool__(&self) -> bool {
        !self.inner.is_empty()
    }

    fn __contains__(&self, key: &Bound<'_, PyAny>) -> PyResult<bool> {
        Ok(lookup_str_key(key)?.is_some_and(|k| self.inner.contains_key(k)))
    }

    fn __getitem__(&self, py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<PyObject> {
        let k = lookup_str_key(key)?.ok_or_else(|| key_err(key))?;
        value_to_py(py, self.inner.get(k).ok_or_else(|| key_err(key))?)
    }

    #[pyo3(signature = (key, default=None))]
    fn get(
        &self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        default: Option<PyObject>,
    ) -> PyResult<PyObject> {
        match lookup_str_key(key)?.and_then(|k| self.inner.get(k)) {
            Some(val) => value_to_py(py, val),
            None => Ok(default.unwrap_or_else(|| py.None())),
        }
    }

    fn keys(&self) -> PyPersistentMapKeysView {
        PyPersistentMapKeysView(self.inner.clone())
    }

    fn values(&self) -> PyPersistentMapValuesView {
        PyPersistentMapValuesView(self.inner.clone())
    }

    fn items(&self) -> PyPersistentMapItemsView {
        PyPersistentMapItemsView(self.inner.clone())
    }

    fn __iter__(&self) -> PyPersistentMapIter {
        PyPersistentMapIter::keys(&self.inner)
    }

    fn __richcmp__(
        &self,
        py: Python<'_>,
        other: &Bound<'_, PyAny>,
        op: CompareOp,
    ) -> PyResult<PyObject> {
        let negate = match op {
            CompareOp::Eq => false,
            CompareOp::Ne => true,
            _ => return Ok(py.NotImplemented()),
        };
        let equal = if let Ok(other_map) = other.downcast::<PyPersistentMap>() {
            self.inner.py_eq(&other_map.get().inner)
        } else if py_refs(py)?
            .immutables_map
            .as_ref()
            .is_some_and(|cls| other.is_instance(cls.bind(py)).unwrap_or(false))
        {
            let mut eq = other.len()? == self.inner.len();
            if eq {
                let missing = missing_sentinel(py)?;
                for (k, v) in self.inner.iter() {
                    let other_val = other.call_method1("get", (k.as_ref(), missing))?;
                    if other_val.is(missing) || !value_to_py(py, v)?.bind(py).eq(&other_val)? {
                        eq = false;
                        break;
                    }
                }
            }
            eq
        } else {
            return Ok(py.NotImplemented());
        };
        Ok(PyBool::new(py, equal ^ negate).to_owned().into_any().unbind())
    }

    fn __hash__(&self, py: Python<'_>) -> PyResult<isize> {
        if let Some(&h) = self.cached_hash.get() {
            return Ok(h);
        }
        let computed = compute_map_hash(py, &self.inner)?;
        let _ = self.cached_hash.set(computed);
        Ok(computed)
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        let mut parts = Vec::with_capacity(self.inner.len());
        for (k, v) in self.inner.sorted_entries() {
            let kr = PyString::new(py, k.as_ref()).repr()?.extract::<String>()?;
            let vr = value_to_py(py, v)?.bind(py).repr()?.extract::<String>()?;
            parts.push(format!("{kr}: {vr}"));
        }
        Ok(format!("PersistentMap({{{}}})", parts.join(", ")))
    }

    fn __copy__(slf: Bound<'_, Self>) -> Bound<'_, Self> {
        slf
    }

    fn identity_id(&self) -> usize {
        self.inner.identity_id()
    }

    fn set(
        &self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        val: &Bound<'_, PyAny>,
    ) -> PyResult<PyObject> {
        let k = extract_str_key(py, key)?;
        let v = py_to_value(py, val)?;
        wrap_persistent_map(py, self.inner.insert(k, v))
    }

    fn delete(&self, py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<PyObject> {
        let k = lookup_str_key(key)?.ok_or_else(|| key_err(key))?;
        if !self.inner.contains_key(k) {
            return Err(key_err(key));
        }
        wrap_persistent_map(py, self.inner.remove(k))
    }

    fn mutate(&self) -> PyPersistentMapMutation {
        PyPersistentMapMutation {
            inner: Some(self.inner.mutate()),
        }
    }

    fn to_dict(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        map_to_py_dict(py, &self.inner)
    }
}

#[pyclass(name = "PersistentMapMutation")]
struct PyPersistentMapMutation {
    inner: Option<PersistentMapMutation>,
}

impl PyPersistentMapMutation {
    fn mut_ref(&self) -> PyResult<&PersistentMapMutation> {
        self.inner
            .as_ref()
            .ok_or_else(|| PyValueError::new_err("mutation has been finished"))
    }

    fn mut_mut(&mut self) -> PyResult<&mut PersistentMapMutation> {
        self.inner
            .as_mut()
            .ok_or_else(|| PyValueError::new_err("mutation has been finished"))
    }
}

#[pymethods]
impl PyPersistentMapMutation {
    fn __len__(&self) -> PyResult<usize> {
        Ok(self.mut_ref()?.len())
    }

    fn __bool__(&self) -> PyResult<bool> {
        Ok(!self.mut_ref()?.is_empty())
    }

    fn __contains__(&self, key: &Bound<'_, PyAny>) -> PyResult<bool> {
        let m = self.mut_ref()?;
        Ok(lookup_str_key(key)?.is_some_and(|k| m.contains_key(k)))
    }

    fn __getitem__(&self, py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<PyObject> {
        let m = self.mut_ref()?;
        let k = lookup_str_key(key)?.ok_or_else(|| key_err(key))?;
        value_to_py(py, m.get(k).ok_or_else(|| key_err(key))?)
    }

    fn __setitem__(
        &mut self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        val: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let k = extract_str_key(py, key)?;
        let v = py_to_value(py, val)?;
        self.mut_mut()?.set(k, v);
        Ok(())
    }

    fn set(
        &mut self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        val: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        self.__setitem__(py, key, val)
    }

    fn __delitem__(&mut self, key: &Bound<'_, PyAny>) -> PyResult<()> {
        let k = lookup_str_key(key)?.ok_or_else(|| key_err(key))?;
        self.mut_mut()?.remove(k).ok_or_else(|| key_err(key))?;
        Ok(())
    }

    #[pyo3(signature = (key, default=None))]
    fn get(
        &self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        default: Option<PyObject>,
    ) -> PyResult<PyObject> {
        let m = self.mut_ref()?;
        match lookup_str_key(key)?.and_then(|k| m.get(k)) {
            Some(v) => value_to_py(py, v),
            None => Ok(default.unwrap_or_else(|| py.None())),
        }
    }

    #[pyo3(signature = (key, *args))]
    fn pop(
        &mut self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        args: &Bound<'_, PyTuple>,
    ) -> PyResult<PyObject> {
        if args.len() > 1 {
            return Err(PyTypeError::new_err(format!(
                "pop expected at most 2 arguments, got {}",
                args.len() + 1
            )));
        }
        let default = if args.len() == 1 {
            Some(args.get_item(0)?.unbind())
        } else {
            None
        };
        if let Some(k) = lookup_str_key(key)? {
            if let Some(val) = self.mut_mut()?.remove(k) {
                return value_to_py(py, &val);
            }
        }
        default.ok_or_else(|| key_err(key))
    }

    fn finish(&mut self, py: Python<'_>) -> PyResult<PyObject> {
        let m = self
            .inner
            .take()
            .ok_or_else(|| PyValueError::new_err("mutation has been finished"))?;
        wrap_persistent_map(py, m.finish())
    }

    fn __enter__(slf: Bound<'_, Self>) -> Bound<'_, Self> {
        slf
    }

    #[pyo3(signature = (_exc_type=None, _exc_val=None, _exc_tb=None))]
    fn __exit__(
        &mut self,
        _exc_type: Option<&Bound<'_, PyAny>>,
        _exc_val: Option<&Bound<'_, PyAny>>,
        _exc_tb: Option<&Bound<'_, PyAny>>,
    ) -> bool {
        let _ = self.inner.take();
        false
    }
}

fn extract_py_map(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<PersistentMap> {
    if let Ok(pm) = obj.downcast::<PyPersistentMap>() {
        return Ok(pm.get().inner.clone());
    }
    match py_to_value(py, obj)? {
        Value::Map(m) => Ok(m),
        _ => Err(PyTypeError::new_err(
            "PersistentMap requires a mapping or None",
        )),
    }
}

fn push_map_update(
    py: Python<'_>,
    ops: &mut Vec<(Arc<str>, MapUpdateOp)>,
    k: &Bound<'_, PyAny>,
    v: &Bound<'_, PyAny>,
    delete_sentinel: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let sub = extract_str_key(py, k)?;
    if v.is(delete_sentinel) {
        ops.push((sub, MapUpdateOp::Delete));
    } else {
        ops.push((sub, MapUpdateOp::Set(py_to_value(py, v)?)));
    }
    Ok(())
}

pub(crate) fn parse_map_updates(
    py: Python<'_>,
    updates: &Bound<'_, PyAny>,
    delete_sentinel: &Bound<'_, PyAny>,
) -> PyResult<Vec<(Arc<str>, MapUpdateOp)>> {
    if let Ok(pm) = updates.downcast::<PyPersistentMap>() {
        return Ok(pm
            .get()
            .inner
            .iter()
            .map(|(k, v)| (k.clone(), MapUpdateOp::Set(v.clone())))
            .collect());
    }
    if let Ok(dict) = updates.downcast_exact::<PyDict>() {
        let mut ops = Vec::with_capacity(dict.len());
        for (k, v) in dict.iter() {
            push_map_update(py, &mut ops, &k, &v, delete_sentinel)?;
        }
        return Ok(ops);
    }
    let mut ops = Vec::new();
    for pair in updates.call_method0("items")?.try_iter()? {
        let (k, v): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair?.extract()?;
        push_map_update(py, &mut ops, &k, &v, delete_sentinel)?;
    }
    Ok(ops)
}

#[pyfunction]
fn apply_map_updates(
    py: Python<'_>,
    current: &Bound<'_, PyAny>,
    updates: &Bound<'_, PyAny>,
    delete_sentinel: &Bound<'_, PyAny>,
) -> PyResult<(PyObject, Py<PyTuple>, bool)> {
    let (base, was_map) = if let Ok(pm) = current.downcast::<PyPersistentMap>() {
        (pm.get().inner.clone(), true)
    } else if py_refs(py)?
        .immutables_map
        .as_ref()
        .is_some_and(|cls| current.is_instance(cls.bind(py)).unwrap_or(false))
    {
        (extract_py_map(py, current)?, true)
    } else if current.is_instance(mapping_type(py)?)? {
        (extract_py_map(py, current)?, false)
    } else {
        (PersistentMap::empty(), false)
    };

    let ops = parse_map_updates(py, updates, delete_sentinel)?;
    let (updated, touched, changed) = apply_map_updates_with_base(&base, was_map, &ops);
    if !changed && current.is_instance_of::<PyPersistentMap>() {
        return Ok((current.clone().unbind(), PyTuple::empty(py).unbind(), false));
    }
    let py_map = wrap_persistent_map(py, updated)?;
    let touched_strs: Vec<&str> = touched.iter().map(|s| s.as_ref()).collect();
    Ok((py_map, PyTuple::new(py, touched_strs)?.unbind(), changed))
}

fn parse_field_type(py: Python<'_>, spec: &Bound<'_, PyAny>) -> PyResult<FieldType> {
    parse_field_type_depth(py, spec, 0)
}

fn parse_field_type_depth(
    py: Python<'_>,
    spec: &Bound<'_, PyAny>,
    depth: usize,
) -> PyResult<FieldType> {
    if depth >= MAX_RECURSION_DEPTH {
        return Err(PyRecursionError::new_err(
            "maximum recursion depth exceeded while parsing type_spec",
        ));
    }
    if let Ok(name) = spec.extract::<&str>() {
        return match name {
            "null" => Ok(FieldType::Null),
            "bool" => Ok(FieldType::Bool),
            "int" => Ok(FieldType::Int),
            "float" => Ok(FieldType::Float),
            "rational" => Ok(FieldType::Rational),
            "str" => Ok(FieldType::Str),
            "json_tree" => Ok(FieldType::JsonTree),
            other => Err(PyValueError::new_err(format!(
                "unknown primitive field type {other:?}"
            ))),
        };
    }
    if let Ok(dict) = spec.downcast::<PyDict>() {
        if dict.len() != 1 {
            return Err(PyValueError::new_err(
                "composite type_spec dict must contain exactly one tag key",
            ));
        }
        let (k_obj, v_obj) = dict.iter().next().expect("checked len == 1");
        let tag = extract_str_key(py, &k_obj)?;
        return match tag.as_ref() {
            "list" => Ok(FieldType::List(Box::new(parse_field_type_depth(
                py,
                &v_obj,
                depth + 1,
            )?))),
            "typed_map" => Ok(FieldType::TypedMap(Box::new(parse_field_type_depth(
                py,
                &v_obj,
                depth + 1,
            )?))),
            "optional" => Ok(FieldType::Optional(Box::new(parse_field_type_depth(
                py,
                &v_obj,
                depth + 1,
            )?))),
            "tuple" => {
                let mut elems = Vec::new();
                if let Ok(list) = v_obj.downcast::<PyList>() {
                    for item in list.iter() {
                        elems.push(parse_field_type_depth(py, &item, depth + 1)?);
                    }
                } else if let Ok(tup) = v_obj.downcast::<PyTuple>() {
                    for item in tup.iter() {
                        elems.push(parse_field_type_depth(py, &item, depth + 1)?);
                    }
                } else {
                    return Err(PyTypeError::new_err(
                        "tuple type_spec requires a list or tuple of element types",
                    ));
                }
                Ok(FieldType::Tuple(elems))
            }
            "record" => {
                let Ok(fields_dict) = v_obj.downcast::<PyDict>() else {
                    return Err(PyTypeError::new_err(
                        "record type_spec requires a dict of field names to field types",
                    ));
                };
                let mut fields = BTreeMap::new();
                for (fk, fv) in fields_dict.iter() {
                    let fname = extract_str_key(py, &fk)?;
                    fields.insert(fname, parse_field_type_depth(py, &fv, depth + 1)?);
                }
                Ok(FieldType::Record(fields))
            }
            other => Err(PyValueError::new_err(format!(
                "unknown composite field type tag {other:?}"
            ))),
        };
    }
    Err(PyTypeError::new_err(
        "type_spec must be a primitive type name str or a single-key composite dict",
    ))
}

fn schema_err_to_py(err: SchemaError) -> PyErr {
    match err {
        SchemaError::UnknownKey { .. } => PyKeyError::new_err(err.to_string()),
        other => PyValueError::new_err(other.to_string()),
    }
}

#[pyclass(name = "SchemaRegistry")]
struct PySchemaRegistry {
    inner: SchemaRegistry,
}

#[pymethods]
impl PySchemaRegistry {
    #[new]
    fn new() -> Self {
        Self {
            inner: SchemaRegistry::new(),
        }
    }

    #[pyo3(signature = (name, scope, type_spec, default, has_rule=false))]
    fn register_key(
        &mut self,
        py: Python<'_>,
        name: String,
        scope: &str,
        type_spec: &Bound<'_, PyAny>,
        default: &Bound<'_, PyAny>,
        has_rule: bool,
    ) -> PyResult<()> {
        let parsed_scope = KeyScope::parse(scope).map_err(schema_err_to_py)?;
        let field_type = parse_field_type(py, type_spec)?;
        let default_val = py_to_value(py, default)?;
        let spec = KeySpec::new(name, parsed_scope, field_type, default_val, has_rule);
        self.inner.register_key(spec).map_err(schema_err_to_py)?;
        Ok(())
    }

    fn slot_of(&self, scope: &str, name: &str) -> PyResult<Option<u32>> {
        let parsed_scope = KeyScope::parse(scope).map_err(schema_err_to_py)?;
        Ok(self.inner.slot_of(parsed_scope, name).map(|s| s.0))
    }

    fn validate(
        &self,
        py: Python<'_>,
        scope: &str,
        name: &str,
        value: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let parsed_scope = KeyScope::parse(scope).map_err(schema_err_to_py)?;
        let val = py_to_value(py, value)?;
        self.inner
            .validate(parsed_scope, name, &val)
            .map_err(schema_err_to_py)
    }

    fn default_of(&self, py: Python<'_>, scope: &str, name: &str) -> PyResult<PyObject> {
        let parsed_scope = KeyScope::parse(scope).map_err(schema_err_to_py)?;
        let val = self
            .inner
            .default_of(parsed_scope, name)
            .map_err(schema_err_to_py)?;
        value_to_py(py, val)
    }

    fn keys(&self, scope: &str) -> PyResult<Vec<String>> {
        let parsed_scope = KeyScope::parse(scope).map_err(schema_err_to_py)?;
        Ok(self
            .inner
            .keys(parsed_scope)
            .iter()
            .map(|k| k.to_string())
            .collect())
    }
}

#[pyfunction]
fn diff_map_keys(
    py: Python<'_>,
    before: &PyPersistentMap,
    after: &PyPersistentMap,
) -> PyResult<Py<PyTuple>> {
    if before.inner.ptr_eq(&after.inner) {
        return Ok(PyTuple::empty(py).unbind());
    }
    let mut changed: Vec<&str> = Vec::new();
    for (k, bv) in before.inner.iter() {
        match after.inner.get(k.as_ref()) {
            Some(av) if av == bv => {}
            _ => changed.push(k.as_ref()),
        }
    }
    for (k, _) in after.inner.iter() {
        if !before.inner.contains_key(k.as_ref()) {
            changed.push(k.as_ref());
        }
    }
    changed.sort_unstable();
    Ok(PyTuple::new(py, changed)?.unbind())
}

#[pyfunction]
fn backend_info() -> BTreeMap<String, String> {
    let mut info = BTreeMap::new();
    info.insert("backend".to_string(), "rust".to_string());
    info.insert(
        "abi_version".to_string(),
        format!("{}.{}.{}", ABI_VERSION.0, ABI_VERSION.1, ABI_VERSION.2),
    );
    info.insert(
        "crate_version".to_string(),
        env!("CARGO_PKG_VERSION").to_string(),
    );
    info.insert("abi3".to_string(), "py312".to_string());
    info
}

#[pyfunction]
fn freeze_value(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<PyObject> {
    let val = py_to_value(py, obj)?;
    value_to_py(py, &val)
}

#[pyfunction]
fn encode_json_value(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<String> {
    let val = py_to_value(py, obj)?;
    encode_json(&val).map_err(|err| match err {
        CodecError::ReservedFracObject => PyTypeError::new_err(err.to_string()),
        other => PyValueError::new_err(other.to_string()),
    })
}

#[pyfunction]
#[pyo3(signature = (raw_json, tagged=true))]
fn decode_json_value(py: Python<'_>, raw_json: &str, tagged: bool) -> PyResult<PyObject> {
    let val = decode_json(raw_json, tagged).map_err(|e| PyValueError::new_err(e.to_string()))?;
    value_to_py(py, &val)
}

#[pymodule]
fn _erark_rust(py: Python<'_>, m: &Bound<'_, PyModule>) -> PyResult<()> {
    {
        let mut registry = engine_bridge::native_callback_registry()
            .write()
            .expect("native callback registry lock poisoned");
        engine_bridge::register_kernel_native_callbacks(&mut registry);
        character_location_bridge::register_native_callbacks(&mut registry);
        clock_timers_bridge::register_native_callbacks(&mut registry);
        player_context_bridge::register_native_callbacks(&mut registry);
        interaction_target_bridge::register_native_callbacks(&mut registry);
        walking_movement_bridge::register_native_callbacks(&mut registry);
    }

    m.add("ABI_VERSION", ABI_VERSION)?;
    m.add_class::<PyPersistentMap>()?;
    m.add_class::<PyPersistentMapIter>()?;
    m.add_class::<PyPersistentMapKeysView>()?;
    m.add_class::<PyPersistentMapValuesView>()?;
    m.add_class::<PyPersistentMapItemsView>()?;
    m.add_class::<PyPersistentMapMutation>()?;
    m.add_class::<PyCharacters>()?;
    m.add_class::<PyCharactersIter>()?;
    m.add_class::<PyCharactersKeysView>()?;
    m.add_class::<PyCharactersValuesView>()?;
    m.add_class::<PyCharactersItemsView>()?;
    m.add_class::<PyCharactersMutation>()?;
    m.add_class::<PySchemaRegistry>()?;
    m.add_class::<PyCommitRouter>()?;
    m.add_class::<PyRustAction>()?;
    m.add_class::<PyRustCharacter>()?;
    m.add_class::<PyRustGameState>()?;
    m.add("RustAction", m.getattr("Action")?)?;
    m.add("RustCharacter", m.getattr("Character")?)?;
    m.add("RustGameState", m.getattr("GameState")?)?;
    m.add_function(wrap_pyfunction!(register_action_status_type, m)?)?;
    m.add_class::<PyRustStateBatch>()?;
    m.add_class::<PyActionSchedulerCore>()?;
    m.add_class::<PyHookIndex>()?;
    m.add_class::<PyTriggerTrackerCore>()?;
    m.add_class::<PyEventTableCore>()?;
    m.add_class::<PyPluginLifecycleCore>()?;
    m.add_class::<PyKernelEngine>()?;
    m.add_class::<PyRunContext>()?;
    m.add_class::<PyNativeEffectBatch>()?;
    m.add_class::<PyRustConditionFilter>()?;
    m.add_class::<PyRustBoolExpr>()?;
    m.add_class::<PyRustFormulaExpr>()?;
    m.add_class::<PyRustCompiledHook>()?;
    m.add_class::<PyRustMapPatchRule>()?;
    m.add_class::<PyRustCharacterPredicate>()?;
    m.add_class::<PyRustSymbolEngine>()?;
    m.add_class::<PyRustSymbolQuery>()?;
    m.add_function(wrap_pyfunction!(expr_register_action_end_hook, m)?)?;
    m.add_function(wrap_pyfunction!(expr_register_time_elapse_hook, m)?)?;
    m.add_function(wrap_pyfunction!(expr_register_map_patch_rule, m)?)?;
    m.add_class::<PyRustSamplingRng>()?;
    m.add_class::<PyRustWeightedDistribution>()?;
    m.add_class::<PyRustSeasonalCalendar>()?;
    m.add_class::<PyRustPlayerContextIndex>()?;
    m.add_class::<PyWalkingRoutingTable>()?;
    m.add_function(wrap_pyfunction!(walking_movement_plugin_info, m)?)?;
    m.add_function(wrap_pyfunction!(walking_movement_set_active_table, m)?)?;
    m.add_function(wrap_pyfunction!(walking_movement_clear_pending, m)?)?;
    m.add_function(wrap_pyfunction!(
        walking_movement_continuation_action_fast,
        m
    )?)?;
    m.add_function(wrap_pyfunction!(
        walking_movement_make_walk_action_fast,
        m
    )?)?;
    m.add_function(wrap_pyfunction!(clock_timers_next_stop, m)?)?;
    m.add_function(wrap_pyfunction!(clock_timers_clamp, m)?)?;
    m.add_function(wrap_pyfunction!(character_location_build_index, m)?)?;
    m.add_function(wrap_pyfunction!(character_location_apply_delta, m)?)?;
    m.add_function(wrap_pyfunction!(player_context_build_index, m)?)?;
    m.add_function(wrap_pyfunction!(player_context_build_from_bucket, m)?)?;
    m.add_function(wrap_pyfunction!(player_context_apply_delta, m)?)?;
    m.add_function(wrap_pyfunction!(interaction_target_build_targeted_by, m)?)?;
    m.add_function(wrap_pyfunction!(
        interaction_target_apply_targeted_by_delta,
        m
    )?)?;
    m.add_function(wrap_pyfunction!(interaction_target_build_holding, m)?)?;
    m.add_function(wrap_pyfunction!(
        interaction_target_apply_holding_delta,
        m
    )?)?;
    m.add_function(wrap_pyfunction!(interaction_target_holders_add, m)?)?;
    m.add_function(wrap_pyfunction!(interaction_target_holders_remove, m)?)?;
    m.add_function(wrap_pyfunction!(
        interaction_target_holders_remove_many,
        m
    )?)?;
    m.add_function(wrap_pyfunction!(
        interaction_target_compute_hold_duration,
        m
    )?)?;
    m.add_function(wrap_pyfunction!(interaction_target_clear_pending, m)?)?;
    m.add_function(wrap_pyfunction!(cas_sort_character_keys, m)?)?;
    m.add_function(wrap_pyfunction!(cas_apply_active_delta, m)?)?;
    m.add_function(wrap_pyfunction!(cas_update_archived_field, m)?)?;
    m.add_function(wrap_pyfunction!(cas_check_single_location, m)?)?;
    m.add_function(wrap_pyfunction!(dijkstra_shortest_paths, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_on_end_action, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_record_state, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_append_from_data, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_recent_state, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_recent_from_data, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_last_state, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_last_from_data, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_last_id_state, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_last_id_from_data, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_recent_ids_state, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_recent_ids_from_data, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_has_recent_state, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_has_recent_in_data, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_count_recent_state, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_count_recent_in_data, m)?)?;
    m.add_function(wrap_pyfunction!(action_history_plugin_info, m)?)?;
    m.add_function(wrap_pyfunction!(action_state_deltas_validate_key, m)?)?;
    m.add_function(wrap_pyfunction!(action_state_deltas_numeric_delta, m)?)?;
    m.add_function(wrap_pyfunction!(action_state_deltas_merge_commit_maps, m)?)?;
    m.add_function(wrap_pyfunction!(action_state_deltas_diff_maps, m)?)?;
    m.add_function(wrap_pyfunction!(action_state_deltas_filter_window, m)?)?;
    m.add_function(wrap_pyfunction!(action_state_deltas_diff_commit_state, m)?)?;
    m.add_function(wrap_pyfunction!(action_state_deltas_apply_commit_state, m)?)?;
    m.add_function(wrap_pyfunction!(action_state_deltas_plugin_info, m)?)?;
    m.add_function(wrap_pyfunction!(apply_map_updates, m)?)?;
    m.add_function(wrap_pyfunction!(diff_map_keys, m)?)?;
    m.add_function(wrap_pyfunction!(backend_info, m)?)?;
    m.add_function(wrap_pyfunction!(freeze_value, m)?)?;
    m.add_function(wrap_pyfunction!(encode_json_value, m)?)?;
    m.add_function(wrap_pyfunction!(decode_json_value, m)?)?;

    let collections_abc = py.import("collections.abc")?;
    mapping_type(py)?.call_method1("register", (m.getattr("PersistentMap")?,))?;
    mapping_type(py)?.call_method1("register", (m.getattr("PersistentCharacters")?,))?;
    collections_abc
        .getattr("KeysView")?
        .call_method1("register", (m.getattr("_PersistentMapKeysView")?,))?;
    collections_abc
        .getattr("KeysView")?
        .call_method1("register", (m.getattr("_PersistentCharactersKeysView")?,))?;
    collections_abc
        .getattr("ValuesView")?
        .call_method1("register", (m.getattr("_PersistentMapValuesView")?,))?;
    collections_abc
        .getattr("ValuesView")?
        .call_method1("register", (m.getattr("_PersistentCharactersValuesView")?,))?;
    collections_abc
        .getattr("ItemsView")?
        .call_method1("register", (m.getattr("_PersistentMapItemsView")?,))?;
    collections_abc
        .getattr("ItemsView")?
        .call_method1("register", (m.getattr("_PersistentCharactersItemsView")?,))?;
    Ok(())
}

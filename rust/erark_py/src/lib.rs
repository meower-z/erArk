mod action_history_bridge;
mod action_state_deltas_bridge;
mod character_activation_status_bridge;
mod character_location_bridge;
mod clock_timers_bridge;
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
    CodecError, FieldType, IntVal, KeyScope, KeySpec, MapUpdateOp, PersistentMap,
    PersistentMapMutation, Rational, SchemaError, SchemaRegistry, Value,
    apply_map_updates_with_base, decode_json, encode_json,
};
use num_bigint::BigInt;
use pyo3::basic::CompareOp;
use pyo3::exceptions::{PyKeyError, PyRecursionError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::GILOnceCell;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple, PyType};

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
use crate::condition_filter_bridge::PyRustConditionFilter;
use crate::engine_bridge::PyKernelEngine;
use crate::expr_bridge::{
    PyRustBoolExpr, PyRustCharacterPredicate, PyRustCompiledHook, PyRustFormulaExpr,
    PyRustSymbolEngine, PyRustSymbolQuery, expr_register_action_end_hook,
    expr_register_time_elapse_hook,
};
use crate::graph_bridge::dijkstra_shortest_paths;
use crate::interaction_target_bridge::{
    interaction_target_apply_holding_delta, interaction_target_apply_targeted_by_delta,
    interaction_target_build_holding, interaction_target_build_targeted_by,
    interaction_target_compute_hold_duration, interaction_target_holders_add,
    interaction_target_holders_remove, interaction_target_holders_remove_many,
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
    PyCommitRouter, PyRustAction, PyRustCharacter, PyRustGameState, PyRustStateBatch,
};
use crate::walking_movement_bridge::{PyWalkingRoutingTable, walking_movement_plugin_info};

const ABI_VERSION: (u32, u32, u32) = (0, 20, 0);
pub(crate) const MAX_RECURSION_DEPTH: usize = 256;

static FRACTION_CLS: GILOnceCell<Py<PyType>> = GILOnceCell::new();
static MAPPING_ABC: GILOnceCell<Py<PyType>> = GILOnceCell::new();
static KEYS_VIEW_CLS: GILOnceCell<Py<PyType>> = GILOnceCell::new();
static VALUES_VIEW_CLS: GILOnceCell<Py<PyType>> = GILOnceCell::new();
static ITEMS_VIEW_CLS: GILOnceCell<Py<PyType>> = GILOnceCell::new();
static ENUM_CLS: GILOnceCell<Py<PyType>> = GILOnceCell::new();
static BUILTINS_INT: GILOnceCell<Py<PyAny>> = GILOnceCell::new();
static INT_DUNDER: GILOnceCell<Py<PyAny>> = GILOnceCell::new();
static STR_DUNDER: GILOnceCell<Py<PyAny>> = GILOnceCell::new();
static IMMUTABLES_MAP_CLS: GILOnceCell<Option<Py<PyType>>> = GILOnceCell::new();
static MISSING_SENTINEL: GILOnceCell<Py<PyAny>> = GILOnceCell::new();
static PERSISTENT_MAP_CLS: GILOnceCell<Py<PyType>> = GILOnceCell::new();
static BASE_MAP_NEW: GILOnceCell<Py<PyAny>> = GILOnceCell::new();
static INTERN_TABLE: GILOnceCell<Py<PyAny>> = GILOnceCell::new();
static EMPTY_PY_MAP: GILOnceCell<Py<PyAny>> = GILOnceCell::new();

pub(crate) fn fraction_type(py: Python<'_>) -> PyResult<&Bound<'_, PyType>> {
    let cell = FRACTION_CLS.get_or_try_init(py, || -> PyResult<Py<PyType>> {
        let m = py.import("fractions")?;
        let cls = m.getattr("Fraction")?.downcast_into::<PyType>()?;
        Ok(cls.unbind())
    })?;
    Ok(cell.bind(py))
}

pub(crate) fn mapping_type(py: Python<'_>) -> PyResult<&Bound<'_, PyType>> {
    let cell = MAPPING_ABC.get_or_try_init(py, || -> PyResult<Py<PyType>> {
        let m = py.import("collections.abc")?;
        let cls = m.getattr("Mapping")?.downcast_into::<PyType>()?;
        Ok(cls.unbind())
    })?;
    Ok(cell.bind(py))
}

fn keys_view_type(py: Python<'_>) -> PyResult<&Bound<'_, PyType>> {
    let cell = KEYS_VIEW_CLS.get_or_try_init(py, || -> PyResult<Py<PyType>> {
        let m = py.import("collections.abc")?;
        let cls = m.getattr("KeysView")?.downcast_into::<PyType>()?;
        Ok(cls.unbind())
    })?;
    Ok(cell.bind(py))
}

fn values_view_type(py: Python<'_>) -> PyResult<&Bound<'_, PyType>> {
    let cell = VALUES_VIEW_CLS.get_or_try_init(py, || -> PyResult<Py<PyType>> {
        let m = py.import("collections.abc")?;
        let cls = m.getattr("ValuesView")?.downcast_into::<PyType>()?;
        Ok(cls.unbind())
    })?;
    Ok(cell.bind(py))
}

fn items_view_type(py: Python<'_>) -> PyResult<&Bound<'_, PyType>> {
    let cell = ITEMS_VIEW_CLS.get_or_try_init(py, || -> PyResult<Py<PyType>> {
        let m = py.import("collections.abc")?;
        let cls = m.getattr("ItemsView")?.downcast_into::<PyType>()?;
        Ok(cls.unbind())
    })?;
    Ok(cell.bind(py))
}

fn enum_type(py: Python<'_>) -> PyResult<&Bound<'_, PyType>> {
    let cell = ENUM_CLS.get_or_try_init(py, || -> PyResult<Py<PyType>> {
        let m = py.import("enum")?;
        let cls = m.getattr("Enum")?.downcast_into::<PyType>()?;
        Ok(cls.unbind())
    })?;
    Ok(cell.bind(py))
}

pub(crate) fn builtins_int(py: Python<'_>) -> PyResult<&Bound<'_, PyAny>> {
    let cell = BUILTINS_INT.get_or_try_init(py, || -> PyResult<Py<PyAny>> {
        let m = py.import("builtins")?;
        Ok(m.getattr("int")?.unbind())
    })?;
    Ok(cell.bind(py))
}

pub(crate) fn int_dunder_int(py: Python<'_>) -> PyResult<&Bound<'_, PyAny>> {
    let cell = INT_DUNDER.get_or_try_init(py, || -> PyResult<Py<PyAny>> {
        let m = py.import("builtins")?;
        let int_cls = m.getattr("int")?;
        Ok(int_cls.getattr("__int__")?.unbind())
    })?;
    Ok(cell.bind(py))
}

pub(crate) fn str_dunder_str(py: Python<'_>) -> PyResult<&Bound<'_, PyAny>> {
    let cell = STR_DUNDER.get_or_try_init(py, || -> PyResult<Py<PyAny>> {
        let m = py.import("builtins")?;
        let str_cls = m.getattr("str")?;
        Ok(str_cls.getattr("__str__")?.unbind())
    })?;
    Ok(cell.bind(py))
}

fn immutables_map_type(py: Python<'_>) -> Option<&Bound<'_, PyType>> {
    let cell = IMMUTABLES_MAP_CLS.get_or_init(py, || {
        py.import("immutables")
            .ok()
            .and_then(|m| m.getattr("Map").ok())
            .and_then(|obj| obj.downcast_into::<PyType>().ok())
            .map(|cls| cls.unbind())
    });
    cell.as_ref().map(|cls| cls.bind(py))
}

pub(crate) fn missing_sentinel(py: Python<'_>) -> PyResult<&Bound<'_, PyAny>> {
    let cell = MISSING_SENTINEL.get_or_try_init(py, || -> PyResult<Py<PyAny>> {
        let obj = py.import("builtins")?.getattr("object")?.call0()?;
        Ok(obj.unbind())
    })?;
    Ok(cell.bind(py))
}

fn intern_table(py: Python<'_>) -> PyResult<&Bound<'_, PyAny>> {
    let cell = INTERN_TABLE.get_or_try_init(py, || -> PyResult<Py<PyAny>> {
        let weakref = py.import("weakref")?;
        let dict = weakref.getattr("WeakValueDictionary")?.call0()?;
        Ok(dict.unbind())
    })?;
    Ok(cell.bind(py))
}

fn alloc_persistent_map_for_cls(
    py: Python<'_>,
    cls: &Bound<'_, PyType>,
    map: PersistentMap,
) -> PyResult<PyObject> {
    let base_new = BASE_MAP_NEW
        .get(py)
        .ok_or_else(|| PyValueError::new_err("PersistentMap is not initialized"))?
        .bind(py);
    let token = Py::new(py, PyMapInit(map))?;
    let obj = base_new.call1((cls, token))?;
    Ok(obj.unbind())
}

pub(crate) fn intern_persistent_map(py: Python<'_>, map: PersistentMap) -> PyResult<PyObject> {
    let pm_cls = PERSISTENT_MAP_CLS
        .get(py)
        .ok_or_else(|| PyValueError::new_err("PersistentMap is not initialized"))?
        .bind(py);
    if map.is_empty() {
        let cell = EMPTY_PY_MAP.get_or_try_init(py, || {
            alloc_persistent_map_for_cls(py, pm_cls, PersistentMap::empty())
        })?;
        return Ok(cell.clone_ref(py));
    }
    let id = map.identity_id();
    let table = intern_table(py)?;
    let existing = table.call_method1("get", (id,))?;
    if !existing.is_none() {
        if let Ok(pm) = existing.downcast::<PyPersistentMap>() {
            if pm.get().inner.ptr_eq(&map) {
                return Ok(existing.unbind());
            }
        }
    }
    let created = alloc_persistent_map_for_cls(py, pm_cls, map)?;
    table.set_item(id, created.bind(py))?;
    Ok(created)
}

pub(crate) fn extract_str_key(py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<Arc<str>> {
    if key.is_exact_instance_of::<PyString>() {
        let s: &str = key.extract()?;
        return Ok(Arc::from(s));
    }
    if key.is_instance_of::<PyString>() && key.is_instance(enum_type(py)?)? {
        let raw = str_dunder_str(py)?.call1((key,))?;
        let s: &str = raw.extract()?;
        return Ok(Arc::from(s));
    }
    Err(PyTypeError::new_err(format!(
        "JSON key {} is not a str",
        key.repr()?
    )))
}

fn extract_optional_str_key(py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<Option<Arc<str>>> {
    if key.is_exact_instance_of::<PyString>() {
        let s: &str = key.extract()?;
        return Ok(Some(Arc::from(s)));
    }
    if key.is_instance_of::<PyString>() {
        let raw = str_dunder_str(py)?.call1((key,))?;
        let s: &str = raw.extract()?;
        return Ok(Some(Arc::from(s)));
    }
    Ok(None)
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
        let mut items = Vec::with_capacity(tup.len());
        for item in tup.iter() {
            items.push(py_to_value_depth(py, &item, depth + 1)?);
        }
        return Ok(Value::Seq(items.into()));
    }
    if let Ok(list) = obj.downcast::<PyList>() {
        let mut items = Vec::with_capacity(list.len());
        for item in list.iter() {
            items.push(py_to_value_depth(py, &item, depth + 1)?);
        }
        return Ok(Value::Seq(items.into()));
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
    if obj.is_instance_of::<PyInt>() && obj.is_instance(enum_type(py)?)? {
        let raw = int_dunder_int(py)?.call1((obj,))?;
        return Ok(Value::Int(py_int_to_intval(py, &raw)?));
    }
    if obj.is_instance_of::<PyString>() && obj.is_instance(enum_type(py)?)? {
        let raw = str_dunder_str(py)?.call1((obj,))?;
        let s: &str = raw.extract()?;
        return Ok(Value::Str(Arc::from(s)));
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
    let cls = fraction_type(py)?;
    match r {
        Rational::Small(n, d) => Ok(cls.call1((*n, *d))?.unbind()),
        Rational::Big(big) => {
            let py_n = builtins_int(py)?.call1((big.numer().to_string(),))?;
            let py_d = builtins_int(py)?.call1((big.denom().to_string(),))?;
            Ok(cls.call1((py_n, py_d))?.unbind())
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
        Value::Map(map) => intern_persistent_map(py, map.clone()),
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
fn shuffle_hash_bits(h: usize) -> usize {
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

#[pyclass(frozen, name = "_MapInit")]
struct PyMapInit(PersistentMap);

#[pyclass(frozen, weakref, subclass, name = "_PersistentMapBase")]
pub(crate) struct PyPersistentMap {
    pub(crate) inner: PersistentMap,
    cached_hash: OnceLock<isize>,
    py_cache: OnceLock<Py<PyDict>>,
}

impl PyPersistentMap {
    fn from_inner(inner: PersistentMap) -> Self {
        Self {
            inner,
            cached_hash: OnceLock::new(),
            py_cache: OnceLock::new(),
        }
    }

    fn get_or_materialize(&self, py: Python<'_>, key: &str, val: &Value) -> PyResult<PyObject> {
        if let Some(cache) = self.py_cache.get() {
            if let Some(hit) = cache.bind(py).get_item(key)? {
                return Ok(hit.unbind());
            }
        }
        let py_val = value_to_py(py, val)?;
        let cache = self.py_cache.get_or_init(|| PyDict::new(py).unbind());
        cache.bind(py).set_item(key, py_val.bind(py))?;
        Ok(py_val)
    }
}

#[pymethods]
impl PyPersistentMap {
    #[new]
    fn new(init: &PyMapInit) -> Self {
        Self::from_inner(init.0.clone())
    }

    fn __len__(&self) -> usize {
        self.inner.len()
    }

    fn __bool__(&self) -> bool {
        !self.inner.is_empty()
    }

    fn __contains__(&self, py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<bool> {
        let Some(k) = extract_optional_str_key(py, key)? else {
            return Ok(false);
        };
        Ok(self.inner.contains_key(k.as_ref()))
    }

    fn __getitem__(&self, py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<PyObject> {
        let Some(k) = extract_optional_str_key(py, key)? else {
            return Err(PyKeyError::new_err((key.clone().unbind(),)));
        };
        if let Some(cache) = self.py_cache.get() {
            if let Some(hit) = cache.bind(py).get_item(k.as_ref())? {
                return Ok(hit.unbind());
            }
        }
        match self.inner.get(k.as_ref()) {
            Some(val) => self.get_or_materialize(py, k.as_ref(), val),
            None => Err(PyKeyError::new_err(k.to_string())),
        }
    }

    #[pyo3(signature = (key, default=None))]
    fn get(
        &self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        default: Option<PyObject>,
    ) -> PyResult<PyObject> {
        let Some(k) = extract_optional_str_key(py, key)? else {
            return Ok(default.unwrap_or_else(|| py.None()));
        };
        if let Some(cache) = self.py_cache.get() {
            if let Some(hit) = cache.bind(py).get_item(k.as_ref())? {
                return Ok(hit.unbind());
            }
        }
        match self.inner.get(k.as_ref()) {
            Some(val) => self.get_or_materialize(py, k.as_ref(), val),
            None => Ok(default.unwrap_or_else(|| py.None())),
        }
    }

    fn keys(slf: Bound<'_, Self>, py: Python<'_>) -> PyResult<PyObject> {
        Ok(keys_view_type(py)?.call1((slf,))?.unbind())
    }

    fn values(slf: Bound<'_, Self>, py: Python<'_>) -> PyResult<PyObject> {
        Ok(values_view_type(py)?.call1((slf,))?.unbind())
    }

    fn items(slf: Bound<'_, Self>, py: Python<'_>) -> PyResult<PyObject> {
        Ok(items_view_type(py)?.call1((slf,))?.unbind())
    }

    fn __iter__(&self, py: Python<'_>) -> PyResult<PyObject> {
        let keys: Vec<String> = self
            .inner
            .sorted_entries()
            .into_iter()
            .map(|(k, _)| k.to_string())
            .collect();
        let py_keys = PyList::new(py, keys)?;
        Ok(py_keys.call_method0("__iter__")?.unbind())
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
        if let Ok(other_map) = other.downcast::<PyPersistentMap>() {
            let equal = self.inner.py_eq(&other_map.get().inner);
            let res = if negate { !equal } else { equal };
            return Ok(PyBool::new(py, res).to_owned().into_any().unbind());
        }
        if let Some(imm_cls) = immutables_map_type(py) {
            if other.is_instance(imm_cls)? {
                let mut equal = other.len()? == self.inner.len();
                if equal {
                    let missing = missing_sentinel(py)?;
                    for (k, v) in self.inner.iter() {
                        let other_val = other.call_method1("get", (k.as_ref(), missing))?;
                        if other_val.is(missing) {
                            equal = false;
                            break;
                        }
                        let py_v = value_to_py(py, v)?;
                        if !py_v.bind(py).eq(&other_val)? {
                            equal = false;
                            break;
                        }
                    }
                }
                let res = if negate { !equal } else { equal };
                return Ok(PyBool::new(py, res).to_owned().into_any().unbind());
            }
        }
        Ok(py.NotImplemented())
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
        let mut out = String::from("PersistentMap({");
        for (idx, (k, v)) in self.inner.sorted_entries().into_iter().enumerate() {
            if idx > 0 {
                out.push_str(", ");
            }
            let k_repr = PyString::new(py, k.as_ref()).repr()?.extract::<String>()?;
            let py_v = self.get_or_materialize(py, k.as_ref(), v)?;
            let v_repr = py_v.bind(py).repr()?.extract::<String>()?;
            out.push_str(&k_repr);
            out.push_str(": ");
            out.push_str(&v_repr);
        }
        out.push_str("})");
        Ok(out)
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
        intern_persistent_map(py, self.inner.insert(k, v))
    }

    fn delete(&self, py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<PyObject> {
        let Some(k) = extract_optional_str_key(py, key)? else {
            return Err(PyKeyError::new_err((key.clone().unbind(),)));
        };
        if !self.inner.contains_key(k.as_ref()) {
            return Err(PyKeyError::new_err(k.to_string()));
        }
        intern_persistent_map(py, self.inner.remove(k.as_ref()))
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

    fn __contains__(&self, py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<bool> {
        let m = self.mut_ref()?;
        let Some(k) = extract_optional_str_key(py, key)? else {
            return Ok(false);
        };
        Ok(m.contains_key(k.as_ref()))
    }

    fn __getitem__(&self, py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<PyObject> {
        let m = self.mut_ref()?;
        let Some(k) = extract_optional_str_key(py, key)? else {
            return Err(PyKeyError::new_err((key.clone().unbind(),)));
        };
        match m.get(k.as_ref()) {
            Some(v) => value_to_py(py, v),
            None => Err(PyKeyError::new_err(k.to_string())),
        }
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

    fn __delitem__(&mut self, py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<()> {
        let Some(k) = extract_optional_str_key(py, key)? else {
            return Err(PyKeyError::new_err((key.clone().unbind(),)));
        };
        let m = self.mut_mut()?;
        if m.remove(k.as_ref()).is_none() {
            return Err(PyKeyError::new_err(k.to_string()));
        }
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
        let Some(k) = extract_optional_str_key(py, key)? else {
            return Ok(default.unwrap_or_else(|| py.None()));
        };
        match m.get(k.as_ref()) {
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
        let Some(k) = extract_optional_str_key(py, key)? else {
            return match default {
                Some(d) => Ok(d),
                None => Err(PyKeyError::new_err((key.clone().unbind(),))),
            };
        };
        let m = self.mut_mut()?;
        match m.remove(k.as_ref()) {
            Some(val) => value_to_py(py, &val),
            None => match default {
                Some(d) => Ok(d),
                None => Err(PyKeyError::new_err(k.to_string())),
            },
        }
    }

    fn finish(&mut self, py: Python<'_>) -> PyResult<PyObject> {
        let m = self
            .inner
            .take()
            .ok_or_else(|| PyValueError::new_err("mutation has been finished"))?;
        intern_persistent_map(py, m.finish())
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

#[pyfunction]
#[pyo3(signature = (cls, mapping=None))]
fn construct_persistent_map(
    py: Python<'_>,
    cls: &Bound<'_, PyType>,
    mapping: Option<&Bound<'_, PyAny>>,
) -> PyResult<PyObject> {
    let inner = match mapping {
        None => PersistentMap::empty(),
        Some(obj) if obj.is_none() => PersistentMap::empty(),
        Some(obj) => {
            if let Ok(pm) = obj.downcast::<PyPersistentMap>() {
                pm.get().inner.clone()
            } else {
                match py_to_value(py, obj)? {
                    Value::Map(m) => m,
                    _ => {
                        return Err(PyTypeError::new_err(
                            "PersistentMap requires a mapping or None",
                        ));
                    }
                }
            }
        }
    };
    let pm_cls = PERSISTENT_MAP_CLS
        .get(py)
        .ok_or_else(|| PyValueError::new_err("PersistentMap is not initialized"))?
        .bind(py);
    if cls.is(pm_cls) {
        intern_persistent_map(py, inner)
    } else {
        alloc_persistent_map_for_cls(py, cls, inner)
    }
}

pub(crate) fn parse_map_updates(
    py: Python<'_>,
    updates: &Bound<'_, PyAny>,
    delete_sentinel: &Bound<'_, PyAny>,
) -> PyResult<Vec<(Arc<str>, MapUpdateOp)>> {
    if let Ok(pm) = updates.downcast::<PyPersistentMap>() {
        let mut ops = Vec::with_capacity(pm.get().inner.len());
        for (k, v) in pm.get().inner.iter() {
            ops.push((k.clone(), MapUpdateOp::Set(v.clone())));
        }
        return Ok(ops);
    }
    if updates.is_exact_instance_of::<PyDict>() {
        let dict = updates.downcast::<PyDict>()?;
        let mut ops = Vec::with_capacity(dict.len());
        for (k, v) in dict.iter() {
            let sub = extract_str_key(py, &k)?;
            if v.is(delete_sentinel) {
                ops.push((sub, MapUpdateOp::Delete));
            } else {
                ops.push((sub, MapUpdateOp::Set(py_to_value(py, &v)?)));
            }
        }
        return Ok(ops);
    }
    let items = updates.call_method0("items")?;
    let mut ops = Vec::new();
    for pair in items.try_iter()? {
        let pair = pair?;
        let (k, v): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
        let sub = extract_str_key(py, &k)?;
        if v.is(delete_sentinel) {
            ops.push((sub, MapUpdateOp::Delete));
        } else {
            ops.push((sub, MapUpdateOp::Set(py_to_value(py, &v)?)));
        }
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
    } else if immutables_map_type(py).is_some_and(|cls| current.is_instance(cls).unwrap_or(false)) {
        let m = match py_to_value(py, current)? {
            Value::Map(m) => m,
            _ => unreachable!("immutables.Map always converts to Value::Map"),
        };
        (m, true)
    } else if current.is_instance(mapping_type(py)?)? {
        let m = match py_to_value(py, current)? {
            Value::Map(m) => m,
            _ => unreachable!("Mapping always converts to Value::Map"),
        };
        (m, false)
    } else {
        (PersistentMap::empty(), false)
    };

    let ops = parse_map_updates(py, updates, delete_sentinel)?;
    let (updated, touched, changed) = apply_map_updates_with_base(&base, was_map, &ops);
    let py_map = intern_persistent_map(py, updated)?;
    let touched_strs: Vec<&str> = touched.iter().map(|s| s.as_ref()).collect();
    let py_touched = PyTuple::new(py, touched_strs)?.unbind();
    Ok((py_map, py_touched, changed))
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
        character_location_bridge::register_native_callbacks(&mut registry);
        clock_timers_bridge::register_native_callbacks(&mut registry);
    }

    m.add("ABI_VERSION", ABI_VERSION)?;
    m.add_class::<PyMapInit>()?;
    m.add_class::<PyPersistentMap>()?;
    m.add_class::<PyPersistentMapMutation>()?;
    m.add_class::<PySchemaRegistry>()?;
    m.add_class::<PyCommitRouter>()?;
    m.add_class::<PyRustAction>()?;
    m.add_class::<PyRustCharacter>()?;
    m.add_class::<PyRustGameState>()?;
    m.add_class::<PyRustStateBatch>()?;
    m.add_class::<PyActionSchedulerCore>()?;
    m.add_class::<PyHookIndex>()?;
    m.add_class::<PyTriggerTrackerCore>()?;
    m.add_class::<PyEventTableCore>()?;
    m.add_class::<PyPluginLifecycleCore>()?;
    m.add_class::<PyKernelEngine>()?;
    m.add_class::<PyRustConditionFilter>()?;
    m.add_class::<PyRustBoolExpr>()?;
    m.add_class::<PyRustFormulaExpr>()?;
    m.add_class::<PyRustCompiledHook>()?;
    m.add_class::<PyRustCharacterPredicate>()?;
    m.add_class::<PyRustSymbolEngine>()?;
    m.add_class::<PyRustSymbolQuery>()?;
    m.add_function(wrap_pyfunction!(expr_register_action_end_hook, m)?)?;
    m.add_function(wrap_pyfunction!(expr_register_time_elapse_hook, m)?)?;
    m.add_class::<PyRustSamplingRng>()?;
    m.add_class::<PyRustWeightedDistribution>()?;
    m.add_class::<PyRustSeasonalCalendar>()?;
    m.add_class::<PyRustPlayerContextIndex>()?;
    m.add_class::<PyWalkingRoutingTable>()?;
    m.add_function(wrap_pyfunction!(walking_movement_plugin_info, m)?)?;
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

    let base_cls = m.getattr("_PersistentMapBase")?;
    let base_new = base_cls.getattr("__new__")?;
    let _ = BASE_MAP_NEW.set(py, base_new.unbind());

    let ns = PyDict::new(py);
    ns.set_item("_Base", &base_cls)?;
    ns.set_item("_construct", wrap_pyfunction!(construct_persistent_map, m)?)?;
    py.run(
        c"
class PersistentMap(_Base):
    __slots__ = ()
    __module__ = 'Script.Kernel._erark_rust'
    def __new__(cls, mapping=None):
        return _construct(cls, mapping)
",
        Some(&ns),
        Some(&ns),
    )?;
    let pm_cls = ns
        .get_item("PersistentMap")?
        .ok_or_else(|| PyValueError::new_err("failed to build PersistentMap class"))?
        .downcast_into::<PyType>()?;
    let _ = PERSISTENT_MAP_CLS.set(py, pm_cls.clone().unbind());
    mapping_type(py)?.call_method1("register", (&pm_cls,))?;
    m.add("PersistentMap", pm_cls)?;
    Ok(())
}

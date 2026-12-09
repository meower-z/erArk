use std::sync::Arc;

use erark_core::MapUpdateOp;
use interaction_target::{
    apply_holding_delta, apply_targeted_by_delta, build_holding_from_pairs,
    build_targeted_by_from_pairs, compute_hold_duration, holders_add, holders_remove,
    holders_remove_many,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

use crate::{PyPersistentMap, extract_str_key, intern_persistent_map, value_to_py};

fn extract_optional_str(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Option<Arc<str>>> {
    if obj.is_none() {
        return Ok(None);
    }
    Ok(Some(extract_str_key(py, obj)?))
}

fn extract_str_arcs(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Vec<Arc<str>>> {
    let mut out = Vec::new();
    for item in obj.try_iter()? {
        let item = item?;
        out.push(extract_str_key(py, &item)?);
    }
    Ok(out)
}

fn updates_to_py_dict(
    py: Python<'_>,
    updates: Vec<(Arc<str>, MapUpdateOp)>,
    delete_sentinel: &Bound<'_, PyAny>,
) -> PyResult<Py<PyDict>> {
    let out = PyDict::new(py);
    for (key, op) in updates {
        match op {
            MapUpdateOp::Delete => out.set_item(key.as_ref(), delete_sentinel)?,
            MapUpdateOp::Set(val) => out.set_item(key.as_ref(), value_to_py(py, &val)?)?,
        }
    }
    Ok(out.unbind())
}

#[pyfunction]
pub(crate) fn interaction_target_build_targeted_by(
    py: Python<'_>,
    pairs: &Bound<'_, PyAny>,
) -> PyResult<PyObject> {
    let mut entries: Vec<(Arc<str>, Arc<str>)> = Vec::new();
    for pair in pairs.try_iter()? {
        let pair = pair?;
        let (who_obj, target_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
        let who = extract_str_key(py, &who_obj)?;
        let target = extract_str_key(py, &target_obj)?;
        entries.push((who, target));
    }
    let built = build_targeted_by_from_pairs(entries);
    intern_persistent_map(py, built)
}

#[pyfunction]
pub(crate) fn interaction_target_apply_targeted_by_delta(
    py: Python<'_>,
    current: &PyPersistentMap,
    transitions: &Bound<'_, PyAny>,
    delete_sentinel: &Bound<'_, PyAny>,
) -> PyResult<Py<PyDict>> {
    let mut rust_transitions: Vec<(Arc<str>, Option<Arc<str>>, Option<Arc<str>>)> = Vec::new();
    for item in transitions.try_iter()? {
        let item = item?;
        let (who_obj, old_obj, new_obj): (
            Bound<'_, PyAny>,
            Bound<'_, PyAny>,
            Bound<'_, PyAny>,
        ) = item.extract()?;
        let who = extract_str_key(py, &who_obj)?;
        let old_target = extract_optional_str(py, &old_obj)?;
        let new_target = extract_optional_str(py, &new_obj)?;
        rust_transitions.push((who, old_target, new_target));
    }
    let updates = apply_targeted_by_delta(&current.inner, &rust_transitions);
    updates_to_py_dict(py, updates, delete_sentinel)
}

#[pyfunction]
pub(crate) fn interaction_target_build_holding(
    py: Python<'_>,
    pairs: &Bound<'_, PyAny>,
) -> PyResult<PyObject> {
    let mut entries: Vec<(Arc<str>, Vec<Arc<str>>)> = Vec::new();
    for pair in pairs.try_iter()? {
        let pair = pair?;
        let (target_obj, holders_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
        let target = extract_str_key(py, &target_obj)?;
        let holders = extract_str_arcs(py, &holders_obj)?;
        entries.push((target, holders));
    }
    let built = build_holding_from_pairs(entries);
    intern_persistent_map(py, built)
}

#[pyfunction]
pub(crate) fn interaction_target_apply_holding_delta(
    py: Python<'_>,
    current: &PyPersistentMap,
    transitions: &Bound<'_, PyAny>,
    delete_sentinel: &Bound<'_, PyAny>,
) -> PyResult<Py<PyDict>> {
    let mut rust_transitions: Vec<(Arc<str>, Vec<Arc<str>>, Vec<Arc<str>>)> = Vec::new();
    for item in transitions.try_iter()? {
        let item = item?;
        let (target_obj, old_obj, new_obj): (
            Bound<'_, PyAny>,
            Bound<'_, PyAny>,
            Bound<'_, PyAny>,
        ) = item.extract()?;
        let target = extract_str_key(py, &target_obj)?;
        let old_holders = extract_str_arcs(py, &old_obj)?;
        let new_holders = extract_str_arcs(py, &new_obj)?;
        rust_transitions.push((target, old_holders, new_holders));
    }
    let updates = apply_holding_delta(&current.inner, &rust_transitions);
    updates_to_py_dict(py, updates, delete_sentinel)
}

#[pyfunction]
pub(crate) fn interaction_target_holders_add(
    py: Python<'_>,
    current: &Bound<'_, PyAny>,
    initiator: &Bound<'_, PyAny>,
) -> PyResult<Py<PyTuple>> {
    let cur = extract_str_arcs(py, current)?;
    let init = extract_str_key(py, initiator)?;
    let updated = holders_add(&cur, init.as_ref());
    let refs: Vec<&str> = updated.iter().map(|s| s.as_ref()).collect();
    Ok(PyTuple::new(py, refs)?.unbind())
}

#[pyfunction]
pub(crate) fn interaction_target_holders_remove(
    py: Python<'_>,
    current: &Bound<'_, PyAny>,
    initiator: &Bound<'_, PyAny>,
) -> PyResult<Py<PyTuple>> {
    let cur = extract_str_arcs(py, current)?;
    let init = extract_str_key(py, initiator)?;
    let updated = holders_remove(&cur, init.as_ref());
    let refs: Vec<&str> = updated.iter().map(|s| s.as_ref()).collect();
    Ok(PyTuple::new(py, refs)?.unbind())
}

#[pyfunction]
pub(crate) fn interaction_target_holders_remove_many(
    py: Python<'_>,
    current: &Bound<'_, PyAny>,
    initiators: &Bound<'_, PyAny>,
) -> PyResult<Py<PyTuple>> {
    let cur = extract_str_arcs(py, current)?;
    let rem = extract_str_arcs(py, initiators)?;
    let updated = holders_remove_many(&cur, &rem);
    let refs: Vec<&str> = updated.iter().map(|s| s.as_ref()).collect();
    Ok(PyTuple::new(py, refs)?.unbind())
}

#[pyfunction]
pub(crate) fn interaction_target_compute_hold_duration(
    clock: i64,
    holder_end_times: Vec<i64>,
) -> i64 {
    compute_hold_duration(clock, &holder_end_times)
}

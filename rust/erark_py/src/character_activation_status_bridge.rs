use std::collections::HashSet;

use character_activation_status::{
    ActivationError, apply_active_delta, sort_character_keys, update_archived_field,
};
use erark_core::{PersistentMap, Value};
use pyo3::exceptions::{PyKeyError, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyString, PyTuple};

use crate::{PyPersistentMap, intern_persistent_map, py_to_value};

fn extract_str_vec(obj: &Bound<'_, PyAny>, reject_bare_str: bool) -> PyResult<Vec<String>> {
    if reject_bare_str && obj.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(
            "expected an iterable of str, not str",
        ));
    }
    let mut out = Vec::new();
    for item in obj.try_iter()? {
        let item = item?;
        if !item.is_exact_instance_of::<PyString>() {
            return Err(PyTypeError::new_err("character key must be an exact str"));
        }
        out.push(item.extract::<String>()?);
    }
    Ok(out)
}

fn activation_err_to_py(err: ActivationError) -> PyErr {
    match err {
        ActivationError::CharacterNotFound(who) => PyKeyError::new_err(who),
        ActivationError::InvalidCharacterKey => PyValueError::new_err(err.to_string()),
        ActivationError::SingleLocationViolation(_)
        | ActivationError::InvalidOffstageArchive(_)
        | ActivationError::StateValueMismatch { .. }
        | ActivationError::CharacterAlreadyExists(_)
        | ActivationError::CharacterNotHibernated(_)
        | ActivationError::KernelState(_) => PyRuntimeError::new_err(err.to_string()),
    }
}

fn extract_persistent_map(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<PersistentMap> {
    if let Ok(pm) = obj.downcast::<PyPersistentMap>() {
        return Ok(pm.get().inner.clone());
    }
    match py_to_value(py, obj)? {
        Value::Map(m) => Ok(m),
        _ => Err(PyTypeError::new_err("expected a mapping")),
    }
}

#[pyfunction]
pub(crate) fn cas_sort_character_keys(
    py: Python<'_>,
    keys: &Bound<'_, PyAny>,
) -> PyResult<Py<PyTuple>> {
    let raw = extract_str_vec(keys, true)?;
    let sorted = sort_character_keys(raw);
    Ok(PyTuple::new(py, sorted)?.unbind())
}

#[pyfunction]
pub(crate) fn cas_apply_active_delta(
    py: Python<'_>,
    base: &Bound<'_, PyAny>,
    added: &Bound<'_, PyAny>,
    removed: &Bound<'_, PyAny>,
) -> PyResult<Py<PyTuple>> {
    let base_vec = extract_str_vec(base, true)?;
    let added_vec = extract_str_vec(added, true)?;
    let removed_vec = extract_str_vec(removed, true)?;
    let updated = apply_active_delta(&base_vec, &added_vec, &removed_vec);
    Ok(PyTuple::new(py, updated)?.unbind())
}

#[pyfunction]
pub(crate) fn cas_update_archived_field(
    py: Python<'_>,
    char_data: &Bound<'_, PyAny>,
    who: &str,
    key: &str,
    old: &Bound<'_, PyAny>,
    new: &Bound<'_, PyAny>,
) -> PyResult<PyObject> {
    let map = extract_persistent_map(py, char_data)?;
    let old_val = py_to_value(py, old)?;
    let new_val = py_to_value(py, new)?;
    let updated = update_archived_field(&map, who, key, &old_val, new_val)
        .map_err(activation_err_to_py)?;
    intern_persistent_map(py, updated)
}

#[pyfunction]
pub(crate) fn cas_check_single_location(
    py: Python<'_>,
    active_keys: &Bound<'_, PyAny>,
    offstage: &Bound<'_, PyAny>,
) -> PyResult<()> {
    if offstage.is_none() {
        return Ok(());
    }
    let archive = extract_persistent_map(py, offstage)?;
    let active_set: HashSet<String> = extract_str_vec(active_keys, true)?.into_iter().collect();
    for (who, entry) in archive.iter() {
        if !matches!(entry, Value::Map(_)) {
            return Err(PyRuntimeError::new_err(format!(
                "invalid offstage archive: entry for {who:?} must be a map"
            )));
        }
        if active_set.contains(who.as_ref()) {
            return Err(PyRuntimeError::new_err(
                ActivationError::SingleLocationViolation(who.to_string()).to_string(),
            ));
        }
    }
    Ok(())
}

use std::sync::Arc;

use character_location::{apply_occupancy_delta, build_by_location_from_pairs};
use erark_core::MapUpdateOp;
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::{PyPersistentMap, extract_str_key, intern_persistent_map, value_to_py};

fn extract_optional_str(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Option<Arc<str>>> {
    if obj.is_none() {
        return Ok(None);
    }
    Ok(Some(extract_str_key(py, obj)?))
}

#[pyfunction]
pub(crate) fn character_location_build_index(
    py: Python<'_>,
    pairs: &Bound<'_, PyAny>,
) -> PyResult<PyObject> {
    let mut entries: Vec<(Arc<str>, Arc<str>)> = Vec::new();
    for pair in pairs.try_iter()? {
        let pair = pair?;
        let (who_obj, loc_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
        let who = extract_str_key(py, &who_obj)?;
        let loc = extract_str_key(py, &loc_obj)?;
        entries.push((who, loc));
    }
    let built = build_by_location_from_pairs(entries);
    intern_persistent_map(py, built)
}

#[pyfunction]
pub(crate) fn character_location_apply_delta(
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
        let old_loc = extract_optional_str(py, &old_obj)?;
        let new_loc = extract_optional_str(py, &new_obj)?;
        rust_transitions.push((who, old_loc, new_loc));
    }
    let updates = apply_occupancy_delta(&current.inner, &rust_transitions);
    let out = PyDict::new(py);
    for (loc, op) in updates {
        match op {
            MapUpdateOp::Delete => out.set_item(loc.as_ref(), delete_sentinel)?,
            MapUpdateOp::Set(val) => out.set_item(loc.as_ref(), value_to_py(py, &val)?)?,
        }
    }
    Ok(out.unbind())
}

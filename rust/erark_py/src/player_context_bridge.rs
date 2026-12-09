use std::sync::Arc;

use erark_core::MapUpdateOp;
use player_context::{
    PlayerContextIndex, apply_same_room_map_delta, build_same_room_from_bucket_map,
    build_same_room_index_map,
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

fn extract_entries(
    py: Python<'_>,
    entries: &Bound<'_, PyAny>,
) -> PyResult<Vec<(Arc<str>, Option<Arc<str>>)>> {
    let mut out = Vec::new();
    for item in entries.try_iter()? {
        let item = item?;
        let (who_obj, loc_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = item.extract()?;
        let who = extract_str_key(py, &who_obj)?;
        let loc = extract_optional_str(py, &loc_obj)?;
        out.push((who, loc));
    }
    Ok(out)
}

fn extract_bucket(py: Python<'_>, bucket: &Bound<'_, PyAny>) -> PyResult<Vec<Arc<str>>> {
    let mut out = Vec::new();
    for item in bucket.try_iter()? {
        let item = item?;
        out.push(extract_str_key(py, &item)?);
    }
    Ok(out)
}

fn extract_transitions(
    py: Python<'_>,
    transitions: &Bound<'_, PyAny>,
) -> PyResult<Vec<(Arc<str>, bool)>> {
    let mut out = Vec::new();
    for item in transitions.try_iter()? {
        let item = item?;
        let (who_obj, in_room): (Bound<'_, PyAny>, bool) = item.extract()?;
        let who = extract_str_key(py, &who_obj)?;
        out.push((who, in_room));
    }
    Ok(out)
}

#[pyclass(frozen, name = "RustPlayerContextIndex")]
pub(crate) struct PyRustPlayerContextIndex {
    inner: PlayerContextIndex,
}

#[pymethods]
impl PyRustPlayerContextIndex {
    #[staticmethod]
    fn empty() -> Self {
        Self {
            inner: PlayerContextIndex::empty(),
        }
    }

    #[staticmethod]
    #[pyo3(signature = (protagonist, location, entries))]
    fn build(
        py: Python<'_>,
        protagonist: Option<&str>,
        location: Option<&str>,
        entries: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let rust_entries = extract_entries(py, entries)?;
        Ok(Self {
            inner: PlayerContextIndex::build(protagonist, location, rust_entries),
        })
    }

    #[staticmethod]
    fn from_room_bucket(
        py: Python<'_>,
        protagonist: &str,
        location: &str,
        bucket: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let members = extract_bucket(py, bucket)?;
        Ok(Self {
            inner: PlayerContextIndex::from_room_bucket(protagonist, location, members),
        })
    }

    #[staticmethod]
    fn from_persistent_map(map: &PyPersistentMap) -> Option<Self> {
        PlayerContextIndex::from_persistent_map(&map.inner).map(|inner| Self { inner })
    }

    fn to_persistent_map(&self, py: Python<'_>) -> PyResult<PyObject> {
        intern_persistent_map(py, self.inner.to_persistent_map())
    }

    fn apply_delta(&self, py: Python<'_>, transitions: &Bound<'_, PyAny>) -> PyResult<Self> {
        let rust_transitions = extract_transitions(py, transitions)?;
        Ok(Self {
            inner: self.inner.apply_delta(&rust_transitions),
        })
    }

    #[getter]
    fn protagonist(&self) -> Option<&str> {
        self.inner.protagonist()
    }

    #[getter]
    fn location(&self) -> Option<&str> {
        self.inner.location()
    }

    #[pyo3(signature = (include_protagonist=false))]
    fn same_room_characters(
        &self,
        py: Python<'_>,
        include_protagonist: bool,
    ) -> PyResult<Py<PyTuple>> {
        let slice = self.inner.same_room_characters(include_protagonist);
        let items: Vec<&str> = slice.iter().map(|s| s.as_ref()).collect();
        Ok(PyTuple::new(py, items)?.unbind())
    }

    fn in_same_room(&self, who: &str) -> bool {
        self.inner.in_same_room(who)
    }

    fn default_room_target(&self) -> Option<&str> {
        self.inner.default_room_target()
    }

    fn can_see(&self, who: &str) -> bool {
        self.inner.can_see(who)
    }
}

#[pyfunction]
#[pyo3(signature = (protagonist, location, entries))]
pub(crate) fn player_context_build_index(
    py: Python<'_>,
    protagonist: Option<&str>,
    location: Option<&str>,
    entries: &Bound<'_, PyAny>,
) -> PyResult<PyObject> {
    let rust_entries = extract_entries(py, entries)?;
    let built = build_same_room_index_map(protagonist, location, rust_entries);
    intern_persistent_map(py, built)
}

#[pyfunction]
pub(crate) fn player_context_build_from_bucket(
    py: Python<'_>,
    protagonist: &str,
    location: &str,
    bucket: &Bound<'_, PyAny>,
) -> PyResult<PyObject> {
    let members = extract_bucket(py, bucket)?;
    let built = build_same_room_from_bucket_map(protagonist, location, members);
    intern_persistent_map(py, built)
}

#[pyfunction]
pub(crate) fn player_context_apply_delta(
    py: Python<'_>,
    current: &PyPersistentMap,
    transitions: &Bound<'_, PyAny>,
    delete_sentinel: &Bound<'_, PyAny>,
) -> PyResult<Py<PyDict>> {
    let rust_transitions = extract_transitions(py, transitions)?;
    let updates = apply_same_room_map_delta(&current.inner, &rust_transitions);
    let out = PyDict::new(py);
    for (field, op) in updates {
        match op {
            MapUpdateOp::Delete => out.set_item(field.as_ref(), delete_sentinel)?,
            MapUpdateOp::Set(val) => out.set_item(field.as_ref(), value_to_py(py, &val)?)?,
        }
    }
    Ok(out.unbind())
}

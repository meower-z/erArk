use action_history::{
    ActionHistoryError, ActionRecord, CompletionStatus, HISTORY_KEY, MAX_HISTORY,
    append_record_value, has_recent_action, has_recent_action_in_map, last_action,
    last_action_id, last_action_id_in_map, last_action_in_map, on_end_action, plugin_manifest,
    recent_action_count, recent_action_count_in_map, recent_action_ids, recent_action_ids_in_map,
    recent_actions, recent_actions_in_map, record_completed_action,
};
use erark_core::CallbackTarget;
use pyo3::exceptions::{PyKeyError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyTuple};

use crate::state_bridge::{PyRustAction, PyRustGameState};
use crate::{PyPersistentMap, py_to_value, value_to_py};

fn action_history_err_to_py(err: ActionHistoryError) -> PyErr {
    match err {
        ActionHistoryError::CharacterNotFound(who) => PyKeyError::new_err(who),
        other => PyValueError::new_err(other.to_string()),
    }
}

fn extract_exact_i64(obj: &Bound<'_, PyAny>, field: &str) -> PyResult<i64> {
    if !obj.is_exact_instance_of::<PyInt>() {
        return Err(PyTypeError::new_err(format!("{field} must be exact int")));
    }
    obj.extract::<i64>()
        .map_err(|_| PyValueError::new_err(format!("{field} overflows i64")))
}

fn record_to_py_tuple(py: Python<'_>, rec: &ActionRecord) -> PyResult<Py<PyTuple>> {
    let action_data = value_to_py(py, rec.action_data())?;
    let tup = (
        rec.action_id().as_ref(),
        action_data,
        rec.start(),
        rec.duration(),
        rec.status().as_str(),
        rec.interrupted_at(),
    )
        .into_pyobject(py)?;
    Ok(tup.unbind())
}

fn records_to_py_tuple(py: Python<'_>, records: &[ActionRecord]) -> PyResult<Py<PyTuple>> {
    if records.is_empty() {
        return Ok(PyTuple::empty(py).unbind());
    }
    let mut items = Vec::with_capacity(records.len());
    for rec in records {
        items.push(record_to_py_tuple(py, rec)?);
    }
    Ok(PyTuple::new(py, items)?.unbind())
}

#[pyfunction]
pub(crate) fn action_history_on_end_action(
    py: Python<'_>,
    state: &PyRustGameState,
    action: &PyRustAction,
) -> PyResult<PyRustGameState> {
    let core_act = action.frozen_core_action(py)?;
    let next = on_end_action(&state.inner, &core_act).map_err(action_history_err_to_py)?;
    Ok(PyRustGameState::from_inner(next))
}

#[pyfunction]
pub(crate) fn action_history_record_state(
    py: Python<'_>,
    state: &PyRustGameState,
    action: &PyRustAction,
) -> PyResult<PyRustGameState> {
    let core_act = action.frozen_core_action(py)?;
    let next =
        record_completed_action(&state.inner, &core_act).map_err(action_history_err_to_py)?;
    Ok(PyRustGameState::from_inner(next))
}

#[pyfunction]
#[pyo3(signature = (char_data, action_id, action_data, start, duration, status, interrupted_at=None))]
#[allow(clippy::too_many_arguments)]
pub(crate) fn action_history_append_from_data(
    py: Python<'_>,
    char_data: &PyPersistentMap,
    action_id: &str,
    action_data: &Bound<'_, PyAny>,
    start: &Bound<'_, PyAny>,
    duration: &Bound<'_, PyAny>,
    status: &str,
    interrupted_at: Option<&Bound<'_, PyAny>>,
) -> PyResult<PyObject> {
    let start_val = extract_exact_i64(start, "start")?;
    let duration_val = extract_exact_i64(duration, "duration")?;
    let parsed_interrupted = match interrupted_at {
        None => None,
        Some(obj) if obj.is_none() => None,
        Some(obj) => Some(extract_exact_i64(obj, "interrupted_at")?),
    };
    let completion = match status {
        "finished" => {
            if parsed_interrupted.is_some() {
                return Err(PyValueError::new_err(
                    "finished action cannot have interrupted_at",
                ));
            }
            CompletionStatus::Finished
        }
        "interrupted" => {
            let Some(at) = parsed_interrupted else {
                return Err(PyTypeError::new_err(
                    "interrupted action requires int interrupted_at",
                ));
            };
            CompletionStatus::Interrupted { at }
        }
        "in_progress" => {
            return Err(action_history_err_to_py(
                ActionHistoryError::ActionNotCompleted,
            ));
        }
        other => {
            return Err(PyValueError::new_err(format!(
                "unknown action status {other:?}"
            )));
        }
    };
    let frozen_data = py_to_value(py, action_data)?;
    let record = ActionRecord::new(action_id, frozen_data, start_val, duration_val, completion)
        .map_err(action_history_err_to_py)?;
    let updated =
        append_record_value(char_data.inner.get(HISTORY_KEY), &record)
            .map_err(action_history_err_to_py)?;
    value_to_py(py, &updated)
}

#[pyfunction]
pub(crate) fn action_history_recent_state(
    py: Python<'_>,
    state: &PyRustGameState,
    who: &str,
) -> PyResult<Py<PyTuple>> {
    let recs = recent_actions(&state.inner, who).map_err(action_history_err_to_py)?;
    records_to_py_tuple(py, &recs)
}

#[pyfunction]
pub(crate) fn action_history_recent_from_data(
    py: Python<'_>,
    char_data: &PyPersistentMap,
) -> PyResult<Py<PyTuple>> {
    let recs = recent_actions_in_map(&char_data.inner).map_err(action_history_err_to_py)?;
    records_to_py_tuple(py, &recs)
}

#[pyfunction]
pub(crate) fn action_history_last_state(
    py: Python<'_>,
    state: &PyRustGameState,
    who: &str,
) -> PyResult<PyObject> {
    match last_action(&state.inner, who).map_err(action_history_err_to_py)? {
        Some(rec) => Ok(record_to_py_tuple(py, &rec)?.into_any()),
        None => Ok(py.None()),
    }
}

#[pyfunction]
pub(crate) fn action_history_last_from_data(
    py: Python<'_>,
    char_data: &PyPersistentMap,
) -> PyResult<PyObject> {
    match last_action_in_map(&char_data.inner).map_err(action_history_err_to_py)? {
        Some(rec) => Ok(record_to_py_tuple(py, &rec)?.into_any()),
        None => Ok(py.None()),
    }
}

#[pyfunction]
pub(crate) fn action_history_last_id_state(
    state: &PyRustGameState,
    who: &str,
) -> PyResult<Option<String>> {
    Ok(last_action_id(&state.inner, who)
        .map_err(action_history_err_to_py)?
        .map(|s| s.to_string()))
}

#[pyfunction]
pub(crate) fn action_history_last_id_from_data(
    char_data: &PyPersistentMap,
) -> PyResult<Option<String>> {
    Ok(last_action_id_in_map(&char_data.inner)
        .map_err(action_history_err_to_py)?
        .map(|s| s.to_string()))
}

#[pyfunction]
pub(crate) fn action_history_recent_ids_state(
    py: Python<'_>,
    state: &PyRustGameState,
    who: &str,
) -> PyResult<Py<PyTuple>> {
    let ids = recent_action_ids(&state.inner, who).map_err(action_history_err_to_py)?;
    let refs: Vec<&str> = ids.iter().map(|s| s.as_ref()).collect();
    Ok(PyTuple::new(py, refs)?.unbind())
}

#[pyfunction]
pub(crate) fn action_history_recent_ids_from_data(
    py: Python<'_>,
    char_data: &PyPersistentMap,
) -> PyResult<Py<PyTuple>> {
    let ids = recent_action_ids_in_map(&char_data.inner).map_err(action_history_err_to_py)?;
    let refs: Vec<&str> = ids.iter().map(|s| s.as_ref()).collect();
    Ok(PyTuple::new(py, refs)?.unbind())
}

#[pyfunction]
pub(crate) fn action_history_has_recent_state(
    state: &PyRustGameState,
    who: &str,
    action_id: &str,
) -> PyResult<bool> {
    has_recent_action(&state.inner, who, action_id).map_err(action_history_err_to_py)
}

#[pyfunction]
pub(crate) fn action_history_has_recent_in_data(
    char_data: &PyPersistentMap,
    action_id: &str,
) -> PyResult<bool> {
    has_recent_action_in_map(&char_data.inner, action_id).map_err(action_history_err_to_py)
}

#[pyfunction]
pub(crate) fn action_history_count_recent_state(
    state: &PyRustGameState,
    who: &str,
    action_id: &str,
) -> PyResult<usize> {
    recent_action_count(&state.inner, who, action_id).map_err(action_history_err_to_py)
}

#[pyfunction]
pub(crate) fn action_history_count_recent_in_data(
    char_data: &PyPersistentMap,
    action_id: &str,
) -> PyResult<usize> {
    recent_action_count_in_map(&char_data.inner, action_id).map_err(action_history_err_to_py)
}

#[pyfunction]
pub(crate) fn action_history_plugin_info(py: Python<'_>) -> PyResult<Py<PyDict>> {
    let manifest = plugin_manifest();
    let info = PyDict::new(py);
    info.set_item("name", manifest.name.as_ref())?;
    info.set_item("history_key", HISTORY_KEY)?;
    info.set_item("max_history", MAX_HISTORY)?;

    let schemas = PyList::empty(py);
    for spec in &manifest.schemas {
        let entry = PyDict::new(py);
        entry.set_item("name", spec.name.as_ref())?;
        entry.set_item("scope", spec.scope.as_str())?;
        entry.set_item("has_rule", spec.has_rule)?;
        entry.set_item("default", value_to_py(py, &spec.default)?)?;
        schemas.append(entry)?;
    }
    info.set_item("schemas", schemas)?;

    let hooks = PyList::empty(py);
    for hook in &manifest.hooks {
        let entry = PyDict::new(py);
        entry.set_item("kind", hook.kind.as_str())?;
        entry.set_item("target", hook.target_name.as_ref())?;
        entry.set_item("priority", hook.priority)?;
        match &hook.callback {
            CallbackTarget::RustNative(sym) => {
                entry.set_item("callback_kind", "rust_native")?;
                entry.set_item("callback", sym.as_ref())?;
            }
            CallbackTarget::ExternalHandle(handle) => {
                entry.set_item("callback_kind", "external_handle")?;
                entry.set_item("callback", *handle)?;
            }
        }
        hooks.append(entry)?;
    }
    info.set_item("hooks", hooks)?;
    Ok(info.unbind())
}

use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

use action_state_deltas::{
    ActionDeltaWindow, DeltaError, FALLBACK_CLEANUP_PRIORITY, RESERVED_PREFIX, WINDOW_KEY,
    WhitelistSpec, apply_commit_to_state, apply_commit_to_window_maps, diff_from_commit_delta,
    diff_maps_whitelisted, numeric_delta, plugin_manifest, validate_attribute_key,
};
use erark_core::{CallbackTarget, CommitDelta, PersistentMap};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

use crate::state_bridge::PyRustGameState;
use crate::{
    PyPersistentMap, extract_str_key, intern_persistent_map, mapping_type, py_to_value, value_to_py,
};

fn delta_err_to_py(err: DeltaError) -> PyErr {
    PyValueError::new_err(err.to_string())
}

fn extract_str_vec(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
    if obj.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(
            "expected an iterable of str, not str",
        ));
    }
    let mut out = Vec::new();
    for item in obj.try_iter()? {
        let item = item?;
        out.push(extract_str_key(py, &item)?.to_string());
    }
    Ok(out)
}

fn extract_optional_str_vec(
    py: Python<'_>,
    obj: Option<&Bound<'_, PyAny>>,
) -> PyResult<Vec<String>> {
    match obj {
        None => Ok(Vec::new()),
        Some(v) if v.is_none() => Ok(Vec::new()),
        Some(v) => extract_str_vec(py, v),
    }
}

fn extract_optional_pm<'py>(
    obj: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyPersistentMap>>> {
    if obj.is_none() {
        return Ok(None);
    }
    let pm = obj
        .downcast::<PyPersistentMap>()
        .map_err(|_| PyTypeError::new_err("expected PersistentMap or None"))?;
    Ok(Some(pm.clone()))
}

struct OwnedCharEntry<'py> {
    who: String,
    before: Option<Bound<'py, PyPersistentMap>>,
    after: Option<Bound<'py, PyPersistentMap>>,
}

struct OwnedCharBatch<'py> {
    attr: String,
    entries: Vec<OwnedCharEntry<'py>>,
}

fn extract_char_entries<'py>(
    py: Python<'py>,
    obj: &Bound<'py, PyAny>,
) -> PyResult<Vec<OwnedCharEntry<'py>>> {
    let mut out = Vec::new();
    for item in obj.try_iter()? {
        let item = item?;
        let (who_obj, before_obj, after_obj): (
            Bound<'py, PyAny>,
            Bound<'py, PyAny>,
            Bound<'py, PyAny>,
        ) = item.extract()?;
        out.push(OwnedCharEntry {
            who: extract_str_key(py, &who_obj)?.to_string(),
            before: extract_optional_pm(&before_obj)?,
            after: extract_optional_pm(&after_obj)?,
        });
    }
    Ok(out)
}

fn extract_commit_delta(
    py: Python<'_>,
    char_keys_touched: &Bound<'_, PyAny>,
    global_keys_touched: &Bound<'_, PyAny>,
    roster_touched_obj: Option<&Bound<'_, PyAny>>,
) -> PyResult<CommitDelta> {
    let mut char_keys: BTreeMap<Arc<str>, BTreeSet<Arc<str>>> = BTreeMap::new();
    let pairs_iter = if char_keys_touched.is_exact_instance_of::<PyDict>()
        || char_keys_touched.is_instance(mapping_type(py)?)?
    {
        char_keys_touched.call_method0("items")?
    } else if char_keys_touched.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(
            "char_keys_touched must be a mapping or iterable of (key, whos) pairs",
        ));
    } else {
        char_keys_touched.clone()
    };

    for pair in pairs_iter.try_iter()? {
        let pair = pair?;
        let (key_obj, whos_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
        let key = extract_str_key(py, &key_obj)?;
        let whos: BTreeSet<Arc<str>> = extract_str_vec(py, &whos_obj)?
            .into_iter()
            .map(Arc::<str>::from)
            .collect();
        char_keys.entry(key).or_default().extend(whos);
    }

    let global_keys: BTreeSet<Arc<str>> = extract_str_vec(py, global_keys_touched)?
        .into_iter()
        .map(Arc::<str>::from)
        .collect();
    let roster_touched: BTreeSet<Arc<str>> = extract_optional_str_vec(py, roster_touched_obj)?
        .into_iter()
        .map(Arc::<str>::from)
        .collect();

    Ok(CommitDelta {
        char_keys,
        global_keys,
        roster_touched,
        cause: erark_core::CommitCause::Direct,
    })
}

fn build_whitelist(
    py: Python<'_>,
    char_whitelist: &Bound<'_, PyAny>,
    global_whitelist: &Bound<'_, PyAny>,
) -> PyResult<WhitelistSpec> {
    let mut wl = WhitelistSpec::new();
    for key in extract_str_vec(py, char_whitelist)? {
        wl.register_char_key(&key).map_err(delta_err_to_py)?;
    }
    for key in extract_str_vec(py, global_whitelist)? {
        wl.register_global_key(&key).map_err(delta_err_to_py)?;
    }
    Ok(wl)
}

#[pyfunction]
pub(crate) fn action_state_deltas_validate_key(key: &str) -> PyResult<String> {
    validate_attribute_key(key)
        .map(|k| k.to_string())
        .map_err(delta_err_to_py)
}

#[pyfunction]
pub(crate) fn action_state_deltas_numeric_delta(
    py: Python<'_>,
    before: &Bound<'_, PyAny>,
    after: &Bound<'_, PyAny>,
) -> PyResult<PyObject> {
    let bv = py_to_value(py, before)?;
    let av = py_to_value(py, after)?;
    match numeric_delta(&bv, &av) {
        Some(diff) => value_to_py(py, &diff),
        None => Ok(py.None()),
    }
}

#[pyfunction]
#[pyo3(signature = (existing_window, char_batches, before_global=None, after_global=None, touched_global_keys=None))]
pub(crate) fn action_state_deltas_merge_commit_maps<'py>(
    py: Python<'py>,
    existing_window: Option<&Bound<'py, PyPersistentMap>>,
    char_batches: &Bound<'py, PyAny>,
    before_global: Option<&Bound<'py, PyPersistentMap>>,
    after_global: Option<&Bound<'py, PyPersistentMap>>,
    touched_global_keys: Option<&Bound<'py, PyAny>>,
) -> PyResult<(bool, PyObject)> {
    let mut owned_batches: Vec<OwnedCharBatch<'py>> = Vec::new();
    for item in char_batches.try_iter()? {
        let item = item?;
        let (attr_obj, entries_obj): (Bound<'py, PyAny>, Bound<'py, PyAny>) = item.extract()?;
        let attr = extract_str_key(py, &attr_obj)?.to_string();
        let entries = extract_char_entries(py, &entries_obj)?;
        owned_batches.push(OwnedCharBatch { attr, entries });
    }

    let global_keys_owned = extract_optional_str_vec(py, touched_global_keys)?;
    let global_key_refs: Vec<&str> = global_keys_owned.iter().map(|s| s.as_str()).collect();

    let borrowed_batches: Vec<(&str, Vec<(&str, Option<&PersistentMap>, Option<&PersistentMap>)>)> =
        owned_batches
            .iter()
            .map(|batch| {
                let entries = batch
                    .entries
                    .iter()
                    .map(|e| {
                        (
                            e.who.as_str(),
                            e.before.as_ref().map(|pm| &pm.get().inner),
                            e.after.as_ref().map(|pm| &pm.get().inner),
                        )
                    })
                    .collect();
                (batch.attr.as_str(), entries)
            })
            .collect();

    let (changed, maybe_map) = apply_commit_to_window_maps(
        existing_window.map(|pm| &pm.get().inner),
        &borrowed_batches,
        before_global.map(|pm| &pm.get().inner),
        after_global.map(|pm| &pm.get().inner),
        &global_key_refs,
    )
    .map_err(delta_err_to_py)?;

    let py_map = match maybe_map {
        Some(m) => intern_persistent_map(py, m)?,
        None => py.None(),
    };
    Ok((changed, py_map))
}

#[pyfunction]
#[pyo3(signature = (char_entries, char_whitelist, before_global=None, after_global=None, global_whitelist=None))]
pub(crate) fn action_state_deltas_diff_maps<'py>(
    py: Python<'py>,
    char_entries: &Bound<'py, PyAny>,
    char_whitelist: &Bound<'py, PyAny>,
    before_global: Option<&Bound<'py, PyPersistentMap>>,
    after_global: Option<&Bound<'py, PyPersistentMap>>,
    global_whitelist: Option<&Bound<'py, PyAny>>,
) -> PyResult<PyObject> {
    let owned_entries = extract_char_entries(py, char_entries)?;
    let char_wl_owned = extract_str_vec(py, char_whitelist)?;
    for key in &char_wl_owned {
        validate_attribute_key(key).map_err(delta_err_to_py)?;
    }
    let global_wl_owned = extract_optional_str_vec(py, global_whitelist)?;
    for key in &global_wl_owned {
        validate_attribute_key(key).map_err(delta_err_to_py)?;
    }

    let borrowed_entries: Vec<(&str, Option<&PersistentMap>, Option<&PersistentMap>)> =
        owned_entries
            .iter()
            .map(|e| {
                (
                    e.who.as_str(),
                    e.before.as_ref().map(|pm| &pm.get().inner),
                    e.after.as_ref().map(|pm| &pm.get().inner),
                )
            })
            .collect();
    let char_wl_refs: Vec<&str> = char_wl_owned.iter().map(|s| s.as_str()).collect();
    let global_wl_refs: Vec<&str> = global_wl_owned.iter().map(|s| s.as_str()).collect();

    let win = diff_maps_whitelisted(
        &borrowed_entries,
        &char_wl_refs,
        before_global.map(|pm| &pm.get().inner),
        after_global.map(|pm| &pm.get().inner),
        &global_wl_refs,
    );
    match win.to_persistent_map() {
        Some(m) => intern_persistent_map(py, m),
        None => Ok(py.None()),
    }
}

#[pyfunction]
#[pyo3(signature = (window, visible_chars, include_globals=true))]
pub(crate) fn action_state_deltas_filter_window(
    py: Python<'_>,
    window: &Bound<'_, PyPersistentMap>,
    visible_chars: &Bound<'_, PyAny>,
    include_globals: bool,
) -> PyResult<PyObject> {
    let decoded =
        ActionDeltaWindow::from_persistent_map(&window.get().inner).map_err(delta_err_to_py)?;
    let visible_set: BTreeSet<Arc<str>> = extract_str_vec(py, visible_chars)?
        .into_iter()
        .map(Arc::<str>::from)
        .collect();
    let filtered = decoded.filter_targets(&visible_set, include_globals);
    match filtered.to_persistent_map() {
        Some(m) => intern_persistent_map(py, m),
        None => Ok(py.None()),
    }
}

#[pyfunction]
#[pyo3(signature = (before, after, char_keys_touched, global_keys_touched, char_whitelist, global_whitelist, roster_touched=None))]
#[allow(clippy::too_many_arguments)]
pub(crate) fn action_state_deltas_diff_commit_state(
    py: Python<'_>,
    before: &PyRustGameState,
    after: &PyRustGameState,
    char_keys_touched: &Bound<'_, PyAny>,
    global_keys_touched: &Bound<'_, PyAny>,
    char_whitelist: &Bound<'_, PyAny>,
    global_whitelist: &Bound<'_, PyAny>,
    roster_touched: Option<&Bound<'_, PyAny>>,
) -> PyResult<PyObject> {
    let delta = extract_commit_delta(py, char_keys_touched, global_keys_touched, roster_touched)?;
    let whitelist = build_whitelist(py, char_whitelist, global_whitelist)?;
    let win = diff_from_commit_delta(&before.inner, &after.inner, &delta, &whitelist);
    match win.to_persistent_map() {
        Some(m) => intern_persistent_map(py, m),
        None => Ok(py.None()),
    }
}

#[pyfunction]
#[pyo3(signature = (before, after, char_keys_touched, global_keys_touched, char_whitelist, global_whitelist, roster_touched=None))]
#[allow(clippy::too_many_arguments)]
pub(crate) fn action_state_deltas_apply_commit_state(
    py: Python<'_>,
    before: &PyRustGameState,
    after: &PyRustGameState,
    char_keys_touched: &Bound<'_, PyAny>,
    global_keys_touched: &Bound<'_, PyAny>,
    char_whitelist: &Bound<'_, PyAny>,
    global_whitelist: &Bound<'_, PyAny>,
    roster_touched: Option<&Bound<'_, PyAny>>,
) -> PyResult<PyRustGameState> {
    let delta = extract_commit_delta(py, char_keys_touched, global_keys_touched, roster_touched)?;
    let whitelist = build_whitelist(py, char_whitelist, global_whitelist)?;
    let next = apply_commit_to_state(&before.inner, &after.inner, &delta, &whitelist)
        .map_err(delta_err_to_py)?;
    Ok(PyRustGameState { inner: next })
}

#[pyfunction]
pub(crate) fn action_state_deltas_plugin_info(py: Python<'_>) -> PyResult<Py<PyDict>> {
    let manifest = plugin_manifest();
    let info = PyDict::new(py);
    info.set_item("name", manifest.name.as_ref())?;
    info.set_item("window_key", WINDOW_KEY)?;
    info.set_item("reserved_prefix", RESERVED_PREFIX)?;
    info.set_item("fallback_cleanup_priority", FALLBACK_CLEANUP_PRIORITY)?;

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

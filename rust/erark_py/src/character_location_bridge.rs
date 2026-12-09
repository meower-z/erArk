use std::collections::BTreeSet;
use std::sync::Arc;

use character_location::{
    INDEX_KEY as LOC_INDEX_KEY, LOCATION_KEY as LOC_KEY, apply_occupancy_delta,
    build_by_location_from_pairs,
};
use erark_core::{MapUpdateOp, Value, apply_map_updates_with_base};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

use crate::engine_bridge::{KernelBindings, NativeCallbackRegistry, NativeMaintainerArgs};
use crate::{PyPersistentMap, extract_str_key, intern_persistent_map, value_to_py};

const REBUILD_ON_RESET_NATIVE_ID: &str = "character_location.rebuild_on_reset";
const MAINTAIN_BY_LOCATION_NATIVE_ID: &str = "character_location.maintain_by_location";

fn extract_optional_str(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Option<Arc<str>>> {
    if obj.is_none() {
        return Ok(None);
    }
    Ok(Some(extract_str_key(py, obj)?))
}

fn extract_norm_location_from_char(char_obj: &Bound<'_, PyAny>) -> PyResult<Option<Arc<str>>> {
    let data = char_obj.getattr("data")?;
    if let Ok(pm) = data.downcast::<PyPersistentMap>() {
        return Ok(match pm.borrow().inner.get(LOC_KEY) {
            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
            _ => None,
        });
    }
    let raw = data.call_method1("get", (LOC_KEY,))?;
    if raw.is_none() {
        return Ok(None);
    }
    if let Ok(s) = raw.extract::<&str>() {
        if !s.is_empty() {
            return Ok(Some(Arc::from(s)));
        }
    }
    Ok(None)
}

fn location_of_py(state: &Bound<'_, PyAny>, who: &str) -> PyResult<Option<Arc<str>>> {
    let chars = state.getattr("characters")?;
    let ch = chars.call_method1("get", (who,))?;
    if ch.is_none() {
        return Ok(None);
    }
    extract_norm_location_from_char(&ch)
}

fn rebuild_character_location_index_py<'py>(
    py: Python<'py>,
    bindings: &KernelBindings,
    state: &Bound<'py, PyAny>,
) -> PyResult<Option<PyObject>> {
    let index_obj = state.getattr("index")?;
    let Ok(idx_pm) = index_obj.downcast::<PyPersistentMap>() else {
        return Ok(None);
    };
    let chars = state.getattr("characters")?;
    let items = chars.call_method0("items")?;
    let mut pairs: Vec<(Arc<str>, Arc<str>)> = Vec::new();
    for pair in items.try_iter()? {
        let pair = pair?;
        let (who_obj, ch_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
        if let Some(loc) = extract_norm_location_from_char(&ch_obj)? {
            let who = extract_str_key(py, &who_obj)?;
            pairs.push((who, loc));
        }
    }
    let built = build_by_location_from_pairs(pairs);
    let new_index = idx_pm
        .borrow()
        .inner
        .insert(LOC_INDEX_KEY, Value::Map(built));
    let py_index = intern_persistent_map(py, new_index)?;
    let next_state = bindings.new_game_state(
        py,
        state.getattr("clock")?,
        chars,
        state.getattr("data")?,
        py_index,
    )?;
    Ok(Some(next_state.unbind()))
}

fn run_native_character_location_maintainer<'py>(
    py: Python<'py>,
    bindings: &KernelBindings,
    args: &NativeMaintainerArgs<'_, 'py>,
) -> PyResult<Option<PyObject>> {
    let mut touched: BTreeSet<Arc<str>> = BTreeSet::new();
    if let Some(whos) = args.char_map.get(LOC_KEY) {
        for who in whos {
            touched.insert(who.clone());
        }
    }
    for who in args.roster_set {
        touched.insert(who.clone());
    }
    if touched.is_empty() {
        return Ok(Some(args.after.clone().unbind()));
    }

    let index_obj = args.after.getattr("index")?;
    let Ok(idx_pm) = index_obj.downcast::<PyPersistentMap>() else {
        return Ok(None);
    };
    let idx_map = idx_pm.borrow().inner.clone();

    match idx_map.get(LOC_INDEX_KEY) {
        Some(Value::Map(current_by_loc)) => {
            let mut transitions: Vec<(Arc<str>, Option<Arc<str>>, Option<Arc<str>>)> =
                Vec::with_capacity(touched.len());
            for who in touched {
                let old_loc = location_of_py(args.before, who.as_ref())?;
                let new_loc = location_of_py(args.after, who.as_ref())?;
                transitions.push((who, old_loc, new_loc));
            }
            let updates: Vec<(Arc<str>, MapUpdateOp)> =
                apply_occupancy_delta(current_by_loc, &transitions);
            if updates.is_empty() {
                return Ok(Some(args.after.clone().unbind()));
            }
            let (updated_by_loc, subkeys, changed) =
                apply_map_updates_with_base(current_by_loc, true, &updates);
            if !changed {
                return Ok(Some(args.after.clone().unbind()));
            }
            let new_index = idx_map.insert(LOC_INDEX_KEY, Value::Map(updated_by_loc));
            let py_index = intern_persistent_map(py, new_index)?;
            let next_state = bindings.new_game_state(
                py,
                args.after.getattr("clock")?,
                args.after.getattr("characters")?,
                args.after.getattr("data")?,
                py_index,
            )?;
            if args.track_writes {
                for sub in subkeys {
                    let slot = PyTuple::new(py, ["is", LOC_INDEX_KEY, sub.as_ref()])?;
                    args.changed_slots.add(slot)?;
                }
            }
            Ok(Some(next_state.unbind()))
        }
        _ => {
            let Some(rebuilt) = rebuild_character_location_index_py(py, bindings, args.after)? else {
                return Ok(None);
            };
            if args.track_writes {
                let slot = PyTuple::new(py, ["i", LOC_INDEX_KEY])?;
                args.changed_slots.add(slot)?;
            }
            Ok(Some(rebuilt))
        }
    }
}

pub(crate) fn register_native_callbacks(registry: &mut NativeCallbackRegistry) {
    registry.register_output_hook(
        REBUILD_ON_RESET_NATIVE_ID,
        Arc::new(rebuild_character_location_index_py),
    );
    registry.register_commit_maintainer(
        MAINTAIN_BY_LOCATION_NATIVE_ID,
        Arc::new(run_native_character_location_maintainer),
    );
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

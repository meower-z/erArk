use std::collections::BTreeSet;
use std::sync::{Arc, OnceLock};

use character_location::{
    INDEX_KEY as LOC_INDEX_KEY, LOCATION_KEY as LOC_KEY, apply_occupancy_delta,
    build_by_location_from_pairs,
};
use erark_core::{Effect, MapUpdateOp, Slot, Value, apply_map_updates_with_base};
use pyo3::exceptions::{PyKeyError, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyTuple};

use crate::commit_batch::PyNativeEffectBatch;
use crate::engine_bridge::{NativeCallbackRegistry, NativeMaintainerArgs, PyKernelEngine};
use crate::state_bridge::{PyRustCharacter, PyRustGameState};
use crate::{PyPersistentMap, extract_str_key, value_to_py, wrap_persistent_map};

const REBUILD_ON_RESET_NATIVE_ID: &str = "character_location.rebuild_on_reset";
const MAINTAIN_BY_LOCATION_NATIVE_ID: &str = "character_location.maintain_by_location";
const RELOCATE_NATIVE_ID: &str = "character_location.relocate";

fn loc_key_arc() -> Arc<str> {
    static K: OnceLock<Arc<str>> = OnceLock::new();
    K.get_or_init(|| Arc::from(LOC_KEY)).clone()
}

fn loc_index_key_arc() -> Arc<str> {
    static K: OnceLock<Arc<str>> = OnceLock::new();
    K.get_or_init(|| Arc::from(LOC_INDEX_KEY)).clone()
}

fn extract_optional_str(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Option<Arc<str>>> {
    if obj.is_none() {
        return Ok(None);
    }
    Ok(Some(extract_str_key(py, obj)?))
}

pub(crate) fn extract_norm_location_from_char(
    char_obj: &Bound<'_, PyAny>,
) -> PyResult<Option<Arc<str>>> {
    if let Ok(rc) = char_obj.downcast::<PyRustCharacter>() {
        return Ok(match rc.get().inner.data.get(LOC_KEY) {
            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
            _ => None,
        });
    }
    let py = char_obj.py();
    let data = char_obj.getattr(intern!(py, "data"))?;
    if let Ok(pm) = data.downcast::<PyPersistentMap>() {
        return Ok(match pm.borrow().inner.get(LOC_KEY) {
            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
            _ => None,
        });
    }
    let raw = data.call_method1(intern!(py, "get"), (LOC_KEY,))?;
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

pub(crate) fn location_of_py(
    state: &Bound<'_, PyAny>,
    who: &str,
) -> PyResult<Option<Arc<str>>> {
    if let Ok(rs) = state.downcast::<PyRustGameState>() {
        return Ok(rs.get().inner.characters.get(who).and_then(|ch| {
            match ch.data.get(LOC_KEY) {
                Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                _ => None,
            }
        }));
    }
    let py = state.py();
    let chars = state.getattr(intern!(py, "characters"))?;
    let ch = chars.call_method1(intern!(py, "get"), (who,))?;
    if ch.is_none() {
        return Ok(None);
    }
    extract_norm_location_from_char(&ch)
}

pub(crate) fn relocate_native_fast<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    state: &Bound<'py, PyAny>,
    who_arc: &Arc<str>,
    target_loc: &Arc<str>,
) -> PyResult<Bound<'py, PyAny>> {
    let old_opt: Option<Arc<str>> = if let Ok(rs) = state.downcast::<PyRustGameState>() {
        let Some(ch) = rs.get().inner.characters.get(who_arc.as_ref()) else {
            return Err(PyKeyError::new_err(who_arc.to_string()));
        };
        match ch.data.get(LOC_KEY) {
            None | Some(Value::Null) => None,
            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
            Some(other) => {
                let py_other = value_to_py(py, other)?;
                return Err(PyValueError::new_err(format!(
                    "stored location for {:?} is invalid: {}",
                    who_arc.as_ref(),
                    py_other.bind(py).repr()?
                )));
            }
        }
    } else {
        let chars = state.getattr(intern!(py, "characters"))?;
        let ch = chars.call_method1(intern!(py, "get"), (who_arc.as_ref(),))?;
        if ch.is_none() {
            return Err(PyKeyError::new_err(who_arc.to_string()));
        }
        let data = ch.getattr(intern!(py, "data"))?;
        if let Ok(pm) = data.downcast::<PyPersistentMap>() {
            match pm.borrow().inner.get(LOC_KEY) {
                None | Some(Value::Null) => None,
                Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                Some(other) => {
                    let py_other = value_to_py(py, other)?;
                    return Err(PyValueError::new_err(format!(
                        "stored location for {:?} is invalid: {}",
                        who_arc.as_ref(),
                        py_other.bind(py).repr()?
                    )));
                }
            }
        } else {
            let old_raw = data.call_method1(intern!(py, "get"), (LOC_KEY,))?;
            if old_raw.is_none() {
                None
            } else if old_raw.is_instance_of::<PyString>() {
                let s = extract_str_key(py, &old_raw)?;
                if s.is_empty() {
                    return Err(PyValueError::new_err(format!(
                        "stored location for {:?} is invalid: {}",
                        who_arc.as_ref(),
                        old_raw.repr()?
                    )));
                }
                Some(s)
            } else {
                return Err(PyValueError::new_err(format!(
                    "stored location for {:?} is invalid: {}",
                    who_arc.as_ref(),
                    old_raw.repr()?
                )));
            }
        }
    };

    if old_opt.as_deref() == Some(target_loc.as_ref()) {
        return Ok(PyTuple::empty(py).into_any());
    }

    let old_val = match old_opt {
        Some(s) => Value::Str(s),
        None => Value::Null,
    };
    let eff = Effect::StateChange {
        who: Some(who_arc.clone()),
        key: loc_key_arc(),
        old: old_val,
        new: Value::Str(target_loc.clone()),
    };
    let batch = PyNativeEffectBatch::new(
        vec![eff],
        Vec::new(),
        false,
        engine.bindings().effect_classes(),
    );
    Ok(Py::new(py, batch)?.into_bound(py).into_any())
}

fn native_body_relocate<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    if args.len() != 3 {
        return Ok(None);
    }
    let state = args.get_item(0)?;
    let who_obj = args.get_item(1)?;
    let target_obj = args.get_item(2)?;

    if !who_obj.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(format!(
            "who must be str, got {}",
            who_obj.get_type().name()?
        )));
    }
    let who_arc = extract_str_key(py, &who_obj)?;

    let normalized: Option<Arc<str>> = if target_obj.is_none() {
        None
    } else if target_obj.is_instance_of::<PyString>() {
        let norm = extract_str_key(py, &target_obj)?;
        if norm.is_empty() {
            return Err(PyValueError::new_err(
                "target_location must be a non-empty string",
            ));
        }
        Some(norm)
    } else {
        return Err(PyTypeError::new_err(format!(
            "target_location must be str or None, got {}",
            target_obj.get_type().name()?
        )));
    };

    let old_opt: Option<Arc<str>> = if let Ok(rs) = state.downcast::<PyRustGameState>() {
        let Some(ch) = rs.get().inner.characters.get(who_arc.as_ref()) else {
            return Err(PyKeyError::new_err(who_arc.to_string()));
        };
        match ch.data.get(LOC_KEY) {
            None | Some(Value::Null) => None,
            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
            Some(other) => {
                let py_other = value_to_py(py, other)?;
                return Err(PyValueError::new_err(format!(
                    "stored location for {:?} is invalid: {}",
                    who_arc.as_ref(),
                    py_other.bind(py).repr()?
                )));
            }
        }
    } else {
        let chars = state.getattr(intern!(py, "characters"))?;
        let ch = chars.call_method1(intern!(py, "get"), (who_arc.as_ref(),))?;
        if ch.is_none() {
            return Err(PyKeyError::new_err(who_arc.to_string()));
        }
        let data = ch.getattr(intern!(py, "data"))?;
        if let Ok(pm) = data.downcast::<PyPersistentMap>() {
            match pm.borrow().inner.get(LOC_KEY) {
                None | Some(Value::Null) => None,
                Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                Some(other) => {
                    let py_other = value_to_py(py, other)?;
                    return Err(PyValueError::new_err(format!(
                        "stored location for {:?} is invalid: {}",
                        who_arc.as_ref(),
                        py_other.bind(py).repr()?
                    )));
                }
            }
        } else {
            let old_raw = data.call_method1(intern!(py, "get"), (LOC_KEY,))?;
            if old_raw.is_none() {
                None
            } else if old_raw.is_instance_of::<PyString>() {
                let s = extract_str_key(py, &old_raw)?;
                if s.is_empty() {
                    return Err(PyValueError::new_err(format!(
                        "stored location for {:?} is invalid: {}",
                        who_arc.as_ref(),
                        old_raw.repr()?
                    )));
                }
                Some(s)
            } else {
                return Err(PyValueError::new_err(format!(
                    "stored location for {:?} is invalid: {}",
                    who_arc.as_ref(),
                    old_raw.repr()?
                )));
            }
        }
    };

    if old_opt == normalized {
        return Ok(Some(PyTuple::empty(py).into_any().unbind()));
    }

    let old_val = match old_opt {
        Some(s) => Value::Str(s),
        None => Value::Null,
    };
    let new_val = match normalized {
        Some(s) => Value::Str(s),
        None => Value::Null,
    };
    let eff = Effect::StateChange {
        who: Some(who_arc),
        key: Arc::from(LOC_KEY),
        old: old_val,
        new: new_val,
    };
    let batch = PyNativeEffectBatch::new(
        vec![eff],
        Vec::new(),
        false,
        engine.bindings().effect_classes(),
    );
    Ok(Some(Py::new(py, batch)?.into_any()))
}

fn rebuild_character_location_index_py<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    state: &Bound<'py, PyAny>,
) -> PyResult<Option<PyObject>> {
    if let Ok(rs) = state.downcast::<PyRustGameState>() {
        let core_g = &rs.get().inner;
        let mut pairs: Vec<(Arc<str>, Arc<str>)> = Vec::with_capacity(core_g.characters.len());
        for (who, ch) in core_g.characters.iter() {
            if let Some(Value::Str(loc)) = ch.data.get(LOC_KEY) {
                if !loc.is_empty() {
                    pairs.push((who.clone(), loc.clone()));
                }
            }
        }
        let built = build_by_location_from_pairs(pairs);
        let next = core_g.with_index(Arc::from(LOC_INDEX_KEY), Value::Map(built));
        return Ok(Some(Py::new(py, PyRustGameState::from_inner(next))?.into_any()));
    }
    let bindings = engine.bindings();
    let index_obj = state.getattr(intern!(py, "index"))?;
    let Ok(idx_pm) = index_obj.downcast::<PyPersistentMap>() else {
        return Ok(None);
    };
    let chars = state.getattr(intern!(py, "characters"))?;
    let items = chars.call_method0(intern!(py, "items"))?;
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
    let py_index = wrap_persistent_map(py, new_index)?;
    let next_state = bindings.new_game_state(
        py,
        state.getattr(intern!(py, "clock"))?,
        chars,
        state.getattr(intern!(py, "data"))?,
        py_index,
    )?;
    Ok(Some(next_state.unbind()))
}

fn run_native_character_location_maintainer<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &mut NativeMaintainerArgs<'_, 'py>,
) -> PyResult<Option<PyObject>> {
    let bindings = engine.bindings();
    if let Ok(rs) = args.after.downcast::<PyRustGameState>() {
        let core_after = &rs.get().inner;
        if let Some(Value::Map(current_by_loc)) = core_after.index.get(LOC_INDEX_KEY) {
            let loc_whos = args.char_map.get(LOC_KEY);
            let before_rust = args.before.downcast::<PyRustGameState>().ok();
            let mut transitions: Vec<(Arc<str>, Option<Arc<str>>, Option<Arc<str>>)> =
                if args.roster_set.is_empty() {
                    let Some(whos) = loc_whos else {
                        return Ok(Some(args.after.clone().unbind()));
                    };
                    if whos.is_empty() {
                        return Ok(Some(args.after.clone().unbind()));
                    }
                    let mut tr = Vec::with_capacity(whos.len());
                    for who in whos {
                        let old_loc = if let Some(brs) = before_rust {
                            brs.get().inner.characters.get(who.as_ref()).and_then(|ch| {
                                match ch.data.get(LOC_KEY) {
                                    Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                                    _ => None,
                                }
                            })
                        } else {
                            location_of_py(args.before, who.as_ref())?
                        };
                        let new_loc = core_after.characters.get(who.as_ref()).and_then(|ch| {
                            match ch.data.get(LOC_KEY) {
                                Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                                _ => None,
                            }
                        });
                        tr.push((who.clone(), old_loc, new_loc));
                    }
                    tr
                } else {
                    let mut touched: BTreeSet<Arc<str>> = args.roster_set.clone();
                    if let Some(whos) = loc_whos {
                        for who in whos {
                            touched.insert(who.clone());
                        }
                    }
                    let mut tr = Vec::with_capacity(touched.len());
                    for who in touched {
                        let old_loc = if let Some(brs) = before_rust {
                            brs.get().inner.characters.get(who.as_ref()).and_then(|ch| {
                                match ch.data.get(LOC_KEY) {
                                    Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                                    _ => None,
                                }
                            })
                        } else {
                            location_of_py(args.before, who.as_ref())?
                        };
                        let new_loc = core_after.characters.get(who.as_ref()).and_then(|ch| {
                            match ch.data.get(LOC_KEY) {
                                Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                                _ => None,
                            }
                        });
                        tr.push((who, old_loc, new_loc));
                    }
                    tr
                };
            if transitions.is_empty() {
                return Ok(Some(args.after.clone().unbind()));
            }
            let updates: Vec<(Arc<str>, MapUpdateOp)> =
                apply_occupancy_delta(current_by_loc, &transitions);
            transitions.clear();
            if updates.is_empty() {
                return Ok(Some(args.after.clone().unbind()));
            }
            let (updated_by_loc, subkeys, changed) =
                apply_map_updates_with_base(current_by_loc, true, &updates);
            if !changed {
                return Ok(Some(args.after.clone().unbind()));
            }
            let idx_key = loc_index_key_arc();
            let next_core = core_after.with_index(idx_key.clone(), Value::Map(updated_by_loc));
            let next_state = Py::new(py, PyRustGameState::from_inner(next_core))?.into_any();
            if args.track_writes {
                for sub in subkeys {
                    args.changed_slots
                        .push(Slot::IndexSub(idx_key.clone(), sub));
                }
            }
            return Ok(Some(next_state));
        }
    }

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

    let index_obj = args.after.getattr(intern!(py, "index"))?;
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
            let py_index = wrap_persistent_map(py, new_index)?;
            let next_state = bindings.new_game_state(
                py,
                args.after.getattr(intern!(py, "clock"))?,
                args.after.getattr(intern!(py, "characters"))?,
                args.after.getattr(intern!(py, "data"))?,
                py_index,
            )?;
            if args.track_writes {
                for sub in subkeys {
                    args.changed_slots
                        .push(Slot::IndexSub(Arc::from(LOC_INDEX_KEY), sub));
                }
            }
            Ok(Some(next_state.unbind()))
        }
        _ => {
            let Some(rebuilt) = rebuild_character_location_index_py(py, engine, args.after)? else {
                return Ok(None);
            };
            if args.track_writes {
                args.changed_slots.push(Slot::Index(Arc::from(LOC_INDEX_KEY)));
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
    registry.register_body(RELOCATE_NATIVE_ID, Arc::new(native_body_relocate));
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
    wrap_persistent_map(py, built)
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

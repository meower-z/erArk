use std::cell::RefCell;
use std::collections::BTreeSet;
use std::sync::{Arc, OnceLock};

use character_location::LOCATION_KEY as LOC_KEY;
use erark_core::{
    ChangePayload, Effect, MapUpdateOp, PersistentMap, Slot, Value, apply_map_updates_with_base,
};
use interaction_target::{
    HELD_BY_KEY, HOLD_ACTION_ID, HOLDING_INDEX_KEY, TARGET_KEY, TARGETED_BY_INDEX_KEY,
    apply_holding_delta, apply_targeted_by_delta, build_holding_from_pairs,
    build_targeted_by_from_pairs, compute_hold_duration, holders_add, holders_remove,
    holders_remove_many,
};
use pyo3::exceptions::{PyRuntimeError, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::GILProtected;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

use crate::character_location_bridge::extract_norm_location_from_char;
use crate::commit_batch::PyNativeEffectBatch;
use crate::engine_bridge::{NativeCallbackRegistry, NativeMaintainerArgs, PyKernelEngine};
use crate::state_bridge::{PyRustAction, PyRustGameState};
use crate::{PyPersistentMap, extract_str_key, value_to_py, wrap_persistent_map};

const IS_COLOCATION_EXEMPT_HOOK: &str = "interaction_target.IsCoLocationExempt";
const CAPTURE_ENDED_ACTION_NATIVE_ID: &str = "interaction_target.capture_ended_action";
const RELEASE_HOLDS_ON_END_NATIVE_ID: &str = "interaction_target.release_holds_on_end_action";
const MAINTAIN_TARGETED_BY_NATIVE_ID: &str = "interaction_target.maintain_targeted_by";
const MAINTAIN_HOLDING_NATIVE_ID: &str = "interaction_target.maintain_holding";
const REBUILD_ON_RESET_NATIVE_ID: &str = "interaction_target.rebuild_on_reset";
const CLEAR_PENDING_ON_FAILURE_NATIVE_ID: &str = "interaction_target.clear_pending_on_failure";
const APPLY_TARGET_NATIVE_ID: &str = "interaction_target.apply_target";
const APPLY_HELD_BY_NATIVE_ID: &str = "interaction_target.apply_held_by";
const HOLD_ACTION_NATIVE_ID: &str = "interaction_target.hold";
const TARGET_LEFT_TRIGGER_NATIVE_ID: &str = "interaction_target.target_left_trigger";
const STALE_HOLD_TRIGGER_NATIVE_ID: &str = "interaction_target.stale_hold_trigger";

static PENDING_ENDED: OnceLock<GILProtected<RefCell<Vec<Arc<str>>>>> = OnceLock::new();

fn pending_ended_cell(py: Python<'_>) -> &RefCell<Vec<Arc<str>>> {
    PENDING_ENDED
        .get_or_init(|| GILProtected::new(RefCell::new(Vec::new())))
        .get(py)
}

fn target_key_arc() -> Arc<str> {
    static K: OnceLock<Arc<str>> = OnceLock::new();
    K.get_or_init(|| Arc::from(TARGET_KEY)).clone()
}

fn loc_key_arc() -> Arc<str> {
    static K: OnceLock<Arc<str>> = OnceLock::new();
    K.get_or_init(|| Arc::from(LOC_KEY)).clone()
}

fn held_by_key_arc() -> Arc<str> {
    static K: OnceLock<Arc<str>> = OnceLock::new();
    K.get_or_init(|| Arc::from(HELD_BY_KEY)).clone()
}

fn targeted_by_index_key_arc() -> Arc<str> {
    static K: OnceLock<Arc<str>> = OnceLock::new();
    K.get_or_init(|| Arc::from(TARGETED_BY_INDEX_KEY)).clone()
}

fn holding_index_key_arc() -> Arc<str> {
    static K: OnceLock<Arc<str>> = OnceLock::new();
    K.get_or_init(|| Arc::from(HOLDING_INDEX_KEY)).clone()
}

#[pyfunction]
pub(crate) fn interaction_target_clear_pending(py: Python<'_>) {
    pending_ended_cell(py).borrow_mut().clear();
}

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
    wrap_persistent_map(py, built)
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
    wrap_persistent_map(py, built)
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

fn target_from_char(py: Python<'_>, ch: &Bound<'_, PyAny>) -> PyResult<Option<Arc<str>>> {
    let data = ch.getattr(intern!(py, "data"))?;
    if let Ok(pm) = data.downcast::<PyPersistentMap>() {
        return Ok(match pm.borrow().inner.get(TARGET_KEY) {
            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
            _ => None,
        });
    }
    let raw = data.call_method1(intern!(py, "get"), (TARGET_KEY,))?;
    if raw.is_instance_of::<PyString>() {
        let s = extract_str_key(py, &raw)?;
        if !s.is_empty() {
            return Ok(Some(s));
        }
    }
    Ok(None)
}

fn target_of_py(py: Python<'_>, game: &Bound<'_, PyAny>, who: &str) -> PyResult<Option<Arc<str>>> {
    if let Ok(rs) = game.downcast::<PyRustGameState>() {
        return Ok(rs.get().inner.characters.get(who).and_then(|ch| {
            match ch.data.get(TARGET_KEY) {
                Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                _ => None,
            }
        }));
    }
    let chars = game.getattr(intern!(py, "characters"))?;
    let ch = chars.call_method1(intern!(py, "get"), (who,))?;
    if ch.is_none() {
        return Ok(None);
    }
    target_from_char(py, &ch)
}

fn decode_holders_val(val: Option<&Value>) -> Vec<Arc<str>> {
    let Some(Value::Seq(items)) = val else {
        return Vec::new();
    };
    let mut out: Vec<Arc<str>> = items
        .iter()
        .filter_map(|v| match v {
            Value::Str(s) if !s.is_empty() => Some(s.clone()),
            _ => None,
        })
        .collect();
    if !out.windows(2).all(|w| w[0].as_ref() < w[1].as_ref()) {
        out.sort_unstable_by(|a, b| a.as_ref().cmp(b.as_ref()));
        out.dedup();
    }
    out
}

fn holders_from_char(py: Python<'_>, ch: &Bound<'_, PyAny>) -> PyResult<Vec<Arc<str>>> {
    let data = ch.getattr(intern!(py, "data"))?;
    if let Ok(pm) = data.downcast::<PyPersistentMap>() {
        return Ok(decode_holders_val(pm.borrow().inner.get(HELD_BY_KEY)));
    }
    let raw = data.call_method1(intern!(py, "get"), (HELD_BY_KEY,))?;
    if raw.is_none() {
        return Ok(Vec::new());
    }
    if let Ok(tup) = raw.downcast::<PyTuple>() {
        let mut out: Vec<Arc<str>> = Vec::with_capacity(tup.len());
        for item in tup.iter() {
            if item.is_instance_of::<PyString>() {
                let s = extract_str_key(py, &item)?;
                if !s.is_empty() {
                    out.push(s);
                }
            }
        }
        out.sort_unstable_by(|a, b| a.as_ref().cmp(b.as_ref()));
        out.dedup();
        return Ok(out);
    }
    Ok(Vec::new())
}

fn holders_of_py(py: Python<'_>, game: &Bound<'_, PyAny>, target: &str) -> PyResult<Vec<Arc<str>>> {
    if let Ok(rs) = game.downcast::<PyRustGameState>() {
        return Ok(match rs.get().inner.characters.get(target) {
            Some(ch) => decode_holders_val(ch.data.get(HELD_BY_KEY)),
            None => Vec::new(),
        });
    }
    let chars = game.getattr(intern!(py, "characters"))?;
    let ch = chars.call_method1(intern!(py, "get"), (target,))?;
    if ch.is_none() {
        return Ok(Vec::new());
    }
    holders_from_char(py, &ch)
}

fn holding_of_py(
    py: Python<'_>,
    game: &Bound<'_, PyAny>,
    initiator: &str,
) -> PyResult<Vec<Arc<str>>> {
    if let Ok(rs) = game.downcast::<PyRustGameState>() {
        let core_g = &rs.get().inner;
        if let Some(Value::Map(by_holder)) = core_g.index.get(HOLDING_INDEX_KEY) {
            return Ok(decode_holders_val(by_holder.get(initiator)));
        }
        let mut out: Vec<Arc<str>> = Vec::new();
        for (target, ch) in core_g.characters.iter() {
            let holders = decode_holders_val(ch.data.get(HELD_BY_KEY));
            if holders.iter().any(|h| h.as_ref() == initiator) {
                out.push(target.clone());
            }
        }
        out.sort_unstable_by(|a, b| a.as_ref().cmp(b.as_ref()));
        return Ok(out);
    }
    let index_obj = game.getattr(intern!(py, "index"))?;
    if let Ok(idx_pm) = index_obj.downcast::<PyPersistentMap>() {
        if let Some(Value::Map(by_holder)) = idx_pm.borrow().inner.get(HOLDING_INDEX_KEY) {
            return Ok(decode_holders_val(by_holder.get(initiator)));
        }
    }
    let chars = game.getattr(intern!(py, "characters"))?;
    let items = chars.call_method0(intern!(py, "items"))?;
    let mut out: Vec<Arc<str>> = Vec::new();
    for pair in items.try_iter()? {
        let pair = pair?;
        let (target_obj, ch_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
        let holders = holders_from_char(py, &ch_obj)?;
        if holders.iter().any(|h| h.as_ref() == initiator) {
            out.push(extract_str_key(py, &target_obj)?);
        }
    }
    out.sort_unstable_by(|a, b| a.as_ref().cmp(b.as_ref()));
    Ok(out)
}

fn rebuild_targeted_by_map(py: Python<'_>, game: &Bound<'_, PyAny>) -> PyResult<PersistentMap> {
    let chars = game.getattr(intern!(py, "characters"))?;
    let items = chars.call_method0(intern!(py, "items"))?;
    let mut pairs: Vec<(Arc<str>, Arc<str>)> = Vec::new();
    for pair in items.try_iter()? {
        let pair = pair?;
        let (who_obj, ch_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
        if let Some(target) = target_from_char(py, &ch_obj)? {
            let who = extract_str_key(py, &who_obj)?;
            pairs.push((who, target));
        }
    }
    Ok(build_targeted_by_from_pairs(pairs))
}

fn rebuild_holding_map(py: Python<'_>, game: &Bound<'_, PyAny>) -> PyResult<PersistentMap> {
    let chars = game.getattr(intern!(py, "characters"))?;
    let items = chars.call_method0(intern!(py, "items"))?;
    let mut pairs: Vec<(Arc<str>, Vec<Arc<str>>)> = Vec::new();
    for pair in items.try_iter()? {
        let pair = pair?;
        let (target_obj, ch_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
        let holders = holders_from_char(py, &ch_obj)?;
        if !holders.is_empty() {
            let target = extract_str_key(py, &target_obj)?;
            pairs.push((target, holders));
        }
    }
    Ok(build_holding_from_pairs(pairs))
}

fn require_char_id_py(
    py: Python<'_>,
    obj: &Bound<'_, PyAny>,
    role: &str,
) -> PyResult<Arc<str>> {
    if !obj.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(format!(
            "{role} must be str, got {}",
            obj.get_type().name()?
        )));
    }
    let s = extract_str_key(py, obj)?;
    if s.is_empty() {
        return Err(PyValueError::new_err(format!(
            "{role} must be a non-empty string"
        )));
    }
    Ok(s)
}

fn normalize_optional_char_id_py(
    py: Python<'_>,
    obj: &Bound<'_, PyAny>,
    role: &str,
) -> PyResult<Option<Arc<str>>> {
    if obj.is_none() {
        return Ok(None);
    }
    require_char_id_py(py, obj, role).map(Some)
}

fn native_capture_ended_action<'py>(
    py: Python<'py>,
    _engine: &PyKernelEngine,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    if args.len() != 1 {
        return Ok(None);
    }
    let act = args.get_item(0)?;
    let who = if let Ok(ra) = act.downcast::<PyRustAction>() {
        ra.get().inner.who.clone()
    } else {
        extract_str_key(py, &act.getattr(intern!(py, "who"))?)?
    };
    pending_ended_cell(py).borrow_mut().push(who);
    Ok(Some(args.clone().into_any().unbind()))
}

fn py_effect_needs_hold_preview(
    py: Python<'_>,
    eff: &Bound<'_, PyAny>,
    engine: &PyKernelEngine,
) -> PyResult<bool> {
    let ec = engine.bindings().effect_classes();
    if eff.is_instance(ec.remove_character_cls.bind(py))? {
        return Ok(true);
    }
    if eff.is_instance(ec.change_cls.bind(py))? {
        let key_obj = eff.getattr(intern!(py, "key"))?;
        if let Ok(k) = key_obj.extract::<&str>() {
            if k == HELD_BY_KEY {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

fn native_release_holds_on_end_action<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    effects: &Bound<'py, PyAny>,
) -> PyResult<Option<PyObject>> {
    let initiator_opt = pending_ended_cell(py).borrow_mut().pop();
    let Some(initiator) = initiator_opt else {
        return Ok(Some(effects.clone().unbind()));
    };

    let mut needs_preview = false;
    if let Ok(batch) = effects.downcast::<PyNativeEffectBatch>() {
        let b = batch.get();
        for eff in b.effects() {
            match eff {
                Effect::RemoveCharacter { .. } => {
                    needs_preview = true;
                    break;
                }
                Effect::Change(ChangePayload { key, .. }) if key.as_ref() == HELD_BY_KEY => {
                    needs_preview = true;
                    break;
                }
                _ => {}
            }
        }
        if !needs_preview {
            for obj in b.py_effects() {
                if py_effect_needs_hold_preview(py, obj.bind(py), engine)? {
                    needs_preview = true;
                    break;
                }
            }
        }
    } else if let Ok(tup) = effects.downcast::<PyTuple>() {
        for item in tup.iter() {
            if py_effect_needs_hold_preview(py, &item, engine)? {
                needs_preview = true;
                break;
            }
        }
    } else {
        for item in effects.try_iter()? {
            let item = item?;
            if py_effect_needs_hold_preview(py, &item, engine)? {
                needs_preview = true;
                break;
            }
        }
    }

    let state = engine.read_boundary(py)?;
    let effective = if needs_preview {
        engine.preview_effects(py, state, effects)?
    } else {
        state
    };
    let targets = holding_of_py(py, &effective, initiator.as_ref())?;
    if targets.is_empty() {
        return Ok(Some(effects.clone().unbind()));
    }

    let mut extra: Vec<Effect> = Vec::with_capacity(targets.len() * 2);
    for target in targets {
        let current = holders_of_py(py, &effective, target.as_ref())?;
        if !current.iter().any(|h| h.as_ref() == initiator.as_ref()) {
            continue;
        }
        let remaining = holders_remove(&current, initiator.as_ref());
        extra.push(Effect::Change(ChangePayload {
            who: Some(target.clone()),
            key: Arc::from(HELD_BY_KEY),
            op: Arc::from("remove"),
            operand: Value::Str(initiator.clone()),
            reason: Value::Null,
        }));
        if remaining.is_empty() {
            extra.push(Effect::Interrupt { who: target });
        }
    }
    if extra.is_empty() {
        return Ok(Some(effects.clone().unbind()));
    }
    let bindings = engine.bindings();
    PyNativeEffectBatch::append_native(
        py,
        effects,
        extra,
        bindings.effect_classes(),
        bindings.notice_cls(py),
    )
    .map(Some)
}

fn native_maintain_targeted_by<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &mut NativeMaintainerArgs<'_, 'py>,
) -> PyResult<Option<PyObject>> {
    if let Ok(rs) = args.after.downcast::<PyRustGameState>() {
        let core_after = &rs.get().inner;
        if let Some(Value::Map(current_by_target)) = core_after.index.get(TARGETED_BY_INDEX_KEY) {
            let before_rust = args.before.downcast::<PyRustGameState>().ok();
            let transitions: Vec<(Arc<str>, Option<Arc<str>>, Option<Arc<str>>)> =
                if args.roster_set.is_empty() {
                    let Some(whos) = args.char_map.get(TARGET_KEY) else {
                        return Ok(Some(args.after.clone().unbind()));
                    };
                    if whos.is_empty() {
                        return Ok(Some(args.after.clone().unbind()));
                    }
                    let mut tr = Vec::with_capacity(whos.len());
                    for who in whos {
                        let old_t = if let Some(brs) = before_rust {
                            brs.get().inner.characters.get(who.as_ref()).and_then(|ch| {
                                match ch.data.get(TARGET_KEY) {
                                    Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                                    _ => None,
                                }
                            })
                        } else {
                            target_of_py(py, args.before, who.as_ref())?
                        };
                        let new_t = core_after.characters.get(who.as_ref()).and_then(|ch| {
                            match ch.data.get(TARGET_KEY) {
                                Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                                _ => None,
                            }
                        });
                        tr.push((who.clone(), old_t, new_t));
                    }
                    tr
                } else {
                    let mut touched: BTreeSet<Arc<str>> = args.roster_set.clone();
                    if let Some(whos) = args.char_map.get(TARGET_KEY) {
                        for w in whos {
                            touched.insert(w.clone());
                        }
                    }
                    let mut tr = Vec::with_capacity(touched.len());
                    for who in touched {
                        let old_t = if let Some(brs) = before_rust {
                            brs.get().inner.characters.get(who.as_ref()).and_then(|ch| {
                                match ch.data.get(TARGET_KEY) {
                                    Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                                    _ => None,
                                }
                            })
                        } else {
                            target_of_py(py, args.before, who.as_ref())?
                        };
                        let new_t = core_after.characters.get(who.as_ref()).and_then(|ch| {
                            match ch.data.get(TARGET_KEY) {
                                Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                                _ => None,
                            }
                        });
                        tr.push((who, old_t, new_t));
                    }
                    tr
                };
            if transitions.is_empty() {
                return Ok(Some(args.after.clone().unbind()));
            }
            let updates = apply_targeted_by_delta(current_by_target, &transitions);
            if updates.is_empty() {
                return Ok(Some(args.after.clone().unbind()));
            }
            let (updated, subkeys, changed) =
                apply_map_updates_with_base(current_by_target, true, &updates);
            if !changed {
                return Ok(Some(args.after.clone().unbind()));
            }
            let idx_key = targeted_by_index_key_arc();
            let next_core = core_after.with_index(idx_key.clone(), Value::Map(updated));
            if args.track_writes {
                for sub in subkeys {
                    args.changed_slots.push(Slot::IndexSub(idx_key.clone(), sub));
                }
            }
            return Ok(Some(
                Py::new(py, PyRustGameState::from_inner(next_core))?.into_any(),
            ));
        }
    }

    let mut touched: BTreeSet<Arc<str>> = BTreeSet::new();
    if let Some(whos) = args.char_map.get(TARGET_KEY) {
        for w in whos {
            touched.insert(w.clone());
        }
    }
    for w in args.roster_set {
        touched.insert(w.clone());
    }
    if touched.is_empty() {
        return Ok(Some(args.after.clone().unbind()));
    }

    let index_obj = args.after.getattr(intern!(py, "index"))?;
    let Ok(idx_pm) = index_obj.downcast::<PyPersistentMap>() else {
        return Ok(None);
    };
    let idx_map = idx_pm.borrow().inner.clone();
    match idx_map.get(TARGETED_BY_INDEX_KEY) {
        Some(Value::Map(current_by_target)) => {
            let mut transitions: Vec<(Arc<str>, Option<Arc<str>>, Option<Arc<str>>)> =
                Vec::with_capacity(touched.len());
            for who in touched {
                let old_t = target_of_py(py, args.before, who.as_ref())?;
                let new_t = target_of_py(py, args.after, who.as_ref())?;
                transitions.push((who, old_t, new_t));
            }
            let updates = apply_targeted_by_delta(current_by_target, &transitions);
            if updates.is_empty() {
                return Ok(Some(args.after.clone().unbind()));
            }
            let (updated, subkeys, changed) =
                apply_map_updates_with_base(current_by_target, true, &updates);
            if !changed {
                return Ok(Some(args.after.clone().unbind()));
            }
            let new_index = idx_map.insert(TARGETED_BY_INDEX_KEY, Value::Map(updated));
            let py_index = wrap_persistent_map(py, new_index)?;
            let next_state = engine.bindings().new_game_state(
                py,
                args.after.getattr(intern!(py, "clock"))?,
                args.after.getattr(intern!(py, "characters"))?,
                args.after.getattr(intern!(py, "data"))?,
                py_index,
            )?;
            if args.track_writes {
                for sub in subkeys {
                    args.changed_slots
                        .push(Slot::IndexSub(Arc::from(TARGETED_BY_INDEX_KEY), sub));
                }
            }
            Ok(Some(next_state.unbind()))
        }
        _ => {
            let built = rebuild_targeted_by_map(py, args.after)?;
            let new_index = idx_map.insert(TARGETED_BY_INDEX_KEY, Value::Map(built));
            let py_index = wrap_persistent_map(py, new_index)?;
            let next_state = engine.bindings().new_game_state(
                py,
                args.after.getattr(intern!(py, "clock"))?,
                args.after.getattr(intern!(py, "characters"))?,
                args.after.getattr(intern!(py, "data"))?,
                py_index,
            )?;
            if args.track_writes {
                args.changed_slots
                    .push(Slot::Index(Arc::from(TARGETED_BY_INDEX_KEY)));
            }
            Ok(Some(next_state.unbind()))
        }
    }
}

fn native_maintain_holding<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &mut NativeMaintainerArgs<'_, 'py>,
) -> PyResult<Option<PyObject>> {
    if args.roster_set.is_empty() && args.char_map.get(HELD_BY_KEY).is_none_or(|s| s.is_empty()) {
        return Ok(Some(args.after.clone().unbind()));
    }
    let mut touched: BTreeSet<Arc<str>> = BTreeSet::new();
    if let Some(whos) = args.char_map.get(HELD_BY_KEY) {
        for w in whos {
            touched.insert(w.clone());
        }
    }
    for w in args.roster_set {
        touched.insert(w.clone());
    }
    if touched.is_empty() {
        return Ok(Some(args.after.clone().unbind()));
    }

    if let Ok(rs) = args.after.downcast::<PyRustGameState>() {
        let core_after = &rs.get().inner;
        if let Some(Value::Map(current_holding)) = core_after.index.get(HOLDING_INDEX_KEY) {
            let mut transitions: Vec<(Arc<str>, Vec<Arc<str>>, Vec<Arc<str>>)> =
                Vec::with_capacity(touched.len());
            for target in touched {
                let old_h = holders_of_py(py, args.before, target.as_ref())?;
                let new_h = match core_after.characters.get(target.as_ref()) {
                    Some(ch) => decode_holders_val(ch.data.get(HELD_BY_KEY)),
                    None => Vec::new(),
                };
                transitions.push((target, old_h, new_h));
            }
            let updates = apply_holding_delta(current_holding, &transitions);
            if updates.is_empty() {
                return Ok(Some(args.after.clone().unbind()));
            }
            let (updated, subkeys, changed) =
                apply_map_updates_with_base(current_holding, true, &updates);
            if !changed {
                return Ok(Some(args.after.clone().unbind()));
            }
            let idx_key = holding_index_key_arc();
            let next_core = core_after.with_index(idx_key.clone(), Value::Map(updated));
            if args.track_writes {
                for sub in subkeys {
                    args.changed_slots.push(Slot::IndexSub(idx_key.clone(), sub));
                }
            }
            return Ok(Some(
                Py::new(py, PyRustGameState::from_inner(next_core))?.into_any(),
            ));
        }
    }

    let index_obj = args.after.getattr(intern!(py, "index"))?;
    let Ok(idx_pm) = index_obj.downcast::<PyPersistentMap>() else {
        return Ok(None);
    };
    let idx_map = idx_pm.borrow().inner.clone();
    match idx_map.get(HOLDING_INDEX_KEY) {
        Some(Value::Map(current_holding)) => {
            let mut transitions: Vec<(Arc<str>, Vec<Arc<str>>, Vec<Arc<str>>)> =
                Vec::with_capacity(touched.len());
            for target in touched {
                let old_h = holders_of_py(py, args.before, target.as_ref())?;
                let new_h = holders_of_py(py, args.after, target.as_ref())?;
                transitions.push((target, old_h, new_h));
            }
            let updates = apply_holding_delta(current_holding, &transitions);
            if updates.is_empty() {
                return Ok(Some(args.after.clone().unbind()));
            }
            let (updated, subkeys, changed) =
                apply_map_updates_with_base(current_holding, true, &updates);
            if !changed {
                return Ok(Some(args.after.clone().unbind()));
            }
            let new_index = idx_map.insert(HOLDING_INDEX_KEY, Value::Map(updated));
            let py_index = wrap_persistent_map(py, new_index)?;
            let next_state = engine.bindings().new_game_state(
                py,
                args.after.getattr(intern!(py, "clock"))?,
                args.after.getattr(intern!(py, "characters"))?,
                args.after.getattr(intern!(py, "data"))?,
                py_index,
            )?;
            if args.track_writes {
                for sub in subkeys {
                    args.changed_slots
                        .push(Slot::IndexSub(Arc::from(HOLDING_INDEX_KEY), sub));
                }
            }
            Ok(Some(next_state.unbind()))
        }
        _ => {
            let built = rebuild_holding_map(py, args.after)?;
            let new_index = idx_map.insert(HOLDING_INDEX_KEY, Value::Map(built));
            let py_index = wrap_persistent_map(py, new_index)?;
            let next_state = engine.bindings().new_game_state(
                py,
                args.after.getattr(intern!(py, "clock"))?,
                args.after.getattr(intern!(py, "characters"))?,
                args.after.getattr(intern!(py, "data"))?,
                py_index,
            )?;
            if args.track_writes {
                args.changed_slots
                    .push(Slot::Index(Arc::from(HOLDING_INDEX_KEY)));
            }
            Ok(Some(next_state.unbind()))
        }
    }
}

fn native_rebuild_on_reset<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    game: &Bound<'py, PyAny>,
) -> PyResult<Option<PyObject>> {
    interaction_target_clear_pending(py);
    let index_obj = game.getattr(intern!(py, "index"))?;
    let Ok(idx_pm) = index_obj.downcast::<PyPersistentMap>() else {
        return Ok(None);
    };
    let built_tb = rebuild_targeted_by_map(py, game)?;
    let built_hold = rebuild_holding_map(py, game)?;
    let new_index = idx_pm
        .borrow()
        .inner
        .insert(TARGETED_BY_INDEX_KEY, Value::Map(built_tb))
        .insert(HOLDING_INDEX_KEY, Value::Map(built_hold));
    let py_index = wrap_persistent_map(py, new_index)?;
    let next_state = engine.bindings().new_game_state(
        py,
        game.getattr(intern!(py, "clock"))?,
        game.getattr(intern!(py, "characters"))?,
        game.getattr(intern!(py, "data"))?,
        py_index,
    )?;
    Ok(Some(next_state.unbind()))
}

fn native_clear_pending_on_failure<'py>(
    py: Python<'py>,
    _engine: &PyKernelEngine,
    _args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    interaction_target_clear_pending(py);
    Ok(Some(PyTuple::empty(py).into_any().unbind()))
}

fn native_body_apply_target<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    if args.len() != 2 {
        return Ok(None);
    }
    let game = args.get_item(0)?;
    let change = args.get_item(1)?;
    let who_obj = change.getattr(intern!(py, "who"))?;
    if who_obj.is_none() {
        return Err(PyValueError::new_err(format!(
            "{TARGET_KEY} requires a character key"
        )));
    }
    let who_s: &str = who_obj.extract()?;
    let raw_val = if let Ok(rs) = game.downcast::<PyRustGameState>() {
        let Some(ch) = rs.get().inner.characters.get(who_s) else {
            return Ok(Some(game.unbind()));
        };
        ch.data.get(TARGET_KEY).cloned()
    } else {
        let chars = game.getattr(intern!(py, "characters"))?;
        let ch = chars.call_method1(intern!(py, "get"), (who_s,))?;
        if ch.is_none() {
            return Ok(Some(game.unbind()));
        }
        let ch_data = ch.getattr(intern!(py, "data"))?;
        let Ok(pm) = ch_data.downcast::<PyPersistentMap>() else {
            return Ok(None);
        };
        pm.borrow().inner.get(TARGET_KEY).cloned()
    };
    let current = match &raw_val {
        Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
        _ => None,
    };
    let raw_is_none = matches!(raw_val, None | Some(Value::Null));
    let op_obj = change.getattr(intern!(py, "op"))?;
    let op_s: &str = op_obj.extract()?;
    if op_s == "clear" {
        if raw_is_none {
            return Ok(Some(game.unbind()));
        }
        return Ok(Some(
            engine
                .with_value_tracked(py, &game, Some(who_s), TARGET_KEY, Value::Null)?
                .unbind(),
        ));
    }
    if op_s == "set" {
        let operand = change.getattr(intern!(py, "operand"))?;
        let new_target = normalize_optional_char_id_py(py, &operand, "target")?;
        if new_target == current && (new_target.is_some() || raw_is_none) {
            return Ok(Some(game.unbind()));
        }
        let val = match new_target {
            Some(s) => Value::Str(s),
            None => Value::Null,
        };
        return Ok(Some(
            engine
                .with_value_tracked(py, &game, Some(who_s), TARGET_KEY, val)?
                .unbind(),
        ));
    }
    Err(PyValueError::new_err(format!(
        "unsupported {TARGET_KEY} op {op_s:?}"
    )))
}

fn native_body_apply_held_by<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    if args.len() != 2 {
        return Ok(None);
    }
    let game = args.get_item(0)?;
    let change = args.get_item(1)?;
    let who_obj = change.getattr(intern!(py, "who"))?;
    if who_obj.is_none() {
        return Err(PyValueError::new_err(format!(
            "{HELD_BY_KEY} requires a character key"
        )));
    }
    let who_s: &str = who_obj.extract()?;
    let raw_val = if let Ok(rs) = game.downcast::<PyRustGameState>() {
        let Some(ch) = rs.get().inner.characters.get(who_s) else {
            return Ok(Some(game.unbind()));
        };
        ch.data.get(HELD_BY_KEY).cloned()
    } else {
        let chars = game.getattr(intern!(py, "characters"))?;
        let ch = chars.call_method1(intern!(py, "get"), (who_s,))?;
        if ch.is_none() {
            return Ok(Some(game.unbind()));
        }
        let ch_data = ch.getattr(intern!(py, "data"))?;
        let Ok(pm) = ch_data.downcast::<PyPersistentMap>() else {
            return Ok(None);
        };
        pm.borrow().inner.get(HELD_BY_KEY).cloned()
    };
    let current = decode_holders_val(raw_val.as_ref());
    let op_obj = change.getattr(intern!(py, "op"))?;
    let op_s: &str = op_obj.extract()?;
    let operand = change.getattr(intern!(py, "operand"))?;
    let updated: Vec<Arc<str>> = match op_s {
        "add" => {
            let init = require_char_id_py(py, &operand, "initiator")?;
            if init.as_ref() == who_s {
                return Err(PyValueError::new_err("initiator cannot hold self"));
            }
            holders_add(&current, init.as_ref())
        }
        "remove" => {
            let init = require_char_id_py(py, &operand, "initiator")?;
            holders_remove(&current, init.as_ref())
        }
        "remove_many" => {
            let mut rem = Vec::new();
            if let Ok(tup) = operand.downcast::<PyTuple>() {
                rem.reserve(tup.len());
                for item in tup.iter() {
                    rem.push(require_char_id_py(py, &item, "initiator")?);
                }
            } else if let Ok(list) = operand.downcast::<PyList>() {
                rem.reserve(list.len());
                for item in list.iter() {
                    rem.push(require_char_id_py(py, &item, "initiator")?);
                }
            } else {
                return Err(PyTypeError::new_err(
                    "remove_many operand must be a sequence of str",
                ));
            }
            holders_remove_many(&current, &rem)
        }
        "clear" => Vec::new(),
        other => {
            return Err(PyValueError::new_err(format!(
                "unsupported {HELD_BY_KEY} op {other:?}"
            )));
        }
    };
    let stored = if updated.is_empty() {
        Value::Null
    } else {
        Value::Seq(Arc::from(
            updated.into_iter().map(Value::Str).collect::<Vec<_>>(),
        ))
    };
    let raw_eff = raw_val.unwrap_or(Value::Null);
    if raw_eff.py_eq(&stored) {
        return Ok(Some(game.unbind()));
    }
    Ok(Some(
        engine
            .with_value_tracked(py, &game, Some(who_s), HELD_BY_KEY, stored)?
            .unbind(),
    ))
}

fn native_body_hold_action<'py>(
    py: Python<'py>,
    _engine: &PyKernelEngine,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    if args.len() != 1 {
        return Ok(None);
    }
    let act = args.get_item(0)?;
    let aid_obj = act.getattr(intern!(py, "action_id"))?;
    let aid: &str = aid_obj.extract()?;
    if aid != HOLD_ACTION_ID {
        return Err(PyRuntimeError::new_err(format!(
            "{HOLD_ACTION_ID} got an action of {aid}"
        )));
    }
    Ok(Some(PyTuple::empty(py).into_any().unbind()))
}

fn native_trigger_target_left<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    game: &Bound<'py, PyAny>,
    who_opt: Option<&str>,
) -> PyResult<Option<(Option<PyObject>, Vec<Slot>)>> {
    let Some(who) = who_opt else {
        return Ok(None);
    };
    let who_arc: Arc<str> = Arc::from(who);
    let mut reads: Vec<Slot> = Vec::with_capacity(6);
    reads.push(Slot::CharExists(who_arc.clone()));

    if let Ok(rs) = game.downcast::<PyRustGameState>() {
        let core_g = &rs.get().inner;
        let Some(ch) = core_g.characters.get(who) else {
            return Ok(Some((None, reads)));
        };
        reads.push(Slot::Char(who_arc.clone(), target_key_arc()));
        let Some(target) = (match ch.data.get(TARGET_KEY) {
            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
            _ => None,
        }) else {
            return Ok(Some((None, reads)));
        };
        if target.as_ref() == who {
            return Ok(Some((None, reads)));
        }
        reads.push(Slot::CharExists(target.clone()));
        let Some(target_ch) = core_g.characters.get(target.as_ref()) else {
            let payload = (who, target.as_ref())
                .into_pyobject(py)?
                .into_any()
                .unbind();
            return Ok(Some((Some(payload), reads)));
        };
        let loc_k = loc_key_arc();
        reads.push(Slot::Char(who_arc, loc_k.clone()));
        let who_loc = match ch.data.get(LOC_KEY) {
            Some(Value::Str(s)) if !s.is_empty() => Some(s.as_ref()),
            _ => None,
        };
        reads.push(Slot::Char(target.clone(), loc_k));
        let target_loc = match target_ch.data.get(LOC_KEY) {
            Some(Value::Str(s)) if !s.is_empty() => Some(s.as_ref()),
            _ => None,
        };
        if who_loc.is_some() && who_loc == target_loc {
            return Ok(Some((None, reads)));
        }
        if engine.has_active_hooks(py, IS_COLOCATION_EXEMPT_HOOK) {
            return Ok(None);
        }
        let payload = (who, target.as_ref())
            .into_pyobject(py)?
            .into_any()
            .unbind();
        return Ok(Some((Some(payload), reads)));
    }

    let chars = game.getattr(intern!(py, "characters"))?;
    let ch = chars.call_method1(intern!(py, "get"), (who,))?;
    if ch.is_none() {
        return Ok(Some((None, reads)));
    }
    reads.push(Slot::Char(who_arc.clone(), Arc::from(TARGET_KEY)));
    let Some(target) = target_from_char(py, &ch)? else {
        return Ok(Some((None, reads)));
    };
    if target.as_ref() == who {
        return Ok(Some((None, reads)));
    }

    reads.push(Slot::CharExists(target.clone()));
    let target_ch = chars.call_method1(intern!(py, "get"), (target.as_ref(),))?;
    if target_ch.is_none() {
        let payload = (who, target.as_ref())
            .into_pyobject(py)?
            .into_any()
            .unbind();
        return Ok(Some((Some(payload), reads)));
    }

    reads.push(Slot::Char(who_arc, Arc::from(LOC_KEY)));
    let who_loc = extract_norm_location_from_char(&ch)?;
    reads.push(Slot::Char(target.clone(), Arc::from(LOC_KEY)));
    let target_loc = extract_norm_location_from_char(&target_ch)?;
    if who_loc.is_some() && who_loc == target_loc {
        return Ok(Some((None, reads)));
    }

    if engine.has_active_hooks(py, IS_COLOCATION_EXEMPT_HOOK) {
        return Ok(None);
    }
    let payload = (who, target.as_ref())
        .into_pyobject(py)?
        .into_any()
        .unbind();
    Ok(Some((Some(payload), reads)))
}

fn native_trigger_stale_hold<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    game: &Bound<'py, PyAny>,
    who_opt: Option<&str>,
) -> PyResult<Option<(Option<PyObject>, Vec<Slot>)>> {
    let Some(who) = who_opt else {
        return Ok(None);
    };
    let who_arc: Arc<str> = Arc::from(who);
    let mut reads: Vec<Slot> = Vec::with_capacity(4);
    reads.push(Slot::CharExists(who_arc.clone()));

    if let Ok(rs) = game.downcast::<PyRustGameState>() {
        let core_g = &rs.get().inner;
        let Some(ch) = core_g.characters.get(who) else {
            return Ok(Some((None, reads)));
        };
        reads.push(Slot::Char(who_arc, held_by_key_arc()));
        let holders = decode_holders_val(ch.data.get(HELD_BY_KEY));
        if holders.is_empty() {
            return Ok(Some((None, reads)));
        }
        let ends = engine.bindings().ends(py);
        let mut stale: Vec<Arc<str>> = Vec::new();
        for holder in holders {
            reads.push(Slot::CharExists(holder.clone()));
            let Some(h_ch) = core_g.characters.get(holder.as_ref()) else {
                stale.push(holder);
                continue;
            };
            reads.push(Slot::CharAction(holder.clone()));
            let act = &h_ch.action;
            if act.status == erark_core::ActionStatus::InProgress {
                reads.push(Slot::Clock);
                if act.start + act.duration <= core_g.clock
                    && !ends.contains(act.action_id.as_ref())?
                {
                    stale.push(holder);
                }
                continue;
            }
            if !act.end_settled && ends.contains(act.action_id.as_ref())? {
                continue;
            }
            stale.push(holder);
        }
        if stale.is_empty() {
            return Ok(Some((None, reads)));
        }
        let stale_refs: Vec<&str> = stale.iter().map(Arc::as_ref).collect();
        let stale_tup = PyTuple::new(py, stale_refs)?;
        let payload = (who, stale_tup).into_pyobject(py)?.into_any().unbind();
        return Ok(Some((Some(payload), reads)));
    }

    let chars = game.getattr(intern!(py, "characters"))?;
    let ch = chars.call_method1(intern!(py, "get"), (who,))?;
    if ch.is_none() {
        return Ok(Some((None, reads)));
    }
    reads.push(Slot::Char(who_arc, Arc::from(HELD_BY_KEY)));
    let holders = holders_from_char(py, &ch)?;
    if holders.is_empty() {
        return Ok(Some((None, reads)));
    }

    let bindings = engine.bindings();
    let ends = bindings.ends(py);
    let in_progress = bindings.status_in_progress(py);
    let mut clock_opt: Option<i64> = None;
    let mut stale: Vec<Arc<str>> = Vec::new();

    for holder in holders {
        reads.push(Slot::CharExists(holder.clone()));
        let h_ch = chars.call_method1(intern!(py, "get"), (holder.as_ref(),))?;
        if h_ch.is_none() {
            stale.push(holder);
            continue;
        }
        reads.push(Slot::CharAction(holder.clone()));
        let act = h_ch.getattr(intern!(py, "action"))?;
        let status = act.getattr(intern!(py, "status"))?;
        let aid = act.getattr(intern!(py, "action_id"))?;
        if status.is(in_progress) {
            reads.push(Slot::Clock);
            let clock = match clock_opt {
                Some(c) => c,
                None => {
                    let c: i64 = game.getattr(intern!(py, "clock"))?.extract()?;
                    clock_opt = Some(c);
                    c
                }
            };
            let start: i64 = act.getattr(intern!(py, "start"))?.extract()?;
            let duration: i64 = act.getattr(intern!(py, "duration"))?.extract()?;
            if start + duration <= clock && !ends.contains(&aid)? {
                stale.push(holder);
            }
            continue;
        }
        let end_settled: bool = act.getattr(intern!(py, "end_settled"))?.extract()?;
        if !end_settled && ends.contains(&aid)? {
            continue;
        }
        stale.push(holder);
    }

    if stale.is_empty() {
        return Ok(Some((None, reads)));
    }
    let stale_refs: Vec<&str> = stale.iter().map(Arc::as_ref).collect();
    let stale_tup = PyTuple::new(py, stale_refs)?;
    let payload = (who, stale_tup).into_pyobject(py)?.into_any().unbind();
    Ok(Some((Some(payload), reads)))
}

pub(crate) fn register_native_callbacks(registry: &mut NativeCallbackRegistry) {
    registry.register_input_hook(
        CAPTURE_ENDED_ACTION_NATIVE_ID,
        Arc::new(native_capture_ended_action),
    );
    registry.register_output_hook(
        RELEASE_HOLDS_ON_END_NATIVE_ID,
        Arc::new(native_release_holds_on_end_action),
    );
    registry.register_commit_maintainer(
        MAINTAIN_TARGETED_BY_NATIVE_ID,
        Arc::new(native_maintain_targeted_by),
    );
    registry.register_commit_maintainer(
        MAINTAIN_HOLDING_NATIVE_ID,
        Arc::new(native_maintain_holding),
    );
    registry.register_output_hook(
        REBUILD_ON_RESET_NATIVE_ID,
        Arc::new(native_rebuild_on_reset),
    );
    registry.register_input_hook(
        CLEAR_PENDING_ON_FAILURE_NATIVE_ID,
        Arc::new(native_clear_pending_on_failure),
    );
    registry.register_body(APPLY_TARGET_NATIVE_ID, Arc::new(native_body_apply_target));
    registry.register_body(APPLY_HELD_BY_NATIVE_ID, Arc::new(native_body_apply_held_by));
    registry.register_body(HOLD_ACTION_NATIVE_ID, Arc::new(native_body_hold_action));
    registry.register_trigger(
        TARGET_LEFT_TRIGGER_NATIVE_ID,
        Arc::new(native_trigger_target_left),
    );
    registry.register_trigger(
        STALE_HOLD_TRIGGER_NATIVE_ID,
        Arc::new(native_trigger_stale_hold),
    );
}

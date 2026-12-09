use std::collections::BTreeSet;
use std::sync::Arc;

use erark_core::{MapUpdateOp, PersistentMap, Slot, Value, apply_map_updates_with_base};
use player_context::{
    BY_LOCATION_INDEX_KEY, FIELD_ALL, FIELD_DEFAULT_TARGET, FIELD_LOCATION, FIELD_MEMBERS,
    FIELD_OTHERS, FIELD_PROTAGONIST, LOCATION_KEY, PROTAGONIST_KEY, PlayerContextIndex,
    REQUEST_PLAYER_ACTION_HOOK, SAME_ROOM_INDEX_KEY, apply_same_room_map_delta,
    build_same_room_from_bucket_map, build_same_room_index_map,
};
use pyo3::exceptions::{PyKeyError, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyString, PyTuple};

use crate::character_location_bridge::{extract_norm_location_from_char, location_of_py};
use crate::engine_bridge::{NativeCallbackRegistry, NativeMaintainerArgs, PyKernelEngine};
use crate::state_bridge::PyRustGameState;
use crate::{PyPersistentMap, extract_str_key, value_to_py, wrap_persistent_map};

const ROUTE_PROTAGONIST_PICK_NATIVE_ID: &str = "player_context.route_protagonist_pick";
const MAINTAIN_SAME_ROOM_NATIVE_ID: &str = "player_context.maintain_same_room";
const REBUILD_ON_RESET_NATIVE_ID: &str = "player_context.rebuild_on_reset";
const APPLY_PROTAGONIST_NATIVE_ID: &str = "player_context.apply_protagonist";
const CAN_SEE_NATIVE_ID: &str = "player_context.can_see";
const CHARACTER_LOCATION_MODULE: &str = "plugins.character_location";
const PLAYER_CONTEXT_MODULE: &str = "plugins.player_context";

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
        wrap_persistent_map(py, self.inner.to_persistent_map())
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
    wrap_persistent_map(py, built)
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
    wrap_persistent_map(py, built)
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

fn norm_non_empty_val(val: Option<&Value>) -> Option<Arc<str>> {
    match val {
        Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
        _ => None,
    }
}

fn raw_protagonist_is_some(py: Python<'_>, data: &Bound<'_, PyAny>) -> PyResult<bool> {
    if let Ok(pm) = data.downcast::<PyPersistentMap>() {
        return Ok(!matches!(
            pm.borrow().inner.get(PROTAGONIST_KEY),
            None | Some(Value::Null)
        ));
    }
    let raw = data.call_method1(intern!(py, "get"), (PROTAGONIST_KEY,))?;
    Ok(!raw.is_none())
}

fn protagonist_of_py(py: Python<'_>, game: &Bound<'_, PyAny>) -> PyResult<Option<Arc<str>>> {
    if let Ok(rs) = game.downcast::<PyRustGameState>() {
        let core_g = &rs.get().inner;
        let Some(who) = norm_non_empty_val(core_g.data.get(PROTAGONIST_KEY)) else {
            return Ok(None);
        };
        return Ok(if core_g.characters.contains_key(who.as_ref()) {
            Some(who)
        } else {
            None
        });
    }
    let data = game.getattr(intern!(py, "data"))?;
    let raw_opt: Option<Arc<str>> = if let Ok(pm) = data.downcast::<PyPersistentMap>() {
        norm_non_empty_val(pm.borrow().inner.get(PROTAGONIST_KEY))
    } else {
        let raw = data.call_method1(intern!(py, "get"), (PROTAGONIST_KEY,))?;
        if raw.is_instance_of::<PyString>() {
            let s = extract_str_key(py, &raw)?;
            if s.is_empty() { None } else { Some(s) }
        } else {
            None
        }
    };
    let Some(who) = raw_opt else {
        return Ok(None);
    };
    let chars = game.getattr(intern!(py, "characters"))?;
    if chars.contains(who.as_ref())? {
        Ok(Some(who))
    } else {
        Ok(None)
    }
}

fn is_valid_same_room_pm(pm: &PersistentMap) -> bool {
    let ok_opt_str = |k: &str| {
        matches!(
            pm.get(k),
            None | Some(Value::Null) | Some(Value::Str(_))
        )
    };
    ok_opt_str(FIELD_PROTAGONIST)
        && ok_opt_str(FIELD_LOCATION)
        && ok_opt_str(FIELD_DEFAULT_TARGET)
        && matches!(pm.get(FIELD_OTHERS), Some(Value::Seq(_)))
        && matches!(pm.get(FIELD_ALL), Some(Value::Seq(_)))
        && matches!(pm.get(FIELD_MEMBERS), Some(Value::Map(_)))
}

fn rebuild_same_room_full_py<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    game: &Bound<'py, PyAny>,
) -> PyResult<Option<PyObject>> {
    let index_obj = game.getattr(intern!(py, "index"))?;
    let Ok(idx_pm) = index_obj.downcast::<PyPersistentMap>() else {
        return Ok(None);
    };
    let protag = protagonist_of_py(py, game)?;
    let built = match protag {
        None => PlayerContextIndex::empty().to_persistent_map(),
        Some(protag_who) => {
            let protag_loc = location_of_py(game, protag_who.as_ref())?;
            let chars = game.getattr(intern!(py, "characters"))?;
            let items = chars.call_method0(intern!(py, "items"))?;
            let mut entries: Vec<(Arc<str>, Option<Arc<str>>)> = Vec::new();
            for pair in items.try_iter()? {
                let pair = pair?;
                let (who_obj, ch_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
                let who = extract_str_key(py, &who_obj)?;
                let loc = extract_norm_location_from_char(&ch_obj)?;
                entries.push((who, loc));
            }
            build_same_room_index_map(
                Some(protag_who.as_ref()),
                protag_loc.as_deref(),
                entries,
            )
        }
    };
    let new_index = idx_pm
        .borrow()
        .inner
        .insert(SAME_ROOM_INDEX_KEY, Value::Map(built));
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

fn fresh_by_location_pm(
    py: Python<'_>,
    engine: &PyKernelEngine,
    after: &Bound<'_, PyAny>,
) -> PyResult<Option<PersistentMap>> {
    let loaded = engine
        .bindings()
        .core_module(py)
        .call_method0(intern!(py, "loaded_plugins"))?;
    let mut loc_idx: Option<usize> = None;
    let mut self_idx: Option<usize> = None;
    for (i, item) in loaded.try_iter()?.enumerate() {
        let item = item?;
        if let Ok(s) = item.extract::<&str>() {
            if s == CHARACTER_LOCATION_MODULE {
                loc_idx = Some(i);
            } else if s == PLAYER_CONTEXT_MODULE {
                self_idx = Some(i);
            }
        }
    }
    let (Some(li), Some(si)) = (loc_idx, self_idx) else {
        return Ok(None);
    };
    if li >= si {
        return Ok(None);
    }
    let index_obj = after.getattr(intern!(py, "index"))?;
    let Ok(idx_pm) = index_obj.downcast::<PyPersistentMap>() else {
        return Ok(None);
    };
    match idx_pm.borrow().inner.get(BY_LOCATION_INDEX_KEY) {
        Some(Value::Map(by_loc)) => Ok(Some(by_loc.clone())),
        _ => Ok(None),
    }
}

fn rebuild_for_protagonist_py<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    after: &Bound<'py, PyAny>,
    protag: &Arc<str>,
    protag_loc: Option<&Arc<str>>,
) -> PyResult<Option<PyObject>> {
    let index_obj = after.getattr(intern!(py, "index"))?;
    let Ok(idx_pm) = index_obj.downcast::<PyPersistentMap>() else {
        return Ok(None);
    };
    let chars = after.getattr(intern!(py, "characters"))?;
    let built = if let Some(ploc) = protag_loc {
        if let Some(by_loc) = fresh_by_location_pm(py, engine, after)? {
            let mut bucket: Vec<Arc<str>> = Vec::new();
            if let Some(Value::Seq(items)) = by_loc.get(ploc.as_ref()) {
                for item in items.iter() {
                    if let Value::Str(w) = item {
                        if chars.contains(w.as_ref())? {
                            bucket.push(w.clone());
                        }
                    }
                }
            }
            build_same_room_from_bucket_map(protag.as_ref(), ploc.as_ref(), bucket)
        } else {
            let items = chars.call_method0(intern!(py, "items"))?;
            let mut entries: Vec<(Arc<str>, Option<Arc<str>>)> = Vec::new();
            for pair in items.try_iter()? {
                let pair = pair?;
                let (who_obj, ch_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
                let who = extract_str_key(py, &who_obj)?;
                let loc = extract_norm_location_from_char(&ch_obj)?;
                entries.push((who, loc));
            }
            build_same_room_index_map(Some(protag.as_ref()), Some(ploc.as_ref()), entries)
        }
    } else {
        let items = chars.call_method0(intern!(py, "items"))?;
        let mut entries: Vec<(Arc<str>, Option<Arc<str>>)> = Vec::new();
        for pair in items.try_iter()? {
            let pair = pair?;
            let (who_obj, ch_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
            let who = extract_str_key(py, &who_obj)?;
            let loc = extract_norm_location_from_char(&ch_obj)?;
            entries.push((who, loc));
        }
        build_same_room_index_map(Some(protag.as_ref()), None, entries)
    };
    let new_index = idx_pm
        .borrow()
        .inner
        .insert(SAME_ROOM_INDEX_KEY, Value::Map(built));
    let py_index = wrap_persistent_map(py, new_index)?;
    let next_state = engine.bindings().new_game_state(
        py,
        after.getattr(intern!(py, "clock"))?,
        chars,
        after.getattr(intern!(py, "data"))?,
        py_index,
    )?;
    Ok(Some(next_state.unbind()))
}

fn native_route_protagonist_pick<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    if args.len() != 1 {
        return Ok(None);
    }
    let who_obj = args.get_item(0)?;
    if !who_obj.is_instance_of::<PyString>() {
        return Ok(Some(args.clone().into_any().unbind()));
    }
    let who_s: &str = who_obj.extract()?;
    if who_s.is_empty() {
        return Ok(Some(args.clone().into_any().unbind()));
    }
    let game = engine.read_boundary(py)?;
    if let Some(protag) = protagonist_of_py(py, &game)? {
        if protag.as_ref() == who_s {
            let act = engine.send_with_non_settle_guard(py, REQUEST_PLAYER_ACTION_HOOK, args)?;
            let intercepted = engine.bindings().intercept_cls(py).call1((act,))?;
            return Ok(Some(intercepted.unbind()));
        }
    }
    Ok(Some(args.clone().into_any().unbind()))
}

fn native_maintain_same_room<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &mut NativeMaintainerArgs<'_, 'py>,
) -> PyResult<Option<PyObject>> {
    if let Ok(rs) = args.after.downcast::<PyRustGameState>() {
        let core_orig = &rs.get().inner;
        let raw_protag_val = core_orig.data.get(PROTAGONIST_KEY);
        let raw_protag = norm_non_empty_val(raw_protag_val);
        let after_protag = raw_protag
            .as_ref()
            .filter(|w| core_orig.characters.contains_key(w.as_ref()))
            .cloned();
        let raw_is_some = !matches!(raw_protag_val, None | Some(Value::Null));
        let mutated_core: Option<erark_core::GameState> = if raw_is_some && after_protag.is_none() {
            if args.track_writes {
                args.changed_slots
                    .push(Slot::Global(Arc::from(PROTAGONIST_KEY)));
            }
            Some(erark_core::GameState::new(
                core_orig.clock,
                core_orig.characters.clone(),
                core_orig.data.insert(PROTAGONIST_KEY, Value::Null),
                core_orig.index.clone(),
            ))
        } else {
            None
        };
        let core_cur = mutated_core.as_ref().unwrap_or(core_orig);

        if let Some(Value::Map(raw_idx)) = core_cur.index.get(SAME_ROOM_INDEX_KEY) {
            if is_valid_same_room_pm(raw_idx) {
                let idx_protag = norm_non_empty_val(raw_idx.get(FIELD_PROTAGONIST));
                let idx_loc = norm_non_empty_val(raw_idx.get(FIELD_LOCATION));
                if let Some(protag_who) = after_protag {
                    let after_loc = core_cur.characters.get(protag_who.as_ref()).and_then(|ch| {
                        match ch.data.get(LOCATION_KEY) {
                            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                            _ => None,
                        }
                    });
                    if idx_protag.as_deref() == Some(protag_who.as_ref()) && idx_loc == after_loc {
                        let members_opt = match raw_idx.get(FIELD_MEMBERS) {
                            Some(Value::Map(m)) => Some(m),
                            _ => None,
                        };
                        let mut transitions: Vec<(Arc<str>, bool)> = Vec::new();
                        if args.roster_set.is_empty() {
                            if let Some(whos) = args.char_map.get(LOCATION_KEY) {
                                for who in whos {
                                    if who.as_ref() == protag_who.as_ref() {
                                        continue;
                                    }
                                    let in_room = match core_cur.characters.get(who.as_ref()) {
                                        None => false,
                                        Some(_) if after_loc.is_none() => true,
                                        Some(ch) => {
                                            let loc = match ch.data.get(LOCATION_KEY) {
                                                Some(Value::Str(s)) if !s.is_empty() => {
                                                    Some(s.as_ref())
                                                }
                                                _ => None,
                                            };
                                            loc == after_loc.as_deref()
                                        }
                                    };
                                    if let Some(members) = members_opt {
                                        if members.contains_key(who.as_ref()) == in_room {
                                            continue;
                                        }
                                    }
                                    transitions.push((who.clone(), in_room));
                                }
                            }
                        } else {
                            let mut touched: BTreeSet<Arc<str>> = BTreeSet::new();
                            if let Some(whos) = args.char_map.get(LOCATION_KEY) {
                                for who in whos {
                                    if who.as_ref() != protag_who.as_ref() {
                                        touched.insert(who.clone());
                                    }
                                }
                            }
                            for who in args.roster_set {
                                if who.as_ref() != protag_who.as_ref() {
                                    touched.insert(who.clone());
                                }
                            }
                            for who in touched {
                                let in_room = match core_cur.characters.get(who.as_ref()) {
                                    None => false,
                                    Some(_) if after_loc.is_none() => true,
                                    Some(ch) => {
                                        let loc = match ch.data.get(LOCATION_KEY) {
                                            Some(Value::Str(s)) if !s.is_empty() => {
                                                Some(s.as_ref())
                                            }
                                            _ => None,
                                        };
                                        loc == after_loc.as_deref()
                                    }
                                };
                                if let Some(members) = members_opt {
                                    if members.contains_key(who.as_ref()) == in_room {
                                        continue;
                                    }
                                }
                                transitions.push((who, in_room));
                            }
                        }
                        if transitions.is_empty() {
                            return Ok(Some(if let Some(mc) = mutated_core {
                                Py::new(py, PyRustGameState::from_inner(mc))?.into_any()
                            } else {
                                args.after.clone().unbind()
                            }));
                        }
                        let updates = apply_same_room_map_delta(raw_idx, &transitions);
                        if updates.is_empty() {
                            return Ok(Some(if let Some(mc) = mutated_core {
                                Py::new(py, PyRustGameState::from_inner(mc))?.into_any()
                            } else {
                                args.after.clone().unbind()
                            }));
                        }
                        let (updated_same_room, subkeys, changed) =
                            apply_map_updates_with_base(raw_idx, true, &updates);
                        if !changed {
                            return Ok(Some(if let Some(mc) = mutated_core {
                                Py::new(py, PyRustGameState::from_inner(mc))?.into_any()
                            } else {
                                args.after.clone().unbind()
                            }));
                        }
                        let next_core = core_cur
                            .with_index(Arc::from(SAME_ROOM_INDEX_KEY), Value::Map(updated_same_room));
                        if args.track_writes {
                            for sub in subkeys {
                                args.changed_slots
                                    .push(Slot::IndexSub(Arc::from(SAME_ROOM_INDEX_KEY), sub));
                            }
                        }
                        return Ok(Some(
                            Py::new(py, PyRustGameState::from_inner(next_core))?.into_any(),
                        ));
                    }
                }
            }
        }
    }

    let mut current = args.after.clone();
    let cur_data = current.getattr(intern!(py, "data"))?;
    let after_protag = protagonist_of_py(py, &current)?;
    if raw_protagonist_is_some(py, &cur_data)? && after_protag.is_none() {
        let Ok(data_pm) = cur_data.downcast::<PyPersistentMap>() else {
            return Ok(None);
        };
        let next_data = data_pm.borrow().inner.insert(PROTAGONIST_KEY, Value::Null);
        let py_data = wrap_persistent_map(py, next_data)?.into_bound(py);
        current = engine.bindings().new_game_state(
            py,
            current.getattr(intern!(py, "clock"))?,
            current.getattr(intern!(py, "characters"))?,
            py_data,
            current.getattr(intern!(py, "index"))?.unbind(),
        )?;
        if args.track_writes {
            args.changed_slots
                .push(Slot::Global(Arc::from(PROTAGONIST_KEY)));
        }
    }

    let index_obj = current.getattr(intern!(py, "index"))?;
    let Ok(idx_pm) = index_obj.downcast::<PyPersistentMap>() else {
        return Ok(None);
    };
    let idx_map = idx_pm.borrow().inner.clone();
    let Some(Value::Map(raw_idx)) = idx_map.get(SAME_ROOM_INDEX_KEY) else {
        let Some(rebuilt) = rebuild_same_room_full_py(py, engine, &current)? else {
            return Ok(None);
        };
        if args.track_writes {
            args.changed_slots
                .push(Slot::Index(Arc::from(SAME_ROOM_INDEX_KEY)));
        }
        return Ok(Some(rebuilt));
    };
    if !is_valid_same_room_pm(raw_idx) {
        let Some(rebuilt) = rebuild_same_room_full_py(py, engine, &current)? else {
            return Ok(None);
        };
        if args.track_writes {
            args.changed_slots
                .push(Slot::Index(Arc::from(SAME_ROOM_INDEX_KEY)));
        }
        return Ok(Some(rebuilt));
    }

    let idx_protag = norm_non_empty_val(raw_idx.get(FIELD_PROTAGONIST));
    let idx_loc = norm_non_empty_val(raw_idx.get(FIELD_LOCATION));

    let Some(protag_who) = after_protag else {
        let others_empty = matches!(raw_idx.get(FIELD_OTHERS), Some(Value::Seq(s)) if s.is_empty());
        let all_empty = matches!(raw_idx.get(FIELD_ALL), Some(Value::Seq(s)) if s.is_empty());
        if idx_protag.is_none() && idx_loc.is_none() && others_empty && all_empty {
            return Ok(Some(current.unbind()));
        }
        let empty_built = PlayerContextIndex::empty().to_persistent_map();
        let new_index = idx_map.insert(SAME_ROOM_INDEX_KEY, Value::Map(empty_built));
        let py_index = wrap_persistent_map(py, new_index)?;
        let next_state = engine.bindings().new_game_state(
            py,
            current.getattr(intern!(py, "clock"))?,
            current.getattr(intern!(py, "characters"))?,
            current.getattr(intern!(py, "data"))?,
            py_index,
        )?;
        if args.track_writes {
            args.changed_slots
                .push(Slot::Index(Arc::from(SAME_ROOM_INDEX_KEY)));
        }
        return Ok(Some(next_state.unbind()));
    };

    let after_loc = location_of_py(&current, protag_who.as_ref())?;
    if idx_protag.as_deref() != Some(protag_who.as_ref()) || idx_loc != after_loc {
        let Some(rebuilt) =
            rebuild_for_protagonist_py(py, engine, &current, &protag_who, after_loc.as_ref())?
        else {
            return Ok(None);
        };
        if args.track_writes {
            args.changed_slots
                .push(Slot::Index(Arc::from(SAME_ROOM_INDEX_KEY)));
        }
        return Ok(Some(rebuilt));
    }

    let mut touched: BTreeSet<Arc<str>> = BTreeSet::new();
    if let Some(whos) = args.char_map.get(LOCATION_KEY) {
        for who in whos {
            if who.as_ref() != protag_who.as_ref() {
                touched.insert(who.clone());
            }
        }
    }
    for who in args.roster_set {
        if who.as_ref() != protag_who.as_ref() {
            touched.insert(who.clone());
        }
    }
    if touched.is_empty() {
        return Ok(Some(current.unbind()));
    }

    let chars = current.getattr(intern!(py, "characters"))?;
    let members_opt = match raw_idx.get(FIELD_MEMBERS) {
        Some(Value::Map(m)) => Some(m),
        _ => None,
    };
    let mut transitions: Vec<(Arc<str>, bool)> = Vec::new();
    for who in touched {
        let ch = chars.call_method1(intern!(py, "get"), (who.as_ref(),))?;
        let in_room = if ch.is_none() {
            false
        } else if after_loc.is_none() {
            true
        } else {
            extract_norm_location_from_char(&ch)? == after_loc
        };
        if let Some(members) = members_opt {
            if members.contains_key(who.as_ref()) == in_room {
                continue;
            }
        }
        transitions.push((who, in_room));
    }
    if transitions.is_empty() {
        return Ok(Some(current.unbind()));
    }
    let updates = apply_same_room_map_delta(raw_idx, &transitions);
    if updates.is_empty() {
        return Ok(Some(current.unbind()));
    }
    let (updated_same_room, subkeys, changed) = apply_map_updates_with_base(raw_idx, true, &updates);
    if !changed {
        return Ok(Some(current.unbind()));
    }
    let new_index = idx_map.insert(SAME_ROOM_INDEX_KEY, Value::Map(updated_same_room));
    let py_index = wrap_persistent_map(py, new_index)?;
    let next_state = engine.bindings().new_game_state(
        py,
        current.getattr(intern!(py, "clock"))?,
        chars,
        current.getattr(intern!(py, "data"))?,
        py_index,
    )?;
    if args.track_writes {
        for sub in subkeys {
            args.changed_slots
                .push(Slot::IndexSub(Arc::from(SAME_ROOM_INDEX_KEY), sub));
        }
    }
    Ok(Some(next_state.unbind()))
}

fn native_rebuild_on_reset<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    game: &Bound<'py, PyAny>,
) -> PyResult<Option<PyObject>> {
    let mut current = game.clone();
    let cur_data = current.getattr(intern!(py, "data"))?;
    if raw_protagonist_is_some(py, &cur_data)? && protagonist_of_py(py, &current)?.is_none() {
        let Ok(data_pm) = cur_data.downcast::<PyPersistentMap>() else {
            return Ok(None);
        };
        let next_data = data_pm.borrow().inner.insert(PROTAGONIST_KEY, Value::Null);
        let py_data = wrap_persistent_map(py, next_data)?.into_bound(py);
        current = engine.bindings().new_game_state(
            py,
            current.getattr(intern!(py, "clock"))?,
            current.getattr(intern!(py, "characters"))?,
            py_data,
            current.getattr(intern!(py, "index"))?.unbind(),
        )?;
    }
    rebuild_same_room_full_py(py, engine, &current)
}

fn native_body_apply_protagonist<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    if args.len() != 2 {
        return Ok(None);
    }
    let game = args.get_item(0)?;
    let change = args.get_item(1)?;
    if !change.getattr(intern!(py, "who"))?.is_none() {
        return Err(PyValueError::new_err(format!(
            "{PROTAGONIST_KEY} is a global-only key"
        )));
    }
    let op_obj = change.getattr(intern!(py, "op"))?;
    let op_s: &str = op_obj.extract()?;
    let data = game.getattr(intern!(py, "data"))?;
    let Ok(data_pm) = data.downcast::<PyPersistentMap>() else {
        return Ok(None);
    };
    let cur_raw = data_pm.borrow().inner.get(PROTAGONIST_KEY).cloned();
    if op_s == "clear" {
        if matches!(cur_raw, None | Some(Value::Null)) {
            return Ok(Some(game.unbind()));
        }
        return Ok(Some(
            engine
                .with_value_tracked(py, &game, None, PROTAGONIST_KEY, Value::Null)?
                .unbind(),
        ));
    }
    if op_s != "set" {
        return Err(PyValueError::new_err(format!(
            "unsupported player_context op {op_s:?}"
        )));
    }
    let operand = change.getattr(intern!(py, "operand"))?;
    if operand.is_none() {
        if matches!(cur_raw, None | Some(Value::Null)) {
            return Ok(Some(game.unbind()));
        }
        return Ok(Some(
            engine
                .with_value_tracked(py, &game, None, PROTAGONIST_KEY, Value::Null)?
                .unbind(),
        ));
    }
    if !operand.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(format!(
            "protagonist must be str or None, got {}",
            operand.get_type().name()?
        )));
    }
    let target = extract_str_key(py, &operand)?;
    if target.is_empty() {
        return Err(PyValueError::new_err(
            "protagonist must be a non-empty string or None",
        ));
    }
    let chars = game.getattr(intern!(py, "characters"))?;
    if !chars.contains(target.as_ref())? {
        return Err(PyKeyError::new_err(target.to_string()));
    }
    if matches!(&cur_raw, Some(Value::Str(cur)) if cur.as_ref() == target.as_ref()) {
        return Ok(Some(game.unbind()));
    }
    Ok(Some(
        engine
            .with_value_tracked(py, &game, None, PROTAGONIST_KEY, Value::Str(target))?
            .unbind(),
    ))
}

fn native_body_can_see<'py>(
    py: Python<'py>,
    _engine: &PyKernelEngine,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    if args.len() != 2 {
        return Ok(None);
    }
    let game = args.get_item(0)?;
    let who_obj = args.get_item(1)?;
    let index_obj = game.getattr(intern!(py, "index"))?;
    let Ok(idx_pm) = index_obj.downcast::<PyPersistentMap>() else {
        // TrackedGameState or custom mapping: fall back to Python for read tracking.
        return Ok(None);
    };
    if !who_obj.is_instance_of::<PyString>() {
        return Ok(Some(PyBool::new(py, false).to_owned().into_any().unbind()));
    }
    let who_s: &str = who_obj.extract()?;
    if who_s.is_empty() {
        return Ok(Some(PyBool::new(py, false).to_owned().into_any().unbind()));
    }
    if let Some(Value::Map(same_room)) = idx_pm.borrow().inner.get(SAME_ROOM_INDEX_KEY) {
        if let Some(Value::Map(members)) = same_room.get(FIELD_MEMBERS) {
            let hit = members.contains_key(who_s);
            return Ok(Some(PyBool::new(py, hit).to_owned().into_any().unbind()));
        }
    }
    let Some(protag) = protagonist_of_py(py, &game)? else {
        return Ok(Some(PyBool::new(py, false).to_owned().into_any().unbind()));
    };
    let chars = game.getattr(intern!(py, "characters"))?;
    if !chars.contains(who_s)? {
        return Ok(Some(PyBool::new(py, false).to_owned().into_any().unbind()));
    }
    if who_s == protag.as_ref() {
        return Ok(Some(PyBool::new(py, true).to_owned().into_any().unbind()));
    }
    let protag_loc = location_of_py(&game, protag.as_ref())?;
    let hit = match protag_loc {
        None => true,
        Some(ploc) => location_of_py(&game, who_s)?.as_deref() == Some(ploc.as_ref()),
    };
    Ok(Some(PyBool::new(py, hit).to_owned().into_any().unbind()))
}

pub(crate) fn register_native_callbacks(registry: &mut NativeCallbackRegistry) {
    registry.register_input_hook(
        ROUTE_PROTAGONIST_PICK_NATIVE_ID,
        Arc::new(native_route_protagonist_pick),
    );
    registry.register_commit_maintainer(
        MAINTAIN_SAME_ROOM_NATIVE_ID,
        Arc::new(native_maintain_same_room),
    );
    registry.register_output_hook(
        REBUILD_ON_RESET_NATIVE_ID,
        Arc::new(native_rebuild_on_reset),
    );
    registry.register_body(
        APPLY_PROTAGONIST_NATIVE_ID,
        Arc::new(native_body_apply_protagonist),
    );
    registry.register_body(CAN_SEE_NATIVE_ID, Arc::new(native_body_can_see));
}

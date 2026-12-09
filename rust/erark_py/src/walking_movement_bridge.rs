use std::cell::RefCell;
use std::collections::HashSet;
use std::sync::Arc;

use character_location::LOCATION_KEY as LOC_KEY;
use erark_core::{
    Action as CoreAction, ActionStatus as CoreActionStatus, ChangePayload,
    Character as CoreCharacter, Effect, GameState as CoreGameState, PersistentMap, Slot, Value,
};
use pyo3::exceptions::{PyKeyError, PyOverflowError, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyString, PyTuple};
use walking_movement::{
    CHECK_PASSABILITY_HOOK, DEFAULT_HOP_DURATION, DESTINATION_KEY, PLUGIN_ID, RoutingError,
    RoutingTable, SHOULD_HAND_TO_DECIDER_HOOK, WALK_ACTION_ID,
};

use crate::character_location_bridge::{
    extract_norm_location_from_char, location_of_py, relocate_native_fast,
};
use crate::commit_batch::PyNativeEffectBatch;
use crate::engine_bridge::{
    NativeCallbackRegistry, NativeMaintainerArgs, PyKernelEngine, record_native_batch_for_resolve,
};
use crate::state_bridge::{PyRustAction, PyRustGameState};
use crate::{PyPersistentMap, extract_str_key, wrap_persistent_map};

const RELOCATE_HOOK: &str = "character_location.Relocate";
const MAX_PASSABILITY_DETOURS: usize = 4;

const PREPARE_STARTED_ACTION_NATIVE_ID: &str = "walking_movement.prepare_started_action";
const FINALIZE_STARTED_ACTION_NATIVE_ID: &str = "walking_movement.finalize_started_action";
const CLEAR_DEST_ON_ARRIVAL_NATIVE_ID: &str = "walking_movement.clear_destination_on_arrival";
const CLEAR_PENDING_ON_FAILURE_NATIVE_ID: &str = "walking_movement.clear_pending_on_failure";
const CLEAR_PENDING_ON_RESET_NATIVE_ID: &str = "walking_movement.clear_pending_on_reset";
const WALK_ACTION_NATIVE_ID: &str = "walking_movement.walk";
const APPLY_DESTINATION_NATIVE_ID: &str = "walking_movement.apply_destination";

enum ActiveRoutingState {
    Unset,
    Native(Arc<RoutingTable>),
    PythonFallback,
}

thread_local! {
    static ACTIVE_ROUTING: RefCell<ActiveRoutingState> =
        const { RefCell::new(ActiveRoutingState::Unset) };
}

struct PendingStart {
    who: Arc<str>,
    action_id: Arc<str>,
    force_clear: bool,
    clear_reason: Option<&'static str>,
    verified_hop: Option<(Arc<str>, Arc<str>, Option<Arc<str>>)>,
}

thread_local! {
    static PENDING_STARTS: RefCell<Vec<PendingStart>> = const { RefCell::new(Vec::new()) };
}

#[pyfunction]
#[pyo3(signature = (table=None, python_fallback=false))]
pub(crate) fn walking_movement_set_active_table(
    table: Option<&PyWalkingRoutingTable>,
    python_fallback: bool,
) {
    ACTIVE_ROUTING.with(|cell| {
        *cell.borrow_mut() = match table {
            Some(t) => ActiveRoutingState::Native(Arc::clone(&t.inner)),
            None if python_fallback => ActiveRoutingState::PythonFallback,
            None => ActiveRoutingState::Unset,
        };
    });
}

#[pyfunction]
pub(crate) fn walking_movement_clear_pending() {
    PENDING_STARTS.with(|s| s.borrow_mut().clear());
}

fn routing_err_to_py(err: RoutingError) -> PyErr {
    match err {
        RoutingError::MissingNeighbor(name) => PyKeyError::new_err(name),
        RoutingError::UnknownEdge { from, to } => PyKeyError::new_err((from, to)),
        RoutingError::Overflow => PyOverflowError::new_err(err.to_string()),
        RoutingError::EmptyLocationId
        | RoutingError::DuplicateLocation(_)
        | RoutingError::DuplicateEdge { .. }
        | RoutingError::NonPositiveWeight { .. } => PyValueError::new_err(err.to_string()),
    }
}

fn extract_str(obj: &Bound<'_, PyAny>, role: &str) -> PyResult<String> {
    if !obj.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(format!("{role} must be a str")));
    }
    obj.extract::<String>()
}

#[pyclass(name = "WalkingRoutingTable", frozen)]
pub(crate) struct PyWalkingRoutingTable {
    inner: Arc<RoutingTable>,
}

#[pymethods]
impl PyWalkingRoutingTable {
    #[new]
    #[pyo3(signature = (adjacency, version=1))]
    fn new(adjacency: &Bound<'_, PyDict>, version: u64) -> PyResult<Self> {
        let mut entries: Vec<(String, Vec<(String, i64)>)> = Vec::with_capacity(adjacency.len());
        for (node_key, raw_neighbors) in adjacency.iter() {
            let from_name = extract_str(&node_key, "location id")?;
            let neighbors_dict = raw_neighbors
                .downcast::<PyDict>()
                .map_err(|_| PyTypeError::new_err("adjacency entry must be a dict"))?;
            let mut edges: Vec<(String, i64)> = Vec::with_capacity(neighbors_dict.len());
            for (nbr_key, raw_weight) in neighbors_dict.iter() {
                let to_name = extract_str(&nbr_key, "neighbor location id")?;
                if !raw_weight.is_exact_instance_of::<PyInt>() {
                    return Err(PyTypeError::new_err("edge weight must be an exact int"));
                }
                let weight: i64 = raw_weight.extract()?;
                edges.push((to_name, weight));
            }
            entries.push((from_name, edges));
        }
        let inner = RoutingTable::from_adjacency(&entries, version).map_err(routing_err_to_py)?;
        Ok(Self {
            inner: Arc::new(inner),
        })
    }

    #[getter]
    fn version(&self) -> u64 {
        self.inner.version()
    }

    #[getter]
    fn node_count(&self) -> usize {
        self.inner.node_count()
    }

    #[getter]
    fn edge_count(&self) -> usize {
        self.inner.edge_count()
    }

    fn locations(&self, py: Python<'_>) -> PyResult<Py<PyTuple>> {
        Ok(PyTuple::new(py, self.inner.locations())?.unbind())
    }

    fn has_location(&self, loc: &str) -> bool {
        self.inner.has_location(loc)
    }

    fn has_edge(&self, from_loc: &str, next_loc: &str) -> bool {
        self.inner.has_edge(from_loc, next_loc)
    }

    fn neighbors(&self, py: Python<'_>, loc: &str) -> PyResult<Py<PyTuple>> {
        let nbrs = self.inner.neighbors(loc);
        Ok(PyTuple::new(py, nbrs)?.unbind())
    }

    fn next_hop(&self, from_loc: &str, to_loc: &str) -> Option<&str> {
        self.inner.next_hop(from_loc, to_loc)
    }

    fn hop_duration(&self, from_loc: &str, next_loc: &str) -> PyResult<i64> {
        self.inner
            .hop_duration(from_loc, next_loc)
            .map_err(routing_err_to_py)
    }

    fn total_distance(&self, from_loc: &str, to_loc: &str) -> Option<i64> {
        self.inner.total_distance(from_loc, to_loc)
    }

    fn route(&self, py: Python<'_>, from_loc: &str, to_loc: &str) -> PyResult<Option<Py<PyTuple>>> {
        match self.inner.route(from_loc, to_loc) {
            Some(hops) => Ok(Some(PyTuple::new(py, hops)?.unbind())),
            None => Ok(None),
        }
    }
}

#[pyfunction]
pub(crate) fn walking_movement_plugin_info(py: Python<'_>) -> PyResult<Py<PyDict>> {
    let info = PyDict::new(py);
    info.set_item("plugin_id", PLUGIN_ID)?;
    info.set_item("destination_key", DESTINATION_KEY)?;
    info.set_item("walk_action_id", WALK_ACTION_ID)?;
    info.set_item("check_passability_hook", CHECK_PASSABILITY_HOOK)?;
    info.set_item("should_hand_to_decider_hook", SHOULD_HAND_TO_DECIDER_HOOK)?;
    info.set_item("default_hop_duration", DEFAULT_HOP_DURATION)?;
    info.set_item("backend", "rust")?;
    Ok(info.unbind())
}

fn require_non_empty_str(py: Python<'_>, obj: &Bound<'_, PyAny>, role: &str) -> PyResult<Arc<str>> {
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

fn require_positive_int(obj: &Bound<'_, PyAny>, role: &str) -> PyResult<i64> {
    if !obj.is_exact_instance_of::<PyInt>() {
        return Err(PyTypeError::new_err(format!(
            "{role} must be an exact int, got {}",
            obj.get_type().name()?
        )));
    }
    let val: i64 = obj.extract()?;
    if val <= 0 {
        return Err(PyValueError::new_err(format!(
            "{role} must be a positive integer, got {val}"
        )));
    }
    Ok(val)
}

fn destination_from_char(py: Python<'_>, ch: &Bound<'_, PyAny>) -> PyResult<Option<Arc<str>>> {
    let data = ch.getattr(intern!(py, "data"))?;
    if let Ok(pm) = data.downcast::<PyPersistentMap>() {
        return Ok(match pm.borrow().inner.get(DESTINATION_KEY) {
            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
            _ => None,
        });
    }
    let raw = data.call_method1(intern!(py, "get"), (DESTINATION_KEY,))?;
    if raw.is_instance_of::<PyString>() {
        let s = extract_str_key(py, &raw)?;
        if !s.is_empty() {
            return Ok(Some(s));
        }
    }
    Ok(None)
}

fn destination_of_py(py: Python<'_>, game: &Bound<'_, PyAny>, who: &str) -> PyResult<Option<Arc<str>>> {
    if let Ok(rs) = game.downcast::<PyRustGameState>() {
        return Ok(rs.get().inner.characters.get(who).and_then(|ch| {
            match ch.data.get(DESTINATION_KEY) {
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
    destination_from_char(py, &ch)
}

fn parse_walk_target_py(
    py: Python<'_>,
    act: &Bound<'_, PyAny>,
) -> PyResult<(Option<Arc<str>>, Option<Arc<str>>)> {
    if let Ok(ra) = act.downcast::<PyRustAction>() {
        if ra.get().raw_action_data.is_none() {
            return Ok(match &ra.get().inner.action_data {
                Value::Map(inner) => {
                    let to_loc = match inner.get("to") {
                        Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                        _ => None,
                    };
                    let dest = match inner.get("destination") {
                        Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                        _ => None,
                    };
                    (to_loc, dest)
                }
                _ => (None, None),
            });
        }
    }
    let data = act.getattr(intern!(py, "action_data"))?;
    if let Ok(pm) = data.downcast::<PyPersistentMap>() {
        let inner = &pm.borrow().inner;
        let to_loc = match inner.get("to") {
            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
            _ => None,
        };
        let dest = match inner.get("destination") {
            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
            _ => None,
        };
        return Ok((to_loc, dest));
    }
    if data.is_none() {
        return Ok((None, None));
    }
    if let Ok(dict) = data.downcast::<PyDict>() {
        let to_loc = match dict.get_item("to")? {
            Some(v) if v.is_instance_of::<PyString>() => {
                let s = extract_str_key(py, &v)?;
                if s.is_empty() { None } else { Some(s) }
            }
            _ => None,
        };
        let dest = match dict.get_item("destination")? {
            Some(v) if v.is_instance_of::<PyString>() => {
                let s = extract_str_key(py, &v)?;
                if s.is_empty() { None } else { Some(s) }
            }
            _ => None,
        };
        return Ok((to_loc, dest));
    }
    if let Ok(get_fn) = data.getattr(intern!(py, "get")) {
        let to_raw = get_fn.call1(("to",))?;
        let dest_raw = get_fn.call1(("destination",))?;
        let to_loc = if to_raw.is_instance_of::<PyString>() {
            let s = extract_str_key(py, &to_raw)?;
            if s.is_empty() { None } else { Some(s) }
        } else {
            None
        };
        let dest = if dest_raw.is_instance_of::<PyString>() {
            let s = extract_str_key(py, &dest_raw)?;
            if s.is_empty() { None } else { Some(s) }
        } else {
            None
        };
        return Ok((to_loc, dest));
    }
    Ok((None, None))
}

fn snapshot_routing_table() -> Option<Option<Arc<RoutingTable>>> {
    ACTIVE_ROUTING.with(|cell| match &*cell.borrow() {
        ActiveRoutingState::Unset => Some(None),
        ActiveRoutingState::Native(t) => Some(Some(Arc::clone(t))),
        ActiveRoutingState::PythonFallback => None,
    })
}

fn check_passability_native<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    state: &Bound<'py, PyAny>,
    who: &str,
    from_loc: &str,
    to_loc: &str,
) -> PyResult<(bool, Option<Bound<'py, PyAny>>)> {
    if !engine.has_active_hooks(py, CHECK_PASSABILITY_HOOK) {
        return Ok((true, None));
    }
    let call_args = PyTuple::new(
        py,
        [
            state.clone().unbind(),
            who.into_pyobject(py)?.into_any().unbind(),
            from_loc.into_pyobject(py)?.into_any().unbind(),
            to_loc.into_pyobject(py)?.into_any().unbind(),
        ],
    )?;
    let res = engine.send_internal(py, CHECK_PASSABILITY_HOOK, &call_args)?;
    let tup = res.downcast::<PyTuple>()?;
    let passable = tup.get_item(0)?.is_truthy()?;
    let sub = tup.get_item(1)?;
    if sub.is_none() {
        Ok((passable, None))
    } else {
        Ok((passable, Some(sub)))
    }
}

fn clear_dest_effect(who: Arc<str>, reason: Option<&'static str>) -> Effect {
    Effect::Change(ChangePayload {
        who: Some(who),
        key: Arc::from(DESTINATION_KEY),
        op: Arc::from("clear"),
        operand: Value::Null,
        reason: match reason {
            Some(r) => Value::Str(Arc::from(r)),
            None => Value::Null,
        },
    })
}

fn effects_is_empty(effects: &Bound<'_, PyAny>) -> PyResult<bool> {
    if let Ok(batch) = effects.downcast::<PyNativeEffectBatch>() {
        return Ok(batch.get().is_empty());
    }
    if let Ok(tup) = effects.downcast::<PyTuple>() {
        return Ok(tup.is_empty());
    }
    Ok(effects.len()? == 0)
}

fn effects_contains_dest_change(
    py: Python<'_>,
    engine: &PyKernelEngine,
    effects: &Bound<'_, PyAny>,
    who: &str,
) -> PyResult<bool> {
    let change_cls = &engine.bindings().effect_classes().change_cls;
    if let Ok(batch) = effects.downcast::<PyNativeEffectBatch>() {
        let b = batch.get();
        for eff in b.effects() {
            if let Effect::Change(ChangePayload {
                who: Some(w), key, ..
            }) = eff
            {
                if w.as_ref() == who && key.as_ref() == DESTINATION_KEY {
                    return Ok(true);
                }
            }
        }
        for obj in b.py_effects() {
            let bound = obj.bind(py);
            if bound.is_instance(change_cls.bind(py))? {
                let k = bound.getattr(intern!(py, "key"))?;
                if let Ok(ks) = k.extract::<&str>() {
                    if ks == DESTINATION_KEY {
                        let w = bound.getattr(intern!(py, "who"))?;
                        if let Ok(ws) = w.extract::<&str>() {
                            if ws == who {
                                return Ok(true);
                            }
                        }
                    }
                }
            }
        }
        return Ok(false);
    }
    if let Ok(tup) = effects.downcast::<PyTuple>() {
        for item in tup.iter() {
            if item.is_instance(change_cls.bind(py))? {
                let k = item.getattr(intern!(py, "key"))?;
                if let Ok(ks) = k.extract::<&str>() {
                    if ks == DESTINATION_KEY {
                        let w = item.getattr(intern!(py, "who"))?;
                        if let Ok(ws) = w.extract::<&str>() {
                            if ws == who {
                                return Ok(true);
                            }
                        }
                    }
                }
            }
        }
        return Ok(false);
    }
    for item in effects.try_iter()? {
        let item = item?;
        if item.is_instance(change_cls.bind(py))? {
            let k = item.getattr(intern!(py, "key"))?;
            if let Ok(ks) = k.extract::<&str>() {
                if ks == DESTINATION_KEY {
                    let w = item.getattr(intern!(py, "who"))?;
                    if let Ok(ws) = w.extract::<&str>() {
                        if ws == who {
                            return Ok(true);
                        }
                    }
                }
            }
        }
    }
    Ok(false)
}

fn new_idle_hop_action<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    who: &str,
    clock: i64,
) -> PyResult<Bound<'py, PyAny>> {
    let bindings = engine.bindings();
    bindings.new_action(
        py,
        who.into_pyobject(py)?.into_any(),
        bindings.idle_name().into_pyobject(py)?.into_any(),
        py.None().into_bound(py),
        clock,
        DEFAULT_HOP_DURATION,
        bindings.status_in_progress(py).clone(),
        py.None().into_bound(py),
        false,
    )
}

fn native_prepare_started_action<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    if args.len() != 1 {
        return Ok(None);
    }
    let Some(table_opt) = snapshot_routing_table() else {
        return Ok(None);
    };
    let act = args.get_item(0)?;
    let (aid_arc, who_arc) = if let Ok(ra) = act.downcast::<PyRustAction>() {
        let a = &ra.get().inner;
        (a.action_id.clone(), a.who.clone())
    } else {
        let aid_obj = act.getattr(intern!(py, "action_id"))?;
        let aid_s: &str = aid_obj.extract()?;
        let who_obj = act.getattr(intern!(py, "who"))?;
        (Arc::from(aid_s), extract_str_key(py, &who_obj)?)
    };

    if aid_arc.as_ref() != WALK_ACTION_ID {
        PENDING_STARTS.with(|s| {
            s.borrow_mut().push(PendingStart {
                who: who_arc,
                action_id: aid_arc,
                force_clear: false,
                clear_reason: Some("non_walk_action"),
                verified_hop: None,
            })
        });
        return Ok(Some(args.clone().into_any().unbind()));
    }

    let state = engine.read_boundary(py)?;
    let (char_present, from_loc, rust_clock) = if let Ok(rs) = state.downcast::<PyRustGameState>() {
        let g = &rs.get().inner;
        match g.characters.get(who_arc.as_ref()) {
            None => (false, None, Some(g.clock)),
            Some(ch) => {
                let loc = match ch.data.get(LOC_KEY) {
                    Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                    _ => None,
                };
                (true, loc, Some(g.clock))
            }
        }
    } else {
        let chars = state.getattr(intern!(py, "characters"))?;
        let ch = chars.call_method1(intern!(py, "get"), (who_arc.as_ref(),))?;
        if ch.is_none() {
            (false, None, None)
        } else {
            (true, extract_norm_location_from_char(&ch)?, None)
        }
    };
    if !char_present {
        PENDING_STARTS.with(|s| {
            s.borrow_mut().push(PendingStart {
                who: who_arc,
                action_id: Arc::from(WALK_ACTION_ID),
                force_clear: false,
                clear_reason: None,
                verified_hop: None,
            })
        });
        return Ok(Some(args.clone().into_any().unbind()));
    }

    let mut current_act = act;
    let mut seen_targets: Option<HashSet<Arc<str>>> = None;
    let mut first_target: Option<Arc<str>> = None;
    let mut is_detour = false;

    for _ in 0..=MAX_PASSABILITY_DETOURS {
        let (to_loc_opt, action_dest) = parse_walk_target_py(py, &current_act)?;
        let already_seen = match (&to_loc_opt, &first_target, &seen_targets) {
            (Some(tl), Some(ft), None) => ft.as_ref() == tl.as_ref(),
            (Some(tl), _, Some(set)) => set.contains(tl),
            _ => false,
        };
        let valid_edge = match (&from_loc, &to_loc_opt, &table_opt) {
            (Some(fl), Some(tl), Some(tbl)) => {
                tbl.has_edge(fl.as_ref(), tl.as_ref()) && !already_seen
            }
            _ => false,
        };
        if !valid_edge {
            let clock: i64 = match rust_clock {
                Some(c) => c,
                None => state.getattr(intern!(py, "clock"))?.extract()?,
            };
            let idle_act = new_idle_hop_action(py, engine, who_arc.as_ref(), clock)?;
            PENDING_STARTS.with(|s| {
                s.borrow_mut().push(PendingStart {
                    who: who_arc,
                    action_id: Arc::from(engine.bindings().idle_name()),
                    force_clear: true,
                    clear_reason: Some(if is_detour { "blocked" } else { "unreachable" }),
                    verified_hop: None,
                })
            });
            let out = PyTuple::new(py, [idle_act.unbind()])?;
            return Ok(Some(out.into_any().unbind()));
        }

        let fl = from_loc.as_ref().expect("checked");
        let tl = to_loc_opt.expect("checked");

        let (passable, sub_opt) = check_passability_native(
            py,
            engine,
            &state,
            who_arc.as_ref(),
            fl.as_ref(),
            tl.as_ref(),
        )?;
        if passable {
            PENDING_STARTS.with(|s| {
                s.borrow_mut().push(PendingStart {
                    who: who_arc,
                    action_id: Arc::from(WALK_ACTION_ID),
                    force_clear: false,
                    clear_reason: None,
                    verified_hop: Some((fl.clone(), tl, action_dest)),
                })
            });
            if !is_detour {
                return Ok(Some(args.clone().into_any().unbind()));
            }
            let out = PyTuple::new(py, [current_act.unbind()])?;
            return Ok(Some(out.into_any().unbind()));
        }

        if let Some(ref mut set) = seen_targets {
            set.insert(tl);
        } else if let Some(ft) = first_target.take() {
            let mut set = HashSet::with_capacity(4);
            set.insert(ft);
            set.insert(tl);
            seen_targets = Some(set);
        } else {
            first_target = Some(tl);
        }

        let Some(sub_action) = sub_opt else {
            let clock: i64 = match rust_clock {
                Some(c) => c,
                None => state.getattr(intern!(py, "clock"))?.extract()?,
            };
            let idle_act = new_idle_hop_action(py, engine, who_arc.as_ref(), clock)?;
            PENDING_STARTS.with(|s| {
                s.borrow_mut().push(PendingStart {
                    who: who_arc,
                    action_id: Arc::from(engine.bindings().idle_name()),
                    force_clear: true,
                    clear_reason: Some("blocked"),
                    verified_hop: None,
                })
            });
            let out = PyTuple::new(py, [idle_act.unbind()])?;
            return Ok(Some(out.into_any().unbind()));
        };

        if !sub_action.is_instance(engine.bindings().action_cls(py))? {
            return Err(PyTypeError::new_err(format!(
                "CheckPassability substitute must be Action or None, got {}",
                sub_action.get_type().name()?
            )));
        }
        let sub_who_obj = sub_action.getattr(intern!(py, "who"))?;
        let sub_who: &str = sub_who_obj.extract()?;
        if sub_who != who_arc.as_ref() {
            return Err(PyValueError::new_err(format!(
                "CheckPassability substitute targets {sub_who:?}, expected {:?}",
                who_arc.as_ref()
            )));
        }
        let sub_aid_obj = sub_action.getattr(intern!(py, "action_id"))?;
        let sub_aid: &str = sub_aid_obj.extract()?;
        if sub_aid != WALK_ACTION_ID {
            PENDING_STARTS.with(|s| {
                s.borrow_mut().push(PendingStart {
                    who: who_arc,
                    action_id: Arc::from(sub_aid),
                    force_clear: true,
                    clear_reason: Some("blocked"),
                    verified_hop: None,
                })
            });
            let out = PyTuple::new(py, [sub_action.unbind()])?;
            return Ok(Some(out.into_any().unbind()));
        }
        current_act = sub_action;
        is_detour = true;
    }

    let clock: i64 = match rust_clock {
        Some(c) => c,
        None => state.getattr(intern!(py, "clock"))?.extract()?,
    };
    let idle_act = new_idle_hop_action(py, engine, who_arc.as_ref(), clock)?;
    PENDING_STARTS.with(|s| {
        s.borrow_mut().push(PendingStart {
            who: who_arc,
            action_id: Arc::from(engine.bindings().idle_name()),
            force_clear: true,
            clear_reason: Some("blocked"),
            verified_hop: None,
        })
    });
    let out = PyTuple::new(py, [idle_act.unbind()])?;
    Ok(Some(out.into_any().unbind()))
}

fn native_finalize_started_action<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    effects: &Bound<'py, PyAny>,
) -> PyResult<Option<PyObject>> {
    if snapshot_routing_table().is_none() {
        return Ok(None);
    }
    let pending_opt = PENDING_STARTS.with(|s| s.borrow_mut().pop());
    let Some(pending) = pending_opt else {
        return Ok(Some(effects.clone().unbind()));
    };
    if !pending.force_clear && pending.action_id.as_ref() == WALK_ACTION_ID {
        return Ok(Some(effects.clone().unbind()));
    }
    let state = engine.read_boundary(py)?;
    if destination_of_py(py, &state, pending.who.as_ref())?.is_none() {
        return Ok(Some(effects.clone().unbind()));
    }
    if effects_contains_dest_change(py, engine, effects, pending.who.as_ref())? {
        return Ok(Some(effects.clone().unbind()));
    }
    let bindings = engine.bindings();
    PyNativeEffectBatch::append_native(
        py,
        effects,
        vec![clear_dest_effect(pending.who, pending.clear_reason)],
        bindings.effect_classes(),
        bindings.notice_cls(py),
    )
    .map(Some)
}

fn native_clear_destination_on_arrival<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &mut NativeMaintainerArgs<'_, 'py>,
) -> PyResult<Option<PyObject>> {
    let Some(touched) = args.char_map.get(LOC_KEY) else {
        return Ok(Some(args.after.clone().unbind()));
    };
    if touched.is_empty() {
        return Ok(Some(args.after.clone().unbind()));
    }
    if let Ok(rs) = args.after.downcast::<PyRustGameState>() {
        let core_after = &rs.get().inner;
        let mut arrived: Vec<(Arc<str>, Arc<CoreCharacter>)> = Vec::new();
        for who in touched {
            let Some(ch) = core_after.characters.get(who.as_ref()) else {
                continue;
            };
            let dest = match ch.data.get(DESTINATION_KEY) {
                Some(Value::Str(s)) if !s.is_empty() => s.as_ref(),
                _ => continue,
            };
            let loc = match ch.data.get(LOC_KEY) {
                Some(Value::Str(s)) if !s.is_empty() => s.as_ref(),
                _ => continue,
            };
            if loc == dest {
                arrived.push((who.clone(), ch.clone()));
            }
        }
        if arrived.is_empty() {
            return Ok(Some(args.after.clone().unbind()));
        }
        let new_chars = if arrived.len() == 1 {
            let (who, ch) = arrived.into_iter().next().expect("checked");
            let next_pm = ch.data.insert(DESTINATION_KEY, Value::Null);
            let new_ch = Arc::new(CoreCharacter::new(ch.action.clone(), next_pm));
            if args.track_writes {
                args.changed_slots
                    .push(Slot::Char(who.clone(), Arc::from(DESTINATION_KEY)));
            }
            core_after.characters.insert(who, new_ch)
        } else {
            let mut cm = core_after.characters.mutate();
            for (who, ch) in arrived {
                let next_pm = ch.data.insert(DESTINATION_KEY, Value::Null);
                cm.set(
                    who.clone(),
                    Arc::new(CoreCharacter::new(ch.action.clone(), next_pm)),
                );
                if args.track_writes {
                    args.changed_slots
                        .push(Slot::Char(who, Arc::from(DESTINATION_KEY)));
                }
            }
            cm.finish()
        };
        let next_core = CoreGameState::new(
            core_after.clock,
            new_chars,
            core_after.data.clone(),
            core_after.index.clone(),
        );
        return Ok(Some(
            Py::new(py, PyRustGameState::from_inner(next_core))?.into_any(),
        ));
    }

    let chars = args.after.getattr(intern!(py, "characters"))?;
    let mut arrived: Vec<(Arc<str>, Bound<'py, PyAny>, PersistentMap)> = Vec::new();
    for who in touched {
        let ch = chars.call_method1(intern!(py, "get"), (who.as_ref(),))?;
        if ch.is_none() {
            continue;
        }
        let ch_data = ch.getattr(intern!(py, "data"))?;
        let Ok(pm) = ch_data.downcast::<PyPersistentMap>() else {
            return Ok(None);
        };
        let inner = &pm.borrow().inner;
        let dest = match inner.get(DESTINATION_KEY) {
            Some(Value::Str(s)) if !s.is_empty() => s.clone(),
            _ => continue,
        };
        let loc = match inner.get(LOC_KEY) {
            Some(Value::Str(s)) if !s.is_empty() => s.as_ref(),
            _ => continue,
        };
        if loc == dest.as_ref() {
            arrived.push((who.clone(), ch, inner.clone()));
        }
    }
    if arrived.is_empty() {
        return Ok(Some(args.after.clone().unbind()));
    }
    let bindings = engine.bindings();
    let new_chars = if arrived.len() == 1 {
        let (who, ch, pm) = arrived.into_iter().next().expect("checked");
        let next_pm = pm.insert(DESTINATION_KEY, Value::Null);
        let py_data = wrap_persistent_map(py, next_pm)?.into_bound(py);
        let new_ch = bindings.new_character(py, ch.getattr(intern!(py, "action"))?, py_data)?;
        if args.track_writes {
            args.changed_slots
                .push(Slot::Char(who.clone(), Arc::from(DESTINATION_KEY)));
        }
        chars.call_method1(intern!(py, "set"), (who.as_ref(), new_ch))?
    } else {
        let chars_mut = chars.call_method0(intern!(py, "mutate"))?;
        for (who, ch, pm) in arrived {
            let next_pm = pm.insert(DESTINATION_KEY, Value::Null);
            let py_data = wrap_persistent_map(py, next_pm)?.into_bound(py);
            let new_ch =
                bindings.new_character(py, ch.getattr(intern!(py, "action"))?, py_data)?;
            chars_mut.set_item(who.as_ref(), new_ch)?;
            if args.track_writes {
                args.changed_slots
                    .push(Slot::Char(who, Arc::from(DESTINATION_KEY)));
            }
        }
        chars_mut.call_method0(intern!(py, "finish"))?
    };
    let next_state = bindings.new_game_state(
        py,
        args.after.getattr(intern!(py, "clock"))?,
        new_chars,
        args.after.getattr(intern!(py, "data"))?,
        args.after.getattr(intern!(py, "index"))?.unbind(),
    )?;
    Ok(Some(next_state.unbind()))
}

fn native_clear_pending_on_failure<'py>(
    py: Python<'py>,
    _engine: &PyKernelEngine,
    _args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    walking_movement_clear_pending();
    if snapshot_routing_table().is_none() {
        return Ok(None);
    }
    Ok(Some(PyTuple::empty(py).into_any().unbind()))
}

fn native_clear_pending_on_reset<'py>(
    _py: Python<'py>,
    _engine: &PyKernelEngine,
    game: &Bound<'py, PyAny>,
) -> PyResult<Option<PyObject>> {
    walking_movement_clear_pending();
    if snapshot_routing_table().is_none() {
        return Ok(None);
    }
    Ok(Some(game.clone().unbind()))
}

fn native_body_walk<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    if args.len() != 1 {
        return Ok(None);
    }
    let act = args.get_item(0)?;
    let (who_arc, to_loc_opt, action_dest) =
        if let Some(ra) = act.downcast::<PyRustAction>().ok().filter(|r| r.get().raw_action_data.is_none())
        {
        let a = &ra.get().inner;
        if a.action_id.as_ref() != WALK_ACTION_ID {
            return Err(PyRuntimeError::new_err(format!(
                "{WALK_ACTION_ID} got an action of {}",
                a.action_id
            )));
        }
        let (to_loc, dest) = match &a.action_data {
            Value::Map(inner) => {
                let to_loc = match inner.get("to") {
                    Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                    _ => None,
                };
                let dest = match inner.get("destination") {
                    Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
                    _ => None,
                };
                (to_loc, dest)
            }
            _ => (None, None),
        };
        (a.who.clone(), to_loc, dest)
    } else {
        let aid_obj = act.getattr(intern!(py, "action_id"))?;
        let aid_s: &str = aid_obj.extract()?;
        if aid_s != WALK_ACTION_ID {
            return Err(PyRuntimeError::new_err(format!(
                "{WALK_ACTION_ID} got an action of {aid_s}"
            )));
        }
        let who_arc = extract_str_key(py, &act.getattr(intern!(py, "who"))?)?;
        let (to_loc_opt, action_dest) = parse_walk_target_py(py, &act)?;
        (who_arc, to_loc_opt, action_dest)
    };
    let state = engine.read_boundary(py)?;

    let verified_opt = PENDING_STARTS.with(|s| {
        let guard = s.borrow();
        guard
            .last()
            .filter(|p| p.who.as_ref() == who_arc.as_ref())
            .and_then(|p| p.verified_hop.clone())
    });

    let (from_loc, to_loc) = match verified_opt {
        Some((v_from, v_to, v_dest))
            if Some(v_to.as_ref()) == to_loc_opt.as_deref() && v_dest == action_dest =>
        {
            (v_from, v_to)
        }
        _ => {
            let Some(table_opt) = snapshot_routing_table() else {
                return Ok(None);
            };
            let from_loc_opt = location_of_py(&state, who_arc.as_ref())?;
            let valid = match (&from_loc_opt, &to_loc_opt, &table_opt) {
                (Some(fl), Some(tl), Some(tbl)) => tbl.has_edge(fl.as_ref(), tl.as_ref()),
                _ => false,
            };
            if !valid {
                if destination_of_py(py, &state, who_arc.as_ref())?.is_some() {
                    let batch = PyNativeEffectBatch::new(
                        vec![clear_dest_effect(who_arc, Some("unreachable"))],
                        Vec::new(),
                        false,
                        engine.bindings().effect_classes(),
                    );
                    return Ok(Some(Py::new(py, batch)?.into_any()));
                }
                return Ok(Some(PyTuple::empty(py).into_any().unbind()));
            }
            let fl = from_loc_opt.expect("checked");
            let tl = to_loc_opt.expect("checked");
            let (passable, _) = check_passability_native(
                py,
                engine,
                &state,
                who_arc.as_ref(),
                fl.as_ref(),
                tl.as_ref(),
            )?;
            if !passable {
                if destination_of_py(py, &state, who_arc.as_ref())?.is_some() {
                    let batch = PyNativeEffectBatch::new(
                        vec![clear_dest_effect(who_arc, Some("blocked"))],
                        Vec::new(),
                        false,
                        engine.bindings().effect_classes(),
                    );
                    return Ok(Some(Py::new(py, batch)?.into_any()));
                }
                return Ok(Some(PyTuple::empty(py).into_any().unbind()));
            }
            (fl, tl)
        }
    };

    let relocate_effects =
        if !engine.has_active_hooks(py, RELOCATE_HOOK)
            && engine.is_native_body_unmodified(py, RELOCATE_HOOK)?
        {
            engine.record_direct_native_body_send(py);
            let effs = relocate_native_fast(py, engine, &state, &who_arc, &to_loc)?;
            if let Ok(nb) = effs.downcast::<PyNativeEffectBatch>() {
                record_native_batch_for_resolve(nb.get());
            }
            effs
        } else {
            let reloc_args = PyTuple::new(
                py,
                [
                    state.clone().unbind(),
                    who_arc.as_ref().into_pyobject(py)?.into_any().unbind(),
                    to_loc.as_ref().into_pyobject(py)?.into_any().unbind(),
                ],
            )?;
            engine.send_internal(py, RELOCATE_HOOK, &reloc_args)?
        };
    let reloc_empty = effects_is_empty(&relocate_effects)?;
    if reloc_empty {
        let current_dest = destination_of_py(py, &state, who_arc.as_ref())?;
        if from_loc != to_loc {
            if current_dest.is_some() {
                let batch = PyNativeEffectBatch::new(
                    vec![clear_dest_effect(who_arc, Some("relocate_vetoed"))],
                    Vec::new(),
                    false,
                    engine.bindings().effect_classes(),
                );
                return Ok(Some(Py::new(py, batch)?.into_any()));
            }
            return Ok(Some(PyTuple::empty(py).into_any().unbind()));
        }
        if let Some(cd) = current_dest {
            if to_loc == cd {
                let batch = PyNativeEffectBatch::new(
                    vec![clear_dest_effect(who_arc, Some("arrived"))],
                    Vec::new(),
                    false,
                    engine.bindings().effect_classes(),
                );
                return Ok(Some(Py::new(py, batch)?.into_any()));
            }
        }
    }
    Ok(Some(relocate_effects.unbind()))
}

fn native_body_apply_destination<'py>(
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
            "{DESTINATION_KEY} requires a character key"
        )));
    }
    let who = require_non_empty_str(py, &who_obj, "who")?;
    let (cur_raw, cur_loc) = if let Ok(rs) = game.downcast::<PyRustGameState>() {
        let Some(ch) = rs.get().inner.characters.get(who.as_ref()) else {
            return Ok(Some(game.unbind()));
        };
        let raw = ch.data.get(DESTINATION_KEY).cloned();
        let loc = match ch.data.get(LOC_KEY) {
            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
            _ => None,
        };
        (raw, loc)
    } else {
        let chars = game.getattr(intern!(py, "characters"))?;
        let ch = chars.call_method1(intern!(py, "get"), (who.as_ref(),))?;
        if ch.is_none() {
            return Ok(Some(game.unbind()));
        }
        let ch_data = ch.getattr(intern!(py, "data"))?;
        let Ok(pm) = ch_data.downcast::<PyPersistentMap>() else {
            return Ok(None);
        };
        let raw = pm.borrow().inner.get(DESTINATION_KEY).cloned();
        let loc = match pm.borrow().inner.get(LOC_KEY) {
            Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
            _ => None,
        };
        (raw, loc)
    };
    let cur_dest = match &cur_raw {
        Some(Value::Str(s)) if !s.is_empty() => Some(s.clone()),
        _ => None,
    };
    let raw_is_none = matches!(cur_raw, None | Some(Value::Null));

    let op_obj = change.getattr(intern!(py, "op"))?;
    let op_s: &str = op_obj.extract()?;
    if op_s == "clear" {
        if raw_is_none {
            return Ok(Some(game.unbind()));
        }
        return Ok(Some(
            engine
                .with_value_tracked(py, &game, Some(who.as_ref()), DESTINATION_KEY, Value::Null)?
                .unbind(),
        ));
    }
    if op_s != "set" {
        return Err(PyValueError::new_err(format!(
            "unsupported walking_movement destination op {op_s:?}"
        )));
    }
    let operand = change.getattr(intern!(py, "operand"))?;
    if operand.is_none() {
        if raw_is_none {
            return Ok(Some(game.unbind()));
        }
        return Ok(Some(
            engine
                .with_value_tracked(py, &game, Some(who.as_ref()), DESTINATION_KEY, Value::Null)?
                .unbind(),
        ));
    }
    let target = require_non_empty_str(py, &operand, "dest")?;
    if cur_loc.as_deref() == Some(target.as_ref()) {
        if raw_is_none {
            return Ok(Some(game.unbind()));
        }
        return Ok(Some(
            engine
                .with_value_tracked(py, &game, Some(who.as_ref()), DESTINATION_KEY, Value::Null)?
                .unbind(),
        ));
    }
    if cur_dest.as_deref() == Some(target.as_ref()) {
        return Ok(Some(game.unbind()));
    }
    Ok(Some(
        engine
            .with_value_tracked(
                py,
                &game,
                Some(who.as_ref()),
                DESTINATION_KEY,
                Value::Str(target),
            )?
            .unbind(),
    ))
}

/// Fast Rust implementation of `walking_movement.continuation_action` when no
/// hooks are active on `ShouldHandToDecider` or `CheckPassability` and the
/// active routing table is native. Returns `fallback_sentinel` when Python
/// fallback is required.
#[pyfunction]
pub(crate) fn walking_movement_continuation_action_fast(
    py: Python<'_>,
    engine: &PyKernelEngine,
    game: &Bound<'_, PyAny>,
    who_obj: &Bound<'_, PyAny>,
    fallback_sentinel: &Bound<'_, PyAny>,
) -> PyResult<PyObject> {
    if !who_obj.is_instance_of::<PyString>() {
        return Ok(py.None());
    }
    let who_s: &str = who_obj.extract()?;
    if who_s.is_empty() {
        return Ok(py.None());
    }
    let (dest, current_loc, clock) = if let Ok(rs) = game.downcast::<PyRustGameState>() {
        let core_g = &rs.get().inner;
        let Some(ch) = core_g.characters.get(who_s) else {
            return Ok(py.None());
        };
        let dest = match ch.data.get(DESTINATION_KEY) {
            Some(Value::Str(s)) if !s.is_empty() => s.clone(),
            _ => return Ok(py.None()),
        };
        let loc = match ch.data.get(LOC_KEY) {
            Some(Value::Str(s)) if !s.is_empty() => s.clone(),
            _ => return Ok(py.None()),
        };
        (dest, loc, core_g.clock)
    } else {
        let index_obj = game.getattr(intern!(py, "index"))?;
        if !index_obj.is_instance_of::<PyPersistentMap>() {
            return Ok(fallback_sentinel.clone().unbind());
        }
        let chars = game.getattr(intern!(py, "characters"))?;
        let ch = chars.call_method1(intern!(py, "get"), (who_s,))?;
        if ch.is_none() {
            return Ok(py.None());
        }
        let ch_data = ch.getattr(intern!(py, "data"))?;
        let Ok(pm) = ch_data.downcast::<PyPersistentMap>() else {
            return Ok(fallback_sentinel.clone().unbind());
        };
        let (dest, current_loc) = {
            let inner = &pm.borrow().inner;
            let dest = match inner.get(DESTINATION_KEY) {
                Some(Value::Str(s)) if !s.is_empty() => s.clone(),
                _ => return Ok(py.None()),
            };
            let loc = match inner.get(LOC_KEY) {
                Some(Value::Str(s)) if !s.is_empty() => s.clone(),
                _ => return Ok(py.None()),
            };
            (dest, loc)
        };
        let clock: i64 = game.getattr(intern!(py, "clock"))?.extract()?;
        (dest, current_loc, clock)
    };
    if current_loc == dest {
        return Ok(py.None());
    }
    if engine.has_any_active_hooks(py, &[SHOULD_HAND_TO_DECIDER_HOOK, CHECK_PASSABILITY_HOOK]) {
        return Ok(fallback_sentinel.clone().unbind());
    }
    let Some(table_opt) = snapshot_routing_table() else {
        return Ok(fallback_sentinel.clone().unbind());
    };
    let Some(table) = table_opt else {
        return Ok(py.None());
    };
    let Some(nxt) = table.next_hop(current_loc.as_ref(), dest.as_ref()) else {
        return Ok(py.None());
    };
    let duration = table
        .hop_duration(current_loc.as_ref(), nxt)
        .map_err(routing_err_to_py)?;
    let payload = PersistentMap::from_entries([
        ("destination", Value::Str(dest)),
        ("to", Value::Str(Arc::from(nxt))),
    ]);
    if game.is_instance_of::<PyRustGameState>() {
        let core_act = CoreAction {
            who: Arc::from(who_s),
            action_id: Arc::from(WALK_ACTION_ID),
            action_data: Value::Map(payload),
            start: clock,
            duration,
            status: CoreActionStatus::InProgress,
            interrupted_at: None,
            end_settled: false,
        };
        return Ok(Py::new(py, PyRustAction::from_inner(core_act))?.into_any());
    }
    let py_payload = wrap_persistent_map(py, payload)?.into_bound(py);
    let bindings = engine.bindings();
    let act = bindings.new_action(
        py,
        who_s.into_pyobject(py)?.into_any(),
        WALK_ACTION_ID.into_pyobject(py)?.into_any(),
        py_payload,
        clock,
        duration,
        bindings.status_in_progress(py).clone(),
        py.None().into_bound(py),
        false,
    )?;
    Ok(act.unbind())
}

#[pyfunction]
#[pyo3(signature = (engine, game, who_obj, to_loc_obj, destination=None, duration=None, fallback_sentinel=None))]
pub(crate) fn walking_movement_make_walk_action_fast(
    py: Python<'_>,
    engine: &PyKernelEngine,
    game: &Bound<'_, PyAny>,
    who_obj: &Bound<'_, PyAny>,
    to_loc_obj: &Bound<'_, PyAny>,
    destination: Option<&Bound<'_, PyAny>>,
    duration: Option<&Bound<'_, PyAny>>,
    fallback_sentinel: Option<&Bound<'_, PyAny>>,
) -> PyResult<PyObject> {
    let who_key = require_non_empty_str(py, who_obj, "who")?;
    let to_key = require_non_empty_str(py, to_loc_obj, "to_loc")?;
    let dest_opt = match destination {
        Some(d) if !d.is_none() => Some(require_non_empty_str(py, d, "destination")?),
        _ => None,
    };
    let resolved_duration = match duration {
        Some(dur) if !dur.is_none() => require_positive_int(dur, "duration")?,
        _ => {
            let Some(table_opt) = snapshot_routing_table() else {
                return Ok(fallback_sentinel
                    .map(|s| s.clone().unbind())
                    .unwrap_or_else(|| py.None()));
            };
            if let Some(table) = table_opt {
                if let Some(from_loc) = location_of_py(game, who_key.as_ref())? {
                    if table.has_edge(from_loc.as_ref(), to_key.as_ref()) {
                        table
                            .hop_duration(from_loc.as_ref(), to_key.as_ref())
                            .map_err(routing_err_to_py)?
                    } else {
                        DEFAULT_HOP_DURATION
                    }
                } else {
                    DEFAULT_HOP_DURATION
                }
            } else {
                DEFAULT_HOP_DURATION
            }
        }
    };
    let clock: i64 = if let Ok(rs) = game.downcast::<PyRustGameState>() {
        rs.get().inner.clock
    } else {
        game.getattr(intern!(py, "clock"))?.extract()?
    };
    let payload = match dest_opt {
        Some(dest) => PersistentMap::from_entries([
            ("destination", Value::Str(dest)),
            ("to", Value::Str(to_key)),
        ]),
        None => PersistentMap::from_entries([("to", Value::Str(to_key))]),
    };
    if game.is_instance_of::<PyRustGameState>() {
        let core_act = CoreAction {
            who: who_key,
            action_id: Arc::from(WALK_ACTION_ID),
            action_data: Value::Map(payload),
            start: clock,
            duration: resolved_duration,
            status: CoreActionStatus::InProgress,
            interrupted_at: None,
            end_settled: false,
        };
        return Ok(Py::new(py, PyRustAction::from_inner(core_act))?.into_any());
    }
    let py_payload = wrap_persistent_map(py, payload)?.into_bound(py);
    let bindings = engine.bindings();
    let act = bindings.new_action(
        py,
        who_key.as_ref().into_pyobject(py)?.into_any(),
        WALK_ACTION_ID.into_pyobject(py)?.into_any(),
        py_payload,
        clock,
        resolved_duration,
        bindings.status_in_progress(py).clone(),
        py.None().into_bound(py),
        false,
    )?;
    Ok(act.unbind())
}

pub(crate) fn register_native_callbacks(registry: &mut NativeCallbackRegistry) {
    registry.register_input_hook(
        PREPARE_STARTED_ACTION_NATIVE_ID,
        Arc::new(native_prepare_started_action),
    );
    registry.register_output_hook(
        FINALIZE_STARTED_ACTION_NATIVE_ID,
        Arc::new(native_finalize_started_action),
    );
    registry.register_commit_maintainer(
        CLEAR_DEST_ON_ARRIVAL_NATIVE_ID,
        Arc::new(native_clear_destination_on_arrival),
    );
    registry.register_input_hook(
        CLEAR_PENDING_ON_FAILURE_NATIVE_ID,
        Arc::new(native_clear_pending_on_failure),
    );
    registry.register_output_hook(
        CLEAR_PENDING_ON_RESET_NATIVE_ID,
        Arc::new(native_clear_pending_on_reset),
    );
    registry.register_body(WALK_ACTION_NATIVE_ID, Arc::new(native_body_walk));
    registry.register_body(
        APPLY_DESTINATION_NATIVE_ID,
        Arc::new(native_body_apply_destination),
    );
}

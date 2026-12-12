use std::collections::HashMap;
use std::sync::Arc;

use erark_core::{
    ActionMeta, ActionSchedulerCore, CheckId, CompiledHookChain, EventConfig, EventTableCore,
    HookIndex, IntVal, LifecycleError, OrderMode, PluginLifecycleCore, Slot, SortKey, TriggerError,
    TriggerEventScope, TriggerTrackerCore,
};
use pyo3::exceptions::{PyRecursionError, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PySet, PyString, PyTuple};

use crate::state_bridge::slot_to_py;
use crate::{MAX_RECURSION_DEPTH, extract_str_key, py_int_to_intval};

pub(crate) fn trigger_err_to_py(err: TriggerError) -> PyErr {
    match err {
        TriggerError::IncompatibleSortKey { .. } | TriggerError::UnsupportedIntOrderKey(_) => {
            PyTypeError::new_err(err.to_string())
        }
        _ => PyValueError::new_err(err.to_string()),
    }
}

fn lifecycle_err_to_py(err: LifecycleError) -> PyErr {
    match err {
        LifecycleError::Reentrancy | LifecycleError::NotInTransition => {
            PyRuntimeError::new_err(err.to_string())
        }
        LifecycleError::DuplicateEvent { .. } => PyValueError::new_err(err.to_string()),
    }
}

fn extract_str_vec(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Vec<Arc<str>>> {
    let mut out = Vec::new();
    for item in obj.try_iter()? {
        let item = item?;
        out.push(extract_str_key(py, &item)?);
    }
    Ok(out)
}

fn py_to_slot(obj: &Bound<'_, PyAny>) -> PyResult<Slot> {
    let tup = obj
        .downcast::<PyTuple>()
        .map_err(|_| PyTypeError::new_err("slot must be a tuple of str"))?;
    let len = tup.len();
    if len == 0 {
        return Err(PyValueError::new_err("empty slot tuple"));
    }
    let tag_obj = tup.get_item(0)?;
    let tag: &str = tag_obj.extract()?;
    match (tag, len) {
        ("clock", 1) => Ok(Slot::Clock),
        ("roster", 1) => Ok(Slot::Roster),
        ("global_all", 1) => Ok(Slot::GlobalAll),
        ("index_all", 1) => Ok(Slot::IndexAll),
        ("untracked", 1) => Ok(Slot::Untracked),
        ("g", 2) => Ok(Slot::Global(Arc::from(
            tup.get_item(1)?.extract::<&str>()?,
        ))),
        ("gp", 2) => Ok(Slot::GlobalPresent(Arc::from(
            tup.get_item(1)?.extract::<&str>()?,
        ))),
        ("gs", 3) => Ok(Slot::GlobalSub(
            Arc::from(tup.get_item(1)?.extract::<&str>()?),
            Arc::from(tup.get_item(2)?.extract::<&str>()?),
        )),
        ("i", 2) => Ok(Slot::Index(Arc::from(tup.get_item(1)?.extract::<&str>()?))),
        ("ip", 2) => Ok(Slot::IndexPresent(Arc::from(
            tup.get_item(1)?.extract::<&str>()?,
        ))),
        ("is", 3) => Ok(Slot::IndexSub(
            Arc::from(tup.get_item(1)?.extract::<&str>()?),
            Arc::from(tup.get_item(2)?.extract::<&str>()?),
        )),
        ("cf", 4) => Ok(Slot::CharField(
            Arc::from(tup.get_item(1)?.extract::<&str>()?),
            Arc::from(tup.get_item(2)?.extract::<&str>()?),
            Arc::from(tup.get_item(3)?.extract::<&str>()?),
        )),
        ("gf", 3) => Ok(Slot::GlobalField(
            Arc::from(tup.get_item(1)?.extract::<&str>()?),
            Arc::from(tup.get_item(2)?.extract::<&str>()?),
        )),
        ("c", 3) => Ok(Slot::Char(
            Arc::from(tup.get_item(1)?.extract::<&str>()?),
            Arc::from(tup.get_item(2)?.extract::<&str>()?),
        )),
        ("ca", 2) => Ok(Slot::CharAll(Arc::from(
            tup.get_item(1)?.extract::<&str>()?,
        ))),
        ("a", 2) => Ok(Slot::CharAction(Arc::from(
            tup.get_item(1)?.extract::<&str>()?,
        ))),
        ("e", 2) => Ok(Slot::CharExists(Arc::from(
            tup.get_item(1)?.extract::<&str>()?,
        ))),
        _ => Err(PyValueError::new_err(format!(
            "unknown slot tag {tag:?} with arity {len}"
        ))),
    }
}

fn py_to_slots(obj: &Bound<'_, PyAny>) -> PyResult<Vec<Slot>> {
    let mut out = Vec::new();
    for item in obj.try_iter()? {
        let item = item?;
        out.push(py_to_slot(&item)?);
    }
    Ok(out)
}

fn py_to_exact_intval(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<IntVal> {
    if !obj.is_exact_instance_of::<PyInt>() {
        return Err(PyTypeError::new_err(format!(
            "event priority must be int, got {}",
            obj.get_type().name()?
        )));
    }
    py_int_to_intval(py, obj)
}

fn py_to_sort_key(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<SortKey> {
    py_to_sort_key_depth(py, obj, 0)
}

fn py_to_sort_key_depth(
    py: Python<'_>,
    obj: &Bound<'_, PyAny>,
    depth: usize,
) -> PyResult<SortKey> {
    if depth >= MAX_RECURSION_DEPTH {
        return Err(PyRecursionError::new_err(
            "maximum recursion depth exceeded while converting sort key",
        ));
    }
    if obj.is_exact_instance_of::<PyBool>() {
        let b = obj.extract::<bool>()?;
        return Ok(SortKey::Int(IntVal::Small(i64::from(b))));
    }
    if obj.is_exact_instance_of::<PyInt>() {
        return Ok(SortKey::Int(py_int_to_intval(py, obj)?));
    }
    if obj.is_exact_instance_of::<PyString>() {
        let s: &str = obj.extract()?;
        return Ok(SortKey::Str(Arc::from(s)));
    }
    if obj.is_exact_instance_of::<PyTuple>() {
        let tup = obj.downcast::<PyTuple>()?;
        let mut items = Vec::with_capacity(tup.len());
        for item in tup.iter() {
            items.push(py_to_sort_key_depth(py, &item, depth + 1)?);
        }
        return Ok(SortKey::Tuple(items));
    }
    Err(PyTypeError::new_err(format!(
        "unsupported external sort key type: {}",
        obj.get_type().name()?
    )))
}

fn check_id_to_py(py: Python<'_>, cid: &CheckId) -> PyResult<PyObject> {
    let who_obj: PyObject = match &cid.who {
        Some(w) => PyString::new(py, w.as_ref()).into_any().unbind(),
        None => py.None(),
    };
    let tup = PyTuple::new(
        py,
        [
            cid.event_idx.into_pyobject(py)?.into_any().unbind(),
            who_obj,
        ],
    )?;
    Ok(tup.into_any().unbind())
}

fn compiled_chain_to_py(py: Python<'_>, chain: &CompiledHookChain) -> PyResult<PyObject> {
    let mut ins = Vec::with_capacity(chain.inputs.len());
    for &(order, cb_id) in &chain.inputs {
        ins.push(PyTuple::new(py, [order as u64, cb_id])?.into_any().unbind());
    }
    let mut outs = Vec::with_capacity(chain.outputs.len());
    for &(order, cb_id) in &chain.outputs {
        outs.push(PyTuple::new(py, [order as u64, cb_id])?.into_any().unbind());
    }
    let in_tup = PyTuple::new(py, ins)?.into_any().unbind();
    let out_tup = PyTuple::new(py, outs)?.into_any().unbind();
    Ok(PyTuple::new(py, [in_tup, out_tup])?.into_any().unbind())
}

#[pyclass(name = "ActionSchedulerCore")]
pub struct PyActionSchedulerCore {
    pub(crate) inner: ActionSchedulerCore,
    pub(crate) synced_state: Option<Py<PyAny>>,
    pub(crate) ends_ref: Option<Py<PyAny>>,
    pub(crate) ends_len: usize,
}

#[pymethods]
impl PyActionSchedulerCore {
    #[new]
    fn new() -> Self {
        Self {
            inner: ActionSchedulerCore::new(),
            synced_state: None,
            ends_ref: None,
            ends_len: 0,
        }
    }

    #[getter]
    fn synced_state(&self, py: Python<'_>) -> Py<PyAny> {
        match &self.synced_state {
            Some(obj) => obj.clone_ref(py),
            None => py.None(),
        }
    }

    #[setter]
    fn set_synced_state(&mut self, py: Python<'_>, val: Py<PyAny>) {
        if val.is_none(py) {
            self.synced_state = None;
        } else {
            self.synced_state = Some(val);
        }
    }

    #[getter]
    fn ends_ref(&self, py: Python<'_>) -> Py<PyAny> {
        match &self.ends_ref {
            Some(obj) => obj.clone_ref(py),
            None => py.None(),
        }
    }

    #[setter]
    fn set_ends_ref(&mut self, py: Python<'_>, val: Py<PyAny>) {
        if val.is_none(py) {
            self.ends_ref = None;
        } else {
            self.ends_ref = Some(val);
        }
    }

    #[getter]
    fn ends_len(&self) -> usize {
        self.ends_len
    }

    #[setter]
    fn set_ends_len(&mut self, val: usize) {
        self.ends_len = val;
    }

    #[getter]
    fn clock(&self) -> i64 {
        self.inner.clock()
    }

    fn __len__(&self) -> usize {
        self.inner.len()
    }

    fn future_len(&self) -> usize {
        self.inner.future_len()
    }

    fn ready_end_len(&self) -> usize {
        self.inner.ready_end_len()
    }

    fn ready_pick_len(&self) -> usize {
        self.inner.ready_pick_len()
    }

    fn future_entries(&self) -> Vec<(i64, String, u64)> {
        self.inner
            .future_entries()
            .into_iter()
            .map(|(t, w, v)| (t, w.to_string(), v))
            .collect()
    }

    fn ready_end_entries(&self) -> Vec<(String, u64)> {
        self.inner
            .ready_end_entries()
            .into_iter()
            .map(|(w, v)| (w.to_string(), v))
            .collect()
    }

    fn ready_pick_entries(&self) -> Vec<(String, u64)> {
        self.inner
            .ready_pick_entries()
            .into_iter()
            .map(|(w, v)| (w.to_string(), v))
            .collect()
    }

    fn invalidate(&mut self) {
        self.inner.invalidate();
        self.synced_state = None;
        self.ends_ref = None;
        self.ends_len = 0;
    }

    fn rebuild(
        &mut self,
        py: Python<'_>,
        clock: i64,
        ends: &Bound<'_, PyAny>,
        actions: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let end_set = extract_str_vec(py, ends)?;
        let mut items: Vec<(Arc<str>, ActionMeta)> = Vec::new();
        for entry in actions.try_iter()? {
            let entry = entry?;
            let (who, action_id, end_time, end_settled, is_in_progress): (
                String,
                String,
                i64,
                bool,
                bool,
            ) = entry.extract()?;
            items.push((
                Arc::from(who),
                ActionMeta::new(action_id, end_time, end_settled, is_in_progress),
            ));
        }
        self.inner.rebuild(clock, end_set, items);
        Ok(())
    }

    fn peek_ready_end(&mut self) -> Option<String> {
        self.inner.peek_ready_end().map(|s| s.to_string())
    }

    fn peek_ready_pick(&mut self) -> Option<String> {
        self.inner.peek_ready_pick().map(|s| s.to_string())
    }

    fn next_end(&mut self) -> Option<i64> {
        self.inner.next_end()
    }

    #[pyo3(signature = (who, action_id=None, end_time=0, end_settled=false, is_in_progress=false))]
    fn on_action_change(
        &mut self,
        who: String,
        action_id: Option<String>,
        end_time: i64,
        end_settled: bool,
        is_in_progress: bool,
    ) {
        let meta = action_id.map(|aid| ActionMeta::new(aid, end_time, end_settled, is_in_progress));
        self.inner.on_action_change(who, meta);
    }

    fn on_clock_change(&mut self, new_clock: i64) -> Vec<String> {
        self.inner
            .on_clock_change(new_clock)
            .into_iter()
            .map(|s| s.to_string())
            .collect()
    }

    #[pyo3(signature = (changed_actions, removed_whos, new_clock=None))]
    fn apply_delta(
        &mut self,
        py: Python<'_>,
        changed_actions: &Bound<'_, PyAny>,
        removed_whos: &Bound<'_, PyAny>,
        new_clock: Option<i64>,
    ) -> PyResult<Vec<String>> {
        let mut changed: Vec<(Arc<str>, ActionMeta)> = Vec::new();
        for entry in changed_actions.try_iter()? {
            let entry = entry?;
            let (who, action_id, end_time, end_settled, is_in_progress): (
                String,
                String,
                i64,
                bool,
                bool,
            ) = entry.extract()?;
            changed.push((
                Arc::from(who),
                ActionMeta::new(action_id, end_time, end_settled, is_in_progress),
            ));
        }
        let removed = extract_str_vec(py, removed_whos)?;
        let expired = self.inner.apply_delta(changed, removed, new_clock);
        Ok(expired.into_iter().map(|s| s.to_string()).collect())
    }
}

#[pyclass(name = "HookIndex")]
pub struct PyHookIndex {
    inner: HookIndex,
}

#[pymethods]
impl PyHookIndex {
    #[new]
    fn new() -> Self {
        Self {
            inner: HookIndex::new(),
        }
    }

    fn add_input(&mut self, module: String, name: String, cb_id: u64) -> bool {
        self.inner.add_input(module, name, cb_id)
    }

    fn add_output(&mut self, module: String, name: String, cb_id: u64) -> bool {
        self.inner.add_output(module, name, cb_id)
    }

    fn load(&mut self, py: Python<'_>, plugins: &Bound<'_, PyAny>) -> PyResult<Py<PyDict>> {
        let mods = extract_str_vec(py, plugins)?;
        self.inner.load(mods);
        let out = PyDict::new(py);
        for (name, chain) in self.inner.compiled_all() {
            out.set_item(name.as_ref(), compiled_chain_to_py(py, chain)?)?;
        }
        Ok(out.unbind())
    }

    fn get(&self, py: Python<'_>, name: &str) -> PyResult<Option<PyObject>> {
        match self.inner.get(name) {
            Some(chain) => Ok(Some(compiled_chain_to_py(py, chain)?)),
            None => Ok(None),
        }
    }

    fn is_loaded(&self, module: &str) -> bool {
        self.inner.is_loaded(module)
    }
}

#[pyclass(name = "TriggerTrackerCore")]
pub struct PyTriggerTrackerCore {
    pub(crate) inner: TriggerTrackerCore,
    pub(crate) synced_state: Option<Py<PyAny>>,
    pub(crate) use_core: bool,
    pub(crate) events_snapshot: Option<Py<PyTuple>>,
    pub(crate) specs: Option<Py<PyTuple>>,
    pub(crate) ext_order_events: Option<Py<PyTuple>>,
}

#[pymethods]
impl PyTriggerTrackerCore {
    #[new]
    fn new() -> Self {
        Self {
            inner: TriggerTrackerCore::new(),
            synced_state: None,
            use_core: true,
            events_snapshot: None,
            specs: None,
            ext_order_events: None,
        }
    }

    #[getter]
    fn synced_state(&self, py: Python<'_>) -> Py<PyAny> {
        match &self.synced_state {
            Some(obj) => obj.clone_ref(py),
            None => py.None(),
        }
    }

    #[setter]
    fn set_synced_state(&mut self, py: Python<'_>, val: Py<PyAny>) {
        if val.is_none(py) {
            self.synced_state = None;
        } else {
            self.synced_state = Some(val);
        }
    }

    #[getter]
    fn use_core(&self) -> bool {
        self.use_core
    }

    #[setter]
    fn set_use_core(&mut self, val: bool) {
        self.use_core = val;
    }

    #[getter]
    fn events_snapshot(&self, py: Python<'_>) -> Py<PyTuple> {
        match &self.events_snapshot {
            Some(t) => t.clone_ref(py),
            None => PyTuple::empty(py).unbind(),
        }
    }

    #[setter]
    fn set_events_snapshot(&mut self, val: Py<PyTuple>) {
        self.events_snapshot = Some(val);
    }

    #[getter]
    fn specs(&self, py: Python<'_>) -> Py<PyTuple> {
        match &self.specs {
            Some(t) => t.clone_ref(py),
            None => PyTuple::empty(py).unbind(),
        }
    }

    #[setter]
    fn set_specs(&mut self, val: Py<PyTuple>) {
        self.specs = Some(val);
    }

    #[getter]
    fn ext_order_events(&self, py: Python<'_>) -> Py<PyTuple> {
        match &self.ext_order_events {
            Some(t) => t.clone_ref(py),
            None => PyTuple::empty(py).unbind(),
        }
    }

    #[setter]
    fn set_ext_order_events(&mut self, val: Py<PyTuple>) {
        self.ext_order_events = Some(val);
    }

    fn invalidate(&mut self) {
        self.inner.invalidate();
        self.synced_state = None;
        self.use_core = true;
        self.events_snapshot = None;
        self.specs = None;
        self.ext_order_events = None;
    }

    #[pyo3(signature = (configs, whos, external_keys=None))]
    fn rebuild_configured(
        &mut self,
        py: Python<'_>,
        configs: &Bound<'_, PyAny>,
        whos: &Bound<'_, PyAny>,
        external_keys: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<()> {
        let mut parsed_configs: Vec<EventConfig> = Vec::new();
        for item in configs.try_iter()? {
            let item = item?;
            let tup = item.downcast::<PyTuple>().map_err(|_| {
                PyTypeError::new_err(
                    "configs entries must be (scope, order_mode) or (scope, order_mode, priority)",
                )
            })?;
            let (scope_s, mode_s, priority): (String, String, IntVal) = match tup.len() {
                2 => (
                    tup.get_item(0)?.extract()?,
                    tup.get_item(1)?.extract()?,
                    IntVal::Small(0),
                ),
                3 => (
                    tup.get_item(0)?.extract()?,
                    tup.get_item(1)?.extract()?,
                    py_to_exact_intval(py, &tup.get_item(2)?)?,
                ),
                other => {
                    return Err(PyValueError::new_err(format!(
                        "configs entry must have 2 or 3 items, got {other}"
                    )));
                }
            };
            let scope = match scope_s.as_str() {
                "global" => TriggerEventScope::Global,
                "per-protagonist" => TriggerEventScope::PerProtagonist,
                other => {
                    return Err(PyValueError::new_err(format!(
                        "unknown event scope {other:?}"
                    )));
                }
            };
            let order_mode = match mode_s.as_str() {
                "global" => OrderMode::Global,
                "lex" => OrderMode::Lex,
                "int" => OrderMode::Int,
                "external" => OrderMode::External,
                other => {
                    return Err(PyValueError::new_err(format!(
                        "unknown order mode {other:?}"
                    )));
                }
            };
            parsed_configs.push(EventConfig {
                scope,
                order_mode,
                priority,
            });
        }
        let roster = extract_str_vec(py, whos)?;
        let mut ext_map: HashMap<(usize, Arc<str>), SortKey> = HashMap::new();
        if let Some(ext_iter) = external_keys {
            if !ext_iter.is_none() {
                for entry in ext_iter.try_iter()? {
                    let entry = entry?;
                    let tup = entry.downcast::<PyTuple>().map_err(|_| {
                        PyTypeError::new_err("external_keys entries must be (event_idx, who, key)")
                    })?;
                    let idx: usize = tup.get_item(0)?.extract()?;
                    let who: Arc<str> = extract_str_key(py, &tup.get_item(1)?)?;
                    let sk = py_to_sort_key(py, &tup.get_item(2)?)?;
                    ext_map.insert((idx, who), sk);
                }
            }
        }
        self.inner
            .rebuild_configured(parsed_configs, roster, ext_map)
            .map_err(trigger_err_to_py)
    }

    fn set_external_sort_key(
        &mut self,
        py: Python<'_>,
        event_idx: usize,
        who: String,
        key: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let sk = py_to_sort_key(py, key)?;
        self.inner
            .set_external_sort_key(event_idx, who, sk)
            .map_err(trigger_err_to_py)
    }

    #[pyo3(signature = (event_idx, who, new_slots))]
    fn update_deps(
        &mut self,
        event_idx: usize,
        who: Option<String>,
        new_slots: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let cid = CheckId {
            event_idx,
            who: who.map(Arc::from),
        };
        let parsed = py_to_slots(new_slots)?;
        self.inner
            .update_deps(cid, parsed)
            .map_err(trigger_err_to_py)
    }

    fn enqueue_always(&mut self) -> PyResult<()> {
        self.inner.enqueue_always().map_err(trigger_err_to_py)
    }

    fn pop_candidate(&mut self) -> Option<(usize, Option<String>)> {
        self.inner
            .pop_candidate()
            .map(|cid| (cid.event_idx, cid.who.map(|w| w.to_string())))
    }

    fn on_clock_change(&mut self) -> PyResult<()> {
        self.inner.on_clock_change().map_err(trigger_err_to_py)
    }

    #[pyo3(signature = (who, prev_exists=true, next_exists=true))]
    fn on_action_change(
        &mut self,
        who: String,
        prev_exists: bool,
        next_exists: bool,
    ) -> PyResult<()> {
        self.inner
            .on_action_change(who, prev_exists, next_exists)
            .map_err(trigger_err_to_py)
    }

    #[pyo3(signature = (changed_slots, roster_changes, clock_changed=false))]
    fn apply_delta_roster(
        &mut self,
        changed_slots: &Bound<'_, PyAny>,
        roster_changes: &Bound<'_, PyAny>,
        clock_changed: bool,
    ) -> PyResult<()> {
        let slots = py_to_slots(changed_slots)?;
        let mut roster: Vec<(Arc<str>, bool, bool)> = Vec::new();
        for item in roster_changes.try_iter()? {
            let item = item?;
            let (who, in_before, in_after): (String, bool, bool) = item.extract()?;
            roster.push((Arc::from(who), in_before, in_after));
        }
        self.inner
            .apply_delta_with_roster(&slots, &roster, clock_changed)
            .map_err(trigger_err_to_py)
    }

    #[pyo3(signature = (event_idx, who, still_firing, post_reads))]
    fn after_fire(
        &mut self,
        event_idx: usize,
        who: Option<String>,
        still_firing: bool,
        post_reads: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let cid = CheckId {
            event_idx,
            who: who.map(Arc::from),
        };
        let parsed = py_to_slots(post_reads)?;
        self.inner
            .after_fire(cid, still_firing, parsed)
            .map_err(trigger_err_to_py)
    }

    fn snapshot_deps(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let out = PyDict::new(py);
        for (cid, slots) in self.inner.deps() {
            let py_cid = check_id_to_py(py, cid)?;
            let py_set = PySet::empty(py)?;
            for slot in slots {
                py_set.add(slot_to_py(py, slot)?)?;
            }
            out.set_item(py_cid, py_set)?;
        }
        Ok(out.unbind())
    }

    fn snapshot_subs(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let out = PyDict::new(py);
        for (slot, cids) in self.inner.subs() {
            let py_slot = slot_to_py(py, slot)?;
            let py_set = PySet::empty(py)?;
            for cid in cids {
                py_set.add(check_id_to_py(py, cid)?)?;
            }
            out.set_item(py_slot, py_set)?;
        }
        Ok(out.unbind())
    }

    fn snapshot_sub_slots(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let out = PyDict::new(py);
        for (key, slots) in self.inner.sub_slots() {
            let py_set = PySet::empty(py)?;
            for slot in slots {
                py_set.add(slot_to_py(py, slot)?)?;
            }
            out.set_item(key.as_ref(), py_set)?;
        }
        Ok(out.unbind())
    }

    fn snapshot_candidates(&self, py: Python<'_>) -> PyResult<Py<PySet>> {
        let out = PySet::empty(py)?;
        for cid in self.inner.candidates().keys() {
            out.add(check_id_to_py(py, cid)?)?;
        }
        Ok(out.unbind())
    }
}

#[pyclass(name = "EventTableCore")]
pub struct PyEventTableCore {
    inner: EventTableCore,
}

#[pymethods]
impl PyEventTableCore {
    #[new]
    fn new() -> Self {
        Self {
            inner: EventTableCore::new(),
        }
    }

    #[pyo3(signature = (name, module, priority=None))]
    fn add(
        &mut self,
        py: Python<'_>,
        name: String,
        module: String,
        priority: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<bool> {
        let prio = match priority {
            Some(obj) => py_to_exact_intval(py, obj)?,
            None => IntVal::Small(0),
        };
        Ok(self.inner.add_with_priority(name, module, prio))
    }

    fn load(&mut self, py: Python<'_>, plugins: &Bound<'_, PyAny>) -> PyResult<Py<PyList>> {
        let mods = extract_str_vec(py, plugins)?;
        let active = self.inner.load(mods);
        let items: Vec<&str> = active.iter().map(|s| s.as_ref()).collect();
        Ok(PyList::new(py, items)?.unbind())
    }

    fn is_loaded(&self, module: &str) -> bool {
        self.inner.is_loaded(module)
    }

    fn active(&self, py: Python<'_>) -> PyResult<Py<PyList>> {
        let items: Vec<&str> = self.inner.active().iter().map(|s| s.as_ref()).collect();
        Ok(PyList::new(py, items)?.unbind())
    }
}

#[pyclass(name = "PluginLifecycleCore")]
pub struct PyPluginLifecycleCore {
    pub(crate) inner: PluginLifecycleCore,
}

#[pymethods]
impl PyPluginLifecycleCore {
    #[new]
    fn new(core_module: String) -> Self {
        Self {
            inner: PluginLifecycleCore::new(core_module),
        }
    }

    #[getter]
    fn in_transition(&self) -> bool {
        self.inner.in_transition()
    }

    fn loaded(&self, py: Python<'_>) -> PyResult<Py<PyTuple>> {
        let items = self.inner.loaded();
        let strs: Vec<&str> = items.iter().map(|s| s.as_ref()).collect();
        Ok(PyTuple::new(py, strs)?.unbind())
    }

    fn begin_transition(
        &mut self,
        py: Python<'_>,
        target: &Bound<'_, PyAny>,
    ) -> PyResult<(Py<PyTuple>, Py<PyTuple>, Py<PyTuple>)> {
        let mods = extract_str_vec(py, target)?;
        let plan = self
            .inner
            .begin_transition(mods)
            .map_err(lifecycle_err_to_py)?;
        let dep: Vec<&str> = plan.departing.iter().map(|s| s.as_ref()).collect();
        let arr: Vec<&str> = plan.arriving.iter().map(|s| s.as_ref()).collect();
        let ret: Vec<&str> = plan.retained.iter().map(|s| s.as_ref()).collect();
        Ok((
            PyTuple::new(py, dep)?.unbind(),
            PyTuple::new(py, arr)?.unbind(),
            PyTuple::new(py, ret)?.unbind(),
        ))
    }

    fn set_retained(&mut self) -> PyResult<()> {
        self.inner.set_retained().map_err(lifecycle_err_to_py)
    }

    fn set_target(&mut self) -> PyResult<()> {
        self.inner.set_target().map_err(lifecycle_err_to_py)
    }

    fn finish_transition(&mut self) {
        self.inner.finish_transition();
    }
}

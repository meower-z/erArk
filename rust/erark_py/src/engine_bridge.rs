use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, OnceLock, RwLock};

use erark_core::{
    ActionMeta, CYCLE_LIMIT, ChangePayload, CheckId, CommitCause, CommitRouter, Effect,
    EngineError, HOOK_APPLY_EFFECTS, HOOK_CLAMP_TIME_ELAPSE, HOOK_END_ACTION,
    HOOK_PICK_NEXT_ACTION, HOOK_START_ACTION, HOOK_STEP_FAILED, HOOK_TIME_ELAPSE, HookIndex,
    SealTable, Slot, Value, WatchSpec,
};
use pyo3::exceptions::{PyRuntimeError, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyFrozenSet, PyInt, PyList, PySet, PyString, PyTuple};

use crate::commit_batch::{EffectClasses, PyNativeEffectBatch, RustCommitBatch, extract_data_pm};
use crate::runtime_bridge::{
    PyActionSchedulerCore, PyPluginLifecycleCore, PyTriggerTrackerCore, trigger_err_to_py,
};
use crate::state_bridge::{slot_to_py, state_err_to_py};
use crate::{PyPersistentMap, extract_str_key, wrap_persistent_map, value_to_py};

type TrackedNativeBatch = (Arc<AtomicBool>, Arc<Mutex<Option<Py<PyTuple>>>>, String);

thread_local! {
    static RESOLVE_NATIVE_BATCHES: RefCell<Vec<Vec<TrackedNativeBatch>>> =
        const { RefCell::new(Vec::new()) };
    static NATIVE_RULE_SLOTS: RefCell<Vec<Vec<Slot>>> = const { RefCell::new(Vec::new()) };
}

struct NativeRuleSlotsGuard;

impl NativeRuleSlotsGuard {
    fn enter() -> Self {
        NATIVE_RULE_SLOTS.with(|s| s.borrow_mut().push(Vec::new()));
        Self
    }

    fn take(&self) -> Vec<Slot> {
        NATIVE_RULE_SLOTS.with(|s| {
            let mut st = s.borrow_mut();
            st.last_mut().map(std::mem::take).unwrap_or_default()
        })
    }
}

impl Drop for NativeRuleSlotsGuard {
    fn drop(&mut self) {
        NATIVE_RULE_SLOTS.with(|s| {
            let _ = s.borrow_mut().pop();
        });
    }
}

fn push_native_rule_slot(slot: Slot) -> bool {
    NATIVE_RULE_SLOTS.with(|s| {
        let mut st = s.borrow_mut();
        if let Some(frame) = st.last_mut() {
            frame.push(slot);
            true
        } else {
            false
        }
    })
}

struct ResolveBatchFrameGuard;

impl ResolveBatchFrameGuard {
    fn enter() -> Self {
        RESOLVE_NATIVE_BATCHES.with(|stack| stack.borrow_mut().push(Vec::new()));
        Self
    }

    fn take_frame(&self) -> Vec<TrackedNativeBatch> {
        RESOLVE_NATIVE_BATCHES.with(|stack| {
            let mut s = stack.borrow_mut();
            s.last_mut().map(std::mem::take).unwrap_or_default()
        })
    }
}

impl Drop for ResolveBatchFrameGuard {
    fn drop(&mut self) {
        RESOLVE_NATIVE_BATCHES.with(|stack| {
            let _ = stack.borrow_mut().pop();
        });
    }
}

pub(crate) fn record_native_batch_for_resolve(batch: &PyNativeEffectBatch) {
    if batch.is_empty() {
        return;
    }
    let flag = batch.settled_flag();
    let mat = batch.materialized_cache();
    RESOLVE_NATIVE_BATCHES.with(|stack| {
        if let Some(frame) = stack.borrow_mut().last_mut() {
            frame.push((flag, mat, "NativeEffectBatch".to_string()));
        }
    });
}

pub(crate) struct NativeMaintainerArgs<'a, 'py> {
    pub(crate) before: &'a Bound<'py, PyAny>,
    pub(crate) after: &'a Bound<'py, PyAny>,
    pub(crate) char_map: &'a HashMap<Arc<str>, BTreeSet<Arc<str>>>,
    pub(crate) roster_set: &'a BTreeSet<Arc<str>>,
    pub(crate) changed_slots: &'a mut Vec<Slot>,
    pub(crate) track_writes: bool,
}

pub(crate) type NativeInputFn = Arc<
    dyn for<'py> Fn(Python<'py>, &PyKernelEngine, &Bound<'py, PyTuple>) -> PyResult<Option<PyObject>>
        + Send
        + Sync,
>;

pub(crate) type NativeOutputFn = Arc<
    dyn for<'py> Fn(Python<'py>, &PyKernelEngine, &Bound<'py, PyAny>) -> PyResult<Option<PyObject>>
        + Send
        + Sync,
>;

pub(crate) type NativeMaintainerFn = Arc<
    dyn for<'py> Fn(
            Python<'py>,
            &PyKernelEngine,
            &mut NativeMaintainerArgs<'_, 'py>,
        ) -> PyResult<Option<PyObject>>
        + Send
        + Sync,
>;

pub(crate) type NativeBodyFn = Arc<
    dyn for<'py> Fn(Python<'py>, &PyKernelEngine, &Bound<'py, PyTuple>) -> PyResult<Option<PyObject>>
        + Send
        + Sync,
>;

pub(crate) type NativeTriggerFn = Arc<
    dyn for<'py> Fn(
            Python<'py>,
            &PyKernelEngine,
            &Bound<'py, PyAny>,
            Option<&str>,
        ) -> PyResult<Option<(Option<PyObject>, Vec<Slot>)>>
        + Send
        + Sync,
>;

#[derive(Default)]
pub(crate) struct NativeCallbackRegistry {
    input_hooks: BTreeMap<String, NativeInputFn>,
    output_hooks: BTreeMap<String, NativeOutputFn>,
    commit_maintainers: BTreeMap<String, NativeMaintainerFn>,
    bodies: BTreeMap<String, NativeBodyFn>,
    triggers: BTreeMap<String, NativeTriggerFn>,
}

impl NativeCallbackRegistry {
    pub(crate) fn register_input_hook(
        &mut self,
        native_id: impl Into<String>,
        callback: NativeInputFn,
    ) {
        self.input_hooks.insert(native_id.into(), callback);
    }

    pub(crate) fn register_output_hook(
        &mut self,
        native_id: impl Into<String>,
        callback: NativeOutputFn,
    ) {
        self.output_hooks.insert(native_id.into(), callback);
    }

    pub(crate) fn register_commit_maintainer(
        &mut self,
        native_id: impl Into<String>,
        callback: NativeMaintainerFn,
    ) {
        self.commit_maintainers.insert(native_id.into(), callback);
    }

    pub(crate) fn register_body(&mut self, hook_name: impl Into<String>, callback: NativeBodyFn) {
        self.bodies.insert(hook_name.into(), callback);
    }

    pub(crate) fn register_trigger(
        &mut self,
        event_name: impl Into<String>,
        callback: NativeTriggerFn,
    ) {
        self.triggers.insert(event_name.into(), callback);
    }

    #[allow(dead_code)]
    pub(crate) fn unregister_input_hook(&mut self, native_id: &str) -> bool {
        self.input_hooks.remove(native_id).is_some()
    }

    #[allow(dead_code)]
    pub(crate) fn unregister_output_hook(&mut self, native_id: &str) -> bool {
        self.output_hooks.remove(native_id).is_some()
    }

    #[allow(dead_code)]
    pub(crate) fn unregister_commit_maintainer(&mut self, native_id: &str) -> bool {
        self.commit_maintainers.remove(native_id).is_some()
    }

    fn get_input_hook(&self, native_id: &str) -> Option<NativeInputFn> {
        self.input_hooks.get(native_id).cloned()
    }

    fn get_output_hook(&self, native_id: &str) -> Option<NativeOutputFn> {
        self.output_hooks.get(native_id).cloned()
    }

    fn get_commit_maintainer(&self, native_id: &str) -> Option<NativeMaintainerFn> {
        self.commit_maintainers.get(native_id).cloned()
    }

    fn get_body(&self, hook_name: &str) -> Option<NativeBodyFn> {
        self.bodies.get(hook_name).cloned()
    }

    fn get_trigger(&self, event_name: &str) -> Option<NativeTriggerFn> {
        self.triggers.get(event_name).cloned()
    }

    fn input_hook_ids(&self) -> Vec<&str> {
        self.input_hooks.keys().map(String::as_str).collect()
    }

    fn output_hook_ids(&self) -> Vec<&str> {
        self.output_hooks.keys().map(String::as_str).collect()
    }

    fn commit_maintainer_ids(&self) -> Vec<&str> {
        self.commit_maintainers.keys().map(String::as_str).collect()
    }

    fn body_ids(&self) -> Vec<&str> {
        self.bodies.keys().map(String::as_str).collect()
    }

    fn trigger_ids(&self) -> Vec<&str> {
        self.triggers.keys().map(String::as_str).collect()
    }
}

static NATIVE_CALLBACK_REGISTRY: OnceLock<RwLock<NativeCallbackRegistry>> = OnceLock::new();

pub(crate) fn native_callback_registry() -> &'static RwLock<NativeCallbackRegistry> {
    NATIVE_CALLBACK_REGISTRY.get_or_init(|| RwLock::new(NativeCallbackRegistry::default()))
}

type PyApplyRoundOutput<'py> = (
    Bound<'py, PyAny>,
    Py<PySet>,
    bool,
    Py<PySet>,
    Py<PySet>,
    bool,
);

struct NativeApplyRoundResult<'py> {
    after: Bound<'py, PyAny>,
    touched: BTreeSet<Arc<str>>,
    needs_rebuild: bool,
    changed_slots: Vec<Slot>,
    roster_touched: BTreeSet<Arc<str>>,
    trig_needs_rebuild: bool,
}

struct MaintainerRunOptions<'a> {
    needs_rebuild: bool,
    trig_needs_rebuild: bool,
    track_sched: bool,
    track_writes: bool,
    cause: &'a str,
}

enum PyInputEntry {
    Host(Py<PyAny>),
    Native {
        func: NativeInputFn,
        fallback: Py<PyAny>,
    },
}

enum PyOutputEntry {
    Host(Py<PyAny>),
    Native {
        func: NativeOutputFn,
        fallback: Py<PyAny>,
    },
}

enum PyMaintainerEntry {
    Host(Py<PyAny>),
    Native {
        func: NativeMaintainerFn,
        fallback: Py<PyAny>,
    },
}

#[derive(Clone, Copy, Debug, Default)]
struct EngineStats {
    steps: u64,
    sends: u64,
    apply_rounds: u64,
    native_input_hits: u64,
    host_input_hits: u64,
    native_output_hits: u64,
    host_output_hits: u64,
    native_maintainer_hits: u64,
    host_maintainer_hits: u64,
    native_body_hits: u64,
    native_trigger_hits: u64,
}

struct RegisteredNativeBody {
    func: NativeBodyFn,
    orig_body: Py<PyAny>,
}

struct RegisteredNativeTrigger {
    func: NativeTriggerFn,
    orig_trigger: Py<PyAny>,
}

struct EngineState {
    hooks: HookIndex,
    commit_router: CommitRouter,
    seals: SealTable,
    input_entries: Vec<PyInputEntry>,
    output_entries: Vec<PyOutputEntry>,
    maintainer_entries: Vec<PyMaintainerEntry>,
    native_bodies: HashMap<String, RegisteredNativeBody>,
    native_triggers: HashMap<String, RegisteredNativeTrigger>,
    stats: EngineStats,
}

pub(crate) struct KernelBindings {
    core_module: Py<PyAny>,
    commit_hooks: Py<PyAny>,
    object_new: Py<PyAny>,
    game_state_new_args: Py<PyTuple>,
    character_new_args: Py<PyTuple>,
    action_new_args: Py<PyTuple>,
    context: Py<PyAny>,
    bodies: Py<PyAny>,
    actions: Py<PyAny>,
    #[allow(dead_code)]
    ends: Py<PyAny>,
    lifecycle: Py<PyAny>,
    #[allow(dead_code)]
    events: Py<PyAny>,
    #[allow(dead_code)]
    event_specs: Py<PyAny>,
    #[allow(dead_code)]
    owners: Py<PyAny>,
    orig_fire_event: Py<PyAny>,
    game_state_cls: Py<PyAny>,
    action_cls: Py<PyAny>,
    status_in_progress: Py<PyAny>,
    status_finished: Py<PyAny>,
    status_interrupted: Py<PyAny>,
    effect_classes: Arc<EffectClasses>,
    notice_cls: Py<PyAny>,
    intercept_cls: Py<PyAny>,
    commit_delta_cls: Py<PyAny>,
    changelist_cls: Py<PyAny>,
    dropped_changes_cls: Py<PyAny>,
    event_cycle_cls: Py<PyAny>,
    event_still_true_cls: Py<PyAny>,
    hook_sealed_cls: Py<PyAny>,
    pick_aborted_cls: Py<PyAny>,
    run_rule_all_fn: Py<PyAny>,
    begin_data_only_scope_fn: Py<PyAny>,
    end_data_only_scope_fn: Py<PyAny>,
    data_only_frames: Py<PyAny>,
    record_data_only_chars_fn: Py<PyAny>,
    begin_rule_writes_fn: Py<PyAny>,
    end_rule_writes_fn: Py<PyAny>,
    rule_frames: Py<PyAny>,
    record_writes_fn: Py<PyAny>,
    collect_writes_fn: Py<PyAny>,
    frozen_fn: Py<PyAny>,
    is_persistent_map_fn: Py<PyAny>,
    diff_map_keys_fn: Py<PyAny>,
    mapping_abc: Py<PyAny>,
    mapping_proxy_cls: Py<PyAny>,
    eval_trigger_check_fn: Py<PyAny>,
    transition_snapshot_py_fn: Py<PyAny>,
    send_fn: Py<PyAny>,
    idle_name: Arc<str>,
    cycle_limit: u64,
}

impl KernelBindings {
    pub(crate) fn context<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.context.bind(py)
    }

    pub(crate) fn actions<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.actions.bind(py)
    }

    pub(crate) fn ends<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.core_module.bind(py).getattr(intern!(py, "_ends"))
    }

    pub(crate) fn owners<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.core_module.bind(py).getattr(intern!(py, "_owners"))
    }

    pub(crate) fn event_specs<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.core_module.bind(py).getattr(intern!(py, "_event_specs"))
    }

    pub(crate) fn core_module<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.core_module.bind(py)
    }

    pub(crate) fn effect_classes(&self) -> Arc<EffectClasses> {
        Arc::clone(&self.effect_classes)
    }

    pub(crate) fn notice_cls<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.notice_cls.bind(py)
    }

    pub(crate) fn intercept_cls<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.intercept_cls.bind(py)
    }

    pub(crate) fn mapping_abc<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.mapping_abc.bind(py)
    }

    pub(crate) fn action_cls<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.action_cls.bind(py)
    }

    pub(crate) fn status_in_progress<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.status_in_progress.bind(py)
    }

    pub(crate) fn status_finished<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.status_finished.bind(py)
    }

    pub(crate) fn status_interrupted<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.status_interrupted.bind(py)
    }

    pub(crate) fn idle_name(&self) -> &str {
        self.idle_name.as_ref()
    }

    pub(crate) fn is_persistent_map(&self, py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<bool> {
        self.is_persistent_map_fn
            .bind(py)
            .call1((obj,))?
            .extract::<bool>()
    }

    pub(crate) fn frozen<'py>(&self, py: Python<'py>, obj: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        self.frozen_fn.bind(py).call1((obj,))
    }

    pub(crate) fn has_data_only_frames(&self, py: Python<'_>) -> PyResult<bool> {
        self.data_only_frames.bind(py).is_truthy()
    }

    pub(crate) fn record_data_only_chars(
        &self,
        py: Python<'_>,
        old_chars: &Bound<'_, PyAny>,
        new_chars: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        self.record_data_only_chars_fn
            .bind(py)
            .call1((old_chars, new_chars))?;
        Ok(())
    }

    pub(crate) fn has_rule_frames(&self, py: Python<'_>) -> PyResult<bool> {
        self.rule_frames.bind(py).is_truthy()
    }

    pub(crate) fn record_writes(
        &self,
        py: Python<'_>,
        old_game: &Bound<'_, PyAny>,
        new_game: &Bound<'_, PyAny>,
        slots: &Bound<'_, PyList>,
    ) -> PyResult<()> {
        self.record_writes_fn
            .bind(py)
            .call1((old_game, new_game, slots))?;
        Ok(())
    }

    #[inline]
    fn fast_alloc<'py>(&self, py: Python<'py>, args: &Py<PyTuple>) -> PyResult<Bound<'py, PyAny>> {
        self.object_new.bind(py).call1(args.bind(py))
    }

    #[inline]
    fn fast_set_attr(
        obj: &Bound<'_, PyAny>,
        name: &Bound<'_, PyString>,
        value: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let rc = unsafe {
            pyo3::ffi::PyObject_GenericSetAttr(obj.as_ptr(), name.as_ptr(), value.as_ptr())
        };
        if rc == 0 {
            Ok(())
        } else {
            Err(PyErr::fetch(obj.py()))
        }
    }

    pub(crate) fn new_game_state<'py>(
        &self,
        py: Python<'py>,
        clock: Bound<'py, PyAny>,
        characters: Bound<'py, PyAny>,
        data: Bound<'py, PyAny>,
        index: PyObject,
    ) -> PyResult<Bound<'py, PyAny>> {
        let obj = self.fast_alloc(py, &self.game_state_new_args)?;
        Self::fast_set_attr(&obj, intern!(py, "clock"), &clock)?;
        Self::fast_set_attr(&obj, intern!(py, "characters"), &characters)?;
        Self::fast_set_attr(&obj, intern!(py, "data"), &data)?;
        Self::fast_set_attr(&obj, intern!(py, "index"), index.bind(py))?;
        Ok(obj)
    }

    pub(crate) fn new_character<'py>(
        &self,
        py: Python<'py>,
        action: Bound<'py, PyAny>,
        data: Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let obj = self.fast_alloc(py, &self.character_new_args)?;
        Self::fast_set_attr(&obj, intern!(py, "action"), &action)?;
        Self::fast_set_attr(&obj, intern!(py, "data"), &data)?;
        Ok(obj)
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn new_action<'py>(
        &self,
        py: Python<'py>,
        who: Bound<'py, PyAny>,
        action_id: Bound<'py, PyAny>,
        action_data: Bound<'py, PyAny>,
        start: i64,
        duration: i64,
        status: Bound<'py, PyAny>,
        interrupted_at: Bound<'py, PyAny>,
        end_settled: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let valid_fast = duration >= 0
            && if status.is(self.status_in_progress.bind(py)) {
                interrupted_at.is_none() && !end_settled
            } else if status.is(self.status_finished.bind(py)) {
                interrupted_at.is_none()
            } else if status.is(self.status_interrupted.bind(py)) {
                interrupted_at.is_exact_instance_of::<PyInt>()
                    && interrupted_at
                        .extract::<i64>()
                        .ok()
                        .is_some_and(|at| start <= at && at < start + duration)
            } else {
                false
            };
        if valid_fast {
            let obj = self.fast_alloc(py, &self.action_new_args)?;
            Self::fast_set_attr(&obj, intern!(py, "who"), &who)?;
            Self::fast_set_attr(&obj, intern!(py, "action_id"), &action_id)?;
            Self::fast_set_attr(&obj, intern!(py, "action_data"), &action_data)?;
            let start_py = start.into_pyobject(py)?.into_any();
            let dur_py = duration.into_pyobject(py)?.into_any();
            let settled_py = PyBool::new(py, end_settled);
            Self::fast_set_attr(&obj, intern!(py, "start"), &start_py)?;
            Self::fast_set_attr(&obj, intern!(py, "duration"), &dur_py)?;
            Self::fast_set_attr(&obj, intern!(py, "status"), &status)?;
            Self::fast_set_attr(&obj, intern!(py, "interrupted_at"), &interrupted_at)?;
            Self::fast_set_attr(&obj, intern!(py, "end_settled"), settled_py.as_any())?;
            return Ok(obj);
        }
        self.action_cls.bind(py).call1((
            who,
            action_id,
            action_data,
            start,
            duration,
            status,
            interrupted_at,
            end_settled,
        ))
    }

    pub(crate) fn new_state_change<'py>(
        &self,
        py: Python<'py>,
        who: Option<&str>,
        key: &str,
        old: PyObject,
        new: PyObject,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.effect_classes
            .state_change_cls
            .bind(py)
            .call1((who, key, old, new))
    }

    #[allow(dead_code)]
    pub(crate) fn new_change<'py>(
        &self,
        py: Python<'py>,
        who: Option<&str>,
        key: &str,
        op: &str,
        operand: PyObject,
        reason: PyObject,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.effect_classes
            .change_cls
            .bind(py)
            .call1((who, key, op, operand, reason))
    }
}

fn get_req(dict: &Bound<'_, PyDict>, key: &str) -> PyResult<Py<PyAny>> {
    dict.get_item(key)?
        .ok_or_else(|| PyValueError::new_err(format!("missing kernel binding {key:?}")))
        .map(|b| b.unbind())
}

fn engine_err_to_py(py: Python<'_>, bindings: &KernelBindings, err: EngineError) -> PyErr {
    match err {
        EngineError::HookSealed(msg) => match bindings.hook_sealed_cls.bind(py).call1((msg,)) {
            Ok(exc) => PyErr::from_value(exc),
            Err(e) => e,
        },
        EngineError::InvalidArgument(msg) => PyValueError::new_err(msg),
        EngineError::EventCycle(limit) => {
            let msg = format!(
                "两次行动开始或时间流逝之间结算了超过 {limit} 步事件或收尾"
            );
            match bindings.event_cycle_cls.bind(py).call1((msg,)) {
                Ok(exc) => PyErr::from_value(exc),
                Err(e) => e,
            }
        }
        EngineError::State(se) => state_err_to_py(se),
        other => PyRuntimeError::new_err(other.to_string()),
    }
}

fn extract_str_list(py: Python<'_>, obj: Option<&Bound<'_, PyAny>>) -> PyResult<Vec<Arc<str>>> {
    let Some(val) = obj else {
        return Ok(Vec::new());
    };
    if val.is_none() {
        return Ok(Vec::new());
    }
    if val.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(
            "char_keys and global_keys must be iterables of str, not str",
        ));
    }
    let mut out = Vec::new();
    for item in val.try_iter()? {
        let item = item?;
        out.push(extract_str_key(py, &item)?);
    }
    Ok(out)
}

fn ensure_py_tuple<'py>(
    py: Python<'py>,
    obj: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyTuple>> {
    if let Ok(tup) = obj.downcast::<PyTuple>() {
        return Ok(tup.clone());
    }
    let mut items: Vec<PyObject> = Vec::new();
    for item in obj.try_iter()? {
        items.push(item?.unbind());
    }
    PyTuple::new(py, items)
}

fn slot_from_py_tuple(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Option<Slot>> {
    let Ok(tup) = obj.downcast::<PyTuple>() else {
        return Ok(None);
    };
    let len = tup.len();
    if len == 0 {
        return Ok(None);
    }
    let tag_obj = tup.get_item(0)?;
    let tag: &str = tag_obj.extract()?;
    let slot = match (tag, len) {
        ("clock", 1) => Slot::Clock,
        ("roster", 1) => Slot::Roster,
        ("global_all", 1) => Slot::GlobalAll,
        ("index_all", 1) => Slot::IndexAll,
        ("untracked", 1) => Slot::Untracked,
        ("g", 2) => Slot::Global(extract_str_key(py, &tup.get_item(1)?)?),
        ("gp", 2) => Slot::GlobalPresent(extract_str_key(py, &tup.get_item(1)?)?),
        ("gs", 3) => Slot::GlobalSub(
            extract_str_key(py, &tup.get_item(1)?)?,
            extract_str_key(py, &tup.get_item(2)?)?,
        ),
        ("i", 2) => Slot::Index(extract_str_key(py, &tup.get_item(1)?)?),
        ("ip", 2) => Slot::IndexPresent(extract_str_key(py, &tup.get_item(1)?)?),
        ("is", 3) => Slot::IndexSub(
            extract_str_key(py, &tup.get_item(1)?)?,
            extract_str_key(py, &tup.get_item(2)?)?,
        ),
        ("c", 3) => Slot::Char(
            extract_str_key(py, &tup.get_item(1)?)?,
            extract_str_key(py, &tup.get_item(2)?)?,
        ),
        ("ca", 2) => Slot::CharAll(extract_str_key(py, &tup.get_item(1)?)?),
        ("a", 2) => Slot::CharAction(extract_str_key(py, &tup.get_item(1)?)?),
        ("e", 2) => Slot::CharExists(extract_str_key(py, &tup.get_item(1)?)?),
        _ => return Ok(None),
    };
    Ok(Some(slot))
}

#[pyclass(frozen, name = "KernelEngine")]
pub struct PyKernelEngine {
    bindings: KernelBindings,
    inner: Mutex<EngineState>,
}

impl PyKernelEngine {
    pub(crate) fn bindings(&self) -> &KernelBindings {
        &self.bindings
    }

    fn lock_state(&self) -> std::sync::MutexGuard<'_, EngineState> {
        self.inner.lock().expect("KernelEngine lock poisoned")
    }

    pub(crate) fn has_hooks(&self, name: &str) -> bool {
        let state = self.lock_state();
        match state.hooks.get(name) {
            None => false,
            Some(chain) => !chain.inputs.is_empty() || !chain.outputs.is_empty(),
        }
    }

    pub(crate) fn with_value_tracked<'py>(
        &self,
        py: Python<'py>,
        game: &Bound<'py, PyAny>,
        who: Option<&str>,
        key: &str,
        new_val: Value,
    ) -> PyResult<Bound<'py, PyAny>> {
        let bindings = &self.bindings;
        let clock = game.getattr(intern!(py, "clock"))?;
        let chars = game.getattr(intern!(py, "characters"))?;
        let data = game.getattr(intern!(py, "data"))?;
        let index = game.getattr(intern!(py, "index"))?;

        let in_native_rule = NATIVE_RULE_SLOTS.with(|s| !s.borrow().is_empty());
        let (new_chars, new_data, slot) = match who {
            None => {
                let updated_data = if let Ok(pm) = data.downcast::<PyPersistentMap>() {
                    let next_pm = pm.borrow().inner.insert(key, new_val);
                    wrap_persistent_map(py, next_pm)?.into_bound(py)
                } else {
                    let py_val = value_to_py(py, &new_val)?;
                    data.call_method1(intern!(py, "set"), (key, py_val))?
                };
                (chars, updated_data, Slot::Global(Arc::from(key)))
            }
            Some(w) => {
                let ch = chars.get_item(w)?;
                let ch_data = ch.getattr(intern!(py, "data"))?;
                let updated_ch_data = if let Ok(pm) = ch_data.downcast::<PyPersistentMap>() {
                    let next_pm = pm.borrow().inner.insert(key, new_val);
                    wrap_persistent_map(py, next_pm)?.into_bound(py)
                } else {
                    let py_val = value_to_py(py, &new_val)?;
                    ch_data.call_method1(intern!(py, "set"), (key, py_val))?
                };
                let new_ch = bindings.new_character(
                    py,
                    ch.getattr(intern!(py, "action"))?,
                    updated_ch_data,
                )?;
                let updated_chars = chars.call_method1(intern!(py, "set"), (w, new_ch))?;
                if !in_native_rule && bindings.has_data_only_frames(py)? {
                    bindings.record_data_only_chars(py, &chars, &updated_chars)?;
                }
                (
                    updated_chars,
                    data,
                    Slot::Char(Arc::from(w), Arc::from(key)),
                )
            }
        };

        let new_game = bindings.new_game_state(py, clock, new_chars, new_data, index.unbind())?;
        if !push_native_rule_slot(slot.clone()) && bindings.has_rule_frames(py)? {
            let py_slots = PyList::new(py, [slot_to_py(py, &slot)?])?;
            bindings.record_writes(py, game, &new_game, &py_slots)?;
        }
        Ok(new_game)
    }

    pub(crate) fn has_any_active_hooks(&self, names: &[&str]) -> bool {
        let state = self.lock_state();
        names.iter().any(|n| state.hooks.get(n).is_some())
    }

    pub(crate) fn read_boundary<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let ctx = self.bindings.context(py);
        let read_view = ctx.getattr(intern!(py, "read_view"))?;
        if !read_view.is_none() {
            read_view.call_method0(intern!(py, "mark_untracked"))?;
        }
        ctx.getattr(intern!(py, "boundary"))
    }

    fn is_effect_obj(&self, py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<bool> {
        let ec = &self.bindings.effect_classes;
        Ok(obj.is_instance(ec.state_change_cls.bind(py))?
            || obj.is_instance(ec.change_cls.bind(py))?
            || obj.is_instance(ec.interrupt_cls.bind(py))?
            || obj.is_instance(ec.add_character_cls.bind(py))?
            || obj.is_instance(ec.remove_character_cls.bind(py))?
            || obj.is_instance(self.bindings.notice_cls.bind(py))?)
    }

    fn tracked_obj<'py>(
        &self,
        py: Python<'py>,
        result: Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        if let Ok(nb) = result.downcast::<PyNativeEffectBatch>() {
            record_native_batch_for_resolve(nb.get());
            return Ok(result);
        }
        if !result.is_instance_of::<PyTuple>()
            || result.is_instance(self.bindings.changelist_cls.bind(py))?
        {
            return Ok(result);
        }
        let tup = result.downcast::<PyTuple>()?;
        if tup.is_empty() {
            return Ok(result);
        }
        let mut all_effects = true;
        for item in tup.iter() {
            if !self.is_effect_obj(py, &item)? {
                all_effects = false;
                break;
            }
        }
        if all_effects {
            return self.bindings.changelist_cls.bind(py).call1((&result,));
        }
        let mut mapped: Vec<PyObject> = Vec::with_capacity(tup.len());
        for item in tup.iter() {
            mapped.push(self.tracked_obj(py, item)?.unbind());
        }
        Ok(PyTuple::new(py, mapped)?.into_any())
    }

    fn mark_settled_only(&self, py: Python<'_>, result: &Bound<'_, PyAny>) -> PyResult<()> {
        if let Ok(nb) = result.downcast::<PyNativeEffectBatch>() {
            nb.get().mark_settled();
            return Ok(());
        }
        if result.is_instance_of::<PyTuple>() {
            if result.is_instance(self.bindings.changelist_cls.bind(py))? {
                let dict = result.getattr(intern!(py, "__dict__"))?;
                dict.set_item(intern!(py, "settled"), true)?;
                return Ok(());
            }
            let tup = result.downcast::<PyTuple>()?;
            for part in tup.iter() {
                self.mark_settled_only(py, &part)?;
            }
        }
        Ok(())
    }

    fn collect_settled_ids(
        &self,
        py: Python<'_>,
        result: &Bound<'_, PyAny>,
        out: &mut HashSet<usize>,
    ) -> PyResult<()> {
        if let Ok(nb) = result.downcast::<PyNativeEffectBatch>() {
            let b = nb.get();
            b.mark_settled();
            for item in b.py_effects() {
                out.insert(item.as_ptr() as usize);
            }
            if let Some(ref tup) = *b
                .materialized_cache()
                .lock()
                .expect("NativeEffectBatch materialized lock poisoned")
            {
                for item in tup.bind(py).iter() {
                    out.insert(item.as_ptr() as usize);
                }
            }
            return Ok(());
        }
        if self.is_effect_obj(py, result)? {
            out.insert(result.as_ptr() as usize);
            return Ok(());
        }
        if result.is_instance(self.bindings.changelist_cls.bind(py))? {
            let dict = result.getattr(intern!(py, "__dict__"))?;
            dict.set_item(intern!(py, "settled"), true)?;
        }
        if result.is_instance_of::<PyTuple>() {
            let tup = result.downcast::<PyTuple>()?;
            for part in tup.iter() {
                self.collect_settled_ids(py, &part, out)?;
            }
        }
        Ok(())
    }

    fn materialize_if_native_batch<'py>(
        &self,
        py: Python<'py>,
        val: Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        if let Ok(nb) = val.downcast::<PyNativeEffectBatch>() {
            let b = nb.get();
            b.mark_settled();
            let tup = b.materialize_tuple(py)?;
            return self.tracked_obj(py, tup.into_any());
        }
        Ok(val)
    }

    fn run_outputs_internal<'py>(
        &self,
        py: Python<'py>,
        outputs: &[(usize, u64)],
        result: Bound<'py, PyAny>,
        after_order: Option<usize>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let mut current = self.tracked_obj(py, result)?;
        for &(order, cb_id) in outputs {
            if after_order.is_none_or(|ao| order > ao) {
                let (native_fn, cb_obj) = {
                    let state = self.lock_state();
                    match &state.output_entries[cb_id as usize] {
                        PyOutputEntry::Host(fn_obj) => (None, fn_obj.clone_ref(py)),
                        PyOutputEntry::Native { func, fallback } => {
                            (Some(func.clone()), fallback.clone_ref(py))
                        }
                    }
                };
                let next_res = match native_fn {
                    Some(func) => match func(py, self, &current)? {
                        Some(obj) => {
                            self.lock_state().stats.native_output_hits += 1;
                            obj.into_bound(py)
                        }
                        None => {
                            let host_in = self.materialize_if_native_batch(py, current)?;
                            self.lock_state().stats.host_output_hits += 1;
                            cb_obj.bind(py).call1((host_in,))?
                        }
                    },
                    None => {
                        let host_in = self.materialize_if_native_batch(py, current)?;
                        self.lock_state().stats.host_output_hits += 1;
                        cb_obj.bind(py).call1((host_in,))?
                    }
                };
                current = self.tracked_obj(py, next_res)?;
            }
        }
        Ok(current)
    }

    fn call_body_internal<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        args: &Bound<'py, PyTuple>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let native_body_opt = {
            let state = self.lock_state();
            state
                .native_bodies
                .get(name)
                .map(|nb| (nb.func.clone(), nb.orig_body.clone_ref(py)))
        };
        if let Some((func, orig_body)) = native_body_opt {
            let cur_body = self.bindings.bodies.bind(py).get_item(name)?;
            if cur_body.is(orig_body.bind(py)) {
                if let Some(res) = func(py, self, args)? {
                    self.lock_state().stats.native_body_hits += 1;
                    return Ok(res.into_bound(py));
                }
            }
            return cur_body.call1(args);
        }
        let body = self.bindings.bodies.bind(py).get_item(name)?;
        body.call1(args)
    }

    pub(crate) fn send_internal<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        args: &Bound<'py, PyTuple>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.lock_state().stats.sends += 1;
        let chain_opt = { self.lock_state().hooks.get(name).cloned() };
        let Some(chain) = chain_opt else {
            let res = self.call_body_internal(py, name, args)?;
            return self.tracked_obj(py, res);
        };

        let mut cur_args: Bound<'py, PyTuple> = args.clone();
        for &(order, cb_id) in &chain.inputs {
            let (native_fn, cb_obj) = {
                let state = self.lock_state();
                match &state.input_entries[cb_id as usize] {
                    PyInputEntry::Host(fn_obj) => (None, fn_obj.clone_ref(py)),
                    PyInputEntry::Native { func, fallback } => {
                        (Some(func.clone()), fallback.clone_ref(py))
                    }
                }
            };

            let next_val = match native_fn {
                Some(func) => match func(py, self, &cur_args)? {
                    Some(obj) => {
                        self.lock_state().stats.native_input_hits += 1;
                        obj.into_bound(py)
                    }
                    None => {
                        self.lock_state().stats.host_input_hits += 1;
                        cb_obj.bind(py).call1(&cur_args)?
                    }
                },
                None => {
                    self.lock_state().stats.host_input_hits += 1;
                    cb_obj.bind(py).call1(&cur_args)?
                }
            };

            if next_val.is_instance(self.bindings.intercept_cls.bind(py))? {
                let val = next_val.getattr(intern!(py, "value"))?;
                return self.run_outputs_internal(py, &chain.outputs, val, Some(order));
            }
            cur_args = ensure_py_tuple(py, &next_val)?;
        }

        let body_res = self.call_body_internal(py, name, &cur_args)?;
        self.run_outputs_internal(py, &chain.outputs, body_res, None)
    }

    pub(crate) fn send_with_non_settle_guard<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        args: &Bound<'py, PyTuple>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.with_non_settle_action_guard(py, || self.send_internal(py, name, args))
    }

    fn with_non_settle_action_guard<'py, F>(
        &self,
        py: Python<'py>,
        f: F,
    ) -> PyResult<Bound<'py, PyAny>>
    where
        F: FnOnce() -> PyResult<Bound<'py, PyAny>>,
    {
        let ctx = self.bindings.context.bind(py);
        let phase_obj = ctx.getattr(intern!(py, "phase"))?;
        let phase: &str = phase_obj.extract()?;
        if phase != "settle" {
            let prev_action = ctx.getattr(intern!(py, "current_action"))?;
            let prev_window = ctx.getattr(intern!(py, "current_time_window"))?;
            let res = f();
            let restore_action = ctx.setattr(intern!(py, "current_action"), &prev_action);
            let restore_window = ctx.setattr(intern!(py, "current_time_window"), &prev_window);
            restore_action?;
            restore_window?;
            return res;
        }
        f()
    }

    fn resolve_internal<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        args: &Bound<'py, PyTuple>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let ctx = self.bindings.context.bind(py);
        let dead_obj = ctx.getattr(intern!(py, "dead"))?;
        if let Ok(dead_list) = dead_obj.downcast::<PyList>() {
            if !dead_list.is_empty() {
                ctx.setattr(intern!(py, "dead"), PyList::empty(py))?;
            }
        } else {
            ctx.setattr(intern!(py, "dead"), PyList::empty(py))?;
        }
        let batch_guard = ResolveBatchFrameGuard::enter();
        let result = self.send_internal(py, name, args)?;

        let dead_now = ctx.getattr(intern!(py, "dead"))?;
        let has_dead = if let Ok(dl) = dead_now.downcast::<PyList>() {
            !dl.is_empty()
        } else {
            dead_now.is_truthy()?
        };

        if !has_dead {
            self.mark_settled_only(py, &result)?;
            let tracked_batches = batch_guard.take_frame();
            let has_unsettled = tracked_batches
                .iter()
                .any(|(flag, _, _)| !flag.load(Ordering::Relaxed));
            if !has_unsettled {
                return Ok(result);
            }
            let mut final_ids: HashSet<usize> = HashSet::new();
            self.collect_settled_ids(py, &result, &mut final_ids)?;
            for (flag, mat_cache, label) in tracked_batches {
                if !flag.load(Ordering::Relaxed) {
                    let guard = mat_cache
                        .lock()
                        .expect("NativeEffectBatch materialized lock poisoned");
                    let Some(ref tup) = *guard else {
                        let msg = format!("{label} was returned and then dropped");
                        let exc = self.bindings.dropped_changes_cls.bind(py).call1((msg,))?;
                        return Err(PyErr::from_value(exc));
                    };
                    for item in tup.bind(py).iter() {
                        if !final_ids.contains(&(item.as_ptr() as usize)) {
                            let msg = format!("{} was returned and then dropped", item.repr()?);
                            let exc = self.bindings.dropped_changes_cls.bind(py).call1((msg,))?;
                            return Err(PyErr::from_value(exc));
                        }
                    }
                }
            }
            return Ok(result);
        }

        let mut final_ids: HashSet<usize> = HashSet::new();
        self.collect_settled_ids(py, &result, &mut final_ids)?;

        let tracked_batches = batch_guard.take_frame();
        for (flag, mat_cache, label) in tracked_batches {
            if !flag.load(Ordering::Relaxed) {
                let guard = mat_cache
                    .lock()
                    .expect("NativeEffectBatch materialized lock poisoned");
                let Some(ref tup) = *guard else {
                    let msg = format!("{label} was returned and then dropped");
                    let exc = self.bindings.dropped_changes_cls.bind(py).call1((msg,))?;
                    return Err(PyErr::from_value(exc));
                };
                for item in tup.bind(py).iter() {
                    if !final_ids.contains(&(item.as_ptr() as usize)) {
                        let msg = format!("{} was returned and then dropped", item.repr()?);
                        let exc = self.bindings.dropped_changes_cls.bind(py).call1((msg,))?;
                        return Err(PyErr::from_value(exc));
                    }
                }
            }
        }

        for items in dead_now.try_iter()? {
            let items = items?;
            for e in items.try_iter()? {
                let e = e?;
                if !final_ids.contains(&(e.as_ptr() as usize)) {
                    let msg = format!("{} was returned and then dropped", e.str()?);
                    let exc = self.bindings.dropped_changes_cls.bind(py).call1((msg,))?;
                    return Err(PyErr::from_value(exc));
                }
            }
        }
        Ok(result)
    }

    fn scheduler_is_synced(
        &self,
        py: Python<'_>,
        sched: &Bound<'_, PyAny>,
        game: &Bound<'_, PyAny>,
        ends: &Bound<'_, PyAny>,
    ) -> PyResult<bool> {
        let synced = sched.getattr(intern!(py, "_synced_state"))?;
        if !synced.is(game) {
            return Ok(false);
        }
        let ends_ref = sched.getattr(intern!(py, "_ends_ref"))?;
        if !ends_ref.is(ends) {
            return Ok(false);
        }
        let ends_len: usize = sched.getattr(intern!(py, "_ends_len"))?.extract()?;
        Ok(ends_len == ends.len()?)
    }

    fn scheduler_apply_delta_fast(
        &self,
        py: Python<'_>,
        sched: &Bound<'_, PyAny>,
        before: &Bound<'_, PyAny>,
        after: &Bound<'_, PyAny>,
        touched: &BTreeSet<Arc<str>>,
        needs_rebuild: bool,
        ends: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        if needs_rebuild || !self.scheduler_is_synced(py, sched, before, ends)? {
            sched.setattr(intern!(py, "_synced_state"), py.None())?;
            return Ok(());
        }
        if touched.is_empty() {
            sched.setattr(intern!(py, "_synced_state"), after)?;
            return Ok(());
        }
        let core_obj = sched.getattr(intern!(py, "_core"))?;
        if let Ok(core_cell) = core_obj.downcast::<PyActionSchedulerCore>() {
            let after_chars = after.getattr(intern!(py, "characters"))?;
            let mut core_mut = core_cell.borrow_mut();
            for who in touched {
                let ch = after_chars.call_method1(intern!(py, "get"), (who.as_ref(),))?;
                if ch.is_none() {
                    core_mut.inner.on_action_change(who.clone(), None);
                } else {
                    let act = ch.getattr(intern!(py, "action"))?;
                    let aid: String = act.getattr(intern!(py, "action_id"))?.extract()?;
                    let status = act.getattr(intern!(py, "status"))?;
                    let is_in_progress = status.is(self.bindings.status_in_progress.bind(py));
                    let end_time: i64 = if status.is(self.bindings.status_interrupted.bind(py)) {
                        let intr = act.getattr(intern!(py, "interrupted_at"))?;
                        if intr.is_none() {
                            act.getattr(intern!(py, "start"))?.extract::<i64>()?
                                + act.getattr(intern!(py, "duration"))?.extract::<i64>()?
                        } else {
                            intr.extract::<i64>()?
                        }
                    } else {
                        act.getattr(intern!(py, "start"))?.extract::<i64>()?
                            + act.getattr(intern!(py, "duration"))?.extract::<i64>()?
                    };
                    let end_settled: bool = act.getattr(intern!(py, "end_settled"))?.extract()?;
                    core_mut.inner.on_action_change(
                        who.clone(),
                        Some(ActionMeta::new(aid, end_time, end_settled, is_in_progress)),
                    );
                }
            }
            sched.setattr(intern!(py, "_synced_state"), after)?;
            return Ok(());
        }
        let py_touched = PySet::empty(py)?;
        for w in touched {
            py_touched.add(w.as_ref())?;
        }
        sched.call_method1(
            intern!(py, "apply_delta"),
            (before, after, py_touched, needs_rebuild, ends),
        )?;
        Ok(())
    }

    fn triggers_apply_delta_fast(
        &self,
        py: Python<'_>,
        triggers: &Bound<'_, PyAny>,
        before: &Bound<'_, PyAny>,
        after: &Bound<'_, PyAny>,
        changed_slots: &[Slot],
        roster_touched: &BTreeSet<Arc<str>>,
        needs_rebuild: bool,
    ) -> PyResult<()> {
        if needs_rebuild || !triggers.getattr(intern!(py, "_synced_state"))?.is(before) {
            triggers.setattr(intern!(py, "_synced_state"), py.None())?;
            return Ok(());
        }
        if changed_slots.is_empty() && roster_touched.is_empty() {
            triggers.setattr(intern!(py, "_synced_state"), after)?;
            return Ok(());
        }
        let use_core: bool = triggers.getattr(intern!(py, "_use_core"))?.extract()?;
        if use_core {
            let core_obj = triggers.getattr(intern!(py, "_core"))?;
            if let Ok(core_cell) = core_obj.downcast::<PyTriggerTrackerCore>() {
                let mut roster_changes: Vec<(Arc<str>, bool, bool)> =
                    Vec::with_capacity(roster_touched.len());
                if !roster_touched.is_empty() {
                    let before_chars = before.getattr(intern!(py, "characters"))?;
                    let after_chars = after.getattr(intern!(py, "characters"))?;
                    let ext_events = triggers.getattr(intern!(py, "_ext_order_events"))?;
                    let has_ext = ext_events.is_truthy()?;
                    for who in roster_touched {
                        let in_before = before_chars.contains(who.as_ref())?;
                        let in_after = after_chars.contains(who.as_ref())?;
                        roster_changes.push((who.clone(), in_before, in_after));
                        if in_after && has_ext {
                            for pair in ext_events.try_iter()? {
                                let pair = pair?;
                                let (idx, key_fn): (usize, Bound<'_, PyAny>) = pair.extract()?;
                                let raw_key = key_fn.call1((who.as_ref(),))?;
                                match core_obj.call_method1(
                                    intern!(py, "set_external_sort_key"),
                                    (idx, who.as_ref(), raw_key),
                                ) {
                                    Ok(_) => {}
                                    Err(err) if err.is_instance_of::<PyTypeError>(py) => {
                                        triggers.setattr(intern!(py, "_synced_state"), py.None())?;
                                        return Ok(());
                                    }
                                    Err(err) => return Err(err),
                                }
                            }
                        }
                    }
                }
                let apply_res = core_cell.borrow_mut().inner.apply_delta_with_roster(
                    changed_slots,
                    &roster_changes,
                    false,
                );
                if let Err(err) = apply_res {
                    let py_err = trigger_err_to_py(err);
                    if py_err.is_instance_of::<PyTypeError>(py) {
                        triggers.setattr(intern!(py, "_synced_state"), py.None())?;
                        return Ok(());
                    }
                    return Err(py_err);
                }
                triggers.setattr(intern!(py, "_synced_state"), after)?;
                return Ok(());
            }
        }
        let py_slots = PySet::empty(py)?;
        for s in changed_slots {
            py_slots.add(slot_to_py(py, s)?)?;
        }
        let py_roster = PySet::empty(py)?;
        for w in roster_touched {
            py_roster.add(w.as_ref())?;
        }
        triggers.call_method1(
            intern!(py, "apply_delta"),
            (before, after, py_slots, py_roster, needs_rebuild),
        )?;
        Ok(())
    }

    fn apply_effects_internal(
        &self,
        py: Python<'_>,
        effects: &Bound<'_, PyAny>,
        cause: &str,
    ) -> PyResult<()> {
        let has_apply_hooks = self.has_hooks(HOOK_APPLY_EFFECTS);
        let ctx = self.bindings.context.bind(py);
        if has_apply_hooks {
            let prev = ctx.getattr(intern!(py, "commit_cause"))?;
            ctx.setattr(intern!(py, "commit_cause"), cause)?;
            let args = PyTuple::new(py, [effects.clone().unbind()])?;
            let res = self.send_internal(py, HOOK_APPLY_EFFECTS, &args);
            ctx.setattr(intern!(py, "commit_cause"), prev)?;
            res?;
            return Ok(());
        }

        let is_empty_effects = if let Ok(tup) = effects.downcast::<PyTuple>() {
            tup.is_empty()
        } else if let Ok(nb) = effects.downcast::<PyNativeEffectBatch>() {
            nb.get().is_empty()
        } else {
            false
        };
        if is_empty_effects {
            self.lock_state().stats.apply_rounds += 1;
            return Ok(());
        }

        // Fast path: execute `kernel.ApplyEffects` directly in Rust without Python round-trip.
        let before = ctx.getattr(intern!(py, "state"))?;
        let prev_cause = ctx.getattr(intern!(py, "commit_cause"))?;
        ctx.setattr(intern!(py, "commit_cause"), "direct")?;
        let owners = self.bindings.owners(py)?;
        let run_res: PyResult<()> = (|| {
            let round =
                self.apply_round_core(py, before.clone(), effects, &owners, true, cause, true)?;
            let after = round.after;
            ctx.setattr(intern!(py, "state"), &after)?;
            let ends = self.bindings.ends(py)?;
            let sched = ctx.getattr(intern!(py, "scheduler"))?;
            self.scheduler_apply_delta_fast(
                py,
                &sched,
                &before,
                &after,
                &round.touched,
                round.needs_rebuild,
                &ends,
            )?;
            let triggers = ctx.getattr(intern!(py, "triggers"))?;
            self.triggers_apply_delta_fast(
                py,
                &triggers,
                &before,
                &after,
                &round.changed_slots,
                &round.roster_touched,
                round.trig_needs_rebuild,
            )?;

            if let Ok(nb) = effects.downcast::<PyNativeEffectBatch>() {
                if nb.get().has_notices_flag() {
                    let notice_cls = self.bindings.notice_cls.bind(py);
                    for item in nb.get().py_effects() {
                        let bound = item.bind(py);
                        if bound.is_instance(notice_cls)? {
                            let port_name_obj = bound
                                .getattr(intern!(py, "port"))?
                                .getattr(intern!(py, "name"))?;
                            let port_name: &str = port_name_obj.extract()?;
                            let n_args = ensure_py_tuple(py, &bound.getattr(intern!(py, "args"))?)?;
                            self.send_internal(py, port_name, &n_args)?;
                        }
                    }
                }
            } else if effects.is_truthy()? {
                let notice_cls = self.bindings.notice_cls.bind(py);
                for e in effects.try_iter()? {
                    let e = e?;
                    if e.is_instance(notice_cls)? {
                        let port_name_obj = e
                            .getattr(intern!(py, "port"))?
                            .getattr(intern!(py, "name"))?;
                        let port_name: &str = port_name_obj.extract()?;
                        let n_args = ensure_py_tuple(py, &e.getattr(intern!(py, "args"))?)?;
                        self.send_internal(py, port_name, &n_args)?;
                    }
                }
            }
            Ok(())
        })();
        let restore_res = ctx.setattr(intern!(py, "commit_cause"), prev_cause);
        restore_res?;
        run_res
    }

    pub(crate) fn preview_effects<'py>(
        &self,
        py: Python<'py>,
        game: Bound<'py, PyAny>,
        effects: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let owners = self.bindings.owners(py)?;
        let round = self.apply_round_core(py, game, effects, &owners, false, "direct", true)?;
        Ok(round.after)
    }

    fn set_action_internal(
        &self,
        py: Python<'_>,
        who: &Bound<'_, PyAny>,
        act: &Bound<'_, PyAny>,
        ends: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let ctx = self.bindings.context.bind(py);
        let before = ctx.getattr(intern!(py, "state"))?;
        let chars = before.getattr(intern!(py, "characters"))?;
        let orig_ch = chars.get_item(who)?;
        let new_ch = self
            .bindings
            .new_character(py, act.clone(), orig_ch.getattr(intern!(py, "data"))?)?;
        let new_chars = chars.call_method1(intern!(py, "set"), (who, new_ch))?;
        let after = self.bindings.new_game_state(
            py,
            before.getattr(intern!(py, "clock"))?,
            new_chars,
            before.getattr(intern!(py, "data"))?,
            before.getattr(intern!(py, "index"))?.unbind(),
        )?;
        ctx.setattr(intern!(py, "state"), &after)?;

        let sched = ctx.getattr(intern!(py, "scheduler"))?;
        if self.scheduler_is_synced(py, &sched, &before, ends)? {
            let core_obj = sched.getattr(intern!(py, "_core"))?;
            if let Ok(core_cell) = core_obj.downcast::<PyActionSchedulerCore>() {
                let who_s: &str = who.extract()?;
                let aid: String = act.getattr(intern!(py, "action_id"))?.extract()?;
                let status = act.getattr(intern!(py, "status"))?;
                let is_in_progress = status.is(self.bindings.status_in_progress.bind(py));
                let end_time: i64 = if status.is(self.bindings.status_interrupted.bind(py)) {
                    let intr = act.getattr(intern!(py, "interrupted_at"))?;
                    if intr.is_none() {
                        act.getattr(intern!(py, "start"))?.extract::<i64>()?
                            + act.getattr(intern!(py, "duration"))?.extract::<i64>()?
                    } else {
                        intr.extract::<i64>()?
                    }
                } else {
                    act.getattr(intern!(py, "start"))?.extract::<i64>()?
                        + act.getattr(intern!(py, "duration"))?.extract::<i64>()?
                };
                let end_settled: bool = act.getattr(intern!(py, "end_settled"))?.extract()?;
                core_cell.borrow_mut().inner.on_action_change(
                    who_s,
                    Some(ActionMeta::new(aid, end_time, end_settled, is_in_progress)),
                );
                sched.setattr(intern!(py, "_synced_state"), &after)?;
            } else {
                sched.call_method1(intern!(py, "on_action_change"), (&before, &after, who, act, ends))?;
            }
        } else {
            sched.setattr(intern!(py, "_synced_state"), py.None())?;
        }

        let triggers = ctx.getattr(intern!(py, "triggers"))?;
        if triggers.getattr(intern!(py, "_synced_state"))?.is(&before) {
            let use_core: bool = triggers.getattr(intern!(py, "_use_core"))?.extract()?;
            if use_core {
                let core_obj = triggers.getattr(intern!(py, "_core"))?;
                if let Ok(core_cell) = core_obj.downcast::<PyTriggerTrackerCore>() {
                    let who_s: &str = who.extract()?;
                    core_cell
                        .borrow_mut()
                        .inner
                        .on_action_change(who_s, true, true)
                        .map_err(trigger_err_to_py)?;
                    triggers.setattr(intern!(py, "_synced_state"), &after)?;
                    return Ok(());
                }
            }
            triggers.call_method1(intern!(py, "on_action_change"), (&before, &after, who))?;
        } else {
            triggers.setattr(intern!(py, "_synced_state"), py.None())?;
        }
        Ok(())
    }

    fn run_commit_maintainers_native<'py>(
        &self,
        py: Python<'py>,
        before: &Bound<'py, PyAny>,
        after: Bound<'py, PyAny>,
        changed_slots: &mut Vec<Slot>,
        roster_set: &BTreeSet<Arc<str>>,
        opts: MaintainerRunOptions<'_>,
    ) -> PyResult<(Bound<'py, PyAny>, bool, bool)> {
        let MaintainerRunOptions {
            mut needs_rebuild,
            mut trig_needs_rebuild,
            track_sched,
            track_writes,
            cause,
        } = opts;
        // Respect tests that patch `core._commit_hooks._router = None`.
        let commit_hooks_obj = self.bindings.commit_hooks.bind(py);
        let py_router = commit_hooks_obj.getattr(intern!(py, "_router"))?;
        if py_router.is_none() {
            let py_slots = PySet::empty(py)?;
            for s in changed_slots.iter() {
                py_slots.add(slot_to_py(py, s)?)?;
            }
            let py_roster = PySet::empty(py)?;
            for r in roster_set {
                py_roster.add(r.as_ref())?;
            }
            let kwargs = PyDict::new(py);
            kwargs.set_item("needs_rebuild", needs_rebuild)?;
            kwargs.set_item("trig_needs_rebuild", trig_needs_rebuild)?;
            kwargs.set_item("track_sched", track_sched)?;
            kwargs.set_item("track_writes", track_writes)?;
            kwargs.set_item("cause", cause)?;
            let res = self.bindings.transition_snapshot_py_fn.bind(py).call(
                (commit_hooks_obj, before, after, &py_slots, &py_roster),
                Some(&kwargs),
            )?;
            changed_slots.clear();
            for s in py_slots.iter() {
                if let Some(slot) = slot_from_py_tuple(py, &s)? {
                    changed_slots.push(slot);
                }
            }
            let tup = res.downcast::<PyTuple>()?;
            return Ok((
                tup.get_item(0)?,
                tup.get_item(1)?.extract::<bool>()?,
                tup.get_item(2)?.extract::<bool>()?,
            ));
        }

        if !trig_needs_rebuild {
            let state = self.lock_state();
            if !state.commit_router.has_loaded() {
                return Ok((after, needs_rebuild, trig_needs_rebuild));
            }
            let any_match = (!roster_set.is_empty() && state.commit_router.is_roster_watched())
                || changed_slots.iter().any(|slot| match slot {
                    Slot::Char(_, key) => state.commit_router.is_char_key_watched(key.as_ref()),
                    Slot::Global(key) | Slot::GlobalSub(key, _) => {
                        state.commit_router.is_global_key_watched(key.as_ref())
                    }
                    _ => false,
                });
            if !any_match {
                return Ok((after, needs_rebuild, trig_needs_rebuild));
            }
        } else {
            let has_loaded = { self.lock_state().commit_router.has_loaded() };
            if !has_loaded {
                return Ok((after, needs_rebuild, trig_needs_rebuild));
            }
        }

        // Build full delta key sets from Rust slots so matched maintainers see every changed key.
        let mut char_map: HashMap<Arc<str>, BTreeSet<Arc<str>>> = HashMap::new();
        let mut global_set: BTreeSet<Arc<str>> = BTreeSet::new();
        let mut full_roster: BTreeSet<Arc<str>> = roster_set.clone();

        for slot in changed_slots.iter() {
            match slot {
                Slot::Char(who, key) => {
                    char_map.entry(key.clone()).or_default().insert(who.clone());
                }
                Slot::Global(key) | Slot::GlobalSub(key, _) => {
                    global_set.insert(key.clone());
                }
                _ => {}
            }
        }

        if trig_needs_rebuild {
            let before_chars = before.getattr(intern!(py, "characters"))?;
            let after_chars = after.getattr(intern!(py, "characters"))?;
            if !before_chars.is(&after_chars) {
                for k in before_chars.try_iter()? {
                    let k = k?;
                    if !after_chars.contains(&k)? {
                        full_roster.insert(extract_str_key(py, &k)?);
                    }
                }
                for pair in after_chars.call_method0(intern!(py, "items"))?.try_iter()? {
                    let pair = pair?;
                    let (who_obj, after_c): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
                    let before_c = before_chars.call_method1(intern!(py, "get"), (&who_obj,))?;
                    if before_c.is_none() {
                        full_roster.insert(extract_str_key(py, &who_obj)?);
                        continue;
                    }
                    let bd = before_c.getattr(intern!(py, "data"))?;
                    let ad = after_c.getattr(intern!(py, "data"))?;
                    if bd.is(&ad) {
                        continue;
                    }
                    let who_arc = extract_str_key(py, &who_obj)?;
                    let diff_keys = self.bindings.diff_map_keys_fn.bind(py).call1((bd, ad))?;
                    for dk in diff_keys.try_iter()? {
                        let dk = dk?;
                        let key_arc = extract_str_key(py, &dk)?;
                        char_map.entry(key_arc).or_default().insert(who_arc.clone());
                    }
                }
            }
            let before_data = before.getattr(intern!(py, "data"))?;
            let after_data = after.getattr(intern!(py, "data"))?;
            if !before_data.is(&after_data) {
                let diff_keys = self
                    .bindings
                    .diff_map_keys_fn
                    .bind(py)
                    .call1((before_data, after_data))?;
                for dk in diff_keys.try_iter()? {
                    let dk = dk?;
                    global_set.insert(extract_str_key(py, &dk)?);
                }
            }
        }

        let matched_ids: Vec<u64> = {
            let state = self.lock_state();
            state.commit_router.match_host_ids(
                char_map.keys().map(|s| s.as_ref()),
                global_set.iter().map(|s| s.as_ref()),
                !full_roster.is_empty(),
            )
        };
        if matched_ids.is_empty() {
            return Ok((after, needs_rebuild, trig_needs_rebuild));
        }

        let mut py_delta: Option<Bound<'py, PyAny>> = None;
        let mut current = after;

        for cb_id in matched_ids {
            let (native_fn, fn_obj) = {
                let state = self.lock_state();
                match &state.maintainer_entries[cb_id as usize] {
                    PyMaintainerEntry::Host(f) => (None, f.clone_ref(py)),
                    PyMaintainerEntry::Native { func, fallback } => {
                        (Some(func.clone()), fallback.clone_ref(py))
                    }
                }
            };

            if let Some(func) = native_fn {
                let mut args = NativeMaintainerArgs {
                    before,
                    after: &current,
                    char_map: &char_map,
                    roster_set: &full_roster,
                    changed_slots,
                    track_writes: track_writes && !trig_needs_rebuild,
                };
                if let Some(next_obj) = func(py, self, &mut args)? {
                    self.lock_state().stats.native_maintainer_hits += 1;
                    current = next_obj.into_bound(py);
                    continue;
                }
            }

            let delta_ref = match &py_delta {
                Some(d) => d.clone(),
                None => {
                    let cdict = PyDict::new(py);
                    for (k, whos) in &char_map {
                        let fset = PyFrozenSet::new(
                            py,
                            whos.iter().map(|w| PyString::new(py, w.as_ref())),
                        )?;
                        cdict.set_item(k.as_ref(), fset)?;
                    }
                    let proxy = self.bindings.mapping_proxy_cls.bind(py).call1((cdict,))?;
                    let gset = PyFrozenSet::new(
                        py,
                        global_set.iter().map(|g| PyString::new(py, g.as_ref())),
                    )?;
                    let rset = PyFrozenSet::new(
                        py,
                        full_roster.iter().map(|r| PyString::new(py, r.as_ref())),
                    )?;
                    let d = self
                        .bindings
                        .commit_delta_cls
                        .bind(py)
                        .call1((proxy, gset, rset, cause))?;
                    py_delta = Some(d.clone());
                    d
                }
            };

            self.lock_state().stats.host_maintainer_hits += 1;
            let data_frame = if track_sched && !needs_rebuild {
                Some(
                    self.bindings
                        .begin_data_only_scope_fn
                        .bind(py)
                        .call1((current.getattr(intern!(py, "characters"))?,))?,
                )
            } else {
                None
            };
            let wframe = if track_writes && !trig_needs_rebuild {
                Some(
                    self.bindings
                        .begin_rule_writes_fn
                        .bind(py)
                        .call1((&current,))?,
                )
            } else {
                None
            };

            let call_res = fn_obj.bind(py).call1((before, &current, &delta_ref));
            if let Some(wf) = &wframe {
                self.bindings.end_rule_writes_fn.bind(py).call1((wf,))?;
            }
            if let Some(df) = &data_frame {
                self.bindings.end_data_only_scope_fn.bind(py).call1((df,))?;
            }
            let nxt = call_res?;
            if !nxt.is_instance(self.bindings.game_state_cls.bind(py))? {
                return Err(PyRuntimeError::new_err(format!(
                    "on_commit hook {} returned {}",
                    fn_obj.bind(py).repr()?,
                    nxt.repr()?
                )));
            }
            if !nxt
                .getattr(intern!(py, "clock"))?
                .eq(current.getattr(intern!(py, "clock"))?)?
            {
                return Err(PyRuntimeError::new_err(format!(
                    "on_commit hook {} changed the clock",
                    fn_obj.bind(py).repr()?
                )));
            }
            if let Some(df) = &data_frame {
                let cur_chars = current.getattr(intern!(py, "characters"))?;
                let nxt_chars = nxt.getattr(intern!(py, "characters"))?;
                if !nxt_chars.is(&cur_chars) {
                    let nxt_id = nxt_chars.as_ptr() as usize;
                    if !df.contains(nxt_id)? {
                        needs_rebuild = true;
                    }
                }
            }
            if let Some(wf) = &wframe {
                let nxt_id = nxt.as_ptr() as usize;
                let hit = wf.call_method1(intern!(py, "get"), (nxt_id,))?;
                if hit.is_none() {
                    trig_needs_rebuild = true;
                } else {
                    let node = hit.get_item(1)?;
                    let slots_list = self.bindings.collect_writes_fn.bind(py).call1((node,))?;
                    for s in slots_list.try_iter()? {
                        if let Some(slot) = slot_from_py_tuple(py, &s?)? {
                            changed_slots.push(slot);
                        }
                    }
                }
            }
            current = nxt;
        }

        Ok((current, needs_rebuild, trig_needs_rebuild))
    }

    fn apply_change_rule<'py>(
        &self,
        py: Python<'py>,
        cur_game: Bound<'py, PyAny>,
        key_str: &str,
        change_obj: Bound<'py, PyAny>,
        track: bool,
        collect_delta: bool,
        needs_rebuild: &mut bool,
        trig_needs_rebuild: &mut bool,
        changed_slots: &mut Vec<Slot>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let mut rule_name = String::with_capacity(6 + key_str.len());
        rule_name.push_str("apply ");
        rule_name.push_str(key_str);

        let native_body_opt = {
            let state = self.lock_state();
            if state.hooks.get(&rule_name).is_none() {
                state
                    .native_bodies
                    .get(&rule_name)
                    .map(|nb| (nb.func.clone(), nb.orig_body.clone_ref(py)))
            } else {
                None
            }
        };

        let rule_args = PyTuple::new(py, [cur_game.clone().unbind(), change_obj.unbind()])?;
        if let Some((func, orig_body)) = native_body_opt {
            let cur_body = self.bindings.bodies.bind(py).get_item(&rule_name)?;
            if cur_body.is(orig_body.bind(py)) {
                let slots_guard = NativeRuleSlotsGuard::enter();
                if let Some(res_obj) = func(py, self, &rule_args)? {
                    {
                        let mut st = self.lock_state();
                        st.stats.sends += 1;
                        st.stats.native_body_hits += 1;
                    }
                    let new_game = res_obj.into_bound(py);
                    if !new_game.is_instance(self.bindings.game_state_cls.bind(py))? {
                        return Err(PyRuntimeError::new_err(format!(
                            "{key_str}'s rule returned {}",
                            new_game.repr()?
                        )));
                    }
                    if collect_delta && !*trig_needs_rebuild {
                        changed_slots.extend(slots_guard.take());
                    }
                    return Ok(new_game);
                }
            }
        }

        let res = self.bindings.run_rule_all_fn.bind(py).call1((
            &cur_game,
            self.bindings.send_fn.bind(py),
            &rule_name,
            &rule_args,
            track && !*needs_rebuild,
            collect_delta && !*trig_needs_rebuild,
        ))?;
        let tup = res.downcast::<PyTuple>()?;
        let new_game = tup.get_item(0)?;
        let rebuilt = tup.get_item(1)?.extract::<bool>()?;
        let written = tup.get_item(2)?;
        if !new_game.is_instance(self.bindings.game_state_cls.bind(py))? {
            return Err(PyRuntimeError::new_err(format!(
                "{key_str}'s rule returned {}",
                new_game.repr()?
            )));
        }
        *needs_rebuild = *needs_rebuild || rebuilt;
        if collect_delta && !*trig_needs_rebuild {
            if written.is_none() {
                *trig_needs_rebuild = true;
            } else {
                for s in written.try_iter()? {
                    if let Some(slot) = slot_from_py_tuple(py, &s?)? {
                        changed_slots.push(slot);
                    }
                }
            }
        }
        Ok(new_game)
    }

    fn apply_py_effect_item<'py>(
        &self,
        py: Python<'py>,
        e: &Bound<'py, PyAny>,
        owners: &Bound<'py, PyAny>,
        batch: &mut RustCommitBatch<'py>,
        cur_game: &mut Bound<'py, PyAny>,
        touched: &mut BTreeSet<Arc<str>>,
        changed_slots: &mut Vec<Slot>,
        roster_touched: &mut BTreeSet<Arc<str>>,
        needs_rebuild: &mut bool,
        trig_needs_rebuild: &mut bool,
        track: bool,
        collect_delta: bool,
    ) -> PyResult<()> {
        let ec = &self.bindings.effect_classes;
        if e.is_instance(ec.state_change_cls.bind(py))? {
            let (who_arc, key_arc) =
                batch.apply_py_state_change(py, &self.bindings, e, owners)?;
            if collect_delta {
                match who_arc {
                    None => changed_slots.push(Slot::Global(key_arc)),
                    Some(w) => changed_slots.push(Slot::Char(w, key_arc)),
                }
            }
        } else if e.is_instance(ec.change_cls.bind(py))? {
            let key_obj = e.getattr(intern!(py, "key"))?;
            if !owners.contains(&key_obj)? {
                return Err(PyRuntimeError::new_err(format!(
                    "{} has no owner's rule",
                    key_obj.str()?
                )));
            }
            let key_str: String = key_obj.str()?.extract()?;
            let finished = std::mem::replace(batch, RustCommitBatch::new(py, cur_game.clone())?)
                .finish(py, &self.bindings, changed_slots, roster_touched)?;
            let next_game = self.apply_change_rule(
                py,
                finished,
                &key_str,
                e.clone(),
                track,
                collect_delta,
                needs_rebuild,
                trig_needs_rebuild,
                changed_slots,
            )?;
            *cur_game = next_game.clone();
            *batch = RustCommitBatch::new(py, next_game)?;
        } else if e.is_instance(ec.interrupt_cls.bind(py))? {
            let who_arc = extract_str_key(py, &e.getattr(intern!(py, "who"))?)?;
            if batch.apply_interrupt(py, &self.bindings, &who_arc)? {
                touched.insert(who_arc.clone());
                if track {
                    changed_slots.push(Slot::CharAction(who_arc));
                }
            }
        } else if e.is_instance(ec.add_character_cls.bind(py))? {
            let who_arc = extract_str_key(py, &e.getattr(intern!(py, "who"))?)?;
            let data_pm = extract_data_pm(py, &e.getattr(intern!(py, "data"))?)?;
            batch.apply_add_character(py, &self.bindings, &who_arc, data_pm)?;
            touched.insert(who_arc.clone());
            if collect_delta {
                roster_touched.insert(who_arc);
            }
        } else if e.is_instance(ec.remove_character_cls.bind(py))? {
            let who_arc = extract_str_key(py, &e.getattr(intern!(py, "who"))?)?;
            batch.apply_remove_character(&who_arc)?;
            touched.insert(who_arc.clone());
            if collect_delta {
                roster_touched.insert(who_arc);
            }
        }
        Ok(())
    }

    fn apply_round_core<'py>(
        &self,
        py: Python<'py>,
        game: Bound<'py, PyAny>,
        effects: &Bound<'py, PyAny>,
        owners: &Bound<'py, PyAny>,
        track: bool,
        cause: &str,
        skip_unwatched_slots: bool,
    ) -> PyResult<NativeApplyRoundResult<'py>> {
        let _ = CommitCause::parse(cause).map_err(state_err_to_py)?;
        self.lock_state().stats.apply_rounds += 1;

        let empty_effects = if let Ok(nb) = effects.downcast::<PyNativeEffectBatch>() {
            nb.get().is_empty()
        } else if let Ok(tup) = effects.downcast::<PyTuple>() {
            tup.is_empty()
        } else {
            !effects.is_truthy()?
        };
        if empty_effects {
            return Ok(NativeApplyRoundResult {
                after: game,
                touched: BTreeSet::new(),
                needs_rebuild: false,
                changed_slots: Vec::new(),
                roster_touched: BTreeSet::new(),
                trig_needs_rebuild: false,
            });
        }

        let round_before = game.clone();
        let commit_hooks_obj = self.bindings.commit_hooks.bind(py);
        let py_router_is_none = commit_hooks_obj.getattr(intern!(py, "_router"))?.is_none();
        let has_maintainers = if py_router_is_none {
            commit_hooks_obj
                .call_method0(intern!(py, "has_loaded"))?
                .extract::<bool>()?
        } else {
            self.lock_state().commit_router.has_loaded()
        };
        let collect_delta = track || has_maintainers;

        let mut cur_game = game;
        let mut batch = RustCommitBatch::new(py, cur_game.clone())?;
        let mut touched: BTreeSet<Arc<str>> = BTreeSet::new();
        let mut changed_slots: Vec<Slot> = Vec::new();
        let mut roster_touched: BTreeSet<Arc<str>> = BTreeSet::new();
        let mut needs_rebuild = false;
        let mut trig_needs_rebuild = false;

        if let Ok(nb) = effects.downcast::<PyNativeEffectBatch>() {
            let nb_ref = nb.get();
            for item in nb_ref.py_effects() {
                self.apply_py_effect_item(
                    py,
                    item.bind(py),
                    owners,
                    &mut batch,
                    &mut cur_game,
                    &mut touched,
                    &mut changed_slots,
                    &mut roster_touched,
                    &mut needs_rebuild,
                    &mut trig_needs_rebuild,
                    track,
                    collect_delta,
                )?;
            }
            // Only skip unwatched `Slot::Char` pushes when NO maintainer can possibly match this batch,
            // guaranteeing that any matched maintainer still receives the complete CommitDelta.
            let batch_has_no_maintainer_hit = if skip_unwatched_slots
                && collect_delta
                && !py_router_is_none
                && nb_ref.py_effects().is_empty()
                && !self.bindings.has_rule_frames(py)?
            {
                let state = self.lock_state();
                if !state.commit_router.has_loaded() {
                    true
                } else {
                    !nb_ref.effects().iter().any(|eff| match eff {
                        Effect::StateChange { who: Some(_), key, .. } => {
                            state.commit_router.is_char_key_watched(key.as_ref())
                        }
                        Effect::StateChange { who: None, key, .. } => {
                            state.commit_router.is_global_key_watched(key.as_ref())
                        }
                        Effect::Change(_) => true,
                        Effect::AddCharacter { .. } | Effect::RemoveCharacter { .. } => {
                            state.commit_router.is_roster_watched()
                        }
                        Effect::Interrupt { .. } | Effect::Notice { .. } => false,
                    })
                }
            } else {
                false
            };
            let trig_core_for_filter: Option<Bound<'py, PyTriggerTrackerCore>> =
                if batch_has_no_maintainer_hit {
                    let triggers = self.bindings.context.bind(py).getattr(intern!(py, "triggers"))?;
                    if triggers.getattr(intern!(py, "_synced_state"))?.is(&round_before) {
                        if triggers.getattr(intern!(py, "_use_core"))?.extract::<bool>()? {
                            triggers
                                .getattr(intern!(py, "_core"))?
                                .downcast::<PyTriggerTrackerCore>()
                                .ok()
                                .filter(|c| !c.borrow().inner.has_char_all_subs())
                                .cloned()
                        } else {
                            None
                        }
                    } else {
                        None
                    }
                } else {
                    None
                };
            let can_filter_char_slots =
                batch_has_no_maintainer_hit && (!track || trig_core_for_filter.is_some());
            // Map key -> whether `Slot::Char(_, key)` must be recorded in `changed_slots`.
            let mut char_key_watched_cache: HashMap<&str, bool> = HashMap::new();
            let mut unowned_keys_cache: HashSet<&str> = HashSet::new();
            let owners_empty = !owners.is_truthy()?;
            for eff in nb_ref.effects() {
                match eff {
                    Effect::StateChange { who, key, old, new } => {
                        if !owners_empty && !unowned_keys_cache.contains(key.as_ref()) {
                            if owners.contains(key.as_ref())? {
                                return Err(PyRuntimeError::new_err(format!(
                                    "{key} changes only by its owner's rule"
                                )));
                            }
                            unowned_keys_cache.insert(key.as_ref());
                        }
                        batch.apply_native_state_change(
                            py,
                            &self.bindings,
                            who.as_ref(),
                            key,
                            old,
                            new,
                        )?;
                        if collect_delta {
                            match who {
                                None => changed_slots.push(Slot::Global(key.clone())),
                                Some(w) => {
                                    let push_slot = if !can_filter_char_slots {
                                        true
                                    } else if let Some(&w_flag) =
                                        char_key_watched_cache.get(key.as_ref())
                                    {
                                        w_flag
                                    } else {
                                        let in_router = self
                                            .lock_state()
                                            .commit_router
                                            .is_char_key_watched(key.as_ref());
                                        let in_trig = trig_core_for_filter.as_ref().is_some_and(
                                            |c| c.borrow().inner.is_char_key_watched(key.as_ref()),
                                        );
                                        let flag = in_router || in_trig;
                                        char_key_watched_cache.insert(key.as_ref(), flag);
                                        flag
                                    };
                                    if push_slot {
                                        changed_slots.push(Slot::Char(w.clone(), key.clone()));
                                    }
                                }
                            }
                        }
                    }
                    Effect::Change(ChangePayload { key, .. }) => {
                        if !owners.contains(key.as_ref())? {
                            return Err(PyRuntimeError::new_err(format!(
                                "{key} has no owner's rule"
                            )));
                        }
                        let py_change = nb_ref.classes().effect_to_py(py, eff)?.into_bound(py);
                        let finished = std::mem::replace(
                            &mut batch,
                            RustCommitBatch::new(py, cur_game.clone())?,
                        )
                        .finish(py, &self.bindings, &changed_slots, &roster_touched)?;
                        let next_game = self.apply_change_rule(
                            py,
                            finished,
                            key.as_ref(),
                            py_change,
                            track,
                            collect_delta,
                            &mut needs_rebuild,
                            &mut trig_needs_rebuild,
                            &mut changed_slots,
                        )?;
                        cur_game = next_game.clone();
                        batch = RustCommitBatch::new(py, next_game)?;
                    }
                    Effect::Interrupt { who } => {
                        if batch.apply_interrupt(py, &self.bindings, who)? {
                            touched.insert(who.clone());
                            if track {
                                changed_slots.push(Slot::CharAction(who.clone()));
                            }
                        }
                    }
                    Effect::AddCharacter { who, data } => {
                        batch.apply_add_character(py, &self.bindings, who, data.clone())?;
                        touched.insert(who.clone());
                        if collect_delta {
                            roster_touched.insert(who.clone());
                        }
                    }
                    Effect::RemoveCharacter { who } => {
                        batch.apply_remove_character(who)?;
                        touched.insert(who.clone());
                        if collect_delta {
                            roster_touched.insert(who.clone());
                        }
                    }
                    Effect::Notice { .. } => {}
                }
            }
        } else {
            for e in effects.try_iter()? {
                let e = e?;
                self.apply_py_effect_item(
                    py,
                    &e,
                    owners,
                    &mut batch,
                    &mut cur_game,
                    &mut touched,
                    &mut changed_slots,
                    &mut roster_touched,
                    &mut needs_rebuild,
                    &mut trig_needs_rebuild,
                    track,
                    collect_delta,
                )?;
            }
        }

        let after = batch.finish(py, &self.bindings, &changed_slots, &roster_touched)?;
        let (final_after, final_needs_rebuild, final_trig_rebuild) =
            self.run_commit_maintainers_native(
                py,
                &round_before,
                after,
                &mut changed_slots,
                &roster_touched,
                MaintainerRunOptions {
                    needs_rebuild,
                    trig_needs_rebuild,
                    track_sched: track,
                    track_writes: track,
                    cause,
                },
            )?;
        Ok(NativeApplyRoundResult {
            after: final_after,
            touched,
            needs_rebuild: final_needs_rebuild,
            changed_slots,
            roster_touched,
            trig_needs_rebuild: final_trig_rebuild,
        })
    }

    fn triggers_is_synced(
        &self,
        py: Python<'_>,
        triggers: &Bound<'_, PyAny>,
        game: &Bound<'_, PyAny>,
        events: &Bound<'_, PyAny>,
    ) -> PyResult<bool> {
        if !triggers.getattr(intern!(py, "_synced_state"))?.is(game) {
            return Ok(false);
        }
        let snap = triggers.getattr(intern!(py, "_events_snapshot"))?;
        let snap_tup = snap.downcast::<PyTuple>()?;
        let ev_list = events.downcast::<PyList>()?;
        if snap_tup.len() != ev_list.len() {
            return Ok(false);
        }
        for i in 0..snap_tup.len() {
            let a = snap_tup.get_item(i)?;
            let b = ev_list.get_item(i)?;
            if !a.is(&b) && !a.eq(&b)? {
                return Ok(false);
            }
        }
        Ok(true)
    }

    fn eval_trigger_native_or_py<'py>(
        &self,
        py: Python<'py>,
        spec: &Bound<'py, PyAny>,
        spec_name: &str,
        who: Option<&str>,
        game: &Bound<'py, PyAny>,
    ) -> PyResult<(Option<PyObject>, Option<Vec<Slot>>, Option<Bound<'py, PyAny>>)> {
        let trigger_hook = format!("{spec_name}.trigger");
        if !self.has_hooks(&trigger_hook) {
            let native_trig = {
                let state = self.lock_state();
                state
                    .native_triggers
                    .get(spec_name)
                    .map(|nt| (nt.func.clone(), nt.orig_trigger.clone_ref(py)))
            };
            if let Some((func, orig_trig)) = native_trig {
                let cur_body = self.bindings.bodies.bind(py).get_item(&trigger_hook)?;
                if cur_body.is(orig_trig.bind(py)) {
                    if let Some((data_opt, reads)) = func(py, self, game, who)? {
                        self.lock_state().stats.native_trigger_hits += 1;
                        return Ok((data_opt, Some(reads), None));
                    }
                }
            }
        }
        let who_py: PyObject = match who {
            Some(w) => PyString::new(py, w).into_any().unbind(),
            None => py.None(),
        };
        let pair = self
            .bindings
            .eval_trigger_check_fn
            .bind(py)
            .call1((spec, who_py, game))?;
        let tup = pair.downcast::<PyTuple>()?;
        let data_obj = tup.get_item(0)?;
        let reads_obj = tup.get_item(1)?;
        let data_opt = if data_obj.is_none() {
            None
        } else {
            Some(data_obj.unbind())
        };
        Ok((data_opt, None, Some(reads_obj)))
    }

    fn fire_event_internal(&self, py: Python<'_>) -> PyResult<bool> {
        let core_mod = self.bindings.core_module.bind(py);
        let cur_fire = core_mod.getattr(intern!(py, "_fire_event"))?;
        if !cur_fire.is(self.bindings.orig_fire_event.bind(py)) {
            return cur_fire.call0()?.extract::<bool>();
        }
        let events = core_mod.getattr(intern!(py, "_events"))?;
        if !events.is_truthy()? {
            return Ok(false);
        }

        let ctx = self.bindings.context.bind(py);
        let game = ctx.getattr(intern!(py, "state"))?;
        let event_specs = self.bindings.event_specs(py)?;
        let triggers = ctx.getattr(intern!(py, "triggers"))?;

        // Fast path: drive Rust TriggerTrackerCore directly when synced and using core.
        let use_core: bool = triggers.getattr(intern!(py, "_use_core"))?.extract()?;
        let found_fast = if use_core {
            let synced = self.triggers_is_synced(py, &triggers, &game, &events)?;
            let still_core = if !synced {
                triggers.call_method1(intern!(py, "rebuild"), (&game, &events, &event_specs))?;
                triggers.getattr(intern!(py, "_use_core"))?.extract::<bool>()?
            } else {
                true
            };
            if still_core {
                let core_obj = triggers.getattr(intern!(py, "_core"))?;
                if let Ok(core_cell) = core_obj.downcast::<PyTriggerTrackerCore>() {
                    let first_cid = {
                        let mut guard = core_cell.borrow_mut();
                        guard.inner.enqueue_always().map_err(trigger_err_to_py)?;
                        guard.inner.pop_candidate()
                    };
                    if let Some(mut cid) = first_cid {
                        let specs_tup = triggers.getattr(intern!(py, "_specs"))?;
                        let mut fired: Option<(CheckId, Bound<'_, PyAny>, PyObject)> = None;
                        loop {
                            let spec = specs_tup.get_item(cid.event_idx)?;
                            let spec_name_obj = spec.getattr(intern!(py, "name"))?;
                            let spec_name: &str = spec_name_obj.extract()?;
                            let (data_opt, rust_reads_opt, py_reads_opt) = self
                                .eval_trigger_native_or_py(
                                    py,
                                    &spec,
                                    spec_name,
                                    cid.who.as_deref(),
                                    &game,
                                )?;
                            if let Some(rust_reads) = rust_reads_opt {
                                core_cell
                                    .borrow_mut()
                                    .inner
                                    .update_deps(cid.clone(), rust_reads)
                                    .map_err(trigger_err_to_py)?;
                            } else if let Some(py_reads) = py_reads_opt {
                                let who_opt = cid.who.as_deref().map(str::to_string);
                                core_obj.call_method1(
                                    intern!(py, "update_deps"),
                                    (cid.event_idx, who_opt, py_reads),
                                )?;
                            }
                            if let Some(data) = data_opt {
                                fired = Some((cid, spec, data));
                                break;
                            }
                            match core_cell.borrow_mut().inner.pop_candidate() {
                                Some(next) => cid = next,
                                None => break,
                            }
                        }
                        Some(fired)
                    } else {
                        Some(None)
                    }
                } else {
                    None
                }
            } else {
                None
            }
        } else {
            None
        };

        let (check_id, spec, data) = match found_fast {
            Some(None) => return Ok(false),
            Some(Some((cid, spec, data))) => {
                let who_obj: PyObject = match &cid.who {
                    Some(w) => PyString::new(py, w.as_ref()).into_any().unbind(),
                    None => py.None(),
                };
                let py_cid = PyTuple::new(
                    py,
                    [
                        cid.event_idx.into_pyobject(py)?.into_any().unbind(),
                        who_obj,
                    ],
                )?
                .into_any();
                (py_cid, spec, data.into_bound(py))
            }
            None => {
                let found = triggers.call_method1(
                    intern!(py, "next_firing"),
                    (
                        &game,
                        &events,
                        &event_specs,
                        self.bindings.eval_trigger_check_fn.bind(py),
                    ),
                )?;
                if found.is_none() {
                    return Ok(false);
                }
                let tup = found.downcast::<PyTuple>()?;
                (tup.get_item(0)?, tup.get_item(1)?, tup.get_item(2)?)
            }
        };

        let spec_name_obj = spec.getattr(intern!(py, "name"))?;
        let spec_name: &str = spec_name_obj.extract()?;
        let ev_args = PyTuple::new(py, [data.clone().unbind()])?;
        let effs = self.resolve_internal(py, spec_name, &ev_args)?;
        self.apply_effects_internal(py, &effs, "event")?;

        let post_game = ctx.getattr(intern!(py, "state"))?;
        let scope_obj = spec.getattr(intern!(py, "scope"))?;
        let scope: &str = scope_obj.extract()?;
        let who_obj = check_id.get_item(1)?;
        if scope == "per-protagonist"
            && !post_game
                .getattr(intern!(py, "characters"))?
                .contains(&who_obj)?
        {
            return Ok(true);
        }
        let who_str_opt: Option<String> = if who_obj.is_none() {
            None
        } else {
            Some(who_obj.extract::<String>()?)
        };
        let (post_data_opt, post_rust_reads, post_py_reads) = self.eval_trigger_native_or_py(
            py,
            &spec,
            spec_name,
            who_str_opt.as_deref(),
            &post_game,
        )?;
        let post_data = match post_data_opt {
            Some(d) => d.into_bound(py),
            None => py.None().into_bound(py),
        };
        if post_data.eq(&data)? {
            let msg = format!("{spec_name} for {} is still true", data.str()?);
            let exc = self.bindings.event_still_true_cls.bind(py).call1((msg,))?;
            return Err(PyErr::from_value(exc));
        }
        if let Some(rust_reads) = post_rust_reads {
            if triggers.getattr(intern!(py, "_synced_state"))?.is(&post_game) {
                let use_core_now: bool = triggers.getattr(intern!(py, "_use_core"))?.extract()?;
                if use_core_now {
                    if let Ok(core_cell) = triggers
                        .getattr(intern!(py, "_core"))?
                        .downcast::<PyTriggerTrackerCore>()
                    {
                        let event_idx: usize = check_id.get_item(0)?.extract()?;
                        let cid = CheckId {
                            event_idx,
                            who: who_str_opt.map(Arc::from),
                        };
                        core_cell
                            .borrow_mut()
                            .inner
                            .after_fire(cid, !post_data.is_none(), rust_reads)
                            .map_err(trigger_err_to_py)?;
                        return Ok(true);
                    }
                }
            }
            let py_reads = PySet::empty(py)?;
            for s in rust_reads {
                py_reads.add(slot_to_py(py, &s)?)?;
            }
            triggers.call_method1(
                intern!(py, "after_fire"),
                (&check_id, &spec, &post_game, &post_data, &py_reads),
            )?;
        } else if let Some(py_reads) = post_py_reads {
            triggers.call_method1(
                intern!(py, "after_fire"),
                (&check_id, &spec, &post_game, &post_data, &py_reads),
            )?;
        }
        Ok(true)
    }

    fn scheduler_peek_ready_end(
        &self,
        py: Python<'_>,
        sched: &Bound<'_, PyAny>,
        game: &Bound<'_, PyAny>,
        ends: &Bound<'_, PyAny>,
    ) -> PyResult<Option<String>> {
        if self.scheduler_is_synced(py, sched, game, ends)? {
            let core_obj = sched.getattr(intern!(py, "_core"))?;
            if let Ok(core_cell) = core_obj.downcast::<PyActionSchedulerCore>() {
                return Ok(core_cell
                    .borrow_mut()
                    .inner
                    .peek_ready_end()
                    .map(|s| s.to_string()));
            }
        }
        let res = sched.call_method1(intern!(py, "peek_ready_end"), (game, ends))?;
        if res.is_none() {
            Ok(None)
        } else {
            Ok(Some(res.extract()?))
        }
    }

    fn scheduler_peek_ready_pick(
        &self,
        py: Python<'_>,
        sched: &Bound<'_, PyAny>,
        game: &Bound<'_, PyAny>,
        ends: &Bound<'_, PyAny>,
    ) -> PyResult<Option<String>> {
        if self.scheduler_is_synced(py, sched, game, ends)? {
            let core_obj = sched.getattr(intern!(py, "_core"))?;
            if let Ok(core_cell) = core_obj.downcast::<PyActionSchedulerCore>() {
                return Ok(core_cell
                    .borrow_mut()
                    .inner
                    .peek_ready_pick()
                    .map(|s| s.to_string()));
            }
        }
        let res = sched.call_method1(intern!(py, "peek_ready_pick"), (game, ends))?;
        if res.is_none() {
            Ok(None)
        } else {
            Ok(Some(res.extract()?))
        }
    }

    fn scheduler_next_end(
        &self,
        py: Python<'_>,
        sched: &Bound<'_, PyAny>,
        game: &Bound<'_, PyAny>,
        ends: &Bound<'_, PyAny>,
    ) -> PyResult<i64> {
        if self.scheduler_is_synced(py, sched, game, ends)? {
            let core_obj = sched.getattr(intern!(py, "_core"))?;
            if let Ok(core_cell) = core_obj.downcast::<PyActionSchedulerCore>() {
                return core_cell
                    .borrow_mut()
                    .inner
                    .next_end()
                    .ok_or_else(|| PyValueError::new_err("min() iterable argument is empty"));
            }
        }
        sched
            .call_method1(intern!(py, "next_end"), (game, ends))?
            .extract()
    }

    fn end_one_internal(&self, py: Python<'_>, ends: &Bound<'_, PyAny>) -> PyResult<bool> {
        let ctx = self.bindings.context.bind(py);
        let game = ctx.getattr(intern!(py, "state"))?;
        let sched = ctx.getattr(intern!(py, "scheduler"))?;
        let Some(ready_who_str) = self.scheduler_peek_ready_end(py, &sched, &game, ends)? else {
            return Ok(false);
        };
        let ready_who = PyString::new(py, &ready_who_str).into_any();
        let orig_act = game
            .getattr(intern!(py, "characters"))?
            .get_item(&ready_who)?
            .getattr(intern!(py, "action"))?;
        let is_interrupted = orig_act
            .getattr(intern!(py, "status"))?
            .is(self.bindings.status_interrupted.bind(py));
        let who_field = orig_act.getattr(intern!(py, "who"))?;
        let aid_field = orig_act.getattr(intern!(py, "action_id"))?;
        let data_field = orig_act.getattr(intern!(py, "action_data"))?;
        let start_val: i64 = orig_act.getattr(intern!(py, "start"))?.extract()?;
        let dur_val: i64 = orig_act.getattr(intern!(py, "duration"))?.extract()?;
        let intr_at = orig_act.getattr(intern!(py, "interrupted_at"))?;
        let act = if is_interrupted {
            orig_act.clone()
        } else {
            self.bindings.new_action(
                py,
                who_field.clone(),
                aid_field.clone(),
                data_field.clone(),
                start_val,
                dur_val,
                self.bindings.status_finished.bind(py).clone(),
                py.None().into_bound(py),
                orig_act.getattr(intern!(py, "end_settled"))?.extract::<bool>()?,
            )?
        };
        ctx.setattr(intern!(py, "current_action"), &act)?;
        let res = (|| -> PyResult<()> {
            let args = PyTuple::new(py, [act.clone().unbind()])?;
            let effects = self.resolve_internal(py, HOOK_END_ACTION, &args)?;
            let settled_status = if is_interrupted {
                self.bindings.status_interrupted.bind(py).clone()
            } else {
                self.bindings.status_finished.bind(py).clone()
            };
            let settled = self.bindings.new_action(
                py,
                who_field,
                aid_field,
                data_field,
                start_val,
                dur_val,
                settled_status,
                if is_interrupted {
                    intr_at
                } else {
                    py.None().into_bound(py)
                },
                true,
            )?;
            self.set_action_internal(py, &ready_who, &settled, ends)?;
            self.apply_effects_internal(py, &effects, "action_end")
        })();
        ctx.setattr(intern!(py, "current_action"), py.None())?;
        res?;
        Ok(true)
    }

    fn finished_no_end_fast<'py>(
        &self,
        py: Python<'py>,
        game: &Bound<'py, PyAny>,
        who: &Bound<'py, PyAny>,
        ends: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        let chars = game.getattr(intern!(py, "characters"))?;
        let ch = chars.call_method1(intern!(py, "get"), (who,))?;
        if ch.is_none() {
            return Ok(None);
        }
        let act = ch.getattr(intern!(py, "action"))?;
        if !act
            .getattr(intern!(py, "status"))?
            .is(self.bindings.status_in_progress.bind(py))
        {
            return Ok(None);
        }
        let aid = act.getattr(intern!(py, "action_id"))?;
        if ends.contains(&aid)? {
            return Ok(None);
        }
        let start: i64 = act.getattr(intern!(py, "start"))?.extract()?;
        let duration: i64 = act.getattr(intern!(py, "duration"))?.extract()?;
        let clock: i64 = game.getattr(intern!(py, "clock"))?.extract()?;
        if start + duration > clock {
            return Ok(None);
        }
        let done = self.bindings.new_action(
            py,
            act.getattr(intern!(py, "who"))?,
            aid,
            act.getattr(intern!(py, "action_data"))?,
            start,
            duration,
            self.bindings.status_finished.bind(py).clone(),
            py.None().into_bound(py),
            true,
        )?;
        Ok(Some(done))
    }

    fn on_clock_change_fast<'py>(
        &self,
        py: Python<'py>,
        sched: &Bound<'py, PyAny>,
        before_elapse: &Bound<'py, PyAny>,
        after_clock: &Bound<'py, PyAny>,
        clamped_end: i64,
        ends: &Bound<'py, PyAny>,
    ) -> PyResult<(Bound<'py, PyAny>, Vec<Arc<str>>)> {
        if self.scheduler_is_synced(py, sched, before_elapse, ends)? {
            let prev_clock: i64 = sched.getattr(intern!(py, "_clock"))?.extract()?;
            if clamped_end >= prev_clock {
                let core_obj = sched.getattr(intern!(py, "_core"))?;
                if let Ok(core_cell) = core_obj.downcast::<PyActionSchedulerCore>() {
                    sched.setattr(intern!(py, "_clock"), clamped_end)?;
                    let expired = core_cell.borrow_mut().inner.on_clock_change(clamped_end);
                    let final_state = if expired.is_empty() {
                        after_clock.clone()
                    } else {
                        let chars = after_clock.getattr(intern!(py, "characters"))?;
                        let mut_chars = chars.call_method0(intern!(py, "mutate"))?;
                        for who in &expired {
                            let ch = chars.get_item(who.as_ref())?;
                            let act = ch.getattr(intern!(py, "action"))?;
                            let done_act = self.bindings.new_action(
                                py,
                                act.getattr(intern!(py, "who"))?,
                                act.getattr(intern!(py, "action_id"))?,
                                act.getattr(intern!(py, "action_data"))?,
                                act.getattr(intern!(py, "start"))?.extract()?,
                                act.getattr(intern!(py, "duration"))?.extract()?,
                                self.bindings.status_finished.bind(py).clone(),
                                py.None().into_bound(py),
                                true,
                            )?;
                            let new_ch = self.bindings.new_character(
                                py,
                                done_act,
                                ch.getattr(intern!(py, "data"))?,
                            )?;
                            mut_chars.set_item(who.as_ref(), new_ch)?;
                        }
                        let new_chars = mut_chars.call_method0(intern!(py, "finish"))?;
                        self.bindings.new_game_state(
                            py,
                            clamped_end.into_pyobject(py)?.into_any(),
                            new_chars,
                            after_clock.getattr(intern!(py, "data"))?,
                            after_clock.getattr(intern!(py, "index"))?.unbind(),
                        )?
                    };
                    sched.setattr(intern!(py, "_synced_state"), &final_state)?;
                    return Ok((final_state, expired));
                }
            }
        }
        let clock_pair = sched.call_method1(
            intern!(py, "on_clock_change"),
            (before_elapse, after_clock, ends),
        )?;
        let clock_tup = clock_pair.downcast::<PyTuple>()?;
        let new_state = clock_tup.get_item(0)?;
        let expired_py = clock_tup.get_item(1)?;
        let mut expired = Vec::new();
        for w in expired_py.try_iter()? {
            expired.push(extract_str_key(py, &w?)?);
        }
        Ok((new_state, expired))
    }

    fn step_inner_internal(&self, py: Python<'_>) -> PyResult<()> {
        let ctx = self.bindings.context.bind(py);
        let ends = self.bindings.ends(py)?;
        ctx.setattr(intern!(py, "phase"), "settle")?;

        if self.fire_event_internal(py)? || self.end_one_internal(py, &ends)? {
            let unsettled: u64 = ctx.getattr(intern!(py, "unsettled"))?.extract::<u64>()? + 1;
            ctx.setattr(intern!(py, "unsettled"), unsettled)?;
            let limit: u64 = self
                .bindings
                .core_module
                .bind(py)
                .getattr(intern!(py, "CYCLE_LIMIT"))
                .and_then(|v| v.extract::<u64>())
                .unwrap_or(self.bindings.cycle_limit);
            if unsettled > limit {
                return Err(engine_err_to_py(
                    py,
                    &self.bindings,
                    EngineError::EventCycle(limit),
                ));
            }
            return Ok(());
        }

        ctx.setattr(intern!(py, "unsettled"), 0u64)?;
        let game = ctx.getattr(intern!(py, "state"))?;
        let sched = ctx.getattr(intern!(py, "scheduler"))?;
        if let Some(ready_who_str) = self.scheduler_peek_ready_pick(py, &sched, &game, &ends)? {
            let ready_who = PyString::new(py, &ready_who_str).into_any();
            ctx.setattr(intern!(py, "phase"), "pick")?;
            let pick_args = PyTuple::new(py, [ready_who.clone().unbind()])?;
            let act = self.resolve_internal(py, HOOK_PICK_NEXT_ACTION, &pick_args)?;
            ctx.setattr(intern!(py, "phase"), "settle")?;
            if !act.is_instance(self.bindings.action_cls.bind(py))?
                || !act.getattr(intern!(py, "who"))?.eq(&ready_who)?
            {
                return Err(PyRuntimeError::new_err(format!(
                    "{}'s pick returned {}",
                    ready_who.str()?,
                    act.repr()?
                )));
            }
            ctx.setattr(intern!(py, "current_action"), &act)?;
            let res = (|| -> PyResult<()> {
                let start_args = PyTuple::new(py, [act.clone().unbind()])?;
                let effs = self.resolve_internal(py, HOOK_START_ACTION, &start_args)?;
                self.apply_effects_internal(py, &effs, "action_start")?;
                let cur_state = ctx.getattr(intern!(py, "state"))?;
                if let Some(done) = self.finished_no_end_fast(py, &cur_state, &ready_who, &ends)? {
                    self.set_action_internal(py, &ready_who, &done, &ends)?;
                }
                Ok(())
            })();
            ctx.setattr(intern!(py, "current_action"), py.None())?;
            return res;
        }

        let start_clock_obj = game.getattr(intern!(py, "clock"))?;
        let start_clock: i64 = start_clock_obj.extract()?;
        let next_end = self.scheduler_next_end(py, &sched, &game, &ends)?;
        let clamp_args = PyTuple::new(
            py,
            [
                start_clock_obj.clone().unbind(),
                next_end.into_pyobject(py)?.into_any().unbind(),
            ],
        )?;
        let clamped_end_obj = self.resolve_internal(py, HOOK_CLAMP_TIME_ELAPSE, &clamp_args)?;
        let clamped_end_ok = clamped_end_obj.is_exact_instance_of::<PyInt>()
            && start_clock_obj.le(&clamped_end_obj)?
            && clamped_end_obj.le(next_end)?;
        if !clamped_end_ok {
            return Err(PyRuntimeError::new_err(format!(
                "clamp_time_elapse returned {}, expected int in [{}, {}]",
                clamped_end_obj.repr()?,
                start_clock,
                next_end
            )));
        }
        let clamped_end: i64 = clamped_end_obj.extract()?;

        let before_elapse = ctx.getattr(intern!(py, "state"))?;
        let after_clock = self.bindings.new_game_state(
            py,
            clamped_end_obj.clone(),
            before_elapse.getattr(intern!(py, "characters"))?,
            before_elapse.getattr(intern!(py, "data"))?,
            before_elapse.getattr(intern!(py, "index"))?.unbind(),
        )?;
        let (new_state, expired) =
            self.on_clock_change_fast(py, &sched, &before_elapse, &after_clock, clamped_end, &ends)?;
        ctx.setattr(intern!(py, "state"), &new_state)?;

        let triggers = ctx.getattr(intern!(py, "triggers"))?;
        if triggers
            .getattr(intern!(py, "_synced_state"))?
            .is(&before_elapse)
        {
            let use_core: bool = triggers.getattr(intern!(py, "_use_core"))?.extract()?;
            if use_core {
                if let Ok(core_cell) = triggers
                    .getattr(intern!(py, "_core"))?
                    .downcast::<PyTriggerTrackerCore>()
                {
                    let mut cm = core_cell.borrow_mut();
                    if clamped_end != start_clock {
                        cm.inner.on_clock_change().map_err(trigger_err_to_py)?;
                    }
                    for who in &expired {
                        cm.inner
                            .on_action_change(who.clone(), true, true)
                            .map_err(trigger_err_to_py)?;
                    }
                    drop(cm);
                    triggers.setattr(intern!(py, "_synced_state"), &new_state)?;
                } else {
                    triggers.call_method1(intern!(py, "on_clock_change"), (&before_elapse, &new_state))?;
                    for who in &expired {
                        triggers.call_method1(
                            intern!(py, "on_action_change"),
                            (&new_state, &new_state, who.as_ref()),
                        )?;
                    }
                }
            } else {
                triggers.call_method1(intern!(py, "on_clock_change"), (&before_elapse, &new_state))?;
                for who in &expired {
                    triggers.call_method1(
                        intern!(py, "on_action_change"),
                        (&new_state, &new_state, who.as_ref()),
                    )?;
                }
            }
        } else {
            triggers.setattr(intern!(py, "_synced_state"), py.None())?;
        }
        ctx.setattr(intern!(py, "boundary"), &new_state)?;

        let elapse_args = PyTuple::new(py, [start_clock_obj.unbind(), clamped_end_obj.unbind()])?;
        ctx.setattr(intern!(py, "current_time_window"), &elapse_args)?;
        let res = (|| -> PyResult<()> {
            let elapsed = self.resolve_internal(py, HOOK_TIME_ELAPSE, &elapse_args)?;
            self.apply_effects_internal(py, &elapsed, "time_elapse")
        })();
        let clear_res = ctx.setattr(intern!(py, "current_time_window"), py.None());
        clear_res?;
        res
    }
}

#[pymethods]
impl PyKernelEngine {
    #[new]
    fn new(bindings_dict: &Bound<'_, PyDict>) -> PyResult<Self> {
        let idle_name_obj = get_req(bindings_dict, "idle_name")?;
        let idle_name: Arc<str> =
            Arc::from(idle_name_obj.bind(bindings_dict.py()).extract::<&str>()?);
        let cycle_limit: u64 = bindings_dict
            .get_item("cycle_limit")?
            .map(|v| v.extract::<u64>())
            .transpose()?
            .unwrap_or(CYCLE_LIMIT);

        let effect_classes = Arc::new(EffectClasses {
            state_change_cls: get_req(bindings_dict, "StateChange")?,
            change_cls: get_req(bindings_dict, "Change")?,
            interrupt_cls: get_req(bindings_dict, "Interrupt")?,
            add_character_cls: get_req(bindings_dict, "AddCharacter")?,
            remove_character_cls: get_req(bindings_dict, "RemoveCharacter")?,
        });

        let py = bindings_dict.py();
        let core_module = get_req(bindings_dict, "core_module")?;
        let commit_hooks = core_module
            .bind(py)
            .getattr(intern!(py, "_commit_hooks"))?
            .unbind();
        let object_new = py
            .import(intern!(py, "builtins"))?
            .getattr(intern!(py, "object"))?
            .getattr(intern!(py, "__new__"))?
            .unbind();

        let game_state_cls = get_req(bindings_dict, "GameState")?;
        let character_cls = get_req(bindings_dict, "Character")?;
        let action_cls = get_req(bindings_dict, "Action")?;
        let game_state_new_args = PyTuple::new(py, [game_state_cls.clone_ref(py)])?.unbind();
        let character_new_args = PyTuple::new(py, [character_cls.clone_ref(py)])?.unbind();
        let action_new_args = PyTuple::new(py, [action_cls.clone_ref(py)])?.unbind();

        let bindings = KernelBindings {
            core_module,
            commit_hooks,
            object_new,
            game_state_new_args,
            character_new_args,
            action_new_args,
            context: get_req(bindings_dict, "context")?,
            bodies: get_req(bindings_dict, "bodies")?,
            actions: get_req(bindings_dict, "actions")?,
            ends: get_req(bindings_dict, "ends")?,
            lifecycle: get_req(bindings_dict, "lifecycle")?,
            events: get_req(bindings_dict, "events")?,
            event_specs: get_req(bindings_dict, "event_specs")?,
            owners: get_req(bindings_dict, "owners")?,
            orig_fire_event: get_req(bindings_dict, "orig_fire_event")?,
            game_state_cls,
            action_cls,
            status_in_progress: get_req(bindings_dict, "IN_PROGRESS")?,
            status_finished: get_req(bindings_dict, "FINISHED")?,
            status_interrupted: get_req(bindings_dict, "INTERRUPTED")?,
            effect_classes,
            notice_cls: get_req(bindings_dict, "Notice")?,
            intercept_cls: get_req(bindings_dict, "Intercept")?,
            commit_delta_cls: get_req(bindings_dict, "CommitDelta")?,
            changelist_cls: get_req(bindings_dict, "Changelist")?,
            dropped_changes_cls: get_req(bindings_dict, "DroppedChanges")?,
            event_cycle_cls: get_req(bindings_dict, "EventCycle")?,
            event_still_true_cls: get_req(bindings_dict, "EventStillTrue")?,
            hook_sealed_cls: get_req(bindings_dict, "HookSealed")?,
            pick_aborted_cls: get_req(bindings_dict, "_PickAborted")?,
            run_rule_all_fn: get_req(bindings_dict, "run_rule_all")?,
            begin_data_only_scope_fn: get_req(bindings_dict, "begin_data_only_scope")?,
            end_data_only_scope_fn: get_req(bindings_dict, "end_data_only_scope")?,
            data_only_frames: get_req(bindings_dict, "data_only_frames")?,
            record_data_only_chars_fn: get_req(bindings_dict, "record_data_only_chars")?,
            begin_rule_writes_fn: get_req(bindings_dict, "begin_rule_writes")?,
            end_rule_writes_fn: get_req(bindings_dict, "end_rule_writes")?,
            rule_frames: get_req(bindings_dict, "rule_frames")?,
            record_writes_fn: get_req(bindings_dict, "record_writes")?,
            collect_writes_fn: get_req(bindings_dict, "_collect_writes")?,
            frozen_fn: get_req(bindings_dict, "frozen")?,
            is_persistent_map_fn: get_req(bindings_dict, "is_persistent_map")?,
            diff_map_keys_fn: get_req(bindings_dict, "diff_map_keys")?,
            mapping_abc: get_req(bindings_dict, "Mapping")?,
            mapping_proxy_cls: get_req(bindings_dict, "MappingProxyType")?,
            eval_trigger_check_fn: get_req(bindings_dict, "_eval_trigger_check")?,
            transition_snapshot_py_fn: get_req(bindings_dict, "transition_snapshot")?,
            send_fn: get_req(bindings_dict, "_send")?,
            idle_name,
            cycle_limit,
        };

        let engine = Self {
            bindings,
            inner: Mutex::new(EngineState {
                hooks: HookIndex::new(),
                commit_router: CommitRouter::new(),
                seals: SealTable::new(),
                input_entries: Vec::new(),
                output_entries: Vec::new(),
                maintainer_entries: Vec::new(),
                native_bodies: HashMap::new(),
                native_triggers: HashMap::new(),
                stats: EngineStats::default(),
            }),
        };

        let py = bindings_dict.py();
        let bodies_map = engine.bindings.bodies.bind(py);
        for builtin_name in [
            HOOK_START_ACTION,
            HOOK_END_ACTION,
            HOOK_TIME_ELAPSE,
            HOOK_CLAMP_TIME_ELAPSE,
            erark_core::IDLE_ACTION,
        ] {
            if let Ok(orig_body) = bodies_map.get_item(builtin_name) {
                let _ = engine.bind_native_body(
                    builtin_name.to_string(),
                    orig_body.unbind(),
                    Some(builtin_name),
                );
            }
        }

        Ok(engine)
    }

    #[pyo3(signature = (name, body_fn, native_id=None))]
    fn bind_native_body(
        &self,
        name: String,
        body_fn: Py<PyAny>,
        native_id: Option<&str>,
    ) -> bool {
        let lookup_id = native_id.unwrap_or(name.as_str());
        let func = native_callback_registry()
            .read()
            .expect("native callback registry lock poisoned")
            .get_body(lookup_id);
        match func {
            Some(func) => {
                self.lock_state().native_bodies.insert(
                    name,
                    RegisteredNativeBody {
                        func,
                        orig_body: body_fn,
                    },
                );
                true
            }
            None => false,
        }
    }

    #[pyo3(signature = (event_name, trigger_fn, native_id=None))]
    fn bind_native_trigger(
        &self,
        event_name: String,
        trigger_fn: Py<PyAny>,
        native_id: Option<&str>,
    ) -> bool {
        let lookup_id = native_id.unwrap_or(event_name.as_str());
        let func = native_callback_registry()
            .read()
            .expect("native callback registry lock poisoned")
            .get_trigger(lookup_id);
        match func {
            Some(func) => {
                self.lock_state().native_triggers.insert(
                    event_name,
                    RegisteredNativeTrigger {
                        func,
                        orig_trigger: trigger_fn,
                    },
                );
                true
            }
            None => false,
        }
    }

    #[pyo3(signature = (module, name, callback, native_id=None))]
    fn add_input(
        &self,
        py: Python<'_>,
        module: String,
        name: String,
        callback: Py<PyAny>,
        native_id: Option<&str>,
    ) -> PyResult<bool> {
        let mut state = self.lock_state();
        state
            .seals
            .check_hook_registration(&name, &module, &state.hooks)
            .map_err(|e| engine_err_to_py(py, &self.bindings, e))?;
        let cb_id = state.input_entries.len() as u64;
        let native_fn = native_id.and_then(|id| {
            native_callback_registry()
                .read()
                .expect("native callback registry lock poisoned")
                .get_input_hook(id)
        });
        let entry = match native_fn {
            Some(func) => PyInputEntry::Native {
                func,
                fallback: callback,
            },
            None => PyInputEntry::Host(callback),
        };
        state.input_entries.push(entry);
        Ok(state.hooks.add_input(module, name, cb_id))
    }

    #[pyo3(signature = (module, name, callback, native_id=None))]
    fn add_output(
        &self,
        py: Python<'_>,
        module: String,
        name: String,
        callback: Py<PyAny>,
        native_id: Option<&str>,
    ) -> PyResult<bool> {
        let mut state = self.lock_state();
        state
            .seals
            .check_hook_registration(&name, &module, &state.hooks)
            .map_err(|e| engine_err_to_py(py, &self.bindings, e))?;
        let cb_id = state.output_entries.len() as u64;
        let native_fn = native_id.and_then(|id| {
            native_callback_registry()
                .read()
                .expect("native callback registry lock poisoned")
                .get_output_hook(id)
        });
        let entry = match native_fn {
            Some(func) => PyOutputEntry::Native {
                func,
                fallback: callback,
            },
            None => PyOutputEntry::Host(callback),
        };
        state.output_entries.push(entry);
        Ok(state.hooks.add_output(module, name, cb_id))
    }

    #[pyo3(signature = (module, callback, char_keys=None, global_keys=None, roster=false, native_id=None))]
    fn add_commit_maintainer(
        &self,
        py: Python<'_>,
        module: String,
        callback: Py<PyAny>,
        char_keys: Option<&Bound<'_, PyAny>>,
        global_keys: Option<&Bound<'_, PyAny>>,
        roster: bool,
        native_id: Option<&str>,
    ) -> PyResult<bool> {
        let ck = extract_str_list(py, char_keys)?;
        let gk = extract_str_list(py, global_keys)?;
        let spec = WatchSpec::new(ck, gk, roster).map_err(state_err_to_py)?;
        let mut state = self.lock_state();
        let cb_id = state.maintainer_entries.len() as u64;
        let native_fn = native_id.and_then(|id| {
            native_callback_registry()
                .read()
                .expect("native callback registry lock poisoned")
                .get_commit_maintainer(id)
        });
        let entry = match native_fn {
            Some(func) => PyMaintainerEntry::Native {
                func,
                fallback: callback,
            },
            None => PyMaintainerEntry::Host(callback),
        };
        state.maintainer_entries.push(entry);
        state
            .commit_router
            .add_host(module.clone(), spec, cb_id)
            .map_err(state_err_to_py)?;
        Ok(state.commit_router.is_loaded(&module))
    }

    fn seal(&self, py: Python<'_>, name: String, owner: String) -> PyResult<()> {
        let mut state = self.lock_state();
        let EngineState { hooks, seals, .. } = &mut *state;
        seals
            .seal(name, owner, hooks)
            .map_err(|e| engine_err_to_py(py, &self.bindings, e))
    }

    fn unseal(&self, py: Python<'_>, name: &str, owner: &str) -> PyResult<()> {
        self.lock_state()
            .seals
            .unseal(name, owner)
            .map_err(|e| engine_err_to_py(py, &self.bindings, e))
    }

    fn validate_seals(&self, py: Python<'_>, plugins: &Bound<'_, PyAny>) -> PyResult<()> {
        let mods = extract_str_list(py, Some(plugins))?;
        let state = self.lock_state();
        state
            .seals
            .validate_for_load(&mods, &state.hooks)
            .map_err(|e| engine_err_to_py(py, &self.bindings, e))
    }

    fn activate_plugins(&self, py: Python<'_>, plugins: &Bound<'_, PyAny>) -> PyResult<()> {
        let mods = extract_str_list(py, Some(plugins))?;
        let mut state = self.lock_state();
        state.hooks.load(mods.iter().cloned());
        state.commit_router.load(mods.iter().cloned());
        state.seals.refresh_active(&mods);
        Ok(())
    }

    pub(crate) fn has_active_hooks(&self, name: &str) -> bool {
        self.has_hooks(name)
    }

    fn send<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        args: &Bound<'py, PyTuple>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let res = self.with_non_settle_action_guard(py, || self.send_internal(py, name, args))?;
        self.materialize_if_native_batch(py, res)
    }

    fn resolve<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        args: &Bound<'py, PyTuple>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.with_non_settle_action_guard(py, || self.resolve_internal(py, name, args))
    }

    #[pyo3(signature = (game, effects, owners, track=false, cause="direct"))]
    fn apply_round<'py>(
        &self,
        py: Python<'py>,
        game: Bound<'py, PyAny>,
        effects: &Bound<'py, PyAny>,
        owners: &Bound<'py, PyAny>,
        track: bool,
        cause: &str,
    ) -> PyResult<PyApplyRoundOutput<'py>> {
        let round = self.apply_round_core(py, game, effects, owners, track, cause, false)?;
        let py_touched = PySet::empty(py)?;
        for w in &round.touched {
            py_touched.add(w.as_ref())?;
        }
        let py_slots = PySet::empty(py)?;
        for s in &round.changed_slots {
            py_slots.add(slot_to_py(py, s)?)?;
        }
        let py_roster = PySet::empty(py)?;
        for w in &round.roster_touched {
            py_roster.add(w.as_ref())?;
        }
        Ok((
            round.after,
            py_touched.unbind(),
            round.needs_rebuild,
            py_slots.unbind(),
            py_roster.unbind(),
            round.trig_needs_rebuild,
        ))
    }

    #[pyo3(signature = (before, after, changed_slots, roster_touched, cause="direct"))]
    fn sync_snapshot<'py>(
        &self,
        py: Python<'py>,
        before: Bound<'py, PyAny>,
        after: Bound<'py, PyAny>,
        changed_slots: &Bound<'py, PySet>,
        roster_touched: &Bound<'py, PySet>,
        cause: &str,
    ) -> PyResult<Bound<'py, PyAny>> {
        let _ = CommitCause::parse(cause).map_err(state_err_to_py)?;
        let mut rust_slots: Vec<Slot> = Vec::with_capacity(changed_slots.len());
        for s in changed_slots.iter() {
            if let Some(slot) = slot_from_py_tuple(py, &s)? {
                rust_slots.push(slot);
            }
        }
        let mut rust_roster: BTreeSet<Arc<str>> = BTreeSet::new();
        for w in roster_touched.iter() {
            rust_roster.insert(extract_str_key(py, &w)?);
        }
        let (synced, _, _) = self.run_commit_maintainers_native(
            py,
            &before,
            after,
            &mut rust_slots,
            &rust_roster,
            MaintainerRunOptions {
                needs_rebuild: false,
                trig_needs_rebuild: false,
                track_sched: false,
                track_writes: false,
                cause,
            },
        )?;
        Ok(synced)
    }

    fn step(&self, py: Python<'_>) -> PyResult<()> {
        let ctx = self.bindings.context.bind(py);
        let phase_obj = ctx.getattr(intern!(py, "phase"))?;
        let phase: &str = phase_obj.extract()?;
        if phase != "idle" {
            return Err(PyRuntimeError::new_err("step() inside a step"));
        }
        let lifecycle = self.bindings.lifecycle.bind(py);
        let in_trans = {
            let lc_core = lifecycle.getattr(intern!(py, "_core"))?;
            if let Ok(cell) = lc_core.downcast::<PyPluginLifecycleCore>() {
                cell.borrow().inner.in_transition()
            } else {
                lifecycle
                    .getattr(intern!(py, "in_transition"))?
                    .extract::<bool>()?
            }
        };
        if in_trans {
            return Err(PyRuntimeError::new_err(
                "step() inside a lifecycle callback",
            ));
        }

        self.lock_state().stats.steps += 1;
        let before = ctx.getattr(intern!(py, "state"))?;
        ctx.setattr(intern!(py, "boundary"), &before)?;

        let try_res: PyResult<()> = (|| {
            self.step_inner_internal(py)?;
            let after = ctx.getattr(intern!(py, "state"))?;
            let moved = !after
                .getattr(intern!(py, "clock"))?
                .eq(before.getattr(intern!(py, "clock"))?)?;
            let next_sub: u64 = if moved {
                0
            } else {
                ctx.getattr(intern!(py, "sub"))?.extract::<u64>()? + 1
            };
            ctx.setattr(intern!(py, "sub"), next_sub)?;
            Ok(())
        })();

        let result: PyResult<()> = match try_res {
            Ok(()) => Ok(()),
            Err(err) => {
                if err.is_instance(py, self.bindings.pick_aborted_cls.bind(py)) {
                    Ok(())
                } else {
                    (|| -> PyResult<()> {
                        ctx.setattr(intern!(py, "state"), &before)?;
                        ctx.setattr(intern!(py, "boundary"), &before)?;
                        ctx.getattr(intern!(py, "scheduler"))?
                            .call_method0(intern!(py, "invalidate"))?;
                        ctx.getattr(intern!(py, "triggers"))?
                            .call_method0(intern!(py, "invalidate"))?;
                        let empty = PyTuple::empty(py);
                        self.send_internal(py, HOOK_STEP_FAILED, &empty)?;
                        Err(err)
                    })()
                }
            }
        };

        let phase_res = ctx.setattr(intern!(py, "phase"), "idle");
        let boundary_res = ctx
            .getattr(intern!(py, "state"))
            .and_then(|final_state| ctx.setattr(intern!(py, "boundary"), &final_state));
        phase_res?;
        boundary_res?;
        result
    }

    fn stats(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let s = self.lock_state().stats;
        let out = PyDict::new(py);
        out.set_item("steps", s.steps)?;
        out.set_item("sends", s.sends)?;
        out.set_item("apply_rounds", s.apply_rounds)?;
        out.set_item("native_input_hits", s.native_input_hits)?;
        out.set_item("host_input_hits", s.host_input_hits)?;
        out.set_item("native_output_hits", s.native_output_hits)?;
        out.set_item("host_output_hits", s.host_output_hits)?;
        out.set_item("native_maintainer_hits", s.native_maintainer_hits)?;
        out.set_item("host_maintainer_hits", s.host_maintainer_hits)?;
        out.set_item("native_body_hits", s.native_body_hits)?;
        out.set_item("native_trigger_hits", s.native_trigger_hits)?;
        Ok(out.unbind())
    }

    fn reset_stats(&self) {
        self.lock_state().stats = EngineStats::default();
    }

    #[staticmethod]
    fn supported_native_ids(py: Python<'_>) -> PyResult<Py<PyDict>> {
        let reg = native_callback_registry()
            .read()
            .expect("native callback registry lock poisoned");
        let out = PyDict::new(py);
        out.set_item("input_hooks", PyTuple::new(py, reg.input_hook_ids())?)?;
        out.set_item("output_hooks", PyTuple::new(py, reg.output_hook_ids())?)?;
        out.set_item(
            "commit_maintainers",
            PyTuple::new(py, reg.commit_maintainer_ids())?,
        )?;
        out.set_item("bodies", PyTuple::new(py, reg.body_ids())?)?;
        out.set_item("triggers", PyTuple::new(py, reg.trigger_ids())?)?;
        Ok(out.unbind())
    }
}

fn is_already_frozen_action_data(obj: &Bound<'_, PyAny>) -> bool {
    obj.is_none()
        || obj.is_exact_instance_of::<PyBool>()
        || obj.is_exact_instance_of::<PyInt>()
        || obj.is_exact_instance_of::<PyFloat>()
        || obj.is_exact_instance_of::<PyString>()
        || obj.is_instance_of::<PyPersistentMap>()
}

fn native_body_start_action<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    if args.len() != 1 {
        return Ok(None);
    }
    let act = args.get_item(0)?;
    let bindings = engine.bindings();
    let aid_obj = act.getattr(intern!(py, "action_id"))?;
    if !bindings.actions(py).contains(&aid_obj)? {
        return Err(PyRuntimeError::new_err(format!(
            "{} is not a registered action",
            aid_obj.str()?
        )));
    }
    let status_obj = act.getattr(intern!(py, "status"))?;
    if !status_obj.is(bindings.status_in_progress(py)) {
        return Err(PyRuntimeError::new_err(format!(
            "{} cannot start with {}",
            aid_obj.str()?,
            status_obj.str()?
        )));
    }
    let ctx = bindings.context(py);
    let clock: i64 = ctx
        .getattr(intern!(py, "state"))?
        .getattr(intern!(py, "clock"))?
        .extract()?;
    let orig_start: i64 = act.getattr(intern!(py, "start"))?.extract()?;
    let orig_data = act.getattr(intern!(py, "action_data"))?;
    let frozen_data = if is_already_frozen_action_data(&orig_data) {
        orig_data.clone()
    } else {
        bindings.frozen(py, &orig_data)?
    };
    let final_act = if orig_start == clock && frozen_data.is(&orig_data) {
        act
    } else {
        bindings.new_action(
            py,
            act.getattr(intern!(py, "who"))?,
            aid_obj.clone(),
            frozen_data,
            clock,
            act.getattr(intern!(py, "duration"))?.extract::<i64>()?,
            bindings.status_in_progress(py).clone(),
            act.getattr(intern!(py, "interrupted_at"))?,
            act.getattr(intern!(py, "end_settled"))?.extract::<bool>()?,
        )?
    };
    ctx.setattr(intern!(py, "current_action"), &final_act)?;
    let who_obj = final_act.getattr(intern!(py, "who"))?;
    let ends = bindings.ends(py)?;
    engine.set_action_internal(py, &who_obj, &final_act, &ends)?;
    let aid_str: &str = aid_obj.extract()?;
    let call_args = PyTuple::new(py, [final_act.unbind()])?;
    Ok(Some(engine.send_internal(py, aid_str, &call_args)?.unbind()))
}

fn native_body_end_action<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    if args.len() != 1 {
        return Ok(None);
    }
    let act = args.get_item(0)?;
    let ctx = engine.bindings().context(py);
    ctx.setattr(intern!(py, "current_action"), &act)?;
    let aid_obj = act.getattr(intern!(py, "action_id"))?;
    let aid_str: &str = aid_obj.extract()?;
    let mut end_name = String::with_capacity(aid_str.len() + 4);
    end_name.push_str(aid_str);
    end_name.push_str(".end");
    let call_args = PyTuple::new(py, [act.unbind()])?;
    Ok(Some(
        engine.send_internal(py, &end_name, &call_args)?.unbind(),
    ))
}

fn native_body_time_elapse<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    if args.len() != 2 {
        return Ok(None);
    }
    let ctx = engine.bindings().context(py);
    ctx.setattr(intern!(py, "current_time_window"), args)?;
    Ok(Some(PyTuple::empty(py).into_any().unbind()))
}

fn native_body_clamp_time_elapse<'py>(
    _py: Python<'py>,
    _engine: &PyKernelEngine,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Option<PyObject>> {
    if args.len() != 2 {
        return Ok(None);
    }
    Ok(Some(args.get_item(1)?.unbind()))
}

fn native_body_idle<'py>(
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
    if aid != erark_core::IDLE_ACTION {
        return Err(PyRuntimeError::new_err(format!(
            "{} got an action of {aid}",
            erark_core::IDLE_ACTION
        )));
    }
    Ok(Some(PyTuple::empty(py).into_any().unbind()))
}

pub(crate) fn register_kernel_native_callbacks(registry: &mut NativeCallbackRegistry) {
    registry.register_body(HOOK_START_ACTION, Arc::new(native_body_start_action));
    registry.register_body(HOOK_END_ACTION, Arc::new(native_body_end_action));
    registry.register_body(HOOK_TIME_ELAPSE, Arc::new(native_body_time_elapse));
    registry.register_body(
        HOOK_CLAMP_TIME_ELAPSE,
        Arc::new(native_body_clamp_time_elapse),
    );
    registry.register_body(erark_core::IDLE_ACTION, Arc::new(native_body_idle));
}

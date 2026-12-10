use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::sync::atomic::Ordering;
use std::sync::{Arc, OnceLock, RwLock};

use erark_core::{
    Action as CoreAction, ActionMeta, ActionStatus as CoreActionStatus, CYCLE_LIMIT, ChangePayload,
    Character as CoreCharacter, CheckId, CommitCause, CommitRouter, Effect, EngineError,
    FxBuildHasher, GameState as CoreGameState, HOOK_APPLY_EFFECTS, HOOK_CLAMP_TIME_ELAPSE,
    HOOK_END_ACTION, HOOK_PICK_NEXT_ACTION, HOOK_START_ACTION, HOOK_STEP_FAILED, HOOK_TIME_ELAPSE,
    HookIndex, SealTable, Slot, Value, WatchSpec,
};
use pyo3::exceptions::{PyRuntimeError, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::GILProtected;
use pyo3::types::{PyBool, PyDict, PyFloat, PyFrozenSet, PyInt, PyList, PySet, PyString, PyTuple};

use crate::commit_batch::{
    BatchTrackState, EffectClasses, PyNativeEffectBatch, RustCommitBatch, extract_data_pm,
};
use crate::runtime_bridge::{
    PyActionSchedulerCore, PyPluginLifecycleCore, PyTriggerTrackerCore, trigger_err_to_py,
};
use crate::state_bridge::{
    PyCharacters, PyRustAction, PyRustCharacter, PyRustGameState, extract_action_status,
    extract_exact_i64, slot_to_py, state_err_to_py,
};
use crate::{PyPersistentMap, extract_str_key, py_to_value, value_to_py, wrap_persistent_map};

type TrackedNativeBatch = (Arc<BatchTrackState>, &'static str);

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
    let track = batch.track_state();
    RESOLVE_NATIVE_BATCHES.with(|stack| {
        if let Some(frame) = stack.borrow_mut().last_mut() {
            frame.push((track, "NativeEffectBatch"));
        }
    });
}

pub(crate) struct NativeMaintainerArgs<'a, 'py> {
    pub(crate) before: &'a Bound<'py, PyAny>,
    pub(crate) after: &'a Bound<'py, PyAny>,
    pub(crate) char_map: &'a HashMap<Arc<str>, BTreeSet<Arc<str>>, FxBuildHasher>,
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

pub(crate) type NativeBatchRuleFn = Arc<
    dyn for<'py> Fn(
            Python<'py>,
            &mut RustCommitBatch<'py>,
            &ChangePayload,
        ) -> Option<PyResult<bool>>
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
    batch_rules: BTreeMap<String, NativeBatchRuleFn>,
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

    pub(crate) fn register_batch_rule(
        &mut self,
        native_id: impl Into<String>,
        callback: NativeBatchRuleFn,
    ) {
        self.batch_rules.insert(native_id.into(), callback);
    }

    pub(crate) fn unregister_batch_rule(&mut self, native_id: &str) -> bool {
        self.batch_rules.remove(native_id).is_some()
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

    fn get_batch_rule(&self, native_id: &str) -> Option<NativeBatchRuleFn> {
        self.batch_rules.get(native_id).cloned()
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

    fn batch_rule_ids(&self) -> Vec<&str> {
        self.batch_rules.keys().map(String::as_str).collect()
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
    py_router_is_none: Option<bool>,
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

enum CachedInputEntry {
    Host(Py<PyAny>),
    Native {
        func: NativeInputFn,
        fallback: Py<PyAny>,
    },
}

enum CachedOutputEntry {
    Host(Py<PyAny>),
    Native {
        func: NativeOutputFn,
        fallback: Py<PyAny>,
    },
}

struct CachedHookChain {
    inputs: Vec<(usize, CachedInputEntry)>,
    outputs: Vec<(usize, CachedOutputEntry)>,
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
    name_py: Py<PyString>,
}

struct RegisteredNativeBatchRule {
    func: NativeBatchRuleFn,
    orig_body: Py<PyAny>,
    name_py: Py<PyString>,
}

struct RegisteredNativeTrigger {
    func: NativeTriggerFn,
    orig_trigger: Py<PyAny>,
    trigger_hook_name: String,
    trigger_hook_py: Py<PyString>,
}

struct EngineState {
    hooks: HookIndex,
    cached_chains: HashMap<String, Arc<CachedHookChain>>,
    commit_router: CommitRouter,
    seals: SealTable,
    input_entries: Vec<PyInputEntry>,
    output_entries: Vec<PyOutputEntry>,
    maintainer_entries: Vec<PyMaintainerEntry>,
    native_bodies: HashMap<String, RegisteredNativeBody>,
    native_rule_bodies: HashMap<String, RegisteredNativeBody>,
    native_batch_rules: HashMap<String, RegisteredNativeBatchRule>,
    native_triggers: HashMap<String, RegisteredNativeTrigger>,
    stats: EngineStats,
}

impl EngineState {
    fn build_cached_chain(
        &self,
        py: Python<'_>,
        chain: &erark_core::CompiledHookChain,
    ) -> Arc<CachedHookChain> {
        let mut inputs = Vec::with_capacity(chain.inputs.len());
        for &(order, cb_id) in &chain.inputs {
            let entry = match &self.input_entries[cb_id as usize] {
                PyInputEntry::Host(f) => CachedInputEntry::Host(f.clone_ref(py)),
                PyInputEntry::Native { func, fallback } => CachedInputEntry::Native {
                    func: func.clone(),
                    fallback: fallback.clone_ref(py),
                },
            };
            inputs.push((order, entry));
        }
        let mut outputs = Vec::with_capacity(chain.outputs.len());
        for &(order, cb_id) in &chain.outputs {
            let entry = match &self.output_entries[cb_id as usize] {
                PyOutputEntry::Host(f) => CachedOutputEntry::Host(f.clone_ref(py)),
                PyOutputEntry::Native { func, fallback } => CachedOutputEntry::Native {
                    func: func.clone(),
                    fallback: fallback.clone_ref(py),
                },
            };
            outputs.push((order, entry));
        }
        Arc::new(CachedHookChain { inputs, outputs })
    }

    fn refresh_cached_chain(&mut self, py: Python<'_>, name: &str) {
        if let Some(chain) = self.hooks.get(name) {
            let built = self.build_cached_chain(py, chain);
            self.cached_chains.insert(name.to_string(), built);
        } else {
            self.cached_chains.remove(name);
        }
    }

    fn rebuild_all_cached_chains(&mut self, py: Python<'_>) {
        self.cached_chains.clear();
        let pairs: Vec<(String, Arc<CachedHookChain>)> = self
            .hooks
            .compiled_all()
            .iter()
            .map(|(k, chain)| (k.to_string(), self.build_cached_chain(py, chain)))
            .collect();
        for (k, v) in pairs {
            self.cached_chains.insert(k, v);
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum PhaseTag {
    Idle,
    Pick,
    Settle,
    Other,
}

struct RunContextData {
    state: Py<PyAny>,
    boundary: Py<PyAny>,
    read_view: Py<PyAny>,
    phase: Py<PyAny>,
    phase_tag: PhaseTag,
    dead: Py<PyAny>,
    sub: i64,
    unsettled: i64,
    commit_cause: Py<PyAny>,
    current_action: Py<PyAny>,
    current_time_window: Py<PyAny>,
    scheduler: Py<PyAny>,
    triggers: Py<PyAny>,
}

#[pyclass(frozen, name = "RunContext")]
pub struct PyRunContext {
    inner: GILProtected<RefCell<RunContextData>>,
}

impl PyRunContext {
    #[inline]
    fn data_ref<'a>(&'a self, py: Python<'a>) -> std::cell::Ref<'a, RunContextData> {
        self.inner.get(py).borrow()
    }

    #[inline]
    fn data_mut<'a>(&'a self, py: Python<'a>) -> std::cell::RefMut<'a, RunContextData> {
        self.inner.get(py).borrow_mut()
    }
}

#[pymethods]
impl PyRunContext {
    #[new]
    fn new(
        py: Python<'_>,
        state: Py<PyAny>,
        boundary: Py<PyAny>,
        scheduler: Py<PyAny>,
        triggers: Py<PyAny>,
    ) -> Self {
        let data = RunContextData {
            state,
            boundary,
            read_view: py.None(),
            phase: intern!(py, "idle").clone().into_any().unbind(),
            phase_tag: PhaseTag::Idle,
            dead: PyList::empty(py).into_any().unbind(),
            sub: 0,
            unsettled: 0,
            commit_cause: intern!(py, "direct").clone().into_any().unbind(),
            current_action: py.None(),
            current_time_window: py.None(),
            scheduler,
            triggers,
        };
        Self {
            inner: GILProtected::new(RefCell::new(data)),
        }
    }

    #[getter]
    fn state(&self, py: Python<'_>) -> Py<PyAny> {
        self.data_ref(py).state.clone_ref(py)
    }

    #[setter]
    fn set_state(&self, py: Python<'_>, val: Py<PyAny>) {
        let _old = std::mem::replace(&mut self.data_mut(py).state, val);
    }

    #[getter]
    fn boundary(&self, py: Python<'_>) -> Py<PyAny> {
        self.data_ref(py).boundary.clone_ref(py)
    }

    #[setter]
    fn set_boundary(&self, py: Python<'_>, val: Py<PyAny>) {
        let _old = std::mem::replace(&mut self.data_mut(py).boundary, val);
    }

    #[getter]
    fn read_view(&self, py: Python<'_>) -> Py<PyAny> {
        self.data_ref(py).read_view.clone_ref(py)
    }

    #[setter]
    fn set_read_view(&self, py: Python<'_>, val: Py<PyAny>) {
        let _old = std::mem::replace(&mut self.data_mut(py).read_view, val);
    }

    #[getter]
    fn phase(&self, py: Python<'_>) -> Py<PyAny> {
        self.data_ref(py).phase.clone_ref(py)
    }

    #[setter]
    fn set_phase(&self, py: Python<'_>, val: Py<PyAny>) {
        let tag = match val.bind(py).extract::<&str>() {
            Ok("idle") => PhaseTag::Idle,
            Ok("pick") => PhaseTag::Pick,
            Ok("settle") => PhaseTag::Settle,
            _ => PhaseTag::Other,
        };
        let _old = {
            let mut d = self.data_mut(py);
            d.phase_tag = tag;
            std::mem::replace(&mut d.phase, val)
        };
    }

    #[getter]
    fn dead(&self, py: Python<'_>) -> Py<PyAny> {
        self.data_ref(py).dead.clone_ref(py)
    }

    #[setter]
    fn set_dead(&self, py: Python<'_>, val: Py<PyAny>) {
        let _old = std::mem::replace(&mut self.data_mut(py).dead, val);
    }

    #[getter]
    fn sub(&self, py: Python<'_>) -> i64 {
        self.data_ref(py).sub
    }

    #[setter]
    fn set_sub(&self, py: Python<'_>, val: i64) {
        self.data_mut(py).sub = val;
    }

    #[getter]
    fn unsettled(&self, py: Python<'_>) -> i64 {
        self.data_ref(py).unsettled
    }

    #[setter]
    fn set_unsettled(&self, py: Python<'_>, val: i64) {
        self.data_mut(py).unsettled = val;
    }

    #[getter]
    fn commit_cause(&self, py: Python<'_>) -> Py<PyAny> {
        self.data_ref(py).commit_cause.clone_ref(py)
    }

    #[setter]
    fn set_commit_cause(&self, py: Python<'_>, val: Py<PyAny>) {
        let _old = std::mem::replace(&mut self.data_mut(py).commit_cause, val);
    }

    #[getter]
    fn current_action(&self, py: Python<'_>) -> Py<PyAny> {
        self.data_ref(py).current_action.clone_ref(py)
    }

    #[setter]
    fn set_current_action(&self, py: Python<'_>, val: Py<PyAny>) {
        let _old = std::mem::replace(&mut self.data_mut(py).current_action, val);
    }

    #[getter]
    fn current_time_window(&self, py: Python<'_>) -> Py<PyAny> {
        self.data_ref(py).current_time_window.clone_ref(py)
    }

    #[setter]
    fn set_current_time_window(&self, py: Python<'_>, val: Py<PyAny>) {
        let _old = std::mem::replace(&mut self.data_mut(py).current_time_window, val);
    }

    #[getter]
    fn scheduler(&self, py: Python<'_>) -> Py<PyAny> {
        self.data_ref(py).scheduler.clone_ref(py)
    }

    #[setter]
    fn set_scheduler(&self, py: Python<'_>, val: Py<PyAny>) {
        let _old = std::mem::replace(&mut self.data_mut(py).scheduler, val);
    }

    #[getter]
    fn triggers(&self, py: Python<'_>) -> Py<PyAny> {
        self.data_ref(py).triggers.clone_ref(py)
    }

    #[setter]
    fn set_triggers(&self, py: Python<'_>, val: Py<PyAny>) {
        let _old = std::mem::replace(&mut self.data_mut(py).triggers, val);
    }
}

pub(crate) struct KernelBindings {
    core_module: Py<PyAny>,
    core_dict: Py<PyDict>,
    commit_hooks: Py<PyAny>,
    use_rust_state_types: bool,
    object_new: Py<PyAny>,
    game_state_new_args: Py<PyTuple>,
    character_new_args: Py<PyTuple>,
    action_new_args: Py<PyTuple>,
    context: Py<PyAny>,
    rust_context: Option<Py<PyRunContext>>,
    cached_sched: Option<(Py<PyAny>, Py<PyActionSchedulerCore>)>,
    cached_triggers: Option<(Py<PyAny>, Py<PyTriggerTrackerCore>)>,
    bodies: Py<PyAny>,
    actions: Py<PyAny>,
    ends: Py<PyAny>,
    owners: Py<PyAny>,
    lifecycle: Py<PyAny>,
    lifecycle_core: Option<Py<PyPluginLifecycleCore>>,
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
    world_rt: Option<Py<PyAny>>,
    idle_name: Arc<str>,
    cycle_limit: u64,
}

impl KernelBindings {
    pub(crate) fn context<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.context.bind(py)
    }

    #[inline]
    pub(crate) fn rust_ctx(&self) -> Option<&Py<PyRunContext>> {
        self.rust_context.as_ref()
    }

    #[inline]
    pub(crate) fn core_dict<'py>(&self, py: Python<'py>) -> &Bound<'py, PyDict> {
        self.core_dict.bind(py)
    }

    #[inline]
    pub(crate) fn sched_core_for<'py>(
        &self,
        py: Python<'py>,
        sched: &Bound<'py, PyAny>,
    ) -> Option<&Bound<'py, PyActionSchedulerCore>> {
        let (obj, core) = self.cached_sched.as_ref()?;
        if obj.as_ptr() == sched.as_ptr() {
            Some(core.bind(py))
        } else {
            None
        }
    }

    #[inline]
    pub(crate) fn trig_core_for<'py>(
        &self,
        py: Python<'py>,
        triggers: &Bound<'py, PyAny>,
    ) -> Option<&Bound<'py, PyTriggerTrackerCore>> {
        let (obj, core) = self.cached_triggers.as_ref()?;
        if obj.as_ptr() == triggers.as_ptr() {
            Some(core.bind(py))
        } else {
            None
        }
    }

    #[inline]
    pub(crate) fn ctx_phase_tag(&self, py: Python<'_>) -> PyResult<PhaseTag> {
        if let Some(rc) = &self.rust_context {
            return Ok(rc.get().data_ref(py).phase_tag);
        }
        let phase_obj = self.context.bind(py).getattr(intern!(py, "phase"))?;
        Ok(match phase_obj.extract::<&str>() {
            Ok("idle") => PhaseTag::Idle,
            Ok("pick") => PhaseTag::Pick,
            Ok("settle") => PhaseTag::Settle,
            _ => PhaseTag::Other,
        })
    }

    #[inline]
    pub(crate) fn ctx_sub(&self, py: Python<'_>) -> PyResult<i64> {
        if let Some(rc) = &self.rust_context {
            return Ok(rc.get().data_ref(py).sub);
        }
        self.context
            .bind(py)
            .getattr(intern!(py, "sub"))?
            .extract::<i64>()
    }

    #[inline]
    pub(crate) fn ctx_set_phase_idle(&self, py: Python<'_>) -> PyResult<()> {
        if let Some(rc) = &self.rust_context {
            let _old = {
                let mut d = rc.get().data_mut(py);
                d.phase_tag = PhaseTag::Idle;
                std::mem::replace(&mut d.phase, intern!(py, "idle").clone().into_any().unbind())
            };
            return Ok(());
        }
        self.context
            .bind(py)
            .setattr(intern!(py, "phase"), intern!(py, "idle"))
    }

    #[inline]
    pub(crate) fn ctx_set_phase_pick(&self, py: Python<'_>) -> PyResult<()> {
        if let Some(rc) = &self.rust_context {
            let _old = {
                let mut d = rc.get().data_mut(py);
                d.phase_tag = PhaseTag::Pick;
                std::mem::replace(&mut d.phase, intern!(py, "pick").clone().into_any().unbind())
            };
            return Ok(());
        }
        self.context
            .bind(py)
            .setattr(intern!(py, "phase"), intern!(py, "pick"))
    }

    #[inline]
    pub(crate) fn ctx_set_phase_settle(&self, py: Python<'_>) -> PyResult<()> {
        if let Some(rc) = &self.rust_context {
            let _old = {
                let mut d = rc.get().data_mut(py);
                d.phase_tag = PhaseTag::Settle;
                std::mem::replace(
                    &mut d.phase,
                    intern!(py, "settle").clone().into_any().unbind(),
                )
            };
            return Ok(());
        }
        self.context
            .bind(py)
            .setattr(intern!(py, "phase"), intern!(py, "settle"))
    }

    #[inline]
    pub(crate) fn ctx_state<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        if let Some(rc) = &self.rust_context {
            return Ok(rc.get().data_ref(py).state.clone_ref(py).into_bound(py));
        }
        self.context.bind(py).getattr(intern!(py, "state"))
    }

    #[inline]
    pub(crate) fn ctx_set_state(&self, py: Python<'_>, val: &Bound<'_, PyAny>) -> PyResult<()> {
        if let Some(rc) = &self.rust_context {
            let _old = std::mem::replace(&mut rc.get().data_mut(py).state, val.clone().unbind());
            return Ok(());
        }
        self.context.bind(py).setattr(intern!(py, "state"), val)
    }

    #[inline]
    pub(crate) fn ctx_set_boundary(&self, py: Python<'_>, val: &Bound<'_, PyAny>) -> PyResult<()> {
        if let Some(rc) = &self.rust_context {
            let _old =
                std::mem::replace(&mut rc.get().data_mut(py).boundary, val.clone().unbind());
            return Ok(());
        }
        self.context.bind(py).setattr(intern!(py, "boundary"), val)
    }

    #[inline]
    pub(crate) fn ctx_scheduler<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        if let Some(rc) = &self.rust_context {
            return Ok(rc.get().data_ref(py).scheduler.clone_ref(py).into_bound(py));
        }
        self.context.bind(py).getattr(intern!(py, "scheduler"))
    }

    #[inline]
    pub(crate) fn ctx_triggers<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        if let Some(rc) = &self.rust_context {
            return Ok(rc.get().data_ref(py).triggers.clone_ref(py).into_bound(py));
        }
        self.context.bind(py).getattr(intern!(py, "triggers"))
    }

    #[inline]
    pub(crate) fn ctx_current_action<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        if let Some(rc) = &self.rust_context {
            return Ok(rc
                .get()
                .data_ref(py)
                .current_action
                .clone_ref(py)
                .into_bound(py));
        }
        self.context.bind(py).getattr(intern!(py, "current_action"))
    }

    #[inline]
    pub(crate) fn ctx_set_current_action(
        &self,
        py: Python<'_>,
        val: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        if let Some(rc) = &self.rust_context {
            let _old = std::mem::replace(
                &mut rc.get().data_mut(py).current_action,
                val.clone().unbind(),
            );
            return Ok(());
        }
        self.context
            .bind(py)
            .setattr(intern!(py, "current_action"), val)
    }

    #[inline]
    pub(crate) fn ctx_clear_current_action(&self, py: Python<'_>) -> PyResult<()> {
        if let Some(rc) = &self.rust_context {
            let _old = std::mem::replace(&mut rc.get().data_mut(py).current_action, py.None());
            return Ok(());
        }
        self.context
            .bind(py)
            .setattr(intern!(py, "current_action"), py.None())
    }

    #[inline]
    pub(crate) fn ctx_current_time_window<'py>(
        &self,
        py: Python<'py>,
    ) -> PyResult<Bound<'py, PyAny>> {
        if let Some(rc) = &self.rust_context {
            return Ok(rc
                .get()
                .data_ref(py)
                .current_time_window
                .clone_ref(py)
                .into_bound(py));
        }
        self.context
            .bind(py)
            .getattr(intern!(py, "current_time_window"))
    }

    #[inline]
    pub(crate) fn ctx_set_current_time_window(
        &self,
        py: Python<'_>,
        val: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        if let Some(rc) = &self.rust_context {
            let _old = std::mem::replace(
                &mut rc.get().data_mut(py).current_time_window,
                val.clone().unbind(),
            );
            return Ok(());
        }
        self.context
            .bind(py)
            .setattr(intern!(py, "current_time_window"), val)
    }

    #[inline]
    pub(crate) fn ctx_clear_current_time_window(&self, py: Python<'_>) -> PyResult<()> {
        if let Some(rc) = &self.rust_context {
            let _old = std::mem::replace(&mut rc.get().data_mut(py).current_time_window, py.None());
            return Ok(());
        }
        self.context
            .bind(py)
            .setattr(intern!(py, "current_time_window"), py.None())
    }

    #[inline]
    pub(crate) fn ctx_commit_cause<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        if let Some(rc) = &self.rust_context {
            return Ok(rc
                .get()
                .data_ref(py)
                .commit_cause
                .clone_ref(py)
                .into_bound(py));
        }
        self.context.bind(py).getattr(intern!(py, "commit_cause"))
    }

    #[inline]
    pub(crate) fn ctx_set_commit_cause(
        &self,
        py: Python<'_>,
        val: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        if let Some(rc) = &self.rust_context {
            let _old = std::mem::replace(
                &mut rc.get().data_mut(py).commit_cause,
                val.clone().unbind(),
            );
            return Ok(());
        }
        self.context
            .bind(py)
            .setattr(intern!(py, "commit_cause"), val)
    }

    #[inline]
    pub(crate) fn ctx_set_commit_cause_direct(&self, py: Python<'_>) -> PyResult<()> {
        if let Some(rc) = &self.rust_context {
            let _old = std::mem::replace(
                &mut rc.get().data_mut(py).commit_cause,
                intern!(py, "direct").clone().into_any().unbind(),
            );
            return Ok(());
        }
        self.context
            .bind(py)
            .setattr(intern!(py, "commit_cause"), intern!(py, "direct"))
    }

    #[inline]
    pub(crate) fn ctx_clear_dead_if_nonempty(&self, py: Python<'_>) -> PyResult<()> {
        if let Some(rc) = &self.rust_context {
            let need_clear = {
                let d = rc.get().data_ref(py);
                match d.dead.bind(py).downcast::<PyList>() {
                    Ok(dl) => !dl.is_empty(),
                    Err(_) => true,
                }
            };
            if need_clear {
                let _old = std::mem::replace(
                    &mut rc.get().data_mut(py).dead,
                    PyList::empty(py).into_any().unbind(),
                );
            }
            return Ok(());
        }
        let ctx = self.context.bind(py);
        let dead_obj = ctx.getattr(intern!(py, "dead"))?;
        if let Ok(dead_list) = dead_obj.downcast::<PyList>() {
            if !dead_list.is_empty() {
                ctx.setattr(intern!(py, "dead"), PyList::empty(py))?;
            }
        } else {
            ctx.setattr(intern!(py, "dead"), PyList::empty(py))?;
        }
        Ok(())
    }

    #[inline]
    pub(crate) fn ctx_dead_if_nonempty<'py>(
        &self,
        py: Python<'py>,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        if let Some(rc) = &self.rust_context {
            let dead_obj: Py<PyAny> = {
                let d = rc.get().data_ref(py);
                if let Ok(dl) = d.dead.bind(py).downcast::<PyList>() {
                    if dl.is_empty() {
                        return Ok(None);
                    }
                    return Ok(Some(d.dead.clone_ref(py).into_bound(py)));
                }
                d.dead.clone_ref(py)
            };
            let dead_b = dead_obj.into_bound(py);
            if !dead_b.is_truthy()? {
                return Ok(None);
            }
            return Ok(Some(dead_b));
        }
        let dead_now = self.context.bind(py).getattr(intern!(py, "dead"))?;
        let has_dead = if let Ok(dl) = dead_now.downcast::<PyList>() {
            !dl.is_empty()
        } else {
            dead_now.is_truthy()?
        };
        if has_dead {
            Ok(Some(dead_now))
        } else {
            Ok(None)
        }
    }

    #[inline]
    pub(crate) fn ctx_inc_unsettled(&self, py: Python<'_>) -> PyResult<i64> {
        if let Some(rc) = &self.rust_context {
            let mut d = rc.get().data_mut(py);
            d.unsettled += 1;
            return Ok(d.unsettled);
        }
        let ctx = self.context.bind(py);
        let next = ctx.getattr(intern!(py, "unsettled"))?.extract::<i64>()? + 1;
        ctx.setattr(intern!(py, "unsettled"), next)?;
        Ok(next)
    }

    #[inline]
    pub(crate) fn ctx_reset_unsettled(&self, py: Python<'_>) -> PyResult<()> {
        if let Some(rc) = &self.rust_context {
            rc.get().data_mut(py).unsettled = 0;
            return Ok(());
        }
        self.context.bind(py).setattr(intern!(py, "unsettled"), 0i64)
    }

    #[inline]
    pub(crate) fn lifecycle_in_transition(&self, py: Python<'_>) -> PyResult<bool> {
        if let Some(lc) = &self.lifecycle_core {
            return Ok(lc.borrow(py).inner.in_transition());
        }
        let lifecycle = self.lifecycle.bind(py);
        let lc_core = lifecycle.getattr(intern!(py, "_core"))?;
        if let Ok(cell) = lc_core.downcast::<PyPluginLifecycleCore>() {
            Ok(cell.borrow().inner.in_transition())
        } else {
            lifecycle
                .getattr(intern!(py, "in_transition"))?
                .extract::<bool>()
        }
    }

    pub(crate) fn actions<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.actions.bind(py)
    }

    pub(crate) fn ends<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.ends.bind(py)
    }

    pub(crate) fn owners<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.owners.bind(py)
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
        if self.use_rust_state_types {
            if let (Ok(chars), Ok(data_pm), Ok(index_pm)) = (
                characters.downcast::<PyCharacters>(),
                data.downcast::<PyPersistentMap>(),
                index.bind(py).downcast::<PyPersistentMap>(),
            ) {
                let clock_val = extract_exact_i64(&clock, "clock")?;
                return Ok(Py::new(
                    py,
                    PyRustGameState::from_inner(CoreGameState::new(
                        clock_val,
                        chars.get().inner.clone(),
                        data_pm.get().inner.clone(),
                        index_pm.get().inner.clone(),
                    )),
                )?
                .into_bound(py)
                .into_any());
            }
            return self
                .game_state_cls
                .bind(py)
                .call1((clock, characters, data, index));
        }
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
        if self.use_rust_state_types {
            if let (Ok(act), Ok(data_pm)) = (
                action.downcast::<PyRustAction>(),
                data.downcast::<PyPersistentMap>(),
            ) {
                let core_act = act.get().frozen_core_action(py)?;
                return Ok(Py::new(
                    py,
                    PyRustCharacter::from_arc(Arc::new(CoreCharacter::new(
                        core_act,
                        data_pm.get().inner.clone(),
                    ))),
                )?
                .into_bound(py)
                .into_any());
            }
            return self.character_new_args.bind(py).get_item(0)?.call1((action, data));
        }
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
        if self.use_rust_state_types {
            let parsed_status = if status.is(self.status_in_progress.bind(py)) {
                CoreActionStatus::InProgress
            } else if status.is(self.status_finished.bind(py)) {
                CoreActionStatus::Finished
            } else if status.is(self.status_interrupted.bind(py)) {
                CoreActionStatus::Interrupted
            } else {
                extract_action_status(py, &status)?
            };
            let parsed_interrupted = if interrupted_at.is_none() {
                None
            } else {
                Some(extract_exact_i64(&interrupted_at, "interrupted_at")?)
            };
            if parsed_status == CoreActionStatus::Interrupted && parsed_interrupted.is_none() {
                return Err(PyTypeError::new_err(
                    "interrupted action requires int interrupted_at",
                ));
            }
            let act = CoreAction {
                who: extract_str_key(py, &who)?,
                action_id: extract_str_key(py, &action_id)?,
                action_data: py_to_value(py, &action_data)?,
                start,
                duration,
                status: parsed_status,
                interrupted_at: parsed_interrupted,
                end_settled,
            }
            .validated()
            .map_err(state_err_to_py)?;
            return Ok(Py::new(py, PyRustAction::from_inner(act))?
                .into_bound(py)
                .into_any());
        }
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
    inner: GILProtected<RefCell<EngineState>>,
}

impl PyKernelEngine {
    pub(crate) fn bindings(&self) -> &KernelBindings {
        &self.bindings
    }

    #[inline]
    fn state_ref<'a>(&'a self, py: Python<'a>) -> std::cell::Ref<'a, EngineState> {
        self.inner.get(py).borrow()
    }

    #[inline]
    fn state_mut<'a>(&'a self, py: Python<'a>) -> std::cell::RefMut<'a, EngineState> {
        self.inner.get(py).borrow_mut()
    }

    pub(crate) fn has_hooks(&self, py: Python<'_>, name: &str) -> bool {
        self.state_ref(py).cached_chains.contains_key(name)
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
        let in_native_rule = NATIVE_RULE_SLOTS.with(|s| !s.borrow().is_empty());
        if let Ok(rs) = game.downcast::<PyRustGameState>() {
            let core_g = &rs.get().inner;
            let (next_core, slot) = match who {
                None => (
                    core_g
                        .with_value(None, Arc::from(key), new_val)
                        .map_err(state_err_to_py)?,
                    Slot::Global(Arc::from(key)),
                ),
                Some(w) => {
                    let next = core_g
                        .with_value(Some(w), Arc::from(key), new_val)
                        .map_err(|_| pyo3::exceptions::PyKeyError::new_err(w.to_string()))?;
                    if !in_native_rule && bindings.has_data_only_frames(py)? {
                        let old_c =
                            crate::wrap_characters(py, core_g.characters.clone())?.into_bound(py);
                        let new_c =
                            crate::wrap_characters(py, next.characters.clone())?.into_bound(py);
                        bindings.record_data_only_chars(py, &old_c, &new_c)?;
                    }
                    (next, Slot::Char(Arc::from(w), Arc::from(key)))
                }
            };
            let new_game = Py::new(py, PyRustGameState::from_inner(next_core))?
                .into_bound(py)
                .into_any();
            if !push_native_rule_slot(slot.clone()) && bindings.has_rule_frames(py)? {
                let py_slots = PyList::new(py, [slot_to_py(py, &slot)?])?;
                bindings.record_writes(py, game, &new_game, &py_slots)?;
            }
            return Ok(new_game);
        }
        let clock = game.getattr(intern!(py, "clock"))?;
        let chars = game.getattr(intern!(py, "characters"))?;
        let data = game.getattr(intern!(py, "data"))?;
        let index = game.getattr(intern!(py, "index"))?;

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

    pub(crate) fn has_any_active_hooks(&self, py: Python<'_>, names: &[&str]) -> bool {
        let state = self.state_ref(py);
        names.iter().any(|n| state.cached_chains.contains_key(*n))
    }

    pub(crate) fn read_boundary<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        if let Some(rc) = self.bindings.rust_ctx() {
            let (read_view, boundary) = {
                let d = rc.get().data_ref(py);
                let rv = if d.read_view.is_none(py) {
                    None
                } else {
                    Some(d.read_view.clone_ref(py))
                };
                (rv, d.boundary.clone_ref(py))
            };
            if let Some(rv) = read_view {
                rv.bind(py).call_method0(intern!(py, "mark_untracked"))?;
            }
            return Ok(boundary.into_bound(py));
        }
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
            let track = b.track_state();
            if let Some(ref tup) = *track
                .materialized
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
        in_resolve: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        if let Ok(nb) = val.downcast::<PyNativeEffectBatch>() {
            let b = nb.get();
            if in_resolve {
                // Keep `settled = false` so `resolve_internal` verifies that the host hook
                // did not drop any materialized effect, without allocating a Python `Changelist`.
                let tup = b.materialize_tuple(py)?;
                return Ok(tup.into_any());
            }
            b.mark_settled();
            let tup = b.materialize_tuple(py)?;
            return self.tracked_obj(py, tup.into_any());
        }
        Ok(val)
    }

    fn run_outputs_internal<'py>(
        &self,
        py: Python<'py>,
        outputs: &[(usize, CachedOutputEntry)],
        result: Bound<'py, PyAny>,
        after_order: Option<usize>,
        in_resolve: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let last_idx = outputs
            .iter()
            .rposition(|(ord, _)| after_order.is_none_or(|ao| *ord > ao));
        let any_host_after = |start_idx: usize| -> bool {
            outputs[start_idx..]
                .iter()
                .any(|(ord, _)| after_order.is_none_or(|ao| *ord > ao))
        };

        let mut current = if let Ok(nb) = result.downcast::<PyNativeEffectBatch>() {
            record_native_batch_for_resolve(nb.get());
            result
        } else if !in_resolve || (last_idx.is_some() && any_host_after(0)) {
            self.tracked_obj(py, result)?
        } else {
            result
        };

        let Some(last_i) = last_idx else {
            return Ok(current);
        };

        let mut native_hits: u64 = 0;
        let mut host_hits: u64 = 0;
        for (idx, (order, entry)) in outputs.iter().enumerate() {
            if after_order.is_none_or(|ao| *order > ao) {
                let next_res = match entry {
                    CachedOutputEntry::Native { func, fallback } => match func(py, self, &current)? {
                        Some(obj) => {
                            native_hits += 1;
                            obj.into_bound(py)
                        }
                        None => {
                            let host_in =
                                self.materialize_if_native_batch(py, current, in_resolve)?;
                            host_hits += 1;
                            fallback.bind(py).call1((host_in,))?
                        }
                    },
                    CachedOutputEntry::Host(cb_obj) => {
                        let host_in = self.materialize_if_native_batch(py, current, in_resolve)?;
                        host_hits += 1;
                        cb_obj.bind(py).call1((host_in,))?
                    }
                };
                if let Ok(nb) = next_res.downcast::<PyNativeEffectBatch>() {
                    record_native_batch_for_resolve(nb.get());
                    current = next_res;
                } else if !in_resolve || (idx < last_i && any_host_after(idx + 1)) {
                    current = self.tracked_obj(py, next_res)?;
                } else {
                    current = next_res;
                }
            }
        }
        if native_hits != 0 || host_hits != 0 {
            let mut st = self.state_mut(py);
            st.stats.native_output_hits += native_hits;
            st.stats.host_output_hits += host_hits;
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
            let state = self.state_ref(py);
            state.native_bodies.get(name).map(|nb| {
                (
                    nb.func.clone(),
                    nb.orig_body.clone_ref(py),
                    nb.name_py.clone_ref(py),
                )
            })
        };
        if let Some((func, orig_body, name_py)) = native_body_opt {
            let cur_body = self.bindings.bodies.bind(py).get_item(name_py.bind(py))?;
            if cur_body.is(orig_body.bind(py)) {
                if let Some(res) = func(py, self, args)? {
                    self.state_mut(py).stats.native_body_hits += 1;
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
        self.send_internal_impl(py, name, args, false)
    }

    fn send_internal_impl<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        args: &Bound<'py, PyTuple>,
        in_resolve: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let chain_opt = {
            let mut st = self.state_mut(py);
            st.stats.sends += 1;
            st.cached_chains.get(name).cloned()
        };
        let Some(chain) = chain_opt else {
            let res = self.call_body_internal(py, name, args)?;
            if let Ok(nb) = res.downcast::<PyNativeEffectBatch>() {
                record_native_batch_for_resolve(nb.get());
                return Ok(res);
            }
            if in_resolve {
                return Ok(res);
            }
            return self.tracked_obj(py, res);
        };

        let mut cur_args: Bound<'py, PyTuple> = args.clone();
        let mut native_in: u64 = 0;
        let mut host_in: u64 = 0;
        for (order, entry) in &chain.inputs {
            let next_val = match entry {
                CachedInputEntry::Native { func, fallback } => match func(py, self, &cur_args)? {
                    Some(obj) => {
                        native_in += 1;
                        obj.into_bound(py)
                    }
                    None => {
                        host_in += 1;
                        fallback.bind(py).call1(&cur_args)?
                    }
                },
                CachedInputEntry::Host(cb_obj) => {
                    host_in += 1;
                    cb_obj.bind(py).call1(&cur_args)?
                }
            };

            if next_val.is_instance(self.bindings.intercept_cls.bind(py))? {
                if native_in != 0 || host_in != 0 {
                    let mut st = self.state_mut(py);
                    st.stats.native_input_hits += native_in;
                    st.stats.host_input_hits += host_in;
                }
                let val = next_val.getattr(intern!(py, "value"))?;
                return self.run_outputs_internal(py, &chain.outputs, val, Some(*order), in_resolve);
            }
            cur_args = ensure_py_tuple(py, &next_val)?;
        }
        if native_in != 0 || host_in != 0 {
            let mut st = self.state_mut(py);
            st.stats.native_input_hits += native_in;
            st.stats.host_input_hits += host_in;
        }

        let body_res = self.call_body_internal(py, name, &cur_args)?;
        self.run_outputs_internal(py, &chain.outputs, body_res, None, in_resolve)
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
        if self.bindings.ctx_phase_tag(py)? != PhaseTag::Settle {
            let prev_action = self.bindings.ctx_current_action(py)?;
            let prev_window = self.bindings.ctx_current_time_window(py)?;
            let res = f();
            let restore_action = self.bindings.ctx_set_current_action(py, &prev_action);
            let restore_window = self.bindings.ctx_set_current_time_window(py, &prev_window);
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
        self.bindings.ctx_clear_dead_if_nonempty(py)?;
        let batch_guard = ResolveBatchFrameGuard::enter();
        let result = self.send_internal_impl(py, name, args, true)?;

        let dead_opt = self.bindings.ctx_dead_if_nonempty(py)?;
        if dead_opt.is_none() {
            self.mark_settled_only(py, &result)?;
            let tracked_batches = batch_guard.take_frame();
            let has_unsettled = tracked_batches
                .iter()
                .any(|(tr, _)| !tr.settled.load(Ordering::Relaxed));
            if !has_unsettled {
                return Ok(result);
            }
            // Fast path when `result` is a small flat tuple (e.g. host output hook appended to
            // a materialized NativeEffectBatch): check pointer identity directly with zero HashSet.
            if let Ok(res_tup) = result.downcast::<PyTuple>() {
                let res_len = res_tup.len();
                if res_len <= 16 {
                    let mut all_present = true;
                    'outer: for (tr, _) in &tracked_batches {
                        if !tr.settled.load(Ordering::Relaxed) {
                            let guard = tr
                                .materialized
                                .lock()
                                .expect("NativeEffectBatch materialized lock poisoned");
                            let Some(ref tup) = *guard else {
                                all_present = false;
                                break;
                            };
                            let mat_bound = tup.bind(py);
                            if res_tup.as_any().is(mat_bound.as_any()) {
                                continue;
                            }
                            for item in mat_bound.iter() {
                                let ptr = item.as_ptr();
                                let mut found = false;
                                for r_item in res_tup.iter() {
                                    if r_item.as_ptr() == ptr {
                                        found = true;
                                        break;
                                    }
                                }
                                if !found {
                                    all_present = false;
                                    break 'outer;
                                }
                            }
                        }
                    }
                    if all_present {
                        return Ok(result);
                    }
                }
            }
            let mut final_ids: HashSet<usize> = HashSet::new();
            self.collect_settled_ids(py, &result, &mut final_ids)?;
            for (tr, label) in tracked_batches {
                if !tr.settled.load(Ordering::Relaxed) {
                    let guard = tr
                        .materialized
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
        for (tr, label) in tracked_batches {
            if !tr.settled.load(Ordering::Relaxed) {
                let guard = tr
                    .materialized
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

        let dead_now = dead_opt.unwrap();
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

    #[inline]
    fn sched_core_matches(
        core: &PyActionSchedulerCore,
        game: &Bound<'_, PyAny>,
        ends: &Bound<'_, PyAny>,
    ) -> PyResult<bool> {
        let Some(ref synced) = core.synced_state else {
            return Ok(false);
        };
        if synced.as_ptr() != game.as_ptr() {
            return Ok(false);
        }
        let Some(ref ends_ref) = core.ends_ref else {
            return Ok(false);
        };
        if ends_ref.as_ptr() != ends.as_ptr() {
            return Ok(false);
        }
        Ok(core.ends_len == ends.len()?)
    }

    fn scheduler_is_synced(
        &self,
        py: Python<'_>,
        sched: &Bound<'_, PyAny>,
        game: &Bound<'_, PyAny>,
        ends: &Bound<'_, PyAny>,
    ) -> PyResult<bool> {
        if let Some(core_cell) = self.bindings.sched_core_for(py, sched) {
            return Self::sched_core_matches(&core_cell.borrow(), game, ends);
        }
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
        if let Some(core_cell) = self.bindings.sched_core_for(py, sched) {
            let mut core_mut = core_cell.borrow_mut();
            if needs_rebuild || !Self::sched_core_matches(&core_mut, before, ends)? {
                core_mut.synced_state = None;
                return Ok(());
            }
            if touched.is_empty() {
                core_mut.synced_state = Some(after.clone().unbind());
                return Ok(());
            }
            if let Ok(rs) = after.downcast::<PyRustGameState>() {
                let chars = &rs.get().inner.characters;
                for who in touched {
                    match chars.get(who.as_ref()) {
                        None => core_mut.inner.on_action_change(who.clone(), None),
                        Some(ch) => {
                            let act = &ch.action;
                            core_mut.inner.on_action_change(
                                who.clone(),
                                Some(ActionMeta::new(
                                    act.action_id.clone(),
                                    act.end_time(),
                                    act.end_settled,
                                    act.status == CoreActionStatus::InProgress,
                                )),
                            );
                        }
                    }
                }
            } else {
                let after_chars = after.getattr(intern!(py, "characters"))?;
                for who in touched {
                    let ch = after_chars.call_method1(intern!(py, "get"), (who.as_ref(),))?;
                    if ch.is_none() {
                        core_mut.inner.on_action_change(who.clone(), None);
                    } else {
                        let act = ch.getattr(intern!(py, "action"))?;
                        let aid: String = act.getattr(intern!(py, "action_id"))?.extract()?;
                        let status = act.getattr(intern!(py, "status"))?;
                        let is_in_progress = status.is(self.bindings.status_in_progress.bind(py));
                        let end_time: i64 = if status.is(self.bindings.status_interrupted.bind(py))
                        {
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
            }
            core_mut.synced_state = Some(after.clone().unbind());
            return Ok(());
        }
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
            let mut core_mut = core_cell.borrow_mut();
            if let Ok(rs) = after.downcast::<PyRustGameState>() {
                let chars = &rs.get().inner.characters;
                for who in touched {
                    match chars.get(who.as_ref()) {
                        None => core_mut.inner.on_action_change(who.clone(), None),
                        Some(ch) => {
                            let act = &ch.action;
                            core_mut.inner.on_action_change(
                                who.clone(),
                                Some(ActionMeta::new(
                                    act.action_id.clone(),
                                    act.end_time(),
                                    act.end_settled,
                                    act.status == CoreActionStatus::InProgress,
                                )),
                            );
                        }
                    }
                }
            } else {
                let after_chars = after.getattr(intern!(py, "characters"))?;
                for who in touched {
                    let ch = after_chars.call_method1(intern!(py, "get"), (who.as_ref(),))?;
                    if ch.is_none() {
                        core_mut.inner.on_action_change(who.clone(), None);
                    } else {
                        let act = ch.getattr(intern!(py, "action"))?;
                        let aid: String = act.getattr(intern!(py, "action_id"))?.extract()?;
                        let status = act.getattr(intern!(py, "status"))?;
                        let is_in_progress = status.is(self.bindings.status_in_progress.bind(py));
                        let end_time: i64 = if status.is(self.bindings.status_interrupted.bind(py))
                        {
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
            }
            core_mut.synced_state = Some(after.clone().unbind());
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
        if let Some(core_cell) = self.bindings.trig_core_for(py, triggers) {
            if roster_touched.is_empty() {
                let mut cm = core_cell.borrow_mut();
                if needs_rebuild
                    || cm.synced_state.as_ref().map(|s| s.as_ptr()) != Some(before.as_ptr())
                {
                    cm.synced_state = None;
                    return Ok(());
                }
                if changed_slots.is_empty() {
                    cm.synced_state = Some(after.clone().unbind());
                    return Ok(());
                }
                if cm.use_core {
                    let apply_res = cm.inner.apply_delta_with_roster(changed_slots, &[], false);
                    if let Err(err) = apply_res {
                        let py_err = trigger_err_to_py(err);
                        if py_err.is_instance_of::<PyTypeError>(py) {
                            cm.synced_state = None;
                            return Ok(());
                        }
                        return Err(py_err);
                    }
                    cm.synced_state = Some(after.clone().unbind());
                    return Ok(());
                }
            }
        }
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

    fn scheduler_synced_core<'py>(
        &self,
        py: Python<'py>,
        sched: &Bound<'py, PyAny>,
        game: &Bound<'py, PyAny>,
        ends: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Bound<'py, PyActionSchedulerCore>>> {
        if let Some(core_cell) = self.bindings.sched_core_for(py, sched) {
            if Self::sched_core_matches(&core_cell.borrow(), game, ends)? {
                return Ok(Some(core_cell.clone()));
            }
            return Ok(None);
        }
        if !self.scheduler_is_synced(py, sched, game, ends)? {
            return Ok(None);
        }
        let core_obj = sched.getattr(intern!(py, "_core"))?;
        Ok(core_obj.downcast::<PyActionSchedulerCore>().ok().cloned())
    }

    #[inline]
    fn world_rt_if_active<'py>(&self, py: Python<'py>) -> PyResult<Option<&Bound<'py, PyAny>>> {
        let Some(rt) = &self.bindings.world_rt else {
            return Ok(None);
        };
        let bound = rt.bind(py);
        if bound.getattr(intern!(py, "_world"))?.is_none() {
            return Ok(None);
        }
        Ok(Some(bound))
    }

    fn world_rt_enter_read_only(&self, py: Python<'_>) -> PyResult<Option<Py<PyAny>>> {
        let Some(rt) = &self.bindings.world_rt else {
            return Ok(None);
        };
        let token = rt.bind(py).call_method0(intern!(py, "enter_read_only"))?;
        Ok(Some(token.unbind()))
    }

    fn world_rt_exit_read_only(&self, py: Python<'_>, token: Option<Py<PyAny>>) -> PyResult<()> {
        let (Some(rt), Some(tok)) = (&self.bindings.world_rt, token) else {
            return Ok(());
        };
        rt.bind(py)
            .call_method1(intern!(py, "exit_read_only"), (tok,))?;
        Ok(())
    }

    fn world_rt_sync_action(
        &self,
        py: Python<'_>,
        before: &Bound<'_, PyAny>,
        after: &Bound<'_, PyAny>,
        who_s: &str,
        act: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        if let Some(rt) = self.world_rt_if_active(py)? {
            let sub = self.bindings.ctx_sub(py)?;
            rt.call_method1(
                intern!(py, "sync_legacy_action_change"),
                (before, after, who_s, act, sub),
            )?;
        }
        Ok(())
    }

    fn apply_effects_internal(
        &self,
        py: Python<'_>,
        effects: &Bound<'_, PyAny>,
        cause: &str,
    ) -> PyResult<()> {
        let has_apply_hooks = self.has_hooks(py, HOOK_APPLY_EFFECTS);
        if has_apply_hooks {
            let prev = self.bindings.ctx_commit_cause(py)?;
            let cause_py = PyString::new(py, cause).into_any();
            self.bindings.ctx_set_commit_cause(py, &cause_py)?;
            let eff_arg = if let Ok(nb) = effects.downcast::<PyNativeEffectBatch>() {
                let b = nb.get();
                b.mark_settled();
                b.materialize_tuple(py)?.into_any()
            } else {
                effects.clone()
            };
            let args = PyTuple::new(py, [eff_arg.unbind()])?;
            let res = self.send_internal(py, HOOK_APPLY_EFFECTS, &args);
            self.bindings.ctx_set_commit_cause(py, &prev)?;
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
            if let Some(rt) = self.world_rt_if_active(py)? {
                let prev_cause = self.bindings.ctx_commit_cause(py)?;
                self.bindings.ctx_set_commit_cause_direct(py)?;
                let ends = self.bindings.ends(py);
                let sync_res = rt.call_method1(
                    intern!(py, "sync_legacy_before_effects"),
                    (self.bindings.context(py), ends, cause),
                );
                let restore_res = self.bindings.ctx_set_commit_cause(py, &prev_cause);
                restore_res?;
                sync_res?;
            }
            self.state_mut(py).stats.apply_rounds += 1;
            return Ok(());
        }

        // Fast path: execute `kernel.ApplyEffects` directly in Rust without Python round-trip.
        let prev_cause = self.bindings.ctx_commit_cause(py)?;
        self.bindings.ctx_set_commit_cause_direct(py)?;
        let owners = self.bindings.owners(py);
        let ends = self.bindings.ends(py);
        let run_res: PyResult<()> = (|| {
            if let Some(rt) = self.world_rt_if_active(py)? {
                rt.call_method1(
                    intern!(py, "sync_legacy_before_effects"),
                    (self.bindings.context(py), ends, cause),
                )?;
            }
            let before = self.bindings.ctx_state(py)?;
            let round =
                self.apply_round_core(py, before.clone(), effects, owners, true, cause, true)?;
            let after = round.after;
            self.bindings.ctx_set_state(py, &after)?;
            let sched = self.bindings.ctx_scheduler(py)?;
            self.scheduler_apply_delta_fast(
                py,
                &sched,
                &before,
                &after,
                &round.touched,
                round.needs_rebuild,
                ends,
            )?;
            let triggers = self.bindings.ctx_triggers(py)?;
            self.triggers_apply_delta_fast(
                py,
                &triggers,
                &before,
                &after,
                &round.changed_slots,
                &round.roster_touched,
                round.trig_needs_rebuild,
            )?;
            if let Some(rt) = self.world_rt_if_active(py)? {
                rt.call_method1(
                    intern!(py, "sync_legacy_after_effects"),
                    (self.bindings.context(py), &before, &after, cause, ends),
                )?;
            }

            let mut dispatched_notice = false;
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
                            dispatched_notice = true;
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
                        dispatched_notice = true;
                        self.send_internal(py, port_name, &n_args)?;
                    }
                }
            }
            if dispatched_notice {
                if let Some(rt) = self.world_rt_if_active(py)? {
                    rt.call_method1(
                        intern!(py, "sync_legacy_after_notices"),
                        (self.bindings.context(py), ends),
                    )?;
                }
            }
            Ok(())
        })();
        let restore_res = self.bindings.ctx_set_commit_cause(py, &prev_cause);
        restore_res?;
        run_res
    }

    pub(crate) fn preview_effects<'py>(
        &self,
        py: Python<'py>,
        game: Bound<'py, PyAny>,
        effects: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let owners = self.bindings.owners(py);
        let round = self.apply_round_core(py, game, effects, owners, false, "direct", true)?;
        Ok(round.after)
    }

    fn set_action_internal_str(
        &self,
        py: Python<'_>,
        who_s: &str,
        act: &Bound<'_, PyAny>,
        ends: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let before = self.bindings.ctx_state(py)?;
        let (after, rust_act_meta) = if let (Ok(rs), Ok(ra)) = (
            before.downcast::<PyRustGameState>(),
            act.downcast::<PyRustAction>(),
        ) {
            let core_act = ra.get().frozen_core_action(py)?;
            let meta = ActionMeta::new(
                core_act.action_id.clone(),
                core_act.end_time(),
                core_act.end_settled,
                core_act.status == CoreActionStatus::InProgress,
            );
            let next_core = rs
                .get()
                .inner
                .with_action(who_s, core_act)
                .map_err(|_| pyo3::exceptions::PyKeyError::new_err(who_s.to_string()))?;
            let next_py = Py::new(py, PyRustGameState::from_inner(next_core))?
                .into_bound(py)
                .into_any();
            (next_py, Some(meta))
        } else {
            let who_py = PyString::new(py, who_s);
            let chars = before.getattr(intern!(py, "characters"))?;
            let orig_ch = chars.get_item(&who_py)?;
            let new_ch = self
                .bindings
                .new_character(py, act.clone(), orig_ch.getattr(intern!(py, "data"))?)?;
            let new_chars = chars.call_method1(intern!(py, "set"), (&who_py, new_ch))?;
            let next_py = self.bindings.new_game_state(
                py,
                before.getattr(intern!(py, "clock"))?,
                new_chars,
                before.getattr(intern!(py, "data"))?,
                before.getattr(intern!(py, "index"))?.unbind(),
            )?;
            (next_py, None)
        };
        self.bindings.ctx_set_state(py, &after)?;

        let sched = self.bindings.ctx_scheduler(py)?;
        if let Some(core_cell) = self.bindings.sched_core_for(py, &sched) {
            let mut core_mut = core_cell.borrow_mut();
            if Self::sched_core_matches(&core_mut, &before, ends)? {
                let meta = if let Some(m) = rust_act_meta {
                    m
                } else {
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
                    ActionMeta::new(aid, end_time, end_settled, is_in_progress)
                };
                core_mut.inner.on_action_change(who_s, Some(meta));
                core_mut.synced_state = Some(after.clone().unbind());
            } else {
                core_mut.synced_state = None;
            }
        } else if self.scheduler_is_synced(py, &sched, &before, ends)? {
            let core_obj = sched.getattr(intern!(py, "_core"))?;
            if let Ok(core_cell) = core_obj.downcast::<PyActionSchedulerCore>() {
                let meta = if let Some(m) = rust_act_meta {
                    m
                } else {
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
                    ActionMeta::new(aid, end_time, end_settled, is_in_progress)
                };
                let mut core_mut = core_cell.borrow_mut();
                core_mut.inner.on_action_change(who_s, Some(meta));
                core_mut.synced_state = Some(after.clone().unbind());
            } else {
                sched.call_method1(
                    intern!(py, "on_action_change"),
                    (&before, &after, who_s, act, ends),
                )?;
            }
        } else {
            sched.setattr(intern!(py, "_synced_state"), py.None())?;
        }

        let triggers = self.bindings.ctx_triggers(py)?;
        if let Some(core_cell) = self.bindings.trig_core_for(py, &triggers) {
            let mut cm = core_cell.borrow_mut();
            if cm.synced_state.as_ref().map(|s| s.as_ptr()) == Some(before.as_ptr()) {
                if cm.use_core {
                    cm.inner
                        .on_action_change(who_s, true, true)
                        .map_err(trigger_err_to_py)?;
                    cm.synced_state = Some(after.clone().unbind());
                } else {
                    drop(cm);
                    triggers.call_method1(
                        intern!(py, "on_action_change"),
                        (&before, &after, who_s),
                    )?;
                }
            } else {
                cm.synced_state = None;
            }
        } else if triggers.getattr(intern!(py, "_synced_state"))?.is(&before) {
            let use_core: bool = triggers.getattr(intern!(py, "_use_core"))?.extract()?;
            let mut handled = false;
            if use_core {
                let core_obj = triggers.getattr(intern!(py, "_core"))?;
                if let Ok(core_cell) = core_obj.downcast::<PyTriggerTrackerCore>() {
                    let mut cm = core_cell.borrow_mut();
                    cm.inner
                        .on_action_change(who_s, true, true)
                        .map_err(trigger_err_to_py)?;
                    cm.synced_state = Some(after.clone().unbind());
                    handled = true;
                }
            }
            if !handled {
                triggers.call_method1(
                    intern!(py, "on_action_change"),
                    (&before, &after, who_s),
                )?;
            }
        } else {
            triggers.setattr(intern!(py, "_synced_state"), py.None())?;
        }
        self.world_rt_sync_action(py, &before, &after, who_s, act)?;
        Ok(())
    }

    fn set_action_internal(
        &self,
        py: Python<'_>,
        who: &Bound<'_, PyAny>,
        act: &Bound<'_, PyAny>,
        ends: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let who_s: &str = who.extract()?;
        self.set_action_internal_str(py, who_s, act, ends)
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
            py_router_is_none,
        } = opts;
        // Respect tests that patch `core._commit_hooks._router = None`.
        let commit_hooks_obj = self.bindings.commit_hooks.bind(py);
        let router_is_none = match py_router_is_none {
            Some(v) => v,
            None => commit_hooks_obj.getattr(intern!(py, "_router"))?.is_none(),
        };
        if router_is_none {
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
            let state = self.state_ref(py);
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
            let has_loaded = { self.state_ref(py).commit_router.has_loaded() };
            if !has_loaded {
                return Ok((after, needs_rebuild, trig_needs_rebuild));
            }
        }

        // Build full delta key sets from Rust slots so matched maintainers see every changed key.
        let mut char_map: HashMap<Arc<str>, BTreeSet<Arc<str>>, FxBuildHasher> =
            HashMap::with_capacity_and_hasher(4, FxBuildHasher);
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
            if !same_py_map_or_chars(&before_chars, &after_chars) {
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
                    if same_py_map_or_chars(&bd, &ad) {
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
            if !same_py_map_or_chars(&before_data, &after_data) {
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
            let state = self.state_ref(py);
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
                let state = self.state_ref(py);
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
                    self.state_mut(py).stats.native_maintainer_hits += 1;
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

            self.state_mut(py).stats.host_maintainer_hits += 1;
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
                if !same_py_map_or_chars(&nxt_chars, &cur_chars) {
                    let nxt_id = py_chars_identity(&nxt_chars);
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

    fn lookup_native_batch_rule(
        &self,
        py: Python<'_>,
        key_str: &str,
    ) -> PyResult<Option<NativeBatchRuleFn>> {
        let entry_opt = {
            let state = self.state_ref(py);
            state.native_batch_rules.get(key_str).and_then(|nb| {
                let rule_name_s = nb.name_py.bind(py).to_str().ok()?;
                if !state.cached_chains.contains_key(rule_name_s) {
                    Some((
                        nb.func.clone(),
                        nb.orig_body.clone_ref(py),
                        nb.name_py.clone_ref(py),
                    ))
                } else {
                    None
                }
            })
        };
        let Some((func, orig_body, name_py)) = entry_opt else {
            return Ok(None);
        };
        let cur_body = self.bindings.bodies.bind(py).get_item(name_py.bind(py))?;
        if cur_body.is(orig_body.bind(py)) {
            Ok(Some(func))
        } else {
            Ok(None)
        }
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
        let native_body_opt = {
            let state = self.state_ref(py);
            state.native_rule_bodies.get(key_str).and_then(|nb| {
                let rule_name_s = nb.name_py.bind(py).to_str().ok()?;
                if !state.cached_chains.contains_key(rule_name_s) {
                    Some((
                        nb.func.clone(),
                        nb.orig_body.clone_ref(py),
                        nb.name_py.clone_ref(py),
                    ))
                } else {
                    None
                }
            })
        };

        let rule_args = PyTuple::new(py, [cur_game.clone().unbind(), change_obj.unbind()])?;
        if let Some((func, orig_body, name_py)) = native_body_opt {
            let cur_body = self.bindings.bodies.bind(py).get_item(name_py.bind(py))?;
            if cur_body.is(orig_body.bind(py)) {
                let slots_guard = NativeRuleSlotsGuard::enter();
                if let Some(res_obj) = func(py, self, &rule_args)? {
                    {
                        let mut st = self.state_mut(py);
                        st.stats.sends += 1;
                        st.stats.native_body_hits += 1;
                    }
                    let new_game = res_obj.into_bound(py);
                    if !new_game.is_instance_of::<PyRustGameState>()
                        && !new_game.is_instance(self.bindings.game_state_cls.bind(py))?
                    {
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

        let mut rule_name = String::with_capacity(6 + key_str.len());
        rule_name.push_str("apply ");
        rule_name.push_str(key_str);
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
        if !new_game.is_instance_of::<PyRustGameState>()
            && !new_game.is_instance(self.bindings.game_state_cls.bind(py))?
        {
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

    #[allow(clippy::too_many_arguments)]
    fn apply_py_effect_item<'py>(
        &self,
        py: Python<'py>,
        e: &Bound<'py, PyAny>,
        owners: &Bound<'py, PyAny>,
        batch: &mut Option<RustCommitBatch<'py>>,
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
        let e_type = e.get_type();
        let sc_cls = ec.state_change_cls.bind(py);
        let chg_cls = ec.change_cls.bind(py);
        if e_type.is(sc_cls) || e.is_instance(sc_cls)? {
            let b = match batch {
                Some(b) => b,
                None => batch.insert(RustCommitBatch::new(py, cur_game.clone())?),
            };
            let (who_arc, key_arc) = b.apply_py_state_change(py, &self.bindings, e, owners)?;
            if collect_delta {
                match who_arc {
                    None => changed_slots.push(Slot::Global(key_arc)),
                    Some(w) => changed_slots.push(Slot::Char(w, key_arc)),
                }
            }
        } else if e_type.is(chg_cls) || e.is_instance(chg_cls)? {
            let key_obj = e.getattr(intern!(py, "key"))?;
            if !owners.contains(&key_obj)? {
                return Err(PyRuntimeError::new_err(format!(
                    "{} has no owner's rule",
                    key_obj.str()?
                )));
            }
            let key_str: &str = if key_obj.is_exact_instance_of::<PyString>() {
                key_obj.extract()?
            } else {
                ""
            };
            let key_owned: String;
            let key_ref: &str = if !key_str.is_empty() {
                key_str
            } else {
                key_owned = key_obj.str()?.extract()?;
                &key_owned
            };
            if let Some(batch_rule_fn) = self.lookup_native_batch_rule(py, key_ref)? {
                let op_obj = e.getattr(intern!(py, "op"))?;
                if op_obj.is_exact_instance_of::<PyString>() {
                    let op_s: &str = op_obj.extract()?;
                    let who_obj = e.getattr(intern!(py, "who"))?;
                    let who_arc: Option<Arc<str>> = if who_obj.is_none() {
                        None
                    } else {
                        Some(extract_str_key(py, &who_obj)?)
                    };
                    let key_arc: Arc<str> = Arc::from(key_ref);
                    let operand_obj = e.getattr(intern!(py, "operand"))?;
                    let operand_val = py_to_value(py, &operand_obj)?;
                    let payload = ChangePayload {
                        who: who_arc.clone(),
                        key: key_arc.clone(),
                        op: Arc::from(op_s),
                        operand: operand_val,
                        reason: Value::Null,
                    };
                    let b = match batch {
                        Some(b) => b,
                        None => batch.insert(RustCommitBatch::new(py, cur_game.clone())?),
                    };
                    if let Some(res) = batch_rule_fn(py, b, &payload) {
                        let changed = res?;
                        {
                            let mut st = self.state_mut(py);
                            st.stats.sends += 1;
                            st.stats.native_body_hits += 1;
                        }
                        if changed && collect_delta {
                            match who_arc {
                                None => changed_slots.push(Slot::Global(key_arc)),
                                Some(w) => changed_slots.push(Slot::Char(w, key_arc)),
                            }
                        }
                        return Ok(());
                    }
                }
            }
            let finished = match batch.take() {
                Some(b) => b.finish(py, &self.bindings, changed_slots, roster_touched)?,
                None => cur_game.clone(),
            };
            let next_game = self.apply_change_rule(
                py,
                finished,
                key_ref,
                e.clone(),
                track,
                collect_delta,
                needs_rebuild,
                trig_needs_rebuild,
                changed_slots,
            )?;
            *cur_game = next_game;
        } else if e.is_instance(ec.interrupt_cls.bind(py))? {
            let who_arc = extract_str_key(py, &e.getattr(intern!(py, "who"))?)?;
            let b = match batch {
                Some(b) => b,
                None => batch.insert(RustCommitBatch::new(py, cur_game.clone())?),
            };
            if b.apply_interrupt(py, &self.bindings, &who_arc)? {
                touched.insert(who_arc.clone());
                if track {
                    changed_slots.push(Slot::CharAction(who_arc));
                }
            }
        } else if e.is_instance(ec.add_character_cls.bind(py))? {
            let who_arc = extract_str_key(py, &e.getattr(intern!(py, "who"))?)?;
            let data_pm = extract_data_pm(py, &e.getattr(intern!(py, "data"))?)?;
            let b = match batch {
                Some(b) => b,
                None => batch.insert(RustCommitBatch::new(py, cur_game.clone())?),
            };
            b.apply_add_character(py, &self.bindings, &who_arc, data_pm)?;
            touched.insert(who_arc.clone());
            if collect_delta {
                roster_touched.insert(who_arc);
            }
        } else if e.is_instance(ec.remove_character_cls.bind(py))? {
            let who_arc = extract_str_key(py, &e.getattr(intern!(py, "who"))?)?;
            let b = match batch {
                Some(b) => b,
                None => batch.insert(RustCommitBatch::new(py, cur_game.clone())?),
            };
            b.apply_remove_character(&who_arc)?;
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
        self.state_mut(py).stats.apply_rounds += 1;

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
            self.state_ref(py).commit_router.has_loaded()
        };
        let collect_delta = track || has_maintainers;

        let mut cur_game = game;
        let mut batch: Option<RustCommitBatch<'py>> = None;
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
                let state = self.state_ref(py);
                if !state.commit_router.has_loaded() {
                    true
                } else {
                    let mut seen_unwatched_char: Vec<&str> = Vec::new();
                    let mut hit = false;
                    for eff in nb_ref.effects() {
                        match eff {
                            Effect::StateChange {
                                who: Some(_), key, ..
                            } => {
                                let k_str = key.as_ref();
                                if !seen_unwatched_char.iter().any(|&k| k == k_str) {
                                    if state.commit_router.is_char_key_watched(k_str) {
                                        hit = true;
                                        break;
                                    }
                                    seen_unwatched_char.push(k_str);
                                }
                            }
                            Effect::StateChange { who: None, key, .. } => {
                                if state.commit_router.is_global_key_watched(key.as_ref()) {
                                    hit = true;
                                    break;
                                }
                            }
                            Effect::Change(_) => {
                                hit = true;
                                break;
                            }
                            Effect::AddCharacter { .. } | Effect::RemoveCharacter { .. } => {
                                if state.commit_router.is_roster_watched() {
                                    hit = true;
                                    break;
                                }
                            }
                            Effect::Interrupt { .. } | Effect::Notice { .. } => {}
                        }
                    }
                    !hit
                }
            } else {
                false
            };
            let trig_core_for_filter: Option<Bound<'py, PyTriggerTrackerCore>> =
                if batch_has_no_maintainer_hit {
                    let triggers = self.bindings.ctx_triggers(py)?;
                    if let Some(core_cell) = self.bindings.trig_core_for(py, &triggers) {
                        let c = core_cell.borrow();
                        if c.use_core
                            && c.synced_state.as_ref().map(|s| s.as_ptr())
                                == Some(round_before.as_ptr())
                            && !c.inner.has_char_all_subs()
                        {
                            Some(core_cell.clone())
                        } else {
                            None
                        }
                    } else if triggers.getattr(intern!(py, "_synced_state"))?.is(&round_before) {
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
            // Ultra-fast path for single-effect StateChange on PyRustGameState: zero RustCommitBatch / HashMap alloc.
            let mut handled_single_sc = false;
            if nb_ref.py_effects().is_empty()
                && nb_ref.effects().len() == 1
                && !self.bindings.has_data_only_frames(py)?
                && !self.bindings.has_rule_frames(py)?
            {
                if let (
                    Effect::StateChange { who, key, old, new },
                    Ok(rs),
                ) = (&nb_ref.effects()[0], cur_game.downcast::<PyRustGameState>())
                {
                    let k_str = key.as_ref();
                    if owners.is_truthy()? && owners.contains(k_str)? {
                        return Err(PyRuntimeError::new_err(format!(
                            "{key} changes only by its owner's rule"
                        )));
                    }
                    let core_g = &rs.get().inner;
                    let cur_opt: Option<&Value> = match who {
                        None => core_g.data.get(k_str),
                        Some(w) => {
                            let Some(ch) = core_g.characters.get(w.as_ref()) else {
                                return Err(PyRuntimeError::new_err(format!(
                                    "{w} is not in the game"
                                )));
                            };
                            ch.data.get(k_str)
                        }
                    };
                    let matches = match cur_opt {
                        Some(cur) => cur.py_eq(old),
                        None => matches!(old, Value::Null),
                    };
                    if !matches {
                        let current = cur_opt.cloned().unwrap_or(Value::Null);
                        let cur_py = value_to_py(py, &current)?;
                        let old_py = value_to_py(py, old)?;
                        let new_py = value_to_py(py, new)?;
                        let sc = self.bindings.new_state_change(
                            py,
                            who.as_deref(),
                            k_str,
                            old_py,
                            new_py,
                        )?;
                        return Err(PyRuntimeError::new_err(format!(
                            "{} does not follow {}",
                            sc.str()?,
                            cur_py.bind(py).repr()?
                        )));
                    }
                    let next_core = core_g
                        .with_value(who.as_deref(), key.clone(), new.clone())
                        .map_err(state_err_to_py)?;
                    cur_game = Py::new(py, PyRustGameState::from_inner(next_core))?
                        .into_bound(py)
                        .into_any();
                    if collect_delta {
                        match who {
                            None => changed_slots.push(Slot::Global(key.clone())),
                            Some(w) => {
                                let push_slot = !can_filter_char_slots
                                    || trig_core_for_filter.as_ref().is_some_and(|c| {
                                        c.borrow().inner.is_char_key_watched(k_str)
                                    });
                                if push_slot {
                                    changed_slots.push(Slot::Char(w.clone(), key.clone()));
                                }
                            }
                        }
                    }
                    handled_single_sc = true;
                }
            }
            if !handled_single_sc {
            // Small linear caches (typically 1-6 unique keys per batch): zero heap HashMap/HashSet.
            let mut char_key_watched_cache: Vec<(&str, bool)> = Vec::new();
            let mut unowned_keys_cache: Vec<&str> = Vec::new();
            let mut owned_keys_cache: Vec<&str> = Vec::new();
            let mut batch_rule_cache: Vec<(&str, Option<NativeBatchRuleFn>)> = Vec::new();
            let mut native_batch_hits: u64 = 0;
            let owners_empty = !owners.is_truthy()?;
            let char_cap = if nb_ref.effects().len() >= 16 { 64 } else { 0 };
            for eff in nb_ref.effects() {
                match eff {
                    Effect::StateChange { who, key, old, new } => {
                        let k_str = key.as_ref();
                        if !owners_empty && !unowned_keys_cache.iter().any(|&k| k == k_str) {
                            if owners.contains(k_str)? {
                                return Err(PyRuntimeError::new_err(format!(
                                    "{key} changes only by its owner's rule"
                                )));
                            }
                            unowned_keys_cache.push(k_str);
                        }
                        let b = match batch {
                            Some(ref mut b) => b,
                            None => {
                                batch.insert(RustCommitBatch::new_with_cap(
                                    py,
                                    cur_game.clone(),
                                    char_cap,
                                )?)
                            }
                        };
                        b.apply_native_state_change(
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
                                    } else if let Some(&(_, w_flag)) =
                                        char_key_watched_cache.iter().find(|&&(k, _)| k == k_str)
                                    {
                                        w_flag
                                    } else {
                                        // `batch_has_no_maintainer_hit` already proved commit_router
                                        // does not watch `k_str`; only check trigger tracker!
                                        let in_trig = trig_core_for_filter
                                            .as_ref()
                                            .is_some_and(|c| {
                                                c.borrow().inner.is_char_key_watched(k_str)
                                            });
                                        char_key_watched_cache.push((k_str, in_trig));
                                        in_trig
                                    };
                                    if push_slot {
                                        changed_slots.push(Slot::Char(w.clone(), key.clone()));
                                    }
                                }
                            }
                        }
                    }
                    Effect::Change(payload) => {
                        let k_str = payload.key.as_ref();
                        if !owned_keys_cache.iter().any(|&k| k == k_str) {
                            if !owners.contains(k_str)? {
                                return Err(PyRuntimeError::new_err(format!(
                                    "{} has no owner's rule",
                                    payload.key
                                )));
                            }
                            owned_keys_cache.push(k_str);
                        }
                        let batch_rule_opt = if let Some((_, cached)) =
                            batch_rule_cache.iter().find(|&&(k, _)| k == k_str)
                        {
                            cached.clone()
                        } else {
                            let looked = self.lookup_native_batch_rule(py, k_str)?;
                            batch_rule_cache.push((k_str, looked.clone()));
                            looked
                        };
                        let mut handled_native = false;
                        if let Some(ref func) = batch_rule_opt {
                            let b = match batch {
                                Some(ref mut b) => b,
                                None => batch.insert(RustCommitBatch::new_with_cap(
                                    py,
                                    cur_game.clone(),
                                    char_cap,
                                )?),
                            };
                            if let Some(res) = func(py, b, payload) {
                                let changed = res?;
                                native_batch_hits += 1;
                                if changed && collect_delta {
                                    match &payload.who {
                                        None => {
                                            changed_slots.push(Slot::Global(payload.key.clone()))
                                        }
                                        Some(w) => {
                                            let push_slot = if !can_filter_char_slots {
                                                true
                                            } else if let Some(&(_, w_flag)) =
                                                char_key_watched_cache
                                                    .iter()
                                                    .find(|&&(k, _)| k == k_str)
                                            {
                                                w_flag
                                            } else {
                                                let in_trig = trig_core_for_filter
                                                    .as_ref()
                                                    .is_some_and(|c| {
                                                        c.borrow().inner.is_char_key_watched(k_str)
                                                    });
                                                char_key_watched_cache.push((k_str, in_trig));
                                                in_trig
                                            };
                                            if push_slot {
                                                changed_slots.push(Slot::Char(
                                                    w.clone(),
                                                    payload.key.clone(),
                                                ));
                                            }
                                        }
                                    }
                                }
                                handled_native = true;
                            }
                        }
                        if !handled_native {
                            let py_change = nb_ref.classes().effect_to_py(py, eff)?.into_bound(py);
                            let finished = match batch.take() {
                                Some(b) => {
                                    b.finish(py, &self.bindings, &changed_slots, &roster_touched)?
                                }
                                None => cur_game.clone(),
                            };
                            let next_game = self.apply_change_rule(
                                py,
                                finished,
                                k_str,
                                py_change,
                                track,
                                collect_delta,
                                &mut needs_rebuild,
                                &mut trig_needs_rebuild,
                                &mut changed_slots,
                            )?;
                            cur_game = next_game;
                        }
                    }
                    Effect::Interrupt { who } => {
                        let b = match batch {
                            Some(ref mut b) => b,
                            None => batch.insert(RustCommitBatch::new(py, cur_game.clone())?),
                        };
                        if b.apply_interrupt(py, &self.bindings, who)? {
                            touched.insert(who.clone());
                            if track {
                                changed_slots.push(Slot::CharAction(who.clone()));
                            }
                        }
                    }
                    Effect::AddCharacter { who, data } => {
                        let b = match batch {
                            Some(ref mut b) => b,
                            None => batch.insert(RustCommitBatch::new(py, cur_game.clone())?),
                        };
                        b.apply_add_character(py, &self.bindings, who, data.clone())?;
                        touched.insert(who.clone());
                        if collect_delta {
                            roster_touched.insert(who.clone());
                        }
                    }
                    Effect::RemoveCharacter { who } => {
                        let b = match batch {
                            Some(ref mut b) => b,
                            None => batch.insert(RustCommitBatch::new(py, cur_game.clone())?),
                        };
                        b.apply_remove_character(who)?;
                        touched.insert(who.clone());
                        if collect_delta {
                            roster_touched.insert(who.clone());
                        }
                    }
                    Effect::Notice { .. } => {}
                }
            }
            if native_batch_hits > 0 {
                let mut st = self.state_mut(py);
                st.stats.sends += native_batch_hits;
                st.stats.native_body_hits += native_batch_hits;
            }
            }
        } else if let Ok(tup) = effects.downcast::<PyTuple>() {
            for e in tup.iter() {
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

        let after = match batch {
            Some(b) => b.finish(py, &self.bindings, &changed_slots, &roster_touched)?,
            None => cur_game,
        };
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
                    py_router_is_none: Some(py_router_is_none),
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

    fn events_match_snapshot(
        snap_tup: &Bound<'_, PyTuple>,
        ev_list: &Bound<'_, PyList>,
    ) -> PyResult<bool> {
        let n = snap_tup.len();
        if n != ev_list.len() {
            return Ok(false);
        }
        for i in 0..n {
            let a = snap_tup.get_item(i)?;
            let b = ev_list.get_item(i)?;
            if !a.is(&b) && !a.eq(&b)? {
                return Ok(false);
            }
        }
        Ok(true)
    }

    fn triggers_is_synced(
        &self,
        py: Python<'_>,
        triggers: &Bound<'_, PyAny>,
        game: &Bound<'_, PyAny>,
        events: &Bound<'_, PyAny>,
    ) -> PyResult<bool> {
        if let Some(core_cell) = self.bindings.trig_core_for(py, triggers) {
            let c = core_cell.borrow();
            if c.synced_state.as_ref().map(|s| s.as_ptr()) != Some(game.as_ptr()) {
                return Ok(false);
            }
            let ev_list = events.downcast::<PyList>()?;
            return match &c.events_snapshot {
                Some(snap) => Self::events_match_snapshot(snap.bind(py), ev_list),
                None => Ok(ev_list.is_empty()),
            };
        }
        if !triggers.getattr(intern!(py, "_synced_state"))?.is(game) {
            return Ok(false);
        }
        let snap = triggers.getattr(intern!(py, "_events_snapshot"))?;
        let snap_tup = snap.downcast::<PyTuple>()?;
        let ev_list = events.downcast::<PyList>()?;
        Self::events_match_snapshot(snap_tup, ev_list)
    }

    fn eval_trigger_native_or_py<'py>(
        &self,
        py: Python<'py>,
        spec: &Bound<'py, PyAny>,
        spec_name: &str,
        who: Option<&str>,
        game: &Bound<'py, PyAny>,
    ) -> PyResult<(Option<PyObject>, Option<Vec<Slot>>, Option<Bound<'py, PyAny>>)> {
        let native_trig = {
            let state = self.state_ref(py);
            state.native_triggers.get(spec_name).and_then(|nt| {
                if !state.cached_chains.contains_key(&nt.trigger_hook_name) {
                    Some((
                        nt.func.clone(),
                        nt.orig_trigger.clone_ref(py),
                        nt.trigger_hook_py.clone_ref(py),
                    ))
                } else {
                    None
                }
            })
        };
        if let Some((func, orig_trig, hook_py)) = native_trig {
            let cur_body = self.bindings.bodies.bind(py).get_item(hook_py.bind(py))?;
            if cur_body.is(orig_trig.bind(py)) {
                if let Some((data_opt, reads)) = func(py, self, game, who)? {
                    self.state_mut(py).stats.native_trigger_hits += 1;
                    return Ok((data_opt, Some(reads), None));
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

    fn fire_event_internal(
        &self,
        py: Python<'_>,
        game: &Bound<'_, PyAny>,
        triggers: &Bound<'_, PyAny>,
    ) -> PyResult<bool> {
        let core_dict = self.bindings.core_dict(py);
        if let Some(cur_fire) = core_dict.get_item(intern!(py, "_fire_event"))? {
            if !cur_fire.is(self.bindings.orig_fire_event.bind(py)) {
                return cur_fire.call0()?.extract::<bool>();
            }
        }
        let Some(events) = core_dict.get_item(intern!(py, "_events"))? else {
            return Ok(false);
        };
        if !events.is_truthy()? {
            return Ok(false);
        }

        // Fast path: drive Rust TriggerTrackerCore directly when synced and using core.
        let cached_trig_core = self.bindings.trig_core_for(py, triggers);
        let use_core: bool = if let Some(core_cell) = cached_trig_core {
            core_cell.borrow().use_core
        } else {
            triggers.getattr(intern!(py, "_use_core"))?.extract()?
        };
        let found_fast = if use_core {
            let synced = self.triggers_is_synced(py, triggers, game, &events)?;
            let still_core = if !synced {
                let event_specs = self.bindings.event_specs(py)?;
                triggers.call_method1(intern!(py, "rebuild"), (game, &events, &event_specs))?;
                if let Some(core_cell) = cached_trig_core {
                    core_cell.borrow().use_core
                } else {
                    triggers.getattr(intern!(py, "_use_core"))?.extract::<bool>()?
                }
            } else {
                true
            };
            if still_core {
                let core_cell_opt: Option<Bound<'_, PyTriggerTrackerCore>> =
                    if let Some(c) = cached_trig_core {
                        Some(c.clone())
                    } else {
                        triggers
                            .getattr(intern!(py, "_core"))?
                            .downcast::<PyTriggerTrackerCore>()
                            .ok()
                            .cloned()
                    };
                if let Some(core_cell) = core_cell_opt {
                    let first_cid = {
                        let mut guard = core_cell.borrow_mut();
                        guard.inner.enqueue_always().map_err(trigger_err_to_py)?;
                        guard.inner.pop_candidate()
                    };
                    if let Some(mut cid) = first_cid {
                        let specs_tup = {
                            let c = core_cell.borrow();
                            match &c.specs {
                                Some(t) => t.clone_ref(py).into_bound(py).into_any(),
                                None => {
                                    drop(c);
                                    triggers.getattr(intern!(py, "_specs"))?
                                }
                            }
                        };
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
                                core_cell.as_any().call_method1(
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
                let event_specs = self.bindings.event_specs(py)?;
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

        let post_game = self.bindings.ctx_state(py)?;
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

    fn end_one_internal(
        &self,
        py: Python<'_>,
        game: &Bound<'_, PyAny>,
        sched: &Bound<'_, PyAny>,
        sched_core: Option<&Bound<'_, PyActionSchedulerCore>>,
        ends: &Bound<'_, PyAny>,
    ) -> PyResult<bool> {
        let ready_opt = if let Some(core_cell) = sched_core {
            core_cell
                .borrow_mut()
                .inner
                .peek_ready_end()
                .map(|s| s.to_string())
        } else {
            self.scheduler_peek_ready_end(py, sched, game, ends)?
        };
        let Some(ready_who_str) = ready_opt else {
            return Ok(false);
        };
        let ready_who = PyString::new(py, &ready_who_str).into_any();
        let (act, settled) = if let Ok(rs) = game.downcast::<PyRustGameState>() {
            let orig = rs
                .get()
                .inner
                .characters
                .get(ready_who_str.as_str())
                .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(ready_who_str.clone()))?
                .action
                .clone();
            let is_interrupted = orig.status == CoreActionStatus::Interrupted;
            let mut end_act = orig.clone();
            if !is_interrupted {
                end_act.status = CoreActionStatus::Finished;
                end_act.interrupted_at = None;
            }
            let mut settled_act = end_act.clone();
            settled_act.end_settled = true;
            (
                Py::new(py, PyRustAction::from_inner(end_act))?
                    .into_bound(py)
                    .into_any(),
                Py::new(py, PyRustAction::from_inner(settled_act))?
                    .into_bound(py)
                    .into_any(),
            )
        } else {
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
            (act, settled)
        };
        self.bindings.ctx_set_current_action(py, &act)?;
        let res = (|| -> PyResult<()> {
            let args = PyTuple::new(py, [act.clone().unbind()])?;
            let effects = self.resolve_internal(py, HOOK_END_ACTION, &args)?;
            self.set_action_internal(py, &ready_who, &settled, ends)?;
            self.apply_effects_internal(py, &effects, "action_end")
        })();
        self.bindings.ctx_clear_current_action(py)?;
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
        if let Ok(rs) = game.downcast::<PyRustGameState>() {
            let who_s: &str = who.extract()?;
            let core_g = &rs.get().inner;
            let Some(ch) = core_g.characters.get(who_s) else {
                return Ok(None);
            };
            let act = &ch.action;
            if act.status != CoreActionStatus::InProgress || act.start + act.duration > core_g.clock
            {
                return Ok(None);
            }
            if ends.contains(act.action_id.as_ref())? {
                return Ok(None);
            }
            let mut done = act.clone();
            done.status = CoreActionStatus::Finished;
            done.interrupted_at = None;
            done.end_settled = true;
            return Ok(Some(
                Py::new(py, PyRustAction::from_inner(done))?
                    .into_bound(py)
                    .into_any(),
            ));
        }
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
        let fast_core: Option<Bound<'py, PyActionSchedulerCore>> =
            if let Some(core_cell) = self.bindings.sched_core_for(py, sched) {
                let c = core_cell.borrow();
                if Self::sched_core_matches(&c, before_elapse, ends)?
                    && clamped_end >= c.inner.clock()
                {
                    Some(core_cell.clone())
                } else {
                    None
                }
            } else if self.scheduler_is_synced(py, sched, before_elapse, ends)? {
                let prev_clock: i64 = sched.getattr(intern!(py, "_clock"))?.extract()?;
                if clamped_end >= prev_clock {
                    sched
                        .getattr(intern!(py, "_core"))?
                        .downcast::<PyActionSchedulerCore>()
                        .ok()
                        .cloned()
                } else {
                    None
                }
            } else {
                None
            };
        if let Some(core_cell) = fast_core {
            let expired = core_cell.borrow_mut().inner.on_clock_change(clamped_end);
            let final_state = if expired.is_empty() {
                after_clock.clone()
            } else if let Ok(rs) = after_clock.downcast::<PyRustGameState>() {
                let core_g = &rs.get().inner;
                let mut cm = core_g.characters.mutate();
                for who in &expired {
                    if let Some(ch) = core_g.characters.get(who.as_ref()) {
                        let mut done_act = ch.action.clone();
                        done_act.status = CoreActionStatus::Finished;
                        done_act.interrupted_at = None;
                        done_act.end_settled = true;
                        cm.set(
                            who.clone(),
                            Arc::new(CoreCharacter::new(done_act, ch.data.clone())),
                        );
                    }
                }
                let next_core = CoreGameState::new(
                    clamped_end,
                    cm.finish(),
                    core_g.data.clone(),
                    core_g.index.clone(),
                );
                Py::new(py, PyRustGameState::from_inner(next_core))?
                    .into_bound(py)
                    .into_any()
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
            core_cell.borrow_mut().synced_state = Some(final_state.clone().unbind());
            return Ok((final_state, expired));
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

    fn step_inner_internal(
        &self,
        py: Python<'_>,
        before: &Bound<'_, PyAny>,
        sched: &Bound<'_, PyAny>,
        triggers: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let ends = self.bindings.ends(py);
        self.bindings.ctx_set_phase_settle(py)?;

        let fired = self.fire_event_internal(py, before, triggers)?;
        let mut sched_core_opt = if fired {
            None
        } else {
            self.scheduler_synced_core(py, sched, before, ends)?
        };
        let ended = if fired {
            false
        } else {
            self.end_one_internal(py, before, sched, sched_core_opt.as_ref(), ends)?
        };
        if fired || ended {
            let unsettled = self.bindings.ctx_inc_unsettled(py)?;
            let limit: u64 = self
                .bindings
                .core_dict(py)
                .get_item(intern!(py, "CYCLE_LIMIT"))
                .ok()
                .flatten()
                .and_then(|v| v.extract::<u64>().ok())
                .unwrap_or(self.bindings.cycle_limit);
            if unsettled > limit as i64 {
                return Err(engine_err_to_py(
                    py,
                    &self.bindings,
                    EngineError::EventCycle(limit),
                ));
            }
            return Ok(());
        }

        self.bindings.ctx_reset_unsettled(py)?;
        let game = before;
        if sched_core_opt.is_none() {
            sched_core_opt = self.scheduler_synced_core(py, sched, game, ends)?;
        }
        let ready_pick_opt = if let Some(core_cell) = sched_core_opt.as_ref() {
            core_cell
                .borrow_mut()
                .inner
                .peek_ready_pick()
                .map(|s| s.to_string())
        } else {
            self.scheduler_peek_ready_pick(py, sched, game, ends)?
        };
        if let Some(ready_who_str) = ready_pick_opt {
            let ready_who = PyString::new(py, &ready_who_str).into_any();
            self.bindings.ctx_set_phase_pick(py)?;
            let pick_args = PyTuple::new(py, [ready_who.clone().unbind()])?;
            let ro_token = self.world_rt_enter_read_only(py)?;
            let pick_res = self.resolve_internal(py, HOOK_PICK_NEXT_ACTION, &pick_args);
            let exit_res = self.world_rt_exit_read_only(py, ro_token);
            let act = match (pick_res, exit_res) {
                (Ok(act), Ok(())) => act,
                (Err(err), _) => return Err(err),
                (Ok(_), Err(err)) => return Err(err),
            };
            self.bindings.ctx_set_phase_settle(py)?;
            let pick_ok = if let Ok(ra) = act.downcast::<PyRustAction>() {
                ra.get().inner.who.as_ref() == ready_who_str.as_str()
            } else {
                act.is_instance(self.bindings.action_cls.bind(py))?
                    && act.getattr(intern!(py, "who"))?.eq(&ready_who)?
            };
            if !pick_ok {
                return Err(PyRuntimeError::new_err(format!(
                    "{}'s pick returned {}",
                    ready_who.str()?,
                    act.repr()?
                )));
            }
            self.bindings.ctx_set_current_action(py, &act)?;
            let res = (|| -> PyResult<()> {
                let start_args = PyTuple::new(py, [act.clone().unbind()])?;
                let effs = self.resolve_internal(py, HOOK_START_ACTION, &start_args)?;
                self.apply_effects_internal(py, &effs, "action_start")?;
                let cur_state = self.bindings.ctx_state(py)?;
                if let Some(done) = self.finished_no_end_fast(py, &cur_state, &ready_who, ends)? {
                    self.set_action_internal_str(py, &ready_who_str, &done, ends)?;
                }
                Ok(())
            })();
            self.bindings.ctx_clear_current_action(py)?;
            return res;
        }

        let (start_clock, start_clock_obj) = if let Ok(rs) = game.downcast::<PyRustGameState>() {
            let c = rs.get().inner.clock;
            (c, c.into_pyobject(py)?.into_any())
        } else {
            let obj = game.getattr(intern!(py, "clock"))?;
            let c: i64 = obj.extract()?;
            (c, obj)
        };
        let next_end = if let Some(core_cell) = sched_core_opt.as_ref() {
            core_cell
                .borrow_mut()
                .inner
                .next_end()
                .ok_or_else(|| PyValueError::new_err("min() iterable argument is empty"))?
        } else {
            self.scheduler_next_end(py, sched, game, ends)?
        };
        let clamp_args = PyTuple::new(
            py,
            [
                start_clock_obj.clone().unbind(),
                next_end.into_pyobject(py)?.into_any().unbind(),
            ],
        )?;
        let ro_token = self.world_rt_enter_read_only(py)?;
        let clamp_res = self.resolve_internal(py, HOOK_CLAMP_TIME_ELAPSE, &clamp_args);
        let exit_res = self.world_rt_exit_read_only(py, ro_token);
        let clamped_end_obj = match (clamp_res, exit_res) {
            (Ok(v), Ok(())) => v,
            (Err(err), _) => return Err(err),
            (Ok(_), Err(err)) => return Err(err),
        };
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

        let before_elapse = self.bindings.ctx_state(py)?;
        let after_clock = if let Ok(rs) = before_elapse.downcast::<PyRustGameState>() {
            Py::new(
                py,
                PyRustGameState::from_inner(rs.get().inner.with_clock(clamped_end)),
            )?
            .into_bound(py)
            .into_any()
        } else {
            self.bindings.new_game_state(
                py,
                clamped_end_obj.clone(),
                before_elapse.getattr(intern!(py, "characters"))?,
                before_elapse.getattr(intern!(py, "data"))?,
                before_elapse.getattr(intern!(py, "index"))?.unbind(),
            )?
        };
        let (new_state, expired) =
            self.on_clock_change_fast(py, sched, &before_elapse, &after_clock, clamped_end, ends)?;
        self.bindings.ctx_set_state(py, &new_state)?;

        if let Some(core_cell) = self.bindings.trig_core_for(py, triggers) {
            let mut cm = core_cell.borrow_mut();
            if cm.synced_state.as_ref().map(|s| s.as_ptr()) == Some(before_elapse.as_ptr()) {
                if cm.use_core {
                    if clamped_end != start_clock {
                        cm.inner.on_clock_change().map_err(trigger_err_to_py)?;
                    }
                    for who in &expired {
                        cm.inner
                            .on_action_change(who.clone(), true, true)
                            .map_err(trigger_err_to_py)?;
                    }
                    cm.synced_state = Some(new_state.clone().unbind());
                } else {
                    drop(cm);
                    triggers.call_method1(
                        intern!(py, "on_clock_change"),
                        (&before_elapse, &new_state),
                    )?;
                    for who in &expired {
                        triggers.call_method1(
                            intern!(py, "on_action_change"),
                            (&new_state, &new_state, who.as_ref()),
                        )?;
                    }
                }
            } else {
                cm.synced_state = None;
            }
        } else if triggers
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
                    cm.synced_state = Some(new_state.clone().unbind());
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
        self.bindings.ctx_set_boundary(py, &new_state)?;
        if let Some(rt) = self.world_rt_if_active(py)? {
            let expired_py = PyList::new(py, expired.iter().map(|s| s.as_ref()))?;
            let sub = self.bindings.ctx_sub(py)?;
            rt.call_method1(
                intern!(py, "sync_legacy_clock_advance"),
                (&before_elapse, &new_state, expired_py, sub),
            )?;
        }

        let elapse_args = PyTuple::new(py, [start_clock_obj.unbind(), clamped_end_obj.unbind()])?;
        self.bindings
            .ctx_set_current_time_window(py, elapse_args.as_any())?;
        let res = (|| -> PyResult<()> {
            let elapsed = self.resolve_internal(py, HOOK_TIME_ELAPSE, &elapse_args)?;
            self.apply_effects_internal(py, &elapsed, "time_elapse")
        })();
        let clear_res = self.bindings.ctx_clear_current_time_window(py);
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
        let core_mod_bound = core_module.bind(py);
        let core_dict = core_mod_bound
            .getattr(intern!(py, "__dict__"))?
            .downcast::<PyDict>()?
            .clone()
            .unbind();
        let commit_hooks = core_mod_bound
            .getattr(intern!(py, "_commit_hooks"))?
            .unbind();
        let ends = core_mod_bound.getattr(intern!(py, "_ends"))?.unbind();
        let owners = core_mod_bound.getattr(intern!(py, "_owners"))?.unbind();
        let object_new = py
            .import(intern!(py, "builtins"))?
            .getattr(intern!(py, "object"))?
            .getattr(intern!(py, "__new__"))?
            .unbind();

        let game_state_cls = get_req(bindings_dict, "GameState")?;
        let character_cls = get_req(bindings_dict, "Character")?;
        let action_cls = get_req(bindings_dict, "Action")?;
        let use_rust_state_types = py
            .get_type::<PyRustGameState>()
            .is(game_state_cls.bind(py));
        let game_state_new_args = PyTuple::new(py, [game_state_cls.clone_ref(py)])?.unbind();
        let character_new_args = PyTuple::new(py, [character_cls.clone_ref(py)])?.unbind();
        let action_new_args = PyTuple::new(py, [action_cls.clone_ref(py)])?.unbind();

        let context_obj = get_req(bindings_dict, "context")?;
        let rust_context = context_obj
            .bind(py)
            .downcast::<PyRunContext>()
            .ok()
            .map(|b| b.clone().unbind());
        let cached_sched = context_obj
            .bind(py)
            .getattr(intern!(py, "scheduler"))
            .ok()
            .and_then(|s| {
                let c = s
                    .getattr(intern!(py, "_core"))
                    .ok()?
                    .downcast::<PyActionSchedulerCore>()
                    .ok()?
                    .clone()
                    .unbind();
                Some((s.unbind(), c))
            });
        let cached_triggers = context_obj
            .bind(py)
            .getattr(intern!(py, "triggers"))
            .ok()
            .and_then(|t| {
                let c = t
                    .getattr(intern!(py, "_core"))
                    .ok()?
                    .downcast::<PyTriggerTrackerCore>()
                    .ok()?
                    .clone()
                    .unbind();
                Some((t.unbind(), c))
            });
        let lifecycle_obj = get_req(bindings_dict, "lifecycle")?;
        let lifecycle_core = lifecycle_obj
            .bind(py)
            .getattr(intern!(py, "_core"))
            .ok()
            .and_then(|c| c.downcast::<PyPluginLifecycleCore>().ok().map(|b| b.clone().unbind()));

        let world_rt = bindings_dict
            .get_item("world_rt")?
            .and_then(|v| if v.is_none() { None } else { Some(v.unbind()) });

        let bindings = KernelBindings {
            core_module,
            core_dict,
            commit_hooks,
            use_rust_state_types,
            object_new,
            game_state_new_args,
            character_new_args,
            action_new_args,
            context: context_obj,
            rust_context,
            cached_sched,
            cached_triggers,
            bodies: get_req(bindings_dict, "bodies")?,
            actions: get_req(bindings_dict, "actions")?,
            ends,
            owners,
            lifecycle: lifecycle_obj,
            lifecycle_core,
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
            world_rt,
            idle_name,
            cycle_limit,
        };

        let engine = Self {
            bindings,
            inner: GILProtected::new(RefCell::new(EngineState {
                hooks: HookIndex::new(),
                cached_chains: HashMap::new(),
                commit_router: CommitRouter::new(),
                seals: SealTable::new(),
                input_entries: Vec::new(),
                output_entries: Vec::new(),
                maintainer_entries: Vec::new(),
                native_bodies: HashMap::new(),
                native_rule_bodies: HashMap::new(),
                native_batch_rules: HashMap::new(),
                native_triggers: HashMap::new(),
                stats: EngineStats::default(),
            })),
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
                    py,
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
        py: Python<'_>,
        name: String,
        body_fn: Py<PyAny>,
        native_id: Option<&str>,
    ) -> bool {
        let lookup_id = native_id.unwrap_or(name.as_str());
        let (func, batch_rule_fn) = {
            let reg = native_callback_registry()
                .read()
                .expect("native callback registry lock poisoned");
            (reg.get_body(lookup_id), reg.get_batch_rule(lookup_id))
        };
        let mut bound = false;
        if let Some(batch_fn) = batch_rule_fn {
            if let Some(rule_key) = name.strip_prefix("apply ") {
                let name_py = PyString::new(py, &name).unbind();
                let mut state = self.state_mut(py);
                state.native_batch_rules.insert(
                    rule_key.to_string(),
                    RegisteredNativeBatchRule {
                        func: batch_fn,
                        orig_body: body_fn.clone_ref(py),
                        name_py,
                    },
                );
                bound = true;
            }
        }
        if let Some(func) = func {
            let name_py = PyString::new(py, &name).unbind();
            let mut state = self.state_mut(py);
            if let Some(rule_key) = name.strip_prefix("apply ") {
                state.native_rule_bodies.insert(
                    rule_key.to_string(),
                    RegisteredNativeBody {
                        func: func.clone(),
                        orig_body: body_fn.clone_ref(py),
                        name_py: name_py.clone_ref(py),
                    },
                );
            }
            state.native_bodies.insert(
                name,
                RegisteredNativeBody {
                    func,
                    orig_body: body_fn,
                    name_py,
                },
            );
            bound = true;
        }
        bound
    }

    #[pyo3(signature = (event_name, trigger_fn, native_id=None))]
    fn bind_native_trigger(
        &self,
        py: Python<'_>,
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
                let trigger_hook_name = format!("{event_name}.trigger");
                let trigger_hook_py = PyString::new(py, &trigger_hook_name).unbind();
                self.state_mut(py).native_triggers.insert(
                    event_name,
                    RegisteredNativeTrigger {
                        func,
                        orig_trigger: trigger_fn,
                        trigger_hook_name,
                        trigger_hook_py,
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
        let mut state = self.state_mut(py);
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
        let recompiled = state.hooks.add_input(module, name.clone(), cb_id);
        if recompiled {
            state.refresh_cached_chain(py, &name);
        }
        Ok(recompiled)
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
        let mut state = self.state_mut(py);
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
        let recompiled = state.hooks.add_output(module, name.clone(), cb_id);
        if recompiled {
            state.refresh_cached_chain(py, &name);
        }
        Ok(recompiled)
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
        let mut state = self.state_mut(py);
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
        let mut state = self.state_mut(py);
        let EngineState { hooks, seals, .. } = &mut *state;
        seals
            .seal(name, owner, hooks)
            .map_err(|e| engine_err_to_py(py, &self.bindings, e))
    }

    fn unseal(&self, py: Python<'_>, name: &str, owner: &str) -> PyResult<()> {
        self.state_mut(py)
            .seals
            .unseal(name, owner)
            .map_err(|e| engine_err_to_py(py, &self.bindings, e))
    }

    fn validate_seals(&self, py: Python<'_>, plugins: &Bound<'_, PyAny>) -> PyResult<()> {
        let mods = extract_str_list(py, Some(plugins))?;
        let state = self.state_ref(py);
        state
            .seals
            .validate_for_load(&mods, &state.hooks)
            .map_err(|e| engine_err_to_py(py, &self.bindings, e))
    }

    fn activate_plugins(&self, py: Python<'_>, plugins: &Bound<'_, PyAny>) -> PyResult<()> {
        let mods = extract_str_list(py, Some(plugins))?;
        let mut state = self.state_mut(py);
        state.hooks.load(mods.iter().cloned());
        state.rebuild_all_cached_chains(py);
        state.commit_router.load(mods.iter().cloned());
        state.seals.refresh_active(&mods);
        Ok(())
    }

    pub(crate) fn has_active_hooks(&self, py: Python<'_>, name: &str) -> bool {
        self.has_hooks(py, name)
    }

    fn send<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        args: &Bound<'py, PyTuple>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let res = self.with_non_settle_action_guard(py, || self.send_internal(py, name, args))?;
        self.materialize_if_native_batch(py, res, false)
    }

    fn resolve<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        args: &Bound<'py, PyTuple>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let res =
            self.with_non_settle_action_guard(py, || self.resolve_internal(py, name, args))?;
        if let Ok(nb) = res.downcast::<PyNativeEffectBatch>() {
            let b = nb.get();
            b.mark_settled();
            return Ok(b.materialize_tuple(py)?.into_any());
        }
        Ok(res)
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
                py_router_is_none: None,
            },
        )?;
        Ok(synced)
    }

    fn step(&self, py: Python<'_>) -> PyResult<()> {
        if self.bindings.ctx_phase_tag(py)? != PhaseTag::Idle {
            return Err(PyRuntimeError::new_err("step() inside a step"));
        }
        if self.bindings.lifecycle_in_transition(py)? {
            return Err(PyRuntimeError::new_err(
                "step() inside a lifecycle callback",
            ));
        }

        self.state_mut(py).stats.steps += 1;
        let (before, sched, triggers) = if let Some(rc) = self.bindings.rust_ctx() {
            let (before, sched, triggers, _old_boundary) = {
                let mut d = rc.get().data_mut(py);
                let before = d.state.clone_ref(py);
                let old_b = std::mem::replace(&mut d.boundary, before.clone_ref(py));
                let sched = d.scheduler.clone_ref(py);
                let triggers = d.triggers.clone_ref(py);
                (before, sched, triggers, old_b)
            };
            (
                before.into_bound(py),
                sched.into_bound(py),
                triggers.into_bound(py),
            )
        } else {
            let ctx = self.bindings.context.bind(py);
            let before = ctx.getattr(intern!(py, "state"))?;
            ctx.setattr(intern!(py, "boundary"), &before)?;
            let sched = ctx.getattr(intern!(py, "scheduler"))?;
            let triggers = ctx.getattr(intern!(py, "triggers"))?;
            (before, sched, triggers)
        };

        let try_res: PyResult<()> = (|| {
            self.step_inner_internal(py, &before, &sched, &triggers)?;
            if let Some(rt) = self.world_rt_if_active(py)? {
                let ends = self.bindings.ends(py);
                rt.call_method1(
                    intern!(py, "flush_direct_writes"),
                    (self.bindings.context(py), ends, intern!(py, "direct")),
                )?;
            }
            if let Some(rc) = self.bindings.rust_ctx() {
                let after = rc.get().data_ref(py).state.clone_ref(py).into_bound(py);
                let moved = if let (Ok(rb), Ok(ra)) = (
                    before.downcast::<PyRustGameState>(),
                    after.downcast::<PyRustGameState>(),
                ) {
                    ra.get().inner.clock != rb.get().inner.clock
                } else {
                    !after
                        .getattr(intern!(py, "clock"))?
                        .eq(before.getattr(intern!(py, "clock"))?)?
                };
                let mut d = rc.get().data_mut(py);
                d.sub = if moved { 0 } else { d.sub + 1 };
                return Ok(());
            }
            let ctx = self.bindings.context.bind(py);
            let after = ctx.getattr(intern!(py, "state"))?;
            let moved = if let (Ok(rb), Ok(ra)) = (
                before.downcast::<PyRustGameState>(),
                after.downcast::<PyRustGameState>(),
            ) {
                ra.get().inner.clock != rb.get().inner.clock
            } else {
                !after
                    .getattr(intern!(py, "clock"))?
                    .eq(before.getattr(intern!(py, "clock"))?)?
            };
            let next_sub: i64 = if moved {
                0
            } else {
                ctx.getattr(intern!(py, "sub"))?.extract::<i64>()? + 1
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
                        self.bindings.ctx_set_state(py, &before)?;
                        self.bindings.ctx_set_boundary(py, &before)?;
                        sched.call_method0(intern!(py, "invalidate"))?;
                        triggers.call_method0(intern!(py, "invalidate"))?;
                        if let Some(rt) = &self.bindings.world_rt {
                            rt.bind(py).call_method1(
                                intern!(py, "sync_legacy_step_rollback"),
                                (&before,),
                            )?;
                        }
                        let empty = PyTuple::empty(py);
                        self.send_internal(py, HOOK_STEP_FAILED, &empty)?;
                        Err(err)
                    })()
                }
            }
        };

        if let Some(rc) = self.bindings.rust_ctx() {
            let (_old_phase, _old_boundary) = {
                let mut d = rc.get().data_mut(py);
                let old_p = std::mem::replace(
                    &mut d.phase,
                    intern!(py, "idle").clone().into_any().unbind(),
                );
                d.phase_tag = PhaseTag::Idle;
                let final_s = d.state.clone_ref(py);
                let old_b = std::mem::replace(&mut d.boundary, final_s);
                (old_p, old_b)
            };
            return result;
        }
        let phase_res = self.bindings.ctx_set_phase_idle(py);
        let boundary_res = self
            .bindings
            .ctx_state(py)
            .and_then(|final_state| self.bindings.ctx_set_boundary(py, &final_state));
        phase_res?;
        boundary_res?;
        result
    }

    fn stats(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let s = self.state_ref(py).stats;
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

    fn reset_stats(&self, py: Python<'_>) {
        self.state_mut(py).stats = EngineStats::default();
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
        out.set_item("batch_rules", PyTuple::new(py, reg.batch_rule_ids())?)?;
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
    if let Ok(rust_act) = act.downcast::<PyRustAction>() {
        let a = &rust_act.get().inner;
        let aid_s = a.action_id.as_ref();
        if !bindings.actions(py).contains(aid_s)? {
            return Err(PyRuntimeError::new_err(format!(
                "{aid_s} is not a registered action"
            )));
        }
        if a.status != CoreActionStatus::InProgress {
            return Err(PyRuntimeError::new_err(format!(
                "{aid_s} cannot start with ActionStatus.{}",
                match a.status {
                    CoreActionStatus::Finished => "FINISHED",
                    CoreActionStatus::Interrupted => "INTERRUPTED",
                    CoreActionStatus::InProgress => "IN_PROGRESS",
                }
            )));
        }
        let state_obj = bindings.ctx_state(py)?;
        let clock: i64 = if let Ok(rs) = state_obj.downcast::<PyRustGameState>() {
            rs.get().inner.clock
        } else {
            state_obj.getattr(intern!(py, "clock"))?.extract()?
        };
        let who_arc = a.who.clone();
        let aid_arc = a.action_id.clone();
        let final_act = if a.start == clock && rust_act.get().raw_action_data.is_none() {
            act
        } else {
            let mut next_inner = rust_act.get().frozen_core_action(py)?;
            next_inner.start = clock;
            next_inner.status = CoreActionStatus::InProgress;
            next_inner = next_inner.validated().map_err(state_err_to_py)?;
            Py::new(py, PyRustAction::from_inner(next_inner))?
                .into_bound(py)
                .into_any()
        };
        bindings.ctx_set_current_action(py, &final_act)?;
        let ends = bindings.ends(py);
        engine.set_action_internal_str(py, who_arc.as_ref(), &final_act, ends)?;
        let call_args = PyTuple::new(py, [final_act.unbind()])?;
        return Ok(Some(
            engine
                .send_internal_impl(py, aid_arc.as_ref(), &call_args, true)?
                .unbind(),
        ));
    }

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
    let clock: i64 = bindings
        .ctx_state(py)?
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
    bindings.ctx_set_current_action(py, &final_act)?;
    let who_obj = final_act.getattr(intern!(py, "who"))?;
    let ends = bindings.ends(py);
    engine.set_action_internal(py, &who_obj, &final_act, ends)?;
    let aid_str: &str = aid_obj.extract()?;
    let call_args = PyTuple::new(py, [final_act.unbind()])?;
    Ok(Some(
        engine
            .send_internal_impl(py, aid_str, &call_args, true)?
            .unbind(),
    ))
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
    engine.bindings().ctx_set_current_action(py, &act)?;
    let end_name = if let Ok(ra) = act.downcast::<PyRustAction>() {
        let aid_s = ra.get().inner.action_id.as_ref();
        let mut s = String::with_capacity(aid_s.len() + 4);
        s.push_str(aid_s);
        s.push_str(".end");
        s
    } else {
        let aid_obj = act.getattr(intern!(py, "action_id"))?;
        let aid_str: &str = aid_obj.extract()?;
        let mut s = String::with_capacity(aid_str.len() + 4);
        s.push_str(aid_str);
        s.push_str(".end");
        s
    };
    let call_args = PyTuple::new(py, [act.unbind()])?;
    Ok(Some(
        engine
            .send_internal_impl(py, &end_name, &call_args, true)?
            .unbind(),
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
    engine
        .bindings()
        .ctx_set_current_time_window(py, args.as_any())?;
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
    if let Ok(ra) = act.downcast::<PyRustAction>() {
        let aid = ra.get().inner.action_id.as_ref();
        if aid != erark_core::IDLE_ACTION {
            return Err(PyRuntimeError::new_err(format!(
                "{} got an action of {aid}",
                erark_core::IDLE_ACTION
            )));
        }
        return Ok(Some(PyTuple::empty(py).into_any().unbind()));
    }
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

#[inline]
fn same_py_map_or_chars(left: &Bound<'_, PyAny>, right: &Bound<'_, PyAny>) -> bool {
    if left.is(right) {
        return true;
    }
    if let (Ok(a), Ok(b)) = (
        left.downcast::<PyPersistentMap>(),
        right.downcast::<PyPersistentMap>(),
    ) {
        return a.get().inner.ptr_eq(&b.get().inner);
    }
    if let (Ok(a), Ok(b)) = (
        left.downcast::<PyCharacters>(),
        right.downcast::<PyCharacters>(),
    ) {
        return a.get().inner.ptr_eq(&b.get().inner);
    }
    false
}

#[inline]
fn py_chars_identity(chars: &Bound<'_, PyAny>) -> usize {
    if let Ok(c) = chars.downcast::<PyCharacters>() {
        return c.get().inner.identity_id();
    }
    chars.as_ptr() as usize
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

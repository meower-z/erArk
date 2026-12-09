use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::{Arc, Mutex, OnceLock, RwLock};

use erark_core::{
    CYCLE_LIMIT, CommitCause, CommitRouter, EngineError, HOOK_APPLY_EFFECTS,
    HOOK_CLAMP_TIME_ELAPSE, HOOK_END_ACTION, HOOK_PICK_NEXT_ACTION, HOOK_START_ACTION,
    HOOK_STEP_FAILED, HOOK_TIME_ELAPSE, HookIndex, SealTable, WatchSpec,
};
use pyo3::exceptions::{PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFrozenSet, PyInt, PyList, PySet, PyString, PyTuple};

use crate::extract_str_key;
use crate::state_bridge::state_err_to_py;

pub(crate) struct NativeMaintainerArgs<'a, 'py> {
    pub(crate) before: &'a Bound<'py, PyAny>,
    pub(crate) after: &'a Bound<'py, PyAny>,
    pub(crate) char_map: &'a HashMap<Arc<str>, BTreeSet<Arc<str>>>,
    pub(crate) roster_set: &'a BTreeSet<Arc<str>>,
    pub(crate) changed_slots: &'a Bound<'py, PySet>,
    pub(crate) track_writes: bool,
}

pub(crate) type NativeInputFn = Arc<
    dyn for<'py> Fn(Python<'py>, &KernelBindings, &Bound<'py, PyTuple>) -> PyResult<Option<PyObject>>
        + Send
        + Sync,
>;

pub(crate) type NativeOutputFn = Arc<
    dyn for<'py> Fn(Python<'py>, &KernelBindings, &Bound<'py, PyAny>) -> PyResult<Option<PyObject>>
        + Send
        + Sync,
>;

pub(crate) type NativeMaintainerFn = Arc<
    dyn for<'py> Fn(
            Python<'py>,
            &KernelBindings,
            &NativeMaintainerArgs<'_, 'py>,
        ) -> PyResult<Option<PyObject>>
        + Send
        + Sync,
>;

#[derive(Default)]
pub(crate) struct NativeCallbackRegistry {
    input_hooks: BTreeMap<String, NativeInputFn>,
    output_hooks: BTreeMap<String, NativeOutputFn>,
    commit_maintainers: BTreeMap<String, NativeMaintainerFn>,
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

    fn input_hook_ids(&self) -> Vec<&str> {
        self.input_hooks.keys().map(String::as_str).collect()
    }

    fn output_hook_ids(&self) -> Vec<&str> {
        self.output_hooks.keys().map(String::as_str).collect()
    }

    fn commit_maintainer_ids(&self) -> Vec<&str> {
        self.commit_maintainers.keys().map(String::as_str).collect()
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
}

struct EngineState {
    hooks: HookIndex,
    commit_router: CommitRouter,
    seals: SealTable,
    input_entries: Vec<PyInputEntry>,
    output_entries: Vec<PyOutputEntry>,
    maintainer_entries: Vec<PyMaintainerEntry>,
    stats: EngineStats,
}

pub(crate) struct KernelBindings {
    core_module: Py<PyAny>,
    context: Py<PyAny>,
    bodies: Py<PyAny>,
    orig_fire_event: Py<PyAny>,
    game_state_cls: Py<PyAny>,
    action_cls: Py<PyAny>,
    status_in_progress: Py<PyAny>,
    status_finished: Py<PyAny>,
    status_interrupted: Py<PyAny>,
    state_change_cls: Py<PyAny>,
    change_cls: Py<PyAny>,
    interrupt_cls: Py<PyAny>,
    add_character_cls: Py<PyAny>,
    remove_character_cls: Py<PyAny>,
    notice_cls: Py<PyAny>,
    intercept_cls: Py<PyAny>,
    commit_delta_cls: Py<PyAny>,
    changelist_cls: Py<PyAny>,
    dropped_changes_cls: Py<PyAny>,
    event_cycle_cls: Py<PyAny>,
    event_still_true_cls: Py<PyAny>,
    hook_sealed_cls: Py<PyAny>,
    pick_aborted_cls: Py<PyAny>,
    tracked_state_batch_cls: Py<PyAny>,
    run_rule_all_fn: Py<PyAny>,
    begin_data_only_scope_fn: Py<PyAny>,
    end_data_only_scope_fn: Py<PyAny>,
    begin_rule_writes_fn: Py<PyAny>,
    end_rule_writes_fn: Py<PyAny>,
    collect_writes_fn: Py<PyAny>,
    frozen_fn: Py<PyAny>,
    frozen_key_fn: Py<PyAny>,
    is_persistent_map_fn: Py<PyAny>,
    diff_map_keys_fn: Py<PyAny>,
    mapping_abc: Py<PyAny>,
    mapping_proxy_cls: Py<PyAny>,
    replace_fn: Py<PyAny>,
    eval_trigger_check_fn: Py<PyAny>,
    finished_no_end_fn: Py<PyAny>,
    transition_snapshot_py_fn: Py<PyAny>,
    send_fn: Py<PyAny>,
    idle_name: Arc<str>,
    cycle_limit: u64,
}

impl KernelBindings {
    pub(crate) fn context<'py>(&self, py: Python<'py>) -> &Bound<'py, PyAny> {
        self.context.bind(py)
    }

    pub(crate) fn new_game_state<'py>(
        &self,
        py: Python<'py>,
        clock: Bound<'py, PyAny>,
        characters: Bound<'py, PyAny>,
        data: Bound<'py, PyAny>,
        index: PyObject,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.game_state_cls
            .bind(py)
            .call1((clock, characters, data, index))
    }

    #[allow(dead_code)]
    pub(crate) fn new_state_change<'py>(
        &self,
        py: Python<'py>,
        who: Option<&str>,
        key: &str,
        old: PyObject,
        new: PyObject,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.state_change_cls.bind(py).call1((who, key, old, new))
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
        self.change_cls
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

#[pyclass(frozen, name = "KernelEngine")]
pub struct PyKernelEngine {
    bindings: KernelBindings,
    inner: Mutex<EngineState>,
}

impl PyKernelEngine {
    fn lock_state(&self) -> std::sync::MutexGuard<'_, EngineState> {
        self.inner.lock().expect("KernelEngine lock poisoned")
    }
    fn is_effect_obj(&self, py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<bool> {
        let b = &self.bindings;
        Ok(obj.is_instance(b.state_change_cls.bind(py))?
            || obj.is_instance(b.change_cls.bind(py))?
            || obj.is_instance(b.interrupt_cls.bind(py))?
            || obj.is_instance(b.add_character_cls.bind(py))?
            || obj.is_instance(b.remove_character_cls.bind(py))?
            || obj.is_instance(b.notice_cls.bind(py))?)
    }

    fn tracked_obj<'py>(
        &self,
        py: Python<'py>,
        result: Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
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

    fn collect_settled_ids(
        &self,
        py: Python<'_>,
        result: &Bound<'_, PyAny>,
        out: &mut std::collections::HashSet<usize>,
    ) -> PyResult<()> {
        if self.is_effect_obj(py, result)? {
            out.insert(result.as_ptr() as usize);
            return Ok(());
        }
        if result.is_instance(self.bindings.changelist_cls.bind(py))? {
            let dict = result.getattr("__dict__")?;
            dict.set_item("settled", true)?;
        }
        if result.is_instance_of::<PyTuple>() {
            let tup = result.downcast::<PyTuple>()?;
            for part in tup.iter() {
                self.collect_settled_ids(py, &part, out)?;
            }
        }
        Ok(())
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
                    Some(func) => match func(py, &self.bindings, &current)? {
                        Some(obj) => {
                            self.lock_state().stats.native_output_hits += 1;
                            obj.into_bound(py)
                        }
                        None => {
                            self.lock_state().stats.host_output_hits += 1;
                            cb_obj.bind(py).call1((current,))?
                        }
                    },
                    None => {
                        self.lock_state().stats.host_output_hits += 1;
                        cb_obj.bind(py).call1((current,))?
                    }
                };
                current = self.tracked_obj(py, next_res)?;
            }
        }
        Ok(current)
    }

    fn send_internal<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        args: &Bound<'py, PyTuple>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.lock_state().stats.sends += 1;
        let chain_opt = { self.lock_state().hooks.get(name).cloned() };
        let Some(chain) = chain_opt else {
            let body = self.bindings.bodies.bind(py).get_item(name)?;
            let res = body.call1(args)?;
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
                Some(func) => match func(py, &self.bindings, &cur_args)? {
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
                let val = next_val.getattr("value")?;
                return self.run_outputs_internal(py, &chain.outputs, val, Some(order));
            }
            cur_args = ensure_py_tuple(py, &next_val)?;
        }

        let body = self.bindings.bodies.bind(py).get_item(name)?;
        let body_res = body.call1(&cur_args)?;
        self.run_outputs_internal(py, &chain.outputs, body_res, None)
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
        let phase_obj = ctx.getattr("phase")?;
        let phase: &str = phase_obj.extract()?;
        if phase != "settle" {
            let prev_action = ctx.getattr("current_action")?;
            let prev_window = ctx.getattr("current_time_window")?;
            let res = f();
            let restore_action = ctx.setattr("current_action", &prev_action);
            let restore_window = ctx.setattr("current_time_window", &prev_window);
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
        ctx.setattr("dead", PyList::empty(py))?;
        let result = self.send_internal(py, name, args)?;
        let mut final_ids: std::collections::HashSet<usize> = std::collections::HashSet::new();
        self.collect_settled_ids(py, &result, &mut final_ids)?;
        let dead = ctx.getattr("dead")?;
        for items in dead.try_iter()? {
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

    fn apply_effects_internal(
        &self,
        py: Python<'_>,
        effects: &Bound<'_, PyAny>,
        cause: &str,
    ) -> PyResult<()> {
        let ctx = self.bindings.context.bind(py);
        let prev = ctx.getattr("commit_cause")?;
        ctx.setattr("commit_cause", cause)?;
        let args = PyTuple::new(py, [effects.clone().unbind()])?;
        let res = self.send_internal(py, HOOK_APPLY_EFFECTS, &args);
        ctx.setattr("commit_cause", prev)?;
        res?;
        Ok(())
    }

    fn set_action_internal(
        &self,
        py: Python<'_>,
        who: &Bound<'_, PyAny>,
        act: &Bound<'_, PyAny>,
        ends: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let ctx = self.bindings.context.bind(py);
        let before = ctx.getattr("state")?;
        let after = self
            .bindings
            .core_module
            .bind(py)
            .call_method1("with_action", (&before, who, act))?;
        ctx.setattr("state", &after)?;
        ctx.getattr("scheduler")?
            .call_method1("on_action_change", (&before, &after, who, act, ends))?;
        ctx.getattr("triggers")?
            .call_method1("on_action_change", (&before, &after, who))?;
        Ok(())
    }

    fn run_commit_maintainers<'py>(
        &self,
        py: Python<'py>,
        before: &Bound<'py, PyAny>,
        after: Bound<'py, PyAny>,
        changed_slots: &Bound<'py, PySet>,
        roster_touched: &Bound<'py, PySet>,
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
        let commit_hooks_obj = self.bindings.core_module.bind(py).getattr("_commit_hooks")?;
        let py_router = commit_hooks_obj.getattr("_router")?;
        if py_router.is_none() {
            let kwargs = PyDict::new(py);
            kwargs.set_item("needs_rebuild", needs_rebuild)?;
            kwargs.set_item("trig_needs_rebuild", trig_needs_rebuild)?;
            kwargs.set_item("track_sched", track_sched)?;
            kwargs.set_item("track_writes", track_writes)?;
            kwargs.set_item("cause", cause)?;
            let res = self.bindings.transition_snapshot_py_fn.bind(py).call(
                (commit_hooks_obj, before, after, changed_slots, roster_touched),
                Some(&kwargs),
            )?;
            let tup = res.downcast::<PyTuple>()?;
            return Ok((
                tup.get_item(0)?,
                tup.get_item(1)?.extract::<bool>()?,
                tup.get_item(2)?.extract::<bool>()?,
            ));
        }

        let has_loaded = { self.lock_state().commit_router.has_loaded() };
        if !has_loaded {
            return Ok((after, needs_rebuild, trig_needs_rebuild));
        }

        // Build delta key sets directly in Rust.
        let mut char_map: std::collections::HashMap<Arc<str>, BTreeSet<Arc<str>>> =
            std::collections::HashMap::new();
        let mut global_set: BTreeSet<Arc<str>> = BTreeSet::new();
        let mut roster_set: BTreeSet<Arc<str>> = BTreeSet::new();

        for item in roster_touched.iter() {
            roster_set.insert(extract_str_key(py, &item)?);
        }
        for slot in changed_slots.iter() {
            let tup = slot.downcast::<PyTuple>()?;
            let tag_obj = tup.get_item(0)?;
            let tag: &str = tag_obj.extract()?;
            if tag == "c" {
                let who = extract_str_key(py, &tup.get_item(1)?)?;
                let key = extract_str_key(py, &tup.get_item(2)?)?;
                char_map.entry(key).or_default().insert(who);
            } else if tag == "g" || tag == "gs" {
                let key = extract_str_key(py, &tup.get_item(1)?)?;
                global_set.insert(key);
            }
        }

        if trig_needs_rebuild {
            let before_chars = before.getattr("characters")?;
            let after_chars = after.getattr("characters")?;
            if !before_chars.is(&after_chars) {
                for k in before_chars.try_iter()? {
                    let k = k?;
                    if !after_chars.contains(&k)? {
                        roster_set.insert(extract_str_key(py, &k)?);
                    }
                }
                for pair in after_chars.call_method0("items")?.try_iter()? {
                    let pair = pair?;
                    let (who_obj, after_c): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
                    let before_c = before_chars.call_method1("get", (&who_obj,))?;
                    if before_c.is_none() {
                        roster_set.insert(extract_str_key(py, &who_obj)?);
                        continue;
                    }
                    let bd = before_c.getattr("data")?;
                    let ad = after_c.getattr("data")?;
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
            let before_data = before.getattr("data")?;
            let after_data = after.getattr("data")?;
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
                !roster_set.is_empty(),
            )
        };
        if matched_ids.is_empty() {
            return Ok((after, needs_rebuild, trig_needs_rebuild));
        }

        // Lazy Python CommitDelta construction (skipped entirely when only Native maintainers match!).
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
                let args = NativeMaintainerArgs {
                    before,
                    after: &current,
                    char_map: &char_map,
                    roster_set: &roster_set,
                    changed_slots,
                    track_writes: track_writes && !trig_needs_rebuild,
                };
                if let Some(next_obj) = func(py, &self.bindings, &args)? {
                    self.lock_state().stats.native_maintainer_hits += 1;
                    current = next_obj.into_bound(py);
                    continue;
                }
            }

            // Build Python CommitDelta once on first Host (or fallback) invocation.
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
                        roster_set.iter().map(|r| PyString::new(py, r.as_ref())),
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
                        .call1((current.getattr("characters")?,))?,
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
            if !nxt.getattr("clock")?.eq(current.getattr("clock")?)? {
                return Err(PyRuntimeError::new_err(format!(
                    "on_commit hook {} changed the clock",
                    fn_obj.bind(py).repr()?
                )));
            }
            if let Some(df) = &data_frame {
                let cur_chars = current.getattr("characters")?;
                let nxt_chars = nxt.getattr("characters")?;
                if !nxt_chars.is(&cur_chars) {
                    let nxt_id = nxt_chars.as_ptr() as usize;
                    if !df.contains(nxt_id)? {
                        needs_rebuild = true;
                    }
                }
            }
            if let Some(wf) = &wframe {
                let nxt_id = nxt.as_ptr() as usize;
                let hit = wf.call_method1("get", (nxt_id,))?;
                if hit.is_none() {
                    trig_needs_rebuild = true;
                } else {
                    let node = hit.get_item(1)?;
                    let slots_list = self.bindings.collect_writes_fn.bind(py).call1((node,))?;
                    for s in slots_list.try_iter()? {
                        changed_slots.add(s?)?;
                    }
                }
            }
            current = nxt;
        }

        Ok((current, needs_rebuild, trig_needs_rebuild))
    }

    fn fire_event_internal(&self, py: Python<'_>) -> PyResult<bool> {
        let core_mod = self.bindings.core_module.bind(py);
        let cur_fire = core_mod.getattr("_fire_event")?;
        if !cur_fire.is(self.bindings.orig_fire_event.bind(py)) {
            return cur_fire.call0()?.extract::<bool>();
        }
        let ctx = self.bindings.context.bind(py);
        let game = ctx.getattr("state")?;
        let events = core_mod.getattr("_events")?;
        let event_specs = core_mod.getattr("_event_specs")?;
        let found = ctx.getattr("triggers")?.call_method1(
            "next_firing",
            (&game, &events, &event_specs, self.bindings.eval_trigger_check_fn.bind(py)),
        )?;
        if found.is_none() {
            return Ok(false);
        }
        let tup = found.downcast::<PyTuple>()?;
        let check_id = tup.get_item(0)?;
        let spec = tup.get_item(1)?;
        let data = tup.get_item(2)?;

        let spec_name_obj = spec.getattr("name")?;
        let spec_name: &str = spec_name_obj.extract()?;
        let ev_args = PyTuple::new(py, [data.clone().unbind()])?;
        let effs = self.resolve_internal(py, spec_name, &ev_args)?;
        self.apply_effects_internal(py, &effs, "event")?;

        let post_game = ctx.getattr("state")?;
        let scope_obj = spec.getattr("scope")?;
        let scope: &str = scope_obj.extract()?;
        let who_obj = check_id.get_item(1)?;
        if scope == "per-protagonist" && !post_game.getattr("characters")?.contains(&who_obj)? {
            return Ok(true);
        }
        let post_pair = self
            .bindings
            .eval_trigger_check_fn
            .bind(py)
            .call1((&spec, &who_obj, &post_game))?;
        let post_tup = post_pair.downcast::<PyTuple>()?;
        let post_data = post_tup.get_item(0)?;
        let post_reads = post_tup.get_item(1)?;
        if post_data.eq(&data)? {
            let msg = format!("{spec_name} for {} is still true", data.str()?);
            let exc = self.bindings.event_still_true_cls.bind(py).call1((msg,))?;
            return Err(PyErr::from_value(exc));
        }
        ctx.getattr("triggers")?.call_method1(
            "after_fire",
            (&check_id, &spec, &post_game, &post_data, &post_reads),
        )?;
        Ok(true)
    }

    fn end_one_internal(&self, py: Python<'_>, ends: &Bound<'_, PyAny>) -> PyResult<bool> {
        let ctx = self.bindings.context.bind(py);
        let game = ctx.getattr("state")?;
        let ready_who = ctx
            .getattr("scheduler")?
            .call_method1("peek_ready_end", (&game, ends))?;
        if ready_who.is_none() {
            return Ok(false);
        }
        let mut act = game
            .getattr("characters")?
            .get_item(&ready_who)?
            .getattr("action")?;
        if !act
            .getattr("status")?
            .is(self.bindings.status_interrupted.bind(py))
        {
            let kwargs = PyDict::new(py);
            kwargs.set_item("status", self.bindings.status_finished.bind(py))?;
            act = self.bindings.replace_fn.bind(py).call((&act,), Some(&kwargs))?;
        }
        ctx.setattr("current_action", &act)?;
        let res = (|| -> PyResult<()> {
            let args = PyTuple::new(py, [act.clone().unbind()])?;
            let effects = self.resolve_internal(py, HOOK_END_ACTION, &args)?;
            let kwargs = PyDict::new(py);
            kwargs.set_item("end_settled", true)?;
            let settled = self
                .bindings
                .replace_fn
                .bind(py)
                .call((&act,), Some(&kwargs))?;
            self.set_action_internal(py, &ready_who, &settled, ends)?;
            self.apply_effects_internal(py, &effects, "action_end")
        })();
        ctx.setattr("current_action", py.None())?;
        res?;
        Ok(true)
    }

    fn step_inner_internal(&self, py: Python<'_>) -> PyResult<()> {
        let core_mod = self.bindings.core_module.bind(py);
        let ctx = self.bindings.context.bind(py);
        let ends = core_mod.getattr("_ends")?;
        ctx.setattr("phase", "settle")?;

        if self.fire_event_internal(py)? || self.end_one_internal(py, &ends)? {
            let unsettled: u64 = ctx.getattr("unsettled")?.extract::<u64>()? + 1;
            ctx.setattr("unsettled", unsettled)?;
            let limit: u64 = core_mod
                .getattr("CYCLE_LIMIT")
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

        ctx.setattr("unsettled", 0u64)?;
        let game = ctx.getattr("state")?;
        let sched = ctx.getattr("scheduler")?;
        let ready_who = sched.call_method1("peek_ready_pick", (&game, &ends))?;
        if !ready_who.is_none() {
            ctx.setattr("phase", "pick")?;
            let pick_args = PyTuple::new(py, [ready_who.clone().unbind()])?;
            let act = self.resolve_internal(py, HOOK_PICK_NEXT_ACTION, &pick_args)?;
            ctx.setattr("phase", "settle")?;
            if !act.is_instance(self.bindings.action_cls.bind(py))?
                || !act.getattr("who")?.eq(&ready_who)?
            {
                return Err(PyRuntimeError::new_err(format!(
                    "{}'s pick returned {}",
                    ready_who.str()?,
                    act.repr()?
                )));
            }
            ctx.setattr("current_action", &act)?;
            let res = (|| -> PyResult<()> {
                let start_args = PyTuple::new(py, [act.clone().unbind()])?;
                let effs = self.resolve_internal(py, HOOK_START_ACTION, &start_args)?;
                self.apply_effects_internal(py, &effs, "action_start")?;
                let done = self.bindings.finished_no_end_fn.bind(py).call1((
                    ctx.getattr("state")?,
                    &ready_who,
                    &ends,
                ))?;
                if !done.is_none() {
                    self.set_action_internal(py, &ready_who, &done, &ends)?;
                }
                Ok(())
            })();
            ctx.setattr("current_action", py.None())?;
            return res;
        }

        let start_clock = game.getattr("clock")?;
        let next_end = sched.call_method1("next_end", (&game, &ends))?;
        let clamp_args = PyTuple::new(py, [start_clock.clone().unbind(), next_end.clone().unbind()])?;
        let clamped_end = self.resolve_internal(py, HOOK_CLAMP_TIME_ELAPSE, &clamp_args)?;
        let valid_clamp = clamped_end.is_exact_instance_of::<PyInt>()
            && start_clock.le(&clamped_end)?
            && clamped_end.le(&next_end)?;
        if !valid_clamp {
            return Err(PyRuntimeError::new_err(format!(
                "clamp_time_elapse returned {}, expected int in [{}, {}]",
                clamped_end.repr()?,
                start_clock.str()?,
                next_end.str()?
            )));
        }

        let before_elapse = ctx.getattr("state")?;
        let after_clock = self.bindings.game_state_cls.bind(py).call1((
            &clamped_end,
            before_elapse.getattr("characters")?,
            before_elapse.getattr("data")?,
            before_elapse.getattr("index")?,
        ))?;
        let clock_pair = sched.call_method1("on_clock_change", (&before_elapse, &after_clock, &ends))?;
        let clock_tup = clock_pair.downcast::<PyTuple>()?;
        let new_state = clock_tup.get_item(0)?;
        let expired = clock_tup.get_item(1)?;
        ctx.setattr("state", &new_state)?;

        let triggers = ctx.getattr("triggers")?;
        triggers.call_method1("on_clock_change", (&before_elapse, &new_state))?;
        for who in expired.try_iter()? {
            let who = who?;
            triggers.call_method1("on_action_change", (&new_state, &new_state, &who))?;
        }
        ctx.setattr("boundary", &new_state)?;

        let elapse_args = PyTuple::new(py, [start_clock.unbind(), clamped_end.unbind()])?;
        ctx.setattr("current_time_window", &elapse_args)?;
        let res = (|| -> PyResult<()> {
            let elapsed = self.resolve_internal(py, HOOK_TIME_ELAPSE, &elapse_args)?;
            self.apply_effects_internal(py, &elapsed, "time_elapse")
        })();
        let clear_res = ctx.setattr("current_time_window", py.None());
        clear_res?;
        res
    }
}

#[pymethods]
impl PyKernelEngine {
    #[new]
    fn new(bindings_dict: &Bound<'_, PyDict>) -> PyResult<Self> {
        let idle_name_obj = get_req(bindings_dict, "idle_name")?;
        let idle_name: Arc<str> = Arc::from(idle_name_obj.bind(bindings_dict.py()).extract::<&str>()?);
        let cycle_limit: u64 = bindings_dict
            .get_item("cycle_limit")?
            .map(|v| v.extract::<u64>())
            .transpose()?
            .unwrap_or(CYCLE_LIMIT);

        let bindings = KernelBindings {
            core_module: get_req(bindings_dict, "core_module")?,
            context: get_req(bindings_dict, "context")?,
            bodies: get_req(bindings_dict, "bodies")?,
            orig_fire_event: get_req(bindings_dict, "orig_fire_event")?,
            game_state_cls: get_req(bindings_dict, "GameState")?,
            action_cls: get_req(bindings_dict, "Action")?,
            status_in_progress: get_req(bindings_dict, "IN_PROGRESS")?,
            status_finished: get_req(bindings_dict, "FINISHED")?,
            status_interrupted: get_req(bindings_dict, "INTERRUPTED")?,
            state_change_cls: get_req(bindings_dict, "StateChange")?,
            change_cls: get_req(bindings_dict, "Change")?,
            interrupt_cls: get_req(bindings_dict, "Interrupt")?,
            add_character_cls: get_req(bindings_dict, "AddCharacter")?,
            remove_character_cls: get_req(bindings_dict, "RemoveCharacter")?,
            notice_cls: get_req(bindings_dict, "Notice")?,
            intercept_cls: get_req(bindings_dict, "Intercept")?,
            commit_delta_cls: get_req(bindings_dict, "CommitDelta")?,
            changelist_cls: get_req(bindings_dict, "Changelist")?,
            dropped_changes_cls: get_req(bindings_dict, "DroppedChanges")?,
            event_cycle_cls: get_req(bindings_dict, "EventCycle")?,
            event_still_true_cls: get_req(bindings_dict, "EventStillTrue")?,
            hook_sealed_cls: get_req(bindings_dict, "HookSealed")?,
            pick_aborted_cls: get_req(bindings_dict, "_PickAborted")?,
            tracked_state_batch_cls: get_req(bindings_dict, "TrackedStateBatch")?,
            run_rule_all_fn: get_req(bindings_dict, "run_rule_all")?,
            begin_data_only_scope_fn: get_req(bindings_dict, "begin_data_only_scope")?,
            end_data_only_scope_fn: get_req(bindings_dict, "end_data_only_scope")?,
            begin_rule_writes_fn: get_req(bindings_dict, "begin_rule_writes")?,
            end_rule_writes_fn: get_req(bindings_dict, "end_rule_writes")?,
            collect_writes_fn: get_req(bindings_dict, "_collect_writes")?,
            frozen_fn: get_req(bindings_dict, "frozen")?,
            frozen_key_fn: get_req(bindings_dict, "_frozen_key")?,
            is_persistent_map_fn: get_req(bindings_dict, "is_persistent_map")?,
            diff_map_keys_fn: get_req(bindings_dict, "diff_map_keys")?,
            mapping_abc: get_req(bindings_dict, "Mapping")?,
            mapping_proxy_cls: get_req(bindings_dict, "MappingProxyType")?,
            replace_fn: get_req(bindings_dict, "replace")?,
            eval_trigger_check_fn: get_req(bindings_dict, "_eval_trigger_check")?,
            finished_no_end_fn: get_req(bindings_dict, "finished_no_end")?,
            transition_snapshot_py_fn: get_req(bindings_dict, "transition_snapshot")?,
            send_fn: get_req(bindings_dict, "_send")?,
            idle_name,
            cycle_limit,
        };

        Ok(Self {
            bindings,
            inner: Mutex::new(EngineState {
                hooks: HookIndex::new(),
                commit_router: CommitRouter::new(),
                seals: SealTable::new(),
                input_entries: Vec::new(),
                output_entries: Vec::new(),
                maintainer_entries: Vec::new(),
                stats: EngineStats::default(),
            }),
        })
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

    fn send<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        args: &Bound<'py, PyTuple>,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.with_non_settle_action_guard(py, || self.send_internal(py, name, args))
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
        let _ = CommitCause::parse(cause).map_err(state_err_to_py)?;
        self.lock_state().stats.apply_rounds += 1;

        let touched = PySet::empty(py)?;
        let changed_slots = PySet::empty(py)?;
        let roster_touched = PySet::empty(py)?;

        if !effects.is_truthy()? {
            return Ok((
                game,
                touched.unbind(),
                false,
                changed_slots.unbind(),
                roster_touched.unbind(),
                false,
            ));
        }

        let round_before = game.clone();
        let commit_hooks_obj = self.bindings.core_module.bind(py).getattr("_commit_hooks")?;
        let has_maintainers = if commit_hooks_obj.getattr("_router")?.is_none() {
            commit_hooks_obj.call_method0("has_loaded")?.extract::<bool>()?
        } else {
            self.lock_state().commit_router.has_loaded()
        };
        let collect_delta = track || has_maintainers;

        let mut cur_game = game;
        let mut batch = self.bindings.tracked_state_batch_cls.bind(py).call1((&cur_game,))?;
        let mut needs_rebuild = false;
        let mut trig_needs_rebuild = false;

        for e in effects.try_iter()? {
            let e = e?;
            if e.is_instance(self.bindings.state_change_cls.bind(py))? {
                let key = e.getattr("key")?;
                if owners.contains(&key)? {
                    return Err(PyRuntimeError::new_err(format!(
                        "{} changes only by its owner's rule",
                        key.str()?
                    )));
                }
                let who = e.getattr("who")?;
                let old = e.getattr("old")?;
                let current = batch.call_method1("value", (&who, &key))?;
                let mut matches = current.eq(&old)?;
                if !matches
                    && old.is_instance(self.bindings.mapping_abc.bind(py))?
                    && !self
                        .bindings
                        .is_persistent_map_fn
                        .bind(py)
                        .call1((&old,))?
                        .extract::<bool>()?
                {
                    let frozen_old = self.bindings.frozen_fn.bind(py).call1((&old,))?;
                    matches = current.eq(&frozen_old)?;
                }
                if !matches {
                    return Err(PyRuntimeError::new_err(format!(
                        "{} does not follow {}",
                        e.str()?,
                        current.repr()?
                    )));
                }
                let fixed_key = self.bindings.frozen_key_fn.bind(py).call1((&key,))?;
                let new_val = e.getattr("new")?;
                batch.call_method1("set_value", (&who, &fixed_key, &new_val))?;
                if collect_delta {
                    let slot = if who.is_none() {
                        PyTuple::new(
                            py,
                            [
                                PyString::new(py, "g").into_any().unbind(),
                                fixed_key.unbind(),
                            ],
                        )?
                    } else {
                        PyTuple::new(
                            py,
                            [
                                PyString::new(py, "c").into_any().unbind(),
                                who.unbind(),
                                fixed_key.unbind(),
                            ],
                        )?
                    };
                    changed_slots.add(slot)?;
                }
            } else if e.is_instance(self.bindings.change_cls.bind(py))? {
                let key = e.getattr("key")?;
                if !owners.contains(&key)? {
                    return Err(PyRuntimeError::new_err(format!(
                        "{} has no owner's rule",
                        key.str()?
                    )));
                }
                cur_game = batch.call_method0("finish")?;
                let rule_name = format!("apply {}", key.str()?);
                let rule_args = PyTuple::new(py, [cur_game.clone().unbind(), e.unbind()])?;
                let res = self.bindings.run_rule_all_fn.bind(py).call1((
                    &cur_game,
                    self.bindings.send_fn.bind(py),
                    &rule_name,
                    &rule_args,
                    track && !needs_rebuild,
                    collect_delta && !trig_needs_rebuild,
                ))?;
                let tup = res.downcast::<PyTuple>()?;
                let new_game = tup.get_item(0)?;
                let rebuilt = tup.get_item(1)?.extract::<bool>()?;
                let written = tup.get_item(2)?;
                if !new_game.is_instance(self.bindings.game_state_cls.bind(py))? {
                    return Err(PyRuntimeError::new_err(format!(
                        "{}'s rule returned {}",
                        key.str()?,
                        new_game.repr()?
                    )));
                }
                needs_rebuild = needs_rebuild || rebuilt;
                if collect_delta && !trig_needs_rebuild {
                    if written.is_none() {
                        trig_needs_rebuild = true;
                    } else {
                        for s in written.try_iter()? {
                            changed_slots.add(s?)?;
                        }
                    }
                }
                cur_game = new_game;
                batch = self
                    .bindings
                    .tracked_state_batch_cls
                    .bind(py)
                    .call1((&cur_game,))?;
            } else if e.is_instance(self.bindings.interrupt_cls.bind(py))? {
                let who = e.getattr("who")?;
                let act = batch.call_method1("action_of", (&who,))?;
                let clock = cur_game.getattr("clock")?;
                let start = act.getattr("start")?;
                let duration = act.getattr("duration")?;
                let end = start.add(&duration)?;
                if act
                    .getattr("status")?
                    .is(self.bindings.status_in_progress.bind(py))
                    && start.le(&clock)?
                    && clock.lt(&end)?
                {
                    let kwargs = PyDict::new(py);
                    kwargs.set_item("status", self.bindings.status_interrupted.bind(py))?;
                    kwargs.set_item("interrupted_at", &clock)?;
                    let interrupted = self
                        .bindings
                        .replace_fn
                        .bind(py)
                        .call((&act,), Some(&kwargs))?;
                    batch.call_method1("set_action", (&who, &interrupted))?;
                    touched.add(&who)?;
                    if track {
                        let slot = PyTuple::new(
                            py,
                            [PyString::new(py, "a").into_any().unbind(), who.unbind()],
                        )?;
                        changed_slots.add(slot)?;
                    }
                }
            } else if e.is_instance(self.bindings.add_character_cls.bind(py))? {
                let who = e.getattr("who")?;
                let clock = cur_game.getattr("clock")?;
                let kwargs = PyDict::new(py);
                kwargs.set_item("status", self.bindings.status_finished.bind(py))?;
                kwargs.set_item("interrupted_at", py.None())?;
                kwargs.set_item("end_settled", true)?;
                let act = self.bindings.action_cls.bind(py).call(
                    (
                        &who,
                        self.bindings.idle_name.as_ref(),
                        py.None(),
                        &clock,
                        0i64,
                    ),
                    Some(&kwargs),
                )?;
                let data = e.getattr("data")?;
                batch.call_method1("add_character", (&who, &act, &data))?;
                touched.add(&who)?;
                if collect_delta {
                    roster_touched.add(&who)?;
                }
            } else if e.is_instance(self.bindings.remove_character_cls.bind(py))? {
                let who = e.getattr("who")?;
                batch.call_method1("remove_character", (&who,))?;
                touched.add(&who)?;
                if collect_delta {
                    roster_touched.add(&who)?;
                }
            }
        }

        let after = batch.call_method0("finish")?;
        let (final_after, final_needs_rebuild, final_trig_rebuild) = self.run_commit_maintainers(
            py,
            &round_before,
            after,
            &changed_slots,
            &roster_touched,
            MaintainerRunOptions {
                needs_rebuild,
                trig_needs_rebuild,
                track_sched: track,
                track_writes: track,
                cause,
            },
        )?;
        Ok((
            final_after,
            touched.unbind(),
            final_needs_rebuild,
            changed_slots.unbind(),
            roster_touched.unbind(),
            final_trig_rebuild,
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
        let (synced, _, _) = self.run_commit_maintainers(
            py,
            &before,
            after,
            changed_slots,
            roster_touched,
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
        let core_mod = self.bindings.core_module.bind(py);
        let ctx = self.bindings.context.bind(py);
        let phase_obj = ctx.getattr("phase")?;
        let phase: &str = phase_obj.extract()?;
        if phase != "idle" {
            return Err(PyRuntimeError::new_err("step() inside a step"));
        }
        let lifecycle = core_mod.getattr("_lifecycle")?;
        if lifecycle.getattr("in_transition")?.extract::<bool>()? {
            return Err(PyRuntimeError::new_err(
                "step() inside a lifecycle callback",
            ));
        }

        self.lock_state().stats.steps += 1;
        let before = ctx.getattr("state")?;
        ctx.setattr("boundary", &before)?;

        let try_res: PyResult<()> = (|| {
            self.step_inner_internal(py)?;
            let after = ctx.getattr("state")?;
            let moved = !after.getattr("clock")?.eq(before.getattr("clock")?)?;
            let next_sub: u64 = if moved {
                0
            } else {
                ctx.getattr("sub")?.extract::<u64>()? + 1
            };
            ctx.setattr("sub", next_sub)?;
            Ok(())
        })();

        let result: PyResult<()> = match try_res {
            Ok(()) => Ok(()),
            Err(err) => {
                if err.is_instance(py, self.bindings.pick_aborted_cls.bind(py)) {
                    Ok(())
                } else {
                    (|| -> PyResult<()> {
                        ctx.setattr("state", &before)?;
                        ctx.setattr("boundary", &before)?;
                        ctx.getattr("scheduler")?.call_method0("invalidate")?;
                        ctx.getattr("triggers")?.call_method0("invalidate")?;
                        let empty = PyTuple::empty(py);
                        self.send_internal(py, HOOK_STEP_FAILED, &empty)?;
                        Err(err)
                    })()
                }
            }
        };

        let phase_res = ctx.setattr("phase", "idle");
        let boundary_res = ctx
            .getattr("state")
            .and_then(|final_state| ctx.setattr("boundary", &final_state));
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
        Ok(out.unbind())
    }
}

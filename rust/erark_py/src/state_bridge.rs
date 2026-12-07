use std::collections::BTreeSet;
use std::sync::Arc;

use erark_core::{
    Action, ActionStatus, Character, Characters, CommitRouter, GameState, MapUpdateOp,
    PersistentMap, Slot, StateBatch, StateError, Value, WatchSpec,
};
use pyo3::basic::CompareOp;
use pyo3::exceptions::{PyKeyError, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyString, PyTuple};

use crate::{
    PyPersistentMap, extract_str_key, intern_persistent_map, parse_map_updates, py_to_value,
    value_to_py,
};

pub(crate) fn state_err_to_py(err: StateError) -> PyErr {
    match err {
        StateError::InvalidDuration
        | StateError::InvalidActionState(_)
        | StateError::InvalidWatchSpec(_) => PyValueError::new_err(err.to_string()),
        StateError::CharacterNotFound(_)
        | StateError::CharacterAlreadyExists(_)
        | StateError::ClockChangedByMaintainer
        | StateError::MaintainerError(_) => PyRuntimeError::new_err(err.to_string()),
    }
}

fn slot_to_py(py: Python<'_>, slot: &Slot) -> PyResult<PyObject> {
    let tup = match slot {
        Slot::Clock => PyTuple::new(py, ["clock"])?,
        Slot::Roster => PyTuple::new(py, ["roster"])?,
        Slot::GlobalAll => PyTuple::new(py, ["global_all"])?,
        Slot::IndexAll => PyTuple::new(py, ["index_all"])?,
        Slot::Untracked => PyTuple::new(py, ["untracked"])?,
        Slot::Global(k) => PyTuple::new(py, ["g", k.as_ref()])?,
        Slot::GlobalPresent(k) => PyTuple::new(py, ["gp", k.as_ref()])?,
        Slot::GlobalSub(k, s) => PyTuple::new(py, ["gs", k.as_ref(), s.as_ref()])?,
        Slot::Index(k) => PyTuple::new(py, ["i", k.as_ref()])?,
        Slot::IndexPresent(k) => PyTuple::new(py, ["ip", k.as_ref()])?,
        Slot::IndexSub(k, s) => PyTuple::new(py, ["is", k.as_ref(), s.as_ref()])?,
        Slot::Char(w, k) => PyTuple::new(py, ["c", w.as_ref(), k.as_ref()])?,
        Slot::CharAll(w) => PyTuple::new(py, ["ca", w.as_ref()])?,
        Slot::CharAction(w) => PyTuple::new(py, ["a", w.as_ref()])?,
        Slot::CharExists(w) => PyTuple::new(py, ["e", w.as_ref()])?,
    };
    Ok(tup.into_any().unbind())
}

fn extract_str_iterable(
    py: Python<'_>,
    obj: Option<&Bound<'_, PyAny>>,
    reject_bare_str: bool,
) -> PyResult<Vec<Arc<str>>> {
    let Some(val) = obj else {
        return Ok(Vec::new());
    };
    if val.is_none() {
        return Ok(Vec::new());
    }
    if reject_bare_str && val.is_instance_of::<PyString>() {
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

fn extract_optional_persistent_map(
    py: Python<'_>,
    obj: Option<&Bound<'_, PyAny>>,
) -> PyResult<PersistentMap> {
    let Some(val) = obj else {
        return Ok(PersistentMap::empty());
    };
    if val.is_none() {
        return Ok(PersistentMap::empty());
    }
    if let Ok(pm) = val.downcast::<PyPersistentMap>() {
        return Ok(pm.get().inner.clone());
    }
    match py_to_value(py, val)? {
        Value::Map(m) => Ok(m),
        _ => Err(PyTypeError::new_err("expected a mapping or None")),
    }
}

fn extract_exact_i64(obj: &Bound<'_, PyAny>, field: &str) -> PyResult<i64> {
    if obj.is_instance_of::<PyBool>() {
        return Err(PyTypeError::new_err(format!("{field} must be exact int")));
    }
    obj.extract::<i64>()
        .map_err(|_| PyTypeError::new_err(format!("{field} must be exact int")))
}

#[pyclass(name = "CommitRouter")]
pub struct PyCommitRouter {
    inner: CommitRouter,
}

#[pymethods]
impl PyCommitRouter {
    #[new]
    fn new() -> Self {
        Self {
            inner: CommitRouter::new(),
        }
    }

    #[pyo3(signature = (module, callback_id, char_keys=None, global_keys=None, roster=false))]
    fn add_host(
        &mut self,
        py: Python<'_>,
        module: String,
        callback_id: u64,
        char_keys: Option<&Bound<'_, PyAny>>,
        global_keys: Option<&Bound<'_, PyAny>>,
        roster: bool,
    ) -> PyResult<()> {
        let ck = extract_str_iterable(py, char_keys, true)?;
        let gk = extract_str_iterable(py, global_keys, true)?;
        let spec = WatchSpec::new(ck, gk, roster).map_err(state_err_to_py)?;
        self.inner
            .add_host(module, spec, callback_id)
            .map_err(state_err_to_py)
    }

    fn load(&mut self, py: Python<'_>, plugins: &Bound<'_, PyAny>) -> PyResult<()> {
        let mods = extract_str_iterable(py, Some(plugins), true)?;
        self.inner.load(mods);
        Ok(())
    }

    fn has_loaded(&self) -> bool {
        self.inner.has_loaded()
    }

    fn is_loaded(&self, module: &str) -> bool {
        self.inner.is_loaded(module)
    }

    fn match_delta(
        &self,
        py: Python<'_>,
        char_keys: &Bound<'_, PyAny>,
        global_keys: &Bound<'_, PyAny>,
        roster_touched: &Bound<'_, PyAny>,
    ) -> PyResult<Py<PyTuple>> {
        if !self.inner.has_loaded() {
            return Ok(PyTuple::empty(py).unbind());
        }
        let ck = extract_str_iterable(py, Some(char_keys), true)?;
        let gk = extract_str_iterable(py, Some(global_keys), true)?;
        let has_roster = roster_touched.is_truthy()?;
        let ids = self.inner.match_host_ids(
            ck.iter().map(|s| s.as_ref()),
            gk.iter().map(|s| s.as_ref()),
            has_roster,
        );
        Ok(PyTuple::new(py, ids)?.unbind())
    }
}

#[pyclass(frozen, name = "RustAction")]
#[derive(Clone)]
pub struct PyRustAction {
    pub(crate) inner: Action,
}

#[pymethods]
impl PyRustAction {
    #[new]
    #[pyo3(signature = (who, action_id, action_data, start, duration, status="in_progress", interrupted_at=None, end_settled=None))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        py: Python<'_>,
        who: String,
        action_id: String,
        action_data: &Bound<'_, PyAny>,
        start: &Bound<'_, PyAny>,
        duration: &Bound<'_, PyAny>,
        status: &str,
        interrupted_at: Option<&Bound<'_, PyAny>>,
        end_settled: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Self> {
        let start_val = extract_exact_i64(start, "start")?;
        let duration_val = extract_exact_i64(duration, "duration")?;
        let end_settled_val = match end_settled {
            None => false,
            Some(obj) => {
                if !obj.is_instance_of::<PyBool>() {
                    return Err(PyTypeError::new_err("end_settled must be a bool"));
                }
                obj.extract::<bool>()?
            }
        };
        let parsed_status = ActionStatus::parse(status).map_err(state_err_to_py)?;
        let parsed_interrupted = match interrupted_at {
            None => None,
            Some(obj) if obj.is_none() => None,
            Some(obj) => Some(extract_exact_i64(obj, "interrupted_at")?),
        };
        let frozen_data = py_to_value(py, action_data)?;
        let act = Action::new(
            who,
            action_id,
            frozen_data,
            start_val,
            duration_val,
            parsed_status,
            parsed_interrupted,
            end_settled_val,
        )
        .map_err(state_err_to_py)?;
        Ok(Self { inner: act })
    }

    #[getter]
    fn who(&self) -> &str {
        self.inner.who.as_ref()
    }

    #[getter]
    fn action_id(&self) -> &str {
        self.inner.action_id.as_ref()
    }

    #[getter]
    fn action_data(&self, py: Python<'_>) -> PyResult<PyObject> {
        value_to_py(py, &self.inner.action_data)
    }

    #[getter]
    fn start(&self) -> i64 {
        self.inner.start
    }

    #[getter]
    fn duration(&self) -> i64 {
        self.inner.duration
    }

    #[getter]
    fn status(&self) -> &'static str {
        self.inner.status.as_str()
    }

    #[getter]
    fn interrupted_at(&self) -> Option<i64> {
        self.inner.interrupted_at
    }

    #[getter]
    fn end_settled(&self) -> bool {
        self.inner.end_settled
    }

    #[getter]
    fn end_time(&self) -> i64 {
        self.inner.end_time()
    }

    #[getter]
    fn elapsed(&self) -> i64 {
        self.inner.elapsed()
    }

    fn __richcmp__(
        &self,
        py: Python<'_>,
        other: &Bound<'_, PyAny>,
        op: CompareOp,
    ) -> PyResult<PyObject> {
        let Ok(other_act) = other.downcast::<PyRustAction>() else {
            return Ok(py.NotImplemented());
        };
        let eq = self.inner.who == other_act.get().inner.who
            && self.inner.action_id == other_act.get().inner.action_id
            && self.inner.start == other_act.get().inner.start
            && self.inner.duration == other_act.get().inner.duration
            && self.inner.status == other_act.get().inner.status
            && self.inner.interrupted_at == other_act.get().inner.interrupted_at
            && self.inner.end_settled == other_act.get().inner.end_settled
            && self
                .inner
                .action_data
                .py_eq(&other_act.get().inner.action_data);
        match op {
            CompareOp::Eq => Ok(PyBool::new(py, eq).to_owned().into_any().unbind()),
            CompareOp::Ne => Ok(PyBool::new(py, !eq).to_owned().into_any().unbind()),
            _ => Ok(py.NotImplemented()),
        }
    }

    fn __repr__(&self) -> String {
        format!(
            "RustAction(who={:?}, action_id={:?}, start={}, duration={}, status={:?})",
            self.inner.who.as_ref(),
            self.inner.action_id.as_ref(),
            self.inner.start,
            self.inner.duration,
            self.inner.status.as_str(),
        )
    }
}

#[pyclass(frozen, name = "RustCharacter")]
#[derive(Clone)]
pub struct PyRustCharacter {
    pub(crate) inner: Arc<Character>,
}

#[pymethods]
impl PyRustCharacter {
    #[new]
    #[pyo3(signature = (action, data=None))]
    fn new(
        py: Python<'_>,
        action: &PyRustAction,
        data: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Self> {
        let map = extract_optional_persistent_map(py, data)?;
        Ok(Self {
            inner: Arc::new(Character::new(action.inner.clone(), map)),
        })
    }

    #[getter]
    fn action(&self) -> PyRustAction {
        PyRustAction {
            inner: self.inner.action.clone(),
        }
    }

    #[getter]
    fn data(&self, py: Python<'_>) -> PyResult<PyObject> {
        intern_persistent_map(py, self.inner.data.clone())
    }

    fn __richcmp__(
        &self,
        py: Python<'_>,
        other: &Bound<'_, PyAny>,
        op: CompareOp,
    ) -> PyResult<PyObject> {
        let Ok(other_c) = other.downcast::<PyRustCharacter>() else {
            return Ok(py.NotImplemented());
        };
        let eq = Arc::ptr_eq(&self.inner, &other_c.get().inner)
            || (self.inner.action == other_c.get().inner.action
                && self.inner.data.py_eq(&other_c.get().inner.data));
        match op {
            CompareOp::Eq => Ok(PyBool::new(py, eq).to_owned().into_any().unbind()),
            CompareOp::Ne => Ok(PyBool::new(py, !eq).to_owned().into_any().unbind()),
            _ => Ok(py.NotImplemented()),
        }
    }

    fn __repr__(&self) -> String {
        format!(
            "RustCharacter(who={:?}, data_len={})",
            self.inner.action.who.as_ref(),
            self.inner.data.len()
        )
    }
}

#[pyclass(frozen, name = "RustGameState")]
#[derive(Clone)]
pub struct PyRustGameState {
    pub(crate) inner: GameState,
}

#[pymethods]
impl PyRustGameState {
    #[new]
    #[pyo3(signature = (clock, characters=None, data=None, index=None))]
    fn new(
        py: Python<'_>,
        clock: &Bound<'_, PyAny>,
        characters: Option<&Bound<'_, PyAny>>,
        data: Option<&Bound<'_, PyAny>>,
        index: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Self> {
        let clock_val = extract_exact_i64(clock, "clock")?;
        let chars = match characters {
            None => Characters::empty(),
            Some(obj) if obj.is_none() => Characters::empty(),
            Some(obj) => {
                let mut entries: Vec<(Arc<str>, Arc<Character>)> = Vec::new();
                if let Ok(dict) = obj.downcast::<PyDict>() {
                    entries.reserve(dict.len());
                    for (k, v) in dict.iter() {
                        let who = extract_str_key(py, &k)?;
                        let ch = v.downcast::<PyRustCharacter>().map_err(|_| {
                            PyTypeError::new_err("characters values must be RustCharacter")
                        })?;
                        entries.push((who, ch.get().inner.clone()));
                    }
                } else {
                    let items = obj.call_method0("items")?;
                    for pair in items.try_iter()? {
                        let pair = pair?;
                        let (k, v): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
                        let who = extract_str_key(py, &k)?;
                        let ch = v.downcast::<PyRustCharacter>().map_err(|_| {
                            PyTypeError::new_err("characters values must be RustCharacter")
                        })?;
                        entries.push((who, ch.get().inner.clone()));
                    }
                }
                Characters::from_entries(entries)
            }
        };
        let data_map = extract_optional_persistent_map(py, data)?;
        let index_map = extract_optional_persistent_map(py, index)?;
        Ok(Self {
            inner: GameState::new(clock_val, chars, data_map, index_map),
        })
    }

    #[getter]
    fn clock(&self) -> i64 {
        self.inner.clock
    }

    #[getter]
    fn data(&self, py: Python<'_>) -> PyResult<PyObject> {
        intern_persistent_map(py, self.inner.data.clone())
    }

    #[getter]
    fn index(&self, py: Python<'_>) -> PyResult<PyObject> {
        intern_persistent_map(py, self.inner.index.clone())
    }

    #[getter]
    fn characters_identity_id(&self) -> usize {
        self.inner.characters.identity_id()
    }

    #[getter]
    fn character_ids(&self) -> Vec<String> {
        self.inner
            .characters
            .sorted_entries()
            .into_iter()
            .map(|(k, _)| k.to_string())
            .collect()
    }

    fn character(&self, who: &str) -> PyResult<PyRustCharacter> {
        match self.inner.characters.get(who) {
            Some(ch) => Ok(PyRustCharacter { inner: ch.clone() }),
            None => Err(PyKeyError::new_err(who.to_string())),
        }
    }

    fn contains_character(&self, who: &str) -> bool {
        self.inner.characters.contains_key(who)
    }

    fn character_count(&self) -> usize {
        self.inner.characters.len()
    }

    #[pyo3(signature = (who, key))]
    fn value(&self, py: Python<'_>, who: Option<&str>, key: &str) -> PyResult<PyObject> {
        match self.inner.value(who, key).map_err(state_err_to_py)? {
            Some(v) => value_to_py(py, v),
            None => Ok(py.None()),
        }
    }

    fn index_value(&self, py: Python<'_>, key: &str) -> PyResult<PyObject> {
        match self.inner.index_value(key) {
            Some(v) => value_to_py(py, v),
            None => Ok(py.None()),
        }
    }

    #[pyo3(signature = (who, key, new))]
    fn with_value(
        &self,
        py: Python<'_>,
        who: Option<&str>,
        key: &Bound<'_, PyAny>,
        new: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let fixed_key = extract_str_key(py, key)?;
        let val = py_to_value(py, new)?;
        let next = self
            .inner
            .with_value(who, fixed_key, val)
            .map_err(state_err_to_py)?;
        Ok(Self { inner: next })
    }

    fn with_index(
        &self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        new: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let fixed_key = extract_str_key(py, key)?;
        let val = py_to_value(py, new)?;
        Ok(Self {
            inner: self.inner.with_index(fixed_key, val),
        })
    }

    fn with_action(&self, who: &str, act: &PyRustAction) -> PyResult<Self> {
        let next = self
            .inner
            .with_action(who, act.inner.clone())
            .map_err(state_err_to_py)?;
        Ok(Self { inner: next })
    }

    fn with_data(&self, py: Python<'_>, updates: &Bound<'_, PyAny>) -> PyResult<Self> {
        let items = updates.call_method0("items")?;
        let mut pairs: Vec<(Arc<str>, Value)> = Vec::new();
        for pair in items.try_iter()? {
            let pair = pair?;
            let (k, v): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
            pairs.push((extract_str_key(py, &k)?, py_to_value(py, &v)?));
        }
        Ok(Self {
            inner: self.inner.with_data(pairs),
        })
    }

    #[pyo3(signature = (who, key, updates, delete_sentinel))]
    fn with_map_updates(
        &self,
        py: Python<'_>,
        who: Option<&str>,
        key: &Bound<'_, PyAny>,
        updates: &Bound<'_, PyAny>,
        delete_sentinel: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let fixed_key = extract_str_key(py, key)?;
        let ops: Vec<(Arc<str>, MapUpdateOp)> = parse_map_updates(py, updates, delete_sentinel)?;
        let next = self
            .inner
            .with_map_updates(who, fixed_key, &ops)
            .map_err(state_err_to_py)?;
        Ok(Self { inner: next })
    }

    fn with_index_updates(
        &self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        updates: &Bound<'_, PyAny>,
        delete_sentinel: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let fixed_key = extract_str_key(py, key)?;
        let ops = parse_map_updates(py, updates, delete_sentinel)?;
        Ok(Self {
            inner: self.inner.with_index_updates(fixed_key, &ops),
        })
    }

    fn with_clock(&self, clock: &Bound<'_, PyAny>) -> PyResult<Self> {
        let clock_val = extract_exact_i64(clock, "clock")?;
        Ok(Self {
            inner: self.inner.with_clock(clock_val),
        })
    }

    fn batch(&self) -> PyRustStateBatch {
        PyRustStateBatch {
            inner: Some(StateBatch::new(self.inner.clone())),
            last_slots: Vec::new(),
            last_roster: BTreeSet::new(),
            last_data_only: false,
        }
    }

    fn __richcmp__(
        &self,
        py: Python<'_>,
        other: &Bound<'_, PyAny>,
        op: CompareOp,
    ) -> PyResult<PyObject> {
        let Ok(other_s) = other.downcast::<PyRustGameState>() else {
            return Ok(py.NotImplemented());
        };
        let eq = self.inner == other_s.get().inner;
        match op {
            CompareOp::Eq => Ok(PyBool::new(py, eq).to_owned().into_any().unbind()),
            CompareOp::Ne => Ok(PyBool::new(py, !eq).to_owned().into_any().unbind()),
            _ => Ok(py.NotImplemented()),
        }
    }

    fn __repr__(&self) -> String {
        format!(
            "RustGameState(clock={}, characters={}, data_len={}, index_len={})",
            self.inner.clock,
            self.inner.characters.len(),
            self.inner.data.len(),
            self.inner.index.len(),
        )
    }
}

#[pyclass(name = "RustStateBatch")]
pub struct PyRustStateBatch {
    inner: Option<StateBatch>,
    last_slots: Vec<Slot>,
    last_roster: BTreeSet<Arc<str>>,
    last_data_only: bool,
}

impl PyRustStateBatch {
    fn batch_ref(&self) -> PyResult<&StateBatch> {
        self.inner
            .as_ref()
            .ok_or_else(|| PyValueError::new_err("batch has already been finished"))
    }

    fn batch_mut(&mut self) -> PyResult<&mut StateBatch> {
        self.inner
            .as_mut()
            .ok_or_else(|| PyValueError::new_err("batch has already been finished"))
    }
}

#[pymethods]
impl PyRustStateBatch {
    #[new]
    fn new(base: &PyRustGameState) -> Self {
        Self {
            inner: Some(StateBatch::new(base.inner.clone())),
            last_slots: Vec::new(),
            last_roster: BTreeSet::new(),
            last_data_only: false,
        }
    }

    #[getter]
    fn dirty(&self) -> PyResult<bool> {
        Ok(self.batch_ref()?.dirty())
    }

    #[getter]
    fn data_only(&self) -> bool {
        match &self.inner {
            Some(b) => b.data_only(),
            None => self.last_data_only,
        }
    }

    #[getter]
    fn roster_touched(&self) -> Vec<String> {
        let set = match &self.inner {
            Some(b) => b.roster_touched(),
            None => &self.last_roster,
        };
        set.iter().map(|s| s.to_string()).collect()
    }

    #[getter]
    fn changed_slots(&self, py: Python<'_>) -> PyResult<Vec<PyObject>> {
        let slots = match &self.inner {
            Some(b) => b.changed_slots(),
            None => &self.last_slots,
        };
        let mut out = Vec::with_capacity(slots.len());
        for slot in slots {
            out.push(slot_to_py(py, slot)?);
        }
        Ok(out)
    }

    fn action_of(&self, who: &str) -> PyResult<PyRustAction> {
        let act = self
            .batch_ref()?
            .action_of(who)
            .map_err(state_err_to_py)?;
        Ok(PyRustAction { inner: act.clone() })
    }

    #[pyo3(signature = (who, key))]
    fn value(&self, py: Python<'_>, who: Option<&str>, key: &str) -> PyResult<PyObject> {
        match self
            .batch_ref()?
            .value(who, key)
            .map_err(state_err_to_py)?
        {
            Some(v) => value_to_py(py, v),
            None => Ok(py.None()),
        }
    }

    #[pyo3(signature = (who, key, new))]
    fn set_value(
        &mut self,
        py: Python<'_>,
        who: Option<&str>,
        key: &Bound<'_, PyAny>,
        new: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let fixed_key = extract_str_key(py, key)?;
        let val = py_to_value(py, new)?;
        self.batch_mut()?
            .set_value(who, fixed_key, val)
            .map_err(state_err_to_py)
    }

    #[pyo3(signature = (who, key, updates, delete_sentinel))]
    fn update_map(
        &mut self,
        py: Python<'_>,
        who: Option<&str>,
        key: &Bound<'_, PyAny>,
        updates: &Bound<'_, PyAny>,
        delete_sentinel: &Bound<'_, PyAny>,
    ) -> PyResult<bool> {
        let fixed_key = extract_str_key(py, key)?;
        let ops = parse_map_updates(py, updates, delete_sentinel)?;
        self.batch_mut()?
            .update_map(who, fixed_key, &ops)
            .map_err(state_err_to_py)
    }

    fn set_action(&mut self, who: &str, act: &PyRustAction) -> PyResult<()> {
        self.batch_mut()?
            .set_action(who, act.inner.clone())
            .map_err(state_err_to_py)
    }

    #[pyo3(signature = (who, act, data=None))]
    fn add_character(
        &mut self,
        py: Python<'_>,
        who: String,
        act: &PyRustAction,
        data: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<()> {
        let map = extract_optional_persistent_map(py, data)?;
        self.batch_mut()?
            .add_character(who, act.inner.clone(), map)
            .map_err(state_err_to_py)
    }

    fn remove_character(&mut self, who: &str) -> PyResult<()> {
        self.batch_mut()?
            .remove_character(who)
            .map_err(state_err_to_py)
    }

    fn finish(&mut self) -> PyResult<PyRustGameState> {
        let batch = self
            .inner
            .take()
            .ok_or_else(|| PyValueError::new_err("batch has already been finished"))?;
        let committed = batch.finish_tracked();
        self.last_slots = committed.changed_slots;
        self.last_roster = committed.roster_touched;
        self.last_data_only = committed.data_only;
        Ok(PyRustGameState {
            inner: committed.state,
        })
    }
}

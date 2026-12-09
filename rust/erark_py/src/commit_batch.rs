use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::{Arc, Mutex};
use std::sync::atomic::{AtomicBool, Ordering};

use erark_core::{
    Action as CoreAction, ActionStatus as CoreActionStatus, ChangePayload,
    Character as CoreCharacter, Effect, FxBuildHasher, GameState as CoreGameState, PersistentMap,
    PersistentMapMutation, Slot, Value,
};
use pyo3::exceptions::{PyIndexError, PyRuntimeError, PyTypeError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PySlice, PyString, PyTuple};

use crate::engine_bridge::KernelBindings;
use crate::state_bridge::{PyRustGameState, slot_to_py};
use crate::{
    PyPersistentMap, extract_str_key, py_to_value, value_to_py, wrap_characters,
    wrap_persistent_map,
};

pub(crate) struct EffectClasses {
    pub(crate) state_change_cls: Py<PyAny>,
    pub(crate) change_cls: Py<PyAny>,
    pub(crate) interrupt_cls: Py<PyAny>,
    pub(crate) add_character_cls: Py<PyAny>,
    pub(crate) remove_character_cls: Py<PyAny>,
    pub(crate) notice_cls: Py<PyAny>,
}

impl EffectClasses {
    pub(crate) fn effect_to_py(&self, py: Python<'_>, eff: &Effect) -> PyResult<PyObject> {
        match eff {
            Effect::StateChange { who, key, old, new } => {
                let old_py = value_to_py(py, old)?;
                let new_py = value_to_py(py, new)?;
                let obj = self.state_change_cls.bind(py).call1((
                    who.as_deref(),
                    key.as_ref(),
                    old_py,
                    new_py,
                ))?;
                Ok(obj.unbind())
            }
            Effect::Change(ChangePayload {
                who,
                key,
                op,
                operand,
                reason,
            }) => {
                let op_py = value_to_py(py, operand)?;
                let reason_py = value_to_py(py, reason)?;
                let obj = self.change_cls.bind(py).call1((
                    who.as_deref(),
                    key.as_ref(),
                    op.as_ref(),
                    op_py,
                    reason_py,
                ))?;
                Ok(obj.unbind())
            }
            Effect::Interrupt { who } => {
                let obj = self.interrupt_cls.bind(py).call1((who.as_ref(),))?;
                Ok(obj.unbind())
            }
            Effect::AddCharacter { who, data } => {
                let py_data = wrap_persistent_map(py, data.clone())?;
                let obj = self
                    .add_character_cls
                    .bind(py)
                    .call1((who.as_ref(), py_data))?;
                Ok(obj.unbind())
            }
            Effect::RemoveCharacter { who } => {
                let obj = self.remove_character_cls.bind(py).call1((who.as_ref(),))?;
                Ok(obj.unbind())
            }
            Effect::Notice { .. } => Err(PyTypeError::new_err(
                "native Effect::Notice is not supported in NativeEffectBatch",
            )),
        }
    }
}

pub(crate) struct BatchTrackState {
    pub(crate) settled: AtomicBool,
    pub(crate) materialized: Mutex<Option<Py<PyTuple>>>,
}

/// Rust-native immutable effect batch that stays zero-copy inside `KernelEngine`
/// and lazily materializes Python `StateChange`/`Change` objects only when inspected from Python.
#[pyclass(frozen, name = "NativeEffectBatch")]
pub(crate) struct PyNativeEffectBatch {
    effects: Vec<Effect>,
    py_effects: Vec<Py<PyAny>>,
    tail_py_effects: Vec<Py<PyAny>>,
    has_notices: bool,
    has_roster_ops: bool,
    track: Arc<BatchTrackState>,
    classes: Arc<EffectClasses>,
}

fn native_effects_have_roster_ops(effects: &[Effect]) -> bool {
    effects
        .iter()
        .any(|e| matches!(e, Effect::AddCharacter { .. } | Effect::RemoveCharacter { .. }))
}

impl PyNativeEffectBatch {
    pub(crate) fn new(
        effects: Vec<Effect>,
        py_effects: Vec<Py<PyAny>>,
        has_notices: bool,
        classes: Arc<EffectClasses>,
    ) -> Self {
        Self::new_with_tail(effects, py_effects, Vec::new(), has_notices, false, classes)
    }

    pub(crate) fn new_with_flags(
        effects: Vec<Effect>,
        py_effects: Vec<Py<PyAny>>,
        has_notices: bool,
        has_roster_ops: bool,
        classes: Arc<EffectClasses>,
    ) -> Self {
        Self::new_with_tail(
            effects,
            py_effects,
            Vec::new(),
            has_notices,
            has_roster_ops,
            classes,
        )
    }

    pub(crate) fn new_with_tail(
        effects: Vec<Effect>,
        py_effects: Vec<Py<PyAny>>,
        tail_py_effects: Vec<Py<PyAny>>,
        has_notices: bool,
        has_roster_ops: bool,
        classes: Arc<EffectClasses>,
    ) -> Self {
        let roster = has_roster_ops || native_effects_have_roster_ops(&effects);
        Self {
            effects,
            py_effects,
            tail_py_effects,
            has_notices,
            has_roster_ops: roster,
            track: Arc::new(BatchTrackState {
                settled: AtomicBool::new(false),
                materialized: Mutex::new(None),
            }),
            classes,
        }
    }

    pub(crate) fn is_empty(&self) -> bool {
        self.py_effects.is_empty() && self.effects.is_empty() && self.tail_py_effects.is_empty()
    }

    pub(crate) fn mark_settled(&self) {
        self.track.settled.store(true, Ordering::Relaxed);
    }

    pub(crate) fn track_state(&self) -> Arc<BatchTrackState> {
        Arc::clone(&self.track)
    }

    pub(crate) fn effects(&self) -> &[Effect] {
        &self.effects
    }

    pub(crate) fn py_effects(&self) -> &[Py<PyAny>] {
        &self.py_effects
    }

    pub(crate) fn tail_py_effects(&self) -> &[Py<PyAny>] {
        &self.tail_py_effects
    }

    pub(crate) fn has_notices_flag(&self) -> bool {
        self.has_notices
    }

    pub(crate) fn classes(&self) -> &Arc<EffectClasses> {
        &self.classes
    }

    pub(crate) fn materialize_tuple<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        {
            let guard = self
                .track
                .materialized
                .lock()
                .expect("NativeEffectBatch materialized lock poisoned");
            if let Some(ref cached) = *guard {
                return Ok(cached.bind(py).clone());
            }
        }
        let total = self.py_effects.len() + self.effects.len() + self.tail_py_effects.len();
        let mut out: Vec<PyObject> = Vec::with_capacity(total);
        for obj in &self.py_effects {
            out.push(obj.clone_ref(py));
        }
        for eff in &self.effects {
            out.push(self.classes.effect_to_py(py, eff)?);
        }
        for obj in &self.tail_py_effects {
            out.push(obj.clone_ref(py));
        }
        let tup = PyTuple::new(py, out)?;
        let mut guard = self
            .track
            .materialized
            .lock()
            .expect("NativeEffectBatch materialized lock poisoned");
        *guard = Some(tup.clone().unbind());
        Ok(tup)
    }

    pub(crate) fn append_native(
        py: Python<'_>,
        existing: &Bound<'_, PyAny>,
        emitted: Vec<Effect>,
        classes: Arc<EffectClasses>,
        notice_cls: &Bound<'_, PyAny>,
    ) -> PyResult<PyObject> {
        if emitted.is_empty() {
            return Ok(existing.clone().unbind());
        }
        let add_cls = classes.add_character_cls.bind(py);
        let rem_cls = classes.remove_character_cls.bind(py);
        if let Ok(batch) = existing.downcast::<PyNativeEffectBatch>() {
            let b = batch.get();
            b.mark_settled();
            if b.tail_py_effects.is_empty() {
                let mut combined_py = Vec::with_capacity(b.py_effects.len());
                for obj in &b.py_effects {
                    combined_py.push(obj.clone_ref(py));
                }
                let mut combined_native = Vec::with_capacity(b.effects.len() + emitted.len());
                combined_native.extend(b.effects.iter().cloned());
                combined_native.extend(emitted);
                let next = PyNativeEffectBatch::new_with_flags(
                    combined_native,
                    combined_py,
                    b.has_notices,
                    b.has_roster_ops,
                    classes,
                );
                return Ok(Py::new(py, next)?.into_any());
            }
            let tup = b.materialize_tuple(py)?;
            let mut combined_py = Vec::with_capacity(tup.len());
            for item in tup.iter() {
                combined_py.push(item.unbind());
            }
            let next = PyNativeEffectBatch::new_with_flags(
                emitted,
                combined_py,
                b.has_notices,
                b.has_roster_ops,
                classes,
            );
            return Ok(Py::new(py, next)?.into_any());
        }
        let mut py_effects: Vec<Py<PyAny>> = Vec::new();
        let mut has_notices = false;
        let mut has_roster_ops = false;
        if let Ok(tup) = existing.downcast::<PyTuple>() {
            if !tup.is_empty() {
                py_effects.reserve(tup.len());
                for item in tup.iter() {
                    if item.is_instance(notice_cls)? {
                        has_notices = true;
                    }
                    if item.is_instance(add_cls)? || item.is_instance(rem_cls)? {
                        has_roster_ops = true;
                    }
                    py_effects.push(item.unbind());
                }
            }
        } else {
            for item in existing.try_iter()? {
                let item = item?;
                if item.is_instance(notice_cls)? {
                    has_notices = true;
                }
                if item.is_instance(add_cls)? || item.is_instance(rem_cls)? {
                    has_roster_ops = true;
                }
                py_effects.push(item.unbind());
            }
        }
        let next = PyNativeEffectBatch::new_with_flags(
            emitted,
            py_effects,
            has_notices,
            has_roster_ops,
            classes,
        );
        Ok(Py::new(py, next)?.into_any())
    }
}

#[pymethods]
impl PyNativeEffectBatch {
    #[getter]
    fn has_notices(&self) -> bool {
        self.has_notices
    }

    #[getter]
    fn has_roster_ops(&self) -> bool {
        self.has_roster_ops
    }

    fn append_py(&self, py: Python<'_>, extra: &Bound<'_, PyAny>) -> PyResult<PyObject> {
        let mut extra_items: Vec<Py<PyAny>> = Vec::new();
        let mut extra_notices = false;
        let mut extra_roster = false;
        let notice_cls = self.classes.notice_cls.bind(py);
        let add_cls = self.classes.add_character_cls.bind(py);
        let rem_cls = self.classes.remove_character_cls.bind(py);
        if let Ok(list) = extra.downcast::<PyList>() {
            if list.is_empty() {
                return Ok(PyNativeEffectBatch::new_with_tail(
                    self.effects.clone(),
                    self.py_effects.iter().map(|o| o.clone_ref(py)).collect(),
                    self.tail_py_effects.iter().map(|o| o.clone_ref(py)).collect(),
                    self.has_notices,
                    self.has_roster_ops,
                    Arc::clone(&self.classes),
                )
                .into_pyobject(py)?
                .into_any()
                .unbind());
            }
            extra_items.reserve(list.len());
            for item in list.iter() {
                if item.is_instance(notice_cls)? {
                    extra_notices = true;
                }
                if item.is_instance(add_cls)? || item.is_instance(rem_cls)? {
                    extra_roster = true;
                }
                extra_items.push(item.unbind());
            }
        } else {
            for item in extra.try_iter()? {
                let item = item?;
                if item.is_instance(notice_cls)? {
                    extra_notices = true;
                }
                if item.is_instance(add_cls)? || item.is_instance(rem_cls)? {
                    extra_roster = true;
                }
                extra_items.push(item.unbind());
            }
        }
        self.mark_settled();
        let mut combined_py = Vec::with_capacity(self.py_effects.len());
        for obj in &self.py_effects {
            combined_py.push(obj.clone_ref(py));
        }
        let mut combined_tail =
            Vec::with_capacity(self.tail_py_effects.len() + extra_items.len());
        for obj in &self.tail_py_effects {
            combined_tail.push(obj.clone_ref(py));
        }
        combined_tail.extend(extra_items);
        let next = PyNativeEffectBatch::new_with_tail(
            self.effects.clone(),
            combined_py,
            combined_tail,
            self.has_notices || extra_notices,
            self.has_roster_ops || extra_roster,
            Arc::clone(&self.classes),
        );
        Ok(Py::new(py, next)?.into_any())
    }

    fn __len__(&self) -> usize {
        self.py_effects.len() + self.effects.len() + self.tail_py_effects.len()
    }

    fn __bool__(&self) -> bool {
        !self.is_empty()
    }

    fn __iter__(&self, py: Python<'_>) -> PyResult<PyObject> {
        let tup = self.materialize_tuple(py)?;
        Ok(tup.call_method0(intern!(py, "__iter__"))?.unbind())
    }

    fn __getitem__(&self, py: Python<'_>, index: &Bound<'_, PyAny>) -> PyResult<PyObject> {
        if index.is_instance_of::<PySlice>() {
            let tup = self.materialize_tuple(py)?;
            return Ok(tup.as_any().get_item(index)?.unbind());
        }
        let raw_idx: isize = index.extract()?;
        let total = self.__len__() as isize;
        let idx = if raw_idx < 0 { raw_idx + total } else { raw_idx };
        if idx < 0 || idx >= total {
            return Err(PyIndexError::new_err("NativeEffectBatch index out of range"));
        }
        let tup = self.materialize_tuple(py)?;
        Ok(tup.get_item(idx as usize)?.unbind())
    }

    fn __eq__(&self, py: Python<'_>, other: &Bound<'_, PyAny>) -> PyResult<PyObject> {
        if let Ok(other_batch) = other.downcast::<PyNativeEffectBatch>() {
            let ob = other_batch.get();
            if self.__len__() != ob.__len__() {
                return Ok(false.into_pyobject(py)?.to_owned().into_any().unbind());
            }
            let a = self.materialize_tuple(py)?;
            let b = ob.materialize_tuple(py)?;
            let eq = a.eq(&b)?;
            return Ok(eq.into_pyobject(py)?.to_owned().into_any().unbind());
        }
        if other.is_instance_of::<PyTuple>() {
            let tup = self.materialize_tuple(py)?;
            let eq = tup.eq(other)?;
            return Ok(eq.into_pyobject(py)?.to_owned().into_any().unbind());
        }
        Ok(py.NotImplemented())
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        let tup = self.materialize_tuple(py)?;
        tup.repr()?.extract()
    }
}

fn extract_pm_from_py(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<PersistentMap> {
    if let Ok(pm) = obj.downcast::<PyPersistentMap>() {
        return Ok(pm.get().inner.clone());
    }
    match py_to_value(py, obj)? {
        Value::Map(m) => Ok(m),
        _ => Err(PyTypeError::new_err("expected a mapping for state data")),
    }
}

/// Rust-native single-round state commit builder operating directly on `erark_core::GameState`
/// (with zero intermediate Python wrapper allocations) or falling back to Python `GameState`.
pub(crate) struct RustCommitBatch<'py> {
    base_game: Bound<'py, PyAny>,
    base_clock: i64,
    base_rust: Option<CoreGameState>,
    base_chars: Option<Bound<'py, PyAny>>,
    base_data_py: Option<Bound<'py, PyAny>>,
    base_index_py: Option<Bound<'py, PyAny>>,
    base_data_pm: Option<PersistentMap>,
    data_mut: Option<PersistentMapMutation>,
    last_char_native: Option<(Arc<str>, Option<Arc<CoreCharacter>>, PersistentMapMutation)>,
    char_data_muts_native:
        HashMap<Arc<str>, (Option<Arc<CoreCharacter>>, PersistentMapMutation), FxBuildHasher>,
    char_actions_native: HashMap<Arc<str>, CoreAction, FxBuildHasher>,
    last_char: Option<(Arc<str>, Option<Bound<'py, PyAny>>, PersistentMapMutation)>,
    char_data_muts: HashMap<Arc<str>, (Option<Bound<'py, PyAny>>, PersistentMapMutation)>,
    char_actions: HashMap<Arc<str>, Bound<'py, PyAny>>,
    added_chars: HashSet<Arc<str>>,
    removed_chars: HashSet<Arc<str>>,
    dirty: bool,
}

impl<'py> RustCommitBatch<'py> {
    pub(crate) fn new(py: Python<'py>, game: Bound<'py, PyAny>) -> PyResult<Self> {
        Self::new_with_cap(py, game, 0)
    }

    pub(crate) fn new_with_cap(
        py: Python<'py>,
        game: Bound<'py, PyAny>,
        char_cap: usize,
    ) -> PyResult<Self> {
        if let Ok(rs) = game.downcast::<PyRustGameState>() {
            let core_state = rs.get().inner.clone();
            let base_clock = core_state.clock;
            return Ok(Self {
                base_game: game,
                base_clock,
                base_rust: Some(core_state),
                base_chars: None,
                base_data_py: None,
                base_index_py: None,
                base_data_pm: None,
                data_mut: None,
                last_char_native: None,
                char_data_muts_native: HashMap::with_capacity_and_hasher(char_cap, FxBuildHasher),
                char_actions_native: HashMap::with_hasher(FxBuildHasher),
                last_char: None,
                char_data_muts: HashMap::new(),
                char_actions: HashMap::new(),
                added_chars: HashSet::new(),
                removed_chars: HashSet::new(),
                dirty: false,
            });
        }
        let base_clock: i64 = game.getattr(intern!(py, "clock"))?.extract()?;
        let base_chars = game.getattr(intern!(py, "characters"))?;
        let base_data_py = game.getattr(intern!(py, "data"))?;
        let base_index_py = game.getattr(intern!(py, "index"))?;
        let base_data_pm = base_data_py
            .downcast::<PyPersistentMap>()
            .ok()
            .map(|pm| pm.get().inner.clone());
        Ok(Self {
            base_game: game,
            base_clock,
            base_rust: None,
            base_chars: Some(base_chars),
            base_data_py: Some(base_data_py),
            base_index_py: Some(base_index_py),
            base_data_pm,
            data_mut: None,
            last_char_native: None,
            char_data_muts_native: HashMap::with_hasher(FxBuildHasher),
            char_actions_native: HashMap::with_hasher(FxBuildHasher),
            last_char: None,
            char_data_muts: HashMap::new(),
            char_actions: HashMap::new(),
            added_chars: HashSet::new(),
            removed_chars: HashSet::new(),
            dirty: false,
        })
    }

    fn ensure_global_mut(&mut self, py: Python<'py>) -> PyResult<&mut PersistentMapMutation> {
        if self.data_mut.is_none() {
            let base_pm = if let Some(rs) = &self.base_rust {
                rs.data.clone()
            } else {
                match &self.base_data_pm {
                    Some(pm) => pm.clone(),
                    None => extract_pm_from_py(py, self.base_data_py.as_ref().expect("base_data_py"))?,
                }
            };
            self.data_mut = Some(base_pm.mutate());
        }
        Ok(self.data_mut.as_mut().expect("data_mut initialized"))
    }

    fn char_exists(&self, who: &str) -> PyResult<bool> {
        if self.added_chars.contains(who) {
            return Ok(true);
        }
        if self.removed_chars.contains(who) {
            return Ok(false);
        }
        if let Some(rs) = &self.base_rust {
            return Ok(rs.characters.contains_key(who));
        }
        self.base_chars.as_ref().expect("base_chars").contains(who)
    }

    fn base_char_obj(&self, who: &str) -> PyResult<Bound<'py, PyAny>> {
        if self.removed_chars.contains(who) {
            return Err(PyRuntimeError::new_err(format!("{who} is not in the game")));
        }
        match self.base_chars.as_ref().expect("base_chars").get_item(who) {
            Ok(ch) => Ok(ch),
            Err(_) => Err(PyRuntimeError::new_err(format!("{who} is not in the game"))),
        }
    }

    fn ensure_char_mut(
        &mut self,
        py: Python<'py>,
        who: &Arc<str>,
    ) -> PyResult<&mut PersistentMapMutation> {
        if self.base_rust.is_some() {
            if let Some((lw, _, _)) = &self.last_char_native {
                if lw.as_ref() == who.as_ref() {
                    return Ok(&mut self.last_char_native.as_mut().expect("last_char_native").2);
                }
            }
            if !self.removed_chars.is_empty()
                && self.removed_chars.contains(who.as_ref())
                && !self.added_chars.contains(who.as_ref())
            {
                return Err(PyRuntimeError::new_err(format!("{who} is not in the game")));
            }
            if let Some((prev_who, prev_ch, prev_mut)) = self.last_char_native.take() {
                self.char_data_muts_native
                    .insert(prev_who, (prev_ch, prev_mut));
            }
            if !self.char_data_muts_native.is_empty() {
                if let Some((ch_opt, pm_mut)) = self.char_data_muts_native.remove(who) {
                    self.last_char_native = Some((who.clone(), ch_opt, pm_mut));
                    return Ok(&mut self.last_char_native.as_mut().expect("last_char_native").2);
                }
            }
            let ch = self
                .base_rust
                .as_ref()
                .expect("base_rust")
                .characters
                .get(who.as_ref())
                .cloned()
                .ok_or_else(|| PyRuntimeError::new_err(format!("{who} is not in the game")))?;
            let pm_mut = ch.data.mutate();
            self.last_char_native = Some((who.clone(), Some(ch), pm_mut));
            return Ok(&mut self.last_char_native.as_mut().expect("last_char_native").2);
        }
        if let Some((lw, _, _)) = &self.last_char {
            if lw.as_ref() == who.as_ref() {
                return Ok(&mut self.last_char.as_mut().expect("last_char").2);
            }
        }
        if self.removed_chars.contains(who.as_ref()) && !self.added_chars.contains(who.as_ref()) {
            return Err(PyRuntimeError::new_err(format!("{who} is not in the game")));
        }
        if let Some((prev_who, prev_ch, prev_mut)) = self.last_char.take() {
            self.char_data_muts.insert(prev_who, (prev_ch, prev_mut));
        }
        if let Some((ch_opt, pm_mut)) = self.char_data_muts.remove(who) {
            self.last_char = Some((who.clone(), ch_opt, pm_mut));
            return Ok(&mut self.last_char.as_mut().expect("last_char").2);
        }
        let ch = self.base_char_obj(who.as_ref())?;
        let data_obj = ch.getattr(intern!(py, "data"))?;
        let pm = extract_pm_from_py(py, &data_obj)?;
        self.last_char = Some((who.clone(), Some(ch), pm.mutate()));
        Ok(&mut self.last_char.as_mut().expect("last_char").2)
    }

    pub(crate) fn get_value(
        &mut self,
        py: Python<'py>,
        who: Option<&Arc<str>>,
        key: &str,
    ) -> PyResult<Option<Value>> {
        match who {
            None => {
                if let Some(ref dm) = self.data_mut {
                    return Ok(dm.get(key).cloned());
                }
                if let Some(ref rs) = self.base_rust {
                    return Ok(rs.data.get(key).cloned());
                }
                if let Some(ref pm) = self.base_data_pm {
                    return Ok(pm.get(key).cloned());
                }
                let dm = self.ensure_global_mut(py)?;
                Ok(dm.get(key).cloned())
            }
            Some(w) => {
                if self.base_rust.is_some() {
                    if let Some((lw, _, pm_mut)) = &self.last_char_native {
                        if lw.as_ref() == w.as_ref() {
                            return Ok(pm_mut.get(key).cloned());
                        }
                    }
                    if !self.removed_chars.is_empty()
                        && self.removed_chars.contains(w.as_ref())
                        && !self.added_chars.contains(w.as_ref())
                    {
                        return Err(PyRuntimeError::new_err(format!("{w} is not in the game")));
                    }
                    if let Some((_, pm_mut)) = self.char_data_muts_native.get(w) {
                        return Ok(pm_mut.get(key).cloned());
                    }
                    let ch = self
                        .base_rust
                        .as_ref()
                        .expect("base_rust")
                        .characters
                        .get(w.as_ref())
                        .ok_or_else(|| {
                            PyRuntimeError::new_err(format!("{w} is not in the game"))
                        })?;
                    return Ok(ch.data.get(key).cloned());
                }
                let map_mut = self.ensure_char_mut(py, w)?;
                Ok(map_mut.get(key).cloned())
            }
        }
    }

    pub(crate) fn set_value(
        &mut self,
        py: Python<'py>,
        who: Option<&Arc<str>>,
        key: &Arc<str>,
        value: Value,
    ) -> PyResult<()> {
        let map_mut = match who {
            None => self.ensure_global_mut(py)?,
            Some(w) => self.ensure_char_mut(py, w)?,
        };
        map_mut.set(key.clone(), value);
        self.dirty = true;
        Ok(())
    }

    pub(crate) fn apply_native_state_change(
        &mut self,
        py: Python<'py>,
        bindings: &KernelBindings,
        who: Option<&Arc<str>>,
        key: &Arc<str>,
        old: &Value,
        new: &Value,
    ) -> PyResult<()> {
        let map_mut = match who {
            None => self.ensure_global_mut(py)?,
            Some(w) => self.ensure_char_mut(py, w)?,
        };
        if !map_mut.compare_and_set(key, old, new.clone()) {
            let current = map_mut.get(key.as_ref()).cloned().unwrap_or(Value::Null);
            let cur_py = value_to_py(py, &current)?;
            let old_py = value_to_py(py, old)?;
            let new_py = value_to_py(py, new)?;
            let sc =
                bindings.new_state_change(py, who.map(Arc::as_ref), key.as_ref(), old_py, new_py)?;
            return Err(PyRuntimeError::new_err(format!(
                "{} does not follow {}",
                sc.str()?,
                cur_py.bind(py).repr()?
            )));
        }
        self.dirty = true;
        Ok(())
    }

    pub(crate) fn apply_py_state_change(
        &mut self,
        py: Python<'py>,
        bindings: &KernelBindings,
        e: &Bound<'py, PyAny>,
        owners: &Bound<'py, PyAny>,
    ) -> PyResult<(Option<Arc<str>>, Arc<str>)> {
        let key_obj = e.getattr(intern!(py, "key"))?;
        if owners.contains(&key_obj)? {
            return Err(PyRuntimeError::new_err(format!(
                "{} changes only by its owner's rule",
                key_obj.str()?
            )));
        }
        let who_obj = e.getattr(intern!(py, "who"))?;
        let who_arc: Option<Arc<str>> = if who_obj.is_none() {
            None
        } else {
            Some(extract_str_key(py, &who_obj)?)
        };
        let key_arc = extract_str_key(py, &key_obj)?;
        let old_obj = e.getattr(intern!(py, "old"))?;
        let new_obj = e.getattr(intern!(py, "new"))?;
        let new_val = py_to_value(py, &new_obj)?;
        let map_mut = match who_arc.as_ref() {
            None => self.ensure_global_mut(py)?,
            Some(w) => self.ensure_char_mut(py, w)?,
        };
        let cur_ref = map_mut.get(key_arc.as_ref());
        let old_is_scalar_or_pm = old_obj.is_none()
            || old_obj.is_instance_of::<PyBool>()
            || old_obj.is_exact_instance_of::<PyInt>()
            || old_obj.is_exact_instance_of::<PyFloat>()
            || old_obj.is_exact_instance_of::<PyString>()
            || old_obj.is_instance_of::<PyPersistentMap>();
        let matches = if old_is_scalar_or_pm {
            match py_to_value(py, &old_obj) {
                Ok(old_val) => match cur_ref {
                    Some(cur) => cur.py_eq(&old_val),
                    None => matches!(old_val, Value::Null),
                },
                Err(_) => false,
            }
        } else {
            let current = cur_ref.cloned().unwrap_or(Value::Null);
            let cur_py = value_to_py(py, &current)?;
            let mut eq = cur_py.bind(py).eq(&old_obj)?;
            if !eq
                && old_obj.is_instance(bindings.mapping_abc(py))?
                && !bindings.is_persistent_map(py, &old_obj)?
            {
                let frozen_old = bindings.frozen(py, &old_obj)?;
                eq = cur_py.bind(py).eq(&frozen_old)?;
            }
            eq
        };
        if !matches {
            let current = cur_ref.cloned().unwrap_or(Value::Null);
            let cur_py = value_to_py(py, &current)?;
            return Err(PyRuntimeError::new_err(format!(
                "{} does not follow {}",
                e.str()?,
                cur_py.bind(py).repr()?
            )));
        }
        map_mut.set(key_arc.clone(), new_val);
        self.dirty = true;
        Ok((who_arc, key_arc))
    }

    pub(crate) fn apply_interrupt(
        &mut self,
        py: Python<'py>,
        bindings: &KernelBindings,
        who: &Arc<str>,
    ) -> PyResult<bool> {
        if let Some(rs) = &self.base_rust {
            if self.removed_chars.contains(who.as_ref()) && !self.added_chars.contains(who.as_ref())
            {
                return Err(PyRuntimeError::new_err(format!("{who} is not in the game")));
            }
            let act = if let Some(a) = self.char_actions_native.get(who) {
                a.clone()
            } else {
                rs.characters
                    .get(who.as_ref())
                    .ok_or_else(|| PyRuntimeError::new_err(format!("{who} is not in the game")))?
                    .action
                    .clone()
            };
            if act.status != CoreActionStatus::InProgress {
                return Ok(false);
            }
            let end = act.start + act.duration;
            if self.base_clock < act.start || self.base_clock >= end {
                return Ok(false);
            }
            let mut interrupted = act;
            interrupted.status = CoreActionStatus::Interrupted;
            interrupted.interrupted_at = Some(self.base_clock);
            self.char_actions_native.insert(who.clone(), interrupted);
            self.dirty = true;
            return Ok(true);
        }
        let act = if let Some(a) = self.char_actions.get(who) {
            a.clone()
        } else {
            let ch = self.base_char_obj(who.as_ref())?;
            ch.getattr(intern!(py, "action"))?
        };
        if !act
            .getattr(intern!(py, "status"))?
            .is(bindings.status_in_progress(py))
        {
            return Ok(false);
        }
        let start: i64 = act.getattr(intern!(py, "start"))?.extract()?;
        let duration: i64 = act.getattr(intern!(py, "duration"))?.extract()?;
        let end = start + duration;
        if self.base_clock < start || self.base_clock >= end {
            return Ok(false);
        }
        let interrupted = bindings.new_action(
            py,
            act.getattr(intern!(py, "who"))?,
            act.getattr(intern!(py, "action_id"))?,
            act.getattr(intern!(py, "action_data"))?,
            start,
            duration,
            bindings.status_interrupted(py).clone(),
            self.base_clock.into_pyobject(py)?.into_any(),
            act.getattr(intern!(py, "end_settled"))?.extract::<bool>()?,
        )?;
        self.char_actions.insert(who.clone(), interrupted);
        self.dirty = true;
        Ok(true)
    }

    pub(crate) fn apply_add_character(
        &mut self,
        py: Python<'py>,
        bindings: &KernelBindings,
        who: &Arc<str>,
        data_pm: PersistentMap,
    ) -> PyResult<()> {
        if self.char_exists(who.as_ref())? {
            return Err(PyRuntimeError::new_err(format!(
                "{who} is already in the game"
            )));
        }
        if self.base_rust.is_some() {
            let act = CoreAction {
                who: who.clone(),
                action_id: Arc::from(bindings.idle_name()),
                action_data: Value::Null,
                start: self.base_clock,
                duration: 0,
                status: CoreActionStatus::Finished,
                interrupted_at: None,
                end_settled: true,
            };
            self.removed_chars.remove(who);
            self.added_chars.insert(who.clone());
            self.char_actions_native.insert(who.clone(), act);
            self.char_data_muts_native
                .insert(who.clone(), (None, data_pm.mutate()));
            self.dirty = true;
            return Ok(());
        }
        let act = bindings.new_action(
            py,
            who.as_ref().into_pyobject(py)?.into_any(),
            bindings.idle_name().into_pyobject(py)?.into_any(),
            py.None().into_bound(py),
            self.base_clock,
            0,
            bindings.status_finished(py).clone(),
            py.None().into_bound(py),
            true,
        )?;
        self.removed_chars.remove(who);
        self.added_chars.insert(who.clone());
        self.char_actions.insert(who.clone(), act);
        self.char_data_muts.insert(who.clone(), (None, data_pm.mutate()));
        self.dirty = true;
        Ok(())
    }

    pub(crate) fn apply_remove_character(&mut self, who: &Arc<str>) -> PyResult<()> {
        if !self.char_exists(who.as_ref())? {
            return Err(PyRuntimeError::new_err(format!("{who} is not in the game")));
        }
        self.added_chars.remove(who);
        if let Some(rs) = &self.base_rust {
            if let Some((lw, _, _)) = &self.last_char_native {
                if lw.as_ref() == who.as_ref() {
                    self.last_char_native = None;
                }
            }
            self.char_data_muts_native.remove(who);
            self.char_actions_native.remove(who);
            if rs.characters.contains_key(who.as_ref()) {
                self.removed_chars.insert(who.clone());
            }
            self.dirty = true;
            return Ok(());
        }
        if let Some((lw, _, _)) = &self.last_char {
            if lw.as_ref() == who.as_ref() {
                self.last_char = None;
            }
        }
        self.char_data_muts.remove(who);
        self.char_actions.remove(who);
        if self.base_chars.as_ref().expect("base_chars").contains(who.as_ref())? {
            self.removed_chars.insert(who.clone());
        }
        self.dirty = true;
        Ok(())
    }

    pub(crate) fn finish(
        mut self,
        py: Python<'py>,
        bindings: &KernelBindings,
        slots: &[Slot],
        roster_touched: &BTreeSet<Arc<str>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        if !self.dirty {
            return Ok(self.base_game);
        }
        if let Some(rs) = self.base_rust.take() {
            let single_char_data_only = self.added_chars.is_empty()
                && self.removed_chars.is_empty()
                && self.char_actions_native.is_empty()
                && self.char_data_muts_native.is_empty()
                && self.last_char_native.is_some();

            let (new_chars, data_only) = if single_char_data_only {
                let (who, orig_ch_opt, pm_mut) =
                    self.last_char_native.take().expect("last_char_native");
                let orig_ch = orig_ch_opt.expect("existing char");
                let new_ch = Arc::new(CoreCharacter::new(orig_ch.action.clone(), pm_mut.finish()));
                (rs.characters.insert(who, new_ch), true)
            } else {
                if let Some((lw, ch_opt, pm_mut)) = self.last_char_native.take() {
                    self.char_data_muts_native.insert(lw, (ch_opt, pm_mut));
                }
                let data_only = self.added_chars.is_empty()
                    && self.removed_chars.is_empty()
                    && self.char_actions_native.is_empty()
                    && !self.char_data_muts_native.is_empty();
                let chars_changed = !self.removed_chars.is_empty()
                    || !self.added_chars.is_empty()
                    || !self.char_data_muts_native.is_empty()
                    || !self.char_actions_native.is_empty();
                let new_chars = if chars_changed {
                    let mut cm = rs.characters.mutate();
                    if data_only {
                        for (who, (orig_ch_opt, pm_mut)) in self.char_data_muts_native.drain() {
                            let orig_ch = orig_ch_opt.expect("existing char");
                            cm.set(
                                who,
                                Arc::new(CoreCharacter::new(
                                    orig_ch.action.clone(),
                                    pm_mut.finish(),
                                )),
                            );
                        }
                    } else {
                        for who in &self.removed_chars {
                            cm.remove(who.as_ref());
                        }
                        let mut touched_keys: Vec<Arc<str>> = Vec::with_capacity(
                            self.char_data_muts_native.len() + self.char_actions_native.len(),
                        );
                        for who in self.char_data_muts_native.keys() {
                            touched_keys.push(who.clone());
                        }
                        for who in self.char_actions_native.keys() {
                            if !self.char_data_muts_native.contains_key(who) {
                                touched_keys.push(who.clone());
                            }
                        }
                        for who in touched_keys {
                            let act_override = self.char_actions_native.remove(&who);
                            let data_entry = self.char_data_muts_native.remove(&who);
                            let new_ch = match (act_override, data_entry) {
                                (Some(act), Some((_, pm_mut))) => {
                                    Arc::new(CoreCharacter::new(act, pm_mut.finish()))
                                }
                                (None, Some((Some(orig_ch), pm_mut))) => Arc::new(
                                    CoreCharacter::new(orig_ch.action.clone(), pm_mut.finish()),
                                ),
                                (Some(act), None) => {
                                    let orig_ch = rs
                                        .characters
                                        .get(who.as_ref())
                                        .expect("existing char");
                                    Arc::new(CoreCharacter::new(act, orig_ch.data.clone()))
                                }
                                (None, Some((None, _))) | (None, None) => {
                                    unreachable!("added characters always have an action override")
                                }
                            };
                            cm.set(who, new_ch);
                        }
                    }
                    cm.finish()
                } else {
                    rs.characters.clone()
                };
                (new_chars, data_only)
            };

            if data_only && bindings.has_data_only_frames(py)? {
                let old_c = wrap_characters(py, rs.characters.clone())?.into_bound(py);
                let new_c = wrap_characters(py, new_chars.clone())?.into_bound(py);
                bindings.record_data_only_chars(py, &old_c, &new_c)?;
            }

            let new_data = match self.data_mut {
                Some(dm) => dm.finish(),
                None => rs.data.clone(),
            };
            let next_state = CoreGameState::new(rs.clock, new_chars, new_data, rs.index.clone());
            let new_game = Py::new(py, PyRustGameState::from_inner(next_state))?
                .into_bound(py)
                .into_any();

            if roster_touched.is_empty() && !slots.is_empty() && bindings.has_rule_frames(py)? {
                let py_slots = PyList::empty(py);
                for slot in slots {
                    py_slots.append(slot_to_py(py, slot)?)?;
                }
                bindings.record_writes(py, &self.base_game, &new_game, &py_slots)?;
            }
            return Ok(new_game);
        }

        let base_chars = self.base_chars.expect("base_chars");
        let base_data_py = self.base_data_py.expect("base_data_py");
        let base_index_py = self.base_index_py.expect("base_index_py");
        let single_char_data_only = self.added_chars.is_empty()
            && self.removed_chars.is_empty()
            && self.char_actions.is_empty()
            && self.char_data_muts.is_empty()
            && self.last_char.is_some();

        if single_char_data_only {
            let (who, orig_ch_opt, pm_mut) = self.last_char.take().expect("last_char");
            let orig_ch = orig_ch_opt.expect("existing char");
            let act = orig_ch.getattr(intern!(py, "action"))?;
            let py_pm = wrap_persistent_map(py, pm_mut.finish())?.into_bound(py);
            let new_ch = bindings.new_character(py, act, py_pm)?;
            let new_chars = base_chars.call_method1(intern!(py, "set"), (who.as_ref(), new_ch))?;
            if bindings.has_data_only_frames(py)? {
                bindings.record_data_only_chars(py, &base_chars, &new_chars)?;
            }
            let new_data = match self.data_mut {
                Some(dm) => wrap_persistent_map(py, dm.finish())?.into_bound(py),
                None => base_data_py,
            };
            let new_game = bindings.new_game_state(
                py,
                self.base_clock.into_pyobject(py)?.into_any(),
                new_chars,
                new_data,
                base_index_py.unbind(),
            )?;
            if roster_touched.is_empty() && !slots.is_empty() && bindings.has_rule_frames(py)? {
                let py_slots = PyList::empty(py);
                for slot in slots {
                    py_slots.append(slot_to_py(py, slot)?)?;
                }
                bindings.record_writes(py, &self.base_game, &new_game, &py_slots)?;
            }
            return Ok(new_game);
        }

        if let Some((lw, ch_opt, pm_mut)) = self.last_char.take() {
            self.char_data_muts.insert(lw, (ch_opt, pm_mut));
        }

        let data_only = self.added_chars.is_empty()
            && self.removed_chars.is_empty()
            && self.char_actions.is_empty()
            && !self.char_data_muts.is_empty();

        let chars_changed = !self.removed_chars.is_empty()
            || !self.added_chars.is_empty()
            || !self.char_data_muts.is_empty()
            || !self.char_actions.is_empty();

        let new_chars = if chars_changed {
            let chars_mut = base_chars.call_method0(intern!(py, "mutate"))?;
            if data_only {
                for (who, (orig_ch_opt, pm_mut)) in self.char_data_muts.drain() {
                    let orig_ch = orig_ch_opt.expect("existing char");
                    let act_obj = orig_ch.getattr(intern!(py, "action"))?;
                    let py_pm = wrap_persistent_map(py, pm_mut.finish())?.into_bound(py);
                    let new_ch = bindings.new_character(py, act_obj, py_pm)?;
                    chars_mut.set_item(who.as_ref(), new_ch)?;
                }
            } else {
                for who in &self.removed_chars {
                    chars_mut.del_item(who.as_ref())?;
                }
                let mut touched_keys: Vec<Arc<str>> =
                    Vec::with_capacity(self.char_data_muts.len() + self.char_actions.len());
                for who in self.char_data_muts.keys() {
                    touched_keys.push(who.clone());
                }
                for who in self.char_actions.keys() {
                    if !self.char_data_muts.contains_key(who) {
                        touched_keys.push(who.clone());
                    }
                }
                for who in touched_keys {
                    let act_override = self.char_actions.remove(&who);
                    let data_entry = self.char_data_muts.remove(&who);
                    let (act_obj, data_obj) = match (act_override, data_entry) {
                        (Some(act), Some((_, pm_mut))) => {
                            let py_pm = wrap_persistent_map(py, pm_mut.finish())?;
                            (act, py_pm.into_bound(py))
                        }
                        (None, Some((Some(orig_ch), pm_mut))) => {
                            let act = orig_ch.getattr(intern!(py, "action"))?;
                            let py_pm = wrap_persistent_map(py, pm_mut.finish())?;
                            (act, py_pm.into_bound(py))
                        }
                        (Some(act), None) => {
                            let orig_ch = base_chars.get_item(who.as_ref())?;
                            let data = orig_ch.getattr(intern!(py, "data"))?;
                            (act, data)
                        }
                        (None, Some((None, _))) | (None, None) => {
                            unreachable!("added characters always have an action override")
                        }
                    };
                    let new_ch = bindings.new_character(py, act_obj, data_obj)?;
                    chars_mut.set_item(who.as_ref(), new_ch)?;
                }
            }
            chars_mut.call_method0(intern!(py, "finish"))?
        } else {
            base_chars.clone()
        };

        if data_only && bindings.has_data_only_frames(py)? {
            bindings.record_data_only_chars(py, &base_chars, &new_chars)?;
        }

        let new_data = match self.data_mut {
            Some(dm) => wrap_persistent_map(py, dm.finish())?.into_bound(py),
            None => base_data_py,
        };

        let new_game = bindings.new_game_state(
            py,
            self.base_clock.into_pyobject(py)?.into_any(),
            new_chars,
            new_data,
            base_index_py.unbind(),
        )?;

        if roster_touched.is_empty() && !slots.is_empty() && bindings.has_rule_frames(py)? {
            let py_slots = PyList::empty(py);
            for slot in slots {
                py_slots.append(slot_to_py(py, slot)?)?;
            }
            bindings.record_writes(py, &self.base_game, &new_game, &py_slots)?;
        }

        Ok(new_game)
    }
}

pub(crate) fn extract_data_pm(py: Python<'_>, data_obj: &Bound<'_, PyAny>) -> PyResult<PersistentMap> {
    if let Ok(pm) = data_obj.downcast::<PyPersistentMap>() {
        return Ok(pm.get().inner.clone());
    }
    if let Ok(dict) = data_obj.downcast::<PyDict>() {
        if dict.is_empty() {
            return Ok(PersistentMap::empty());
        }
    }
    match py_to_value(py, data_obj)? {
        Value::Map(m) => Ok(m),
        _ => Err(PyTypeError::new_err("AddCharacter.data must be a mapping")),
    }
}

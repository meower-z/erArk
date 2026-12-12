use std::collections::BTreeSet;
use std::sync::{Arc, OnceLock};

use erark_core::{
    Action, ActionStatus, Character, Characters, CharactersMutation, CommitRouter, GameState,
    MapUpdateOp, PersistentMap, Slot, StateBatch, StateError, Value, WatchSpec,
};
use pyo3::basic::CompareOp;
use pyo3::exceptions::{PyKeyError, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::GILOnceCell;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PySet, PyString, PyTuple, PyType};

use crate::{
    PyPersistentMap, extract_str_key, immutables_map_type, key_err, lookup_str_key,
    missing_sentinel, parse_map_updates, py_to_value, set_abc_type, shuffle_hash_bits, value_to_py,
    wrap_characters, wrap_persistent_map,
};

struct ActionStatusRefs {
    cls: Py<PyType>,
    in_progress: Py<PyAny>,
    finished: Py<PyAny>,
    interrupted: Py<PyAny>,
}

static ACTION_STATUS_REFS: GILOnceCell<ActionStatusRefs> = GILOnceCell::new();

fn build_action_status_refs(cls: &Bound<'_, PyType>) -> PyResult<ActionStatusRefs> {
    Ok(ActionStatusRefs {
        in_progress: cls.getattr("IN_PROGRESS")?.unbind(),
        finished: cls.getattr("FINISHED")?.unbind(),
        interrupted: cls.getattr("INTERRUPTED")?.unbind(),
        cls: cls.clone().unbind(),
    })
}

#[pyfunction]
pub(crate) fn register_action_status_type(
    py: Python<'_>,
    cls: &Bound<'_, PyType>,
) -> PyResult<()> {
    ACTION_STATUS_REFS.get_or_try_init(py, || build_action_status_refs(cls))?;
    Ok(())
}

fn action_status_refs(py: Python<'_>) -> PyResult<&'static ActionStatusRefs> {
    ACTION_STATUS_REFS.get_or_try_init(py, || {
        let state_mod = py.import("Script.Kernel.state")?;
        let cls = state_mod
            .getattr("ActionStatus")?
            .downcast_into::<PyType>()?;
        build_action_status_refs(&cls)
    })
}

pub(crate) fn action_status_to_py(py: Python<'_>, status: ActionStatus) -> PyResult<PyObject> {
    let refs = action_status_refs(py)?;
    Ok(match status {
        ActionStatus::InProgress => refs.in_progress.clone_ref(py),
        ActionStatus::Finished => refs.finished.clone_ref(py),
        ActionStatus::Interrupted => refs.interrupted.clone_ref(py),
    })
}

pub(crate) fn extract_action_status(
    py: Python<'_>,
    obj: &Bound<'_, PyAny>,
) -> PyResult<ActionStatus> {
    let refs = action_status_refs(py)?;
    if obj.is(refs.in_progress.bind(py)) {
        return Ok(ActionStatus::InProgress);
    }
    if obj.is(refs.finished.bind(py)) {
        return Ok(ActionStatus::Finished);
    }
    if obj.is(refs.interrupted.bind(py)) {
        return Ok(ActionStatus::Interrupted);
    }
    if obj.is_exact_instance(refs.cls.bind(py)) {
        let raw: String = obj.getattr("value")?.extract()?;
        return ActionStatus::parse(&raw).map_err(state_err_to_py);
    }
    Err(PyTypeError::new_err("status must be an ActionStatus"))
}

fn extract_exact_bool(obj: &Bound<'_, PyAny>, field: &str) -> PyResult<bool> {
    if !obj.is_exact_instance_of::<PyBool>() {
        return Err(PyTypeError::new_err(format!("{field} must be a bool")));
    }
    obj.extract::<bool>()
}

fn build_dataclass_fields(
    py: Python<'_>,
    specs: &[(&str, bool)],
) -> PyResult<PyObject> {
    let dc = py.import("dataclasses")?;
    let types_mod = py.import("types")?;
    let field_cls = dc.getattr("Field")?;
    let missing = dc.getattr("MISSING")?;
    let field_tag = dc.getattr("_FIELD")?;
    let empty_meta = types_mod
        .getattr("MappingProxyType")?
        .call1((PyDict::new(py),))?;
    let out = PyDict::new(py);
    for &(name, compare) in specs {
        let f = field_cls.call1((
            &missing,
            &missing,
            true,
            true,
            py.None(),
            compare,
            &empty_meta,
            false,
        ))?;
        f.setattr("name", name)?;
        f.setattr("_field_type", &field_tag)?;
        out.set_item(name, f)?;
    }
    Ok(out.into_any().unbind())
}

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

pub(crate) fn slot_to_py(py: Python<'_>, slot: &Slot) -> PyResult<PyObject> {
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
        Slot::CharField(w, k, f) => PyTuple::new(py, ["cf", w.as_ref(), k.as_ref(), f.as_ref()])?,
        Slot::GlobalField(k, f) => PyTuple::new(py, ["gf", k.as_ref(), f.as_ref()])?,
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

pub(crate) fn extract_exact_i64(obj: &Bound<'_, PyAny>, field: &str) -> PyResult<i64> {
    if !obj.is_exact_instance_of::<PyInt>() {
        return Err(PyTypeError::new_err(format!("{field} must be exact int")));
    }
    obj.extract::<i64>()
        .map_err(|_| PyTypeError::new_err(format!("{field} must be exact int")))
}

fn extract_characters_from_py(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Characters> {
    if let Ok(chars) = obj.downcast::<PyCharacters>() {
        return Ok(chars.get().inner.clone());
    }
    let mut entries: Vec<(Arc<str>, Arc<Character>)> = Vec::new();
    if let Ok(dict) = obj.downcast::<PyDict>() {
        entries.reserve(dict.len());
        for (k, v) in dict.iter() {
            let who = extract_str_key(py, &k)?;
            let ch = v
                .downcast::<PyRustCharacter>()
                .map_err(|_| PyTypeError::new_err("characters values must be Character"))?;
            entries.push((who, ch.get().inner.clone()));
        }
    } else {
        let items = obj.call_method0("items")?;
        for pair in items.try_iter()? {
            let pair = pair?;
            let (k, v): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
            let who = extract_str_key(py, &k)?;
            let ch = v
                .downcast::<PyRustCharacter>()
                .map_err(|_| PyTypeError::new_err("characters values must be Character"))?;
            entries.push((who, ch.get().inner.clone()));
        }
    }
    Ok(Characters::from_entries(entries))
}

fn compute_characters_hash(py: Python<'_>, chars: &Characters) -> PyResult<isize> {
    let mut h: usize = 1927868237usize.wrapping_mul(chars.len().wrapping_mul(2).wrapping_add(1));
    for (k, ch) in chars.iter() {
        let hk = PyString::new(py, k.as_ref()).hash()? as usize;
        let py_ch = Py::new(py, PyRustCharacter::from_arc(ch.clone()))?;
        let hv = py_ch.bind(py).hash()? as usize;
        h ^= shuffle_hash_bits(hk);
        h ^= shuffle_hash_bits(hv);
    }
    h ^= (h >> 11) ^ (h >> 25);
    h = h.wrapping_mul(69069usize).wrapping_add(907133923usize);
    let mut signed = h as isize;
    if signed == -1 {
        signed = 590923713;
    }
    Ok(signed)
}

enum CharsIterKind {
    Keys(std::vec::IntoIter<Arc<str>>),
    Values(std::vec::IntoIter<Arc<Character>>),
    Items(std::vec::IntoIter<(Arc<str>, Arc<Character>)>),
}

#[pyclass(module = "Script.Kernel._erark_rust", name = "_PersistentCharactersIter")]
pub struct PyCharactersIter(CharsIterKind);

impl PyCharactersIter {
    fn keys(chars: &Characters) -> Self {
        let mut keys: Vec<&Arc<str>> = chars.keys().collect();
        keys.sort_unstable_by(|a, b| a.as_ref().cmp(b.as_ref()));
        Self(CharsIterKind::Keys(
            keys.into_iter().cloned().collect::<Vec<_>>().into_iter(),
        ))
    }

    fn values(chars: &Characters) -> Self {
        let vals: Vec<Arc<Character>> = chars
            .sorted_entries()
            .into_iter()
            .map(|(_, c)| c.clone())
            .collect();
        Self(CharsIterKind::Values(vals.into_iter()))
    }

    fn items(chars: &Characters) -> Self {
        let pairs: Vec<(Arc<str>, Arc<Character>)> = chars
            .sorted_entries()
            .into_iter()
            .map(|(k, c)| (k.clone(), c.clone()))
            .collect();
        Self(CharsIterKind::Items(pairs.into_iter()))
    }
}

#[pymethods]
impl PyCharactersIter {
    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__(&mut self, py: Python<'_>) -> PyResult<Option<PyObject>> {
        match &mut self.0 {
            CharsIterKind::Keys(it) => {
                Ok(it.next().map(|k| PyString::new(py, k.as_ref()).into_any().unbind()))
            }
            CharsIterKind::Values(it) => it
                .next()
                .map(|c| Ok(Py::new(py, PyRustCharacter::from_arc(c))?.into_any()))
                .transpose(),
            CharsIterKind::Items(it) => it
                .next()
                .map(|(k, c)| {
                    Ok(PyTuple::new(
                        py,
                        [
                            PyString::new(py, k.as_ref()).into_any().unbind(),
                            Py::new(py, PyRustCharacter::from_arc(c))?.into_any(),
                        ],
                    )?
                    .into_any()
                    .unbind())
                })
                .transpose(),
        }
    }
}

fn chars_view_to_set<'py>(
    py: Python<'py>,
    chars: &Characters,
    with_values: bool,
) -> PyResult<Bound<'py, PySet>> {
    let s = PySet::empty(py)?;
    for (k, c) in chars.iter() {
        let py_k = PyString::new(py, k.as_ref()).into_any();
        if with_values {
            let py_c = Py::new(py, PyRustCharacter::from_arc(c.clone()))?.into_any();
            s.add(PyTuple::new(py, [py_k.unbind(), py_c])?)?;
        } else {
            s.add(py_k)?;
        }
    }
    Ok(s)
}

fn chars_view_contains(
    py: Python<'_>,
    chars: &Characters,
    with_values: bool,
    item: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    if !with_values {
        return Ok(lookup_str_key(item)?.is_some_and(|k| chars.contains_key(k)));
    }
    let Ok(pair) = item.downcast::<PyTuple>() else {
        return Ok(false);
    };
    if pair.len() != 2 {
        return Ok(false);
    }
    let key_obj = pair.get_item(0)?;
    let Some(k) = lookup_str_key(&key_obj)? else {
        return Ok(false);
    };
    match chars.get(k) {
        Some(c) => Py::new(py, PyRustCharacter::from_arc(c.clone()))?
            .bind(py)
            .eq(pair.get_item(1)?),
        None => Ok(false),
    }
}

fn chars_set_view_cmp(
    py: Python<'_>,
    chars: &Characters,
    with_values: bool,
    other: &Bound<'_, PyAny>,
    op: CompareOp,
) -> PyResult<PyObject> {
    if !other.is_instance(set_abc_type(py)?)? {
        return Ok(py.NotImplemented());
    }
    let lhs = chars_view_to_set(py, chars, with_values)?;
    let res = match op {
        CompareOp::Eq => lhs.eq(other)?,
        CompareOp::Ne => lhs.ne(other)?,
        CompareOp::Le => lhs.le(other)?,
        CompareOp::Lt => lhs.lt(other)?,
        CompareOp::Ge => lhs.ge(other)?,
        CompareOp::Gt => lhs.gt(other)?,
    };
    Ok(PyBool::new(py, res).to_owned().into_any().unbind())
}

fn chars_set_view_op(
    py: Python<'_>,
    chars: &Characters,
    with_values: bool,
    other: &Bound<'_, PyAny>,
    method: &str,
) -> PyResult<PyObject> {
    let iter = match other.try_iter() {
        Ok(it) => it,
        Err(err) if err.is_instance_of::<PyTypeError>(py) => return Ok(py.NotImplemented()),
        Err(err) => return Err(err),
    };
    let lhs = chars_view_to_set(py, chars, with_values)?;
    if method == "rdifference" {
        return Ok(py
            .get_type::<PySet>()
            .call1((&iter,))?
            .call_method1("difference", (&lhs,))?
            .unbind());
    }
    Ok(lhs.call_method1(method, (&iter,))?.unbind())
}

macro_rules! define_chars_set_view {
    ($cls:ident, $pyname:literal, $iter_fn:ident, $with_values:expr) => {
        #[pyclass(module = "Script.Kernel._erark_rust", frozen, name = $pyname)]
        pub struct $cls(Characters);
        #[pymethods]
        impl $cls {
            fn __len__(&self) -> usize {
                self.0.len()
            }
            fn __bool__(&self) -> bool {
                !self.0.is_empty()
            }
            fn __iter__(&self) -> PyCharactersIter {
                PyCharactersIter::$iter_fn(&self.0)
            }
            fn __contains__(&self, py: Python<'_>, item: &Bound<'_, PyAny>) -> PyResult<bool> {
                chars_view_contains(py, &self.0, $with_values, item)
            }
            fn isdisjoint(&self, py: Python<'_>, other: &Bound<'_, PyAny>) -> PyResult<bool> {
                for item in other.try_iter()? {
                    if chars_view_contains(py, &self.0, $with_values, &item?)? {
                        return Ok(false);
                    }
                }
                Ok(true)
            }
            fn __richcmp__(
                &self,
                py: Python<'_>,
                other: &Bound<'_, PyAny>,
                op: CompareOp,
            ) -> PyResult<PyObject> {
                if let Ok(rhs) = other.downcast::<Self>() {
                    return chars_set_view_cmp(
                        py,
                        &self.0,
                        $with_values,
                        chars_view_to_set(py, &rhs.get().0, $with_values)?.as_any(),
                        op,
                    );
                }
                chars_set_view_cmp(py, &self.0, $with_values, other, op)
            }
            fn __and__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> {
                chars_set_view_op(py, &self.0, $with_values, o, "intersection")
            }
            fn __rand__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> {
                chars_set_view_op(py, &self.0, $with_values, o, "intersection")
            }
            fn __or__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> {
                chars_set_view_op(py, &self.0, $with_values, o, "union")
            }
            fn __ror__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> {
                chars_set_view_op(py, &self.0, $with_values, o, "union")
            }
            fn __sub__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> {
                chars_set_view_op(py, &self.0, $with_values, o, "difference")
            }
            fn __rsub__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> {
                chars_set_view_op(py, &self.0, $with_values, o, "rdifference")
            }
            fn __xor__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> {
                chars_set_view_op(py, &self.0, $with_values, o, "symmetric_difference")
            }
            fn __rxor__(&self, py: Python<'_>, o: &Bound<'_, PyAny>) -> PyResult<PyObject> {
                chars_set_view_op(py, &self.0, $with_values, o, "symmetric_difference")
            }
        }
    };
}

define_chars_set_view!(
    PyCharactersKeysView,
    "_PersistentCharactersKeysView",
    keys,
    false
);
define_chars_set_view!(
    PyCharactersItemsView,
    "_PersistentCharactersItemsView",
    items,
    true
);

#[pyclass(
    module = "Script.Kernel._erark_rust",
    frozen,
    name = "_PersistentCharactersValuesView"
)]
pub struct PyCharactersValuesView(Characters);

#[pymethods]
impl PyCharactersValuesView {
    fn __len__(&self) -> usize {
        self.0.len()
    }
    fn __bool__(&self) -> bool {
        !self.0.is_empty()
    }
    fn __iter__(&self) -> PyCharactersIter {
        PyCharactersIter::values(&self.0)
    }
    fn __contains__(&self, py: Python<'_>, value: &Bound<'_, PyAny>) -> PyResult<bool> {
        for (_, c) in self.0.iter() {
            if Py::new(py, PyRustCharacter::from_arc(c.clone()))?
                .bind(py)
                .eq(value)?
            {
                return Ok(true);
            }
        }
        Ok(false)
    }
}

#[pyclass(
    module = "Script.Kernel._erark_rust",
    frozen,
    weakref,
    name = "PersistentCharacters"
)]
pub struct PyCharacters {
    pub(crate) inner: Characters,
    cached_hash: OnceLock<isize>,
}

impl PyCharacters {
    pub(crate) fn from_inner(inner: Characters) -> Self {
        Self {
            inner,
            cached_hash: OnceLock::new(),
        }
    }
}

#[pymethods]
impl PyCharacters {
    #[new]
    #[pyo3(signature = (mapping=None))]
    fn new(py: Python<'_>, mapping: Option<&Bound<'_, PyAny>>) -> PyResult<Self> {
        let inner = match mapping {
            None => Characters::empty(),
            Some(obj) if obj.is_none() => Characters::empty(),
            Some(obj) => extract_characters_from_py(py, obj)?,
        };
        Ok(Self::from_inner(inner))
    }

    fn identity_id(&self) -> usize {
        self.inner.identity_id()
    }

    fn __len__(&self) -> usize {
        self.inner.len()
    }

    fn __bool__(&self) -> bool {
        !self.inner.is_empty()
    }

    fn __contains__(&self, key: &Bound<'_, PyAny>) -> PyResult<bool> {
        Ok(lookup_str_key(key)?.is_some_and(|k| self.inner.contains_key(k)))
    }

    fn __getitem__(&self, key: &Bound<'_, PyAny>) -> PyResult<PyRustCharacter> {
        match lookup_str_key(key)?.and_then(|k| self.inner.get(k)) {
            Some(c) => Ok(PyRustCharacter::from_arc(c.clone())),
            None => Err(key_err(key)),
        }
    }

    #[pyo3(signature = (key, default=None))]
    fn get(
        &self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        default: Option<PyObject>,
    ) -> PyResult<PyObject> {
        match lookup_str_key(key)?.and_then(|k| self.inner.get(k)) {
            Some(c) => Ok(Py::new(py, PyRustCharacter::from_arc(c.clone()))?.into_any()),
            None => Ok(default.unwrap_or_else(|| py.None())),
        }
    }

    fn keys(&self) -> PyCharactersKeysView {
        PyCharactersKeysView(self.inner.clone())
    }

    fn values(&self) -> PyCharactersValuesView {
        PyCharactersValuesView(self.inner.clone())
    }

    fn items(&self) -> PyCharactersItemsView {
        PyCharactersItemsView(self.inner.clone())
    }

    fn __iter__(&self) -> PyCharactersIter {
        PyCharactersIter::keys(&self.inner)
    }

    fn set(
        &self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        value: &PyRustCharacter,
    ) -> PyResult<PyObject> {
        let fixed_key = extract_str_key(py, key)?;
        wrap_characters(py, self.inner.insert(fixed_key, value.inner.clone()))
    }

    fn delete(&self, py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<PyObject> {
        let Some(k) = lookup_str_key(key)? else {
            return Err(key_err(key));
        };
        if !self.inner.contains_key(k) {
            return Err(key_err(key));
        }
        wrap_characters(py, self.inner.remove(k))
    }

    fn mutate(&self) -> PyCharactersMutation {
        PyCharactersMutation {
            inner: Some(self.inner.mutate()),
        }
    }

    fn __richcmp__(
        &self,
        py: Python<'_>,
        other: &Bound<'_, PyAny>,
        op: CompareOp,
    ) -> PyResult<PyObject> {
        let negate = match op {
            CompareOp::Eq => false,
            CompareOp::Ne => true,
            _ => return Ok(py.NotImplemented()),
        };
        let equal = if let Ok(other_chars) = other.downcast::<PyCharacters>() {
            self.inner.py_eq(&other_chars.get().inner)
        } else if immutables_map_type(py)?
            .is_some_and(|cls| other.is_instance(cls).unwrap_or(false))
        {
            let mut eq = other.len()? == self.inner.len();
            if eq {
                let missing = missing_sentinel(py)?;
                for (k, c) in self.inner.iter() {
                    let other_val = other.call_method1("get", (k.as_ref(), missing))?;
                    if other_val.is(missing) {
                        eq = false;
                        break;
                    }
                    let py_c = Py::new(py, PyRustCharacter::from_arc(c.clone()))?;
                    if !py_c.bind(py).eq(&other_val)? {
                        eq = false;
                        break;
                    }
                }
            }
            eq
        } else {
            return Ok(py.NotImplemented());
        };
        Ok(PyBool::new(py, equal ^ negate).to_owned().into_any().unbind())
    }

    fn __hash__(&self, py: Python<'_>) -> PyResult<isize> {
        if let Some(&h) = self.cached_hash.get() {
            return Ok(h);
        }
        let computed = compute_characters_hash(py, &self.inner)?;
        let _ = self.cached_hash.set(computed);
        Ok(computed)
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        let mut parts = Vec::with_capacity(self.inner.len());
        for (k, c) in self.inner.sorted_entries() {
            let kr = PyString::new(py, k.as_ref()).repr()?.extract::<String>()?;
            let cr = Py::new(py, PyRustCharacter::from_arc(c.clone()))?
                .bind(py)
                .repr()?
                .extract::<String>()?;
            parts.push(format!("{kr}: {cr}"));
        }
        Ok(format!("PersistentCharacters({{{}}})", parts.join(", ")))
    }

    fn __copy__(slf: Bound<'_, Self>) -> Bound<'_, Self> {
        slf
    }
}

#[pyclass(
    module = "Script.Kernel._erark_rust",
    name = "PersistentCharactersMutation"
)]
pub struct PyCharactersMutation {
    inner: Option<CharactersMutation>,
}

impl PyCharactersMutation {
    fn mut_ref(&self) -> PyResult<&CharactersMutation> {
        self.inner
            .as_ref()
            .ok_or_else(|| PyValueError::new_err("mutation has been finished"))
    }

    fn mut_mut(&mut self) -> PyResult<&mut CharactersMutation> {
        self.inner
            .as_mut()
            .ok_or_else(|| PyValueError::new_err("mutation has been finished"))
    }
}

#[pymethods]
impl PyCharactersMutation {
    fn __len__(&self) -> PyResult<usize> {
        Ok(self.mut_ref()?.len())
    }

    fn __bool__(&self) -> PyResult<bool> {
        Ok(!self.mut_ref()?.is_empty())
    }

    fn __contains__(&self, key: &Bound<'_, PyAny>) -> PyResult<bool> {
        let m = self.mut_ref()?;
        Ok(lookup_str_key(key)?.is_some_and(|k| m.contains_key(k)))
    }

    fn __getitem__(&self, key: &Bound<'_, PyAny>) -> PyResult<PyRustCharacter> {
        let m = self.mut_ref()?;
        match lookup_str_key(key)?.and_then(|k| m.get(k)) {
            Some(c) => Ok(PyRustCharacter::from_arc(c.clone())),
            None => Err(key_err(key)),
        }
    }

    #[pyo3(signature = (key, default=None))]
    fn get(
        &self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        default: Option<PyObject>,
    ) -> PyResult<PyObject> {
        let m = self.mut_ref()?;
        match lookup_str_key(key)?.and_then(|k| m.get(k)) {
            Some(c) => Ok(Py::new(py, PyRustCharacter::from_arc(c.clone()))?.into_any()),
            None => Ok(default.unwrap_or_else(|| py.None())),
        }
    }

    fn __setitem__(
        &mut self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        value: &PyRustCharacter,
    ) -> PyResult<()> {
        let fixed_key = extract_str_key(py, key)?;
        self.mut_mut()?.set(fixed_key, value.inner.clone());
        Ok(())
    }

    fn __delitem__(&mut self, key: &Bound<'_, PyAny>) -> PyResult<()> {
        let Some(k) = lookup_str_key(key)? else {
            return Err(key_err(key));
        };
        if self.mut_mut()?.remove(k).is_none() {
            return Err(key_err(key));
        }
        Ok(())
    }

    #[pyo3(signature = (key, *args))]
    fn pop(
        &mut self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        args: &Bound<'_, PyTuple>,
    ) -> PyResult<PyObject> {
        if args.len() > 1 {
            return Err(PyTypeError::new_err(format!(
                "pop expected at most 2 arguments, got {}",
                args.len() + 1
            )));
        }
        let m = self.mut_mut()?;
        if let Some(k) = lookup_str_key(key)? {
            if let Some(prev) = m.remove(k) {
                return Ok(Py::new(py, PyRustCharacter::from_arc(prev))?.into_any());
            }
        }
        if args.len() == 1 {
            Ok(args.get_item(0)?.unbind())
        } else {
            Err(key_err(key))
        }
    }

    fn finish(&mut self, py: Python<'_>) -> PyResult<PyObject> {
        let mutation = self
            .inner
            .take()
            .ok_or_else(|| PyValueError::new_err("mutation has been finished"))?;
        wrap_characters(py, mutation.finish())
    }

    fn __enter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    #[pyo3(signature = (_exc_type=None, _exc_val=None, _exc_tb=None))]
    fn __exit__(
        &mut self,
        _exc_type: Option<&Bound<'_, PyAny>>,
        _exc_val: Option<&Bound<'_, PyAny>>,
        _exc_tb: Option<&Bound<'_, PyAny>>,
    ) -> bool {
        let _ = self.inner.take();
        false
    }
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

#[inline]
fn is_frozen_atom(obj: &Bound<'_, PyAny>) -> bool {
    obj.is_none()
        || obj.is_exact_instance_of::<PyBool>()
        || obj.is_exact_instance_of::<PyInt>()
        || obj.is_exact_instance_of::<PyFloat>()
        || obj.is_exact_instance_of::<PyString>()
}

#[inline]
fn is_already_frozen_action_data(obj: &Bound<'_, PyAny>) -> bool {
    if is_frozen_atom(obj) || obj.is_instance_of::<PyPersistentMap>() {
        return true;
    }
    if let Ok(tup) = obj.downcast::<PyTuple>() {
        return tup.iter().all(|item| is_frozen_atom(&item));
    }
    false
}

#[pyclass(frozen, module = "Script.Kernel._erark_rust", name = "Action")]
pub struct PyRustAction {
    pub(crate) inner: Action,
    pub(crate) raw_action_data: Option<Py<PyAny>>,
}

impl PyRustAction {
    pub(crate) fn from_inner(inner: Action) -> Self {
        Self {
            inner,
            raw_action_data: None,
        }
    }

    pub(crate) fn frozen_core_action(&self, py: Python<'_>) -> PyResult<Action> {
        let Some(ref raw) = self.raw_action_data else {
            return Ok(self.inner.clone());
        };
        let mut act = self.inner.clone();
        act.action_data = py_to_value(py, raw.bind(py))?;
        Ok(act)
    }
}

const ACTION_FIELD_NAMES: [&str; 8] = [
    "who",
    "action_id",
    "action_data",
    "start",
    "duration",
    "status",
    "interrupted_at",
    "end_settled",
];

#[pymethods]
impl PyRustAction {
    #[classattr]
    fn __dataclass_fields__(py: Python<'_>) -> PyResult<PyObject> {
        build_dataclass_fields(
            py,
            &[
                ("who", true),
                ("action_id", true),
                ("action_data", true),
                ("start", true),
                ("duration", true),
                ("status", true),
                ("interrupted_at", true),
                ("end_settled", true),
            ],
        )
    }

    #[new]
    #[pyo3(signature = (*args, **kwargs))]
    fn new(
        py: Python<'_>,
        args: &Bound<'_, PyTuple>,
        kwargs: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Self> {
        let npos = args.len();
        if kwargs.is_none() && npos == 5 {
            let who = extract_str_key(py, &args.get_item(0)?)?;
            let action_id = extract_str_key(py, &args.get_item(1)?)?;
            let data_obj = args.get_item(2)?;
            let (frozen_data, raw_action_data) = if is_already_frozen_action_data(&data_obj) {
                (py_to_value(py, &data_obj)?, None)
            } else {
                (Value::Null, Some(data_obj.unbind()))
            };
            let start_val = extract_exact_i64(&args.get_item(3)?, "start")?;
            let duration_val = extract_exact_i64(&args.get_item(4)?, "duration")?;
            let act = Action {
                who,
                action_id,
                action_data: frozen_data,
                start: start_val,
                duration: duration_val,
                status: ActionStatus::InProgress,
                interrupted_at: None,
                end_settled: false,
            }
            .validated()
            .map_err(state_err_to_py)?;
            return Ok(Self {
                inner: act,
                raw_action_data,
            });
        }
        if npos > 8 {
            return Err(PyTypeError::new_err(format!(
                "Action() takes from 5 to 8 positional arguments but {npos} were given"
            )));
        }
        let mut slots: [Option<Bound<'_, PyAny>>; 8] = Default::default();
        for i in 0..npos {
            slots[i] = Some(args.get_item(i)?);
        }
        if let Some(kw) = kwargs {
            for (k_obj, v_obj) in kw.iter() {
                let k = k_obj.downcast::<PyString>()?.to_str()?;
                let Some(idx) = ACTION_FIELD_NAMES.iter().position(|&name| name == k) else {
                    return Err(PyTypeError::new_err(format!(
                        "Action() got an unexpected keyword argument '{k}'"
                    )));
                };
                if slots[idx].is_some() {
                    return Err(PyTypeError::new_err(format!(
                        "Action() got multiple values for argument '{k}'"
                    )));
                }
                slots[idx] = Some(v_obj);
            }
        }
        for i in 0..5 {
            if slots[i].is_none() {
                return Err(PyTypeError::new_err(format!(
                    "Action() missing required argument '{}'",
                    ACTION_FIELD_NAMES[i]
                )));
            }
        }
        let who = extract_str_key(py, slots[0].as_ref().unwrap())?;
        let action_id = extract_str_key(py, slots[1].as_ref().unwrap())?;
        let data_obj = slots[2].as_ref().unwrap();
        let (frozen_data, raw_action_data) = if is_already_frozen_action_data(data_obj) {
            (py_to_value(py, data_obj)?, None)
        } else {
            (Value::Null, Some(data_obj.clone().unbind()))
        };
        let start_val = extract_exact_i64(slots[3].as_ref().unwrap(), "start")?;
        let duration_val = extract_exact_i64(slots[4].as_ref().unwrap(), "duration")?;
        let parsed_status = match slots[5].as_ref() {
            None => ActionStatus::InProgress,
            Some(obj) => extract_action_status(py, obj)?,
        };
        let parsed_interrupted = match slots[6].as_ref() {
            None => None,
            Some(obj) if obj.is_none() => None,
            Some(obj) => Some(extract_exact_i64(obj, "interrupted_at")?),
        };
        let end_settled = match slots[7].as_ref() {
            None => false,
            Some(obj) => extract_exact_bool(obj, "end_settled")?,
        };
        if parsed_status == ActionStatus::Interrupted && parsed_interrupted.is_none() {
            return Err(PyTypeError::new_err(
                "interrupted action requires int interrupted_at",
            ));
        }
        let act = Action {
            who,
            action_id,
            action_data: frozen_data,
            start: start_val,
            duration: duration_val,
            status: parsed_status,
            interrupted_at: parsed_interrupted,
            end_settled,
        }
        .validated()
        .map_err(state_err_to_py)?;
        Ok(Self {
            inner: act,
            raw_action_data,
        })
    }

    fn __post_init__(&self) {}

    fn frozen_copy(slf: Bound<'_, Self>, py: Python<'_>) -> PyResult<Py<Self>> {
        if slf.get().raw_action_data.is_none() {
            return Ok(slf.unbind());
        }
        let frozen_act = slf.get().frozen_core_action(py)?;
        Py::new(py, Self::from_inner(frozen_act))
    }

    #[getter]
    fn __dict__(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let d = PyDict::new(py);
        d.set_item(intern!(py, "who"), self.inner.who.as_ref())?;
        d.set_item(intern!(py, "action_id"), self.inner.action_id.as_ref())?;
        d.set_item(intern!(py, "action_data"), self.action_data(py)?)?;
        d.set_item(intern!(py, "start"), self.inner.start)?;
        d.set_item(intern!(py, "duration"), self.inner.duration)?;
        d.set_item(intern!(py, "status"), action_status_to_py(py, self.inner.status)?)?;
        d.set_item(intern!(py, "interrupted_at"), self.inner.interrupted_at)?;
        d.set_item(intern!(py, "end_settled"), self.inner.end_settled)?;
        Ok(d.unbind())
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
        if let Some(ref raw) = self.raw_action_data {
            return Ok(raw.clone_ref(py));
        }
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
    fn status(&self, py: Python<'_>) -> PyResult<PyObject> {
        action_status_to_py(py, self.inner.status)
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
        let o = other_act.get();
        let eq = if self.raw_action_data.is_none() && o.raw_action_data.is_none() {
            self.inner.py_eq(&o.inner)
        } else {
            self.inner.who == o.inner.who
                && self.inner.action_id == o.inner.action_id
                && self.inner.start == o.inner.start
                && self.inner.duration == o.inner.duration
                && self.inner.status == o.inner.status
                && self.inner.interrupted_at == o.inner.interrupted_at
                && self.inner.end_settled == o.inner.end_settled
                && self.action_data(py)?.bind(py).eq(o.action_data(py)?.bind(py))?
        };
        match op {
            CompareOp::Eq => Ok(PyBool::new(py, eq).to_owned().into_any().unbind()),
            CompareOp::Ne => Ok(PyBool::new(py, !eq).to_owned().into_any().unbind()),
            _ => Ok(py.NotImplemented()),
        }
    }

    fn __hash__(&self, py: Python<'_>) -> PyResult<isize> {
        let tup = PyTuple::new(
            py,
            [
                PyString::new(py, self.inner.who.as_ref()).into_any().unbind(),
                PyString::new(py, self.inner.action_id.as_ref())
                    .into_any()
                    .unbind(),
                self.action_data(py)?,
                self.inner.start.into_pyobject(py)?.into_any().unbind(),
                self.inner.duration.into_pyobject(py)?.into_any().unbind(),
                action_status_to_py(py, self.inner.status)?,
                self.inner
                    .interrupted_at
                    .into_pyobject(py)?
                    .into_any()
                    .unbind(),
                PyBool::new(py, self.inner.end_settled)
                    .to_owned()
                    .into_any()
                    .unbind(),
            ],
        )?;
        tup.hash()
    }

    fn __copy__(slf: Bound<'_, Self>) -> Bound<'_, Self> {
        slf
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        let who_r: String = PyString::new(py, self.inner.who.as_ref()).repr()?.extract()?;
        let aid_r: String = PyString::new(py, self.inner.action_id.as_ref())
            .repr()?
            .extract()?;
        let data_r: String = self.action_data(py)?.bind(py).repr()?.extract()?;
        let st_r: String = action_status_to_py(py, self.inner.status)?
            .bind(py)
            .repr()?
            .extract()?;
        let int_r = match self.inner.interrupted_at {
            Some(v) => v.to_string(),
            None => "None".to_string(),
        };
        let end_r = if self.inner.end_settled {
            "True"
        } else {
            "False"
        };
        Ok(format!(
            "Action(who={who_r}, action_id={aid_r}, action_data={data_r}, start={}, duration={}, status={st_r}, interrupted_at={int_r}, end_settled={end_r})",
            self.inner.start, self.inner.duration
        ))
    }
}

#[pyclass(frozen, module = "Script.Kernel._erark_rust", name = "Character")]
#[derive(Clone)]
pub struct PyRustCharacter {
    pub(crate) inner: Arc<Character>,
}

impl PyRustCharacter {
    pub(crate) fn from_arc(inner: Arc<Character>) -> Self {
        Self { inner }
    }
}

#[pymethods]
impl PyRustCharacter {
    #[classattr]
    fn __dataclass_fields__(py: Python<'_>) -> PyResult<PyObject> {
        build_dataclass_fields(py, &[("action", true), ("data", true)])
    }

    #[new]
    #[pyo3(signature = (action, data=None))]
    fn new(
        py: Python<'_>,
        action: &PyRustAction,
        data: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Self> {
        let map = extract_optional_persistent_map(py, data)?;
        let core_act = action.frozen_core_action(py)?;
        Ok(Self {
            inner: Arc::new(Character::new(core_act, map)),
        })
    }

    #[getter]
    fn __dict__(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let d = PyDict::new(py);
        d.set_item(
            intern!(py, "action"),
            Py::new(py, PyRustAction::from_inner(self.inner.action.clone()))?,
        )?;
        d.set_item(intern!(py, "data"), wrap_persistent_map(py, self.inner.data.clone())?)?;
        Ok(d.unbind())
    }

    fn identity_id(&self) -> usize {
        Arc::as_ptr(&self.inner) as usize
    }

    #[getter]
    fn action(&self) -> PyRustAction {
        PyRustAction::from_inner(self.inner.action.clone())
    }

    #[getter]
    fn data(&self, py: Python<'_>) -> PyResult<PyObject> {
        wrap_persistent_map(py, self.inner.data.clone())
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
            || self.inner.py_eq(&other_c.get().inner);
        match op {
            CompareOp::Eq => Ok(PyBool::new(py, eq).to_owned().into_any().unbind()),
            CompareOp::Ne => Ok(PyBool::new(py, !eq).to_owned().into_any().unbind()),
            _ => Ok(py.NotImplemented()),
        }
    }

    fn __hash__(&self, py: Python<'_>) -> PyResult<isize> {
        let act_py = Py::new(py, PyRustAction::from_inner(self.inner.action.clone()))?.into_any();
        let data_py = wrap_persistent_map(py, self.inner.data.clone())?;
        PyTuple::new(py, [act_py, data_py])?.hash()
    }

    fn __copy__(slf: Bound<'_, Self>) -> Bound<'_, Self> {
        slf
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        let act_r: String = Py::new(py, PyRustAction::from_inner(self.inner.action.clone()))?
            .bind(py)
            .repr()?
            .extract()?;
        let data_r: String = wrap_persistent_map(py, self.inner.data.clone())?
            .bind(py)
            .repr()?
            .extract()?;
        Ok(format!("Character(action={act_r}, data={data_r})"))
    }
}

fn mapping_has_custom_value(mapping: &Bound<'_, PyAny>) -> PyResult<bool> {
    let items = mapping.call_method0("items")?;
    for pair in items.try_iter()? {
        let pair = pair?;
        let (_, v): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
        let is_std = is_frozen_atom(&v)
            || v.is_instance_of::<PyPersistentMap>()
            || v.is_exact_instance_of::<PyDict>()
            || v.is_exact_instance_of::<PyTuple>()
            || v.is_exact_instance_of::<PyList>();
        if !is_std {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyclass(frozen, module = "Script.Kernel._erark_rust", name = "GameState")]
pub struct PyRustGameState {
    pub(crate) inner: GameState,
    pub(crate) raw_data: Option<Py<PyAny>>,
    data_py: OnceLock<Py<PyAny>>,
}

impl PyRustGameState {
    pub(crate) fn from_inner(inner: GameState) -> Self {
        Self {
            inner,
            raw_data: None,
            data_py: OnceLock::new(),
        }
    }
}

#[pymethods]
impl PyRustGameState {
    #[classattr]
    fn __dataclass_fields__(py: Python<'_>) -> PyResult<PyObject> {
        build_dataclass_fields(
            py,
            &[
                ("clock", true),
                ("characters", true),
                ("data", true),
                ("index", false),
            ],
        )
    }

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
            Some(obj) => extract_characters_from_py(py, obj)?,
        };
        let data_py = OnceLock::new();
        let (data_map, raw_data) = match data {
            None => (PersistentMap::empty(), None),
            Some(obj) if obj.is_none() => (PersistentMap::empty(), None),
            Some(obj) if obj.is_instance_of::<PyPersistentMap>() => {
                let _ = data_py.set(obj.clone().unbind());
                (obj.downcast::<PyPersistentMap>()?.get().inner.clone(), None)
            }
            Some(obj) if obj.is_exact_instance_of::<PyDict>() => {
                (extract_optional_persistent_map(py, Some(obj))?, None)
            }
            Some(obj) => {
                if mapping_has_custom_value(obj)? {
                    (PersistentMap::empty(), Some(obj.clone().unbind()))
                } else {
                    (extract_optional_persistent_map(py, Some(obj))?, None)
                }
            }
        };
        let index_map = extract_optional_persistent_map(py, index)?;
        Ok(Self {
            inner: GameState::new(clock_val, chars, data_map, index_map),
            raw_data,
            data_py,
        })
    }

    fn frozen_copy(slf: Bound<'_, Self>, py: Python<'_>) -> PyResult<Py<Self>> {
        let Some(ref raw) = slf.get().raw_data else {
            return Ok(slf.unbind());
        };
        let data_map = extract_optional_persistent_map(py, Some(raw.bind(py)))?;
        let g = &slf.get().inner;
        let next = GameState::new(g.clock, g.characters.clone(), data_map, g.index.clone());
        Py::new(py, Self::from_inner(next))
    }

    #[getter]
    fn __dict__(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let d = PyDict::new(py);
        d.set_item(intern!(py, "clock"), self.inner.clock)?;
        d.set_item(intern!(py, "characters"), self.characters(py)?)?;
        d.set_item(intern!(py, "data"), self.data(py)?)?;
        d.set_item(intern!(py, "index"), self.index(py)?)?;
        Ok(d.unbind())
    }

    #[getter]
    fn clock(&self) -> i64 {
        self.inner.clock
    }

    #[getter]
    fn characters(&self, py: Python<'_>) -> PyResult<PyObject> {
        wrap_characters(py, self.inner.characters.clone())
    }

    #[getter]
    fn data(&self, py: Python<'_>) -> PyResult<PyObject> {
        if let Some(ref raw) = self.raw_data {
            return Ok(raw.clone_ref(py));
        }
        if let Some(cached) = self.data_py.get() {
            return Ok(cached.clone_ref(py));
        }
        let wrapped = wrap_persistent_map(py, self.inner.data.clone())?;
        let _ = self.data_py.set(wrapped.clone_ref(py));
        Ok(wrapped)
    }

    #[getter]
    fn index(&self, py: Python<'_>) -> PyResult<PyObject> {
        wrap_persistent_map(py, self.inner.index.clone())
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
        if who.is_none() {
            if let Some(ref raw) = self.raw_data {
                return Ok(raw
                    .bind(py)
                    .call_method1(intern!(py, "get"), (key,))?
                    .unbind());
            }
        }
        match self.inner.value(who, key).map_err(state_err_to_py)? {
            Some(v) => value_to_py(py, v),
            None => Ok(py.None()),
        }
    }

    /// Single-call character data lookup returning `None` if character or key is absent.
    #[pyo3(signature = (who, key))]
    fn char_value(&self, py: Python<'_>, who: &str, key: &str) -> PyResult<PyObject> {
        let Some(ch) = self.inner.characters.get(who) else {
            return Ok(py.None());
        };
        match ch.data.get(key) {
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

    /// Single-call nested index lookup (`index[key][subkey]`), returning `default` if absent.
    #[pyo3(signature = (key, subkey, default=None))]
    fn index_subvalue(
        &self,
        py: Python<'_>,
        key: &str,
        subkey: &str,
        default: Option<PyObject>,
    ) -> PyResult<PyObject> {
        if let Some(Value::Map(m)) = self.inner.index_value(key) {
            if let Some(v) = m.get(subkey) {
                return value_to_py(py, v);
            }
        }
        Ok(default.unwrap_or_else(|| py.None()))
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
        Ok(Self::from_inner(next))
    }

    fn with_index(
        &self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        new: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let fixed_key = extract_str_key(py, key)?;
        let val = py_to_value(py, new)?;
        Ok(Self::from_inner(self.inner.with_index(fixed_key, val)))
    }

    fn with_action(&self, py: Python<'_>, who: &str, act: &PyRustAction) -> PyResult<Self> {
        let core_act = act.frozen_core_action(py)?;
        let next = self
            .inner
            .with_action(who, core_act)
            .map_err(state_err_to_py)?;
        Ok(Self::from_inner(next))
    }

    fn with_data(&self, py: Python<'_>, updates: &Bound<'_, PyAny>) -> PyResult<Self> {
        let items = updates.call_method0("items")?;
        let mut pairs: Vec<(Arc<str>, Value)> = Vec::new();
        for pair in items.try_iter()? {
            let pair = pair?;
            let (k, v): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
            pairs.push((extract_str_key(py, &k)?, py_to_value(py, &v)?));
        }
        Ok(Self::from_inner(self.inner.with_data(pairs)))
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
        Ok(Self::from_inner(next))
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
        Ok(Self::from_inner(self.inner.with_index_updates(fixed_key, &ops)))
    }

    fn with_clock(&self, clock: &Bound<'_, PyAny>) -> PyResult<Self> {
        let clock_val = extract_exact_i64(clock, "clock")?;
        Ok(Self::from_inner(self.inner.with_clock(clock_val)))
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
        let eq = self.inner.py_eq(&other_s.get().inner);
        match op {
            CompareOp::Eq => Ok(PyBool::new(py, eq).to_owned().into_any().unbind()),
            CompareOp::Ne => Ok(PyBool::new(py, !eq).to_owned().into_any().unbind()),
            _ => Ok(py.NotImplemented()),
        }
    }

    fn __hash__(&self, py: Python<'_>) -> PyResult<isize> {
        let chars_py = wrap_characters(py, self.inner.characters.clone())?;
        let data_py = wrap_persistent_map(py, self.inner.data.clone())?;
        PyTuple::new(
            py,
            [
                self.inner.clock.into_pyobject(py)?.into_any().unbind(),
                chars_py,
                data_py,
            ],
        )?
        .hash()
    }

    fn __copy__(slf: Bound<'_, Self>) -> Bound<'_, Self> {
        slf
    }

    fn __repr__(&self) -> String {
        format!(
            "GameState(clock={}, characters={}, data_len={}, index_len={})",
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
        Ok(PyRustAction::from_inner(act.clone()))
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

    fn set_action(&mut self, py: Python<'_>, who: &str, act: &PyRustAction) -> PyResult<()> {
        let core_act = act.frozen_core_action(py)?;
        self.batch_mut()?
            .set_action(who, core_act)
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
        let core_act = act.frozen_core_action(py)?;
        self.batch_mut()?
            .add_character(who, core_act, map)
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
        Ok(PyRustGameState::from_inner(committed.state))
    }
}

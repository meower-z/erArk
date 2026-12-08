use std::cell::RefCell;
use std::collections::HashMap;
use std::sync::Arc;

use erark_core::{Action, IntVal, PersistentMap, Rational as CoreRational, Value};
use expr_symbols::{
    ActionField, AdjusterMode, BigInt, CallbackHost, CompiledSymbolEngine, EvalMemo, EvalSession,
    ManifestSymbolDecl, Rational, RoleSlotSpec, RoleSource, ScalarValue, StateSnapshot, SymbolDef,
    SymbolError, SymbolKind, SymbolRegistryBuilder, SymbolScope, SymbolSource, SymbolValue,
};
use pyo3::exceptions::{PyRuntimeError, PyTypeError, PyValueError, PyZeroDivisionError};
use pyo3::prelude::*;
use pyo3::types::{
    PyBool, PyDict, PyFloat, PyFrozenSet, PyInt, PyList, PySet, PyString, PyTuple,
};

use crate::pure_expr_bridge::{
    PyRustBoolExpr, PyRustFormulaExpr, bigint_to_py, bool_expr_to_spec, expr_err_to_py,
    formula_expr_to_spec, py_int_to_bigint, py_str_to_string, py_to_rational, py_to_scalar_strict,
    rational_to_py, scalar_to_py,
};
use crate::state_bridge::{PyRustAction, PyRustCharacter, PyRustGameState};
use crate::{PyPersistentMap, fraction_type, missing_sentinel};

fn symbol_err_to_py(err: SymbolError, py_err: Option<PyErr>) -> PyErr {
    if let Some(orig) = py_err {
        return orig;
    }
    if let Some(code) = err.code() {
        return PyValueError::new_err((code, err.to_string()));
    }
    match err {
        SymbolError::TypeError(msg) => PyTypeError::new_err(msg),
        SymbolError::DivisionByZero => PyZeroDivisionError::new_err(err.to_string()),
        SymbolError::Expr(e) => expr_err_to_py(e, None),
        SymbolError::ExternalError(msg) => PyRuntimeError::new_err(msg),
        _ => PyValueError::new_err(err.to_string()),
    }
}

fn record_py_err(slot: &RefCell<Option<PyErr>>, err: PyErr) -> SymbolError {
    let msg = err.to_string();
    let mut guard = slot.borrow_mut();
    if guard.is_none() {
        *guard = Some(err);
    }
    SymbolError::ExternalError(msg)
}

fn scalar_sort_cmp(a: &ScalarValue, b: &ScalarValue) -> std::cmp::Ordering {
    fn rank(v: &ScalarValue) -> u8 {
        match v {
            ScalarValue::Null => 0,
            ScalarValue::Bool(_) => 1,
            ScalarValue::Int(_) => 2,
            ScalarValue::Str(_) => 3,
        }
    }
    rank(a).cmp(&rank(b)).then_with(|| match (a, b) {
        (ScalarValue::Null, ScalarValue::Null) => std::cmp::Ordering::Equal,
        (ScalarValue::Bool(x), ScalarValue::Bool(y)) => x.cmp(y),
        (ScalarValue::Int(x), ScalarValue::Int(y)) => x.cmp(y),
        (ScalarValue::Str(x), ScalarValue::Str(y)) => x.cmp(y),
        _ => std::cmp::Ordering::Equal,
    })
}

fn py_to_symbol_value(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<SymbolValue> {
    if obj.is_none() {
        return Ok(SymbolValue::Null);
    }
    if obj.is_instance_of::<PyBool>() {
        return Ok(SymbolValue::Bool(obj.extract::<bool>()?));
    }
    if obj.is_instance_of::<PyInt>() {
        return Ok(SymbolValue::Int(py_int_to_bigint(py, obj)?));
    }
    if obj.is_instance_of::<PyFloat>() {
        return Err(PyTypeError::new_err(
            "float is not allowed in deterministic expression symbols",
        ));
    }
    if obj.is_instance_of::<PyString>() {
        return Ok(SymbolValue::Str(py_str_to_string(py, obj)?));
    }
    if obj.is_instance(fraction_type(py)?)? {
        return Ok(SymbolValue::Rational(py_to_rational(py, obj)?));
    }
    if let Ok(tup) = obj.downcast::<PyTuple>() {
        let mut items = Vec::with_capacity(tup.len());
        for item in tup.iter() {
            items.push(py_to_scalar_strict(py, &item)?);
        }
        return Ok(SymbolValue::Seq(items));
    }
    if let Ok(list) = obj.downcast::<PyList>() {
        let mut items = Vec::with_capacity(list.len());
        for item in list.iter() {
            items.push(py_to_scalar_strict(py, &item)?);
        }
        return Ok(SymbolValue::Seq(items));
    }
    if let Ok(set) = obj.downcast::<PySet>() {
        let mut items = Vec::with_capacity(set.len());
        for item in set.iter() {
            items.push(py_to_scalar_strict(py, &item)?);
        }
        items.sort_by(scalar_sort_cmp);
        return Ok(SymbolValue::Seq(items));
    }
    if let Ok(fset) = obj.downcast::<PyFrozenSet>() {
        let mut items = Vec::with_capacity(fset.len());
        for item in fset.iter() {
            items.push(py_to_scalar_strict(py, &item)?);
        }
        items.sort_by(scalar_sort_cmp);
        return Ok(SymbolValue::Seq(items));
    }
    Err(PyTypeError::new_err(format!(
        "unsupported symbol value type {}",
        obj.get_type().name()?
    )))
}

fn symbol_value_to_py(py: Python<'_>, val: &SymbolValue) -> PyResult<PyObject> {
    match val {
        SymbolValue::Null => Ok(py.None()),
        SymbolValue::Bool(b) => Ok(PyBool::new(py, *b).to_owned().into_any().unbind()),
        SymbolValue::Int(big) => bigint_to_py(py, big),
        SymbolValue::Rational(r) => rational_to_py(py, r),
        SymbolValue::Str(s) => Ok(PyString::new(py, s).into_any().unbind()),
        SymbolValue::Seq(items) => {
            let mut out = Vec::with_capacity(items.len());
            for item in items {
                out.push(scalar_to_py(py, item)?);
            }
            Ok(PyTuple::new(py, out)?.into_any().unbind())
        }
    }
}

fn erark_value_to_scalar(val: &Value) -> Result<ScalarValue, SymbolError> {
    match val {
        Value::Null => Ok(ScalarValue::Null),
        Value::Bool(b) => Ok(ScalarValue::Bool(*b)),
        Value::Int(i) => Ok(ScalarValue::Int(i.to_bigint())),
        Value::Str(s) => Ok(ScalarValue::Str(s.to_string())),
        Value::Float(_) => Err(SymbolError::TypeError(
            "float is not allowed in deterministic expression symbols".to_string(),
        )),
        Value::Rational(_) => Err(SymbolError::TypeError(
            "rational element is not supported inside scalar container".to_string(),
        )),
        Value::Seq(_) => Err(SymbolError::TypeError(
            "nested sequence is not supported inside scalar container".to_string(),
        )),
        Value::Map(_) => Err(SymbolError::TypeError(
            "mapping is not supported inside scalar container".to_string(),
        )),
    }
}

fn erark_value_to_symbol_value(val: &Value) -> Result<SymbolValue, SymbolError> {
    match val {
        Value::Null => Ok(SymbolValue::Null),
        Value::Bool(b) => Ok(SymbolValue::Bool(*b)),
        Value::Int(IntVal::Small(n)) => Ok(SymbolValue::Int(BigInt::from(*n))),
        Value::Int(IntVal::Big(b)) => Ok(SymbolValue::Int(b.clone())),
        Value::Rational(CoreRational::Small(n, d)) => Ok(SymbolValue::Rational(
            Rational::from_ratio(BigInt::from(*n), BigInt::from(*d))?,
        )),
        Value::Rational(CoreRational::Big(br)) => {
            Ok(SymbolValue::Rational(Rational::from(br.clone())))
        }
        Value::Str(s) => Ok(SymbolValue::Str(s.to_string())),
        Value::Seq(items) => {
            let mut out = Vec::with_capacity(items.len());
            for item in items.iter() {
                out.push(erark_value_to_scalar(item)?);
            }
            Ok(SymbolValue::Seq(out))
        }
        Value::Float(_) => Err(SymbolError::TypeError(
            "float is not allowed in deterministic expression symbols".to_string(),
        )),
        Value::Map(_) => Err(SymbolError::TypeError(
            "mapping cannot be converted to a symbol value".to_string(),
        )),
    }
}

fn walk_persistent_map(
    map: &PersistentMap,
    path: &[String],
) -> Result<Option<SymbolValue>, SymbolError> {
    let Some((first, rest)) = path.split_first() else {
        return Ok(None);
    };
    let Some(mut cur) = map.get(first.as_str()) else {
        return Ok(None);
    };
    for seg in rest {
        match cur {
            Value::Map(nested) => match nested.get(seg.as_str()) {
                Some(next) => cur = next,
                None => return Ok(None),
            },
            _ => return Ok(None),
        }
    }
    Ok(Some(erark_value_to_symbol_value(cur)?))
}

fn walk_py_mapping(
    py: Python<'_>,
    root: &Bound<'_, PyAny>,
    path: &[String],
) -> PyResult<Option<SymbolValue>> {
    if path.is_empty() {
        return Ok(None);
    }
    let missing = missing_sentinel(py)?;
    let mut cur = root.clone();
    for (idx, seg) in path.iter().enumerate() {
        if let Ok(pm) = cur.downcast::<PyPersistentMap>() {
            return walk_persistent_map(&pm.get().inner, &path[idx..])
                .map_err(|e| symbol_err_to_py(e, None));
        }
        let next_opt = if let Ok(dict) = cur.downcast::<PyDict>() {
            dict.get_item(seg.as_str())?
        } else if cur.hasattr("get")? {
            let val = cur.call_method1("get", (seg.as_str(), missing))?;
            if val.is(missing) { None } else { Some(val) }
        } else {
            return Ok(None);
        };
        let Some(next) = next_opt else {
            return Ok(None);
        };
        if idx + 1 == path.len() {
            return Ok(Some(py_to_symbol_value(py, &next)?));
        }
        cur = next;
    }
    Ok(None)
}

fn action_field_from_rust(action: &Action, field: ActionField) -> SymbolValue {
    match field {
        ActionField::Who => SymbolValue::Str(action.who.to_string()),
        ActionField::ActionId => SymbolValue::Str(action.action_id.to_string()),
        ActionField::Start => SymbolValue::Int(BigInt::from(action.start)),
        ActionField::Duration => SymbolValue::Int(BigInt::from(action.duration)),
        ActionField::Status => SymbolValue::Str(action.status.as_str().to_string()),
        ActionField::InterruptedAt => match action.interrupted_at {
            Some(at) => SymbolValue::Int(BigInt::from(at)),
            None => SymbolValue::Null,
        },
        ActionField::EndSettled => SymbolValue::Bool(action.end_settled),
        ActionField::EndTime => SymbolValue::Int(BigInt::from(action.end_time())),
        ActionField::Elapsed => SymbolValue::Int(BigInt::from(action.elapsed())),
    }
}

struct PyStateSnapshot<'a, 'py> {
    py: Python<'py>,
    game_state: &'a Bound<'py, PyAny>,
    rust_state: Option<&'a Bound<'py, PyRustGameState>>,
    last_err: &'a RefCell<Option<PyErr>>,
}

impl<'a, 'py> PyStateSnapshot<'a, 'py> {
    fn new(
        py: Python<'py>,
        game_state: &'a Bound<'py, PyAny>,
        last_err: &'a RefCell<Option<PyErr>>,
    ) -> Self {
        let rust_state = game_state.downcast::<PyRustGameState>().ok();
        Self {
            py,
            game_state,
            rust_state,
            last_err,
        }
    }

    fn err(&self, err: PyErr) -> SymbolError {
        record_py_err(self.last_err, err)
    }
}

impl StateSnapshot for PyStateSnapshot<'_, '_> {
    fn clock(&self) -> Result<i64, SymbolError> {
        if let Some(rs) = self.rust_state {
            return Ok(rs.get().inner.clock);
        }
        let clock_obj = self
            .game_state
            .getattr("clock")
            .map_err(|e| self.err(e))?;
        if clock_obj.is_instance_of::<PyBool>() || !clock_obj.is_instance_of::<PyInt>() {
            return Err(SymbolError::TypeError(
                "game_state.clock must be exact int".to_string(),
            ));
        }
        clock_obj.extract::<i64>().map_err(|e| self.err(e))
    }

    fn has_character(&self, who: &str) -> Result<bool, SymbolError> {
        if let Some(rs) = self.rust_state {
            return Ok(rs.get().inner.characters.contains_key(who));
        }
        let chars = self
            .game_state
            .getattr("characters")
            .map_err(|e| self.err(e))?;
        chars.contains(who).map_err(|e| self.err(e))
    }

    fn get_char_data(
        &self,
        who: &str,
        path: &[String],
    ) -> Result<Option<SymbolValue>, SymbolError> {
        if let Some(rs) = self.rust_state {
            let Some(ch) = rs.get().inner.characters.get(who) else {
                return Ok(None);
            };
            return walk_persistent_map(&ch.data, path);
        }
        let missing = missing_sentinel(self.py).map_err(|e| self.err(e))?;
        let chars = self
            .game_state
            .getattr("characters")
            .map_err(|e| self.err(e))?;
        let ch = chars
            .call_method1("get", (who, missing))
            .map_err(|e| self.err(e))?;
        if ch.is(missing) {
            return Ok(None);
        }
        if let Ok(rc) = ch.downcast::<PyRustCharacter>() {
            return walk_persistent_map(&rc.get().inner.data, path);
        }
        let data = ch.getattr("data").map_err(|e| self.err(e))?;
        walk_py_mapping(self.py, &data, path).map_err(|e| self.err(e))
    }

    fn get_char_action_field(
        &self,
        who: &str,
        field: ActionField,
    ) -> Result<SymbolValue, SymbolError> {
        if let Some(rs) = self.rust_state {
            let Some(ch) = rs.get().inner.characters.get(who) else {
                return Err(SymbolError::MissingRole(who.to_string()));
            };
            return Ok(action_field_from_rust(&ch.action, field));
        }
        let missing = missing_sentinel(self.py).map_err(|e| self.err(e))?;
        let chars = self
            .game_state
            .getattr("characters")
            .map_err(|e| self.err(e))?;
        let ch = chars
            .call_method1("get", (who, missing))
            .map_err(|e| self.err(e))?;
        if ch.is(missing) {
            return Err(SymbolError::MissingRole(who.to_string()));
        }
        if let Ok(rc) = ch.downcast::<PyRustCharacter>() {
            return Ok(action_field_from_rust(&rc.get().inner.action, field));
        }
        let action = ch.getattr("action").map_err(|e| self.err(e))?;
        if let Ok(ra) = action.downcast::<PyRustAction>() {
            return Ok(action_field_from_rust(&ra.get().inner, field));
        }
        let raw = action
            .getattr(field.as_str())
            .map_err(|e| self.err(e))?;
        py_to_symbol_value(self.py, &raw).map_err(|e| self.err(e))
    }

    fn get_global_data(&self, path: &[String]) -> Result<Option<SymbolValue>, SymbolError> {
        if let Some(rs) = self.rust_state {
            return walk_persistent_map(&rs.get().inner.data, path);
        }
        let data = self.game_state.getattr("data").map_err(|e| self.err(e))?;
        walk_py_mapping(self.py, &data, path).map_err(|e| self.err(e))
    }

    fn get_index_data(&self, path: &[String]) -> Result<Option<SymbolValue>, SymbolError> {
        if let Some(rs) = self.rust_state {
            return walk_persistent_map(&rs.get().inner.index, path);
        }
        let index = self
            .game_state
            .getattr("index")
            .map_err(|e| self.err(e))?;
        walk_py_mapping(self.py, &index, path).map_err(|e| self.err(e))
    }
}

struct PyCallbacks {
    bool_cbs: HashMap<String, PyObject>,
    formula_cbs: HashMap<String, PyObject>,
    value_cbs: HashMap<String, PyObject>,
    role_cbs: HashMap<String, PyObject>,
}

struct PyCallbackHost<'a, 'py> {
    py: Python<'py>,
    game_state: &'a Bound<'py, PyAny>,
    callbacks: &'a PyCallbacks,
    last_err: &'a RefCell<Option<PyErr>>,
}

impl<'a, 'py> PyCallbackHost<'a, 'py> {
    fn err(&self, err: PyErr) -> SymbolError {
        record_py_err(self.last_err, err)
    }
}

impl CallbackHost for PyCallbackHost<'_, '_> {
    fn eval_bool(&self, callback_name: &str, who: Option<&str>) -> Result<bool, SymbolError> {
        let Some(cb) = self.callbacks.bool_cbs.get(callback_name) else {
            return Err(SymbolError::TypeError(format!(
                "missing bool callback {callback_name:?}"
            )));
        };
        let res = cb
            .bind(self.py)
            .call1((self.game_state, who))
            .map_err(|e| self.err(e))?;
        if !res.is_instance_of::<PyBool>() {
            return Err(SymbolError::TypeError(format!(
                "bool callback {callback_name:?} must return bool"
            )));
        }
        res.extract::<bool>().map_err(|e| self.err(e))
    }

    fn eval_formula(
        &self,
        callback_name: &str,
        who: Option<&str>,
    ) -> Result<Rational, SymbolError> {
        let Some(cb) = self.callbacks.formula_cbs.get(callback_name) else {
            return Err(SymbolError::TypeError(format!(
                "missing formula callback {callback_name:?}"
            )));
        };
        let res = cb
            .bind(self.py)
            .call1((self.game_state, who))
            .map_err(|e| self.err(e))?;
        py_to_rational(self.py, &res).map_err(|e| self.err(e))
    }

    fn eval_value(
        &self,
        callback_name: &str,
        who: Option<&str>,
    ) -> Result<SymbolValue, SymbolError> {
        let Some(cb) = self.callbacks.value_cbs.get(callback_name) else {
            return Err(SymbolError::TypeError(format!(
                "missing value callback {callback_name:?}"
            )));
        };
        let res = cb
            .bind(self.py)
            .call1((self.game_state, who))
            .map_err(|e| self.err(e))?;
        py_to_symbol_value(self.py, &res).map_err(|e| self.err(e))
    }

    fn resolve_role(&self, callback_name: &str) -> Result<Option<String>, SymbolError> {
        let Some(cb) = self.callbacks.role_cbs.get(callback_name) else {
            return Err(SymbolError::TypeError(format!(
                "missing role callback {callback_name:?}"
            )));
        };
        let res = cb
            .bind(self.py)
            .call1((self.game_state,))
            .map_err(|e| self.err(e))?;
        if res.is_none() {
            return Ok(None);
        }
        if res.is_instance_of::<PyString>() {
            return Ok(Some(
                py_str_to_string(self.py, &res).map_err(|e| self.err(e))?,
            ));
        }
        Err(SymbolError::TypeError(format!(
            "role callback {callback_name:?} must return str or None"
        )))
    }
}

fn extract_path(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
    if obj.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(
            "field path must be a sequence of str, not bare str",
        ));
    }
    let mut out = Vec::new();
    for item in obj.try_iter()? {
        let item = item?;
        if !item.is_instance_of::<PyString>() {
            return Err(PyTypeError::new_err("field path segments must be str"));
        }
        out.push(py_str_to_string(py, &item)?);
    }
    Ok(out)
}

fn parse_role_source(py: Python<'_>, spec: &Bound<'_, PyAny>) -> PyResult<RoleSource> {
    let tup = spec
        .downcast::<PyTuple>()
        .map_err(|_| PyTypeError::new_err("role source spec must be a tuple"))?;
    if tup.is_empty() {
        return Err(PyValueError::new_err((
            "invalid_spec",
            "empty role source spec",
        )));
    }
    let tag_obj = tup.get_item(0)?;
    let tag: &str = tag_obj.extract()?;
    match tag {
        "explicit" => {
            if tup.len() != 1 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "explicit role source expects 1 element",
                )));
            }
            Ok(RoleSource::Explicit)
        }
        "global_field" => {
            if tup.len() != 2 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "global_field role source expects 2 elements",
                )));
            }
            Ok(RoleSource::GlobalField {
                path: extract_path(py, &tup.get_item(1)?)?,
            })
        }
        "index_field" => {
            if tup.len() != 2 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "index_field role source expects 2 elements",
                )));
            }
            Ok(RoleSource::IndexField {
                path: extract_path(py, &tup.get_item(1)?)?,
            })
        }
        "char_field" => {
            if tup.len() != 3 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "char_field role source expects 3 elements",
                )));
            }
            let from_role = tup.get_item(1)?.extract::<String>()?;
            let path = extract_path(py, &tup.get_item(2)?)?;
            Ok(RoleSource::CharField { from_role, path })
        }
        "callback" => {
            if tup.len() != 2 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "callback role source expects 2 elements",
                )));
            }
            Ok(RoleSource::Callback {
                callback_name: tup.get_item(1)?.extract::<String>()?,
            })
        }
        other => Err(PyValueError::new_err((
            "invalid_spec",
            format!("unknown role source tag {other:?}"),
        ))),
    }
}

fn parse_symbol_source(py: Python<'_>, spec: &Bound<'_, PyAny>) -> PyResult<SymbolSource> {
    let tup = spec
        .downcast::<PyTuple>()
        .map_err(|_| PyTypeError::new_err("symbol source spec must be a tuple"))?;
    if tup.is_empty() {
        return Err(PyValueError::new_err((
            "invalid_spec",
            "empty symbol source spec",
        )));
    }
    let tag_obj = tup.get_item(0)?;
    let tag: &str = tag_obj.extract()?;
    match tag {
        "const" => {
            if tup.len() != 2 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "const source expects 2 elements",
                )));
            }
            Ok(SymbolSource::Const(py_to_symbol_value(
                py,
                &tup.get_item(1)?,
            )?))
        }
        "char_data" => {
            if tup.len() != 2 && tup.len() != 3 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "char_data source expects 2 or 3 elements",
                )));
            }
            let path = extract_path(py, &tup.get_item(1)?)?;
            let default = if tup.len() == 3 {
                Some(py_to_symbol_value(py, &tup.get_item(2)?)?)
            } else {
                None
            };
            Ok(SymbolSource::CharData { path, default })
        }
        "char_action" => {
            if tup.len() != 2 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "char_action source expects 2 elements",
                )));
            }
            let field_obj = tup.get_item(1)?;
            let field_str: &str = field_obj.extract()?;
            let field = ActionField::parse(field_str).map_err(|e| symbol_err_to_py(e, None))?;
            Ok(SymbolSource::CharAction(field))
        }
        "global_data" => {
            if tup.len() != 2 && tup.len() != 3 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "global_data source expects 2 or 3 elements",
                )));
            }
            let path = extract_path(py, &tup.get_item(1)?)?;
            let default = if tup.len() == 3 {
                Some(py_to_symbol_value(py, &tup.get_item(2)?)?)
            } else {
                None
            };
            Ok(SymbolSource::GlobalData { path, default })
        }
        "index_data" => {
            if tup.len() != 2 && tup.len() != 3 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "index_data source expects 2 or 3 elements",
                )));
            }
            let path = extract_path(py, &tup.get_item(1)?)?;
            let default = if tup.len() == 3 {
                Some(py_to_symbol_value(py, &tup.get_item(2)?)?)
            } else {
                None
            };
            Ok(SymbolSource::IndexData { path, default })
        }
        "clock" => {
            if tup.len() != 1 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "clock source expects 1 element",
                )));
            }
            Ok(SymbolSource::Clock)
        }
        "bool_sub_expr" => {
            if tup.len() != 2 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "bool_sub_expr source expects 2 elements",
                )));
            }
            let item = tup.get_item(1)?;
            let expr = item
                .downcast::<PyRustBoolExpr>()
                .map_err(|_| PyTypeError::new_err("bool_sub_expr expects RustBoolExpr"))?;
            Ok(SymbolSource::BoolSubExpr(expr.get().inner.clone()))
        }
        "formula_sub_expr" => {
            if tup.len() != 2 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "formula_sub_expr source expects 2 elements",
                )));
            }
            let item = tup.get_item(1)?;
            let expr = item
                .downcast::<PyRustFormulaExpr>()
                .map_err(|_| PyTypeError::new_err("formula_sub_expr expects RustFormulaExpr"))?;
            Ok(SymbolSource::FormulaSubExpr(expr.get().inner.clone()))
        }
        "bool_callback" => {
            if tup.len() != 2 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "bool_callback source expects 2 elements",
                )));
            }
            Ok(SymbolSource::BoolCallback {
                callback_name: tup.get_item(1)?.extract::<String>()?,
            })
        }
        "formula_callback" => {
            if tup.len() != 2 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "formula_callback source expects 2 elements",
                )));
            }
            Ok(SymbolSource::FormulaCallback {
                callback_name: tup.get_item(1)?.extract::<String>()?,
            })
        }
        "value_callback" => {
            if tup.len() != 2 {
                return Err(PyValueError::new_err((
                    "invalid_spec",
                    "value_callback source expects 2 elements",
                )));
            }
            Ok(SymbolSource::ValueCallback {
                callback_name: tup.get_item(1)?.extract::<String>()?,
            })
        }
        other => Err(PyValueError::new_err((
            "invalid_spec",
            format!("unknown symbol source tag {other:?}"),
        ))),
    }
}

fn extract_fallbacks_map(
    py: Python<'_>,
    obj: Option<&Bound<'_, PyAny>>,
) -> PyResult<Option<HashMap<String, SymbolValue>>> {
    let Some(val) = obj else {
        return Ok(None);
    };
    if val.is_none() {
        return Ok(None);
    }
    let mut out = HashMap::new();
    if let Ok(dict) = val.downcast::<PyDict>() {
        out.reserve(dict.len());
        for (k, v) in dict.iter() {
            let name = k.extract::<String>()?;
            out.insert(name, py_to_symbol_value(py, &v)?);
        }
        return Ok(Some(out));
    }
    let items = val.call_method0("items")?;
    for pair in items.try_iter()? {
        let pair = pair?;
        let (k, v): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
        let name = k.extract::<String>()?;
        out.insert(name, py_to_symbol_value(py, &v)?);
    }
    Ok(Some(out))
}

fn extract_callback_map(obj: Option<&Bound<'_, PyAny>>) -> PyResult<HashMap<String, PyObject>> {
    let Some(val) = obj else {
        return Ok(HashMap::new());
    };
    if val.is_none() {
        return Ok(HashMap::new());
    }
    let mut out = HashMap::new();
    if let Ok(dict) = val.downcast::<PyDict>() {
        out.reserve(dict.len());
        for (k, v) in dict.iter() {
            let name = k.extract::<String>()?;
            if !v.is_callable() {
                return Err(PyTypeError::new_err(format!(
                    "callback {name:?} must be callable"
                )));
            }
            out.insert(name, v.unbind());
        }
        return Ok(out);
    }
    let items = val.call_method0("items")?;
    for pair in items.try_iter()? {
        let pair = pair?;
        let (k, v): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
        let name = k.extract::<String>()?;
        if !v.is_callable() {
            return Err(PyTypeError::new_err(format!(
                "callback {name:?} must be callable"
            )));
        }
        out.insert(name, v.unbind());
    }
    Ok(out)
}

fn parse_role_pair(
    py: Python<'_>,
    k: &Bound<'_, PyAny>,
    v: &Bound<'_, PyAny>,
) -> PyResult<(String, Option<String>)> {
    let role_name = k.extract::<String>()?;
    let who_opt = if v.is_none() {
        None
    } else if v.is_instance_of::<PyString>() {
        Some(py_str_to_string(py, v)?)
    } else {
        return Err(PyTypeError::new_err(format!(
            "role {role_name:?} binding must be str or None"
        )));
    };
    Ok((role_name, who_opt))
}

fn extract_roles_map(
    py: Python<'_>,
    obj: Option<&Bound<'_, PyAny>>,
) -> PyResult<HashMap<String, Option<String>>> {
    let Some(val) = obj else {
        return Ok(HashMap::new());
    };
    if val.is_none() {
        return Ok(HashMap::new());
    }
    let mut out = HashMap::new();
    if let Ok(dict) = val.downcast::<PyDict>() {
        out.reserve(dict.len());
        for (k, v) in dict.iter() {
            let (role_name, who_opt) = parse_role_pair(py, &k, &v)?;
            out.insert(role_name, who_opt);
        }
        return Ok(out);
    }
    let items = val.call_method0("items")?;
    for pair in items.try_iter()? {
        let pair = pair?;
        let (k, v): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
        let (role_name, who_opt) = parse_role_pair(py, &k, &v)?;
        out.insert(role_name, who_opt);
    }
    Ok(out)
}

#[pyclass(frozen, name = "RustSymbolEngine")]
pub(crate) struct PyRustSymbolEngine {
    engine: Arc<CompiledSymbolEngine>,
    callbacks: Arc<PyCallbacks>,
}

#[pymethods]
impl PyRustSymbolEngine {
    #[new]
    #[pyo3(signature = (
        manifest_decls=None,
        roles=None,
        symbols=None,
        fallbacks=None,
        unions=None,
        adjusters=None,
        bool_callbacks=None,
        formula_callbacks=None,
        value_callbacks=None,
        role_callbacks=None
    ))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        py: Python<'_>,
        manifest_decls: Option<&Bound<'_, PyAny>>,
        roles: Option<&Bound<'_, PyAny>>,
        symbols: Option<&Bound<'_, PyAny>>,
        fallbacks: Option<&Bound<'_, PyAny>>,
        unions: Option<&Bound<'_, PyAny>>,
        adjusters: Option<&Bound<'_, PyAny>>,
        bool_callbacks: Option<&Bound<'_, PyAny>>,
        formula_callbacks: Option<&Bound<'_, PyAny>>,
        value_callbacks: Option<&Bound<'_, PyAny>>,
        role_callbacks: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Self> {
        let mut builder = SymbolRegistryBuilder::new();

        if let Some(decls) = manifest_decls {
            if !decls.is_none() {
                for item in decls.try_iter()? {
                    let item = item?;
                    let tup = item.downcast::<PyTuple>().map_err(|_| {
                        PyTypeError::new_err("manifest_decls entries must be 5-tuples")
                    })?;
                    if tup.len() != 5 {
                        return Err(PyValueError::new_err((
                            "invalid_spec",
                            "manifest_decls entries must be (name, plugin_id, enabled, absent_value, scope)",
                        )));
                    }
                    let name = tup.get_item(0)?.extract::<String>()?;
                    let plugin_id = tup.get_item(1)?.extract::<String>()?;
                    let enabled_obj = tup.get_item(2)?;
                    if !enabled_obj.is_instance_of::<PyBool>() {
                        return Err(PyTypeError::new_err("manifest enabled must be bool"));
                    }
                    let enabled = enabled_obj.extract::<bool>()?;
                    let absent_value = py_to_symbol_value(py, &tup.get_item(3)?)?;
                    let scope_obj = tup.get_item(4)?;
                    let scope = if scope_obj.is_none() {
                        None
                    } else {
                        let s: &str = scope_obj.extract()?;
                        Some(SymbolScope::parse(s).map_err(|e| symbol_err_to_py(e, None))?)
                    };
                    builder
                        .add_manifest_decl(
                            name,
                            ManifestSymbolDecl {
                                plugin_id,
                                enabled,
                                absent_value,
                                scope,
                            },
                        )
                        .map_err(|e| symbol_err_to_py(e, None))?;
                }
            }
        }

        if let Some(role_specs) = roles {
            if !role_specs.is_none() {
                for item in role_specs.try_iter()? {
                    let item = item?;
                    let tup = item
                        .downcast::<PyTuple>()
                        .map_err(|_| PyTypeError::new_err("roles entries must be 3-tuples"))?;
                    if tup.len() != 3 {
                        return Err(PyValueError::new_err((
                            "invalid_spec",
                            "roles entries must be (name, source_spec, allow_missing)",
                        )));
                    }
                    let name = tup.get_item(0)?.extract::<String>()?;
                    let source = parse_role_source(py, &tup.get_item(1)?)?;
                    let am_obj = tup.get_item(2)?;
                    if !am_obj.is_instance_of::<PyBool>() {
                        return Err(PyTypeError::new_err("allow_missing must be bool"));
                    }
                    let allow_missing = am_obj.extract::<bool>()?;
                    builder
                        .register_role(RoleSlotSpec {
                            name,
                            source,
                            allow_missing,
                        })
                        .map_err(|e| symbol_err_to_py(e, None))?;
                }
            }
        }

        if let Some(sym_specs) = symbols {
            if !sym_specs.is_none() {
                for item in sym_specs.try_iter()? {
                    let item = item?;
                    let tup = item
                        .downcast::<PyTuple>()
                        .map_err(|_| PyTypeError::new_err("symbols entries must be 6-tuples"))?;
                    if tup.len() != 6 {
                        return Err(PyValueError::new_err((
                            "invalid_spec",
                            "symbols entries must be (name, kind, scope, absent_value, source_spec, owner_plugin)",
                        )));
                    }
                    let name = tup.get_item(0)?.extract::<String>()?;
                    let kind_obj = tup.get_item(1)?;
                    let kind_str: &str = kind_obj.extract()?;
                    let kind =
                        SymbolKind::parse(kind_str).map_err(|e| symbol_err_to_py(e, None))?;
                    let scope_obj = tup.get_item(2)?;
                    let scope_str: &str = scope_obj.extract()?;
                    let scope =
                        SymbolScope::parse(scope_str).map_err(|e| symbol_err_to_py(e, None))?;
                    let absent_value = py_to_symbol_value(py, &tup.get_item(3)?)?;
                    let source = parse_symbol_source(py, &tup.get_item(4)?)?;
                    let owner_obj = tup.get_item(5)?;
                    let owner_plugin = if owner_obj.is_none() {
                        None
                    } else {
                        Some(owner_obj.extract::<String>()?)
                    };
                    builder
                        .register_symbol(SymbolDef {
                            name,
                            kind,
                            scope,
                            absent_value,
                            source,
                            owner_plugin,
                        })
                        .map_err(|e| symbol_err_to_py(e, None))?;
                }
            }
        }

        if let Some(fb_map) = extract_fallbacks_map(py, fallbacks)? {
            for (name, val) in fb_map {
                builder
                    .declare_fallback(name, val)
                    .map_err(|e| symbol_err_to_py(e, None))?;
            }
        }

        if let Some(union_specs) = unions {
            if !union_specs.is_none() {
                for item in union_specs.try_iter()? {
                    let item = item?;
                    let tup = item
                        .downcast::<PyTuple>()
                        .map_err(|_| PyTypeError::new_err("unions entries must be 2-tuples"))?;
                    if tup.len() != 2 {
                        return Err(PyValueError::new_err((
                            "invalid_spec",
                            "unions entries must be (name, clauses)",
                        )));
                    }
                    let name = tup.get_item(0)?.extract::<String>()?;
                    builder
                        .declare_union(name.clone())
                        .map_err(|e| symbol_err_to_py(e, None))?;
                    let clauses = tup.get_item(1)?;
                    for clause in clauses.try_iter()? {
                        let clause = clause?;
                        let ctup = clause.downcast::<PyTuple>().map_err(|_| {
                            PyTypeError::new_err("union clause entries must be 3-tuples")
                        })?;
                        if ctup.len() != 3 {
                            return Err(PyValueError::new_err((
                                "invalid_spec",
                                "union clause must be (expr, priority, plugin_id)",
                            )));
                        }
                        let expr_obj = ctup.get_item(0)?;
                        let expr = expr_obj.downcast::<PyRustBoolExpr>().map_err(|_| {
                            PyTypeError::new_err("union clause expr must be RustBoolExpr")
                        })?;
                        let prio_obj = ctup.get_item(1)?;
                        if prio_obj.is_instance_of::<PyBool>() {
                            return Err(PyTypeError::new_err("union priority must be int"));
                        }
                        let priority = prio_obj.extract::<i64>()?;
                        let pid_obj = ctup.get_item(2)?;
                        let plugin_id = if pid_obj.is_none() {
                            None
                        } else {
                            Some(pid_obj.extract::<String>()?)
                        };
                        builder
                            .contribute_union(
                                name.clone(),
                                expr.get().inner.clone(),
                                priority,
                                plugin_id,
                            )
                            .map_err(|e| symbol_err_to_py(e, None))?;
                    }
                }
            }
        }

        if let Some(adj_specs) = adjusters {
            if !adj_specs.is_none() {
                for item in adj_specs.try_iter()? {
                    let item = item?;
                    let tup = item
                        .downcast::<PyTuple>()
                        .map_err(|_| PyTypeError::new_err("adjusters entries must be 3-tuples"))?;
                    if tup.len() != 3 {
                        return Err(PyValueError::new_err((
                            "invalid_spec",
                            "adjusters entries must be (name, declared_mode, terms)",
                        )));
                    }
                    let name = tup.get_item(0)?.extract::<String>()?;
                    let mode_obj = tup.get_item(1)?;
                    if !mode_obj.is_none() {
                        let m_str: &str = mode_obj.extract()?;
                        let mode =
                            AdjusterMode::parse(m_str).map_err(|e| symbol_err_to_py(e, None))?;
                        builder
                            .declare_adjuster(name.clone(), mode)
                            .map_err(|e| symbol_err_to_py(e, None))?;
                    }
                    let terms = tup.get_item(2)?;
                    for term in terms.try_iter()? {
                        let term = term?;
                        let ttup = term.downcast::<PyTuple>().map_err(|_| {
                            PyTypeError::new_err("adjuster term entries must be 4-tuples")
                        })?;
                        if ttup.len() != 4 {
                            return Err(PyValueError::new_err((
                                "invalid_spec",
                                "adjuster term must be (expr, mode, priority, plugin_id)",
                            )));
                        }
                        let expr_obj = ttup.get_item(0)?;
                        let expr = expr_obj.downcast::<PyRustFormulaExpr>().map_err(|_| {
                            PyTypeError::new_err("adjuster term expr must be RustFormulaExpr")
                        })?;
                        let tmode_obj = ttup.get_item(1)?;
                        let term_mode = if tmode_obj.is_none() {
                            None
                        } else {
                            let ms: &str = tmode_obj.extract()?;
                            Some(AdjusterMode::parse(ms).map_err(|e| symbol_err_to_py(e, None))?)
                        };
                        let prio_obj = ttup.get_item(2)?;
                        if prio_obj.is_instance_of::<PyBool>() {
                            return Err(PyTypeError::new_err("adjuster priority must be int"));
                        }
                        let priority = prio_obj.extract::<i64>()?;
                        let pid_obj = ttup.get_item(3)?;
                        let plugin_id = if pid_obj.is_none() {
                            None
                        } else {
                            Some(pid_obj.extract::<String>()?)
                        };
                        builder
                            .contribute_adjuster(
                                name.clone(),
                                expr.get().inner.clone(),
                                term_mode,
                                priority,
                                plugin_id,
                            )
                            .map_err(|e| symbol_err_to_py(e, None))?;
                    }
                }
            }
        }

        let callbacks = PyCallbacks {
            bool_cbs: extract_callback_map(bool_callbacks)?,
            formula_cbs: extract_callback_map(formula_callbacks)?,
            value_cbs: extract_callback_map(value_callbacks)?,
            role_cbs: extract_callback_map(role_callbacks)?,
        };

        let compiled = builder.compile().map_err(|e| symbol_err_to_py(e, None))?;
        Ok(Self {
            engine: Arc::new(compiled),
            callbacks: Arc::new(callbacks),
        })
    }

    #[pyo3(signature = (expr, fallbacks=None))]
    fn fold_bool(
        &self,
        py: Python<'_>,
        expr: &PyRustBoolExpr,
        fallbacks: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<(PyObject, Py<PyRustBoolExpr>)> {
        let fb = extract_fallbacks_map(py, fallbacks)?;
        let folded = self
            .engine
            .fold_bool(&expr.inner, fb.as_ref())
            .map_err(|e| symbol_err_to_py(e, None))?;
        let spec = bool_expr_to_spec(py, &folded)?;
        let rust_expr = Py::new(py, PyRustBoolExpr { inner: folded })?;
        Ok((spec, rust_expr))
    }

    #[pyo3(signature = (expr, fallbacks=None))]
    fn fold_formula(
        &self,
        py: Python<'_>,
        expr: &PyRustFormulaExpr,
        fallbacks: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<(PyObject, Py<PyRustFormulaExpr>)> {
        let fb = extract_fallbacks_map(py, fallbacks)?;
        let folded = self
            .engine
            .fold_formula(&expr.inner, fb.as_ref())
            .map_err(|e| symbol_err_to_py(e, None))?;
        let spec = formula_expr_to_spec(py, &folded)?;
        let rust_expr = Py::new(py, PyRustFormulaExpr { inner: folded })?;
        Ok((spec, rust_expr))
    }

    #[pyo3(signature = (name, fallbacks=None))]
    fn compile_union(
        &self,
        py: Python<'_>,
        name: &str,
        fallbacks: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<(PyObject, Py<PyRustBoolExpr>)> {
        let fb = extract_fallbacks_map(py, fallbacks)?;
        let folded = self
            .engine
            .compile_union(name, fb.as_ref())
            .map_err(|e| symbol_err_to_py(e, None))?;
        let spec = bool_expr_to_spec(py, &folded)?;
        let rust_expr = Py::new(py, PyRustBoolExpr { inner: folded })?;
        Ok((spec, rust_expr))
    }

    #[pyo3(signature = (name, mode=None, fallbacks=None))]
    fn compile_adjuster(
        &self,
        py: Python<'_>,
        name: &str,
        mode: Option<&str>,
        fallbacks: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<(PyObject, Py<PyRustFormulaExpr>)> {
        let parsed_mode = match mode {
            Some(m) => Some(AdjusterMode::parse(m).map_err(|e| symbol_err_to_py(e, None))?),
            None => None,
        };
        let fb = extract_fallbacks_map(py, fallbacks)?;
        let folded = self
            .engine
            .compile_adjuster(name, parsed_mode, fb.as_ref())
            .map_err(|e| symbol_err_to_py(e, None))?;
        let spec = formula_expr_to_spec(py, &folded)?;
        let rust_expr = Py::new(py, PyRustFormulaExpr { inner: folded })?;
        Ok((spec, rust_expr))
    }

    #[pyo3(signature = (game_state, roles=None))]
    fn query(
        &self,
        py: Python<'_>,
        game_state: PyObject,
        roles: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<PyRustSymbolQuery> {
        let explicit_roles = extract_roles_map(py, roles)?;
        self.engine
            .validate_explicit_roles(&explicit_roles)
            .map_err(|e| symbol_err_to_py(e, None))?;
        Ok(PyRustSymbolQuery {
            engine: self.engine.clone(),
            game_state,
            callbacks: self.callbacks.clone(),
            explicit_roles,
            memo: RefCell::new(EvalMemo::new()),
        })
    }
}

#[pyclass(unsendable, name = "RustSymbolQuery")]
pub(crate) struct PyRustSymbolQuery {
    engine: Arc<CompiledSymbolEngine>,
    game_state: PyObject,
    callbacks: Arc<PyCallbacks>,
    explicit_roles: HashMap<String, Option<String>>,
    memo: RefCell<EvalMemo>,
}

impl PyRustSymbolQuery {
    fn run_with_session<T>(
        &self,
        py: Python<'_>,
        f: impl FnOnce(&EvalSession<'_, '_, PyStateSnapshot<'_, '_>, PyCallbackHost<'_, '_>>) -> Result<T, SymbolError>,
    ) -> PyResult<T> {
        let gs = self.game_state.bind(py);
        let last_err = RefCell::new(None);
        let snapshot = PyStateSnapshot::new(py, gs, &last_err);
        let cb_host = PyCallbackHost {
            py,
            game_state: gs,
            callbacks: &self.callbacks,
            last_err: &last_err,
        };
        let session = EvalSession::with_memo(
            &self.engine,
            &snapshot,
            &cb_host,
            &self.explicit_roles,
            &self.memo,
        );
        f(&session).map_err(|e| symbol_err_to_py(e, last_err.into_inner()))
    }
}

#[pymethods]
impl PyRustSymbolQuery {
    fn eval_bool(&self, py: Python<'_>, expr: &PyRustBoolExpr) -> PyResult<bool> {
        self.run_with_session(py, |sess| sess.eval_bool(&expr.inner))
    }

    fn eval_formula(&self, py: Python<'_>, expr: &PyRustFormulaExpr) -> PyResult<PyObject> {
        let r = self.run_with_session(py, |sess| sess.eval_formula(&expr.inner))?;
        rational_to_py(py, &r)
    }

    fn resolve(&self, py: Python<'_>, symbol_ref: &str) -> PyResult<PyObject> {
        let val = self.run_with_session(py, |sess| sess.resolve(symbol_ref))?;
        symbol_value_to_py(py, &val)
    }

    fn resolve_bool(&self, py: Python<'_>, symbol_ref: &str) -> PyResult<bool> {
        self.run_with_session(py, |sess| sess.resolve_bool(symbol_ref))
    }

    fn resolve_number(&self, py: Python<'_>, symbol_ref: &str) -> PyResult<PyObject> {
        let r = self.run_with_session(py, |sess| sess.resolve_number(symbol_ref))?;
        rational_to_py(py, &r)
    }

    fn resolve_role(&self, py: Python<'_>, role: &str) -> PyResult<Option<String>> {
        self.run_with_session(py, |sess| sess.resolve_role(role))
    }

    fn eval_union(&self, py: Python<'_>, name: &str) -> PyResult<bool> {
        self.run_with_session(py, |sess| sess.eval_union(name))
    }

    fn eval_adjuster(&self, py: Python<'_>, name: &str) -> PyResult<PyObject> {
        let r = self.run_with_session(py, |sess| sess.eval_adjuster(name))?;
        rational_to_py(py, &r)
    }

    fn stats(&self) -> (usize, usize, usize, usize) {
        let s = self.memo.borrow().stats;
        (
            s.cache_hits,
            s.cache_misses,
            s.callback_calls,
            s.role_resolutions,
        )
    }

    fn callback_counts(&self) -> HashMap<String, usize> {
        self.memo.borrow().callback_counts.clone()
    }
}

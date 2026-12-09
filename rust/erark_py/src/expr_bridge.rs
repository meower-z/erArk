use std::cell::RefCell;
use std::collections::{BTreeSet, HashMap, HashSet};
use std::str::FromStr;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, RwLock};

use erark_core::{
    Action, ChangePayload, Effect, IntVal, PersistentMap, Rational as CoreRational, Value,
};
use expr::{
    ActionField, AdjusterMode, BigInt, BoolExpr, CallbackHost, CmpOp, CompiledChangeRule,
    CompiledSymbolEngine, EvalCache, EvalMemo, EvalSession, ExprContext, ExprError,
    ExtractedCondition, FastCoerced, FormulaExpr, MAX_EXPR_DEPTH, ManifestSymbolDecl, Rational,
    RoleSlotSpec, RoleSource, RoundMode, RuleMode, RuleScope, ScalarValue, StateSnapshot,
    SymbolDef, SymbolError, SymbolKind, SymbolRegistryBuilder, SymbolScope, SymbolSource,
    SymbolValue,
};
use pyo3::exceptions::{
    PyAttributeError, PyRuntimeError, PyTypeError, PyValueError, PyZeroDivisionError,
};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{
    PyBool, PyDict, PyFloat, PyFrozenSet, PyInt, PyList, PySet, PyString, PyTuple,
};

use crate::commit_batch::{PyNativeEffectBatch, RustCommitBatch};
use crate::engine_bridge::{NativeBatchRuleFn, PyKernelEngine, native_callback_registry};
use crate::state_bridge::{PyRustAction, PyRustCharacter, PyRustGameState};
use crate::{
    PyPersistentMap, builtins_int, fraction_type, int_dunder_int, missing_sentinel, py_to_value,
    str_dunder_str, value_to_py,
};

fn expr_err_to_py(err: ExprError, py_err: Option<PyErr>) -> PyErr {
    if let Some(orig) = py_err {
        return orig;
    }
    match err {
        ExprError::DivisionByZero | ExprError::ZeroDenominator => {
            PyZeroDivisionError::new_err(err.to_string())
        }
        ExprError::MaxDepthExceeded { .. }
        | ExprError::EmptyVariadic(_)
        | ExprError::InvalidBounds => PyValueError::new_err(err.to_string()),
        ExprError::MissingAttr(name) => PyAttributeError::new_err(name),
        ExprError::MissingCallback(msg) | ExprError::TypeError(msg) => PyTypeError::new_err(msg),
        ExprError::ExternalError(msg) => PyRuntimeError::new_err(msg),
    }
}

fn py_int_to_bigint(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<BigInt> {
    if let Ok(small) = obj.extract::<i64>() {
        return Ok(BigInt::from(small));
    }
    let exact_int = if obj.is_exact_instance_of::<PyInt>() {
        obj.clone()
    } else {
        int_dunder_int(py)?.call1((obj,))?
    };
    let text = exact_int.str()?.extract::<String>()?;
    BigInt::from_str(&text)
        .map_err(|e| PyValueError::new_err(format!("invalid integer {text:?}: {e}")))
}

fn py_str_to_string(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<String> {
    if obj.is_exact_instance_of::<PyString>() {
        return obj.extract::<String>();
    }
    let raw = str_dunder_str(py)?.call1((obj,))?;
    raw.extract::<String>()
}

fn py_to_scalar_strict(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<ScalarValue> {
    if obj.is_none() {
        return Ok(ScalarValue::Null);
    }
    if obj.is_instance_of::<PyBool>() {
        return Ok(ScalarValue::Bool(obj.extract::<bool>()?));
    }
    if obj.is_instance_of::<PyInt>() {
        return Ok(ScalarValue::Int(py_int_to_bigint(py, obj)?));
    }
    if obj.is_instance_of::<PyString>() {
        return Ok(ScalarValue::Str(py_str_to_string(py, obj)?));
    }
    Err(PyTypeError::new_err(format!(
        "expected scalar value (None, bool, int, or str), got {}",
        obj.get_type().name()?
    )))
}

fn getattr_optional<'py>(
    obj: &Bound<'py, PyAny>,
    name: &str,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    match obj.getattr(name) {
        Ok(val) => Ok(Some(val)),
        Err(err) if err.is_instance_of::<PyAttributeError>(obj.py()) => Ok(None),
        Err(err) => Err(err),
    }
}

fn py_to_scalar_optional(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Option<ScalarValue>> {
    if obj.is_none() {
        return Ok(Some(ScalarValue::Null));
    }
    if obj.is_exact_instance_of::<PyBool>() {
        return Ok(Some(ScalarValue::Bool(obj.extract::<bool>()?)));
    }
    if obj.is_exact_instance_of::<PyInt>() {
        return Ok(Some(ScalarValue::Int(py_int_to_bigint(py, obj)?)));
    }
    if obj.is_exact_instance_of::<PyString>() {
        return Ok(Some(ScalarValue::Str(obj.extract::<String>()?)));
    }
    Ok(None)
}

fn scalar_to_py(py: Python<'_>, val: &ScalarValue) -> PyResult<PyObject> {
    match val {
        ScalarValue::Null => Ok(py.None()),
        ScalarValue::Bool(b) => Ok(PyBool::new(py, *b).to_owned().into_any().unbind()),
        ScalarValue::Int(big) => bigint_to_py(py, big),
        ScalarValue::Str(s) => Ok(PyString::new(py, s).into_any().unbind()),
    }
}

fn bigint_to_py(py: Python<'_>, big: &BigInt) -> PyResult<PyObject> {
    if let Ok(small) = i64::try_from(big) {
        return Ok(small.into_pyobject(py)?.into_any().unbind());
    }
    Ok(builtins_int(py)?.call1((big.to_string(),))?.unbind())
}

fn py_to_rational(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Rational> {
    if obj.is_instance_of::<PyBool>() {
        return Err(PyTypeError::new_err(
            "formula numeric value must be exact int or Fraction, not bool",
        ));
    }
    if obj.is_instance_of::<PyInt>() {
        if let Ok(small) = obj.extract::<i64>() {
            return Ok(Rational::from_i64(small));
        }
        return Ok(Rational::from_bigint(py_int_to_bigint(py, obj)?));
    }
    let frac_cls = fraction_type(py)?;
    if obj.is_instance(frac_cls)? {
        let num_obj = obj.getattr(intern!(py, "numerator"))?;
        let den_obj = obj.getattr(intern!(py, "denominator"))?;
        if let (Ok(n), Ok(d)) = (num_obj.extract::<i64>(), den_obj.extract::<i64>()) {
            return Rational::from_i128_parts(n as i128, d as i128)
                .map_err(|e| expr_err_to_py(e, None));
        }
        let num = py_int_to_bigint(py, &num_obj)?;
        let den = py_int_to_bigint(py, &den_obj)?;
        return Rational::from_ratio(num, den).map_err(|e| expr_err_to_py(e, None));
    }
    Err(PyTypeError::new_err(format!(
        "formula numeric value must be exact int or Fraction, got {}",
        obj.get_type().name()?
    )))
}

fn rational_to_py(py: Python<'_>, r: &Rational) -> PyResult<PyObject> {
    let cls = fraction_type(py)?;
    if let Some((n, d)) = r.to_small_pair() {
        return Ok(cls.call1((n, d))?.unbind());
    }
    let py_n = bigint_to_py(py, &r.numer_bigint())?;
    let py_d = bigint_to_py(py, &r.denom_bigint())?;
    Ok(cls.call1((py_n, py_d))?.unbind())
}

fn parse_formula_spec(
    py: Python<'_>,
    spec: &Bound<'_, PyAny>,
    depth: usize,
) -> PyResult<FormulaExpr> {
    if depth > MAX_EXPR_DEPTH {
        return Err(expr_err_to_py(
            ExprError::MaxDepthExceeded {
                max: MAX_EXPR_DEPTH,
            },
            None,
        ));
    }
    let tup = spec
        .downcast::<PyTuple>()
        .map_err(|_| PyTypeError::new_err("formula spec must be a tuple"))?;
    if tup.is_empty() {
        return Err(PyValueError::new_err("empty formula spec"));
    }
    let tag_obj = tup.get_item(0)?;
    let tag: &str = tag_obj.extract()?;
    match tag {
        "const" => {
            if tup.len() == 2 {
                let r = py_to_rational(py, &tup.get_item(1)?)?;
                Ok(FormulaExpr::Const(r))
            } else if tup.len() == 3 {
                let num_obj = tup.get_item(1)?;
                let den_obj = tup.get_item(2)?;
                if num_obj.is_instance_of::<PyBool>() || den_obj.is_instance_of::<PyBool>() {
                    return Err(PyTypeError::new_err(
                        "rational numerator and denominator must be int, not bool",
                    ));
                }
                if !num_obj.is_instance_of::<PyInt>() || !den_obj.is_instance_of::<PyInt>() {
                    return Err(PyTypeError::new_err(
                        "rational numerator and denominator must be int",
                    ));
                }
                let num = py_int_to_bigint(py, &num_obj)?;
                let den = py_int_to_bigint(py, &den_obj)?;
                let r = Rational::from_ratio(num, den).map_err(|e| expr_err_to_py(e, None))?;
                Ok(FormulaExpr::Const(r))
            } else {
                Err(PyValueError::new_err("const formula spec expects 2 or 3 elements"))
            }
        }
        "attr" => {
            ensure_arity(tup, 2, "attr")?;
            Ok(FormulaExpr::Attr(tup.get_item(1)?.extract::<String>()?))
        }
        "callback" => {
            ensure_arity(tup, 2, "callback")?;
            Ok(FormulaExpr::Callback(tup.get_item(1)?.extract::<String>()?))
        }
        "neg" => {
            ensure_arity(tup, 2, "neg")?;
            Ok(FormulaExpr::Neg(Box::new(parse_formula_spec(
                py,
                &tup.get_item(1)?,
                depth + 1,
            )?)))
        }
        "abs" => {
            ensure_arity(tup, 2, "abs")?;
            Ok(FormulaExpr::Abs(Box::new(parse_formula_spec(
                py,
                &tup.get_item(1)?,
                depth + 1,
            )?)))
        }
        "floor" => {
            ensure_arity(tup, 2, "floor")?;
            Ok(FormulaExpr::Floor(Box::new(parse_formula_spec(
                py,
                &tup.get_item(1)?,
                depth + 1,
            )?)))
        }
        "trunc" => {
            ensure_arity(tup, 2, "trunc")?;
            Ok(FormulaExpr::Trunc(Box::new(parse_formula_spec(
                py,
                &tup.get_item(1)?,
                depth + 1,
            )?)))
        }
        "jitter" => {
            ensure_arity(tup, 5, "jitter")?;
            let base = Box::new(parse_formula_spec(py, &tup.get_item(1)?, depth + 1)?);
            let low_obj = tup.get_item(2)?;
            let high_obj = tup.get_item(3)?;
            if low_obj.is_instance_of::<PyBool>() || high_obj.is_instance_of::<PyBool>() {
                return Err(PyTypeError::new_err(
                    "jitter low and high bounds must be int, not bool",
                ));
            }
            if !low_obj.is_instance_of::<PyInt>() || !high_obj.is_instance_of::<PyInt>() {
                return Err(PyTypeError::new_err(
                    "jitter low and high bounds must be int",
                ));
            }
            let low: i64 = low_obj.extract()?;
            let high: i64 = high_obj.extract()?;
            if low > high {
                return Err(expr_err_to_py(ExprError::InvalidBounds, None));
            }
            let salt: String = tup.get_item(4)?.extract()?;
            Ok(FormulaExpr::Jitter {
                base,
                low,
                high,
                salt,
            })
        }
        "map_attr" => {
            if tup.len() != 4 && tup.len() != 5 {
                return Err(PyValueError::new_err(
                    "map_attr formula spec expects 4 or 5 elements",
                ));
            }
            let root_attr: String = tup.get_item(1)?.extract()?;
            let path = parse_non_empty_str_path(&tup.get_item(2)?, "map_attr")?;
            let default = if tup.len() == 4 {
                py_to_rational(py, &tup.get_item(3)?)?
            } else {
                let num_obj = tup.get_item(3)?;
                let den_obj = tup.get_item(4)?;
                if num_obj.is_instance_of::<PyBool>() || den_obj.is_instance_of::<PyBool>() {
                    return Err(PyTypeError::new_err(
                        "rational numerator and denominator must be int, not bool",
                    ));
                }
                if !num_obj.is_instance_of::<PyInt>() || !den_obj.is_instance_of::<PyInt>() {
                    return Err(PyTypeError::new_err(
                        "rational numerator and denominator must be int",
                    ));
                }
                let num = py_int_to_bigint(py, &num_obj)?;
                let den = py_int_to_bigint(py, &den_obj)?;
                Rational::from_ratio(num, den).map_err(|e| expr_err_to_py(e, None))?
            };
            Ok(FormulaExpr::MapAttr {
                root_attr,
                path,
                default,
            })
        }
        "add" => {
            ensure_arity(tup, 2, "add")?;
            Ok(FormulaExpr::Add(parse_formula_list(
                py,
                &tup.get_item(1)?,
                depth + 1,
            )?))
        }
        "sub" => {
            ensure_arity(tup, 3, "sub")?;
            Ok(FormulaExpr::Sub(
                Box::new(parse_formula_spec(py, &tup.get_item(1)?, depth + 1)?),
                Box::new(parse_formula_spec(py, &tup.get_item(2)?, depth + 1)?),
            ))
        }
        "mul" => {
            ensure_arity(tup, 2, "mul")?;
            Ok(FormulaExpr::Mul(parse_formula_list(
                py,
                &tup.get_item(1)?,
                depth + 1,
            )?))
        }
        "div" => {
            ensure_arity(tup, 3, "div")?;
            Ok(FormulaExpr::Div(
                Box::new(parse_formula_spec(py, &tup.get_item(1)?, depth + 1)?),
                Box::new(parse_formula_spec(py, &tup.get_item(2)?, depth + 1)?),
            ))
        }
        "min" => {
            ensure_arity(tup, 2, "min")?;
            Ok(FormulaExpr::Min(parse_formula_list(
                py,
                &tup.get_item(1)?,
                depth + 1,
            )?))
        }
        "max" => {
            ensure_arity(tup, 2, "max")?;
            Ok(FormulaExpr::Max(parse_formula_list(
                py,
                &tup.get_item(1)?,
                depth + 1,
            )?))
        }
        "clamp" => {
            ensure_arity(tup, 4, "clamp")?;
            Ok(FormulaExpr::Clamp {
                value: Box::new(parse_formula_spec(py, &tup.get_item(1)?, depth + 1)?),
                lo: Box::new(parse_formula_spec(py, &tup.get_item(2)?, depth + 1)?),
                hi: Box::new(parse_formula_spec(py, &tup.get_item(3)?, depth + 1)?),
            })
        }
        "if_else" => {
            ensure_arity(tup, 4, "if_else")?;
            Ok(FormulaExpr::IfElse {
                cond: Box::new(parse_bool_spec(py, &tup.get_item(1)?, depth + 1)?),
                then_expr: Box::new(parse_formula_spec(py, &tup.get_item(2)?, depth + 1)?),
                else_expr: Box::new(parse_formula_spec(py, &tup.get_item(3)?, depth + 1)?),
            })
        }
        other => Err(PyValueError::new_err(format!(
            "unknown formula expression tag {other:?}"
        ))),
    }
}

fn parse_formula_list(
    py: Python<'_>,
    seq: &Bound<'_, PyAny>,
    depth: usize,
) -> PyResult<Vec<FormulaExpr>> {
    let mut out = Vec::new();
    if let Ok(tup) = seq.downcast::<PyTuple>() {
        out.reserve(tup.len());
        for item in tup.iter() {
            out.push(parse_formula_spec(py, &item, depth)?);
        }
        return Ok(out);
    }
    if let Ok(list) = seq.downcast::<PyList>() {
        out.reserve(list.len());
        for item in list.iter() {
            out.push(parse_formula_spec(py, &item, depth)?);
        }
        return Ok(out);
    }
    Err(PyTypeError::new_err(
        "variadic formula operands must be a tuple or list",
    ))
}

fn parse_bool_spec(py: Python<'_>, spec: &Bound<'_, PyAny>, depth: usize) -> PyResult<BoolExpr> {
    if depth > MAX_EXPR_DEPTH {
        return Err(expr_err_to_py(
            ExprError::MaxDepthExceeded {
                max: MAX_EXPR_DEPTH,
            },
            None,
        ));
    }
    let tup = spec
        .downcast::<PyTuple>()
        .map_err(|_| PyTypeError::new_err("bool spec must be a tuple"))?;
    if tup.is_empty() {
        return Err(PyValueError::new_err("empty bool spec"));
    }
    let tag_obj = tup.get_item(0)?;
    let tag: &str = tag_obj.extract()?;
    match tag {
        "const" => {
            ensure_arity(tup, 2, "const")?;
            let val = tup.get_item(1)?;
            if !val.is_instance_of::<PyBool>() {
                return Err(PyTypeError::new_err("bool const requires a bool value"));
            }
            Ok(BoolExpr::Const(val.extract::<bool>()?))
        }
        "not" => {
            ensure_arity(tup, 2, "not")?;
            Ok(BoolExpr::Not(Box::new(parse_bool_spec(
                py,
                &tup.get_item(1)?,
                depth + 1,
            )?)))
        }
        "and" => {
            ensure_arity(tup, 2, "and")?;
            Ok(BoolExpr::And(parse_bool_list(
                py,
                &tup.get_item(1)?,
                depth + 1,
            )?))
        }
        "or" => {
            ensure_arity(tup, 2, "or")?;
            Ok(BoolExpr::Or(parse_bool_list(
                py,
                &tup.get_item(1)?,
                depth + 1,
            )?))
        }
        "cmp" => {
            ensure_arity(tup, 4, "cmp")?;
            let raw_op_obj = tup.get_item(1)?;
            let raw_op: &str = raw_op_obj.extract()?;
            let op = CmpOp::parse(raw_op)
                .ok_or_else(|| PyValueError::new_err(format!("unknown comparison op {raw_op:?}")))?;
            Ok(BoolExpr::Cmp {
                op,
                lhs: Box::new(parse_formula_spec(py, &tup.get_item(2)?, depth + 1)?),
                rhs: Box::new(parse_formula_spec(py, &tup.get_item(3)?, depth + 1)?),
            })
        }
        "attr_eq" => {
            ensure_arity(tup, 3, "attr_eq")?;
            Ok(BoolExpr::AttrEq {
                attr: tup.get_item(1)?.extract::<String>()?,
                value: py_to_scalar_strict(py, &tup.get_item(2)?)?,
            })
        }
        "attr_in" => {
            ensure_arity(tup, 3, "attr_in")?;
            let attr = tup.get_item(1)?.extract::<String>()?;
            let vals_obj = tup.get_item(2)?;
            let mut values = Vec::new();
            for item in vals_obj.try_iter()? {
                let item = item?;
                values.push(py_to_scalar_strict(py, &item)?);
            }
            Ok(BoolExpr::AttrIn { attr, values })
        }
        "attr_contains" => {
            ensure_arity(tup, 3, "attr_contains")?;
            Ok(BoolExpr::AttrContains {
                attr: tup.get_item(1)?.extract::<String>()?,
                value: py_to_scalar_strict(py, &tup.get_item(2)?)?,
            })
        }
        "map_eq" => {
            ensure_arity(tup, 4, "map_eq")?;
            let root_attr: String = tup.get_item(1)?.extract()?;
            let path = parse_non_empty_str_path(&tup.get_item(2)?, "map_eq")?;
            let value = py_to_scalar_strict(py, &tup.get_item(3)?)?;
            Ok(BoolExpr::MapEq {
                root_attr,
                path,
                value,
            })
        }
        "map_in" => {
            ensure_arity(tup, 4, "map_in")?;
            let root_attr: String = tup.get_item(1)?.extract()?;
            let path = parse_non_empty_str_path(&tup.get_item(2)?, "map_in")?;
            let vals_obj = tup.get_item(3)?;
            let mut values = Vec::new();
            for item in vals_obj.try_iter()? {
                let item = item?;
                values.push(py_to_scalar_strict(py, &item)?);
            }
            Ok(BoolExpr::MapIn {
                root_attr,
                path,
                values,
            })
        }
        "map_present" => {
            ensure_arity(tup, 3, "map_present")?;
            let root_attr: String = tup.get_item(1)?.extract()?;
            let path = parse_non_empty_str_path(&tup.get_item(2)?, "map_present")?;
            Ok(BoolExpr::MapPresent { root_attr, path })
        }
        "map_has_attr_key" => {
            ensure_arity(tup, 3, "map_has_attr_key")?;
            let root_attr: String = tup.get_item(1)?.extract()?;
            let key_attr: String = tup.get_item(2)?.extract()?;
            Ok(BoolExpr::MapHasAttrKey {
                root_attr,
                key_attr,
            })
        }
        "callback" => {
            ensure_arity(tup, 2, "callback")?;
            Ok(BoolExpr::Callback(tup.get_item(1)?.extract::<String>()?))
        }
        other => Err(PyValueError::new_err(format!(
            "unknown bool expression tag {other:?}"
        ))),
    }
}

fn parse_bool_list(
    py: Python<'_>,
    seq: &Bound<'_, PyAny>,
    depth: usize,
) -> PyResult<Vec<BoolExpr>> {
    let mut out = Vec::new();
    if let Ok(tup) = seq.downcast::<PyTuple>() {
        out.reserve(tup.len());
        for item in tup.iter() {
            out.push(parse_bool_spec(py, &item, depth)?);
        }
        return Ok(out);
    }
    if let Ok(list) = seq.downcast::<PyList>() {
        out.reserve(list.len());
        for item in list.iter() {
            out.push(parse_bool_spec(py, &item, depth)?);
        }
        return Ok(out);
    }
    Err(PyTypeError::new_err(
        "variadic bool operands must be a tuple or list",
    ))
}

fn parse_non_empty_str_path(obj: &Bound<'_, PyAny>, tag: &str) -> PyResult<Vec<String>> {
    if obj.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(format!(
            "{tag} path must be a tuple or list of str, not str"
        )));
    }
    let mut out = Vec::new();
    if let Ok(tup) = obj.downcast::<PyTuple>() {
        out.reserve(tup.len());
        for item in tup.iter() {
            out.push(item.extract::<String>()?);
        }
    } else if let Ok(list) = obj.downcast::<PyList>() {
        out.reserve(list.len());
        for item in list.iter() {
            out.push(item.extract::<String>()?);
        }
    } else {
        return Err(PyTypeError::new_err(format!(
            "{tag} path must be a tuple or list of str"
        )));
    }
    if out.is_empty() {
        return Err(PyValueError::new_err(format!(
            "{tag} path must be non-empty"
        )));
    }
    Ok(out)
}

fn ensure_arity(tup: &Bound<'_, PyTuple>, expected: usize, tag: &str) -> PyResult<()> {
    if tup.len() != expected {
        return Err(PyValueError::new_err(format!(
            "expression tag {tag:?} expects {expected} elements, got {}",
            tup.len()
        )));
    }
    Ok(())
}

fn formula_expr_to_spec(py: Python<'_>, expr: &FormulaExpr) -> PyResult<PyObject> {
    match expr {
        FormulaExpr::Const(r) => {
            if let Some((n, d)) = r.to_small_pair() {
                return Ok(("const", n, d).into_pyobject(py)?.into_any().unbind());
            }
            let py_n = bigint_to_py(py, &r.numer_bigint())?;
            let py_d = bigint_to_py(py, &r.denom_bigint())?;
            Ok(("const", py_n, py_d).into_pyobject(py)?.into_any().unbind())
        }
        FormulaExpr::Attr(name) => Ok(("attr", name.as_str()).into_pyobject(py)?.into_any().unbind()),
        FormulaExpr::Callback(name) => {
            Ok(("callback", name.as_str()).into_pyobject(py)?.into_any().unbind())
        }
        FormulaExpr::Neg(inner) => {
            let child = formula_expr_to_spec(py, inner)?;
            Ok(("neg", child).into_pyobject(py)?.into_any().unbind())
        }
        FormulaExpr::Abs(inner) => {
            let child = formula_expr_to_spec(py, inner)?;
            Ok(("abs", child).into_pyobject(py)?.into_any().unbind())
        }
        FormulaExpr::Floor(inner) => {
            let child = formula_expr_to_spec(py, inner)?;
            Ok(("floor", child).into_pyobject(py)?.into_any().unbind())
        }
        FormulaExpr::Trunc(inner) => {
            let child = formula_expr_to_spec(py, inner)?;
            Ok(("trunc", child).into_pyobject(py)?.into_any().unbind())
        }
        FormulaExpr::Jitter {
            base,
            low,
            high,
            salt,
        } => {
            let child = formula_expr_to_spec(py, base)?;
            Ok(("jitter", child, *low, *high, salt.as_str())
                .into_pyobject(py)?
                .into_any()
                .unbind())
        }
        FormulaExpr::MapAttr {
            root_attr,
            path,
            default,
        } => {
            let py_path = PyTuple::new(py, path.iter().map(String::as_str))?;
            if let Some((n, d)) = default.to_small_pair() {
                return Ok(("map_attr", root_attr.as_str(), py_path, n, d)
                    .into_pyobject(py)?
                    .into_any()
                    .unbind());
            }
            let py_n = bigint_to_py(py, &default.numer_bigint())?;
            let py_d = bigint_to_py(py, &default.denom_bigint())?;
            Ok(("map_attr", root_attr.as_str(), py_path, py_n, py_d)
                .into_pyobject(py)?
                .into_any()
                .unbind())
        }
        FormulaExpr::Add(items) => {
            let children = formula_list_to_spec(py, items)?;
            Ok(("add", children).into_pyobject(py)?.into_any().unbind())
        }
        FormulaExpr::Sub(lhs, rhs) => {
            let l = formula_expr_to_spec(py, lhs)?;
            let r = formula_expr_to_spec(py, rhs)?;
            Ok(("sub", l, r).into_pyobject(py)?.into_any().unbind())
        }
        FormulaExpr::Mul(items) => {
            let children = formula_list_to_spec(py, items)?;
            Ok(("mul", children).into_pyobject(py)?.into_any().unbind())
        }
        FormulaExpr::Div(lhs, rhs) => {
            let l = formula_expr_to_spec(py, lhs)?;
            let r = formula_expr_to_spec(py, rhs)?;
            Ok(("div", l, r).into_pyobject(py)?.into_any().unbind())
        }
        FormulaExpr::Min(items) => {
            let children = formula_list_to_spec(py, items)?;
            Ok(("min", children).into_pyobject(py)?.into_any().unbind())
        }
        FormulaExpr::Max(items) => {
            let children = formula_list_to_spec(py, items)?;
            Ok(("max", children).into_pyobject(py)?.into_any().unbind())
        }
        FormulaExpr::Clamp { value, lo, hi } => {
            let v = formula_expr_to_spec(py, value)?;
            let l = formula_expr_to_spec(py, lo)?;
            let h = formula_expr_to_spec(py, hi)?;
            Ok(("clamp", v, l, h).into_pyobject(py)?.into_any().unbind())
        }
        FormulaExpr::IfElse {
            cond,
            then_expr,
            else_expr,
        } => {
            let c = bool_expr_to_spec(py, cond)?;
            let t = formula_expr_to_spec(py, then_expr)?;
            let e = formula_expr_to_spec(py, else_expr)?;
            Ok(("if_else", c, t, e).into_pyobject(py)?.into_any().unbind())
        }
    }
}

fn formula_list_to_spec(py: Python<'_>, items: &[FormulaExpr]) -> PyResult<Py<PyTuple>> {
    let mut out = Vec::with_capacity(items.len());
    for item in items {
        out.push(formula_expr_to_spec(py, item)?);
    }
    Ok(PyTuple::new(py, out)?.unbind())
}

fn bool_expr_to_spec(py: Python<'_>, expr: &BoolExpr) -> PyResult<PyObject> {
    match expr {
        BoolExpr::Const(b) => Ok(("const", *b).into_pyobject(py)?.into_any().unbind()),
        BoolExpr::Not(inner) => {
            let child = bool_expr_to_spec(py, inner)?;
            Ok(("not", child).into_pyobject(py)?.into_any().unbind())
        }
        BoolExpr::And(items) => {
            let children = bool_list_to_spec(py, items)?;
            Ok(("and", children).into_pyobject(py)?.into_any().unbind())
        }
        BoolExpr::Or(items) => {
            let children = bool_list_to_spec(py, items)?;
            Ok(("or", children).into_pyobject(py)?.into_any().unbind())
        }
        BoolExpr::Cmp { op, lhs, rhs } => {
            let l = formula_expr_to_spec(py, lhs)?;
            let r = formula_expr_to_spec(py, rhs)?;
            Ok(("cmp", op.as_str(), l, r)
                .into_pyobject(py)?
                .into_any()
                .unbind())
        }
        BoolExpr::AttrEq { attr, value } => {
            let v = scalar_to_py(py, value)?;
            Ok(("attr_eq", attr.as_str(), v)
                .into_pyobject(py)?
                .into_any()
                .unbind())
        }
        BoolExpr::AttrIn { attr, values } => {
            let mut vals = Vec::with_capacity(values.len());
            for v in values {
                vals.push(scalar_to_py(py, v)?);
            }
            let py_vals = PyTuple::new(py, vals)?;
            Ok(("attr_in", attr.as_str(), py_vals)
                .into_pyobject(py)?
                .into_any()
                .unbind())
        }
        BoolExpr::AttrContains { attr, value } => {
            let v = scalar_to_py(py, value)?;
            Ok(("attr_contains", attr.as_str(), v)
                .into_pyobject(py)?
                .into_any()
                .unbind())
        }
        BoolExpr::MapEq {
            root_attr,
            path,
            value,
        } => {
            let py_path = PyTuple::new(py, path.iter().map(String::as_str))?;
            let v = scalar_to_py(py, value)?;
            Ok(("map_eq", root_attr.as_str(), py_path, v)
                .into_pyobject(py)?
                .into_any()
                .unbind())
        }
        BoolExpr::MapIn {
            root_attr,
            path,
            values,
        } => {
            let py_path = PyTuple::new(py, path.iter().map(String::as_str))?;
            let mut vals = Vec::with_capacity(values.len());
            for v in values {
                vals.push(scalar_to_py(py, v)?);
            }
            let py_vals = PyTuple::new(py, vals)?;
            Ok(("map_in", root_attr.as_str(), py_path, py_vals)
                .into_pyobject(py)?
                .into_any()
                .unbind())
        }
        BoolExpr::MapPresent { root_attr, path } => {
            let py_path = PyTuple::new(py, path.iter().map(String::as_str))?;
            Ok(("map_present", root_attr.as_str(), py_path)
                .into_pyobject(py)?
                .into_any()
                .unbind())
        }
        BoolExpr::MapHasAttrKey {
            root_attr,
            key_attr,
        } => Ok(("map_has_attr_key", root_attr.as_str(), key_attr.as_str())
            .into_pyobject(py)?
            .into_any()
            .unbind()),
        BoolExpr::Callback(name) => {
            Ok(("callback", name.as_str()).into_pyobject(py)?.into_any().unbind())
        }
    }
}

fn bool_list_to_spec(py: Python<'_>, items: &[BoolExpr]) -> PyResult<Py<PyTuple>> {
    let mut out = Vec::with_capacity(items.len());
    for item in items {
        out.push(bool_expr_to_spec(py, item)?);
    }
    Ok(PyTuple::new(py, out)?.unbind())
}

struct PyExprContext<'a, 'py> {
    py: Python<'py>,
    snapshot: &'a Bound<'py, PyAny>,
    bool_eval: Option<&'a Bound<'py, PyAny>>,
    formula_eval: Option<&'a Bound<'py, PyAny>>,
    attr_cache: Option<&'a Bound<'py, PyDict>>,
    bool_cache: Option<&'a Bound<'py, PyDict>>,
    formula_cache: Option<&'a Bound<'py, PyDict>>,
    local_attrs: RefCell<HashMap<String, Py<PyAny>>>,
    last_err: RefCell<Option<PyErr>>,
}

impl<'a, 'py> PyExprContext<'a, 'py> {
    fn new(
        py: Python<'py>,
        snapshot: &'a Bound<'py, PyAny>,
        bool_eval: Option<&'a Bound<'py, PyAny>>,
        formula_eval: Option<&'a Bound<'py, PyAny>>,
        attr_cache: Option<&'a Bound<'py, PyDict>>,
        bool_cache: Option<&'a Bound<'py, PyDict>>,
        formula_cache: Option<&'a Bound<'py, PyDict>>,
    ) -> Self {
        Self {
            py,
            snapshot,
            bool_eval,
            formula_eval,
            attr_cache,
            bool_cache,
            formula_cache,
            local_attrs: RefCell::new(HashMap::new()),
            last_err: RefCell::new(None),
        }
    }

    fn record_err(&self, err: PyErr) -> ExprError {
        let msg = err.to_string();
        *self.last_err.borrow_mut() = Some(err);
        ExprError::ExternalError(msg)
    }

    fn take_err(&self) -> Option<PyErr> {
        self.last_err.borrow_mut().take()
    }

    fn get_attr_py(&self, attr: &str) -> PyResult<Bound<'py, PyAny>> {
        if let Some(dict) = self.attr_cache {
            if let Some(val) = dict.get_item(attr)? {
                return Ok(val);
            }
            let val = self.snapshot.getattr(attr)?;
            dict.set_item(attr, &val)?;
            return Ok(val);
        }
        if let Some(cached) = self.local_attrs.borrow().get(attr) {
            return Ok(cached.bind(self.py).clone());
        }
        let val = self.snapshot.getattr(attr)?;
        self.local_attrs
            .borrow_mut()
            .insert(attr.to_string(), val.clone().unbind());
        Ok(val)
    }
}

fn walk_core_map<'a>(val: &'a Value, path: &[String]) -> Option<&'a Value> {
    let mut cur = val;
    for seg in path {
        match cur {
            Value::Map(m) => {
                cur = m.get(seg.as_str())?;
            }
            _ => return None,
        }
    }
    Some(cur)
}

fn core_value_is_truthy(val: &Value) -> bool {
    match val {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Int(IntVal::Small(n)) => *n != 0,
        Value::Int(IntVal::Big(b)) => b.sign() != num_bigint::Sign::NoSign,
        Value::Float(f) => *f != 0.0,
        Value::Rational(CoreRational::Small(n, _)) => *n != 0,
        Value::Rational(CoreRational::Big(r)) => r.numer().sign() != num_bigint::Sign::NoSign,
        Value::Str(s) => !s.is_empty(),
        Value::Seq(items) => !items.is_empty(),
        Value::Map(m) => !m.is_empty(),
    }
}

fn walk_py_map<'py>(
    py: Python<'py>,
    root: &Bound<'py, PyAny>,
    path: &[String],
) -> PyResult<Option<Bound<'py, PyAny>>> {
    if let Ok(pm) = root.downcast::<PyPersistentMap>() {
        return match walk_core_map(&Value::Map(pm.get().inner.clone()), path) {
            Some(v) => Ok(Some(value_to_py(py, v)?.into_bound(py))),
            None => Ok(None),
        };
    }
    let sentinel = missing_sentinel(py)?;
    let mut cur = root.clone();
    for seg in path {
        if cur.is_none() {
            return Ok(None);
        }
        if let Ok(pm) = cur.downcast::<PyPersistentMap>() {
            match pm.get().inner.get(seg.as_str()) {
                Some(v) => {
                    cur = value_to_py(py, v)?.into_bound(py);
                    continue;
                }
                None => return Ok(None),
            }
        }
        if let Ok(d) = cur.downcast::<PyDict>() {
            match d.get_item(seg.as_str())? {
                Some(v) => {
                    cur = v;
                    continue;
                }
                None => return Ok(None),
            }
        }
        let get_fn = match getattr_optional(&cur, "get")? {
            Some(f) if f.is_callable() => f,
            _ => return Ok(None),
        };
        let nxt = get_fn.call1((seg.as_str(), sentinel))?;
        if nxt.is(sentinel) {
            return Ok(None);
        }
        cur = nxt;
    }
    Ok(Some(cur))
}

fn py_obj_to_map_scalar(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Option<ScalarValue>> {
    if let Some(s) = py_to_scalar_optional(py, obj)? {
        return Ok(Some(s));
    }
    if obj.is_instance(fraction_type(py)?)? {
        let r = py_to_rational(py, obj)?;
        if r.is_integer() {
            return Ok(Some(ScalarValue::Int(r.numer_bigint())));
        }
    }
    Ok(None)
}

impl ExprContext for PyExprContext<'_, '_> {
    fn get_scalar_attr(&self, attr: &str) -> Result<Option<ScalarValue>, ExprError> {
        let obj = self.get_attr_py(attr).map_err(|e| self.record_err(e))?;
        py_to_scalar_optional(self.py, &obj).map_err(|e| self.record_err(e))
    }

    fn get_rational_attr(&self, attr: &str) -> Result<Rational, ExprError> {
        let obj = self.get_attr_py(attr).map_err(|e| self.record_err(e))?;
        py_to_rational(self.py, &obj).map_err(|e| self.record_err(e))
    }

    fn attr_eq_non_scalar(&self, attr: &str, value: &ScalarValue) -> Result<bool, ExprError> {
        let actual_obj = self.get_attr_py(attr).map_err(|e| self.record_err(e))?;
        let py_val = scalar_to_py(self.py, value).map_err(|e| self.record_err(e))?;
        actual_obj
            .eq(py_val.bind(self.py))
            .map_err(|e| self.record_err(e))
    }

    fn attr_contains(&self, attr: &str, value: &ScalarValue) -> Result<bool, ExprError> {
        let box_obj = self.get_attr_py(attr).map_err(|e| self.record_err(e))?;
        let py_val = scalar_to_py(self.py, value).map_err(|e| self.record_err(e))?;
        box_obj
            .contains(py_val.bind(self.py))
            .map_err(|e| self.record_err(e))
    }

    fn eval_bool_callback(&self, name: &str) -> Result<bool, ExprError> {
        if let Some(dict) = self.bool_cache {
            if let Some(cached) = dict.get_item(name).map_err(|e| self.record_err(e))? {
                if !cached.is_none() {
                    return cached.is_truthy().map_err(|e| self.record_err(e));
                }
            }
        }
        let res = if let Some(cb) = self.bool_eval {
            cb.call1((self.snapshot, name))
                .and_then(|v| v.is_truthy())
                .map_err(|e| self.record_err(e))?
        } else {
            let method = getattr_optional(self.snapshot, "eval_predicate")
                .map_err(|e| self.record_err(e))?;
            match method {
                Some(m) if m.is_callable() => m
                    .call1((name,))
                    .and_then(|v| v.is_truthy())
                    .map_err(|e| self.record_err(e))?,
                _ => {
                    return Err(self.record_err(PyTypeError::new_err(format!(
                        "cannot evaluate bool callback {name:?}: missing evaluator"
                    ))));
                }
            }
        };
        if let Some(dict) = self.bool_cache {
            dict.set_item(name, res).map_err(|e| self.record_err(e))?;
        }
        Ok(res)
    }

    fn eval_formula_callback(&self, name: &str) -> Result<Rational, ExprError> {
        if let Some(dict) = self.formula_cache {
            if let Some(cached) = dict.get_item(name).map_err(|e| self.record_err(e))? {
                if !cached.is_none() {
                    return py_to_rational(self.py, &cached).map_err(|e| self.record_err(e));
                }
            }
        }
        let raw_obj = if let Some(cb) = self.formula_eval {
            cb.call1((self.snapshot, name))
                .map_err(|e| self.record_err(e))?
        } else {
            let method = getattr_optional(self.snapshot, "eval_formula")
                .map_err(|e| self.record_err(e))?;
            match method {
                Some(m) if m.is_callable() => {
                    m.call1((name,)).map_err(|e| self.record_err(e))?
                }
                _ => {
                    return Err(self.record_err(PyTypeError::new_err(format!(
                        "cannot evaluate formula callback {name:?}: missing evaluator"
                    ))));
                }
            }
        };
        let r = py_to_rational(self.py, &raw_obj).map_err(|e| self.record_err(e))?;
        if let Some(dict) = self.formula_cache {
            let py_frac = rational_to_py(self.py, &r).map_err(|e| self.record_err(e))?;
            dict.set_item(name, py_frac)
                .map_err(|e| self.record_err(e))?;
        }
        Ok(r)
    }

    fn get_map_rational(
        &self,
        root_attr: &str,
        path: &[String],
    ) -> Result<Option<Rational>, ExprError> {
        let root = self.get_attr_py(root_attr).map_err(|e| self.record_err(e))?;
        if let Ok(pm) = root.downcast::<PyPersistentMap>() {
            return match walk_core_map(&Value::Map(pm.get().inner.clone()), path) {
                None | Some(Value::Null) => Ok(None),
                Some(v) => Ok(Some(core_value_to_rational(v)?)),
            };
        }
        match walk_py_map(self.py, &root, path).map_err(|e| self.record_err(e))? {
            None => Ok(None),
            Some(leaf) if leaf.is_none() => Ok(None),
            Some(leaf) => Ok(Some(
                py_to_rational(self.py, &leaf).map_err(|e| self.record_err(e))?,
            )),
        }
    }

    fn get_map_attr(
        &self,
        root_attr: &str,
        path: &[String],
    ) -> Result<Option<ScalarValue>, ExprError> {
        let root = self.get_attr_py(root_attr).map_err(|e| self.record_err(e))?;
        if let Ok(pm) = root.downcast::<PyPersistentMap>() {
            return Ok(match walk_core_map(&Value::Map(pm.get().inner.clone()), path) {
                None | Some(Value::Null) => Some(ScalarValue::Null),
                Some(v) => core_value_to_scalar(v),
            });
        }
        match walk_py_map(self.py, &root, path).map_err(|e| self.record_err(e))? {
            None => Ok(Some(ScalarValue::Null)),
            Some(leaf) => py_obj_to_map_scalar(self.py, &leaf).map_err(|e| self.record_err(e)),
        }
    }

    fn has_map_present(&self, root_attr: &str, path: &[String]) -> Result<bool, ExprError> {
        let root = self.get_attr_py(root_attr).map_err(|e| self.record_err(e))?;
        if let Ok(pm) = root.downcast::<PyPersistentMap>() {
            return Ok(
                match walk_core_map(&Value::Map(pm.get().inner.clone()), path) {
                    None => false,
                    Some(v) => core_value_is_truthy(v),
                },
            );
        }
        match walk_py_map(self.py, &root, path).map_err(|e| self.record_err(e))? {
            None => Ok(false),
            Some(leaf) => leaf.is_truthy().map_err(|e| self.record_err(e)),
        }
    }

    fn map_has_attr_key(&self, root_attr: &str, key_attr: &str) -> Result<bool, ExprError> {
        let key_obj = self.get_attr_py(key_attr).map_err(|e| self.record_err(e))?;
        let Ok(key_str) = key_obj.extract::<String>() else {
            return Ok(false);
        };
        let root = self.get_attr_py(root_attr).map_err(|e| self.record_err(e))?;
        if let Ok(pm) = root.downcast::<PyPersistentMap>() {
            return Ok(matches!(
                pm.get().inner.get(key_str.as_str()),
                Some(v) if !matches!(v, Value::Null)
            ));
        }
        let seg = [key_str];
        match walk_py_map(self.py, &root, &seg).map_err(|e| self.record_err(e))? {
            None => Ok(false),
            Some(leaf) => Ok(!leaf.is_none()),
        }
    }
}

#[pyclass(frozen, name = "RustBoolExpr")]
pub(crate) struct PyRustBoolExpr {
    inner: BoolExpr,
}

#[pymethods]
impl PyRustBoolExpr {
    #[staticmethod]
    fn from_spec(py: Python<'_>, spec: &Bound<'_, PyAny>) -> PyResult<Self> {
        let expr = parse_bool_spec(py, spec, 1)?;
        expr.validate().map_err(|e| expr_err_to_py(e, None))?;
        Ok(Self { inner: expr })
    }

    #[pyo3(signature = (snapshot, bool_eval=None, formula_eval=None, attr_cache=None, bool_cache=None, formula_cache=None))]
    #[allow(clippy::too_many_arguments)]
    fn eval(
        &self,
        py: Python<'_>,
        snapshot: &Bound<'_, PyAny>,
        bool_eval: Option<&Bound<'_, PyAny>>,
        formula_eval: Option<&Bound<'_, PyAny>>,
        attr_cache: Option<&Bound<'_, PyDict>>,
        bool_cache: Option<&Bound<'_, PyDict>>,
        formula_cache: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<bool> {
        let ctx = PyExprContext::new(
            py,
            snapshot,
            bool_eval,
            formula_eval,
            attr_cache,
            bool_cache,
            formula_cache,
        );
        let mut cache = EvalCache::new();
        self.inner
            .eval_cached(&ctx, &mut cache)
            .map_err(|e| expr_err_to_py(e, ctx.take_err()))
    }

    fn extract_conditions(
        &self,
        py: Python<'_>,
    ) -> PyResult<(Py<PyTuple>, Option<(PyObject, Py<PyRustBoolExpr>)>)> {
        let (conditions, residual) = self.inner.extract_conditions();
        let mut py_conditions = Vec::with_capacity(conditions.len());
        for cond in conditions {
            let item = match cond {
                ExtractedCondition::AttrEq { attr, value } => (0u8, attr, scalar_to_py(py, &value)?)
                    .into_pyobject(py)?
                    .into_any()
                    .unbind(),
                ExtractedCondition::AttrContains { attr, value } => {
                    (1u8, attr, scalar_to_py(py, &value)?)
                        .into_pyobject(py)?
                        .into_any()
                        .unbind()
                }
                ExtractedCondition::Pred(name) => (2u8, name, py.None())
                    .into_pyobject(py)?
                    .into_any()
                    .unbind(),
            };
            py_conditions.push(item);
        }
        let conds_tup = PyTuple::new(py, py_conditions)?.unbind();
        let py_residual = match residual {
            Some(res_expr) => {
                let res_spec = bool_expr_to_spec(py, &res_expr)?;
                let res_rust = Py::new(py, PyRustBoolExpr { inner: res_expr })?;
                Some((res_spec, res_rust))
            }
            None => None,
        };
        Ok((conds_tup, py_residual))
    }
}

#[pyclass(frozen, name = "RustFormulaExpr")]
pub(crate) struct PyRustFormulaExpr {
    inner: FormulaExpr,
}

#[pymethods]
impl PyRustFormulaExpr {
    #[staticmethod]
    fn from_spec(py: Python<'_>, spec: &Bound<'_, PyAny>) -> PyResult<Self> {
        let expr = parse_formula_spec(py, spec, 1)?;
        expr.validate().map_err(|e| expr_err_to_py(e, None))?;
        Ok(Self { inner: expr })
    }

    #[pyo3(signature = (snapshot, bool_eval=None, formula_eval=None, attr_cache=None, bool_cache=None, formula_cache=None))]
    #[allow(clippy::too_many_arguments)]
    fn eval(
        &self,
        py: Python<'_>,
        snapshot: &Bound<'_, PyAny>,
        bool_eval: Option<&Bound<'_, PyAny>>,
        formula_eval: Option<&Bound<'_, PyAny>>,
        attr_cache: Option<&Bound<'_, PyDict>>,
        bool_cache: Option<&Bound<'_, PyDict>>,
        formula_cache: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<PyObject> {
        let ctx = PyExprContext::new(
            py,
            snapshot,
            bool_eval,
            formula_eval,
            attr_cache,
            bool_cache,
            formula_cache,
        );
        let mut cache = EvalCache::new();
        let result = self
            .inner
            .eval_cached(&ctx, &mut cache)
            .map_err(|e| expr_err_to_py(e, ctx.take_err()))?;
        rational_to_py(py, &result)
    }
}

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
        Value::Rational(CoreRational::Small(n, d)) => {
            Ok(SymbolValue::Rational(Rational::Small(*n, *d)))
        }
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

// ---------------------------------------------------------------------------
// On-demand native-callback packaging layer (action_end, time_elapse, predicate)
// ---------------------------------------------------------------------------

static NEXT_NATIVE_CALLBACK_SEQ: AtomicU64 = AtomicU64::new(1);

fn allocate_native_id(kind: &str, name: Option<&str>) -> String {
    let seq = NEXT_NATIVE_CALLBACK_SEQ.fetch_add(1, Ordering::Relaxed);
    match name {
        Some(label) if !label.is_empty() => format!("expr.{kind}.{label}.{seq}"),
        _ => format!("expr.{kind}.{seq}"),
    }
}

type NativeChangeRule = CompiledChangeRule<Value>;

struct NativeRuleEntry {
    rule: NativeChangeRule,
    key_arc: Arc<str>,
    op_arc: Option<Arc<str>>,
    field_arc: Option<Arc<str>>,
}

struct CompiledActionEndSpec {
    action_ids: Option<BTreeSet<String>>,
    rules: Vec<NativeRuleEntry>,
    has_dup_targets: bool,
    enabled: Arc<AtomicBool>,
}

struct CompiledTimeElapseSpec {
    char_rules: Vec<NativeRuleEntry>,
    global_rules: Vec<NativeRuleEntry>,
    has_dup_char_targets: bool,
    has_dup_global_targets: bool,
    all_char_rules_unfiltered: bool,
    enabled: Arc<AtomicBool>,
}

enum CompiledHookSpec {
    ActionEnd(CompiledActionEndSpec),
    TimeElapse(CompiledTimeElapseSpec),
}

fn has_duplicate_rule_keys(rules: &[NativeRuleEntry]) -> bool {
    let mut seen: HashSet<(RuleScope, &str, Option<&str>)> = HashSet::with_capacity(rules.len());
    for entry in rules {
        if !seen.insert((
            entry.rule.scope,
            entry.rule.key.as_str(),
            entry.rule.field.as_deref(),
        )) {
            return true;
        }
    }
    false
}

fn fast_coerced_to_core_value(val: &FastCoerced) -> Value {
    match val {
        FastCoerced::SmallInt(n) => Value::Int(IntVal::Small(*n)),
        FastCoerced::BigInt(n) => Value::Int(IntVal::from_bigint(n.clone())),
        FastCoerced::Exact(Rational::Small(n, d)) => {
            Value::Rational(CoreRational::Small(*n, *d))
        }
        FastCoerced::Exact(Rational::Big(br)) => {
            Value::Rational(CoreRational::from_big(br.clone()))
        }
    }
}

fn core_value_type_name(val: &Value) -> &'static str {
    match val {
        Value::Null => "NoneType",
        Value::Bool(_) => "bool",
        Value::Int(_) => "int",
        Value::Float(_) => "float",
        Value::Rational(_) => "Fraction",
        Value::Str(_) => "str",
        Value::Seq(_) => "tuple",
        Value::Map(_) => "PersistentMap",
    }
}

fn core_value_to_rational(val: &Value) -> Result<Rational, ExprError> {
    match val {
        Value::Null => Ok(Rational::zero()),
        Value::Int(IntVal::Small(n)) => Ok(Rational::from_i64(*n)),
        Value::Int(IntVal::Big(b)) => Ok(Rational::from_bigint(b.clone())),
        Value::Rational(CoreRational::Small(n, d)) => Ok(Rational::Small(*n, *d)),
        Value::Rational(CoreRational::Big(b)) => Ok(Rational::from(b.clone())),
        Value::Bool(_) => Err(ExprError::TypeError(
            "formula numeric value must be exact int or Fraction, not bool".to_string(),
        )),
        other => Err(ExprError::TypeError(format!(
            "formula numeric value must be exact int or Fraction, got {}",
            core_value_type_name(other)
        ))),
    }
}

fn core_value_to_scalar(val: &Value) -> Option<ScalarValue> {
    match val {
        Value::Null => Some(ScalarValue::Null),
        Value::Bool(b) => Some(ScalarValue::Bool(*b)),
        Value::Int(IntVal::Small(n)) => Some(ScalarValue::Int(BigInt::from(*n))),
        Value::Int(IntVal::Big(b)) => Some(ScalarValue::Int(b.clone())),
        Value::Str(s) => Some(ScalarValue::Str(s.to_string())),
        Value::Rational(CoreRational::Small(n, d)) if *d == 1 => {
            Some(ScalarValue::Int(BigInt::from(*n)))
        }
        Value::Rational(CoreRational::Big(b)) if *b.denom() == BigInt::from(1) => {
            Some(ScalarValue::Int(b.numer().clone()))
        }
        Value::Float(_) | Value::Rational(_) | Value::Seq(_) | Value::Map(_) => None,
    }
}

fn core_value_contains(
    py: Python<'_>,
    val: &Value,
    needle: &ScalarValue,
) -> Result<bool, ExprError> {
    match val {
        Value::Null => Ok(false),
        Value::Seq(items) => {
            for item in items.iter() {
                if let Some(s) = core_value_to_scalar(item) {
                    if s.py_eq(needle) {
                        return Ok(true);
                    }
                } else if matches!(item, Value::Float(_)) {
                    let py_item = value_to_py(py, item)
                        .map_err(|e| ExprError::ExternalError(e.to_string()))?;
                    let py_needle = scalar_to_py(py, needle)
                        .map_err(|e| ExprError::ExternalError(e.to_string()))?;
                    if py_item
                        .bind(py)
                        .eq(py_needle.bind(py))
                        .map_err(|e| ExprError::ExternalError(e.to_string()))?
                    {
                        return Ok(true);
                    }
                }
            }
            Ok(false)
        }
        Value::Map(map) => match needle {
            ScalarValue::Str(s) => Ok(map.contains_key(s.as_str())),
            _ => Ok(false),
        },
        Value::Str(s) => match needle {
            ScalarValue::Str(sub) => Ok(s.contains(sub.as_str())),
            _ => Err(ExprError::TypeError(
                "in <string> requires string as left operand".to_string(),
            )),
        },
        other => Err(ExprError::TypeError(format!(
            "argument of type '{}' is not iterable",
            core_value_type_name(other)
        ))),
    }
}

enum MapSource<'py> {
    Persistent(PersistentMap),
    PyObj(Bound<'py, PyAny>),
}

impl<'py> MapSource<'py> {
    fn from_py(obj: Bound<'py, PyAny>) -> Self {
        if let Ok(pm) = obj.downcast::<PyPersistentMap>() {
            MapSource::Persistent(pm.get().inner.clone())
        } else {
            MapSource::PyObj(obj)
        }
    }

    fn get_key(&self, py: Python<'py>, key: &str) -> PyResult<LookupVal<'py>> {
        match self {
            MapSource::Persistent(pm) => match pm.get(key) {
                Some(v) => Ok(LookupVal::Core(v.clone())),
                None => Ok(LookupVal::Missing),
            },
            MapSource::PyObj(obj) => {
                let missing = missing_sentinel(py)?;
                let raw = obj.call_method1("get", (key, missing))?;
                if raw.is(missing) {
                    Ok(LookupVal::Missing)
                } else {
                    Ok(LookupVal::Py(raw))
                }
            }
        }
    }
}

enum LookupVal<'py> {
    Missing,
    Core(Value),
    Py(Bound<'py, PyAny>),
}

impl<'py> LookupVal<'py> {
    fn to_core_value(&self, py: Python<'py>) -> PyResult<Value> {
        match self {
            LookupVal::Missing => Ok(Value::Null),
            LookupVal::Core(v) => Ok(v.clone()),
            LookupVal::Py(obj) => py_to_value(py, obj),
        }
    }

    fn to_current_rational(&self, py: Python<'py>) -> PyResult<Option<Rational>> {
        match self {
            LookupVal::Missing => Ok(None),
            LookupVal::Core(Value::Null) => Ok(None),
            LookupVal::Core(v) => core_value_to_rational(v)
                .map(Some)
                .map_err(|e| expr_err_to_py(e, None)),
            LookupVal::Py(obj) => {
                if obj.is_none() {
                    Ok(None)
                } else {
                    Ok(Some(py_to_rational(py, obj)?))
                }
            }
        }
    }

    fn to_exact_fast_coerced(&self, py: Python<'py>) -> PyResult<Option<FastCoerced>> {
        match self {
            LookupVal::Missing => Ok(None),
            LookupVal::Core(v) => match v {
                Value::Int(IntVal::Small(n)) => Ok(Some(FastCoerced::SmallInt(*n))),
                Value::Int(IntVal::Big(b)) => Ok(Some(FastCoerced::BigInt(b.clone()))),
                Value::Rational(CoreRational::Small(n, d)) => {
                    Ok(Some(FastCoerced::Exact(Rational::Small(*n, *d))))
                }
                Value::Rational(CoreRational::Big(b)) => {
                    Ok(Some(FastCoerced::Exact(Rational::from(b.clone()))))
                }
                _ => Ok(None),
            },
            LookupVal::Py(obj) => {
                if obj.is_exact_instance_of::<PyInt>() {
                    if let Ok(small) = obj.extract::<i64>() {
                        Ok(Some(FastCoerced::SmallInt(small)))
                    } else {
                        Ok(Some(FastCoerced::BigInt(py_int_to_bigint(py, obj)?)))
                    }
                } else if obj.get_type().is(fraction_type(py)?) {
                    Ok(Some(FastCoerced::Exact(py_to_rational(py, obj)?)))
                } else {
                    Ok(None)
                }
            }
        }
    }
}

enum TimeWindow {
    Small(i64, i64, i64),
    Big(BigInt, BigInt, BigInt),
}

impl TimeWindow {
    fn from_py_pair(
        py: Python<'_>,
        start_obj: &Bound<'_, PyAny>,
        end_obj: &Bound<'_, PyAny>,
    ) -> PyResult<Option<Self>> {
        if let (Ok(s), Ok(e)) = (start_obj.extract::<i64>(), end_obj.extract::<i64>()) {
            if let Some(d) = e.checked_sub(s) {
                if d <= 0 {
                    return Ok(None);
                }
                return Ok(Some(TimeWindow::Small(s, e, d)));
            }
        }
        let start = py_int_to_bigint(py, start_obj)?;
        let end = py_int_to_bigint(py, end_obj)?;
        let delta = &end - &start;
        if delta <= BigInt::from(0) {
            return Ok(None);
        }
        Ok(Some(TimeWindow::Big(start, end, delta)))
    }

    fn start_value(&self) -> Value {
        match self {
            TimeWindow::Small(s, _, _) => Value::Int(IntVal::Small(*s)),
            TimeWindow::Big(s, _, _) => Value::Int(IntVal::from_bigint(s.clone())),
        }
    }

    fn end_value(&self) -> Value {
        match self {
            TimeWindow::Small(_, e, _) => Value::Int(IntVal::Small(*e)),
            TimeWindow::Big(_, e, _) => Value::Int(IntVal::from_bigint(e.clone())),
        }
    }

    fn delta_value(&self) -> Value {
        match self {
            TimeWindow::Small(_, _, d) => Value::Int(IntVal::Small(*d)),
            TimeWindow::Big(_, _, d) => Value::Int(IntVal::from_bigint(d.clone())),
        }
    }
}

struct StateExprContext<'a, 'py> {
    py: Python<'py>,
    game: &'a Bound<'py, PyAny>,
    scope: RuleScope,
    who: Option<&'a str>,
    char_obj: Option<&'a Bound<'py, PyAny>>,
    explicit_action: Option<&'a Bound<'py, PyAny>>,
    rust_action: Option<&'a erark_core::Action>,
    rust_clock: Option<i64>,
    cached_act_id: Option<&'a str>,
    preloaded_char_pm: Option<&'a PersistentMap>,
    preloaded_global_pm: Option<&'a PersistentMap>,
    preloaded_global: Option<&'a MapSource<'py>>,
    time_window: Option<&'a TimeWindow>,
    char_data_cache: RefCell<Option<Option<MapSource<'py>>>>,
    global_data_cache: RefCell<Option<MapSource<'py>>>,
    char_action_cache: RefCell<Option<Option<Bound<'py, PyAny>>>>,
    clock_cache: RefCell<Option<IntVal>>,
    last_err: RefCell<Option<PyErr>>,
}

impl<'a, 'py> StateExprContext<'a, 'py> {
    #[allow(clippy::too_many_arguments)]
    fn new(
        py: Python<'py>,
        game: &'a Bound<'py, PyAny>,
        scope: RuleScope,
        who: Option<&'a str>,
        char_obj: Option<&'a Bound<'py, PyAny>>,
        explicit_action: Option<&'a Bound<'py, PyAny>>,
        cached_act_id: Option<&'a str>,
        preloaded_char_pm: Option<&'a PersistentMap>,
        preloaded_global: Option<&'a MapSource<'py>>,
        time_window: Option<&'a TimeWindow>,
    ) -> Self {
        Self {
            py,
            game,
            scope,
            who,
            char_obj,
            explicit_action,
            rust_action: None,
            rust_clock: None,
            cached_act_id,
            preloaded_char_pm,
            preloaded_global_pm: None,
            preloaded_global,
            time_window,
            char_data_cache: RefCell::new(None),
            global_data_cache: RefCell::new(None),
            char_action_cache: RefCell::new(None),
            clock_cache: RefCell::new(None),
            last_err: RefCell::new(None),
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn new_native(
        py: Python<'py>,
        game: &'a Bound<'py, PyAny>,
        scope: RuleScope,
        who: Option<&'a str>,
        rust_clock: i64,
        rust_action: Option<&'a erark_core::Action>,
        preloaded_char_pm: Option<&'a PersistentMap>,
        preloaded_global_pm: &'a PersistentMap,
        time_window: Option<&'a TimeWindow>,
    ) -> Self {
        let cached_act_id = rust_action.map(|a| a.action_id.as_ref());
        Self {
            py,
            game,
            scope,
            who,
            char_obj: None,
            explicit_action: None,
            rust_action,
            rust_clock: Some(rust_clock),
            cached_act_id,
            preloaded_char_pm,
            preloaded_global_pm: Some(preloaded_global_pm),
            preloaded_global: None,
            time_window,
            char_data_cache: RefCell::new(None),
            global_data_cache: RefCell::new(None),
            char_action_cache: RefCell::new(None),
            clock_cache: RefCell::new(None),
            last_err: RefCell::new(None),
        }
    }

    fn record_err(&self, err: PyErr) -> ExprError {
        let msg = err.to_string();
        let mut slot = self.last_err.borrow_mut();
        if slot.is_none() {
            *slot = Some(err);
        }
        ExprError::ExternalError(msg)
    }

    fn take_err(&self) -> Option<PyErr> {
        self.last_err.borrow_mut().take()
    }

    fn get_clock(&self) -> PyResult<IntVal> {
        if let Some(c) = self.rust_clock {
            return Ok(IntVal::Small(c));
        }
        if let Some(c) = self.clock_cache.borrow().as_ref() {
            return Ok(c.clone());
        }
        let clock_obj = self.game.getattr(intern!(self.py, "clock"))?;
        let val = if let Ok(small) = clock_obj.extract::<i64>() {
            IntVal::Small(small)
        } else {
            IntVal::from_bigint(py_int_to_bigint(self.py, &clock_obj)?)
        };
        *self.clock_cache.borrow_mut() = Some(val.clone());
        Ok(val)
    }

    fn lookup_char_data(&self, key: &str) -> PyResult<LookupVal<'py>> {
        if let Some(pm) = self.preloaded_char_pm {
            return Ok(match pm.get(key) {
                Some(v) => LookupVal::Core(v.clone()),
                None => LookupVal::Missing,
            });
        }
        let mut cache = self.char_data_cache.borrow_mut();
        if cache.is_none() {
            let loaded = match self.char_obj {
                Some(ch) => Some(MapSource::from_py(ch.getattr(intern!(self.py, "data"))?)),
                None => None,
            };
            *cache = Some(loaded);
        }
        match cache.as_ref().and_then(|o| o.as_ref()) {
            Some(src) => src.get_key(self.py, key),
            None => Ok(LookupVal::Missing),
        }
    }

    fn lookup_global_data(&self, key: &str) -> PyResult<LookupVal<'py>> {
        if let Some(pm) = self.preloaded_global_pm {
            return Ok(match pm.get(key) {
                Some(v) => LookupVal::Core(v.clone()),
                None => LookupVal::Missing,
            });
        }
        if let Some(src) = self.preloaded_global {
            return src.get_key(self.py, key);
        }
        let mut cache = self.global_data_cache.borrow_mut();
        if cache.is_none() {
            *cache = Some(MapSource::from_py(self.game.getattr(intern!(self.py, "data"))?));
        }
        cache
            .as_ref()
            .expect("global_data_cache initialized")
            .get_key(self.py, key)
    }

    fn get_action_obj(&self) -> PyResult<Option<Bound<'py, PyAny>>> {
        if let Some(act) = self.explicit_action {
            return Ok(if act.is_none() {
                None
            } else {
                Some(act.clone())
            });
        }
        let mut cache = self.char_action_cache.borrow_mut();
        if cache.is_none() {
            let loaded = match self.char_obj {
                Some(ch) => {
                    let act = ch.getattr(intern!(self.py, "action"))?;
                    if act.is_none() { None } else { Some(act) }
                }
                None => None,
            };
            *cache = Some(loaded);
        }
        Ok(cache.as_ref().and_then(|o| o.clone()))
    }

    fn lookup_action_field(&self, attr: &str) -> PyResult<LookupVal<'py>> {
        if let Some(act) = self.rust_action {
            let val = match attr {
                "action_id" => Value::Str(act.action_id.clone()),
                "action_status" => Value::Str(Arc::from(act.status.as_str())),
                "action_duration" => Value::Int(IntVal::Small(act.duration)),
                "action_elapsed" => Value::Int(IntVal::Small(act.elapsed())),
                "action_start" => Value::Int(IntVal::Small(act.start)),
                "action_end_time" => Value::Int(IntVal::Small(act.end_time())),
                _ => return Ok(LookupVal::Missing),
            };
            return Ok(LookupVal::Core(val));
        }
        let Some(act) = self.get_action_obj()? else {
            return Ok(LookupVal::Missing);
        };
        let raw = match attr {
            "action_id" => act.getattr(intern!(self.py, "action_id"))?,
            "action_status" => {
                let status = act.getattr(intern!(self.py, "status"))?;
                if status.is_none() {
                    return Ok(LookupVal::Missing);
                }
                if let Ok(val) = status.getattr(intern!(self.py, "value")) {
                    val
                } else {
                    status
                }
            }
            "action_duration" => act.getattr(intern!(self.py, "duration"))?,
            "action_elapsed" => act.getattr(intern!(self.py, "elapsed"))?,
            "action_start" => act.getattr(intern!(self.py, "start"))?,
            "action_end_time" => act.getattr(intern!(self.py, "end_time"))?,
            _ => return Ok(LookupVal::Missing),
        };
        Ok(LookupVal::Py(raw))
    }

    fn resolve_attr(&self, attr: &str) -> PyResult<LookupVal<'py>> {
        if let Some(sub) = attr.strip_prefix("char.") {
            return self.lookup_char_data(sub);
        }
        if let Some(sub) = attr.strip_prefix("global.") {
            return self.lookup_global_data(sub);
        }
        match attr {
            "clock" => {
                let c = self.get_clock()?;
                return Ok(LookupVal::Core(Value::Int(c)));
            }
            "who" => {
                return Ok(match self.who {
                    Some(w) => LookupVal::Core(Value::Str(Arc::from(w))),
                    None => LookupVal::Missing,
                });
            }
            "delta" => {
                if let Some(tw) = self.time_window {
                    return Ok(LookupVal::Core(tw.delta_value()));
                }
            }
            "start" => {
                if let Some(tw) = self.time_window {
                    return Ok(LookupVal::Core(tw.start_value()));
                }
            }
            "end" => {
                if let Some(tw) = self.time_window {
                    return Ok(LookupVal::Core(tw.end_value()));
                }
            }
            "action_id" | "action_status" | "action_duration" | "action_elapsed"
            | "action_start" | "action_end_time" => {
                return self.lookup_action_field(attr);
            }
            _ => {}
        }
        match self.scope {
            RuleScope::Character => {
                let hit = self.lookup_char_data(attr)?;
                if !matches!(hit, LookupVal::Missing) {
                    return Ok(hit);
                }
                self.lookup_global_data(attr)
            }
            RuleScope::Global => self.lookup_global_data(attr),
        }
    }
}

impl ExprContext for StateExprContext<'_, '_> {
    fn attr_eq_str(&self, attr: &str, expected: &str) -> Result<Option<bool>, ExprError> {
        if attr == "action_id" {
            if let Some(aid) = self.cached_act_id {
                return Ok(Some(aid == expected));
            }
            if let Some(act) = self.get_action_obj().map_err(|e| self.record_err(e))? {
                let raw = act
                    .getattr(intern!(self.py, "action_id"))
                    .map_err(|e| self.record_err(e))?;
                if raw.is_exact_instance_of::<PyString>() {
                    let s: &str = raw.extract().map_err(|e| self.record_err(e))?;
                    return Ok(Some(s == expected));
                }
            } else {
                return Ok(Some(false));
            }
        } else if attr == "who" {
            return Ok(Some(self.who == Some(expected)));
        }
        Ok(None)
    }

    fn get_scalar_attr(&self, attr: &str) -> Result<Option<ScalarValue>, ExprError> {
        let val = self.resolve_attr(attr).map_err(|e| self.record_err(e))?;
        match val {
            LookupVal::Missing => Ok(Some(ScalarValue::Null)),
            LookupVal::Core(v) => Ok(core_value_to_scalar(&v)),
            LookupVal::Py(obj) => {
                if let Some(s) =
                    py_to_scalar_optional(self.py, &obj).map_err(|e| self.record_err(e))?
                {
                    return Ok(Some(s));
                }
                if obj
                    .is_instance(fraction_type(self.py).map_err(|e| self.record_err(e))?)
                    .map_err(|e| self.record_err(e))?
                {
                    let r = py_to_rational(self.py, &obj).map_err(|e| self.record_err(e))?;
                    if r.is_integer() {
                        return Ok(Some(ScalarValue::Int(r.numer_bigint())));
                    }
                }
                Ok(None)
            }
        }
    }

    fn get_rational_attr(&self, attr: &str) -> Result<Rational, ExprError> {
        match attr {
            "delta" => {
                if let Some(tw) = self.time_window {
                    return Ok(match tw {
                        TimeWindow::Small(_, _, d) => Rational::from_i64(*d),
                        TimeWindow::Big(_, _, d) => Rational::from_bigint(d.clone()),
                    });
                }
            }
            "start" => {
                if let Some(tw) = self.time_window {
                    return Ok(match tw {
                        TimeWindow::Small(s, _, _) => Rational::from_i64(*s),
                        TimeWindow::Big(s, _, _) => Rational::from_bigint(s.clone()),
                    });
                }
            }
            "end" => {
                if let Some(tw) = self.time_window {
                    return Ok(match tw {
                        TimeWindow::Small(_, e, _) => Rational::from_i64(*e),
                        TimeWindow::Big(_, e, _) => Rational::from_bigint(e.clone()),
                    });
                }
            }
            "clock" => {
                let c = self.get_clock().map_err(|e| self.record_err(e))?;
                return Ok(match c {
                    IntVal::Small(n) => Rational::from_i64(n),
                    IntVal::Big(b) => Rational::from_bigint(b),
                });
            }
            _ => {}
        }
        let val = self.resolve_attr(attr).map_err(|e| self.record_err(e))?;
        match val {
            LookupVal::Missing => Ok(Rational::zero()),
            LookupVal::Core(v) => core_value_to_rational(&v),
            LookupVal::Py(obj) => {
                if obj.is_none() {
                    Ok(Rational::zero())
                } else {
                    py_to_rational(self.py, &obj).map_err(|e| self.record_err(e))
                }
            }
        }
    }

    fn attr_eq_non_scalar(&self, attr: &str, value: &ScalarValue) -> Result<bool, ExprError> {
        let val = self.resolve_attr(attr).map_err(|e| self.record_err(e))?;
        let py_target = scalar_to_py(self.py, value).map_err(|e| self.record_err(e))?;
        match val {
            LookupVal::Missing => Ok(matches!(value, ScalarValue::Null)),
            LookupVal::Core(v) => {
                let py_actual = value_to_py(self.py, &v).map_err(|e| self.record_err(e))?;
                py_actual
                    .bind(self.py)
                    .eq(py_target.bind(self.py))
                    .map_err(|e| self.record_err(e))
            }
            LookupVal::Py(obj) => obj
                .eq(py_target.bind(self.py))
                .map_err(|e| self.record_err(e)),
        }
    }

    fn attr_contains(&self, attr: &str, value: &ScalarValue) -> Result<bool, ExprError> {
        let val = self.resolve_attr(attr).map_err(|e| self.record_err(e))?;
        match val {
            LookupVal::Missing => Ok(false),
            LookupVal::Core(v) => core_value_contains(self.py, &v, value),
            LookupVal::Py(obj) => {
                if obj.is_none() {
                    return Ok(false);
                }
                let py_val = scalar_to_py(self.py, value).map_err(|e| self.record_err(e))?;
                obj.contains(py_val.bind(self.py))
                    .map_err(|e| self.record_err(e))
            }
        }
    }

    fn eval_bool_callback(&self, name: &str) -> Result<bool, ExprError> {
        Err(ExprError::MissingCallback(name.to_string()))
    }

    fn eval_formula_callback(&self, name: &str) -> Result<Rational, ExprError> {
        Err(ExprError::MissingCallback(name.to_string()))
    }

    fn jitter_context(&self) -> (i64, i64, i64, &str) {
        let clock = self.rust_clock.unwrap_or_else(|| {
            self.get_clock()
                .ok()
                .and_then(|c| match c {
                    IntVal::Small(n) => Some(n),
                    IntVal::Big(b) => i64::try_from(&b).ok(),
                })
                .unwrap_or(0)
        });
        let (start, end) = match self.time_window {
            Some(TimeWindow::Small(s, e, _)) => (*s, *e),
            Some(TimeWindow::Big(s, e, _)) => {
                (i64::try_from(s).unwrap_or(0), i64::try_from(e).unwrap_or(0))
            }
            None => (0, 0),
        };
        (clock, start, end, self.who.unwrap_or(""))
    }

    fn get_map_rational(
        &self,
        root_attr: &str,
        path: &[String],
    ) -> Result<Option<Rational>, ExprError> {
        // Zero-clone fast path on preloaded Rust PersistentMap
        if let Some(sub) = root_attr.strip_prefix("char.") {
            if let Some(pm) = self.preloaded_char_pm {
                let Some(root) = pm.get(sub) else {
                    return Ok(None);
                };
                return match walk_core_map(root, path) {
                    None | Some(Value::Null) => Ok(None),
                    Some(v) => Ok(Some(core_value_to_rational(v)?)),
                };
            }
        } else if let Some(sub) = root_attr.strip_prefix("global.") {
            if let Some(pm) = self.preloaded_global_pm {
                let Some(root) = pm.get(sub) else {
                    return Ok(None);
                };
                return match walk_core_map(root, path) {
                    None | Some(Value::Null) => Ok(None),
                    Some(v) => Ok(Some(core_value_to_rational(v)?)),
                };
            }
        }
        let val = self.resolve_attr(root_attr).map_err(|e| self.record_err(e))?;
        match val {
            LookupVal::Missing => Ok(None),
            LookupVal::Core(v) => match walk_core_map(&v, path) {
                None | Some(Value::Null) => Ok(None),
                Some(leaf) => Ok(Some(core_value_to_rational(leaf)?)),
            },
            LookupVal::Py(obj) => {
                if obj.is_none() {
                    return Ok(None);
                }
                match walk_py_map(self.py, &obj, path).map_err(|e| self.record_err(e))? {
                    None => Ok(None),
                    Some(leaf) if leaf.is_none() => Ok(None),
                    Some(leaf) => Ok(Some(
                        py_to_rational(self.py, &leaf).map_err(|e| self.record_err(e))?,
                    )),
                }
            }
        }
    }

    fn get_map_attr(
        &self,
        root_attr: &str,
        path: &[String],
    ) -> Result<Option<ScalarValue>, ExprError> {
        if let Some(sub) = root_attr.strip_prefix("char.") {
            if let Some(pm) = self.preloaded_char_pm {
                let Some(root) = pm.get(sub) else {
                    return Ok(Some(ScalarValue::Null));
                };
                return Ok(match walk_core_map(root, path) {
                    None | Some(Value::Null) => Some(ScalarValue::Null),
                    Some(v) => core_value_to_scalar(v),
                });
            }
        } else if let Some(sub) = root_attr.strip_prefix("global.") {
            if let Some(pm) = self.preloaded_global_pm {
                let Some(root) = pm.get(sub) else {
                    return Ok(Some(ScalarValue::Null));
                };
                return Ok(match walk_core_map(root, path) {
                    None | Some(Value::Null) => Some(ScalarValue::Null),
                    Some(v) => core_value_to_scalar(v),
                });
            }
        }
        let val = self.resolve_attr(root_attr).map_err(|e| self.record_err(e))?;
        match val {
            LookupVal::Missing => Ok(Some(ScalarValue::Null)),
            LookupVal::Core(v) => Ok(match walk_core_map(&v, path) {
                None | Some(Value::Null) => Some(ScalarValue::Null),
                Some(leaf) => core_value_to_scalar(leaf),
            }),
            LookupVal::Py(obj) => {
                if obj.is_none() {
                    return Ok(Some(ScalarValue::Null));
                }
                match walk_py_map(self.py, &obj, path).map_err(|e| self.record_err(e))? {
                    None => Ok(Some(ScalarValue::Null)),
                    Some(leaf) => {
                        py_obj_to_map_scalar(self.py, &leaf).map_err(|e| self.record_err(e))
                    }
                }
            }
        }
    }

    fn has_map_present(&self, root_attr: &str, path: &[String]) -> Result<bool, ExprError> {
        if let Some(sub) = root_attr.strip_prefix("char.") {
            if let Some(pm) = self.preloaded_char_pm {
                let Some(root) = pm.get(sub) else {
                    return Ok(false);
                };
                return Ok(match walk_core_map(root, path) {
                    None => false,
                    Some(v) => core_value_is_truthy(v),
                });
            }
        } else if let Some(sub) = root_attr.strip_prefix("global.") {
            if let Some(pm) = self.preloaded_global_pm {
                let Some(root) = pm.get(sub) else {
                    return Ok(false);
                };
                return Ok(match walk_core_map(root, path) {
                    None => false,
                    Some(v) => core_value_is_truthy(v),
                });
            }
        }
        let val = self.resolve_attr(root_attr).map_err(|e| self.record_err(e))?;
        match val {
            LookupVal::Missing => Ok(false),
            LookupVal::Core(v) => Ok(match walk_core_map(&v, path) {
                None => false,
                Some(leaf) => core_value_is_truthy(leaf),
            }),
            LookupVal::Py(obj) => {
                if obj.is_none() {
                    return Ok(false);
                }
                match walk_py_map(self.py, &obj, path).map_err(|e| self.record_err(e))? {
                    None => Ok(false),
                    Some(leaf) => leaf.is_truthy().map_err(|e| self.record_err(e)),
                }
            }
        }
    }

    fn map_has_attr_key(&self, root_attr: &str, key_attr: &str) -> Result<bool, ExprError> {
        // Ultra-fast path for global map keyed by `who`
        if key_attr == "who" {
            let Some(w) = self.who else {
                return Ok(false);
            };
            if let Some(sub) = root_attr.strip_prefix("global.") {
                if let Some(pm) = self.preloaded_global_pm {
                    return Ok(match pm.get(sub) {
                        Some(Value::Map(m)) => {
                            matches!(m.get(w), Some(v) if !matches!(v, Value::Null))
                        }
                        _ => false,
                    });
                }
            }
        }
        let key_opt = self.get_scalar_attr(key_attr)?;
        let Some(ScalarValue::Str(key_str)) = key_opt else {
            return Ok(false);
        };
        if let Some(sub) = root_attr.strip_prefix("char.") {
            if let Some(pm) = self.preloaded_char_pm {
                return Ok(match pm.get(sub) {
                    Some(Value::Map(m)) => {
                        matches!(m.get(key_str.as_str()), Some(v) if !matches!(v, Value::Null))
                    }
                    _ => false,
                });
            }
        } else if let Some(sub) = root_attr.strip_prefix("global.") {
            if let Some(pm) = self.preloaded_global_pm {
                return Ok(match pm.get(sub) {
                    Some(Value::Map(m)) => {
                        matches!(m.get(key_str.as_str()), Some(v) if !matches!(v, Value::Null))
                    }
                    _ => false,
                });
            }
        }
        let val = self.resolve_attr(root_attr).map_err(|e| self.record_err(e))?;
        match val {
            LookupVal::Missing => Ok(false),
            LookupVal::Core(Value::Map(m)) => {
                Ok(matches!(m.get(key_str.as_str()), Some(v) if !matches!(v, Value::Null)))
            }
            LookupVal::Core(_) => Ok(false),
            LookupVal::Py(obj) => {
                if obj.is_none() {
                    return Ok(false);
                }
                let seg = [key_str];
                match walk_py_map(self.py, &obj, &seg).map_err(|e| self.record_err(e))? {
                    None => Ok(false),
                    Some(leaf) => Ok(!leaf.is_none()),
                }
            }
        }
    }
}

fn extract_optional_action_ids(
    obj: Option<&Bound<'_, PyAny>>,
) -> PyResult<Option<BTreeSet<String>>> {
    let Some(val) = obj else {
        return Ok(None);
    };
    if val.is_none() {
        return Ok(None);
    }
    if val.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(
            "action_ids must be an iterable of str, not str",
        ));
    }
    let mut set = BTreeSet::new();
    for item in val.try_iter()? {
        let item = item?;
        let s: String = item.extract()?;
        set.insert(s);
    }
    Ok(Some(set))
}

fn extract_formula_expr(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<FormulaExpr> {
    if let Ok(rust_expr) = obj.downcast::<PyRustFormulaExpr>() {
        return Ok(rust_expr.get().inner.clone());
    }
    let parsed = parse_formula_spec(py, obj, 1)?;
    parsed.validate().map_err(|e| expr_err_to_py(e, None))?;
    Ok(parsed)
}

fn extract_bool_expr(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<BoolExpr> {
    if let Ok(rust_expr) = obj.downcast::<PyRustBoolExpr>() {
        return Ok(rust_expr.get().inner.clone());
    }
    let parsed = parse_bool_spec(py, obj, 1)?;
    parsed.validate().map_err(|e| expr_err_to_py(e, None))?;
    Ok(parsed)
}

fn parse_change_rule_tuple(
    py: Python<'_>,
    item: &Bound<'_, PyAny>,
) -> PyResult<NativeRuleEntry> {
    let tup = item
        .downcast::<PyTuple>()
        .map_err(|_| PyTypeError::new_err("compiled rule entry must be a tuple"))?;
    if tup.len() != 14 {
        return Err(PyValueError::new_err(format!(
            "compiled rule entry expects 14 fields, got {}",
            tup.len()
        )));
    }
    let key: String = tup.get_item(0)?.extract()?;
    let formula = extract_formula_expr(py, &tup.get_item(1)?)?;
    let cond_obj = tup.get_item(2)?;
    let condition = if cond_obj.is_none() {
        None
    } else {
        Some(extract_bool_expr(py, &cond_obj)?)
    };
    let scope_raw: String = tup.get_item(3)?.extract()?;
    let scope = RuleScope::parse(&scope_raw).map_err(PyValueError::new_err)?;
    let mode_raw: String = tup.get_item(4)?.extract()?;
    let mode = RuleMode::parse(&mode_raw).map_err(PyValueError::new_err)?;
    let round_raw: String = tup.get_item(5)?.extract()?;
    let round_mode = RoundMode::parse(&round_raw).map_err(PyValueError::new_err)?;
    let min_obj = tup.get_item(6)?;
    let min_value = if min_obj.is_none() {
        None
    } else {
        Some(py_to_rational(py, &min_obj)?)
    };
    let max_obj = tup.get_item(7)?;
    let max_value = if max_obj.is_none() {
        None
    } else {
        Some(py_to_rational(py, &max_obj)?)
    };
    let action_ids_obj = tup.get_item(8)?;
    let action_ids = extract_optional_action_ids(Some(&action_ids_obj))?;
    let skip_unchanged: bool = tup.get_item(9)?.extract()?;
    let skip_zero: bool = tup.get_item(10)?.extract()?;
    let op_obj = tup.get_item(11)?;
    let op = if op_obj.is_none() {
        None
    } else {
        Some(op_obj.extract::<String>()?)
    };
    let reason_obj = tup.get_item(12)?;
    let reason = py_to_value(py, &reason_obj)?;
    let field_obj = tup.get_item(13)?;
    let field = if field_obj.is_none() {
        None
    } else {
        Some(field_obj.extract::<String>()?)
    };

    let key_arc: Arc<str> = Arc::from(key.as_str());
    let op_arc: Option<Arc<str>> = op.as_deref().map(Arc::from);
    let field_arc: Option<Arc<str>> = field.as_deref().map(Arc::from);

    let rule = CompiledChangeRule {
        key,
        formula,
        condition,
        scope,
        mode,
        round_mode,
        min_value,
        max_value,
        action_ids,
        skip_unchanged,
        skip_zero,
        op,
        reason,
        field,
    };
    rule.validate().map_err(PyValueError::new_err)?;
    Ok(NativeRuleEntry {
        rule,
        key_arc,
        op_arc,
        field_arc,
    })
}

struct PendingFieldPatch {
    who: Option<Arc<str>>,
    key: Arc<str>,
    reason: Value,
    updates: Vec<(Arc<str>, Value)>,
    emitted_idx: usize,
}

fn eval_field_rule_native<'py>(
    py: Python<'py>,
    entry: &NativeRuleEntry,
    field_arc: &Arc<str>,
    target_who: Option<&Arc<str>>,
    ctx: &StateExprContext<'_, 'py>,
    pending_patches: &mut Vec<PendingFieldPatch>,
    emitted: &mut Vec<Effect>,
) -> PyResult<()> {
    let rule = &entry.rule;
    if !rule
        .eval_condition_uncached(ctx)
        .map_err(|e| expr_err_to_py(e, ctx.take_err()))?
    {
        return Ok(());
    }

    let need_current = rule.mode == RuleMode::Add || rule.skip_unchanged;
    let current_rat: Option<Rational> = if need_current {
        let mut from_pending: Option<Option<Rational>> = None;
        for patch in pending_patches.iter() {
            if patch.key.as_ref() == entry.key_arc.as_ref()
                && patch.who.as_deref() == target_who.map(Arc::as_ref)
            {
                if let Some((_, prev_val)) = patch
                    .updates
                    .iter()
                    .find(|(f, _)| f.as_ref() == field_arc.as_ref())
                {
                    from_pending = Some(match prev_val {
                        Value::Null => None,
                        v => Some(core_value_to_rational(v).map_err(|e| expr_err_to_py(e, None))?),
                    });
                }
                break;
            }
        }
        if let Some(hit) = from_pending {
            hit
        } else if let Some(pm) = match rule.scope {
            RuleScope::Character => ctx.preloaded_char_pm,
            RuleScope::Global => ctx.preloaded_global_pm,
        } {
            match pm.get(&rule.key) {
                Some(Value::Map(inner)) => match inner.get(field_arc.as_ref()) {
                    None | Some(Value::Null) => None,
                    Some(Value::Int(IntVal::Small(n))) => Some(Rational::from_i64(*n)),
                    Some(v) => {
                        Some(core_value_to_rational(v).map_err(|e| expr_err_to_py(e, None))?)
                    }
                },
                _ => None,
            }
        } else {
            let lookup = match rule.scope {
                RuleScope::Character => ctx.lookup_char_data(&rule.key)?,
                RuleScope::Global => ctx.lookup_global_data(&rule.key)?,
            };
            match lookup {
                LookupVal::Missing => None,
                LookupVal::Core(Value::Map(inner)) => match inner.get(field_arc.as_ref()) {
                    None | Some(Value::Null) => None,
                    Some(Value::Int(IntVal::Small(n))) => Some(Rational::from_i64(*n)),
                    Some(v) => {
                        Some(core_value_to_rational(v).map_err(|e| expr_err_to_py(e, None))?)
                    }
                },
                LookupVal::Core(_) => None,
                LookupVal::Py(obj) => {
                    if obj.is_none() {
                        None
                    } else {
                        let seg = [field_arc.to_string()];
                        match walk_py_map(py, &obj, &seg)? {
                            None => None,
                            Some(leaf) if leaf.is_none() => None,
                            Some(leaf) => Some(py_to_rational(py, &leaf)?),
                        }
                    }
                }
            }
        }
    } else {
        None
    };

    let Some(coerced) = rule
        .compute_value_fast_after_condition_uncached(current_rat.as_ref(), None, ctx)
        .map_err(|e| expr_err_to_py(e, ctx.take_err()))?
    else {
        return Ok(());
    };
    let new_core = fast_coerced_to_core_value(&coerced);

    if let Some(patch) = pending_patches.iter_mut().find(|p| {
        p.key.as_ref() == entry.key_arc.as_ref() && p.who.as_deref() == target_who.map(Arc::as_ref)
    }) {
        if let Some(slot) = patch
            .updates
            .iter_mut()
            .find(|(f, _)| f.as_ref() == field_arc.as_ref())
        {
            slot.1 = new_core;
        } else {
            patch.updates.push((Arc::clone(field_arc), new_core));
        }
    } else {
        let emitted_idx = emitted.len();
        // Reserve slot in `emitted` to preserve exact first-appearance rule order.
        emitted.push(Effect::Notice {
            port: Arc::from(""),
        });
        pending_patches.push(PendingFieldPatch {
            who: target_who.cloned(),
            key: Arc::clone(&entry.key_arc),
            reason: rule.reason.clone(),
            updates: vec![(Arc::clone(field_arc), new_core)],
            emitted_idx,
        });
    }
    Ok(())
}

fn flush_pending_field_patches(
    pending_patches: &mut Vec<PendingFieldPatch>,
    emitted: &mut [Effect],
) {
    for patch in pending_patches.drain(..) {
        let mut map_mut = PersistentMap::empty().mutate();
        for (f, v) in patch.updates {
            map_mut.set(f, v);
        }
        let patch_map = map_mut.finish();
        emitted[patch.emitted_idx] = Effect::Change(ChangePayload {
            who: patch.who,
            key: patch.key,
            op: Arc::from("patch"),
            operand: Value::Map(patch_map),
            reason: patch.reason,
        });
    }
}

fn eval_single_rule_native<'py>(
    py: Python<'py>,
    entry: &NativeRuleEntry,
    target_who: Option<&Arc<str>>,
    ctx: &StateExprContext<'_, 'py>,
    mut overrides: Option<&mut HashMap<(Option<String>, String), FastCoerced>>,
) -> PyResult<Option<Effect>> {
    let rule = &entry.rule;
    if !rule
        .eval_condition_uncached(ctx)
        .map_err(|e| expr_err_to_py(e, ctx.take_err()))?
    {
        return Ok(None);
    }

    let override_key = overrides
        .as_ref()
        .map(|_| (target_who.map(|w| w.to_string()), rule.key.clone()));

    let need_current = rule.mode == RuleMode::Add || rule.op.is_none();
    let need_exact_old =
        rule.mode == RuleMode::Value && rule.op.is_none() && rule.skip_unchanged;
    let (old_core_opt, current_rat, old_coerced): (
        Option<Value>,
        Option<Rational>,
        Option<FastCoerced>,
    ) = if need_current {
        let override_hit = overrides
            .as_ref()
            .and_then(|map| map.get(override_key.as_ref().expect("override key")))
            .cloned();
        if let Some(prev) = override_hit {
            let old_val = if rule.op.is_none() {
                Some(fast_coerced_to_core_value(&prev))
            } else {
                None
            };
            let cur_rat = if rule.mode == RuleMode::Add {
                Some(prev.as_rational())
            } else {
                None
            };
            let exact_old = if need_exact_old { Some(prev) } else { None };
            (old_val, cur_rat, exact_old)
        } else if let Some(pm) = match rule.scope {
            RuleScope::Character => ctx.preloaded_char_pm,
            RuleScope::Global => ctx.preloaded_global_pm,
        } {
            let val_opt = pm.get(&rule.key);
            let exact_old = if need_exact_old {
                match val_opt {
                    Some(Value::Int(IntVal::Small(n))) => Some(FastCoerced::SmallInt(*n)),
                    Some(Value::Int(IntVal::Big(b))) => Some(FastCoerced::BigInt(b.clone())),
                    Some(Value::Rational(CoreRational::Small(n, d))) => {
                        Some(FastCoerced::Exact(Rational::Small(*n, *d)))
                    }
                    Some(Value::Rational(CoreRational::Big(b))) => {
                        Some(FastCoerced::Exact(Rational::from(b.clone())))
                    }
                    _ => None,
                }
            } else {
                None
            };
            let old_val = if rule.op.is_none() {
                Some(match val_opt {
                    Some(v) => v.clone(),
                    None => Value::Null,
                })
            } else {
                None
            };
            let cur_rat = if rule.mode == RuleMode::Add {
                match val_opt {
                    None | Some(Value::Null) => None,
                    Some(Value::Int(IntVal::Small(n))) => Some(Rational::from_i64(*n)),
                    Some(v) => Some(core_value_to_rational(v).map_err(|e| expr_err_to_py(e, None))?),
                }
            } else {
                None
            };
            (old_val, cur_rat, exact_old)
        } else {
            let lookup = match rule.scope {
                RuleScope::Character => ctx.lookup_char_data(&rule.key)?,
                RuleScope::Global => ctx.lookup_global_data(&rule.key)?,
            };
            let exact_old = if need_exact_old {
                lookup.to_exact_fast_coerced(py)?
            } else {
                None
            };
            let old_val = if rule.op.is_none() {
                Some(lookup.to_core_value(py)?)
            } else {
                None
            };
            let cur_rat = if rule.mode == RuleMode::Add {
                lookup.to_current_rational(py)?
            } else {
                None
            };
            (old_val, cur_rat, exact_old)
        }
    } else {
        (None, None, None)
    };

    let Some(coerced) = rule
        .compute_value_fast_after_condition_uncached(
            current_rat.as_ref(),
            old_coerced.as_ref(),
            ctx,
        )
        .map_err(|e| expr_err_to_py(e, ctx.take_err()))?
    else {
        return Ok(None);
    };

    let new_core = fast_coerced_to_core_value(&coerced);

    let effect = match &entry.op_arc {
        None => Effect::StateChange {
            who: target_who.cloned(),
            key: Arc::clone(&entry.key_arc),
            old: old_core_opt.unwrap_or(Value::Null),
            new: new_core,
        },
        Some(op_arc) => Effect::Change(ChangePayload {
            who: target_who.cloned(),
            key: Arc::clone(&entry.key_arc),
            op: Arc::clone(op_arc),
            operand: new_core,
            reason: rule.reason.clone(),
        }),
    };

    if let (Some(map), Some(key)) = (overrides.as_deref_mut(), override_key) {
        if rule.op.is_none() {
            map.insert(key, coerced);
        }
    }

    Ok(Some(effect))
}

fn run_compiled_action_end<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    spec: &CompiledActionEndSpec,
    effects: &Bound<'py, PyAny>,
) -> PyResult<PyObject> {
    if !spec.enabled.load(Ordering::Relaxed) {
        return Ok(effects.clone().unbind());
    }
    let bindings = engine.bindings();
    let cur_act = bindings.ctx_current_action(py)?;
    if cur_act.is_none() {
        return Ok(effects.clone().unbind());
    }
    if let Ok(rust_act) = cur_act.downcast::<PyRustAction>() {
        let act_inner = &rust_act.get().inner;
        let act_id = act_inner.action_id.as_ref();
        if let Some(allowed) = &spec.action_ids {
            if !allowed.contains(act_id) {
                return Ok(effects.clone().unbind());
            }
        }
        let game = engine.read_boundary(py)?;
        if let Ok(rust_game) = game.downcast::<PyRustGameState>() {
            let rs = &rust_game.get().inner;
            let who_arc = &act_inner.who;
            let ch_opt = rs.characters.get(who_arc.as_ref());
            let ch_pm = ch_opt.map(|c| &c.data);
            let char_ctx = StateExprContext::new_native(
                py,
                &game,
                RuleScope::Character,
                Some(who_arc.as_ref()),
                rs.clock,
                Some(act_inner),
                ch_pm,
                &rs.data,
                None,
            );
            let global_ctx = StateExprContext::new_native(
                py,
                &game,
                RuleScope::Global,
                None,
                rs.clock,
                Some(act_inner),
                ch_pm,
                &rs.data,
                None,
            );
            let mut overrides = if spec.has_dup_targets {
                Some(HashMap::new())
            } else {
                None
            };
            let mut emitted: Vec<Effect> = Vec::new();
            let mut pending_patches: Vec<PendingFieldPatch> = Vec::new();
            for entry in &spec.rules {
                if !entry.rule.matches_action_id(Some(act_id)) {
                    continue;
                }
                match entry.rule.scope {
                    RuleScope::Character => {
                        if ch_opt.is_none() {
                            continue;
                        }
                        if let Some(ref field_arc) = entry.field_arc {
                            eval_field_rule_native(
                                py,
                                entry,
                                field_arc,
                                Some(who_arc),
                                &char_ctx,
                                &mut pending_patches,
                                &mut emitted,
                            )?;
                        } else if let Some(eff) = eval_single_rule_native(
                            py,
                            entry,
                            Some(who_arc),
                            &char_ctx,
                            overrides.as_mut(),
                        )? {
                            emitted.push(eff);
                        }
                    }
                    RuleScope::Global => {
                        if let Some(ref field_arc) = entry.field_arc {
                            eval_field_rule_native(
                                py,
                                entry,
                                field_arc,
                                None,
                                &global_ctx,
                                &mut pending_patches,
                                &mut emitted,
                            )?;
                        } else if let Some(eff) = eval_single_rule_native(
                            py,
                            entry,
                            None,
                            &global_ctx,
                            overrides.as_mut(),
                        )? {
                            emitted.push(eff);
                        }
                    }
                }
            }
            if !pending_patches.is_empty() {
                flush_pending_field_patches(&mut pending_patches, &mut emitted);
            }
            return PyNativeEffectBatch::append_native(
                py,
                effects,
                emitted,
                bindings.effect_classes(),
                bindings.notice_cls(py),
            );
        }
    }
    let act_id_obj = cur_act.getattr(intern!(py, "action_id"))?;
    let act_id: &str = act_id_obj.extract()?;
    if let Some(allowed) = &spec.action_ids {
        if !allowed.contains(act_id) {
            return Ok(effects.clone().unbind());
        }
    }
    let game = engine.read_boundary(py)?;
    let who_obj = cur_act.getattr(intern!(py, "who"))?;
    let who_str: &str = who_obj.extract()?;
    let who_arc: Arc<str> = Arc::from(who_str);
    let chars = game.getattr(intern!(py, "characters"))?;
    let ch_obj = chars.call_method1(intern!(py, "get"), (&who_obj,))?;
    let char_ref = if ch_obj.is_none() { None } else { Some(&ch_obj) };

    let global_src = MapSource::from_py(game.getattr(intern!(py, "data"))?);
    let char_ctx = StateExprContext::new(
        py,
        &game,
        RuleScope::Character,
        Some(who_str),
        char_ref,
        Some(&cur_act),
        Some(act_id),
        None,
        Some(&global_src),
        None,
    );
    let global_ctx = StateExprContext::new(
        py,
        &game,
        RuleScope::Global,
        None,
        char_ref,
        Some(&cur_act),
        Some(act_id),
        None,
        Some(&global_src),
        None,
    );

    let mut overrides = if spec.has_dup_targets {
        Some(HashMap::new())
    } else {
        None
    };
    let mut emitted: Vec<Effect> = Vec::new();
    let mut pending_patches: Vec<PendingFieldPatch> = Vec::new();

    for entry in &spec.rules {
        if !entry.rule.matches_action_id(Some(act_id)) {
            continue;
        }
        match entry.rule.scope {
            RuleScope::Character => {
                if char_ref.is_none() {
                    continue;
                }
                if let Some(ref field_arc) = entry.field_arc {
                    eval_field_rule_native(
                        py,
                        entry,
                        field_arc,
                        Some(&who_arc),
                        &char_ctx,
                        &mut pending_patches,
                        &mut emitted,
                    )?;
                } else if let Some(eff) = eval_single_rule_native(
                    py,
                    entry,
                    Some(&who_arc),
                    &char_ctx,
                    overrides.as_mut(),
                )? {
                    emitted.push(eff);
                }
            }
            RuleScope::Global => {
                if let Some(ref field_arc) = entry.field_arc {
                    eval_field_rule_native(
                        py,
                        entry,
                        field_arc,
                        None,
                        &global_ctx,
                        &mut pending_patches,
                        &mut emitted,
                    )?;
                } else if let Some(eff) = eval_single_rule_native(
                    py,
                    entry,
                    None,
                    &global_ctx,
                    overrides.as_mut(),
                )? {
                    emitted.push(eff);
                }
            }
        }
    }
    if !pending_patches.is_empty() {
        flush_pending_field_patches(&mut pending_patches, &mut emitted);
    }

    PyNativeEffectBatch::append_native(
        py,
        effects,
        emitted,
        bindings.effect_classes(),
        bindings.notice_cls(py),
    )
}

fn run_compiled_time_elapse<'py>(
    py: Python<'py>,
    engine: &PyKernelEngine,
    spec: &CompiledTimeElapseSpec,
    effects: &Bound<'py, PyAny>,
) -> PyResult<PyObject> {
    if !spec.enabled.load(Ordering::Relaxed) {
        return Ok(effects.clone().unbind());
    }
    let bindings = engine.bindings();
    let win_obj = bindings.ctx_current_time_window(py)?;
    if win_obj.is_none() {
        return Ok(effects.clone().unbind());
    }
    let win_tup = win_obj
        .downcast::<PyTuple>()
        .map_err(|_| PyTypeError::new_err("current_time_window must be a 2-tuple of ints"))?;
    if win_tup.len() != 2 {
        return Err(PyValueError::new_err(
            "current_time_window must contain exactly 2 ints",
        ));
    }
    let Some(time_window) =
        TimeWindow::from_py_pair(py, &win_tup.get_item(0)?, &win_tup.get_item(1)?)?
    else {
        return Ok(effects.clone().unbind());
    };

    let game = engine.read_boundary(py)?;
    if let Ok(rust_game) = game.downcast::<PyRustGameState>() {
        let rs = &rust_game.get().inner;
        let mut emitted: Vec<Effect> =
            Vec::with_capacity(spec.global_rules.len() + spec.char_rules.len() * rs.characters.len());

        if !spec.char_rules.is_empty() {
            let sorted_chars = rs.characters.sorted_entries();
            let mut char_overrides = if spec.has_dup_char_targets {
                Some(HashMap::new())
            } else {
                None
            };
            for (who_arc, ch_arc) in sorted_chars {
                let act_id = Some(ch_arc.action.action_id.as_ref());
                if !spec.all_char_rules_unfiltered {
                    let mut any_match = false;
                    for entry in &spec.char_rules {
                        if entry.rule.matches_action_id(act_id) {
                            any_match = true;
                            break;
                        }
                    }
                    if !any_match {
                        continue;
                    }
                }
                let char_ctx = StateExprContext::new_native(
                    py,
                    &game,
                    RuleScope::Character,
                    Some(who_arc.as_ref()),
                    rs.clock,
                    Some(&ch_arc.action),
                    Some(&ch_arc.data),
                    &rs.data,
                    Some(&time_window),
                );
                if let Some(ov) = char_overrides.as_mut() {
                    ov.clear();
                }
                let mut pending_patches: Vec<PendingFieldPatch> = Vec::new();
                for entry in &spec.char_rules {
                    if !spec.all_char_rules_unfiltered && !entry.rule.matches_action_id(act_id) {
                        continue;
                    }
                    if let Some(ref field_arc) = entry.field_arc {
                        eval_field_rule_native(
                            py,
                            entry,
                            field_arc,
                            Some(who_arc),
                            &char_ctx,
                            &mut pending_patches,
                            &mut emitted,
                        )?;
                    } else if let Some(eff) = eval_single_rule_native(
                        py,
                        entry,
                        Some(who_arc),
                        &char_ctx,
                        char_overrides.as_mut(),
                    )? {
                        emitted.push(eff);
                    }
                }
                if !pending_patches.is_empty() {
                    flush_pending_field_patches(&mut pending_patches, &mut emitted);
                }
            }
        }

        if !spec.global_rules.is_empty() {
            let global_ctx = StateExprContext::new_native(
                py,
                &game,
                RuleScope::Global,
                None,
                rs.clock,
                None,
                None,
                &rs.data,
                Some(&time_window),
            );
            let mut global_overrides = if spec.has_dup_global_targets {
                Some(HashMap::new())
            } else {
                None
            };
            let mut pending_patches: Vec<PendingFieldPatch> = Vec::new();
            for entry in &spec.global_rules {
                if let Some(ref field_arc) = entry.field_arc {
                    eval_field_rule_native(
                        py,
                        entry,
                        field_arc,
                        None,
                        &global_ctx,
                        &mut pending_patches,
                        &mut emitted,
                    )?;
                } else if let Some(eff) = eval_single_rule_native(
                    py,
                    entry,
                    None,
                    &global_ctx,
                    global_overrides.as_mut(),
                )? {
                    emitted.push(eff);
                }
            }
            if !pending_patches.is_empty() {
                flush_pending_field_patches(&mut pending_patches, &mut emitted);
            }
        }

        return PyNativeEffectBatch::append_native(
            py,
            effects,
            emitted,
            bindings.effect_classes(),
            bindings.notice_cls(py),
        );
    }

    let global_src = MapSource::from_py(game.getattr(intern!(py, "data"))?);
    let mut emitted: Vec<Effect> = Vec::with_capacity(
        spec.global_rules.len() + spec.char_rules.len() * 64,
    );

    if !spec.char_rules.is_empty() {
        let chars = game.getattr(intern!(py, "characters"))?;
        let items = chars.call_method0(intern!(py, "items"))?;
        let mut sorted_chars: Vec<(Arc<str>, Bound<'py, PyAny>)> =
            Vec::with_capacity(chars.len().unwrap_or(64));
        for pair in items.try_iter()? {
            let pair = pair?;
            let (who_obj, ch_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
            let who_s: &str = who_obj.extract()?;
            sorted_chars.push((Arc::from(who_s), ch_obj));
        }
        sorted_chars.sort_by(|a, b| a.0.as_ref().cmp(b.0.as_ref()));

        let any_action_filter = spec.char_rules.iter().any(|r| r.rule.action_ids.is_some());
        let mut char_overrides = if spec.has_dup_char_targets {
            Some(HashMap::new())
        } else {
            None
        };

        for (who_arc, ch_obj) in &sorted_chars {
            let act_obj_opt = if any_action_filter {
                let act = ch_obj.getattr(intern!(py, "action"))?;
                if act.is_none() { None } else { Some(act) }
            } else {
                None
            };
            let act_id_obj_opt = match &act_obj_opt {
                Some(act) => {
                    let aid = act.getattr(intern!(py, "action_id"))?;
                    if aid.is_none() { None } else { Some(aid) }
                }
                None => None,
            };
            let cached_act_id: Option<&str> = match &act_id_obj_opt {
                Some(aid) => Some(aid.extract::<&str>()?),
                None => None,
            };

            let mut any_match = false;
            for entry in &spec.char_rules {
                if entry.rule.matches_action_id(cached_act_id) {
                    any_match = true;
                    break;
                }
            }
            if !any_match {
                continue;
            }

            let ch_data_obj = ch_obj.getattr(intern!(py, "data"))?;
            let ch_pm_opt = ch_data_obj.downcast::<PyPersistentMap>().ok();
            let ch_pm_ref = ch_pm_opt.map(|pm| &pm.get().inner);

            let char_ctx = StateExprContext::new(
                py,
                &game,
                RuleScope::Character,
                Some(who_arc.as_ref()),
                Some(ch_obj),
                act_obj_opt.as_ref(),
                cached_act_id,
                ch_pm_ref,
                Some(&global_src),
                Some(&time_window),
            );
            if let Some(ov) = char_overrides.as_mut() {
                ov.clear();
            }
            let mut pending_patches: Vec<PendingFieldPatch> = Vec::new();
            for entry in &spec.char_rules {
                if !entry.rule.matches_action_id(cached_act_id) {
                    continue;
                }
                if let Some(ref field_arc) = entry.field_arc {
                    eval_field_rule_native(
                        py,
                        entry,
                        field_arc,
                        Some(who_arc),
                        &char_ctx,
                        &mut pending_patches,
                        &mut emitted,
                    )?;
                } else if let Some(eff) = eval_single_rule_native(
                    py,
                    entry,
                    Some(who_arc),
                    &char_ctx,
                    char_overrides.as_mut(),
                )? {
                    emitted.push(eff);
                }
            }
            if !pending_patches.is_empty() {
                flush_pending_field_patches(&mut pending_patches, &mut emitted);
            }
        }
    }

    if !spec.global_rules.is_empty() {
        let global_ctx = StateExprContext::new(
            py,
            &game,
            RuleScope::Global,
            None,
            None,
            None,
            None,
            None,
            Some(&global_src),
            Some(&time_window),
        );
        let mut global_overrides = if spec.has_dup_global_targets {
            Some(HashMap::new())
        } else {
            None
        };
        let mut pending_patches: Vec<PendingFieldPatch> = Vec::new();
        for entry in &spec.global_rules {
            if let Some(ref field_arc) = entry.field_arc {
                eval_field_rule_native(
                    py,
                    entry,
                    field_arc,
                    None,
                    &global_ctx,
                    &mut pending_patches,
                    &mut emitted,
                )?;
            } else if let Some(eff) = eval_single_rule_native(
                py,
                entry,
                None,
                &global_ctx,
                global_overrides.as_mut(),
            )? {
                emitted.push(eff);
            }
        }
        if !pending_patches.is_empty() {
            flush_pending_field_patches(&mut pending_patches, &mut emitted);
        }
    }

    PyNativeEffectBatch::append_native(
        py,
        effects,
        emitted,
        bindings.effect_classes(),
        bindings.notice_cls(py),
    )
}

#[pyclass(frozen, name = "RustCompiledHook")]
pub(crate) struct PyRustCompiledHook {
    native_id: String,
    slot: Arc<RwLock<Option<Arc<CompiledHookSpec>>>>,
    enabled: Arc<AtomicBool>,
}

impl PyRustCompiledHook {
    fn unregister_inner(&self) -> bool {
        let removed_slot = {
            let mut guard = self.slot.write().expect("compiled hook slot lock poisoned");
            guard.take().is_some()
        };
        let removed_reg = {
            let mut reg = native_callback_registry()
                .write()
                .expect("native callback registry lock poisoned");
            reg.unregister_output_hook(&self.native_id)
        };
        removed_slot || removed_reg
    }
}

impl Drop for PyRustCompiledHook {
    fn drop(&mut self) {
        let _ = self.unregister_inner();
    }
}

#[pymethods]
impl PyRustCompiledHook {
    #[getter]
    fn native_id(&self) -> Option<String> {
        if self.active() {
            Some(self.native_id.clone())
        } else {
            None
        }
    }

    #[getter]
    fn active(&self) -> bool {
        self.slot
            .read()
            .expect("compiled hook slot lock poisoned")
            .is_some()
    }

    #[getter]
    fn enabled(&self) -> bool {
        self.enabled.load(Ordering::Relaxed)
    }

    fn set_enabled(&self, enabled: bool) {
        self.enabled.store(enabled, Ordering::Relaxed);
    }

    fn unregister(&self) -> bool {
        self.unregister_inner()
    }
}

#[pyfunction]
#[pyo3(signature = (rules, action_ids=None, name=None))]
pub(crate) fn expr_register_action_end_hook(
    py: Python<'_>,
    rules: &Bound<'_, PyAny>,
    action_ids: Option<&Bound<'_, PyAny>>,
    name: Option<&str>,
) -> PyResult<PyRustCompiledHook> {
    let top_action_ids = extract_optional_action_ids(action_ids)?;
    let mut parsed_rules = Vec::new();
    for item in rules.try_iter()? {
        let item = item?;
        parsed_rules.push(parse_change_rule_tuple(py, &item)?);
    }
    let has_dup_targets = has_duplicate_rule_keys(&parsed_rules);
    let enabled = Arc::new(AtomicBool::new(true));
    let spec = Arc::new(CompiledHookSpec::ActionEnd(CompiledActionEndSpec {
        action_ids: top_action_ids,
        rules: parsed_rules,
        has_dup_targets,
        enabled: Arc::clone(&enabled),
    }));

    let native_id = allocate_native_id("action_end", name);
    let slot = Arc::new(RwLock::new(Some(spec)));
    let slot_cb = Arc::clone(&slot);

    let callback = Arc::new(
        move |py: Python<'_>,
              engine: &PyKernelEngine,
              effects: &Bound<'_, PyAny>|
              -> PyResult<Option<PyObject>> {
            let active_spec = {
                slot_cb
                    .read()
                    .expect("compiled hook slot lock poisoned")
                    .clone()
            };
            let Some(spec) = active_spec else {
                return Ok(None);
            };
            match spec.as_ref() {
                CompiledHookSpec::ActionEnd(ae) => {
                    run_compiled_action_end(py, engine, ae, effects).map(Some)
                }
                CompiledHookSpec::TimeElapse(_) => Ok(None),
            }
        },
    );

    {
        let mut reg = native_callback_registry()
            .write()
            .expect("native callback registry lock poisoned");
        reg.register_output_hook(native_id.clone(), callback);
    }

    Ok(PyRustCompiledHook {
        native_id,
        slot,
        enabled,
    })
}

#[pyfunction]
#[pyo3(signature = (rules, name=None))]
pub(crate) fn expr_register_time_elapse_hook(
    py: Python<'_>,
    rules: &Bound<'_, PyAny>,
    name: Option<&str>,
) -> PyResult<PyRustCompiledHook> {
    let mut char_rules = Vec::new();
    let mut global_rules = Vec::new();
    for item in rules.try_iter()? {
        let item = item?;
        let entry = parse_change_rule_tuple(py, &item)?;
        match entry.rule.scope {
            RuleScope::Character => char_rules.push(entry),
            RuleScope::Global => {
                if entry.rule.action_ids.is_some() {
                    return Err(PyValueError::new_err(
                        "global-scoped ChangeRule in time_elapse cannot specify action_ids",
                    ));
                }
                global_rules.push(entry);
            }
        }
    }
    let has_dup_char_targets = has_duplicate_rule_keys(&char_rules);
    let has_dup_global_targets = has_duplicate_rule_keys(&global_rules);
    let all_char_rules_unfiltered = char_rules.iter().all(|r| r.rule.action_ids.is_none());
    let enabled = Arc::new(AtomicBool::new(true));
    let spec = Arc::new(CompiledHookSpec::TimeElapse(CompiledTimeElapseSpec {
        char_rules,
        global_rules,
        has_dup_char_targets,
        has_dup_global_targets,
        all_char_rules_unfiltered,
        enabled: Arc::clone(&enabled),
    }));

    let native_id = allocate_native_id("time_elapse", name);
    let slot = Arc::new(RwLock::new(Some(spec)));
    let slot_cb = Arc::clone(&slot);

    let callback = Arc::new(
        move |py: Python<'_>,
              engine: &PyKernelEngine,
              effects: &Bound<'_, PyAny>|
              -> PyResult<Option<PyObject>> {
            let active_spec = {
                slot_cb
                    .read()
                    .expect("compiled hook slot lock poisoned")
                    .clone()
            };
            let Some(spec) = active_spec else {
                return Ok(None);
            };
            match spec.as_ref() {
                CompiledHookSpec::TimeElapse(te) => {
                    run_compiled_time_elapse(py, engine, te, effects).map(Some)
                }
                CompiledHookSpec::ActionEnd(_) => Ok(None),
            }
        },
    );

    {
        let mut reg = native_callback_registry()
            .write()
            .expect("native callback registry lock poisoned");
        reg.register_output_hook(native_id.clone(), callback);
    }

    Ok(PyRustCompiledHook {
        native_id,
        slot,
        enabled,
    })
}

fn value_exact_same(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Null, Value::Null) => true,
        (Value::Bool(x), Value::Bool(y)) => x == y,
        (Value::Int(x), Value::Int(y)) => x == y,
        (Value::Float(x), Value::Float(y)) => x == y,
        (Value::Rational(x), Value::Rational(y)) => x == y,
        (Value::Str(x), Value::Str(y)) => x == y,
        (Value::Seq(xs), Value::Seq(ys)) => {
            xs.len() == ys.len()
                && xs
                    .iter()
                    .zip(ys.iter())
                    .all(|(x, y)| value_exact_same(x, y))
        }
        (Value::Map(xm), Value::Map(ym)) => {
            if xm.ptr_eq(ym) {
                return true;
            }
            if xm.len() != ym.len() {
                return false;
            }
            for (k, xv) in xm.iter() {
                match ym.get(k.as_ref()) {
                    Some(yv) if value_exact_same(xv, yv) => {}
                    _ => return false,
                }
            }
            true
        }
        _ => false,
    }
}

#[pyclass(frozen, name = "RustMapPatchRule")]
pub(crate) struct PyRustMapPatchRule {
    native_id: String,
    active: Arc<AtomicBool>,
}

impl PyRustMapPatchRule {
    fn unregister_inner(&self) -> bool {
        let was_active = self.active.swap(false, Ordering::Relaxed);
        let removed = {
            let mut reg = native_callback_registry()
                .write()
                .expect("native callback registry lock poisoned");
            reg.unregister_batch_rule(&self.native_id)
        };
        was_active || removed
    }
}

impl Drop for PyRustMapPatchRule {
    fn drop(&mut self) {
        let _ = self.unregister_inner();
    }
}

#[pymethods]
impl PyRustMapPatchRule {
    #[getter]
    fn native_id(&self) -> Option<String> {
        if self.active.load(Ordering::Relaxed) {
            Some(self.native_id.clone())
        } else {
            None
        }
    }

    #[getter]
    fn active(&self) -> bool {
        self.active.load(Ordering::Relaxed)
    }

    fn unregister(&self) -> bool {
        self.unregister_inner()
    }
}

#[pyfunction]
#[pyo3(signature = (key, defaults))]
pub(crate) fn expr_register_map_patch_rule(
    py: Python<'_>,
    key: &str,
    defaults: &Bound<'_, PyAny>,
) -> PyResult<PyRustMapPatchRule> {
    if key.is_empty() {
        return Err(PyValueError::new_err(
            "map patch rule key must be a non-empty string",
        ));
    }
    let default_map = match py_to_value(py, defaults)? {
        Value::Map(m) => m,
        _ => {
            return Err(PyTypeError::new_err(
                "map patch rule defaults must be a mapping",
            ));
        }
    };
    let native_id = allocate_native_id("map_patch_rule", Some(key));
    let active = Arc::new(AtomicBool::new(true));
    let active_cb = Arc::clone(&active);

    let callback: NativeBatchRuleFn = Arc::new(
        move |py: Python<'_>,
              batch: &mut RustCommitBatch<'_>,
              payload: &ChangePayload|
              -> Option<PyResult<bool>> {
            if !active_cb.load(Ordering::Relaxed) {
                return None;
            }
            match payload.op.as_ref() {
                "patch" => {
                    let Value::Map(patch_map) = &payload.operand else {
                        return None;
                    };
                    let cur_opt = match batch.get_value(py, payload.who.as_ref(), payload.key.as_ref()) {
                        Ok(v) => v,
                        Err(e) => return Some(Err(e)),
                    };
                    let base_map: &PersistentMap = match cur_opt.as_ref() {
                        None | Some(Value::Null) => &default_map,
                        Some(Value::Map(m)) => m,
                        Some(_) => return None,
                    };
                    let mut changed_any = false;
                    for (field_k, new_v) in patch_map.iter() {
                        match base_map.get(field_k.as_ref()) {
                            Some(cur_v) if value_exact_same(cur_v, new_v) => {}
                            _ => {
                                changed_any = true;
                                break;
                            }
                        }
                    }
                    if !changed_any {
                        return Some(Ok(false));
                    }
                    let mut map_mut = base_map.mutate();
                    for (field_k, new_v) in patch_map.iter() {
                        if let Some(cur_v) = base_map.get(field_k.as_ref()) {
                            if value_exact_same(cur_v, new_v) {
                                continue;
                            }
                        }
                        map_mut.set(field_k.clone(), new_v.clone());
                    }
                    let updated = map_mut.finish();
                    if let Err(e) =
                        batch.set_value(py, payload.who.as_ref(), &payload.key, Value::Map(updated))
                    {
                        return Some(Err(e));
                    }
                    Some(Ok(true))
                }
                "commit" => {
                    let Value::Seq(items) = &payload.operand else {
                        return None;
                    };
                    if items.len() != 2 {
                        return None;
                    }
                    let expected_old = &items[0];
                    let new_val = &items[1];
                    let cur_opt = match batch.get_value(py, payload.who.as_ref(), payload.key.as_ref()) {
                        Ok(v) => v,
                        Err(e) => return Some(Err(e)),
                    };
                    let cur_val = cur_opt.unwrap_or(Value::Null);
                    if !value_exact_same(&cur_val, expected_old) {
                        return None;
                    }
                    if let Err(e) =
                        batch.set_value(py, payload.who.as_ref(), &payload.key, new_val.clone())
                    {
                        return Some(Err(e));
                    }
                    Some(Ok(true))
                }
                _ => None,
            }
        },
    );

    {
        let mut reg = native_callback_registry()
            .write()
            .expect("native callback registry lock poisoned");
        reg.register_batch_rule(native_id.clone(), callback);
    }

    Ok(PyRustMapPatchRule { native_id, active })
}

#[pyclass(frozen, name = "RustCharacterPredicate")]
pub(crate) struct PyRustCharacterPredicate {
    expr: BoolExpr,
    name: Option<String>,
}

#[pymethods]
impl PyRustCharacterPredicate {
    #[staticmethod]
    #[pyo3(signature = (expr, name=None))]
    fn compile(
        py: Python<'_>,
        expr: &Bound<'_, PyAny>,
        name: Option<String>,
    ) -> PyResult<Self> {
        let parsed = extract_bool_expr(py, expr)?;
        if parsed.has_callbacks() {
            return Err(PyValueError::new_err(
                "compiled character predicate does not support dynamic callback nodes",
            ));
        }
        Ok(Self { expr: parsed, name })
    }

    #[getter]
    fn name(&self) -> Option<&str> {
        self.name.as_deref()
    }

    fn evaluate(&self, py: Python<'_>, game: &Bound<'_, PyAny>, who: &str) -> PyResult<bool> {
        let chars = game.getattr("characters")?;
        let ch = chars.call_method1("get", (who,))?;
        if ch.is_none() {
            return Ok(false);
        }
        let ctx = StateExprContext::new(
            py,
            game,
            RuleScope::Character,
            Some(who),
            Some(&ch),
            None,
            None,
            None,
            None,
            None,
        );
        self.expr
            .eval_validated_uncached(&ctx)
            .map_err(|e| expr_err_to_py(e, ctx.take_err()))
    }

    fn evaluate_all(&self, py: Python<'_>, game: &Bound<'_, PyAny>) -> PyResult<Py<PyTuple>> {
        let chars = game.getattr("characters")?;
        let items = chars.call_method0("items")?;
        let mut sorted_chars: Vec<(String, Bound<'_, PyAny>)> = Vec::new();
        for pair in items.try_iter()? {
            let pair = pair?;
            let (who_obj, ch_obj): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
            let who_str: String = who_obj.extract()?;
            sorted_chars.push((who_str, ch_obj));
        }
        sorted_chars.sort_by(|a, b| a.0.cmp(&b.0));

        let global_src = MapSource::from_py(game.getattr("data")?);
        let mut matched: Vec<String> = Vec::new();
        for (who, ch_obj) in &sorted_chars {
            let ctx = StateExprContext::new(
                py,
                game,
                RuleScope::Character,
                Some(who.as_str()),
                Some(ch_obj),
                None,
                None,
                None,
                Some(&global_src),
                None,
            );
            let hit = self
                .expr
                .eval_validated_uncached(&ctx)
                .map_err(|e| expr_err_to_py(e, ctx.take_err()))?;
            if hit {
                matched.push(who.clone());
            }
        }
        Ok(PyTuple::new(py, matched)?.unbind())
    }
}

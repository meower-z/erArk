use std::cell::RefCell;
use std::collections::HashMap;
use std::str::FromStr;

use pure_expr::{
    BigInt, BoolExpr, CmpOp, EvalCache, ExprContext, ExprError, ExtractedCondition, FormulaExpr,
    MAX_EXPR_DEPTH, Rational, ScalarValue,
};
use pyo3::exceptions::{
    PyAttributeError, PyRuntimeError, PyTypeError, PyValueError, PyZeroDivisionError,
};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString, PyTuple};

use crate::{builtins_int, fraction_type, int_dunder_int, str_dunder_str};

pub(crate) fn expr_err_to_py(err: ExprError, py_err: Option<PyErr>) -> PyErr {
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

pub(crate) fn py_int_to_bigint(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<BigInt> {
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

pub(crate) fn py_str_to_string(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<String> {
    if obj.is_exact_instance_of::<PyString>() {
        return obj.extract::<String>();
    }
    let raw = str_dunder_str(py)?.call1((obj,))?;
    raw.extract::<String>()
}

pub(crate) fn py_to_scalar_strict(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<ScalarValue> {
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

pub(crate) fn scalar_to_py(py: Python<'_>, val: &ScalarValue) -> PyResult<PyObject> {
    match val {
        ScalarValue::Null => Ok(py.None()),
        ScalarValue::Bool(b) => Ok(PyBool::new(py, *b).to_owned().into_any().unbind()),
        ScalarValue::Int(big) => bigint_to_py(py, big),
        ScalarValue::Str(s) => Ok(PyString::new(py, s).into_any().unbind()),
    }
}

pub(crate) fn bigint_to_py(py: Python<'_>, big: &BigInt) -> PyResult<PyObject> {
    if let Ok(small) = i64::try_from(big) {
        return Ok(small.into_pyobject(py)?.into_any().unbind());
    }
    Ok(builtins_int(py)?.call1((big.to_string(),))?.unbind())
}

pub(crate) fn py_to_rational(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Rational> {
    if obj.is_instance_of::<PyBool>() {
        return Err(PyTypeError::new_err(
            "formula numeric value must be exact int or Fraction, not bool",
        ));
    }
    if obj.is_instance_of::<PyInt>() {
        return Ok(Rational::from_bigint(py_int_to_bigint(py, obj)?));
    }
    let frac_cls = fraction_type(py)?;
    if obj.is_instance(frac_cls)? {
        let num = py_int_to_bigint(py, &obj.getattr("numerator")?)?;
        let den = py_int_to_bigint(py, &obj.getattr("denominator")?)?;
        return Rational::from_ratio(num, den).map_err(|e| expr_err_to_py(e, None));
    }
    Err(PyTypeError::new_err(format!(
        "formula numeric value must be exact int or Fraction, got {}",
        obj.get_type().name()?
    )))
}

pub(crate) fn rational_to_py(py: Python<'_>, r: &Rational) -> PyResult<PyObject> {
    let cls = fraction_type(py)?;
    let py_n = bigint_to_py(py, r.numer())?;
    let py_d = bigint_to_py(py, r.denom())?;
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

fn ensure_arity(tup: &Bound<'_, PyTuple>, expected: usize, tag: &str) -> PyResult<()> {
    if tup.len() != expected {
        return Err(PyValueError::new_err(format!(
            "expression tag {tag:?} expects {expected} elements, got {}",
            tup.len()
        )));
    }
    Ok(())
}

pub(crate) fn formula_expr_to_spec(py: Python<'_>, expr: &FormulaExpr) -> PyResult<PyObject> {
    match expr {
        FormulaExpr::Const(r) => {
            let py_n = bigint_to_py(py, r.numer())?;
            let py_d = bigint_to_py(py, r.denom())?;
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

pub(crate) fn bool_expr_to_spec(py: Python<'_>, expr: &BoolExpr) -> PyResult<PyObject> {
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
}

#[pyclass(frozen, name = "RustBoolExpr")]
pub(crate) struct PyRustBoolExpr {
    pub(crate) inner: BoolExpr,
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
    pub(crate) inner: FormulaExpr,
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

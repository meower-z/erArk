use clock_timers::{
    TimerError, TimerSpec, clamp_time_elapse as clamp_core,
    next_stop_after as next_stop_core,
};
use erark_core::{IntVal, PersistentMap, Value};
use pyo3::exceptions::{PyOverflowError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyString};

use crate::PyPersistentMap;

fn timer_err_to_py(err: TimerError) -> PyErr {
    match err {
        TimerError::NonPositiveInterval => PyValueError::new_err(err.to_string()),
        TimerError::Overflow => PyOverflowError::new_err(err.to_string()),
    }
}

fn extract_exact_i64(obj: &Bound<'_, PyAny>, name: &str) -> PyResult<i64> {
    if !obj.is_exact_instance_of::<PyInt>() {
        return Err(PyTypeError::new_err(format!("{name} must be an exact int")));
    }
    obj.extract::<i64>()
}

fn parse_value_int(val: &Value, field: &str) -> PyResult<i64> {
    match val {
        Value::Int(IntVal::Small(n)) => Ok(*n),
        Value::Int(IntVal::Big(_)) => Err(PyOverflowError::new_err(format!(
            "timer field {field} overflowed i64"
        ))),
        _ => Err(PyTypeError::new_err(format!(
            "timer field {field} must be an exact int"
        ))),
    }
}

fn parse_map_spec(map: &PersistentMap) -> PyResult<TimerSpec> {
    let Some(Value::Str(kind)) = map.get("kind") else {
        return Err(PyValueError::new_err(
            "timer entry kind must be 'oneshot' or 'periodic'",
        ));
    };
    match kind.as_ref() {
        "oneshot" => {
            let Some(at_val) = map.get("at") else {
                return Err(PyValueError::new_err("oneshot timer missing 'at'"));
            };
            let at = parse_value_int(at_val, "at")?;
            Ok(TimerSpec::one_shot(at))
        }
        "periodic" => {
            let Some(interval_val) = map.get("interval") else {
                return Err(PyValueError::new_err("periodic timer missing 'interval'"));
            };
            let interval = parse_value_int(interval_val, "interval")?;
            let anchor = match map.get("anchor") {
                None => 0,
                Some(anchor_val) => parse_value_int(anchor_val, "anchor")?,
            };
            TimerSpec::periodic(interval, anchor).map_err(timer_err_to_py)
        }
        other => Err(PyValueError::new_err(format!(
            "unknown timer kind: {other:?}"
        ))),
    }
}

fn parse_value_spec(entry: &Value) -> PyResult<TimerSpec> {
    let Value::Map(map) = entry else {
        return Err(PyTypeError::new_err("timer entry must be a mapping"));
    };
    parse_map_spec(map)
}

fn parse_py_spec(entry: &Bound<'_, PyAny>) -> PyResult<TimerSpec> {
    if let Ok(pm) = entry.downcast::<PyPersistentMap>() {
        return parse_map_spec(&pm.borrow().inner);
    }
    let dict = entry
        .downcast::<PyDict>()
        .map_err(|_| PyTypeError::new_err("timer entry must be a mapping"))?;
    let Some(kind_obj) = dict.get_item("kind")? else {
        return Err(PyValueError::new_err(
            "timer entry kind must be 'oneshot' or 'periodic'",
        ));
    };
    let Ok(kind_py) = kind_obj.downcast::<PyString>() else {
        return Err(PyValueError::new_err(
            "timer entry kind must be 'oneshot' or 'periodic'",
        ));
    };
    match kind_py.to_str()? {
        "oneshot" => {
            let Some(at_obj) = dict.get_item("at")? else {
                return Err(PyValueError::new_err("oneshot timer missing 'at'"));
            };
            let at = extract_exact_i64(&at_obj, "at")?;
            Ok(TimerSpec::one_shot(at))
        }
        "periodic" => {
            let Some(interval_obj) = dict.get_item("interval")? else {
                return Err(PyValueError::new_err("periodic timer missing 'interval'"));
            };
            let interval = extract_exact_i64(&interval_obj, "interval")?;
            let anchor = match dict.get_item("anchor")? {
                None => 0,
                Some(anchor_obj) => extract_exact_i64(&anchor_obj, "anchor")?,
            };
            TimerSpec::periodic(interval, anchor).map_err(timer_err_to_py)
        }
        other => Err(PyValueError::new_err(format!(
            "unknown timer kind: {other:?}"
        ))),
    }
}

fn collect_specs(table: &Bound<'_, PyAny>) -> PyResult<Vec<TimerSpec>> {
    if table.is_none() {
        return Ok(Vec::new());
    }
    if let Ok(pm) = table.downcast::<PyPersistentMap>() {
        let map = &pm.borrow().inner;
        let mut specs = Vec::with_capacity(map.len());
        for (_, val) in map.iter() {
            specs.push(parse_value_spec(val)?);
        }
        return Ok(specs);
    }
    if let Ok(dict) = table.downcast::<PyDict>() {
        let mut specs = Vec::with_capacity(dict.len());
        for (_, val) in dict.iter() {
            specs.push(parse_py_spec(&val)?);
        }
        return Ok(specs);
    }
    Err(PyTypeError::new_err(
        "timer table must be a PersistentMap, dict, or None",
    ))
}

#[pyfunction]
pub(crate) fn clock_timers_next_stop(
    table: &Bound<'_, PyAny>,
    now: &Bound<'_, PyAny>,
) -> PyResult<Option<i64>> {
    let now_i64 = extract_exact_i64(now, "now")?;
    let specs = collect_specs(table)?;
    next_stop_core(specs, now_i64).map_err(timer_err_to_py)
}

#[pyfunction]
pub(crate) fn clock_timers_clamp(
    table: &Bound<'_, PyAny>,
    start: &Bound<'_, PyAny>,
    end: &Bound<'_, PyAny>,
) -> PyResult<i64> {
    let start_i64 = extract_exact_i64(start, "start")?;
    let end_i64 = extract_exact_i64(end, "end")?;
    if end_i64 <= start_i64 {
        if !table.is_none()
            && !table.is_instance_of::<PyPersistentMap>()
            && !table.is_instance_of::<PyDict>()
        {
            return Err(PyTypeError::new_err(
                "timer table must be a PersistentMap, dict, or None",
            ));
        }
        return Ok(end_i64);
    }
    let specs = collect_specs(table)?;
    clamp_core(specs, start_i64, end_i64).map_err(timer_err_to_py)
}

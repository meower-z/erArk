use std::collections::BTreeMap;
use std::str::FromStr;
use std::sync::Arc;

use erark_core::{
    CallbackTarget, CodecError, FieldType, IntVal, KeyScope, KeySpec, PersistentMap,
    PluginRegistry, Rational, SchemaError, SchemaRegistry, Value, decode_json, encode_json,
};
use erark_macros::erark_plugin;
use num_bigint::BigInt;
use pyo3::exceptions::{PyKeyError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::GILOnceCell;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple, PyType};

const ABI_VERSION: (u32, u32, u32) = (0, 1, 0);

static FRACTION_CLS: GILOnceCell<Py<PyType>> = GILOnceCell::new();
static MAPPING_ABC: GILOnceCell<Py<PyType>> = GILOnceCell::new();
static ENUM_CLS: GILOnceCell<Py<PyType>> = GILOnceCell::new();
static BUILTINS_INT: GILOnceCell<Py<PyAny>> = GILOnceCell::new();
static STR_DUNDER: GILOnceCell<Py<PyAny>> = GILOnceCell::new();

fn fraction_type(py: Python<'_>) -> PyResult<&Bound<'_, PyType>> {
    let cell = FRACTION_CLS.get_or_try_init(py, || -> PyResult<Py<PyType>> {
        let m = py.import("fractions")?;
        let cls = m.getattr("Fraction")?.downcast_into::<PyType>()?;
        Ok(cls.unbind())
    })?;
    Ok(cell.bind(py))
}

fn mapping_type(py: Python<'_>) -> PyResult<&Bound<'_, PyType>> {
    let cell = MAPPING_ABC.get_or_try_init(py, || -> PyResult<Py<PyType>> {
        let m = py.import("collections.abc")?;
        let cls = m.getattr("Mapping")?.downcast_into::<PyType>()?;
        Ok(cls.unbind())
    })?;
    Ok(cell.bind(py))
}

fn enum_type(py: Python<'_>) -> PyResult<&Bound<'_, PyType>> {
    let cell = ENUM_CLS.get_or_try_init(py, || -> PyResult<Py<PyType>> {
        let m = py.import("enum")?;
        let cls = m.getattr("Enum")?.downcast_into::<PyType>()?;
        Ok(cls.unbind())
    })?;
    Ok(cell.bind(py))
}

fn builtins_int(py: Python<'_>) -> PyResult<&Bound<'_, PyAny>> {
    let cell = BUILTINS_INT.get_or_try_init(py, || -> PyResult<Py<PyAny>> {
        let m = py.import("builtins")?;
        Ok(m.getattr("int")?.unbind())
    })?;
    Ok(cell.bind(py))
}

fn str_dunder_str(py: Python<'_>) -> PyResult<&Bound<'_, PyAny>> {
    let cell = STR_DUNDER.get_or_try_init(py, || -> PyResult<Py<PyAny>> {
        let m = py.import("builtins")?;
        let str_cls = m.getattr("str")?;
        Ok(str_cls.getattr("__str__")?.unbind())
    })?;
    Ok(cell.bind(py))
}

fn extract_str_key(py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<Arc<str>> {
    if key.is_exact_instance_of::<PyString>() {
        let s: &str = key.extract()?;
        return Ok(Arc::from(s));
    }
    if key.is_instance_of::<PyString>() && key.is_instance(enum_type(py)?)? {
        let raw = str_dunder_str(py)?.call1((key,))?;
        let s: &str = raw.extract()?;
        return Ok(Arc::from(s));
    }
    Err(PyTypeError::new_err(format!(
        "JSON key {} is not a str",
        key.repr()?
    )))
}

fn extract_optional_str_key(py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<Option<Arc<str>>> {
    if key.is_exact_instance_of::<PyString>() {
        let s: &str = key.extract()?;
        return Ok(Some(Arc::from(s)));
    }
    if key.is_instance_of::<PyString>() && key.is_instance(enum_type(py)?)? {
        let raw = str_dunder_str(py)?.call1((key,))?;
        let s: &str = raw.extract()?;
        return Ok(Some(Arc::from(s)));
    }
    Ok(None)
}

fn py_int_to_intval(obj: &Bound<'_, PyAny>) -> PyResult<IntVal> {
    if let Ok(small) = obj.extract::<i64>() {
        return Ok(IntVal::Small(small));
    }
    let text = obj.str()?.extract::<String>()?;
    let big = BigInt::from_str(&text)
        .map_err(|e| PyValueError::new_err(format!("invalid integer {text:?}: {e}")))?;
    Ok(IntVal::from_bigint(big))
}

fn py_to_value(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Value> {
    if obj.is_none() {
        return Ok(Value::Null);
    }
    if obj.is_instance_of::<PyBool>() {
        return Ok(Value::Bool(obj.extract::<bool>()?));
    }
    if obj.is_instance_of::<PyInt>() {
        return Ok(Value::Int(py_int_to_intval(obj)?));
    }
    if obj.is_instance_of::<PyFloat>() {
        return Ok(Value::Float(obj.extract::<f64>()?));
    }
    if obj.is_exact_instance_of::<PyString>() {
        let s: &str = obj.extract()?;
        return Ok(Value::Str(Arc::from(s)));
    }
    if let Ok(pm) = obj.downcast::<PyPersistentMap>() {
        return Ok(Value::Map(pm.get().inner.clone()));
    }
    if let Ok(dict) = obj.downcast::<PyDict>() {
        if dict.is_empty() {
            return Ok(Value::Map(PersistentMap::empty()));
        }
        let mut entries = Vec::with_capacity(dict.len());
        for (k, v) in dict.iter() {
            entries.push((extract_str_key(py, &k)?, py_to_value(py, &v)?));
        }
        return Ok(Value::Map(PersistentMap::from_entries(entries)));
    }
    if let Ok(tup) = obj.downcast::<PyTuple>() {
        let mut items = Vec::with_capacity(tup.len());
        for item in tup.iter() {
            items.push(py_to_value(py, &item)?);
        }
        return Ok(Value::Seq(items.into()));
    }
    if let Ok(list) = obj.downcast::<PyList>() {
        let mut items = Vec::with_capacity(list.len());
        for item in list.iter() {
            items.push(py_to_value(py, &item)?);
        }
        return Ok(Value::Seq(items.into()));
    }
    if obj.is_instance(fraction_type(py)?)? {
        let num_obj = obj.getattr("numerator")?;
        let den_obj = obj.getattr("denominator")?;
        let rational = match (py_int_to_intval(&num_obj)?, py_int_to_intval(&den_obj)?) {
            (IntVal::Small(n), IntVal::Small(d)) => Rational::new(n, d),
            (n, d) => Rational::from_big_parts(n.to_bigint(), d.to_bigint()),
        }
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        return Ok(Value::Rational(rational));
    }
    if obj.is_instance_of::<PyString>() && obj.is_instance(enum_type(py)?)? {
        let raw = str_dunder_str(py)?.call1((obj,))?;
        let s: &str = raw.extract()?;
        return Ok(Value::Str(Arc::from(s)));
    }
    if obj.is_instance(mapping_type(py)?)? {
        let items = obj.call_method0("items")?;
        let mut entries = Vec::new();
        for pair in items.try_iter()? {
            let pair = pair?;
            let (k, v): (Bound<'_, PyAny>, Bound<'_, PyAny>) = pair.extract()?;
            entries.push((extract_str_key(py, &k)?, py_to_value(py, &v)?));
        }
        return Ok(Value::Map(PersistentMap::from_entries(entries)));
    }
    Err(PyTypeError::new_err(format!(
        "{} is not a supported persistent value",
        obj.repr()?
    )))
}

fn intval_to_py(py: Python<'_>, val: &IntVal) -> PyResult<PyObject> {
    match val {
        IntVal::Small(n) => Ok(n.into_pyobject(py)?.into_any().unbind()),
        IntVal::Big(b) => Ok(builtins_int(py)?.call1((b.to_string(),))?.unbind()),
    }
}

fn rational_to_py(py: Python<'_>, r: &Rational) -> PyResult<PyObject> {
    let cls = fraction_type(py)?;
    match r {
        Rational::Small(n, d) => Ok(cls.call1((*n, *d))?.unbind()),
        Rational::Big(big) => {
            let py_n = builtins_int(py)?.call1((big.numer().to_string(),))?;
            let py_d = builtins_int(py)?.call1((big.denom().to_string(),))?;
            Ok(cls.call1((py_n, py_d))?.unbind())
        }
    }
}

fn value_to_py(py: Python<'_>, value: &Value) -> PyResult<PyObject> {
    match value {
        Value::Null => Ok(py.None()),
        Value::Bool(b) => Ok(PyBool::new(py, *b).to_owned().into_any().unbind()),
        Value::Int(i) => intval_to_py(py, i),
        Value::Float(f) => Ok(f.into_pyobject(py)?.into_any().unbind()),
        Value::Rational(r) => rational_to_py(py, r),
        Value::Str(s) => Ok(PyString::new(py, s.as_ref()).into_any().unbind()),
        Value::Seq(items) => {
            let mut out = Vec::with_capacity(items.len());
            for item in items.iter() {
                out.push(value_to_py(py, item)?);
            }
            Ok(PyTuple::new(py, out)?.into_any().unbind())
        }
        Value::Map(map) => {
            let py_map = Py::new(py, PyPersistentMap { inner: map.clone() })?;
            Ok(py_map.into_any())
        }
    }
}

fn value_to_plain_py(py: Python<'_>, value: &Value) -> PyResult<PyObject> {
    match value {
        Value::Map(map) => Ok(map_to_py_dict(py, map)?.into_any()),
        Value::Seq(items) => {
            let mut out = Vec::with_capacity(items.len());
            for item in items.iter() {
                out.push(value_to_plain_py(py, item)?);
            }
            Ok(PyTuple::new(py, out)?.into_any().unbind())
        }
        other => value_to_py(py, other),
    }
}

fn map_to_py_dict(py: Python<'_>, map: &PersistentMap) -> PyResult<Py<PyDict>> {
    let dict = PyDict::new(py);
    for (k, v) in map.sorted_entries() {
        dict.set_item(k.as_ref(), value_to_plain_py(py, v)?)?;
    }
    Ok(dict.unbind())
}

#[pyclass(frozen, name = "PersistentMap")]
#[derive(Clone)]
struct PyPersistentMap {
    inner: PersistentMap,
}

#[pymethods]
impl PyPersistentMap {
    #[new]
    #[pyo3(signature = (mapping=None))]
    fn new(py: Python<'_>, mapping: Option<&Bound<'_, PyAny>>) -> PyResult<Self> {
        let Some(obj) = mapping else {
            return Ok(Self {
                inner: PersistentMap::empty(),
            });
        };
        if let Ok(pm) = obj.downcast::<PyPersistentMap>() {
            return Ok(Self {
                inner: pm.get().inner.clone(),
            });
        }
        match py_to_value(py, obj)? {
            Value::Map(inner) => Ok(Self { inner }),
            _ => Err(PyTypeError::new_err(
                "PersistentMap requires a mapping or None",
            )),
        }
    }

    fn __len__(&self) -> usize {
        self.inner.len()
    }

    fn __contains__(&self, py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<bool> {
        let Some(k) = extract_optional_str_key(py, key)? else {
            return Ok(false);
        };
        Ok(self.inner.contains_key(k.as_ref()))
    }

    fn __getitem__(&self, py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<PyObject> {
        let Some(k) = extract_optional_str_key(py, key)? else {
            return Err(PyKeyError::new_err(key.clone().unbind()));
        };
        match self.inner.get(k.as_ref()) {
            Some(val) => value_to_py(py, val),
            None => Err(PyKeyError::new_err(k.to_string())),
        }
    }

    #[pyo3(signature = (key, default=None))]
    fn get(
        &self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        default: Option<PyObject>,
    ) -> PyResult<PyObject> {
        let Some(k) = extract_optional_str_key(py, key)? else {
            return Ok(default.unwrap_or_else(|| py.None()));
        };
        match self.inner.get(k.as_ref()) {
            Some(val) => value_to_py(py, val),
            None => Ok(default.unwrap_or_else(|| py.None())),
        }
    }

    fn keys(&self) -> Vec<String> {
        self.inner
            .sorted_entries()
            .into_iter()
            .map(|(k, _)| k.to_string())
            .collect()
    }

    fn items(&self, py: Python<'_>) -> PyResult<Vec<(String, PyObject)>> {
        let entries = self.inner.sorted_entries();
        let mut out = Vec::with_capacity(entries.len());
        for (k, v) in entries {
            out.push((k.to_string(), value_to_py(py, v)?));
        }
        Ok(out)
    }

    fn __iter__(&self, py: Python<'_>) -> PyResult<PyObject> {
        let keys = PyList::new(py, self.keys())?;
        Ok(keys.call_method0("__iter__")?.unbind())
    }

    fn __eq__(&self, py: Python<'_>, other: &Bound<'_, PyAny>) -> PyResult<PyObject> {
        if let Ok(other_map) = other.downcast::<PyPersistentMap>() {
            let equal = self.inner == other_map.get().inner;
            return Ok(PyBool::new(py, equal).to_owned().into_any().unbind());
        }
        Ok(py.NotImplemented())
    }

    fn __repr__(&self) -> String {
        format!(
            "PersistentMap(len={}, id={:#x})",
            self.inner.len(),
            self.inner.identity_id()
        )
    }

    fn identity_id(&self) -> usize {
        self.inner.identity_id()
    }

    fn set(
        &self,
        py: Python<'_>,
        key: &Bound<'_, PyAny>,
        val: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let k = extract_str_key(py, key)?;
        let v = py_to_value(py, val)?;
        Ok(Self {
            inner: self.inner.insert(k, v),
        })
    }

    fn delete(&self, py: Python<'_>, key: &Bound<'_, PyAny>) -> PyResult<Self> {
        let Some(k) = extract_optional_str_key(py, key)? else {
            return Err(PyKeyError::new_err(key.clone().unbind()));
        };
        if !self.inner.contains_key(k.as_ref()) {
            return Err(PyKeyError::new_err(k.to_string()));
        }
        Ok(Self {
            inner: self.inner.remove(k.as_ref()),
        })
    }

    fn to_dict(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        map_to_py_dict(py, &self.inner)
    }
}

fn parse_field_type(py: Python<'_>, spec: &Bound<'_, PyAny>) -> PyResult<FieldType> {
    if let Ok(name) = spec.extract::<&str>() {
        return match name {
            "null" => Ok(FieldType::Null),
            "bool" => Ok(FieldType::Bool),
            "int" => Ok(FieldType::Int),
            "float" => Ok(FieldType::Float),
            "rational" => Ok(FieldType::Rational),
            "str" => Ok(FieldType::Str),
            "json_tree" => Ok(FieldType::JsonTree),
            other => Err(PyValueError::new_err(format!(
                "unknown primitive field type {other:?}"
            ))),
        };
    }
    if let Ok(dict) = spec.downcast::<PyDict>() {
        if dict.len() != 1 {
            return Err(PyValueError::new_err(
                "composite type_spec dict must contain exactly one tag key",
            ));
        }
        let (k_obj, v_obj) = dict.iter().next().expect("checked len == 1");
        let tag = extract_str_key(py, &k_obj)?;
        return match tag.as_ref() {
            "list" => Ok(FieldType::List(Box::new(parse_field_type(py, &v_obj)?))),
            "typed_map" => Ok(FieldType::TypedMap(Box::new(parse_field_type(py, &v_obj)?))),
            "optional" => Ok(FieldType::Optional(Box::new(parse_field_type(py, &v_obj)?))),
            "tuple" => {
                let mut elems = Vec::new();
                if let Ok(list) = v_obj.downcast::<PyList>() {
                    for item in list.iter() {
                        elems.push(parse_field_type(py, &item)?);
                    }
                } else if let Ok(tup) = v_obj.downcast::<PyTuple>() {
                    for item in tup.iter() {
                        elems.push(parse_field_type(py, &item)?);
                    }
                } else {
                    return Err(PyTypeError::new_err(
                        "tuple type_spec requires a list or tuple of element types",
                    ));
                }
                Ok(FieldType::Tuple(elems))
            }
            "record" => {
                let Ok(fields_dict) = v_obj.downcast::<PyDict>() else {
                    return Err(PyTypeError::new_err(
                        "record type_spec requires a dict of field names to field types",
                    ));
                };
                let mut fields = BTreeMap::new();
                for (fk, fv) in fields_dict.iter() {
                    let fname = extract_str_key(py, &fk)?;
                    fields.insert(fname, parse_field_type(py, &fv)?);
                }
                Ok(FieldType::Record(fields))
            }
            other => Err(PyValueError::new_err(format!(
                "unknown composite field type tag {other:?}"
            ))),
        };
    }
    Err(PyTypeError::new_err(
        "type_spec must be a primitive type name str or a single-key composite dict",
    ))
}

fn schema_err_to_py(err: SchemaError) -> PyErr {
    match err {
        SchemaError::UnknownKey { .. } => PyKeyError::new_err(err.to_string()),
        other => PyValueError::new_err(other.to_string()),
    }
}

#[pyclass(name = "SchemaRegistry")]
struct PySchemaRegistry {
    inner: SchemaRegistry,
}

#[pymethods]
impl PySchemaRegistry {
    #[new]
    fn new() -> Self {
        Self {
            inner: SchemaRegistry::new(),
        }
    }

    #[pyo3(signature = (name, scope, type_spec, default, has_rule=false))]
    fn register_key(
        &mut self,
        py: Python<'_>,
        name: String,
        scope: &str,
        type_spec: &Bound<'_, PyAny>,
        default: &Bound<'_, PyAny>,
        has_rule: bool,
    ) -> PyResult<()> {
        let parsed_scope = KeyScope::parse(scope).map_err(schema_err_to_py)?;
        let field_type = parse_field_type(py, type_spec)?;
        let default_val = py_to_value(py, default)?;
        let spec = KeySpec::new(name, parsed_scope, field_type, default_val, has_rule);
        self.inner.register_key(spec).map_err(schema_err_to_py)?;
        Ok(())
    }

    fn slot_of(&self, scope: &str, name: &str) -> PyResult<Option<u32>> {
        let parsed_scope = KeyScope::parse(scope).map_err(schema_err_to_py)?;
        Ok(self.inner.slot_of(parsed_scope, name).map(|s| s.0))
    }

    fn validate(
        &self,
        py: Python<'_>,
        scope: &str,
        name: &str,
        value: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let parsed_scope = KeyScope::parse(scope).map_err(schema_err_to_py)?;
        let val = py_to_value(py, value)?;
        self.inner
            .validate(parsed_scope, name, &val)
            .map_err(schema_err_to_py)
    }

    fn default_of(&self, py: Python<'_>, scope: &str, name: &str) -> PyResult<PyObject> {
        let parsed_scope = KeyScope::parse(scope).map_err(schema_err_to_py)?;
        let val = self
            .inner
            .default_of(parsed_scope, name)
            .map_err(schema_err_to_py)?;
        value_to_py(py, val)
    }

    fn keys(&self, scope: &str) -> PyResult<Vec<String>> {
        let parsed_scope = KeyScope::parse(scope).map_err(schema_err_to_py)?;
        Ok(self
            .inner
            .keys(parsed_scope)
            .iter()
            .map(|k| k.to_string())
            .collect())
    }
}

#[pyfunction]
fn backend_info() -> BTreeMap<String, String> {
    let mut info = BTreeMap::new();
    info.insert("backend".to_string(), "rust".to_string());
    info.insert(
        "abi_version".to_string(),
        format!("{}.{}.{}", ABI_VERSION.0, ABI_VERSION.1, ABI_VERSION.2),
    );
    info.insert(
        "crate_version".to_string(),
        env!("CARGO_PKG_VERSION").to_string(),
    );
    info.insert("abi3".to_string(), "py312".to_string());
    info
}

#[pyfunction]
fn freeze_value(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<PyObject> {
    let val = py_to_value(py, obj)?;
    value_to_py(py, &val)
}

#[pyfunction]
fn encode_json_value(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<String> {
    let val = py_to_value(py, obj)?;
    encode_json(&val).map_err(|err| match err {
        CodecError::ReservedFracObject => PyTypeError::new_err(err.to_string()),
        other => PyValueError::new_err(other.to_string()),
    })
}

#[pyfunction]
#[pyo3(signature = (raw_json, tagged=true))]
fn decode_json_value(py: Python<'_>, raw_json: &str, tagged: bool) -> PyResult<PyObject> {
    let val = decode_json(raw_json, tagged).map_err(|e| PyValueError::new_err(e.to_string()))?;
    value_to_py(py, &val)
}

#[erark_plugin("sample_bridge_plugin")]
mod sample_bridge_plugin {
    use erark_core::{FieldType, Rational, Value};

    #[state_schema(
        scope = "global",
        key = "sample.ticks",
        field_type = FieldType::Int,
        default = Value::from(0i64),
        has_rule = true
    )]
    pub const SAMPLE_TICKS: &str = "sample.ticks";

    #[state_schema(
        scope = "character",
        key = "sample.weight",
        field_type = FieldType::Rational,
        default = Value::Rational(Rational::one())
    )]
    pub const SAMPLE_WEIGHT: &str = "sample.weight";

    #[action("sample.noop", priority = 1)]
    pub fn on_noop() {}

    #[action_end("sample.noop")]
    pub fn on_noop_end() {}

    #[input_hook("kernel.step_in")]
    pub fn on_step_in() {}

    #[output_hook("kernel.step_out")]
    pub fn on_step_out() {}

    #[state_rule("sample.ticks")]
    pub fn on_ticks_rule() {}

    #[index_maintainer("sample.by_weight", scope = "character", watches = ["sample.weight"])]
    pub fn on_weight_index() {}

    #[kernel_event("kernel.reset")]
    pub fn on_reset() {}
}

#[pyfunction]
fn sample_macro_plugin_manifest(py: Python<'_>) -> PyResult<Py<PyDict>> {
    let _ = (sample_bridge_plugin::SAMPLE_TICKS, sample_bridge_plugin::SAMPLE_WEIGHT);
    sample_bridge_plugin::on_noop();
    sample_bridge_plugin::on_noop_end();
    sample_bridge_plugin::on_step_in();
    sample_bridge_plugin::on_step_out();
    sample_bridge_plugin::on_ticks_rule();
    sample_bridge_plugin::on_weight_index();
    sample_bridge_plugin::on_reset();

    let manifest = sample_bridge_plugin::plugin_manifest();
    let mut registry = PluginRegistry::new();
    registry
        .load(manifest.clone())
        .map_err(|e| PyValueError::new_err(e.to_string()))?;

    let root = PyDict::new(py);
    root.set_item("name", manifest.name.as_ref())?;

    let schemas_list = PyList::empty(py);
    for spec in &manifest.schemas {
        let row = PyDict::new(py);
        row.set_item("name", spec.name.as_ref())?;
        row.set_item("scope", spec.scope.as_str())?;
        row.set_item("has_rule", spec.has_rule)?;
        row.set_item("default", value_to_py(py, &spec.default)?)?;
        schemas_list.append(row)?;
    }
    root.set_item("schemas", schemas_list)?;

    let hooks_list = PyList::empty(py);
    for hook in &manifest.hooks {
        let row = PyDict::new(py);
        row.set_item("kind", hook.kind.as_str())?;
        row.set_item("target", hook.target_name.as_ref())?;
        row.set_item("priority", hook.priority)?;
        let callback_str = match &hook.callback {
            CallbackTarget::RustNative(sym) => format!("rust:{sym}"),
            CallbackTarget::ExternalHandle(id) => format!("ext:{id}"),
        };
        row.set_item("callback", callback_str)?;
        let meta = PyDict::new(py);
        for (mk, mv) in &hook.metadata {
            meta.set_item(mk.as_ref(), mv.as_ref())?;
        }
        row.set_item("metadata", meta)?;
        hooks_list.append(row)?;
    }
    root.set_item("hooks", hooks_list)?;

    Ok(root.unbind())
}

#[pymodule]
fn _erark_rust(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ABI_VERSION", ABI_VERSION)?;
    m.add_class::<PyPersistentMap>()?;
    m.add_class::<PySchemaRegistry>()?;
    m.add_function(wrap_pyfunction!(backend_info, m)?)?;
    m.add_function(wrap_pyfunction!(freeze_value, m)?)?;
    m.add_function(wrap_pyfunction!(encode_json_value, m)?)?;
    m.add_function(wrap_pyfunction!(decode_json_value, m)?)?;
    m.add_function(wrap_pyfunction!(sample_macro_plugin_manifest, m)?)?;
    Ok(())
}

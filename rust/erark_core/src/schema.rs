use std::collections::BTreeMap;
use std::fmt;
use std::sync::Arc;

use crate::value::Value;

/// Composable recursive type descriptor for schema-checked state fields.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum FieldType {
    Null,
    Bool,
    Int,
    Float,
    Rational,
    Str,
    List(Box<FieldType>),
    Tuple(Vec<FieldType>),
    TypedMap(Box<FieldType>),
    Record(BTreeMap<Arc<str>, FieldType>),
    Optional(Box<FieldType>),
    JsonTree,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum KeyScope {
    Global,
    Character,
}

impl KeyScope {
    pub fn as_str(&self) -> &'static str {
        match self {
            KeyScope::Global => "global",
            KeyScope::Character => "character",
        }
    }

    pub fn parse(raw: &str) -> Result<Self, SchemaError> {
        match raw {
            "global" => Ok(KeyScope::Global),
            "character" => Ok(KeyScope::Character),
            other => Err(SchemaError::InvalidScope(other.to_string())),
        }
    }
}

impl fmt::Display for KeyScope {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct SlotId(pub u32);

#[derive(Clone, Debug, PartialEq)]
pub struct KeySpec {
    pub name: Arc<str>,
    pub scope: KeyScope,
    pub field_type: FieldType,
    pub default: Value,
    pub has_rule: bool,
}

impl KeySpec {
    pub fn new(
        name: impl Into<Arc<str>>,
        scope: KeyScope,
        field_type: FieldType,
        default: Value,
        has_rule: bool,
    ) -> Self {
        Self {
            name: name.into(),
            scope,
            field_type,
            default,
            has_rule,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SchemaError {
    EmptyKeyName,
    InvalidScope(String),
    DuplicateKey {
        scope: KeyScope,
        name: String,
    },
    UnknownKey {
        scope: KeyScope,
        name: String,
    },
    InvalidDefault {
        scope: KeyScope,
        name: String,
        reason: String,
    },
    ValidationFailed {
        path: String,
        expected: String,
        actual: String,
    },
    TupleLengthMismatch {
        path: String,
        expected: usize,
        actual: usize,
    },
    MissingRecordField {
        path: String,
        field: String,
    },
    UnexpectedRecordField {
        path: String,
        field: String,
    },
}

impl fmt::Display for SchemaError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            SchemaError::EmptyKeyName => write!(f, "schema key name cannot be empty"),
            SchemaError::InvalidScope(s) => write!(f, "invalid key scope: {s:?}"),
            SchemaError::DuplicateKey { scope, name } => {
                write!(f, "duplicate schema key {name:?} in scope {scope}")
            }
            SchemaError::UnknownKey { scope, name } => {
                write!(f, "unknown schema key {name:?} in scope {scope}")
            }
            SchemaError::InvalidDefault {
                scope,
                name,
                reason,
            } => write!(
                f,
                "invalid default for {scope} key {name:?}: {reason}"
            ),
            SchemaError::ValidationFailed {
                path,
                expected,
                actual,
            } => write!(f, "validation failed at {path}: expected {expected}, got {actual}"),
            SchemaError::TupleLengthMismatch {
                path,
                expected,
                actual,
            } => write!(
                f,
                "tuple length mismatch at {path}: expected {expected}, got {actual}"
            ),
            SchemaError::MissingRecordField { path, field } => {
                write!(f, "missing required record field {field:?} at {path}")
            }
            SchemaError::UnexpectedRecordField { path, field } => {
                write!(f, "unexpected record field {field:?} at {path}")
            }
        }
    }
}

impl std::error::Error for SchemaError {}

fn value_kind(value: &Value) -> &'static str {
    match value {
        Value::Null => "null",
        Value::Bool(_) => "bool",
        Value::Int(_) => "int",
        Value::Float(_) => "float",
        Value::Rational(_) => "rational",
        Value::Str(_) => "str",
        Value::Seq(_) => "seq",
        Value::Map(_) => "map",
    }
}

fn validate_at(field_type: &FieldType, value: &Value, path: &str) -> Result<(), SchemaError> {
    match field_type {
        FieldType::Null => match value {
            Value::Null => Ok(()),
            _ => Err(SchemaError::ValidationFailed {
                path: path.to_string(),
                expected: "null".to_string(),
                actual: value_kind(value).to_string(),
            }),
        },
        FieldType::Bool => match value {
            Value::Bool(_) => Ok(()),
            _ => Err(SchemaError::ValidationFailed {
                path: path.to_string(),
                expected: "bool".to_string(),
                actual: value_kind(value).to_string(),
            }),
        },
        FieldType::Int => match value {
            Value::Int(_) => Ok(()),
            _ => Err(SchemaError::ValidationFailed {
                path: path.to_string(),
                expected: "int".to_string(),
                actual: value_kind(value).to_string(),
            }),
        },
        FieldType::Float => match value {
            Value::Float(_) => Ok(()),
            _ => Err(SchemaError::ValidationFailed {
                path: path.to_string(),
                expected: "float".to_string(),
                actual: value_kind(value).to_string(),
            }),
        },
        FieldType::Rational => match value {
            Value::Rational(_) => Ok(()),
            _ => Err(SchemaError::ValidationFailed {
                path: path.to_string(),
                expected: "rational".to_string(),
                actual: value_kind(value).to_string(),
            }),
        },
        FieldType::Str => match value {
            Value::Str(_) => Ok(()),
            _ => Err(SchemaError::ValidationFailed {
                path: path.to_string(),
                expected: "str".to_string(),
                actual: value_kind(value).to_string(),
            }),
        },
        FieldType::List(elem_ty) => match value {
            Value::Seq(items) => {
                for (idx, item) in items.iter().enumerate() {
                    validate_at(elem_ty, item, &format!("{path}[{idx}]"))?;
                }
                Ok(())
            }
            _ => Err(SchemaError::ValidationFailed {
                path: path.to_string(),
                expected: "list".to_string(),
                actual: value_kind(value).to_string(),
            }),
        },
        FieldType::Tuple(elem_tys) => match value {
            Value::Seq(items) => {
                if items.len() != elem_tys.len() {
                    return Err(SchemaError::TupleLengthMismatch {
                        path: path.to_string(),
                        expected: elem_tys.len(),
                        actual: items.len(),
                    });
                }
                for (idx, (ty, item)) in elem_tys.iter().zip(items.iter()).enumerate() {
                    validate_at(ty, item, &format!("{path}[{idx}]"))?;
                }
                Ok(())
            }
            _ => Err(SchemaError::ValidationFailed {
                path: path.to_string(),
                expected: "tuple".to_string(),
                actual: value_kind(value).to_string(),
            }),
        },
        FieldType::TypedMap(val_ty) => match value {
            Value::Map(map) => {
                for (k, v) in map.sorted_entries() {
                    validate_at(val_ty, v, &format!("{path}.{k}"))?;
                }
                Ok(())
            }
            _ => Err(SchemaError::ValidationFailed {
                path: path.to_string(),
                expected: "typed_map".to_string(),
                actual: value_kind(value).to_string(),
            }),
        },
        FieldType::Record(fields) => match value {
            Value::Map(map) => {
                for (k, _) in map.sorted_entries() {
                    if !fields.contains_key(k) {
                        return Err(SchemaError::UnexpectedRecordField {
                            path: path.to_string(),
                            field: k.to_string(),
                        });
                    }
                }
                for (field_name, field_ty) in fields {
                    match map.get(field_name.as_ref()) {
                        Some(v) => validate_at(field_ty, v, &format!("{path}.{field_name}"))?,
                        None => {
                            return Err(SchemaError::MissingRecordField {
                                path: path.to_string(),
                                field: field_name.to_string(),
                            });
                        }
                    }
                }
                Ok(())
            }
            _ => Err(SchemaError::ValidationFailed {
                path: path.to_string(),
                expected: "record".to_string(),
                actual: value_kind(value).to_string(),
            }),
        },
        FieldType::Optional(inner) => {
            if matches!(value, Value::Null) {
                Ok(())
            } else {
                validate_at(inner, value, path)
            }
        }
        FieldType::JsonTree => match value {
            Value::Null
            | Value::Bool(_)
            | Value::Int(_)
            | Value::Float(_)
            | Value::Rational(_)
            | Value::Str(_) => Ok(()),
            Value::Seq(items) => {
                for (idx, item) in items.iter().enumerate() {
                    validate_at(&FieldType::JsonTree, item, &format!("{path}[{idx}]"))?;
                }
                Ok(())
            }
            Value::Map(map) => {
                for (k, v) in map.sorted_entries() {
                    validate_at(&FieldType::JsonTree, v, &format!("{path}.{k}"))?;
                }
                Ok(())
            }
        },
    }
}

pub fn validate_value(field_type: &FieldType, value: &Value) -> Result<(), SchemaError> {
    validate_at(field_type, value, "$")
}

#[derive(Clone, Debug, Default, PartialEq)]
struct ScopeTable {
    specs: BTreeMap<Arc<str>, KeySpec>,
    slots: BTreeMap<Arc<str>, SlotId>,
    order: Vec<Arc<str>>,
}

impl ScopeTable {
    fn recompile(&mut self) {
        self.slots.clear();
        self.order.clear();
        for (idx, key) in self.specs.keys().enumerate() {
            let slot = SlotId(idx as u32);
            self.slots.insert(key.clone(), slot);
            self.order.push(key.clone());
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct CompiledSchema {
    pub global_slots: Vec<KeySpec>,
    pub character_slots: Vec<KeySpec>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct SchemaSnapshot {
    global: ScopeTable,
    character: ScopeTable,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct SchemaRegistry {
    global: ScopeTable,
    character: ScopeTable,
}

impl SchemaRegistry {
    pub fn new() -> Self {
        Self::default()
    }

    fn table(&self, scope: KeyScope) -> &ScopeTable {
        match scope {
            KeyScope::Global => &self.global,
            KeyScope::Character => &self.character,
        }
    }

    fn table_mut(&mut self, scope: KeyScope) -> &mut ScopeTable {
        match scope {
            KeyScope::Global => &mut self.global,
            KeyScope::Character => &mut self.character,
        }
    }

    pub fn register_key(&mut self, spec: KeySpec) -> Result<SlotId, SchemaError> {
        if spec.name.is_empty() {
            return Err(SchemaError::EmptyKeyName);
        }
        if self.table(spec.scope).specs.contains_key(&spec.name) {
            return Err(SchemaError::DuplicateKey {
                scope: spec.scope,
                name: spec.name.to_string(),
            });
        }
        if let Err(err) = validate_value(&spec.field_type, &spec.default) {
            return Err(SchemaError::InvalidDefault {
                scope: spec.scope,
                name: spec.name.to_string(),
                reason: err.to_string(),
            });
        }
        let scope = spec.scope;
        let name = spec.name.clone();
        let table = self.table_mut(scope);
        table.specs.insert(name.clone(), spec);
        table.recompile();
        Ok(table.slots[&name])
    }

    pub fn slot_of(&self, scope: KeyScope, name: &str) -> Option<SlotId> {
        self.table(scope).slots.get(name).copied()
    }

    pub fn spec_of(&self, scope: KeyScope, name: &str) -> Option<&KeySpec> {
        self.table(scope).specs.get(name)
    }

    pub fn default_of(&self, scope: KeyScope, name: &str) -> Result<&Value, SchemaError> {
        self.table(scope)
            .specs
            .get(name)
            .map(|spec| &spec.default)
            .ok_or_else(|| SchemaError::UnknownKey {
                scope,
                name: name.to_string(),
            })
    }

    pub fn validate(&self, scope: KeyScope, name: &str, value: &Value) -> Result<(), SchemaError> {
        let spec = self
            .table(scope)
            .specs
            .get(name)
            .ok_or_else(|| SchemaError::UnknownKey {
                scope,
                name: name.to_string(),
            })?;
        validate_at(&spec.field_type, value, name)
    }

    pub fn keys(&self, scope: KeyScope) -> &[Arc<str>] {
        &self.table(scope).order
    }

    pub fn compile(&self) -> CompiledSchema {
        let global_slots = self
            .global
            .order
            .iter()
            .map(|k| self.global.specs[k].clone())
            .collect();
        let character_slots = self
            .character
            .order
            .iter()
            .map(|k| self.character.specs[k].clone())
            .collect();
        CompiledSchema {
            global_slots,
            character_slots,
        }
    }

    pub fn snapshot(&self) -> SchemaSnapshot {
        SchemaSnapshot {
            global: self.global.clone(),
            character: self.character.clone(),
        }
    }

    pub fn rollback(&mut self, snapshot: SchemaSnapshot) {
        self.global = snapshot.global;
        self.character = snapshot.character;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::rational::Rational;
    use crate::value::PersistentMap;

    #[test]
    fn deterministic_slot_compilation_and_scope_isolation() {
        let mut reg = SchemaRegistry::new();
        reg.register_key(KeySpec::new(
            "zeta",
            KeyScope::Global,
            FieldType::Int,
            Value::from(0i64),
            false,
        ))
        .unwrap();
        reg.register_key(KeySpec::new(
            "alpha",
            KeyScope::Global,
            FieldType::Bool,
            Value::Bool(false),
            true,
        ))
        .unwrap();
        // Same key name in another scope is permitted.
        reg.register_key(KeySpec::new(
            "alpha",
            KeyScope::Character,
            FieldType::Str,
            Value::from(""),
            false,
        ))
        .unwrap();

        assert_eq!(reg.slot_of(KeyScope::Global, "alpha"), Some(SlotId(0)));
        assert_eq!(reg.slot_of(KeyScope::Global, "zeta"), Some(SlotId(1)));
        assert_eq!(reg.slot_of(KeyScope::Character, "alpha"), Some(SlotId(0)));
        assert_eq!(reg.slot_of(KeyScope::Character, "zeta"), None);

        // Duplicate key in the same scope is rejected.
        let dup = reg.register_key(KeySpec::new(
            "alpha",
            KeyScope::Global,
            FieldType::Int,
            Value::from(1i64),
            false,
        ));
        assert!(matches!(dup, Err(SchemaError::DuplicateKey { .. })));

        // Invalid default is rejected at registration time.
        let bad_default = reg.register_key(KeySpec::new(
            "broken",
            KeyScope::Global,
            FieldType::Int,
            Value::Bool(true),
            false,
        ));
        assert!(matches!(bad_default, Err(SchemaError::InvalidDefault { .. })));
    }

    #[test]
    fn recursive_types_and_multi_layer_json_tree() {
        let mut record_fields = BTreeMap::new();
        record_fields.insert(Arc::from("id"), FieldType::Str);
        record_fields.insert(
            Arc::from("ratio"),
            FieldType::Optional(Box::new(FieldType::Rational)),
        );
        record_fields.insert(
            Arc::from("pair"),
            FieldType::Tuple(vec![FieldType::Int, FieldType::List(Box::new(FieldType::Str))]),
        );
        record_fields.insert(
            Arc::from("scores"),
            FieldType::TypedMap(Box::new(FieldType::Float)),
        );
        record_fields.insert(Arc::from("payload"), FieldType::JsonTree);

        let schema_ty = FieldType::Record(record_fields);

        let deep_tree = Value::Map(
            PersistentMap::empty().insert(
                "layer1",
                Value::Map(PersistentMap::empty().insert(
                    "layer2",
                    Value::from(vec![
                        Value::Null,
                        Value::Bool(true),
                        Value::Rational(Rational::new(3, 5).unwrap()),
                        Value::Map(PersistentMap::empty().insert("leaf", Value::from(99i64))),
                    ]),
                )),
            ),
        );

        let valid = Value::Map(
            PersistentMap::empty()
                .insert("id", Value::from("node-1"))
                .insert("ratio", Value::Null)
                .insert(
                    "pair",
                    Value::from(vec![
                        Value::from(7i64),
                        Value::from(vec![Value::from("a"), Value::from("b")]),
                    ]),
                )
                .insert(
                    "scores",
                    Value::Map(PersistentMap::empty().insert("x", Value::Float(1.5))),
                )
                .insert("payload", deep_tree),
        );
        validate_value(&schema_ty, &valid).unwrap();

        // Missing field fails.
        if let Value::Map(m) = valid.clone() {
            let missing = Value::Map(m.remove("id"));
            assert!(matches!(
                validate_value(&schema_ty, &missing),
                Err(SchemaError::MissingRecordField { .. })
            ));
            let extra = Value::Map(m.insert("extra", Value::Null));
            assert!(matches!(
                validate_value(&schema_ty, &extra),
                Err(SchemaError::UnexpectedRecordField { .. })
            ));
        }
    }

    #[test]
    fn transactional_snapshot_and_rollback() {
        let mut reg = SchemaRegistry::new();
        reg.register_key(KeySpec::new(
            "k1",
            KeyScope::Global,
            FieldType::Int,
            Value::from(1i64),
            false,
        ))
        .unwrap();
        let snap = reg.snapshot();
        reg.register_key(KeySpec::new(
            "k2",
            KeyScope::Global,
            FieldType::Int,
            Value::from(2i64),
            false,
        ))
        .unwrap();
        assert_eq!(reg.keys(KeyScope::Global).len(), 2);
        reg.rollback(snap);
        assert_eq!(reg.keys(KeyScope::Global).len(), 1);
        assert_eq!(reg.slot_of(KeyScope::Global, "k2"), None);
    }
}

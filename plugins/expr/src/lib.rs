pub mod ast;
pub mod callbacks;
pub mod engine;
pub mod fold;

use std::fmt;

pub use crate::ast::{
    BigInt, BigRational, BoolExpr, CmpOp, EvalCache, ExprContext, ExprError, ExtractedCondition,
    FormulaExpr, MAX_EXPR_DEPTH, Rational, ScalarValue,
};
pub use crate::callbacks::{
    CoercedNumber, CompiledChangeRule, FastCoerced, RoundMode, RuleMode, RuleScope,
    coerce_rational, coerce_rational_fast,
};

pub use crate::engine::{
    AdjusterTerm, CallbackHost, CompiledSymbolEngine, EvalMemo, EvalSession, ManifestSymbolDecl,
    QueryStats, StateSnapshot, SymbolDef, SymbolRegistryBuilder, UnionClause,
};
pub use crate::fold::{FoldEnv, fold_bool_expr, fold_formula_expr};

pub const DEFAULT_ROLE: &str = "actor";

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SymbolError {
    UnknownSymbol(String),
    UnboundSymbol(String),
    DuplicateSymbol(String),
    MissingAbsentValue(String),
    UnknownRole(String),
    MissingRole(String),
    SymbolScope(String),
    CyclicSymbol(String),
    SlotConflict(String),
    InvalidSpec(String),
    TypeError(String),
    DivisionByZero,
    Expr(ExprError),
    ExternalError(String),
}

impl SymbolError {
    pub fn code(&self) -> Option<&'static str> {
        match self {
            SymbolError::UnknownSymbol(_) => Some("unknown_symbol"),
            SymbolError::UnboundSymbol(_) => Some("unbound_symbol"),
            SymbolError::DuplicateSymbol(_) => Some("duplicate_symbol"),
            SymbolError::MissingAbsentValue(_) => Some("missing_absent_value"),
            SymbolError::UnknownRole(_) => Some("unknown_role"),
            SymbolError::MissingRole(_) => Some("missing_role"),
            SymbolError::SymbolScope(_) => Some("symbol_scope"),
            SymbolError::CyclicSymbol(_) => Some("cyclic_symbol"),
            SymbolError::SlotConflict(_) => Some("slot_conflict"),
            SymbolError::InvalidSpec(_) => Some("invalid_spec"),
            SymbolError::TypeError(_)
            | SymbolError::DivisionByZero
            | SymbolError::Expr(_)
            | SymbolError::ExternalError(_) => None,
        }
    }
}

impl fmt::Display for SymbolError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            SymbolError::UnknownSymbol(s) => write!(f, "unknown symbol {s:?}"),
            SymbolError::UnboundSymbol(s) => {
                write!(f, "enabled manifest symbol {s:?} has no registered resolver")
            }
            SymbolError::DuplicateSymbol(s) => write!(f, "duplicate symbol {s:?}"),
            SymbolError::MissingAbsentValue(s) => {
                write!(f, "missing absent_value for symbol {s:?}")
            }
            SymbolError::UnknownRole(r) => write!(f, "unknown role {r:?}"),
            SymbolError::MissingRole(r) => write!(f, "missing role {r:?}"),
            SymbolError::SymbolScope(msg) => write!(f, "{msg}"),
            SymbolError::CyclicSymbol(msg) => write!(f, "{msg}"),
            SymbolError::SlotConflict(msg) => write!(f, "{msg}"),
            SymbolError::InvalidSpec(msg) => write!(f, "{msg}"),
            SymbolError::TypeError(msg) => write!(f, "{msg}"),
            SymbolError::DivisionByZero => write!(f, "division by zero in formula expression"),
            SymbolError::Expr(e) => write!(f, "{e}"),
            SymbolError::ExternalError(msg) => write!(f, "{msg}"),
        }
    }
}

impl std::error::Error for SymbolError {}

impl From<ExprError> for SymbolError {
    fn from(value: ExprError) -> Self {
        match value {
            ExprError::DivisionByZero => SymbolError::DivisionByZero,
            other => SymbolError::Expr(other),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum SymbolKind {
    Bool,
    Rational,
    Scalar,
    Container,
}

impl SymbolKind {
    pub fn parse(raw: &str) -> Result<Self, SymbolError> {
        match raw {
            "bool" => Ok(SymbolKind::Bool),
            "rational" => Ok(SymbolKind::Rational),
            "scalar" => Ok(SymbolKind::Scalar),
            "container" => Ok(SymbolKind::Container),
            other => Err(SymbolError::InvalidSpec(format!(
                "unknown symbol kind {other:?}"
            ))),
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            SymbolKind::Bool => "bool",
            SymbolKind::Rational => "rational",
            SymbolKind::Scalar => "scalar",
            SymbolKind::Container => "container",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum SymbolScope {
    Character,
    Global,
}

impl SymbolScope {
    pub fn parse(raw: &str) -> Result<Self, SymbolError> {
        match raw {
            "character" => Ok(SymbolScope::Character),
            "global" => Ok(SymbolScope::Global),
            other => Err(SymbolError::InvalidSpec(format!(
                "unknown symbol scope {other:?}"
            ))),
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            SymbolScope::Character => "character",
            SymbolScope::Global => "global",
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SymbolValue {
    Null,
    Bool(bool),
    Int(BigInt),
    Rational(Rational),
    Str(String),
    Seq(Vec<ScalarValue>),
}

impl SymbolValue {
    pub fn from_i64(n: i64) -> Self {
        SymbolValue::Int(BigInt::from(n))
    }

    pub fn as_bool(&self) -> Result<bool, SymbolError> {
        match self {
            SymbolValue::Bool(b) => Ok(*b),
            other => Err(SymbolError::TypeError(format!(
                "expected bool symbol value, got {}",
                other.type_name()
            ))),
        }
    }

    pub fn as_rational(&self) -> Result<Rational, SymbolError> {
        match self {
            SymbolValue::Int(n) => Ok(Rational::from_bigint(n.clone())),
            SymbolValue::Rational(r) => Ok(r.clone()),
            other => Err(SymbolError::TypeError(format!(
                "expected rational/int symbol value, got {}",
                other.type_name()
            ))),
        }
    }

    pub fn as_scalar_optional(&self) -> Option<ScalarValue> {
        match self {
            SymbolValue::Null => Some(ScalarValue::Null),
            SymbolValue::Bool(b) => Some(ScalarValue::Bool(*b)),
            SymbolValue::Int(n) => Some(ScalarValue::Int(n.clone())),
            SymbolValue::Rational(r) if r.is_integer() => {
                Some(ScalarValue::Int(r.numer_bigint()))
            }
            SymbolValue::Str(s) => Some(ScalarValue::Str(s.clone())),
            SymbolValue::Rational(_) | SymbolValue::Seq(_) => None,
        }
    }

    pub fn eq_scalar(&self, target: &ScalarValue) -> bool {
        match self.as_scalar_optional() {
            Some(s) => s.py_eq(target),
            None => false,
        }
    }

    pub fn contains_scalar(&self, target: &ScalarValue) -> Result<bool, SymbolError> {
        match self {
            SymbolValue::Seq(items) => Ok(items.iter().any(|x| x.py_eq(target))),
            SymbolValue::Str(s) => match target {
                ScalarValue::Str(sub) => Ok(s.contains(sub.as_str())),
                _ => Err(SymbolError::TypeError(
                    "string containment requires a str needle".to_string(),
                )),
            },
            other => Err(SymbolError::TypeError(format!(
                "cannot check containment on {} value",
                other.type_name()
            ))),
        }
    }

    pub fn matches_kind(&self, kind: SymbolKind) -> bool {
        match kind {
            SymbolKind::Bool => matches!(self, SymbolValue::Bool(_)),
            SymbolKind::Rational => matches!(self, SymbolValue::Int(_) | SymbolValue::Rational(_)),
            SymbolKind::Scalar => matches!(
                self,
                SymbolValue::Null
                    | SymbolValue::Bool(_)
                    | SymbolValue::Int(_)
                    | SymbolValue::Str(_)
            ),
            SymbolKind::Container => matches!(self, SymbolValue::Seq(_)),
        }
    }

    pub fn numeric_compatible_eq(&self, other: &Self) -> bool {
        match (self, other) {
            (SymbolValue::Int(a), SymbolValue::Rational(b))
            | (SymbolValue::Rational(b), SymbolValue::Int(a)) => {
                b.is_integer() && b.numer_bigint() == *a
            }
            _ => self == other,
        }
    }

    pub fn type_name(&self) -> &'static str {
        match self {
            SymbolValue::Null => "null",
            SymbolValue::Bool(_) => "bool",
            SymbolValue::Int(_) => "int",
            SymbolValue::Rational(_) => "rational",
            SymbolValue::Str(_) => "str",
            SymbolValue::Seq(_) => "seq",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum ActionField {
    Who,
    ActionId,
    Start,
    Duration,
    Status,
    InterruptedAt,
    EndSettled,
    EndTime,
    Elapsed,
}

impl ActionField {
    pub fn parse(raw: &str) -> Result<Self, SymbolError> {
        match raw {
            "who" => Ok(ActionField::Who),
            "action_id" => Ok(ActionField::ActionId),
            "start" => Ok(ActionField::Start),
            "duration" => Ok(ActionField::Duration),
            "status" => Ok(ActionField::Status),
            "interrupted_at" => Ok(ActionField::InterruptedAt),
            "end_settled" => Ok(ActionField::EndSettled),
            "end_time" => Ok(ActionField::EndTime),
            "elapsed" => Ok(ActionField::Elapsed),
            other => Err(SymbolError::InvalidSpec(format!(
                "unknown action field {other:?}"
            ))),
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            ActionField::Who => "who",
            ActionField::ActionId => "action_id",
            ActionField::Start => "start",
            ActionField::Duration => "duration",
            ActionField::Status => "status",
            ActionField::InterruptedAt => "interrupted_at",
            ActionField::EndSettled => "end_settled",
            ActionField::EndTime => "end_time",
            ActionField::Elapsed => "elapsed",
        }
    }

    pub fn compatible_with_kind(&self, kind: SymbolKind) -> bool {
        match self {
            ActionField::Who | ActionField::ActionId | ActionField::Status => {
                matches!(kind, SymbolKind::Scalar)
            }
            ActionField::Start
            | ActionField::Duration
            | ActionField::EndTime
            | ActionField::Elapsed => matches!(kind, SymbolKind::Rational | SymbolKind::Scalar),
            ActionField::InterruptedAt => matches!(kind, SymbolKind::Scalar),
            ActionField::EndSettled => matches!(kind, SymbolKind::Bool | SymbolKind::Scalar),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum RoleSource {
    Explicit,
    GlobalField { path: Vec<String> },
    IndexField { path: Vec<String> },
    CharField { from_role: String, path: Vec<String> },
    Callback { callback_name: String },
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RoleSlotSpec {
    pub name: String,
    pub source: RoleSource,
    pub allow_missing: bool,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SymbolSource {
    Const(SymbolValue),
    CharData {
        path: Vec<String>,
        default: Option<SymbolValue>,
    },
    CharAction(ActionField),
    GlobalData {
        path: Vec<String>,
        default: Option<SymbolValue>,
    },
    IndexData {
        path: Vec<String>,
        default: Option<SymbolValue>,
    },
    Clock,
    BoolSubExpr(BoolExpr),
    FormulaSubExpr(FormulaExpr),
    BoolCallback {
        callback_name: String,
    },
    FormulaCallback {
        callback_name: String,
    },
    ValueCallback {
        callback_name: String,
    },
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum AdjusterMode {
    Multiplicative,
    Additive,
}

impl AdjusterMode {
    pub fn parse(raw: &str) -> Result<Self, SymbolError> {
        match raw {
            "mul" | "multiplicative" => Ok(AdjusterMode::Multiplicative),
            "add" | "additive" => Ok(AdjusterMode::Additive),
            other => Err(SymbolError::InvalidSpec(format!(
                "unknown adjuster mode {other:?}"
            ))),
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            AdjusterMode::Multiplicative => "mul",
            AdjusterMode::Additive => "add",
        }
    }
}

pub fn validate_symbol_name(name: &str) -> Result<(), SymbolError> {
    if name.is_empty() {
        return Err(SymbolError::InvalidSpec(
            "symbol name cannot be empty".to_string(),
        ));
    }
    if name.starts_with('.') || name.ends_with('.') || name.contains("..") {
        return Err(SymbolError::InvalidSpec(format!(
            "invalid symbol name {name:?}: cannot start/end with '.' or contain '..'"
        )));
    }
    if !name
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'.')
    {
        return Err(SymbolError::InvalidSpec(format!(
            "invalid symbol name {name:?}: allowed ASCII [a-zA-Z0-9_.]"
        )));
    }
    Ok(())
}

pub fn validate_role_name(role: &str) -> Result<(), SymbolError> {
    let bytes = role.as_bytes();
    if bytes.is_empty() || !bytes[0].is_ascii_lowercase() {
        return Err(SymbolError::InvalidSpec(format!(
            "invalid role name {role:?}: must match [a-z][a-z0-9_]*"
        )));
    }
    if !bytes[1..]
        .iter()
        .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || *b == b'_')
    {
        return Err(SymbolError::InvalidSpec(format!(
            "invalid role name {role:?}: must match [a-z][a-z0-9_]*"
        )));
    }
    Ok(())
}

pub fn parse_symbol_ref(raw: &str) -> Result<(Option<&str>, &str), SymbolError> {
    let mut parts = raw.split(':');
    let first = parts.next().unwrap_or("");
    match parts.next() {
        None => {
            validate_symbol_name(first)?;
            Ok((None, first))
        }
        Some(second) => {
            if parts.next().is_some() {
                return Err(SymbolError::InvalidSpec(format!(
                    "invalid symbol reference {raw:?}: multiple ':' separators"
                )));
            }
            validate_role_name(first)?;
            validate_symbol_name(second)?;
            Ok((Some(first), second))
        }
    }
}

pub fn canonical_key(scope: SymbolScope, role: Option<&str>, name: &str) -> String {
    match scope {
        SymbolScope::Global => name.to_string(),
        SymbolScope::Character => match role {
            None | Some(DEFAULT_ROLE) => name.to_string(),
            Some(r) => format!("{r}:{name}"),
        },
    }
}

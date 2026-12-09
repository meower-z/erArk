use std::collections::{BTreeMap, BTreeSet};
use std::error::Error;
use std::fmt;
use std::sync::Arc;

use erark_core::{CommitDelta, FieldType, GameState, IntVal, PersistentMap, Rational, Value};
use erark_macros::erark_plugin;
use num_bigint::BigInt;
use num_traits::ToPrimitive;

pub const PLUGIN_ID: &str = "action_state_deltas";
pub const WINDOW_KEY: &str = "action_state_deltas.window";
pub const RESERVED_PREFIX: &str = "action_state_deltas.";
pub const CLEANUP_EVENT_NAME: &str = "action_state_deltas.SummaryCleanup";
pub const FALLBACK_CLEANUP_PRIORITY: i64 = 100;
pub const FIELD_CHARS: &str = "chars";
pub const FIELD_GLOBALS: &str = "globals";

pub type CharMapEntry<'a> = (&'a str, Option<&'a PersistentMap>, Option<&'a PersistentMap>);
pub type CharKeyBatch<'a> = (&'a str, Vec<CharMapEntry<'a>>);

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum DeltaError {
    InvalidKey(String),
    SelfExclusionViolation(String),
    MalformedWindow(String),
}

impl fmt::Display for DeltaError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            DeltaError::InvalidKey(msg) => write!(f, "invalid attribute key: {msg}"),
            DeltaError::SelfExclusionViolation(key) => {
                write!(
                    f,
                    "self-exclusion violation: key {key:?} is reserved under {RESERVED_PREFIX:?}"
                )
            }
            DeltaError::MalformedWindow(msg) => {
                write!(f, "malformed action_state_deltas window: {msg}")
            }
        }
    }
}

impl Error for DeltaError {}

fn check_attribute_key(key: &str) -> Result<(), DeltaError> {
    if key.trim().is_empty() {
        return Err(DeltaError::InvalidKey(
            "attribute key must not be empty or whitespace-only".to_string(),
        ));
    }
    if key == WINDOW_KEY || key.starts_with(RESERVED_PREFIX) {
        return Err(DeltaError::SelfExclusionViolation(key.to_string()));
    }
    Ok(())
}

pub fn validate_attribute_key(key: &str) -> Result<Arc<str>, DeltaError> {
    check_attribute_key(key)?;
    Ok(Arc::from(key))
}

/// Strict type-aware equality matching `erark_core::Value::PartialEq` on all finite values
/// and non-float variants, while treating `(NaN, NaN)` as identical for reflexive delta clamping.
pub fn strict_same_value(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Null, Value::Null) => true,
        (Value::Bool(x), Value::Bool(y)) => x == y,
        (Value::Int(x), Value::Int(y)) => x == y,
        (Value::Float(x), Value::Float(y)) => (x.is_nan() && y.is_nan()) || x == y,
        (Value::Rational(x), Value::Rational(y)) => x == y,
        (Value::Str(x), Value::Str(y)) => x == y,
        (Value::Seq(x), Value::Seq(y)) => {
            Arc::ptr_eq(x, y)
                || (x.len() == y.len()
                    && x.iter()
                        .zip(y.iter())
                        .all(|(l, r)| strict_same_value(l, r)))
        }
        (Value::Map(x), Value::Map(y)) => {
            x.ptr_eq(y)
                || (x.len() == y.len()
                    && x.iter()
                        .all(|(k, v)| y.get(k.as_ref()).is_some_and(|ov| strict_same_value(v, ov))))
        }
        _ => false,
    }
}

fn intval_to_rational(val: &IntVal) -> Rational {
    match val {
        IntVal::Small(n) => Rational::from_i64(*n),
        IntVal::Big(b) => Rational::from_bigint(b.clone()),
    }
}

fn intval_to_finite_f64(val: &IntVal) -> Option<f64> {
    match val {
        IntVal::Small(n) => Some(*n as f64),
        IntVal::Big(b) => b.to_f64().filter(|f| f.is_finite()),
    }
}

fn rational_to_finite_f64(val: &Rational) -> Option<f64> {
    match val {
        Rational::Small(n, d) => {
            let f = (*n as f64) / (*d as f64);
            f.is_finite().then_some(f)
        }
        Rational::Big(br) => br.to_f64().filter(|f| f.is_finite()),
    }
}

fn finite_float_diff(before: f64, after: f64) -> Option<Value> {
    if !before.is_finite() || !after.is_finite() {
        return None;
    }
    let diff = after - before;
    diff.is_finite().then_some(Value::Float(diff))
}

pub fn numeric_delta(before: &Value, after: &Value) -> Option<Value> {
    match (before, after) {
        (Value::Int(a), Value::Int(b)) => {
            let diff = match (a, b) {
                (IntVal::Small(x), IntVal::Small(y)) => match y.checked_sub(*x) {
                    Some(d) => IntVal::Small(d),
                    None => IntVal::from_bigint(BigInt::from(*y) - BigInt::from(*x)),
                },
                _ => IntVal::from_bigint(b.to_bigint() - a.to_bigint()),
            };
            Some(Value::Int(diff))
        }
        (Value::Rational(a), Value::Rational(b)) => Some(Value::Rational(b - a)),
        (Value::Int(a), Value::Rational(b)) => Some(Value::Rational(b - &intval_to_rational(a))),
        (Value::Rational(a), Value::Int(b)) => Some(Value::Rational(&intval_to_rational(b) - a)),
        (Value::Float(a), Value::Float(b)) => finite_float_diff(*a, *b),
        (Value::Int(a), Value::Float(b)) => finite_float_diff(intval_to_finite_f64(a)?, *b),
        (Value::Float(a), Value::Int(b)) => finite_float_diff(*a, intval_to_finite_f64(b)?),
        (Value::Rational(a), Value::Float(b)) => {
            finite_float_diff(rational_to_finite_f64(a)?, *b)
        }
        (Value::Float(a), Value::Rational(b)) => {
            finite_float_diff(*a, rational_to_finite_f64(b)?)
        }
        _ => None,
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct DeltaPair {
    pub before: Value,
    pub after: Value,
}

impl DeltaPair {
    pub fn new(before: Value, after: Value) -> Option<Self> {
        if strict_same_value(&before, &after) {
            None
        } else {
            Some(Self { before, after })
        }
    }

    pub fn numeric_delta(&self) -> Option<Value> {
        numeric_delta(&self.before, &self.after)
    }

    pub fn to_value(&self) -> Value {
        Value::Seq(Arc::from([self.before.clone(), self.after.clone()]))
    }

    pub fn from_value(value: &Value) -> Result<Self, DeltaError> {
        let Value::Seq(items) = value else {
            return Err(DeltaError::MalformedWindow(
                "delta pair must be a 2-element sequence".to_string(),
            ));
        };
        if items.len() != 2 {
            return Err(DeltaError::MalformedWindow(format!(
                "delta pair must have length 2, got {}",
                items.len()
            )));
        }
        if strict_same_value(&items[0], &items[1]) {
            return Err(DeltaError::MalformedWindow(
                "delta pair must satisfy before != after".to_string(),
            ));
        }
        Ok(Self {
            before: items[0].clone(),
            after: items[1].clone(),
        })
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct WhitelistSpec {
    char_keys: BTreeSet<Arc<str>>,
    global_keys: BTreeSet<Arc<str>>,
}

impl WhitelistSpec {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn register_char_key(&mut self, key: &str) -> Result<bool, DeltaError> {
        let validated = validate_attribute_key(key)?;
        Ok(self.char_keys.insert(validated))
    }

    pub fn register_global_key(&mut self, key: &str) -> Result<bool, DeltaError> {
        let validated = validate_attribute_key(key)?;
        Ok(self.global_keys.insert(validated))
    }

    pub fn unregister_char_key(&mut self, key: &str) -> bool {
        self.char_keys.remove(key)
    }

    pub fn unregister_global_key(&mut self, key: &str) -> bool {
        self.global_keys.remove(key)
    }

    pub fn contains_char_key(&self, key: &str) -> bool {
        self.char_keys.contains(key)
    }

    pub fn contains_global_key(&self, key: &str) -> bool {
        self.global_keys.contains(key)
    }

    pub fn char_keys(&self) -> &BTreeSet<Arc<str>> {
        &self.char_keys
    }

    pub fn global_keys(&self) -> &BTreeSet<Arc<str>> {
        &self.global_keys
    }

    pub fn is_empty(&self) -> bool {
        self.char_keys.is_empty() && self.global_keys.is_empty()
    }
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct ActionDeltaWindow {
    pub chars: BTreeMap<Arc<str>, BTreeMap<Arc<str>, DeltaPair>>,
    pub globals: BTreeMap<Arc<str>, DeltaPair>,
}

impl ActionDeltaWindow {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn is_empty(&self) -> bool {
        self.chars.is_empty() && self.globals.is_empty()
    }

    pub fn to_persistent_map(&self) -> Option<PersistentMap> {
        if self.is_empty() {
            return None;
        }
        let mut chars_entries: Vec<(Arc<str>, Value)> = Vec::with_capacity(self.chars.len());
        for (who, attrs) in &self.chars {
            if attrs.is_empty() {
                continue;
            }
            let attr_map = PersistentMap::from_entries(
                attrs.iter().map(|(k, pair)| (k.clone(), pair.to_value())),
            );
            chars_entries.push((who.clone(), Value::Map(attr_map)));
        }
        let globals_map = PersistentMap::from_entries(
            self.globals
                .iter()
                .map(|(k, pair)| (k.clone(), pair.to_value())),
        );
        if chars_entries.is_empty() && globals_map.is_empty() {
            return None;
        }
        let chars_map = PersistentMap::from_entries(chars_entries);
        Some(PersistentMap::from_entries([
            (FIELD_CHARS, Value::Map(chars_map)),
            (FIELD_GLOBALS, Value::Map(globals_map)),
        ]))
    }

    pub fn to_value(&self) -> Option<Value> {
        self.to_persistent_map().map(Value::Map)
    }

    pub fn from_persistent_map(map: &PersistentMap) -> Result<Self, DeltaError> {
        for (k, _) in map.iter() {
            if !matches!(k.as_ref(), FIELD_CHARS | FIELD_GLOBALS) {
                return Err(DeltaError::MalformedWindow(format!(
                    "unexpected window field {k:?}"
                )));
            }
        }
        let Some(Value::Map(chars_map)) = map.get(FIELD_CHARS) else {
            return Err(DeltaError::MalformedWindow(
                "window requires mapping field \"chars\"".to_string(),
            ));
        };
        let Some(Value::Map(globals_map)) = map.get(FIELD_GLOBALS) else {
            return Err(DeltaError::MalformedWindow(
                "window requires mapping field \"globals\"".to_string(),
            ));
        };

        let mut chars: BTreeMap<Arc<str>, BTreeMap<Arc<str>, DeltaPair>> = BTreeMap::new();
        for (who, bucket_val) in chars_map.iter() {
            let Value::Map(attr_map) = bucket_val else {
                return Err(DeltaError::MalformedWindow(format!(
                    "chars[{who:?}] must be a mapping"
                )));
            };
            if attr_map.is_empty() {
                return Err(DeltaError::MalformedWindow(format!(
                    "chars[{who:?}] must not be empty"
                )));
            }
            let mut decoded_attrs: BTreeMap<Arc<str>, DeltaPair> = BTreeMap::new();
            for (attr, pair_val) in attr_map.iter() {
                check_attribute_key(attr.as_ref())
                    .map_err(|e| DeltaError::MalformedWindow(e.to_string()))?;
                let pair = DeltaPair::from_value(pair_val)?;
                decoded_attrs.insert(attr.clone(), pair);
            }
            chars.insert(who.clone(), decoded_attrs);
        }

        let mut globals: BTreeMap<Arc<str>, DeltaPair> = BTreeMap::new();
        for (attr, pair_val) in globals_map.iter() {
            check_attribute_key(attr.as_ref())
                .map_err(|e| DeltaError::MalformedWindow(e.to_string()))?;
            let pair = DeltaPair::from_value(pair_val)?;
            globals.insert(attr.clone(), pair);
        }

        Ok(Self { chars, globals })
    }

    pub fn from_value(val: Option<&Value>) -> Result<Self, DeltaError> {
        match val {
            None | Some(Value::Null) => Ok(Self::new()),
            Some(Value::Map(map)) => Self::from_persistent_map(map),
            Some(_) => Err(DeltaError::MalformedWindow(
                "stored window must be a mapping or null".to_string(),
            )),
        }
    }

    pub fn merge(&self, incoming: &ActionDeltaWindow) -> ActionDeltaWindow {
        if incoming.is_empty() {
            return self.clone();
        }
        if self.is_empty() {
            return incoming.clone();
        }
        let mut merged = self.clone();
        for (who, incoming_attrs) in &incoming.chars {
            for (attr, incoming_pair) in incoming_attrs {
                let mut remove_attr = false;
                let mut inserted = false;
                if let Some(bucket) = merged.chars.get_mut(who) {
                    if let Some(existing) = bucket.get_mut(attr) {
                        if strict_same_value(&existing.before, &incoming_pair.after) {
                            remove_attr = true;
                        } else {
                            existing.after = incoming_pair.after.clone();
                        }
                        inserted = true;
                    } else {
                        bucket.insert(attr.clone(), incoming_pair.clone());
                        inserted = true;
                    }
                    if remove_attr {
                        bucket.remove(attr);
                    }
                }
                if !inserted {
                    let mut bucket = BTreeMap::new();
                    bucket.insert(attr.clone(), incoming_pair.clone());
                    merged.chars.insert(who.clone(), bucket);
                } else if remove_attr
                    && merged
                        .chars
                        .get(who)
                        .is_some_and(|bucket| bucket.is_empty())
                {
                    merged.chars.remove(who);
                }
            }
        }
        for (attr, incoming_pair) in &incoming.globals {
            if let Some(existing) = merged.globals.get_mut(attr) {
                if strict_same_value(&existing.before, &incoming_pair.after) {
                    merged.globals.remove(attr);
                } else {
                    existing.after = incoming_pair.after.clone();
                }
            } else {
                merged.globals.insert(attr.clone(), incoming_pair.clone());
            }
        }
        merged
    }

    pub fn filter_targets(
        &self,
        visible_chars: &BTreeSet<Arc<str>>,
        include_globals: bool,
    ) -> ActionDeltaWindow {
        let mut chars = BTreeMap::new();
        if !visible_chars.is_empty() {
            for (who, attrs) in &self.chars {
                if visible_chars.contains(who) {
                    chars.insert(who.clone(), attrs.clone());
                }
            }
        }
        let globals = if include_globals {
            self.globals.clone()
        } else {
            BTreeMap::new()
        };
        ActionDeltaWindow { chars, globals }
    }

    pub fn char_delta(&self, who: &str, attr: &str) -> Option<&DeltaPair> {
        self.chars.get(who).and_then(|attrs| attrs.get(attr))
    }

    pub fn char_deltas(&self, who: &str) -> Option<&BTreeMap<Arc<str>, DeltaPair>> {
        self.chars.get(who)
    }

    pub fn global_delta(&self, attr: &str) -> Option<&DeltaPair> {
        self.globals.get(attr)
    }

    pub fn affected_characters(&self) -> Vec<Arc<str>> {
        self.chars.keys().cloned().collect()
    }
}

pub fn window_field_type() -> FieldType {
    let pair_type = FieldType::Tuple(vec![FieldType::JsonTree, FieldType::JsonTree]);
    let mut fields = BTreeMap::new();
    fields.insert(
        Arc::from(FIELD_CHARS),
        FieldType::TypedMap(Box::new(FieldType::TypedMap(Box::new(pair_type.clone())))),
    );
    fields.insert(
        Arc::from(FIELD_GLOBALS),
        FieldType::TypedMap(Box::new(pair_type)),
    );
    FieldType::Optional(Box::new(FieldType::Record(fields)))
}

#[inline]
fn record_pair_if_changed(
    before_ref: &Value,
    after_ref: &Value,
    insert_fn: impl FnOnce(DeltaPair),
) {
    if !strict_same_value(before_ref, after_ref) {
        insert_fn(DeltaPair {
            before: before_ref.clone(),
            after: after_ref.clone(),
        });
    }
}

pub fn diff_from_commit_delta(
    before: &GameState,
    after: &GameState,
    delta: &CommitDelta,
    whitelist: &WhitelistSpec,
) -> ActionDeltaWindow {
    let mut window = ActionDeltaWindow::new();
    if whitelist.is_empty() {
        return window;
    }

    if !whitelist.char_keys.is_empty() && !before.characters.ptr_eq(&after.characters) {
        for (attr, touched_whos) in &delta.char_keys {
            if !whitelist.contains_char_key(attr.as_ref()) {
                continue;
            }
            for who in touched_whos {
                let before_c = before.characters.get(who.as_ref());
                let after_c = after.characters.get(who.as_ref());
                if let (Some(bc), Some(ac)) = (before_c, after_c) {
                    if Arc::ptr_eq(bc, ac) || bc.data.ptr_eq(&ac.data) {
                        continue;
                    }
                }
                let before_ref = before_c
                    .and_then(|c| c.data.get(attr.as_ref()))
                    .unwrap_or(&Value::Null);
                let after_ref = after_c
                    .and_then(|c| c.data.get(attr.as_ref()))
                    .unwrap_or(&Value::Null);
                record_pair_if_changed(before_ref, after_ref, |pair| {
                    window
                        .chars
                        .entry(who.clone())
                        .or_default()
                        .insert(attr.clone(), pair);
                });
            }
        }
        for who in &delta.roster_touched {
            let before_c = before.characters.get(who.as_ref());
            let after_c = after.characters.get(who.as_ref());
            if let (Some(bc), Some(ac)) = (before_c, after_c) {
                if Arc::ptr_eq(bc, ac) || bc.data.ptr_eq(&ac.data) {
                    continue;
                }
            }
            for attr in &whitelist.char_keys {
                let before_ref = before_c
                    .and_then(|c| c.data.get(attr.as_ref()))
                    .unwrap_or(&Value::Null);
                let after_ref = after_c
                    .and_then(|c| c.data.get(attr.as_ref()))
                    .unwrap_or(&Value::Null);
                record_pair_if_changed(before_ref, after_ref, |pair| {
                    window
                        .chars
                        .entry(who.clone())
                        .or_default()
                        .insert(attr.clone(), pair);
                });
            }
        }
    }

    if !whitelist.global_keys.is_empty() && !before.data.ptr_eq(&after.data) {
        for attr in &delta.global_keys {
            if !whitelist.contains_global_key(attr.as_ref()) {
                continue;
            }
            let before_ref = before.data.get(attr.as_ref()).unwrap_or(&Value::Null);
            let after_ref = after.data.get(attr.as_ref()).unwrap_or(&Value::Null);
            record_pair_if_changed(before_ref, after_ref, |pair| {
                window.globals.insert(attr.clone(), pair);
            });
        }
    }

    window
}

pub fn diff_snapshots_whitelisted(
    before: &GameState,
    after: &GameState,
    whitelist: &WhitelistSpec,
) -> ActionDeltaWindow {
    let mut window = ActionDeltaWindow::new();
    if whitelist.is_empty() {
        return window;
    }

    if !whitelist.char_keys.is_empty() && !before.characters.ptr_eq(&after.characters) {
        for (who, after_c) in after.characters.iter() {
            if let Some(before_c) = before.characters.get(who.as_ref()) {
                if Arc::ptr_eq(before_c, after_c) || before_c.data.ptr_eq(&after_c.data) {
                    continue;
                }
                for attr in &whitelist.char_keys {
                    let before_ref = before_c.data.get(attr.as_ref()).unwrap_or(&Value::Null);
                    let after_ref = after_c.data.get(attr.as_ref()).unwrap_or(&Value::Null);
                    record_pair_if_changed(before_ref, after_ref, |pair| {
                        window
                            .chars
                            .entry(who.clone())
                            .or_default()
                            .insert(attr.clone(), pair);
                    });
                }
            } else {
                for attr in &whitelist.char_keys {
                    let after_ref = after_c.data.get(attr.as_ref()).unwrap_or(&Value::Null);
                    record_pair_if_changed(&Value::Null, after_ref, |pair| {
                        window
                            .chars
                            .entry(who.clone())
                            .or_default()
                            .insert(attr.clone(), pair);
                    });
                }
            }
        }
        for (who, before_c) in before.characters.iter() {
            if after.characters.contains_key(who.as_ref()) {
                continue;
            }
            for attr in &whitelist.char_keys {
                let before_ref = before_c.data.get(attr.as_ref()).unwrap_or(&Value::Null);
                record_pair_if_changed(before_ref, &Value::Null, |pair| {
                    window
                        .chars
                        .entry(who.clone())
                        .or_default()
                        .insert(attr.clone(), pair);
                });
            }
        }
    }

    if !whitelist.global_keys.is_empty() && !before.data.ptr_eq(&after.data) {
        for attr in &whitelist.global_keys {
            let before_ref = before.data.get(attr.as_ref()).unwrap_or(&Value::Null);
            let after_ref = after.data.get(attr.as_ref()).unwrap_or(&Value::Null);
            record_pair_if_changed(before_ref, after_ref, |pair| {
                window.globals.insert(attr.clone(), pair);
            });
        }
    }

    window
}

pub fn apply_commit_to_window_maps(
    existing_window: Option<&PersistentMap>,
    char_key_batches: &[CharKeyBatch<'_>],
    before_global: Option<&PersistentMap>,
    after_global: Option<&PersistentMap>,
    touched_global_keys: &[&str],
) -> Result<(bool, Option<PersistentMap>), DeltaError> {
    let mut incoming = ActionDeltaWindow::new();

    for (attr, entries) in char_key_batches {
        check_attribute_key(attr)?;
        for (who, before_map, after_map) in entries {
            if let (Some(b), Some(a)) = (before_map, after_map) {
                if b.ptr_eq(a) {
                    continue;
                }
            } else if before_map.is_none() && after_map.is_none() {
                continue;
            }
            let before_ref = before_map
                .and_then(|m| m.get(attr))
                .unwrap_or(&Value::Null);
            let after_ref = after_map.and_then(|m| m.get(attr)).unwrap_or(&Value::Null);
            record_pair_if_changed(before_ref, after_ref, |pair| {
                incoming
                    .chars
                    .entry(Arc::from(*who))
                    .or_default()
                    .insert(Arc::from(*attr), pair);
            });
        }
    }

    let globals_same = match (before_global, after_global) {
        (Some(b), Some(a)) => b.ptr_eq(a),
        (None, None) => true,
        _ => false,
    };
    for attr in touched_global_keys {
        check_attribute_key(attr)?;
        if globals_same {
            continue;
        }
        let before_ref = before_global
            .and_then(|m| m.get(attr))
            .unwrap_or(&Value::Null);
        let after_ref = after_global
            .and_then(|m| m.get(attr))
            .unwrap_or(&Value::Null);
        record_pair_if_changed(before_ref, after_ref, |pair| {
            incoming.globals.insert(Arc::from(*attr), pair);
        });
    }

    if incoming.is_empty() {
        return Ok((false, None));
    }

    let base = match existing_window {
        Some(map) => ActionDeltaWindow::from_persistent_map(map)?,
        None => ActionDeltaWindow::new(),
    };
    let merged = base.merge(&incoming);
    Ok((true, merged.to_persistent_map()))
}

pub fn diff_maps_whitelisted(
    char_entries: &[CharMapEntry<'_>],
    char_whitelist: &[&str],
    before_global: Option<&PersistentMap>,
    after_global: Option<&PersistentMap>,
    global_whitelist: &[&str],
) -> ActionDeltaWindow {
    let mut window = ActionDeltaWindow::new();

    if !char_whitelist.is_empty() {
        for (who, before_map, after_map) in char_entries {
            if let (Some(b), Some(a)) = (before_map, after_map) {
                if b.ptr_eq(a) {
                    continue;
                }
            } else if before_map.is_none() && after_map.is_none() {
                continue;
            }
            for attr in char_whitelist {
                let before_ref = before_map
                    .and_then(|m| m.get(attr))
                    .unwrap_or(&Value::Null);
                let after_ref = after_map.and_then(|m| m.get(attr)).unwrap_or(&Value::Null);
                record_pair_if_changed(before_ref, after_ref, |pair| {
                    window
                        .chars
                        .entry(Arc::from(*who))
                        .or_default()
                        .insert(Arc::from(*attr), pair);
                });
            }
        }
    }

    if !global_whitelist.is_empty() {
        let globals_same = match (before_global, after_global) {
            (Some(b), Some(a)) => b.ptr_eq(a),
            (None, None) => true,
            _ => false,
        };
        if !globals_same {
            for attr in global_whitelist {
                let before_ref = before_global
                    .and_then(|m| m.get(attr))
                    .unwrap_or(&Value::Null);
                let after_ref = after_global
                    .and_then(|m| m.get(attr))
                    .unwrap_or(&Value::Null);
                record_pair_if_changed(before_ref, after_ref, |pair| {
                    window.globals.insert(Arc::from(*attr), pair);
                });
            }
        }
    }

    window
}

pub fn apply_commit_to_state(
    before: &GameState,
    after: &GameState,
    delta: &CommitDelta,
    whitelist: &WhitelistSpec,
) -> Result<GameState, DeltaError> {
    let incoming = diff_from_commit_delta(before, after, delta, whitelist);
    if incoming.is_empty() {
        return Ok(after.clone());
    }
    let existing = ActionDeltaWindow::from_value(after.data.get(WINDOW_KEY))?;
    let merged = existing.merge(&incoming);
    match merged.to_value() {
        Some(val) => Ok(GameState::new(
            after.clock,
            after.characters.clone(),
            after.data.insert(WINDOW_KEY, val),
            after.index.clone(),
        )),
        None => Ok(clear_window_in_state(after)),
    }
}

pub fn clear_window_in_state(game: &GameState) -> GameState {
    if !game.data.contains_key(WINDOW_KEY) {
        return game.clone();
    }
    GameState::new(
        game.clock,
        game.characters.clone(),
        game.data.remove(WINDOW_KEY),
        game.index.clone(),
    )
}

#[erark_plugin("action_state_deltas")]
pub mod plugin {
    use erark_core::{CommitDelta, GameState, Value};

    use crate::{DeltaError, WhitelistSpec, apply_commit_to_state, clear_window_in_state};

    #[state_schema(
        scope = "global",
        key = "action_state_deltas.window",
        field_type = super::window_field_type(),
        default = Value::Null,
        has_rule = true
    )]
    pub const WINDOW_SCHEMA_KEY: &str = super::WINDOW_KEY;

    #[state_rule("action_state_deltas.window")]
    pub fn apply_window_rule(game: &GameState) -> GameState {
        clear_window_in_state(game)
    }

    #[index_maintainer("action_state_deltas.window")]
    pub fn on_commit_window(
        before: &GameState,
        after: &GameState,
        delta: &CommitDelta,
        whitelist: &WhitelistSpec,
    ) -> Result<GameState, DeltaError> {
        apply_commit_to_state(before, after, delta, whitelist)
    }

    #[kernel_event("action_state_deltas.SummaryCleanup", priority = 100)]
    pub fn on_cleanup_window(game: &GameState) -> GameState {
        clear_window_in_state(game)
    }
}

pub use plugin::{apply_window_rule, on_cleanup_window, on_commit_window, plugin_manifest};

#[cfg(test)]
mod tests {
    use super::*;
    use erark_core::{
        Action, CallbackTarget, Character, Characters, HookKind, KeyScope, PluginRegistry,
        decode_json, encode_json,
    };
    use std::str::FromStr;

    fn make_game(chars: &[(&str, PersistentMap)], globals: PersistentMap) -> GameState {
        let mut entries = Vec::with_capacity(chars.len());
        for (who, data) in chars {
            let idle = Action::in_progress(*who, "kernel.Idle", Value::Null, 0, 1).unwrap();
            entries.push((*who, Arc::new(Character::new(idle, data.clone()))));
        }
        GameState::new(
            0,
            Characters::from_entries(entries),
            globals,
            PersistentMap::empty(),
        )
    }

    #[test]
    fn whitelist_validation_and_self_exclusion() {
        assert!(matches!(
            validate_attribute_key(""),
            Err(DeltaError::InvalidKey(_))
        ));
        assert!(matches!(
            validate_attribute_key("   \t\n "),
            Err(DeltaError::InvalidKey(_))
        ));
        assert_eq!(
            validate_attribute_key(WINDOW_KEY),
            Err(DeltaError::SelfExclusionViolation(WINDOW_KEY.to_string()))
        );
        assert_eq!(
            validate_attribute_key("action_state_deltas.anything"),
            Err(DeltaError::SelfExclusionViolation(
                "action_state_deltas.anything".to_string()
            ))
        );
        assert_eq!(
            validate_attribute_key("hp").unwrap().as_ref(),
            "hp"
        );

        let mut wl = WhitelistSpec::new();
        assert!(wl.is_empty());
        assert!(wl.register_char_key("hp").unwrap());
        assert!(!wl.register_char_key("hp").unwrap());
        assert!(wl.register_global_key("weather").unwrap());
        assert!(wl.contains_char_key("hp"));
        assert!(wl.contains_global_key("weather"));
        assert!(!wl.is_empty());
        assert_eq!(wl.char_keys().len(), 1);
        assert_eq!(wl.global_keys().len(), 1);

        assert!(matches!(
            wl.register_char_key(WINDOW_KEY),
            Err(DeltaError::SelfExclusionViolation(_))
        ));
        assert!(matches!(
            wl.register_global_key("action_state_deltas.meta"),
            Err(DeltaError::SelfExclusionViolation(_))
        ));
        assert!(matches!(
            wl.register_global_key("  "),
            Err(DeltaError::InvalidKey(_))
        ));

        assert!(wl.unregister_char_key("hp"));
        assert!(!wl.unregister_char_key("hp"));
        assert!(wl.unregister_global_key("weather"));
        assert!(wl.is_empty());
    }

    #[test]
    fn strict_equality_distinguishes_types_and_handles_nan() {
        assert!(!strict_same_value(&Value::from(1i64), &Value::Float(1.0)));
        assert!(!strict_same_value(&Value::from(1i64), &Value::Bool(true)));
        assert!(!strict_same_value(
            &Value::from(1i64),
            &Value::Rational(Rational::from_i64(1))
        ));
        assert!(!strict_same_value(
            &Value::Float(1.0),
            &Value::Bool(true)
        ));
        assert!(!strict_same_value(
            &Value::Float(1.0),
            &Value::Rational(Rational::from_i64(1))
        ));
        assert!(!strict_same_value(
            &Value::Bool(true),
            &Value::Rational(Rational::from_i64(1))
        ));

        assert!(strict_same_value(&Value::Float(0.0), &Value::Float(-0.0)));
        assert!(strict_same_value(
            &Value::Float(f64::NAN),
            &Value::Float(f64::NAN)
        ));
        assert!(DeltaPair::new(Value::Float(f64::NAN), Value::Float(f64::NAN)).is_none());
        assert!(DeltaPair::new(Value::from(1i64), Value::Float(1.0)).is_some());
    }

    #[test]
    fn numeric_delta_covers_exact_mixed_and_exclusions() {
        assert_eq!(
            numeric_delta(&Value::from(10i64), &Value::from(15i64)),
            Some(Value::from(5i64))
        );
        assert_eq!(
            numeric_delta(&Value::from(i64::MIN), &Value::from(i64::MAX)),
            Some(Value::Int(IntVal::from_bigint(
                BigInt::from(i64::MAX) - BigInt::from(i64::MIN)
            )))
        );

        let big_a = BigInt::from_str("1000000000000000000000000000000").unwrap();
        let big_b = BigInt::from_str("1000000000000000000000000000042").unwrap();
        assert_eq!(
            numeric_delta(&Value::from(big_a), &Value::from(big_b)),
            Some(Value::from(42i64))
        );

        let r1 = Rational::new(1, 3).unwrap();
        let r2 = Rational::new(5, 6).unwrap();
        assert_eq!(
            numeric_delta(&Value::Rational(r1.clone()), &Value::Rational(r2.clone())),
            Some(Value::Rational(Rational::new(1, 2).unwrap()))
        );
        assert_eq!(
            numeric_delta(&Value::from(1i64), &Value::Rational(r2.clone())),
            Some(Value::Rational(Rational::new(-1, 6).unwrap()))
        );
        assert_eq!(
            numeric_delta(&Value::Rational(r1.clone()), &Value::from(2i64)),
            Some(Value::Rational(Rational::new(5, 3).unwrap()))
        );

        assert_eq!(
            numeric_delta(&Value::Float(1.5), &Value::Float(4.0)),
            Some(Value::Float(2.5))
        );
        assert_eq!(
            numeric_delta(&Value::from(2i64), &Value::Float(3.5)),
            Some(Value::Float(1.5))
        );
        assert_eq!(
            numeric_delta(&Value::Float(0.5), &Value::Rational(Rational::new(3, 2).unwrap())),
            Some(Value::Float(1.0))
        );
        assert_eq!(
            numeric_delta(&Value::Rational(Rational::new(1, 2).unwrap()), &Value::Float(2.0)),
            Some(Value::Float(1.5))
        );

        // Non-finite floats and overflowed diffs yield None.
        assert_eq!(numeric_delta(&Value::Float(f64::NAN), &Value::Float(1.0)), None);
        assert_eq!(numeric_delta(&Value::Float(1.0), &Value::Float(f64::INFINITY)), None);
        assert_eq!(
            numeric_delta(&Value::Float(-f64::MAX), &Value::Float(f64::MAX)),
            None
        );

        // Booleans and non-numeric values are strictly excluded.
        assert_eq!(numeric_delta(&Value::Bool(false), &Value::Bool(true)), None);
        assert_eq!(numeric_delta(&Value::Bool(true), &Value::from(2i64)), None);
        assert_eq!(numeric_delta(&Value::from(1i64), &Value::Bool(true)), None);
        assert_eq!(numeric_delta(&Value::from("a"), &Value::from("b")), None);
        assert_eq!(numeric_delta(&Value::Null, &Value::from(1i64)), None);
    }

    #[test]
    fn diff_from_commit_delta_visits_only_whitelisted_touched_keys() {
        let before = make_game(
            &[
                (
                    "alice",
                    PersistentMap::empty()
                        .insert("hp", Value::from(100i64))
                        .insert("mood", Value::from(10i64))
                        .insert("untracked", Value::from(1i64)),
                ),
                (
                    "bob",
                    PersistentMap::empty()
                        .insert("hp", Value::from(80i64))
                        .insert("mood", Value::from(5i64)),
                ),
                (
                    "leaving",
                    PersistentMap::empty().insert("hp", Value::from(50i64)),
                ),
            ],
            PersistentMap::empty()
                .insert("weather", Value::from("sunny"))
                .insert("noise", Value::from(0i64)),
        );
        let after = make_game(
            &[
                (
                    "alice",
                    PersistentMap::empty()
                        .insert("hp", Value::from(90i64))
                        .insert("mood", Value::from(10i64))
                        .insert("untracked", Value::from(999i64)),
                ),
                (
                    "bob",
                    PersistentMap::empty()
                        .insert("hp", Value::from(80i64))
                        .insert("mood", Value::from(20i64)),
                ),
                (
                    "arriving",
                    PersistentMap::empty().insert("hp", Value::from(30i64)),
                ),
            ],
            PersistentMap::empty()
                .insert("weather", Value::from("rain"))
                .insert("noise", Value::from(7i64)),
        );

        let mut wl = WhitelistSpec::new();
        wl.register_char_key("hp").unwrap();
        wl.register_char_key("mood").unwrap();
        wl.register_global_key("weather").unwrap();

        // Only alice(hp, mood), leaving(hp), arriving(hp), untracked, and weather are in delta.
        // Notice bob(mood) changed in after, but is NOT in delta, proving no full scan occurs!
        let mut delta = CommitDelta::default();
        delta.char_keys.insert(
            Arc::from("hp"),
            BTreeSet::from([
                Arc::from("alice"),
                Arc::from("bob"),
                Arc::from("leaving"),
                Arc::from("arriving"),
            ]),
        );
        delta
            .char_keys
            .insert(Arc::from("mood"), BTreeSet::from([Arc::from("alice")]));
        delta
            .char_keys
            .insert(Arc::from("untracked"), BTreeSet::from([Arc::from("alice")]));
        delta.global_keys.insert(Arc::from("weather"));
        delta.global_keys.insert(Arc::from("noise"));

        let win = diff_from_commit_delta(&before, &after, &delta, &wl);
        assert_eq!(
            win.char_delta("alice", "hp"),
            Some(&DeltaPair {
                before: Value::from(100i64),
                after: Value::from(90i64),
            })
        );
        // alice mood was unchanged -> clamped out.
        assert_eq!(win.char_delta("alice", "mood"), None);
        // bob hp was unchanged, bob mood was not in delta -> bob absent.
        assert_eq!(win.char_deltas("bob"), None);
        // leaving removed -> (50, Null), arriving added -> (Null, 30).
        assert_eq!(
            win.char_delta("leaving", "hp"),
            Some(&DeltaPair {
                before: Value::from(50i64),
                after: Value::Null,
            })
        );
        assert_eq!(
            win.char_delta("arriving", "hp"),
            Some(&DeltaPair {
                before: Value::Null,
                after: Value::from(30i64),
            })
        );
        assert_eq!(
            win.global_delta("weather"),
            Some(&DeltaPair {
                before: Value::from("sunny"),
                after: Value::from("rain"),
            })
        );
        assert_eq!(win.global_delta("noise"), None);
        assert_eq!(
            win.affected_characters(),
            vec![Arc::from("alice"), Arc::from("arriving"), Arc::from("leaving")]
        );
    }

    #[test]
    fn diff_snapshots_whitelisted_uses_ptr_eq_fast_path() {
        let bob_data = PersistentMap::empty().insert("hp", Value::from(80i64));
        let before = make_game(
            &[
                ("alice", PersistentMap::empty().insert("hp", Value::from(100i64))),
                ("bob", bob_data.clone()),
            ],
            PersistentMap::empty().insert("weather", Value::from("sunny")),
        );
        let after = before
            .with_value(Some("alice"), "hp", Value::from(75i64))
            .unwrap();

        assert!(before.data.ptr_eq(&after.data));
        assert!(Arc::ptr_eq(
            before.characters.get("bob").unwrap(),
            after.characters.get("bob").unwrap()
        ));

        let mut wl = WhitelistSpec::new();
        wl.register_char_key("hp").unwrap();
        wl.register_global_key("weather").unwrap();

        let win = diff_snapshots_whitelisted(&before, &after, &wl);
        assert_eq!(win.affected_characters(), vec![Arc::from("alice")]);
        assert_eq!(
            win.char_delta("alice", "hp").unwrap().numeric_delta(),
            Some(Value::from(-25i64))
        );
        assert!(win.globals.is_empty());

        // Identical snapshot returns empty window immediately.
        assert!(diff_snapshots_whitelisted(&before, &before, &wl).is_empty());
    }

    #[test]
    fn merge_keeps_earliest_before_refreshes_after_and_prunes_reversions() {
        let mut w1 = ActionDeltaWindow::new();
        w1.chars.entry(Arc::from("alice")).or_default().insert(
            Arc::from("hp"),
            DeltaPair::new(Value::from(100i64), Value::from(80i64)).unwrap(),
        );
        w1.chars.entry(Arc::from("bob")).or_default().insert(
            Arc::from("mp"),
            DeltaPair::new(Value::from(50i64), Value::from(40i64)).unwrap(),
        );
        w1.globals.insert(
            Arc::from("alert"),
            DeltaPair::new(Value::Bool(false), Value::Bool(true)).unwrap(),
        );

        let mut w2 = ActionDeltaWindow::new();
        // alice hp drops further: 80 -> 60 => merged should be (100, 60)
        w2.chars.entry(Arc::from("alice")).or_default().insert(
            Arc::from("hp"),
            DeltaPair::new(Value::from(80i64), Value::from(60i64)).unwrap(),
        );
        // bob mp reverts: 40 -> 50 => dropped and bob bucket pruned!
        w2.chars.entry(Arc::from("bob")).or_default().insert(
            Arc::from("mp"),
            DeltaPair::new(Value::from(40i64), Value::from(50i64)).unwrap(),
        );
        // global alert reverts: true -> false => dropped!
        w2.globals.insert(
            Arc::from("alert"),
            DeltaPair::new(Value::Bool(true), Value::Bool(false)).unwrap(),
        );

        let merged = w1.merge(&w2);
        assert_eq!(merged.affected_characters(), vec![Arc::from("alice")]);
        assert_eq!(
            merged.char_delta("alice", "hp"),
            Some(&DeltaPair {
                before: Value::from(100i64),
                after: Value::from(60i64),
            })
        );
        assert_eq!(merged.char_deltas("bob"), None);
        assert!(merged.globals.is_empty());

        // Reverting alice hp back to 100 clears entire window.
        let mut w3 = ActionDeltaWindow::new();
        w3.chars.entry(Arc::from("alice")).or_default().insert(
            Arc::from("hp"),
            DeltaPair::new(Value::from(60i64), Value::from(100i64)).unwrap(),
        );
        let reverted_all = merged.merge(&w3);
        assert!(reverted_all.is_empty());
        assert_eq!(reverted_all.to_value(), None);
    }

    #[test]
    fn filter_targets_and_json_roundtrip() {
        let mut win = ActionDeltaWindow::new();
        win.chars.entry(Arc::from("alice")).or_default().insert(
            Arc::from("hp"),
            DeltaPair::new(Value::from(10i64), Value::from(8i64)).unwrap(),
        );
        win.chars.entry(Arc::from("bob")).or_default().insert(
            Arc::from("hp"),
            DeltaPair::new(Value::from(20i64), Value::from(15i64)).unwrap(),
        );
        win.globals.insert(
            Arc::from("day"),
            DeltaPair::new(Value::from(1i64), Value::from(2i64)).unwrap(),
        );

        let visible = BTreeSet::from([Arc::from("alice")]);
        let only_alice_and_globals = win.filter_targets(&visible, true);
        assert_eq!(only_alice_and_globals.affected_characters(), vec![Arc::from("alice")]);
        assert!(only_alice_and_globals.global_delta("day").is_some());

        let only_alice = win.filter_targets(&visible, false);
        assert_eq!(only_alice.affected_characters(), vec![Arc::from("alice")]);
        assert!(only_alice.globals.is_empty());

        let none_visible = win.filter_targets(&BTreeSet::new(), false);
        assert!(none_visible.is_empty());

        // Canonical Value + JSON roundtrip.
        let val = win.to_value().unwrap();
        let encoded = encode_json(&val).unwrap();
        let decoded = decode_json(&encoded, true).unwrap();
        let restored = ActionDeltaWindow::from_value(Some(&decoded)).unwrap();
        assert_eq!(restored, win);

        // Malformed windows rejected.
        assert!(matches!(
            ActionDeltaWindow::from_value(Some(&Value::from(1i64))),
            Err(DeltaError::MalformedWindow(_))
        ));
        let bad_pair = Value::Map(PersistentMap::from_entries([
            (
                FIELD_CHARS,
                Value::Map(PersistentMap::from_entries([(
                    "alice",
                    Value::Map(PersistentMap::from_entries([(
                        "hp",
                        Value::Seq(Arc::from([Value::from(5i64), Value::from(5i64)])),
                    )])),
                )])),
            ),
            (FIELD_GLOBALS, Value::Map(PersistentMap::empty())),
        ]));
        assert!(matches!(
            ActionDeltaWindow::from_value(Some(&bad_pair)),
            Err(DeltaError::MalformedWindow(_))
        ));
    }

    #[test]
    fn apply_commit_to_window_maps_and_state_lifecycle() {
        let a0 = PersistentMap::empty().insert("hp", Value::from(100i64));
        let a1 = a0.insert("hp", Value::from(90i64));
        let a2 = a1.insert("hp", Value::from(100i64));
        let g0 = PersistentMap::empty().insert("weather", Value::from("clear"));

        // Zero-change fast path returns (false, None).
        let (changed0, map0) = apply_commit_to_window_maps(
            None,
            &[("hp", vec![("alice", Some(&a0), Some(&a0))])],
            Some(&g0),
            Some(&g0),
            &["weather"],
        )
        .unwrap();
        assert!(!changed0);
        assert!(map0.is_none());

        // First real delta populates window.
        let (changed1, map1) = apply_commit_to_window_maps(
            None,
            &[("hp", vec![("alice", Some(&a0), Some(&a1))])],
            Some(&g0),
            Some(&g0),
            &[],
        )
        .unwrap();
        assert!(changed1);
        let win_map1 = map1.unwrap();
        let decoded1 = ActionDeltaWindow::from_persistent_map(&win_map1).unwrap();
        assert_eq!(
            decoded1.char_delta("alice", "hp"),
            Some(&DeltaPair {
                before: Value::from(100i64),
                after: Value::from(90i64),
            })
        );

        // Reverting back to 100 returns (true, None) to signal clearing WINDOW_KEY.
        let (changed2, map2) = apply_commit_to_window_maps(
            Some(&win_map1),
            &[("hp", vec![("alice", Some(&a1), Some(&a2))])],
            Some(&g0),
            Some(&g0),
            &[],
        )
        .unwrap();
        assert!(changed2);
        assert!(map2.is_none());

        // Pure Rust GameState apply + clear.
        let s0 = make_game(&[("alice", a0.clone())], g0.clone());
        let s1 = s0.with_value(Some("alice"), "hp", Value::from(90i64)).unwrap();
        let mut wl = WhitelistSpec::new();
        wl.register_char_key("hp").unwrap();
        let mut d1 = CommitDelta::default();
        d1.char_keys
            .insert(Arc::from("hp"), BTreeSet::from([Arc::from("alice")]));

        let s1_with_win = apply_commit_to_state(&s0, &s1, &d1, &wl).unwrap();
        assert!(s1_with_win.data.contains_key(WINDOW_KEY));

        let cleared = clear_window_in_state(&s1_with_win);
        assert!(!cleared.data.contains_key(WINDOW_KEY));
        let cleared_again = clear_window_in_state(&cleared);
        assert!(cleared.data.ptr_eq(&cleared_again.data));

        // Reverting through apply_commit_to_state automatically removes WINDOW_KEY.
        let s2 = s1_with_win
            .with_value(Some("alice"), "hp", Value::from(100i64))
            .unwrap();
        let s2_final = apply_commit_to_state(&s1_with_win, &s2, &d1, &wl).unwrap();
        assert!(!s2_final.data.contains_key(WINDOW_KEY));
    }

    #[test]
    fn diff_maps_whitelisted_skips_identical_pointers() {
        let a0 = PersistentMap::empty().insert("hp", Value::from(10i64));
        let a1 = a0.insert("hp", Value::from(7i64));
        let b0 = PersistentMap::empty().insert("hp", Value::from(20i64));
        let g0 = PersistentMap::empty().insert("day", Value::from(1i64));
        let g1 = g0.insert("day", Value::from(2i64));

        let win = diff_maps_whitelisted(
            &[
                ("alice", Some(&a0), Some(&a1)),
                ("bob", Some(&b0), Some(&b0)),
            ],
            &["hp"],
            Some(&g0),
            Some(&g1),
            &["day"],
        );
        assert_eq!(win.affected_characters(), vec![Arc::from("alice")]);
        assert_eq!(
            win.char_delta("alice", "hp").unwrap().numeric_delta(),
            Some(Value::from(-3i64))
        );
        assert_eq!(
            win.global_delta("day").unwrap().numeric_delta(),
            Some(Value::from(1i64))
        );
    }

    #[test]
    fn plugin_manifest_registers_schema_and_hooks() {
        let manifest = plugin_manifest();
        assert_eq!(manifest.name.as_ref(), PLUGIN_ID);
        assert_eq!(manifest.schemas.len(), 1);
        assert_eq!(manifest.hooks.len(), 3);

        let mut reg = PluginRegistry::new();
        reg.load(manifest).unwrap();
        let spec = reg.schemas().spec_of(KeyScope::Global, WINDOW_KEY).unwrap();
        assert_eq!(spec.default, Value::Null);
        assert!(spec.has_rule);

        // Validate both empty (Null) and populated window against schema.
        reg.schemas()
            .validate(KeyScope::Global, WINDOW_KEY, &Value::Null)
            .unwrap();
        let mut win = ActionDeltaWindow::new();
        win.chars.entry(Arc::from("alice")).or_default().insert(
            Arc::from("hp"),
            DeltaPair::new(Value::from(10i64), Value::from(8i64)).unwrap(),
        );
        reg.schemas()
            .validate(KeyScope::Global, WINDOW_KEY, &win.to_value().unwrap())
            .unwrap();

        let rules = reg.hooks_by_kind(HookKind::StateRule);
        assert_eq!(rules.len(), 1);
        assert_eq!(rules[0].1.target_name.as_ref(), WINDOW_KEY);
        assert_eq!(
            rules[0].1.callback,
            CallbackTarget::RustNative(Arc::from("action_state_deltas::apply_window_rule"))
        );

        let maintainers = reg.hooks_by_kind(HookKind::IndexMaintainer);
        assert_eq!(maintainers.len(), 1);
        assert_eq!(maintainers[0].1.target_name.as_ref(), WINDOW_KEY);
        assert_eq!(
            maintainers[0].1.callback,
            CallbackTarget::RustNative(Arc::from("action_state_deltas::on_commit_window"))
        );

        let events = reg.hooks_by_kind(HookKind::KernelEvent);
        assert_eq!(events.len(), 1);
        assert_eq!(events[0].1.target_name.as_ref(), CLEANUP_EVENT_NAME);
        assert_eq!(events[0].1.priority, FALLBACK_CLEANUP_PRIORITY as i32);
        assert_eq!(
            events[0].1.callback,
            CallbackTarget::RustNative(Arc::from("action_state_deltas::on_cleanup_window"))
        );
    }

    #[test]
    fn diff_from_commit_delta_tracks_roster_add_and_remove() {
        let mut wl = WhitelistSpec::new();
        wl.register_char_key("hp").unwrap();
        wl.register_char_key("mood").unwrap();

        let before = make_game(
            &[(
                "bob",
                PersistentMap::empty().insert("hp", Value::from(40i64)),
            )],
            PersistentMap::empty(),
        );
        let after = make_game(
            &[(
                "alice",
                PersistentMap::empty()
                    .insert("hp", Value::from(100i64))
                    .insert("secret", Value::from(99i64)),
            )],
            PersistentMap::empty(),
        );
        let delta = CommitDelta {
            char_keys: BTreeMap::new(),
            global_keys: BTreeSet::new(),
            roster_touched: BTreeSet::from([Arc::from("alice"), Arc::from("bob")]),
            cause: erark_core::CommitCause::Direct,
        };

        let commit_win = diff_from_commit_delta(&before, &after, &delta, &wl);
        let snap_win = diff_snapshots_whitelisted(&before, &after, &wl);
        assert_eq!(commit_win, snap_win);
        assert_eq!(
            commit_win.char_delta("alice", "hp"),
            Some(&DeltaPair {
                before: Value::Null,
                after: Value::from(100i64),
            })
        );
        assert_eq!(
            commit_win.char_delta("bob", "hp"),
            Some(&DeltaPair {
                before: Value::from(40i64),
                after: Value::Null,
            })
        );
        assert!(commit_win.char_delta("alice", "secret").is_none());
    }
}

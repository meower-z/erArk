use std::cell::RefCell;
use std::cmp::Reverse;
use std::collections::{BTreeMap, HashMap, HashSet};

use num_bigint::BigInt;
use crate::ast::{BoolExpr, ExprContext, ExprError, FormulaExpr, Rational, ScalarValue};

use crate::fold::{FoldEnv, fold_bool_expr, fold_formula_expr};
use crate::{
    ActionField, AdjusterMode, DEFAULT_ROLE, RoleSlotSpec, RoleSource, SymbolError, SymbolKind,
    SymbolScope, SymbolSource, SymbolValue, canonical_key, parse_symbol_ref, validate_role_name,
    validate_symbol_name,
};

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ManifestSymbolDecl {
    pub plugin_id: String,
    pub enabled: bool,
    pub absent_value: SymbolValue,
    pub scope: Option<SymbolScope>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SymbolDef {
    pub name: String,
    pub kind: SymbolKind,
    pub scope: SymbolScope,
    pub absent_value: SymbolValue,
    pub source: SymbolSource,
    pub owner_plugin: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct UnionClause {
    pub expr: BoolExpr,
    pub priority: i64,
    pub order: usize,
    pub plugin_id: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AdjusterTerm {
    pub expr: FormulaExpr,
    pub priority: i64,
    pub order: usize,
    pub plugin_id: Option<String>,
}

#[derive(Clone, Debug, Default)]
struct BuilderAdjusterSlot {
    mode: Option<AdjusterMode>,
    terms: Vec<AdjusterTerm>,
}

#[derive(Clone, Debug)]
pub struct SymbolRegistryBuilder {
    manifest_decls: HashMap<String, ManifestSymbolDecl>,
    roles: HashMap<String, RoleSlotSpec>,
    symbols: HashMap<String, SymbolDef>,
    fallbacks: HashMap<String, SymbolValue>,
    unions: HashMap<String, Vec<UnionClause>>,
    adjusters: HashMap<String, BuilderAdjusterSlot>,
    next_order: usize,
}

impl Default for SymbolRegistryBuilder {
    fn default() -> Self {
        Self::new()
    }
}

impl SymbolRegistryBuilder {
    pub fn new() -> Self {
        let mut roles = HashMap::new();
        roles.insert(
            DEFAULT_ROLE.to_string(),
            RoleSlotSpec {
                name: DEFAULT_ROLE.to_string(),
                source: RoleSource::Explicit,
                allow_missing: false,
            },
        );
        Self {
            manifest_decls: HashMap::new(),
            roles,
            symbols: HashMap::new(),
            fallbacks: HashMap::new(),
            unions: HashMap::new(),
            adjusters: HashMap::new(),
            next_order: 0,
        }
    }

    pub fn add_manifest_decl(
        &mut self,
        name: String,
        decl: ManifestSymbolDecl,
    ) -> Result<&mut Self, SymbolError> {
        validate_symbol_name(&name)?;
        if self.manifest_decls.contains_key(&name) {
            return Err(SymbolError::DuplicateSymbol(name));
        }
        if let Some(sym) = self.symbols.get(&name) {
            if !decl.enabled {
                return Err(SymbolError::DuplicateSymbol(name));
            }
            if !sym.absent_value.numeric_compatible_eq(&decl.absent_value) {
                return Err(SymbolError::SlotConflict(format!(
                    "symbol {name:?} absent_value does not match manifest declaration"
                )));
            }
            if let Some(mscope) = decl.scope {
                if mscope != sym.scope {
                    return Err(SymbolError::SlotConflict(format!(
                        "symbol {name:?} scope {:?} does not match manifest scope {:?}",
                        sym.scope.as_str(),
                        mscope.as_str()
                    )));
                }
            }
        }
        self.manifest_decls.insert(name, decl);
        Ok(self)
    }

    pub fn register_role(&mut self, spec: RoleSlotSpec) -> Result<&mut Self, SymbolError> {
        validate_role_name(&spec.name)?;
        match &spec.source {
            RoleSource::Explicit => {}
            RoleSource::GlobalField { path } | RoleSource::IndexField { path } => {
                if path.is_empty() || path.iter().any(|p| p.is_empty()) {
                    return Err(SymbolError::InvalidSpec(format!(
                        "role {:?} field path cannot be empty",
                        spec.name
                    )));
                }
            }
            RoleSource::CharField { from_role, path } => {
                validate_role_name(from_role)?;
                if path.is_empty() || path.iter().any(|p| p.is_empty()) {
                    return Err(SymbolError::InvalidSpec(format!(
                        "role {:?} char_field path cannot be empty",
                        spec.name
                    )));
                }
            }
            RoleSource::Callback { callback_name } => {
                if callback_name.is_empty() {
                    return Err(SymbolError::InvalidSpec(format!(
                        "role {:?} callback_name cannot be empty",
                        spec.name
                    )));
                }
            }
        }
        if self.roles.contains_key(&spec.name) {
            return Err(SymbolError::SlotConflict(format!(
                "role {:?} is already registered",
                spec.name
            )));
        }
        self.roles.insert(spec.name.clone(), spec);
        Ok(self)
    }

    pub fn register_symbol(&mut self, def: SymbolDef) -> Result<&mut Self, SymbolError> {
        validate_symbol_name(&def.name)?;
        if !def.absent_value.matches_kind(def.kind) {
            return Err(SymbolError::TypeError(format!(
                "symbol {:?} absent_value ({}) does not match kind {:?}",
                def.name,
                def.absent_value.type_name(),
                def.kind.as_str()
            )));
        }
        validate_symbol_source(&def)?;

        if self.symbols.contains_key(&def.name) {
            return Err(SymbolError::DuplicateSymbol(def.name));
        }
        if let Some(decl) = self.manifest_decls.get(&def.name) {
            if !decl.enabled {
                return Err(SymbolError::DuplicateSymbol(def.name));
            }
            if !def.absent_value.numeric_compatible_eq(&decl.absent_value) {
                return Err(SymbolError::SlotConflict(format!(
                    "symbol {:?} absent_value does not match manifest declaration",
                    def.name
                )));
            }
            if let Some(mscope) = decl.scope {
                if mscope != def.scope {
                    return Err(SymbolError::SlotConflict(format!(
                        "symbol {:?} scope {:?} does not match manifest scope {:?}",
                        def.name,
                        def.scope.as_str(),
                        mscope.as_str()
                    )));
                }
            }
        }
        self.symbols.insert(def.name.clone(), def);
        Ok(self)
    }

    pub fn declare_fallback(
        &mut self,
        name: String,
        absent_value: SymbolValue,
    ) -> Result<&mut Self, SymbolError> {
        validate_symbol_name(&name)?;
        if let Some(existing) = self.fallbacks.get(&name) {
            if !existing.numeric_compatible_eq(&absent_value) {
                return Err(SymbolError::SlotConflict(format!(
                    "conflicting fallback absent_value for symbol {name:?}"
                )));
            }
            return Ok(self);
        }
        self.fallbacks.insert(name, absent_value);
        Ok(self)
    }

    pub fn declare_union(&mut self, name: String) -> Result<&mut Self, SymbolError> {
        validate_symbol_name(&name)?;
        self.unions.entry(name).or_default();
        Ok(self)
    }

    pub fn contribute_union(
        &mut self,
        name: String,
        expr: BoolExpr,
        priority: i64,
        plugin_id: Option<String>,
    ) -> Result<&mut Self, SymbolError> {
        validate_symbol_name(&name)?;
        expr.validate()?;
        let order = self.next_order;
        self.next_order += 1;
        self.unions.entry(name).or_default().push(UnionClause {
            expr,
            priority,
            order,
            plugin_id,
        });
        Ok(self)
    }

    pub fn declare_adjuster(
        &mut self,
        name: String,
        mode: AdjusterMode,
    ) -> Result<&mut Self, SymbolError> {
        validate_symbol_name(&name)?;
        let slot = self.adjusters.entry(name.clone()).or_default();
        if let Some(existing) = slot.mode {
            if existing != mode {
                return Err(SymbolError::SlotConflict(format!(
                    "adjuster {name:?} mode conflict: existing {:?}, requested {:?}",
                    existing.as_str(),
                    mode.as_str()
                )));
            }
        } else {
            slot.mode = Some(mode);
        }
        Ok(self)
    }

    pub fn contribute_adjuster(
        &mut self,
        name: String,
        expr: FormulaExpr,
        mode: Option<AdjusterMode>,
        priority: i64,
        plugin_id: Option<String>,
    ) -> Result<&mut Self, SymbolError> {
        validate_symbol_name(&name)?;
        expr.validate()?;
        let slot = self.adjusters.entry(name.clone()).or_default();
        if let Some(requested) = mode {
            if let Some(existing) = slot.mode {
                if existing != requested {
                    return Err(SymbolError::SlotConflict(format!(
                        "adjuster {name:?} mode conflict: existing {:?}, contributor {:?}",
                        existing.as_str(),
                        requested.as_str()
                    )));
                }
            } else {
                slot.mode = Some(requested);
            }
        }
        let order = self.next_order;
        self.next_order += 1;
        slot.terms.push(AdjusterTerm {
            expr,
            priority,
            order,
            plugin_id,
        });
        Ok(self)
    }

    pub fn compile(mut self) -> Result<CompiledSymbolEngine, SymbolError> {
        validate_role_graph(&self.roles)?;

        let sub_expr_order = topo_sort_sub_exprs(&self.symbols)?;
        let mut folded_consts: HashMap<String, SymbolValue> = HashMap::new();

        for name in sub_expr_order {
            let sym_entry = self.symbols.get(&name).expect("name from self.symbols");
            let preserve_actor = sym_entry.scope == SymbolScope::Character;
            let source = sym_entry.source.clone();
            let env = FoldEnv {
                roles: &self.roles,
                symbols: &self.symbols,
                folded_consts: &folded_consts,
                manifest_decls: &self.manifest_decls,
                base_fallbacks: &self.fallbacks,
                call_fallbacks: None,
                preserve_explicit_default_role: preserve_actor,
            };
            match source {
                SymbolSource::BoolSubExpr(expr) => {
                    let folded = fold_bool_expr(&expr, &env)?;
                    let sym = self.symbols.get_mut(&name).expect("exists");
                    if let BoolExpr::Const(b) = folded {
                        let val = SymbolValue::Bool(b);
                        folded_consts.insert(name.clone(), val.clone());
                        sym.source = SymbolSource::Const(val);
                    } else {
                        sym.source = SymbolSource::BoolSubExpr(folded);
                    }
                }
                SymbolSource::FormulaSubExpr(expr) => {
                    let folded = fold_formula_expr(&expr, &env)?;
                    let sym = self.symbols.get_mut(&name).expect("exists");
                    if let FormulaExpr::Const(r) = folded {
                        let val = SymbolValue::Rational(r);
                        folded_consts.insert(name.clone(), val.clone());
                        sym.source = SymbolSource::Const(val);
                    } else {
                        sym.source = SymbolSource::FormulaSubExpr(folded);
                    }
                }
                _ => {}
            }
        }

        let env = FoldEnv {
            roles: &self.roles,
            symbols: &self.symbols,
            folded_consts: &folded_consts,
            manifest_decls: &self.manifest_decls,
            base_fallbacks: &self.fallbacks,
            call_fallbacks: None,
            preserve_explicit_default_role: false,
        };

        let mut raw_unions = HashMap::with_capacity(self.unions.len());
        let mut compiled_unions = HashMap::with_capacity(self.unions.len());
        for (name, mut clauses) in self.unions {
            clauses.sort_by_key(|c| (Reverse(c.priority), c.order));
            let combined = BoolExpr::Or(clauses.iter().map(|c| c.expr.clone()).collect());
            let folded = fold_bool_expr(&combined, &env)?;
            compiled_unions.insert(name.clone(), folded);
            raw_unions.insert(name, clauses);
        }

        let mut raw_adjusters = HashMap::with_capacity(self.adjusters.len());
        let mut compiled_adjusters = HashMap::with_capacity(self.adjusters.len());
        for (name, mut slot) in self.adjusters {
            let mode = slot.mode.ok_or_else(|| {
                SymbolError::InvalidSpec(format!(
                    "adjuster {name:?} has contributors but no declared mode"
                ))
            })?;
            slot.terms.sort_by_key(|t| (Reverse(t.priority), t.order));
            let combined = match mode {
                AdjusterMode::Multiplicative => {
                    FormulaExpr::Mul(slot.terms.iter().map(|t| t.expr.clone()).collect())
                }
                AdjusterMode::Additive => {
                    FormulaExpr::Add(slot.terms.iter().map(|t| t.expr.clone()).collect())
                }
            };
            let folded = fold_formula_expr(&combined, &env)?;
            compiled_adjusters.insert(name.clone(), (mode, folded));
            raw_adjusters.insert(name, (mode, slot.terms));
        }

        Ok(CompiledSymbolEngine {
            manifest_decls: self.manifest_decls,
            roles: self.roles,
            symbols: self.symbols,
            folded_consts,
            fallbacks: self.fallbacks,
            raw_unions,
            compiled_unions,
            raw_adjusters,
            compiled_adjusters,
        })
    }
}

fn validate_symbol_source(def: &SymbolDef) -> Result<(), SymbolError> {
    match &def.source {
        SymbolSource::Const(v) => {
            if !v.matches_kind(def.kind) {
                return Err(SymbolError::TypeError(format!(
                    "const symbol {:?} value ({}) does not match kind {:?}",
                    def.name,
                    v.type_name(),
                    def.kind.as_str()
                )));
            }
        }
        SymbolSource::CharData { path, default } => {
            if def.scope != SymbolScope::Character {
                return Err(SymbolError::SymbolScope(format!(
                    "char_data symbol {:?} requires 'character' scope",
                    def.name
                )));
            }
            if path.is_empty() || path.iter().any(|p| p.is_empty()) {
                return Err(SymbolError::InvalidSpec(format!(
                    "char_data symbol {:?} path cannot be empty",
                    def.name
                )));
            }
            if let Some(d) = default {
                if !d.matches_kind(def.kind) {
                    return Err(SymbolError::TypeError(format!(
                        "char_data symbol {:?} default ({}) does not match kind {:?}",
                        def.name,
                        d.type_name(),
                        def.kind.as_str()
                    )));
                }
            }
        }
        SymbolSource::CharAction(field) => {
            if def.scope != SymbolScope::Character {
                return Err(SymbolError::SymbolScope(format!(
                    "char_action symbol {:?} requires 'character' scope",
                    def.name
                )));
            }
            if !field.compatible_with_kind(def.kind) {
                return Err(SymbolError::TypeError(format!(
                    "char_action field {:?} is incompatible with kind {:?}",
                    field.as_str(),
                    def.kind.as_str()
                )));
            }
        }
        SymbolSource::GlobalData { path, default } | SymbolSource::IndexData { path, default } => {
            if def.scope != SymbolScope::Global {
                return Err(SymbolError::SymbolScope(format!(
                    "global/index data symbol {:?} requires 'global' scope",
                    def.name
                )));
            }
            if path.is_empty() || path.iter().any(|p| p.is_empty()) {
                return Err(SymbolError::InvalidSpec(format!(
                    "symbol {:?} path cannot be empty",
                    def.name
                )));
            }
            if let Some(d) = default {
                if !d.matches_kind(def.kind) {
                    return Err(SymbolError::TypeError(format!(
                        "symbol {:?} default ({}) does not match kind {:?}",
                        def.name,
                        d.type_name(),
                        def.kind.as_str()
                    )));
                }
            }
        }
        SymbolSource::Clock => {
            if def.scope != SymbolScope::Global {
                return Err(SymbolError::SymbolScope(format!(
                    "clock symbol {:?} requires 'global' scope",
                    def.name
                )));
            }
            if !matches!(def.kind, SymbolKind::Rational | SymbolKind::Scalar) {
                return Err(SymbolError::TypeError(format!(
                    "clock symbol {:?} requires 'rational' or 'scalar' kind, got {:?}",
                    def.name,
                    def.kind.as_str()
                )));
            }
        }
        SymbolSource::BoolSubExpr(expr) => {
            if def.kind != SymbolKind::Bool {
                return Err(SymbolError::TypeError(format!(
                    "bool_sub_expr symbol {:?} requires 'bool' kind, got {:?}",
                    def.name,
                    def.kind.as_str()
                )));
            }
            expr.validate()?;
        }
        SymbolSource::FormulaSubExpr(expr) => {
            if def.kind != SymbolKind::Rational {
                return Err(SymbolError::TypeError(format!(
                    "formula_sub_expr symbol {:?} requires 'rational' kind, got {:?}",
                    def.name,
                    def.kind.as_str()
                )));
            }
            expr.validate()?;
        }
        SymbolSource::BoolCallback { callback_name } => {
            if def.kind != SymbolKind::Bool {
                return Err(SymbolError::TypeError(format!(
                    "bool_callback symbol {:?} requires 'bool' kind, got {:?}",
                    def.name,
                    def.kind.as_str()
                )));
            }
            if callback_name.is_empty() {
                return Err(SymbolError::InvalidSpec(format!(
                    "bool_callback symbol {:?} callback_name cannot be empty",
                    def.name
                )));
            }
        }
        SymbolSource::FormulaCallback { callback_name } => {
            if def.kind != SymbolKind::Rational {
                return Err(SymbolError::TypeError(format!(
                    "formula_callback symbol {:?} requires 'rational' kind, got {:?}",
                    def.name,
                    def.kind.as_str()
                )));
            }
            if callback_name.is_empty() {
                return Err(SymbolError::InvalidSpec(format!(
                    "formula_callback symbol {:?} callback_name cannot be empty",
                    def.name
                )));
            }
        }
        SymbolSource::ValueCallback { callback_name } => {
            if callback_name.is_empty() {
                return Err(SymbolError::InvalidSpec(format!(
                    "value_callback symbol {:?} callback_name cannot be empty",
                    def.name
                )));
            }
        }
    }
    Ok(())
}

fn validate_role_graph(roles: &HashMap<String, RoleSlotSpec>) -> Result<(), SymbolError> {
    let mut sorted_names: Vec<&String> = roles.keys().collect();
    sorted_names.sort();

    for name in &sorted_names {
        let spec = &roles[*name];
        if let RoleSource::CharField { from_role, .. } = &spec.source {
            if !roles.contains_key(from_role) {
                return Err(SymbolError::UnknownRole(from_role.clone()));
            }
        }
    }

    let mut state: HashMap<&str, u8> = HashMap::new();
    for name in sorted_names {
        dfs_role(name.as_str(), roles, &mut state)?;
    }
    Ok(())
}

fn dfs_role<'a>(
    role: &'a str,
    roles: &'a HashMap<String, RoleSlotSpec>,
    state: &mut HashMap<&'a str, u8>,
) -> Result<(), SymbolError> {
    match state.get(role).copied().unwrap_or(0) {
        2 => return Ok(()),
        1 => {
            return Err(SymbolError::CyclicSymbol(format!(
                "cyclic role dependency involving {role:?}"
            )));
        }
        _ => {}
    }
    state.insert(role, 1);
    if let Some(spec) = roles.get(role) {
        if let RoleSource::CharField { from_role, .. } = &spec.source {
            dfs_role(from_role.as_str(), roles, state)?;
        }
    }
    state.insert(role, 2);
    Ok(())
}

fn collect_bool_deps(expr: &BoolExpr, out: &mut Vec<String>) -> Result<(), SymbolError> {
    match expr {
        BoolExpr::Const(_) => Ok(()),
        BoolExpr::Not(inner) => collect_bool_deps(inner, out),
        BoolExpr::And(items) | BoolExpr::Or(items) => {
            for item in items {
                collect_bool_deps(item, out)?;
            }
            Ok(())
        }
        BoolExpr::Cmp { lhs, rhs, .. } => {
            collect_formula_deps(lhs, out)?;
            collect_formula_deps(rhs, out)
        }
        BoolExpr::MapEq { .. }
        | BoolExpr::MapIn { .. }
        | BoolExpr::MapPresent { .. }
        | BoolExpr::MapHasAttrKey { .. } => Ok(()),
        BoolExpr::AttrEq { attr, .. }
        | BoolExpr::AttrIn { attr, .. }
        | BoolExpr::AttrContains { attr, .. }
        | BoolExpr::Callback(attr) => {
            let (_, name) = parse_symbol_ref(attr)?;
            out.push(name.to_string());
            Ok(())
        }
    }
}

fn collect_formula_deps(expr: &FormulaExpr, out: &mut Vec<String>) -> Result<(), SymbolError> {
    match expr {
        FormulaExpr::Const(_) | FormulaExpr::MapAttr { .. } => Ok(()),
        FormulaExpr::Attr(raw) | FormulaExpr::Callback(raw) => {
            let (_, name) = parse_symbol_ref(raw)?;
            out.push(name.to_string());
            Ok(())
        }
        FormulaExpr::Neg(inner)
        | FormulaExpr::Abs(inner)
        | FormulaExpr::Floor(inner)
        | FormulaExpr::Trunc(inner) => collect_formula_deps(inner, out),
        FormulaExpr::Jitter { base, .. } => collect_formula_deps(base, out),
        FormulaExpr::Add(items)
        | FormulaExpr::Mul(items)
        | FormulaExpr::Min(items)
        | FormulaExpr::Max(items) => {
            for item in items {
                collect_formula_deps(item, out)?;
            }
            Ok(())
        }
        FormulaExpr::Sub(lhs, rhs) | FormulaExpr::Div(lhs, rhs) => {
            collect_formula_deps(lhs, out)?;
            collect_formula_deps(rhs, out)
        }
        FormulaExpr::Clamp { value, lo, hi } => {
            collect_formula_deps(value, out)?;
            collect_formula_deps(lo, out)?;
            collect_formula_deps(hi, out)
        }
        FormulaExpr::IfElse {
            cond,
            then_expr,
            else_expr,
        } => {
            collect_bool_deps(cond, out)?;
            collect_formula_deps(then_expr, out)?;
            collect_formula_deps(else_expr, out)
        }
    }
}

fn topo_sort_sub_exprs(symbols: &HashMap<String, SymbolDef>) -> Result<Vec<String>, SymbolError> {
    let mut sub_names: Vec<String> = symbols
        .iter()
        .filter(|(_, def)| {
            matches!(
                def.source,
                SymbolSource::BoolSubExpr(_) | SymbolSource::FormulaSubExpr(_)
            )
        })
        .map(|(name, _)| name.clone())
        .collect();
    sub_names.sort();

    let sub_set: HashSet<&str> = sub_names.iter().map(|s| s.as_str()).collect();
    let mut deps_map: BTreeMap<String, Vec<String>> = BTreeMap::new();
    for name in &sub_names {
        let mut raw_deps = Vec::new();
        match &symbols[name].source {
            SymbolSource::BoolSubExpr(e) => collect_bool_deps(e, &mut raw_deps)?,
            SymbolSource::FormulaSubExpr(e) => collect_formula_deps(e, &mut raw_deps)?,
            _ => {}
        }
        let filtered: Vec<String> = raw_deps
            .into_iter()
            .filter(|d| sub_set.contains(d.as_str()))
            .collect();
        deps_map.insert(name.clone(), filtered);
    }

    let mut state: HashMap<String, u8> = HashMap::new();
    let mut order = Vec::with_capacity(sub_names.len());
    for name in &sub_names {
        dfs_sub_expr(name, &deps_map, &mut state, &mut order)?;
    }
    Ok(order)
}

fn dfs_sub_expr(
    name: &str,
    deps_map: &BTreeMap<String, Vec<String>>,
    state: &mut HashMap<String, u8>,
    order: &mut Vec<String>,
) -> Result<(), SymbolError> {
    match state.get(name).copied().unwrap_or(0) {
        2 => return Ok(()),
        1 => {
            return Err(SymbolError::CyclicSymbol(format!(
                "cyclic sub-expression symbol dependency involving {name:?}"
            )));
        }
        _ => {}
    }
    state.insert(name.to_string(), 1);
    if let Some(deps) = deps_map.get(name) {
        for dep in deps {
            dfs_sub_expr(dep, deps_map, state, order)?;
        }
    }
    state.insert(name.to_string(), 2);
    order.push(name.to_string());
    Ok(())
}

#[derive(Clone, Debug)]
pub struct CompiledSymbolEngine {
    manifest_decls: HashMap<String, ManifestSymbolDecl>,
    roles: HashMap<String, RoleSlotSpec>,
    symbols: HashMap<String, SymbolDef>,
    folded_consts: HashMap<String, SymbolValue>,
    fallbacks: HashMap<String, SymbolValue>,
    raw_unions: HashMap<String, Vec<UnionClause>>,
    compiled_unions: HashMap<String, BoolExpr>,
    raw_adjusters: HashMap<String, (AdjusterMode, Vec<AdjusterTerm>)>,
    compiled_adjusters: HashMap<String, (AdjusterMode, FormulaExpr)>,
}

impl CompiledSymbolEngine {
    fn fold_env<'a>(&'a self, call_fallbacks: Option<&'a HashMap<String, SymbolValue>>) -> FoldEnv<'a> {
        FoldEnv {
            roles: &self.roles,
            symbols: &self.symbols,
            folded_consts: &self.folded_consts,
            manifest_decls: &self.manifest_decls,
            base_fallbacks: &self.fallbacks,
            call_fallbacks,
            preserve_explicit_default_role: false,
        }
    }

    pub fn fold_bool(
        &self,
        expr: &BoolExpr,
        fallbacks: Option<&HashMap<String, SymbolValue>>,
    ) -> Result<BoolExpr, SymbolError> {
        fold_bool_expr(expr, &self.fold_env(fallbacks))
    }

    pub fn fold_formula(
        &self,
        expr: &FormulaExpr,
        fallbacks: Option<&HashMap<String, SymbolValue>>,
    ) -> Result<FormulaExpr, SymbolError> {
        fold_formula_expr(expr, &self.fold_env(fallbacks))
    }

    pub fn compile_union(
        &self,
        name: &str,
        fallbacks: Option<&HashMap<String, SymbolValue>>,
    ) -> Result<BoolExpr, SymbolError> {
        validate_symbol_name(name)?;
        let Some(clauses) = self.raw_unions.get(name) else {
            return Err(SymbolError::UnknownSymbol(name.to_string()));
        };
        if fallbacks.is_none_or(|m| m.is_empty()) {
            return Ok(self.compiled_unions[name].clone());
        }
        let combined = BoolExpr::Or(clauses.iter().map(|c| c.expr.clone()).collect());
        self.fold_bool(&combined, fallbacks)
    }

    pub fn compile_adjuster(
        &self,
        name: &str,
        mode: Option<AdjusterMode>,
        fallbacks: Option<&HashMap<String, SymbolValue>>,
    ) -> Result<FormulaExpr, SymbolError> {
        validate_symbol_name(name)?;
        let Some((declared_mode, terms)) = self.raw_adjusters.get(name) else {
            return match mode {
                Some(AdjusterMode::Multiplicative) => Ok(FormulaExpr::Const(Rational::one())),
                Some(AdjusterMode::Additive) => Ok(FormulaExpr::Const(Rational::zero())),
                None => Err(SymbolError::UnknownSymbol(name.to_string())),
            };
        };
        if let Some(requested) = mode {
            if requested != *declared_mode {
                return Err(SymbolError::SlotConflict(format!(
                    "adjuster {name:?} mode conflict: compiled {:?}, requested {:?}",
                    declared_mode.as_str(),
                    requested.as_str()
                )));
            }
        }
        if fallbacks.is_none_or(|m| m.is_empty()) {
            return Ok(self.compiled_adjusters[name].1.clone());
        }
        let combined = match declared_mode {
            AdjusterMode::Multiplicative => {
                FormulaExpr::Mul(terms.iter().map(|t| t.expr.clone()).collect())
            }
            AdjusterMode::Additive => {
                FormulaExpr::Add(terms.iter().map(|t| t.expr.clone()).collect())
            }
        };
        self.fold_formula(&combined, fallbacks)
    }

    pub fn compiled_union(&self, name: &str) -> Result<&BoolExpr, SymbolError> {
        self.compiled_unions
            .get(name)
            .ok_or_else(|| SymbolError::UnknownSymbol(name.to_string()))
    }

    pub fn compiled_adjuster(&self, name: &str) -> Result<&FormulaExpr, SymbolError> {
        self.compiled_adjusters
            .get(name)
            .map(|(_, expr)| expr)
            .ok_or_else(|| SymbolError::UnknownSymbol(name.to_string()))
    }

    pub fn validate_explicit_roles(
        &self,
        roles: &HashMap<String, Option<String>>,
    ) -> Result<(), SymbolError> {
        for role_name in roles.keys() {
            if !self.roles.contains_key(role_name) {
                return Err(SymbolError::UnknownRole(role_name.clone()));
            }
        }
        Ok(())
    }

    pub fn has_role(&self, role: &str) -> bool {
        self.roles.contains_key(role)
    }

    pub fn symbol_scope(&self, name: &str) -> Option<SymbolScope> {
        if let Some(sym) = self.symbols.get(name) {
            return Some(sym.scope);
        }
        if let Some(decl) = self.manifest_decls.get(name) {
            return decl.scope;
        }
        None
    }
}

pub trait StateSnapshot {
    fn clock(&self) -> Result<i64, SymbolError>;
    fn has_character(&self, who: &str) -> Result<bool, SymbolError>;
    fn get_char_data(&self, who: &str, path: &[String]) -> Result<Option<SymbolValue>, SymbolError>;
    fn get_char_action_field(
        &self,
        who: &str,
        field: ActionField,
    ) -> Result<SymbolValue, SymbolError>;
    fn get_global_data(&self, path: &[String]) -> Result<Option<SymbolValue>, SymbolError>;
    fn get_index_data(&self, path: &[String]) -> Result<Option<SymbolValue>, SymbolError>;
}

pub trait CallbackHost {
    fn eval_bool(&self, callback_name: &str, who: Option<&str>) -> Result<bool, SymbolError>;
    fn eval_formula(
        &self,
        callback_name: &str,
        who: Option<&str>,
    ) -> Result<Rational, SymbolError>;
    fn eval_value(
        &self,
        callback_name: &str,
        who: Option<&str>,
    ) -> Result<SymbolValue, SymbolError>;
    fn resolve_role(&self, callback_name: &str) -> Result<Option<String>, SymbolError>;
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct QueryStats {
    pub cache_hits: usize,
    pub cache_misses: usize,
    pub callback_calls: usize,
    pub role_resolutions: usize,
}

#[derive(Clone, Debug, Default)]
pub struct EvalMemo {
    pub roles: HashMap<String, Option<String>>,
    pub values: HashMap<String, SymbolValue>,
    pub stats: QueryStats,
    pub callback_counts: HashMap<String, usize>,
    in_progress_symbols: HashSet<String>,
    in_progress_roles: HashSet<String>,
}

impl EvalMemo {
    pub fn new() -> Self {
        Self::default()
    }
}

enum MemoRef<'m> {
    Owned(RefCell<EvalMemo>),
    Borrowed(&'m RefCell<EvalMemo>),
}

impl<'m> MemoRef<'m> {
    fn cell(&self) -> &RefCell<EvalMemo> {
        match self {
            MemoRef::Owned(c) => c,
            MemoRef::Borrowed(c) => c,
        }
    }
}

pub struct EvalSession<'a, 'm, S: StateSnapshot, C: CallbackHost> {
    engine: &'a CompiledSymbolEngine,
    snapshot: &'a S,
    callbacks: &'a C,
    explicit_roles: &'a HashMap<String, Option<String>>,
    memo: MemoRef<'m>,
    last_err: RefCell<Option<SymbolError>>,
}

impl<'a, S: StateSnapshot, C: CallbackHost> EvalSession<'a, 'a, S, C> {
    pub fn new(
        engine: &'a CompiledSymbolEngine,
        snapshot: &'a S,
        callbacks: &'a C,
        explicit_roles: &'a HashMap<String, Option<String>>,
    ) -> Result<Self, SymbolError> {
        engine.validate_explicit_roles(explicit_roles)?;
        Ok(Self {
            engine,
            snapshot,
            callbacks,
            explicit_roles,
            memo: MemoRef::Owned(RefCell::new(EvalMemo::new())),
            last_err: RefCell::new(None),
        })
    }
}

impl<'a, 'm, S: StateSnapshot, C: CallbackHost> EvalSession<'a, 'm, S, C> {
    pub fn with_memo(
        engine: &'a CompiledSymbolEngine,
        snapshot: &'a S,
        callbacks: &'a C,
        explicit_roles: &'a HashMap<String, Option<String>>,
        memo: &'m RefCell<EvalMemo>,
    ) -> Self {
        Self {
            engine,
            snapshot,
            callbacks,
            explicit_roles,
            memo: MemoRef::Borrowed(memo),
            last_err: RefCell::new(None),
        }
    }

    fn record_err(&self, err: SymbolError) -> ExprError {
        let out = match &err {
            SymbolError::DivisionByZero => ExprError::DivisionByZero,
            SymbolError::TypeError(msg) => ExprError::TypeError(msg.clone()),
            other => ExprError::ExternalError(other.to_string()),
        };
        let mut slot = self.last_err.borrow_mut();
        if slot.is_none() {
            *slot = Some(err);
        }
        out
    }

    fn take_err(&self) -> Option<SymbolError> {
        self.last_err.borrow_mut().take()
    }

    pub fn stats(&self) -> QueryStats {
        self.memo.cell().borrow().stats
    }

    pub fn callback_counts(&self) -> HashMap<String, usize> {
        self.memo.cell().borrow().callback_counts.clone()
    }

    pub fn eval_bool(&self, expr: &BoolExpr) -> Result<bool, SymbolError> {
        self.eval_bool_with_role(expr, DEFAULT_ROLE)
    }

    pub fn eval_formula(&self, expr: &FormulaExpr) -> Result<Rational, SymbolError> {
        self.eval_formula_with_role(expr, DEFAULT_ROLE)
    }

    fn eval_bool_with_role(&self, expr: &BoolExpr, active_role: &str) -> Result<bool, SymbolError> {
        let ctx = ScopedExprContext {
            session: self,
            active_role,
        };
        match expr.eval(&ctx) {
            Ok(v) => Ok(v),
            Err(e) => {
                if let Some(orig) = self.take_err() {
                    Err(orig)
                } else {
                    Err(SymbolError::from(e))
                }
            }
        }
    }

    fn eval_formula_with_role(
        &self,
        expr: &FormulaExpr,
        active_role: &str,
    ) -> Result<Rational, SymbolError> {
        let ctx = ScopedExprContext {
            session: self,
            active_role,
        };
        match expr.eval(&ctx) {
            Ok(v) => Ok(v),
            Err(e) => {
                if let Some(orig) = self.take_err() {
                    Err(orig)
                } else {
                    Err(SymbolError::from(e))
                }
            }
        }
    }

    pub fn eval_union(&self, name: &str) -> Result<bool, SymbolError> {
        let expr = self.engine.compiled_union(name)?;
        self.eval_bool(expr)
    }

    pub fn eval_adjuster(&self, name: &str) -> Result<Rational, SymbolError> {
        let expr = self.engine.compiled_adjuster(name)?;
        self.eval_formula(expr)
    }

    pub fn resolve(&self, symbol_ref: &str) -> Result<SymbolValue, SymbolError> {
        self.resolve_in_role(symbol_ref, DEFAULT_ROLE)
    }

    pub fn resolve_bool(&self, symbol_ref: &str) -> Result<bool, SymbolError> {
        self.resolve(symbol_ref)?.as_bool()
    }

    pub fn resolve_number(&self, symbol_ref: &str) -> Result<Rational, SymbolError> {
        self.resolve(symbol_ref)?.as_rational()
    }

    pub fn resolve_role(&self, role: &str) -> Result<Option<String>, SymbolError> {
        let Some(spec) = self.engine.roles.get(role) else {
            return Err(SymbolError::UnknownRole(role.to_string()));
        };

        if let Some(cached) = self.memo.cell().borrow().roles.get(role) {
            return match cached {
                Some(who) => Ok(Some(who.clone())),
                None => {
                    if spec.allow_missing {
                        Ok(None)
                    } else {
                        Err(SymbolError::MissingRole(role.to_string()))
                    }
                }
            };
        }

        {
            let mut memo = self.memo.cell().borrow_mut();
            if !memo.in_progress_roles.insert(role.to_string()) {
                return Err(SymbolError::CyclicSymbol(format!(
                    "cyclic role resolution involving {role:?}"
                )));
            }
        }

        let compute_res = self.compute_role(role, spec);

        {
            let mut memo = self.memo.cell().borrow_mut();
            memo.in_progress_roles.remove(role);
        }

        let resolved_opt = compute_res?;

        let validated_opt = match resolved_opt {
            Some(who) => {
                if self.snapshot.has_character(&who)? {
                    Some(who)
                } else {
                    None
                }
            }
            None => None,
        };

        {
            let mut memo = self.memo.cell().borrow_mut();
            memo.stats.role_resolutions += 1;
            memo.roles.insert(role.to_string(), validated_opt.clone());
        }

        match validated_opt {
            Some(who) => Ok(Some(who)),
            None => {
                if spec.allow_missing {
                    Ok(None)
                } else {
                    Err(SymbolError::MissingRole(role.to_string()))
                }
            }
        }
    }

    fn compute_role(
        &self,
        role: &str,
        spec: &RoleSlotSpec,
    ) -> Result<Option<String>, SymbolError> {
        if let Some(explicit) = self.explicit_roles.get(role) {
            return Ok(explicit.clone());
        }
        match &spec.source {
            RoleSource::Explicit => Ok(None),
            RoleSource::GlobalField { path } => {
                let raw = self.snapshot.get_global_data(path)?;
                extract_role_id(raw, role)
            }
            RoleSource::IndexField { path } => {
                let raw = self.snapshot.get_index_data(path)?;
                extract_role_id(raw, role)
            }
            RoleSource::CharField { from_role, path } => {
                let Some(parent_who) = self.resolve_role(from_role)? else {
                    return Ok(None);
                };
                let raw = self.snapshot.get_char_data(&parent_who, path)?;
                extract_role_id(raw, role)
            }
            RoleSource::Callback { callback_name } => {
                {
                    let mut memo = self.memo.cell().borrow_mut();
                    memo.stats.callback_calls += 1;
                    *memo
                        .callback_counts
                        .entry(callback_name.clone())
                        .or_insert(0) += 1;
                }
                self.callbacks.resolve_role(callback_name)
            }
        }
    }

    fn resolve_in_role(
        &self,
        raw_ref: &str,
        active_role: &str,
    ) -> Result<SymbolValue, SymbolError> {
        let (explicit_role, name) = parse_symbol_ref(raw_ref)?;

        if let Some(sym) = self.engine.symbols.get(name) {
            let eff_role: Option<&str> = match sym.scope {
                SymbolScope::Global => {
                    if let Some(r) = explicit_role {
                        return Err(SymbolError::SymbolScope(format!(
                            "global symbol {name:?} cannot use role prefix {r:?}"
                        )));
                    }
                    None
                }
                SymbolScope::Character => {
                    let r = explicit_role.unwrap_or(active_role);
                    if !self.engine.roles.contains_key(r) {
                        return Err(SymbolError::UnknownRole(r.to_string()));
                    }
                    Some(r)
                }
            };

            let key = canonical_key(sym.scope, eff_role, name);
            {
                let mut memo = self.memo.cell().borrow_mut();
                if let Some(cached) = memo.values.get(&key).cloned() {
                    memo.stats.cache_hits += 1;
                    return Ok(cached);
                }
                if !memo.in_progress_symbols.insert(key.clone()) {
                    return Err(SymbolError::CyclicSymbol(format!(
                        "cyclic symbol evaluation involving {key:?}"
                    )));
                }
                memo.stats.cache_misses += 1;
            }

            let computed = self.compute_active_symbol(sym, eff_role);

            {
                let mut memo = self.memo.cell().borrow_mut();
                memo.in_progress_symbols.remove(&key);
                if let Ok(ref val) = computed {
                    memo.values.insert(key, val.clone());
                }
            }
            return computed;
        }

        if let Some(decl) = self.engine.manifest_decls.get(name) {
            if !decl.enabled {
                if decl.scope == Some(SymbolScope::Global) {
                    if let Some(r) = explicit_role {
                        return Err(SymbolError::SymbolScope(format!(
                            "global symbol {name:?} cannot use role prefix {r:?}"
                        )));
                    }
                }
                if let Some(r) = explicit_role {
                    if !self.engine.roles.contains_key(r) {
                        return Err(SymbolError::UnknownRole(r.to_string()));
                    }
                }
                return Ok(decl.absent_value.clone());
            }
            return Err(SymbolError::UnboundSymbol(name.to_string()));
        }

        if let Some(fb) = self.engine.fallbacks.get(name) {
            if let Some(r) = explicit_role {
                if !self.engine.roles.contains_key(r) {
                    return Err(SymbolError::UnknownRole(r.to_string()));
                }
            }
            return Ok(fb.clone());
        }

        Err(SymbolError::UnknownSymbol(name.to_string()))
    }

    fn compute_active_symbol(
        &self,
        sym: &SymbolDef,
        eff_role: Option<&str>,
    ) -> Result<SymbolValue, SymbolError> {
        if let SymbolSource::Const(v) = &sym.source {
            return Ok(v.clone());
        }

        let resolved_who: Option<String> = match sym.scope {
            SymbolScope::Global => None,
            SymbolScope::Character => {
                let role_name = eff_role.unwrap_or(DEFAULT_ROLE);
                match self.resolve_role(role_name)? {
                    Some(who) => Some(who),
                    None => return Ok(sym.absent_value.clone()),
                }
            }
        };

        let val = match &sym.source {
            SymbolSource::Const(v) => v.clone(),
            SymbolSource::CharData { path, default } => {
                let who = resolved_who.as_deref().expect("character scope has who");
                match self.snapshot.get_char_data(who, path)? {
                    Some(v) => v,
                    None => default.clone().unwrap_or_else(|| sym.absent_value.clone()),
                }
            }
            SymbolSource::CharAction(field) => {
                let who = resolved_who.as_deref().expect("character scope has who");
                self.snapshot.get_char_action_field(who, *field)?
            }
            SymbolSource::GlobalData { path, default } => {
                match self.snapshot.get_global_data(path)? {
                    Some(v) => v,
                    None => default.clone().unwrap_or_else(|| sym.absent_value.clone()),
                }
            }
            SymbolSource::IndexData { path, default } => {
                match self.snapshot.get_index_data(path)? {
                    Some(v) => v,
                    None => default.clone().unwrap_or_else(|| sym.absent_value.clone()),
                }
            }
            SymbolSource::Clock => SymbolValue::Int(BigInt::from(self.snapshot.clock()?)),
            SymbolSource::BoolSubExpr(expr) => {
                let sub_role = eff_role.unwrap_or(DEFAULT_ROLE);
                let b = self.eval_bool_with_role(expr, sub_role)?;
                SymbolValue::Bool(b)
            }
            SymbolSource::FormulaSubExpr(expr) => {
                let sub_role = eff_role.unwrap_or(DEFAULT_ROLE);
                let r = self.eval_formula_with_role(expr, sub_role)?;
                SymbolValue::Rational(r)
            }
            SymbolSource::BoolCallback { callback_name } => {
                self.record_callback_call(callback_name);
                let b = self
                    .callbacks
                    .eval_bool(callback_name, resolved_who.as_deref())?;
                SymbolValue::Bool(b)
            }
            SymbolSource::FormulaCallback { callback_name } => {
                self.record_callback_call(callback_name);
                let r = self
                    .callbacks
                    .eval_formula(callback_name, resolved_who.as_deref())?;
                SymbolValue::Rational(r)
            }
            SymbolSource::ValueCallback { callback_name } => {
                self.record_callback_call(callback_name);
                self.callbacks
                    .eval_value(callback_name, resolved_who.as_deref())?
            }
        };

        if !val.matches_kind(sym.kind) {
            return Err(SymbolError::TypeError(format!(
                "symbol {:?} resolved to {} which does not match declared kind {:?}",
                sym.name,
                val.type_name(),
                sym.kind.as_str()
            )));
        }

        Ok(val)
    }

    fn record_callback_call(&self, callback_name: &str) {
        let mut memo = self.memo.cell().borrow_mut();
        memo.stats.callback_calls += 1;
        *memo
            .callback_counts
            .entry(callback_name.to_string())
            .or_insert(0) += 1;
    }
}

fn extract_role_id(raw: Option<SymbolValue>, role: &str) -> Result<Option<String>, SymbolError> {
    match raw {
        None | Some(SymbolValue::Null) => Ok(None),
        Some(SymbolValue::Str(s)) => Ok(Some(s)),
        Some(other) => Err(SymbolError::TypeError(format!(
            "role {role:?} field must resolve to str or null, got {}",
            other.type_name()
        ))),
    }
}

struct ScopedExprContext<'a, 'm, 's, S: StateSnapshot, C: CallbackHost> {
    session: &'s EvalSession<'a, 'm, S, C>,
    active_role: &'s str,
}

impl<S: StateSnapshot, C: CallbackHost> ExprContext for ScopedExprContext<'_, '_, '_, S, C> {
    fn get_scalar_attr(&self, attr: &str) -> Result<Option<ScalarValue>, ExprError> {
        let val = self
            .session
            .resolve_in_role(attr, self.active_role)
            .map_err(|e| self.session.record_err(e))?;
        Ok(val.as_scalar_optional())
    }

    fn get_rational_attr(&self, attr: &str) -> Result<Rational, ExprError> {
        let val = self
            .session
            .resolve_in_role(attr, self.active_role)
            .map_err(|e| self.session.record_err(e))?;
        val.as_rational().map_err(|e| self.session.record_err(e))
    }

    fn attr_eq_non_scalar(&self, attr: &str, value: &ScalarValue) -> Result<bool, ExprError> {
        let val = self
            .session
            .resolve_in_role(attr, self.active_role)
            .map_err(|e| self.session.record_err(e))?;
        Ok(val.eq_scalar(value))
    }

    fn attr_contains(&self, attr: &str, value: &ScalarValue) -> Result<bool, ExprError> {
        let val = self
            .session
            .resolve_in_role(attr, self.active_role)
            .map_err(|e| self.session.record_err(e))?;
        val.contains_scalar(value)
            .map_err(|e| self.session.record_err(e))
    }

    fn eval_bool_callback(&self, name: &str) -> Result<bool, ExprError> {
        let val = self
            .session
            .resolve_in_role(name, self.active_role)
            .map_err(|e| self.session.record_err(e))?;
        val.as_bool().map_err(|e| self.session.record_err(e))
    }

    fn eval_formula_callback(&self, name: &str) -> Result<Rational, ExprError> {
        let val = self
            .session
            .resolve_in_role(name, self.active_role)
            .map_err(|e| self.session.record_err(e))?;
        val.as_rational().map_err(|e| self.session.record_err(e))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ast::CmpOp;

    #[derive(Default)]
    struct MockSnapshot {
        clock: i64,
        chars: HashMap<String, HashMap<Vec<String>, SymbolValue>>,
        actions: HashMap<String, HashMap<ActionField, SymbolValue>>,
        global: HashMap<Vec<String>, SymbolValue>,
        index: HashMap<Vec<String>, SymbolValue>,
    }

    impl MockSnapshot {
        fn add_char(&mut self, who: &str) {
            self.chars.entry(who.to_string()).or_default();
        }

        fn set_char(&mut self, who: &str, path: &[&str], val: SymbolValue) {
            self.chars
                .entry(who.to_string())
                .or_default()
                .insert(path.iter().map(|s| (*s).to_string()).collect(), val);
        }

        fn set_action(&mut self, who: &str, field: ActionField, val: SymbolValue) {
            self.actions
                .entry(who.to_string())
                .or_default()
                .insert(field, val);
        }

        fn set_global(&mut self, path: &[&str], val: SymbolValue) {
            self.global
                .insert(path.iter().map(|s| (*s).to_string()).collect(), val);
        }

        fn set_index(&mut self, path: &[&str], val: SymbolValue) {
            self.index
                .insert(path.iter().map(|s| (*s).to_string()).collect(), val);
        }
    }

    impl StateSnapshot for MockSnapshot {
        fn clock(&self) -> Result<i64, SymbolError> {
            Ok(self.clock)
        }

        fn has_character(&self, who: &str) -> Result<bool, SymbolError> {
            Ok(self.chars.contains_key(who))
        }

        fn get_char_data(
            &self,
            who: &str,
            path: &[String],
        ) -> Result<Option<SymbolValue>, SymbolError> {
            Ok(self.chars.get(who).and_then(|m| m.get(path)).cloned())
        }

        fn get_char_action_field(
            &self,
            who: &str,
            field: ActionField,
        ) -> Result<SymbolValue, SymbolError> {
            self.actions
                .get(who)
                .and_then(|m| m.get(&field))
                .cloned()
                .ok_or_else(|| SymbolError::MissingRole(who.to_string()))
        }

        fn get_global_data(&self, path: &[String]) -> Result<Option<SymbolValue>, SymbolError> {
            Ok(self.global.get(path).cloned())
        }

        fn get_index_data(&self, path: &[String]) -> Result<Option<SymbolValue>, SymbolError> {
            Ok(self.index.get(path).cloned())
        }
    }

    #[derive(Default)]
    struct MockCallbacks {
        bools: HashMap<(String, Option<String>), bool>,
        formulas: HashMap<(String, Option<String>), Rational>,
        values: HashMap<(String, Option<String>), SymbolValue>,
        roles: HashMap<String, Option<String>>,
    }

    impl CallbackHost for MockCallbacks {
        fn eval_bool(&self, callback_name: &str, who: Option<&str>) -> Result<bool, SymbolError> {
            self.bools
                .get(&(callback_name.to_string(), who.map(|s| s.to_string())))
                .copied()
                .ok_or_else(|| {
                    SymbolError::TypeError(format!("missing bool callback {callback_name:?}"))
                })
        }

        fn eval_formula(
            &self,
            callback_name: &str,
            who: Option<&str>,
        ) -> Result<Rational, SymbolError> {
            self.formulas
                .get(&(callback_name.to_string(), who.map(|s| s.to_string())))
                .cloned()
                .ok_or_else(|| {
                    SymbolError::TypeError(format!("missing formula callback {callback_name:?}"))
                })
        }

        fn eval_value(
            &self,
            callback_name: &str,
            who: Option<&str>,
        ) -> Result<SymbolValue, SymbolError> {
            self.values
                .get(&(callback_name.to_string(), who.map(|s| s.to_string())))
                .cloned()
                .ok_or_else(|| {
                    SymbolError::TypeError(format!("missing value callback {callback_name:?}"))
                })
        }

        fn resolve_role(&self, callback_name: &str) -> Result<Option<String>, SymbolError> {
            self.roles.get(callback_name).cloned().ok_or_else(|| {
                SymbolError::TypeError(format!("missing role callback {callback_name:?}"))
            })
        }
    }

    fn char_rational(name: &str, path: &str, absent: i64) -> SymbolDef {
        SymbolDef {
            name: name.to_string(),
            kind: SymbolKind::Rational,
            scope: SymbolScope::Character,
            absent_value: SymbolValue::from_i64(absent),
            source: SymbolSource::CharData {
                path: vec![path.to_string()],
                default: None,
            },
            owner_plugin: Some("test".to_string()),
        }
    }

    #[test]
    fn disabled_manifest_folding_and_dead_branch_validation() {
        let mut b = SymbolRegistryBuilder::new();
        b.add_manifest_decl(
            "magic_enabled".to_string(),
            ManifestSymbolDecl {
                plugin_id: "magic".to_string(),
                enabled: false,
                absent_value: SymbolValue::Bool(false),
                scope: Some(SymbolScope::Global),
            },
        )
        .unwrap();
        b.add_manifest_decl(
            "always_on".to_string(),
            ManifestSymbolDecl {
                plugin_id: "always".to_string(),
                enabled: false,
                absent_value: SymbolValue::Bool(true),
                scope: None,
            },
        )
        .unwrap();
        b.add_manifest_decl(
            "mana".to_string(),
            ManifestSymbolDecl {
                plugin_id: "magic".to_string(),
                enabled: false,
                absent_value: SymbolValue::from_i64(0),
                scope: Some(SymbolScope::Character),
            },
        )
        .unwrap();
        b.add_manifest_decl(
            "tags".to_string(),
            ManifestSymbolDecl {
                plugin_id: "tags".to_string(),
                enabled: false,
                absent_value: SymbolValue::Seq(vec![ScalarValue::Str("basic".to_string())]),
                scope: Some(SymbolScope::Character),
            },
        )
        .unwrap();
        b.register_symbol(char_rational("hp", "hp", 100)).unwrap();

        let engine = b.compile().unwrap();

        // AND false -> false, skipping dead-branch div by zero
        let and_dead_div = BoolExpr::And(vec![
            BoolExpr::Callback("magic_enabled".to_string()),
            BoolExpr::Cmp {
                op: CmpOp::Gt,
                lhs: Box::new(FormulaExpr::Div(
                    Box::new(FormulaExpr::Const(Rational::from_i64(1))),
                    Box::new(FormulaExpr::Const(Rational::from_i64(0))),
                )),
                rhs: Box::new(FormulaExpr::Const(Rational::from_i64(0))),
            },
        ]);
        assert_eq!(
            engine.fold_bool(&and_dead_div, None).unwrap(),
            BoolExpr::Const(false)
        );

        // AND false -> STILL rejects typo in dead branch
        let and_dead_typo = BoolExpr::And(vec![
            BoolExpr::Callback("magic_enabled".to_string()),
            BoolExpr::Cmp {
                op: CmpOp::Gt,
                lhs: Box::new(FormulaExpr::Div(
                    Box::new(FormulaExpr::Attr("hppp".to_string())),
                    Box::new(FormulaExpr::Const(Rational::from_i64(0))),
                )),
                rhs: Box::new(FormulaExpr::Const(Rational::from_i64(0))),
            },
        ]);
        assert_eq!(
            engine.fold_bool(&and_dead_typo, None),
            Err(SymbolError::UnknownSymbol("hppp".to_string()))
        );

        // OR true -> true, skipping dead-branch div by zero
        let or_dead_div = BoolExpr::Or(vec![
            BoolExpr::Callback("always_on".to_string()),
            BoolExpr::Cmp {
                op: CmpOp::Gt,
                lhs: Box::new(FormulaExpr::Div(
                    Box::new(FormulaExpr::Const(Rational::from_i64(1))),
                    Box::new(FormulaExpr::Const(Rational::from_i64(0))),
                )),
                rhs: Box::new(FormulaExpr::Const(Rational::from_i64(0))),
            },
        ]);
        assert_eq!(
            engine.fold_bool(&or_dead_div, None).unwrap(),
            BoolExpr::Const(true)
        );

        // OR false -> simplified to remaining operand
        let or_simplify = BoolExpr::Or(vec![
            BoolExpr::Callback("magic_enabled".to_string()),
            BoolExpr::Cmp {
                op: CmpOp::Gt,
                lhs: Box::new(FormulaExpr::Attr("actor:hp".to_string())),
                rhs: Box::new(FormulaExpr::Const(Rational::from_i64(10))),
            },
        ]);
        assert_eq!(
            engine.fold_bool(&or_simplify, None).unwrap(),
            BoolExpr::Cmp {
                op: CmpOp::Gt,
                lhs: Box::new(FormulaExpr::Attr("hp".to_string())),
                rhs: Box::new(FormulaExpr::Const(Rational::from_i64(10))),
            }
        );

        // AND true -> simplified; NOT const -> const
        let and_true = BoolExpr::And(vec![
            BoolExpr::Not(Box::new(BoolExpr::Callback("magic_enabled".to_string()))),
            BoolExpr::AttrEq {
                attr: "hp".to_string(),
                value: ScalarValue::from_i64(50),
            },
        ]);
        assert_eq!(
            engine.fold_bool(&and_true, None).unwrap(),
            BoolExpr::AttrEq {
                attr: "hp".to_string(),
                value: ScalarValue::from_i64(50),
            }
        );

        // Constant Cmp / AttrEq / AttrIn / AttrContains / IfElse
        let const_cmp = BoolExpr::Cmp {
            op: CmpOp::Eq,
            lhs: Box::new(FormulaExpr::Attr("mana".to_string())),
            rhs: Box::new(FormulaExpr::Const(Rational::from_i64(0))),
        };
        assert_eq!(
            engine.fold_bool(&const_cmp, None).unwrap(),
            BoolExpr::Const(true)
        );

        let const_contains = BoolExpr::AttrContains {
            attr: "tags".to_string(),
            value: ScalarValue::Str("basic".to_string()),
        };
        assert_eq!(
            engine.fold_bool(&const_contains, None).unwrap(),
            BoolExpr::Const(true)
        );

        let ifelse_dead_div = FormulaExpr::IfElse {
            cond: Box::new(BoolExpr::Callback("magic_enabled".to_string())),
            then_expr: Box::new(FormulaExpr::Div(
                Box::new(FormulaExpr::Const(Rational::from_i64(1))),
                Box::new(FormulaExpr::Const(Rational::from_i64(0))),
            )),
            else_expr: Box::new(FormulaExpr::Attr("hp".to_string())),
        };
        assert_eq!(
            engine.fold_formula(&ifelse_dead_div, None).unwrap(),
            FormulaExpr::Attr("hp".to_string())
        );

        let ifelse_dead_typo = FormulaExpr::IfElse {
            cond: Box::new(BoolExpr::Callback("magic_enabled".to_string())),
            then_expr: Box::new(FormulaExpr::Attr("nope".to_string())),
            else_expr: Box::new(FormulaExpr::Attr("hp".to_string())),
        };
        assert_eq!(
            engine.fold_formula(&ifelse_dead_typo, None),
            Err(SymbolError::UnknownSymbol("nope".to_string()))
        );
    }

    #[test]
    fn typo_unbound_and_consumer_fallback_precedence() {
        let mut b = SymbolRegistryBuilder::new();
        b.add_manifest_decl(
            "enabled_unbound".to_string(),
            ManifestSymbolDecl {
                plugin_id: "p1".to_string(),
                enabled: true,
                absent_value: SymbolValue::from_i64(0),
                scope: None,
            },
        )
        .unwrap();
        b.add_manifest_decl(
            "disabled_sym".to_string(),
            ManifestSymbolDecl {
                plugin_id: "p2".to_string(),
                enabled: false,
                absent_value: SymbolValue::from_i64(7),
                scope: None,
            },
        )
        .unwrap();
        b.register_symbol(char_rational("active_sym", "a", 1))
            .unwrap();
        let engine = b.compile().unwrap();

        // Unknown symbol fails loudly
        assert_eq!(
            engine.fold_formula(&FormulaExpr::Attr("typo".to_string()), None),
            Err(SymbolError::UnknownSymbol("typo".to_string()))
        );

        // Enabled manifest symbol without active resolver fails with UnboundSymbol even if fallback given
        let mut fb = HashMap::new();
        fb.insert("enabled_unbound".to_string(), SymbolValue::from_i64(99));
        fb.insert("disabled_sym".to_string(), SymbolValue::from_i64(99));
        fb.insert("active_sym".to_string(), SymbolValue::from_i64(99));
        fb.insert("uninstalled_sym".to_string(), SymbolValue::from_i64(42));

        assert_eq!(
            engine.fold_formula(&FormulaExpr::Attr("enabled_unbound".to_string()), Some(&fb)),
            Err(SymbolError::UnboundSymbol("enabled_unbound".to_string()))
        );
        // Disabled manifest wins over fallback
        assert_eq!(
            engine
                .fold_formula(&FormulaExpr::Attr("disabled_sym".to_string()), Some(&fb))
                .unwrap(),
            FormulaExpr::Const(Rational::from_i64(7))
        );
        // Active symbol wins over fallback
        assert_eq!(
            engine
                .fold_formula(&FormulaExpr::Attr("active_sym".to_string()), Some(&fb))
                .unwrap(),
            FormulaExpr::Attr("active_sym".to_string())
        );
        // Uninstalled symbol uses consumer fallback
        assert_eq!(
            engine
                .fold_formula(&FormulaExpr::Attr("uninstalled_sym".to_string()), Some(&fb))
                .unwrap(),
            FormulaExpr::Const(Rational::from_i64(42))
        );
    }

    #[test]
    fn open_unions_and_priority_ordering() {
        let mut b = SymbolRegistryBuilder::new();
        b.add_manifest_decl(
            "disabled_flag".to_string(),
            ManifestSymbolDecl {
                plugin_id: "off".to_string(),
                enabled: false,
                absent_value: SymbolValue::Bool(false),
                scope: None,
            },
        )
        .unwrap();
        b.register_symbol(char_rational("hp", "hp", 100)).unwrap();
        b.register_symbol(char_rational("stamina", "stamina", 100))
            .unwrap();

        b.declare_union("empty_union".to_string()).unwrap();
        b.declare_union("blocked".to_string()).unwrap();
        b.contribute_union(
            "blocked".to_string(),
            BoolExpr::Cmp {
                op: CmpOp::Le,
                lhs: Box::new(FormulaExpr::Attr("hp".to_string())),
                rhs: Box::new(FormulaExpr::Const(Rational::from_i64(0))),
            },
            10,
            Some("low".to_string()),
        )
        .unwrap();
        b.contribute_union(
            "blocked".to_string(),
            BoolExpr::Callback("disabled_flag".to_string()),
            50,
            Some("off".to_string()),
        )
        .unwrap();
        b.contribute_union(
            "blocked".to_string(),
            BoolExpr::Cmp {
                op: CmpOp::Le,
                lhs: Box::new(FormulaExpr::Attr("stamina".to_string())),
                rhs: Box::new(FormulaExpr::Const(Rational::from_i64(0))),
            },
            100,
            Some("high".to_string()),
        )
        .unwrap();

        let engine = b.compile().unwrap();
        assert_eq!(
            engine.compile_union("empty_union", None).unwrap(),
            BoolExpr::Const(false)
        );
        // Higher priority (100) comes first, disabled clause pruned!
        assert_eq!(
            engine.compile_union("blocked", None).unwrap(),
            BoolExpr::Or(vec![
                BoolExpr::Cmp {
                    op: CmpOp::Le,
                    lhs: Box::new(FormulaExpr::Attr("stamina".to_string())),
                    rhs: Box::new(FormulaExpr::Const(Rational::from_i64(0))),
                },
                BoolExpr::Cmp {
                    op: CmpOp::Le,
                    lhs: Box::new(FormulaExpr::Attr("hp".to_string())),
                    rhs: Box::new(FormulaExpr::Const(Rational::from_i64(0))),
                },
            ])
        );
    }

    #[test]
    fn formula_adjuster_slots_and_conflict_rejection() {
        let mut b = SymbolRegistryBuilder::new();
        b.register_symbol(char_rational("bonus", "bonus", 0))
            .unwrap();
        b.declare_adjuster("empty_mul".to_string(), AdjusterMode::Multiplicative)
            .unwrap();
        b.declare_adjuster("empty_add".to_string(), AdjusterMode::Additive)
            .unwrap();
        b.declare_adjuster("speed".to_string(), AdjusterMode::Multiplicative)
            .unwrap();
        b.contribute_adjuster(
            "speed".to_string(),
            FormulaExpr::Const(Rational::from_ratio(BigInt::from(3), BigInt::from(2)).unwrap()),
            Some(AdjusterMode::Multiplicative),
            10,
            None,
        )
        .unwrap();
        b.contribute_adjuster(
            "speed".to_string(),
            FormulaExpr::Attr("bonus".to_string()),
            None,
            20,
            None,
        )
        .unwrap();

        // Conflicting mode rejected
        let err = b
            .contribute_adjuster(
                "speed".to_string(),
                FormulaExpr::Const(Rational::from_i64(5)),
                Some(AdjusterMode::Additive),
                0,
                None,
            )
            .unwrap_err();
        assert_eq!(err.code(), Some("slot_conflict"));

        let engine = b.compile().unwrap();
        assert_eq!(
            engine.compile_adjuster("empty_mul", None, None).unwrap(),
            FormulaExpr::Const(Rational::one())
        );
        assert_eq!(
            engine.compile_adjuster("empty_add", None, None).unwrap(),
            FormulaExpr::Const(Rational::zero())
        );
        assert_eq!(
            engine
                .compile_adjuster("speed", Some(AdjusterMode::Additive), None)
                .unwrap_err()
                .code(),
            Some("slot_conflict")
        );
        assert_eq!(
            engine.compile_adjuster("speed", None, None).unwrap(),
            FormulaExpr::Mul(vec![
                FormulaExpr::Attr("bonus".to_string()),
                FormulaExpr::Const(Rational::from_ratio(BigInt::from(3), BigInt::from(2)).unwrap()),
            ])
        );
    }

    #[test]
    fn role_slots_cycles_missing_and_global_scope() {
        // Cycle detection in roles
        let mut cyc = SymbolRegistryBuilder::new();
        cyc.register_role(RoleSlotSpec {
            name: "r1".to_string(),
            source: RoleSource::CharField {
                from_role: "r2".to_string(),
                path: vec!["partner".to_string()],
            },
            allow_missing: true,
        })
        .unwrap();
        cyc.register_role(RoleSlotSpec {
            name: "r2".to_string(),
            source: RoleSource::CharField {
                from_role: "r1".to_string(),
                path: vec!["partner".to_string()],
            },
            allow_missing: true,
        })
        .unwrap();
        assert_eq!(cyc.compile().unwrap_err().code(), Some("cyclic_symbol"));

        // Valid roles: actor (default), target (explicit allow_missing=true), protagonist (GlobalField), mentor (CharField from actor)
        let mut b = SymbolRegistryBuilder::new();
        b.register_role(RoleSlotSpec {
            name: "target".to_string(),
            source: RoleSource::Explicit,
            allow_missing: true,
        })
        .unwrap();
        b.register_role(RoleSlotSpec {
            name: "strict_target".to_string(),
            source: RoleSource::Explicit,
            allow_missing: false,
        })
        .unwrap();
        b.register_role(RoleSlotSpec {
            name: "protagonist".to_string(),
            source: RoleSource::GlobalField {
                path: vec!["protagonist_id".to_string()],
            },
            allow_missing: false,
        })
        .unwrap();
        b.register_role(RoleSlotSpec {
            name: "mentor".to_string(),
            source: RoleSource::CharField {
                from_role: "actor".to_string(),
                path: vec!["mentor_id".to_string()],
            },
            allow_missing: true,
        })
        .unwrap();
        b.register_symbol(char_rational("hp", "hp", 5)).unwrap();
        b.register_symbol(SymbolDef {
            name: "world_temp".to_string(),
            kind: SymbolKind::Rational,
            scope: SymbolScope::Global,
            absent_value: SymbolValue::from_i64(20),
            source: SymbolSource::GlobalData {
                path: vec!["temp".to_string()],
                default: None,
            },
            owner_plugin: None,
        })
        .unwrap();

        let engine = b.compile().unwrap();

        // Global symbol rejects role prefix
        assert_eq!(
            engine
                .fold_formula(&FormulaExpr::Attr("actor:world_temp".to_string()), None)
                .unwrap_err()
                .code(),
            Some("symbol_scope")
        );

        let mut snap = MockSnapshot::default();
        snap.add_char("alice");
        snap.add_char("bob");
        snap.set_char("alice", &["hp"], SymbolValue::from_i64(80));
        snap.set_char(
            "alice",
            &["mentor_id"],
            SymbolValue::Str("bob".to_string()),
        );
        snap.set_char("bob", &["hp"], SymbolValue::from_i64(120));
        snap.set_global(&["protagonist_id"], SymbolValue::Str("alice".to_string()));
        snap.set_global(&["temp"], SymbolValue::from_i64(25));

        let cbs = MockCallbacks::default();
        let mut explicit = HashMap::new();
        explicit.insert("actor".to_string(), Some("alice".to_string()));

        let sess = EvalSession::new(&engine, &snap, &cbs, &explicit).unwrap();
        assert_eq!(sess.resolve_number("hp").unwrap(), Rational::from_i64(80));
        assert_eq!(
            sess.resolve_number("mentor:hp").unwrap(),
            Rational::from_i64(120)
        );
        assert_eq!(
            sess.resolve_number("protagonist:hp").unwrap(),
            Rational::from_i64(80)
        );
        // allow_missing=true -> returns absent_value (5)
        assert_eq!(
            sess.resolve_number("target:hp").unwrap(),
            Rational::from_i64(5)
        );
        // allow_missing=false -> MissingRole
        assert_eq!(
            sess.resolve_number("strict_target:hp")
                .unwrap_err()
                .code(),
            Some("missing_role")
        );
    }

    #[test]
    fn sub_expr_folding_role_rebinding_and_cycles() {
        // Sub-expr cycle detection
        let mut cyc = SymbolRegistryBuilder::new();
        cyc.register_symbol(SymbolDef {
            name: "a".to_string(),
            kind: SymbolKind::Bool,
            scope: SymbolScope::Character,
            absent_value: SymbolValue::Bool(false),
            source: SymbolSource::BoolSubExpr(BoolExpr::Callback("b".to_string())),
            owner_plugin: None,
        })
        .unwrap();
        cyc.register_symbol(SymbolDef {
            name: "b".to_string(),
            kind: SymbolKind::Bool,
            scope: SymbolScope::Character,
            absent_value: SymbolValue::Bool(false),
            source: SymbolSource::BoolSubExpr(BoolExpr::Callback("a".to_string())),
            owner_plugin: None,
        })
        .unwrap();
        assert_eq!(cyc.compile().unwrap_err().code(), Some("cyclic_symbol"));

        // Sub-expr folding to const + role rebinding
        let mut b = SymbolRegistryBuilder::new();
        b.register_role(RoleSlotSpec {
            name: "target".to_string(),
            source: RoleSource::Explicit,
            allow_missing: false,
        })
        .unwrap();
        b.add_manifest_decl(
            "magic_on".to_string(),
            ManifestSymbolDecl {
                plugin_id: "magic".to_string(),
                enabled: false,
                absent_value: SymbolValue::Bool(false),
                scope: Some(SymbolScope::Global),
            },
        )
        .unwrap();
        b.register_symbol(char_rational("energy", "energy", 0))
            .unwrap();
        b.register_symbol(SymbolDef {
            name: "is_tired".to_string(),
            kind: SymbolKind::Bool,
            scope: SymbolScope::Character,
            absent_value: SymbolValue::Bool(false),
            source: SymbolSource::BoolSubExpr(BoolExpr::Cmp {
                op: CmpOp::Lt,
                lhs: Box::new(FormulaExpr::Attr("energy".to_string())),
                rhs: Box::new(FormulaExpr::Const(Rational::from_i64(20))),
            }),
            owner_plugin: None,
        })
        .unwrap();
        b.register_symbol(SymbolDef {
            name: "can_cast".to_string(),
            kind: SymbolKind::Bool,
            scope: SymbolScope::Character,
            absent_value: SymbolValue::Bool(false),
            source: SymbolSource::BoolSubExpr(BoolExpr::And(vec![
                BoolExpr::Callback("magic_on".to_string()),
                BoolExpr::Not(Box::new(BoolExpr::Callback("is_tired".to_string()))),
            ])),
            owner_plugin: None,
        })
        .unwrap();

        let engine = b.compile().unwrap();
        // can_cast folded to Const(false), so outer expr folds through it!
        assert_eq!(
            engine
                .fold_bool(&BoolExpr::Callback("target:can_cast".to_string()), None)
                .unwrap(),
            BoolExpr::Const(false)
        );

        let mut snap = MockSnapshot::default();
        snap.set_char("alice", &["energy"], SymbolValue::from_i64(50));
        snap.set_char("bob", &["energy"], SymbolValue::from_i64(10));
        let cbs = MockCallbacks::default();
        let mut explicit = HashMap::new();
        explicit.insert("actor".to_string(), Some("alice".to_string()));
        explicit.insert("target".to_string(), Some("bob".to_string()));

        let sess = EvalSession::new(&engine, &snap, &cbs, &explicit).unwrap();
        assert!(!sess.resolve_bool("is_tired").unwrap());
        assert!(sess.resolve_bool("target:is_tired").unwrap());
    }

    #[test]
    fn single_query_memoization_and_callback_counts() {
        let mut b = SymbolRegistryBuilder::new();
        b.register_symbol(SymbolDef {
            name: "expensive".to_string(),
            kind: SymbolKind::Rational,
            scope: SymbolScope::Character,
            absent_value: SymbolValue::from_i64(0),
            source: SymbolSource::FormulaCallback {
                callback_name: "calc_exp".to_string(),
            },
            owner_plugin: None,
        })
        .unwrap();
        b.register_symbol(SymbolDef {
            name: "clock_now".to_string(),
            kind: SymbolKind::Rational,
            scope: SymbolScope::Global,
            absent_value: SymbolValue::from_i64(0),
            source: SymbolSource::Clock,
            owner_plugin: None,
        })
        .unwrap();
        b.register_symbol(SymbolDef {
            name: "act_id".to_string(),
            kind: SymbolKind::Scalar,
            scope: SymbolScope::Character,
            absent_value: SymbolValue::Null,
            source: SymbolSource::CharAction(ActionField::ActionId),
            owner_plugin: None,
        })
        .unwrap();
        b.register_symbol(SymbolDef {
            name: "idx_val".to_string(),
            kind: SymbolKind::Rational,
            scope: SymbolScope::Global,
            absent_value: SymbolValue::from_i64(0),
            source: SymbolSource::IndexData {
                path: vec!["k".to_string()],
                default: Some(SymbolValue::from_i64(3)),
            },
            owner_plugin: None,
        })
        .unwrap();

        let engine = b.compile().unwrap();
        let mut snap = MockSnapshot {
            clock: 120,
            ..Default::default()
        };
        snap.add_char("alice");
        snap.set_action(
            "alice",
            ActionField::ActionId,
            SymbolValue::Str("work".to_string()),
        );
        snap.set_index(&["k"], SymbolValue::from_i64(9));

        let mut cbs = MockCallbacks::default();
        cbs.formulas.insert(
            ("calc_exp".to_string(), Some("alice".to_string())),
            Rational::from_i64(42),
        );
        let mut explicit = HashMap::new();
        explicit.insert("actor".to_string(), Some("alice".to_string()));

        let sess = EvalSession::new(&engine, &snap, &cbs, &explicit).unwrap();
        let expr = FormulaExpr::Add(vec![
            FormulaExpr::Callback("expensive".to_string()),
            FormulaExpr::Attr("clock_now".to_string()),
            FormulaExpr::Attr("idx_val".to_string()),
        ]);
        assert_eq!(sess.eval_formula(&expr).unwrap(), Rational::from_i64(171));
        assert_eq!(sess.eval_formula(&expr).unwrap(), Rational::from_i64(171));
        assert_eq!(
            sess.resolve_number("expensive").unwrap(),
            Rational::from_i64(42)
        );
        assert_eq!(
            sess.resolve("act_id").unwrap(),
            SymbolValue::Str("work".to_string())
        );

        let stats = sess.stats();
        assert_eq!(stats.callback_calls, 1);
        assert!(stats.cache_hits >= 4);
        assert_eq!(sess.callback_counts().get("calc_exp"), Some(&1));
    }

    #[test]
    fn name_validation_and_canonical_keys() {
        assert!(validate_symbol_name("hp").is_ok());
        assert!(validate_symbol_name("combat.hp_max").is_ok());
        assert!(validate_symbol_name("").is_err());
        assert!(validate_symbol_name(".hp").is_err());
        assert!(validate_symbol_name("hp.").is_err());
        assert!(validate_symbol_name("a..b").is_err());
        assert!(validate_symbol_name("a:b").is_err());
        assert!(validate_symbol_name("a b").is_err());

        assert!(validate_role_name("actor").is_ok());
        assert!(validate_role_name("target_2").is_ok());
        assert!(validate_role_name("").is_err());
        assert!(validate_role_name("Target").is_err());
        assert!(validate_role_name("2target").is_err());

        assert_eq!(parse_symbol_ref("hp").unwrap(), (None, "hp"));
        assert_eq!(
            parse_symbol_ref("target:combat.hp").unwrap(),
            (Some("target"), "combat.hp")
        );
        assert!(parse_symbol_ref(":hp").is_err());
        assert!(parse_symbol_ref("target:").is_err());
        assert!(parse_symbol_ref("a:b:c").is_err());

        assert_eq!(canonical_key(SymbolScope::Global, None, "clock"), "clock");
        assert_eq!(
            canonical_key(SymbolScope::Character, Some("actor"), "hp"),
            "hp"
        );
        assert_eq!(
            canonical_key(SymbolScope::Character, Some("target"), "hp"),
            "target:hp"
        );
    }

    #[test]
    fn algebraic_formula_folding_and_kind_checks() {
        let mut b = SymbolRegistryBuilder::new();
        b.register_symbol(char_rational("x", "x", 0)).unwrap();
        b.register_symbol(SymbolDef {
            name: "flag".to_string(),
            kind: SymbolKind::Bool,
            scope: SymbolScope::Character,
            absent_value: SymbolValue::Bool(false),
            source: SymbolSource::CharData {
                path: vec!["flag".to_string()],
                default: None,
            },
            owner_plugin: None,
        })
        .unwrap();
        b.register_symbol(SymbolDef {
            name: "bag".to_string(),
            kind: SymbolKind::Container,
            scope: SymbolScope::Character,
            absent_value: SymbolValue::Seq(vec![]),
            source: SymbolSource::CharData {
                path: vec!["bag".to_string()],
                default: None,
            },
            owner_plugin: None,
        })
        .unwrap();
        b.register_symbol(SymbolDef {
            name: "cb_num".to_string(),
            kind: SymbolKind::Rational,
            scope: SymbolScope::Character,
            absent_value: SymbolValue::from_i64(0),
            source: SymbolSource::FormulaCallback {
                callback_name: "cb_num".to_string(),
            },
            owner_plugin: None,
        })
        .unwrap();
        let engine = b.compile().unwrap();

        // Kind mismatches fail with TypeError
        assert!(matches!(
            engine.fold_formula(&FormulaExpr::Attr("flag".to_string()), None),
            Err(SymbolError::TypeError(_))
        ));
        assert!(matches!(
            engine.fold_formula(&FormulaExpr::Attr("bag".to_string()), None),
            Err(SymbolError::TypeError(_))
        ));
        assert!(matches!(
            engine.fold_bool(&BoolExpr::Callback("x".to_string()), None),
            Err(SymbolError::TypeError(_))
        ));
        assert!(matches!(
            engine.fold_bool(
                &BoolExpr::AttrContains {
                    attr: "x".to_string(),
                    value: ScalarValue::from_i64(1),
                },
                None
            ),
            Err(SymbolError::TypeError(_))
        ));

        // Mul(0, total) -> 0, Mul(0, non-total) keeps Mul
        let mul_total = FormulaExpr::Mul(vec![
            FormulaExpr::Const(Rational::zero()),
            FormulaExpr::Attr("x".to_string()),
        ]);
        assert_eq!(
            engine.fold_formula(&mul_total, None).unwrap(),
            FormulaExpr::Const(Rational::zero())
        );
        let mul_nontotal = FormulaExpr::Mul(vec![
            FormulaExpr::Const(Rational::zero()),
            FormulaExpr::Callback("cb_num".to_string()),
        ]);
        assert!(matches!(
            engine.fold_formula(&mul_nontotal, None).unwrap(),
            FormulaExpr::Mul(_)
        ));

        // Sub(0, Neg(x)) -> x; Div(x, 1) -> x; Div(x, 0) -> DivisionByZero
        let sub_neg = FormulaExpr::Sub(
            Box::new(FormulaExpr::Const(Rational::zero())),
            Box::new(FormulaExpr::Neg(Box::new(FormulaExpr::Attr(
                "x".to_string(),
            )))),
        );
        assert_eq!(
            engine.fold_formula(&sub_neg, None).unwrap(),
            FormulaExpr::Attr("x".to_string())
        );
        let div_one = FormulaExpr::Div(
            Box::new(FormulaExpr::Attr("x".to_string())),
            Box::new(FormulaExpr::Const(Rational::one())),
        );
        assert_eq!(
            engine.fold_formula(&div_one, None).unwrap(),
            FormulaExpr::Attr("x".to_string())
        );
        let div_zero = FormulaExpr::Div(
            Box::new(FormulaExpr::Attr("x".to_string())),
            Box::new(FormulaExpr::Const(Rational::zero())),
        );
        assert_eq!(
            engine.fold_formula(&div_zero, None),
            Err(SymbolError::DivisionByZero)
        );

        // AttrIn empty -> false, single -> AttrEq
        assert_eq!(
            engine
                .fold_bool(
                    &BoolExpr::AttrIn {
                        attr: "x".to_string(),
                        values: vec![],
                    },
                    None
                )
                .unwrap(),
            BoolExpr::Const(false)
        );
        assert_eq!(
            engine
                .fold_bool(
                    &BoolExpr::AttrIn {
                        attr: "actor:x".to_string(),
                        values: vec![ScalarValue::from_i64(5)],
                    },
                    None
                )
                .unwrap(),
            BoolExpr::AttrEq {
                attr: "x".to_string(),
                value: ScalarValue::from_i64(5),
            }
        );

        // Clamp invalid bounds -> InvalidBounds
        let bad_clamp = FormulaExpr::Clamp {
            value: Box::new(FormulaExpr::Attr("x".to_string())),
            lo: Box::new(FormulaExpr::Const(Rational::from_i64(10))),
            hi: Box::new(FormulaExpr::Const(Rational::from_i64(5))),
        };
        assert_eq!(
            engine.fold_formula(&bad_clamp, None),
            Err(SymbolError::Expr(ExprError::InvalidBounds))
        );
    }

    #[test]
    fn rebind_preserves_explicit_role_and_global_symbols() {
        let mut b = SymbolRegistryBuilder::new();
        b.register_role(RoleSlotSpec {
            name: "target".to_string(),
            source: RoleSource::Explicit,
            allow_missing: true,
        })
        .unwrap();
        b.register_role(RoleSlotSpec {
            name: "protagonist".to_string(),
            source: RoleSource::Explicit,
            allow_missing: false,
        })
        .unwrap();
        b.register_symbol(char_rational("hp", "hp", 0)).unwrap();
        b.register_symbol(SymbolDef {
            name: "world_lvl".to_string(),
            kind: SymbolKind::Rational,
            scope: SymbolScope::Global,
            absent_value: SymbolValue::from_i64(1),
            source: SymbolSource::GlobalData {
                path: vec!["lvl".to_string()],
                default: None,
            },
            owner_plugin: None,
        })
        .unwrap();
        b.register_symbol(SymbolDef {
            name: "stronger_than_actor".to_string(),
            kind: SymbolKind::Bool,
            scope: SymbolScope::Character,
            absent_value: SymbolValue::Bool(false),
            source: SymbolSource::BoolSubExpr(BoolExpr::Cmp {
                op: CmpOp::Gt,
                lhs: Box::new(FormulaExpr::Attr("hp".to_string())),
                rhs: Box::new(FormulaExpr::Attr("actor:hp".to_string())),
            }),
            owner_plugin: None,
        })
        .unwrap();
        let engine = b.compile().unwrap();

        // Explicit actor:hp inside character sub-expr stays pinned to actor under target:
        let mut snap = MockSnapshot::default();
        snap.add_char("alice");
        snap.set_char("alice", &["hp"], SymbolValue::from_i64(40));
        snap.add_char("bob");
        snap.set_char("bob", &["hp"], SymbolValue::from_i64(90));
        let cbs = MockCallbacks::default();
        let mut explicit = HashMap::new();
        explicit.insert("actor".to_string(), Some("alice".to_string()));
        explicit.insert("target".to_string(), Some("bob".to_string()));
        let sess = EvalSession::new(&engine, &snap, &cbs, &explicit).unwrap();
        assert!(sess.resolve_bool("target:stronger_than_actor").unwrap());
        assert!(!sess.resolve_bool("stronger_than_actor").unwrap());

        // Non-existent character ID in snapshot respects allow_missing
        let mut explicit_ghost = HashMap::new();
        explicit_ghost.insert("target".to_string(), Some("ghost".to_string()));
        explicit_ghost.insert("protagonist".to_string(), Some("ghost".to_string()));
        let sess_ghost = EvalSession::new(&engine, &snap, &cbs, &explicit_ghost).unwrap();
        assert_eq!(sess_ghost.resolve_role("target").unwrap(), None);
        assert_eq!(
            sess_ghost.resolve_number("target:hp").unwrap(),
            Rational::from_i64(0)
        );
        assert_eq!(
            sess_ghost.resolve_role("protagonist").unwrap_err().code(),
            Some("missing_role")
        );
    }

    #[test]
    fn totality_preserves_role_callbacks_scalar_formulas_and_left_to_right_short_circuit() {
        let mut b = SymbolRegistryBuilder::new();
        b.register_role(RoleSlotSpec {
            name: "dyn_role".to_string(),
            source: RoleSource::Callback {
                callback_name: "pick_dyn".to_string(),
            },
            allow_missing: false,
        })
        .unwrap();
        b.register_symbol(char_rational("hp", "hp", 0)).unwrap();
        b.register_symbol(SymbolDef {
            name: "mood".to_string(),
            kind: SymbolKind::Scalar,
            scope: SymbolScope::Character,
            absent_value: SymbolValue::Str("calm".to_string()),
            source: SymbolSource::CharData {
                path: vec!["mood".to_string()],
                default: None,
            },
            owner_plugin: None,
        })
        .unwrap();
        b.register_symbol(SymbolDef {
            name: "guard_cb".to_string(),
            kind: SymbolKind::Bool,
            scope: SymbolScope::Character,
            absent_value: SymbolValue::Bool(false),
            source: SymbolSource::BoolCallback {
                callback_name: "guard_cb".to_string(),
            },
            owner_plugin: None,
        })
        .unwrap();
        b.add_manifest_decl(
            "off_flag".to_string(),
            ManifestSymbolDecl {
                plugin_id: "off".to_string(),
                enabled: false,
                absent_value: SymbolValue::Bool(false),
                scope: None,
            },
        )
        .unwrap();
        let engine = b.compile().unwrap();

        let mul_role_cb = FormulaExpr::Mul(vec![
            FormulaExpr::Const(Rational::zero()),
            FormulaExpr::Attr("dyn_role:hp".to_string()),
        ]);
        assert_ne!(
            engine.fold_formula(&mul_role_cb, None).unwrap(),
            FormulaExpr::Const(Rational::zero())
        );

        let mul_scalar = FormulaExpr::Mul(vec![
            FormulaExpr::Const(Rational::zero()),
            FormulaExpr::Attr("mood".to_string()),
        ]);
        assert_ne!(
            engine.fold_formula(&mul_scalar, None).unwrap(),
            FormulaExpr::Const(Rational::zero())
        );

        let and_cb_then_false = BoolExpr::And(vec![
            BoolExpr::Callback("guard_cb".to_string()),
            BoolExpr::Callback("off_flag".to_string()),
        ]);
        assert_eq!(
            engine.fold_bool(&and_cb_then_false, None).unwrap(),
            BoolExpr::And(vec![
                BoolExpr::Callback("guard_cb".to_string()),
                BoolExpr::Const(false),
            ])
        );

        let or_cb_then_true = BoolExpr::Or(vec![
            BoolExpr::Callback("guard_cb".to_string()),
            BoolExpr::Not(Box::new(BoolExpr::Callback("off_flag".to_string()))),
        ]);
        assert_eq!(
            engine.fold_bool(&or_cb_then_true, None).unwrap(),
            BoolExpr::Or(vec![
                BoolExpr::Callback("guard_cb".to_string()),
                BoolExpr::Const(true),
            ])
        );
    }
}

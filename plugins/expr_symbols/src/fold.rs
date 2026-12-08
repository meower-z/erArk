use std::collections::HashMap;

use pure_expr::{BoolExpr, ExprError, FormulaExpr, Rational};

use crate::engine::{ManifestSymbolDecl, SymbolDef};
use crate::{
    DEFAULT_ROLE, RoleSlotSpec, SymbolError, SymbolKind, SymbolScope, SymbolSource, SymbolValue,
    canonical_key, parse_symbol_ref,
};

pub struct FoldEnv<'a> {
    pub roles: &'a HashMap<String, RoleSlotSpec>,
    pub symbols: &'a HashMap<String, SymbolDef>,
    pub folded_consts: &'a HashMap<String, SymbolValue>,
    pub manifest_decls: &'a HashMap<String, ManifestSymbolDecl>,
    pub base_fallbacks: &'a HashMap<String, SymbolValue>,
    pub call_fallbacks: Option<&'a HashMap<String, SymbolValue>>,
}

enum RefResolution {
    Const(SymbolValue),
    Active {
        canonical_key: String,
        kind: SymbolKind,
    },
}

fn resolve_ref(raw: &str, env: &FoldEnv<'_>) -> Result<RefResolution, SymbolError> {
    let (role, name) = parse_symbol_ref(raw)?;

    if let Some(sym) = env.symbols.get(name) {
        match sym.scope {
            SymbolScope::Global => {
                if let Some(r) = role {
                    return Err(SymbolError::SymbolScope(format!(
                        "global symbol {name:?} cannot use role prefix {r:?}"
                    )));
                }
            }
            SymbolScope::Character => {
                if let Some(r) = role {
                    if !env.roles.contains_key(r) {
                        return Err(SymbolError::UnknownRole(r.to_string()));
                    }
                }
            }
        }
        if let SymbolSource::Const(v) = &sym.source {
            return Ok(RefResolution::Const(v.clone()));
        }
        if let Some(v) = env.folded_consts.get(name) {
            return Ok(RefResolution::Const(v.clone()));
        }
        return Ok(RefResolution::Active {
            canonical_key: canonical_key(sym.scope, role, name),
            kind: sym.kind,
        });
    }

    if let Some(decl) = env.manifest_decls.get(name) {
        if !decl.enabled {
            if decl.scope == Some(SymbolScope::Global) {
                if let Some(r) = role {
                    return Err(SymbolError::SymbolScope(format!(
                        "global symbol {name:?} cannot use role prefix {r:?}"
                    )));
                }
            }
            if let Some(r) = role {
                if !env.roles.contains_key(r) {
                    return Err(SymbolError::UnknownRole(r.to_string()));
                }
            }
            return Ok(RefResolution::Const(decl.absent_value.clone()));
        }
        return Err(SymbolError::UnboundSymbol(name.to_string()));
    }

    if let Some(val) = env
        .call_fallbacks
        .and_then(|fb| fb.get(name))
        .or_else(|| env.base_fallbacks.get(name))
    {
        if let Some(r) = role {
            if !env.roles.contains_key(r) {
                return Err(SymbolError::UnknownRole(r.to_string()));
            }
        }
        return Ok(RefResolution::Const(val.clone()));
    }

    Err(SymbolError::UnknownSymbol(name.to_string()))
}

fn is_symbol_ref_total(raw: &str, env: &FoldEnv<'_>) -> bool {
    let Ok((_, name)) = parse_symbol_ref(raw) else {
        return false;
    };
    match env.symbols.get(name) {
        Some(sym) => match &sym.source {
            SymbolSource::BoolCallback { .. }
            | SymbolSource::FormulaCallback { .. }
            | SymbolSource::ValueCallback { .. } => false,
            SymbolSource::BoolSubExpr(e) => is_total_bool(e, env),
            SymbolSource::FormulaSubExpr(e) => is_total_formula(e, env),
            _ => true,
        },
        None => true,
    }
}

fn is_total_bool(expr: &BoolExpr, env: &FoldEnv<'_>) -> bool {
    match expr {
        BoolExpr::Const(_) => true,
        BoolExpr::Not(inner) => is_total_bool(inner, env),
        BoolExpr::And(items) | BoolExpr::Or(items) => {
            items.iter().all(|item| is_total_bool(item, env))
        }
        BoolExpr::Cmp { lhs, rhs, .. } => is_total_formula(lhs, env) && is_total_formula(rhs, env),
        BoolExpr::AttrEq { attr, .. } | BoolExpr::AttrIn { attr, .. } => {
            is_symbol_ref_total(attr, env)
        }
        BoolExpr::AttrContains { .. } | BoolExpr::Callback(_) => false,
    }
}

fn is_total_formula(expr: &FormulaExpr, env: &FoldEnv<'_>) -> bool {
    match expr {
        FormulaExpr::Const(_) => true,
        FormulaExpr::Attr(name) => is_symbol_ref_total(name, env),
        FormulaExpr::Callback(_) | FormulaExpr::Div(_, _) | FormulaExpr::Clamp { .. } => false,
        FormulaExpr::Neg(inner) | FormulaExpr::Abs(inner) => is_total_formula(inner, env),
        FormulaExpr::Add(items)
        | FormulaExpr::Mul(items)
        | FormulaExpr::Min(items)
        | FormulaExpr::Max(items) => items.iter().all(|item| is_total_formula(item, env)),
        FormulaExpr::Sub(lhs, rhs) => is_total_formula(lhs, env) && is_total_formula(rhs, env),
        FormulaExpr::IfElse {
            cond,
            then_expr,
            else_expr,
        } => {
            is_total_bool(cond, env)
                && is_total_formula(then_expr, env)
                && is_total_formula(else_expr, env)
        }
    }
}

fn validate_dead_bool(expr: &BoolExpr, env: &FoldEnv<'_>) -> Result<(), SymbolError> {
    match expr {
        BoolExpr::Const(_) => Ok(()),
        BoolExpr::Not(inner) => validate_dead_bool(inner, env),
        BoolExpr::And(items) | BoolExpr::Or(items) => {
            for item in items {
                validate_dead_bool(item, env)?;
            }
            Ok(())
        }
        BoolExpr::Cmp { lhs, rhs, .. } => {
            validate_dead_formula(lhs, env)?;
            validate_dead_formula(rhs, env)
        }
        BoolExpr::AttrEq { attr, .. } | BoolExpr::AttrIn { attr, .. } => {
            let _ = resolve_ref(attr, env)?;
            Ok(())
        }
        BoolExpr::AttrContains { attr, value } => match resolve_ref(attr, env)? {
            RefResolution::Const(v) => {
                let _ = v.contains_scalar(value)?;
                Ok(())
            }
            RefResolution::Active { kind, .. } => {
                if !matches!(kind, SymbolKind::Container | SymbolKind::Scalar) {
                    return Err(SymbolError::TypeError(format!(
                        "symbol {attr:?} of kind {:?} does not support contains",
                        kind.as_str()
                    )));
                }
                Ok(())
            }
        },
        BoolExpr::Callback(raw) => match resolve_ref(raw, env)? {
            RefResolution::Const(v) => {
                let _ = v.as_bool()?;
                Ok(())
            }
            RefResolution::Active { kind, .. } => {
                if kind != SymbolKind::Bool {
                    return Err(SymbolError::TypeError(format!(
                        "bool callback symbol {raw:?} requires kind 'bool', got {:?}",
                        kind.as_str()
                    )));
                }
                Ok(())
            }
        },
    }
}

fn validate_dead_formula(expr: &FormulaExpr, env: &FoldEnv<'_>) -> Result<(), SymbolError> {
    match expr {
        FormulaExpr::Const(_) => Ok(()),
        FormulaExpr::Attr(raw) | FormulaExpr::Callback(raw) => match resolve_ref(raw, env)? {
            RefResolution::Const(v) => {
                let _ = v.as_rational()?;
                Ok(())
            }
            RefResolution::Active { kind, .. } => {
                if matches!(kind, SymbolKind::Bool | SymbolKind::Container) {
                    return Err(SymbolError::TypeError(format!(
                        "formula symbol {raw:?} cannot have kind {:?}",
                        kind.as_str()
                    )));
                }
                Ok(())
            }
        },
        FormulaExpr::Neg(inner) | FormulaExpr::Abs(inner) => validate_dead_formula(inner, env),
        FormulaExpr::Add(items) | FormulaExpr::Mul(items) => {
            for item in items {
                validate_dead_formula(item, env)?;
            }
            Ok(())
        }
        FormulaExpr::Min(items) => {
            if items.is_empty() {
                return Err(SymbolError::Expr(ExprError::EmptyVariadic("min")));
            }
            for item in items {
                validate_dead_formula(item, env)?;
            }
            Ok(())
        }
        FormulaExpr::Max(items) => {
            if items.is_empty() {
                return Err(SymbolError::Expr(ExprError::EmptyVariadic("max")));
            }
            for item in items {
                validate_dead_formula(item, env)?;
            }
            Ok(())
        }
        FormulaExpr::Sub(lhs, rhs) | FormulaExpr::Div(lhs, rhs) => {
            validate_dead_formula(lhs, env)?;
            validate_dead_formula(rhs, env)
        }
        FormulaExpr::Clamp { value, lo, hi } => {
            validate_dead_formula(value, env)?;
            validate_dead_formula(lo, env)?;
            validate_dead_formula(hi, env)
        }
        FormulaExpr::IfElse {
            cond,
            then_expr,
            else_expr,
        } => {
            validate_dead_bool(cond, env)?;
            validate_dead_formula(then_expr, env)?;
            validate_dead_formula(else_expr, env)
        }
    }
}

pub fn fold_bool_expr(expr: &BoolExpr, env: &FoldEnv<'_>) -> Result<BoolExpr, SymbolError> {
    expr.validate()?;
    let folded = fold_bool_inner(expr, env)?;
    folded.validate()?;
    Ok(folded)
}

pub fn fold_formula_expr(expr: &FormulaExpr, env: &FoldEnv<'_>) -> Result<FormulaExpr, SymbolError> {
    expr.validate()?;
    let folded = fold_formula_inner(expr, env)?;
    folded.validate()?;
    Ok(folded)
}

fn push_unique_bool(out: &mut Vec<BoolExpr>, expr: BoolExpr) {
    match expr {
        BoolExpr::And(items) => {
            for item in items {
                if !out.contains(&item) {
                    out.push(item);
                }
            }
        }
        other => {
            if !out.contains(&other) {
                out.push(other);
            }
        }
    }
}

fn push_unique_or_bool(out: &mut Vec<BoolExpr>, expr: BoolExpr) {
    match expr {
        BoolExpr::Or(items) => {
            for item in items {
                if !out.contains(&item) {
                    out.push(item);
                }
            }
        }
        other => {
            if !out.contains(&other) {
                out.push(other);
            }
        }
    }
}

fn fold_and_terms(
    terms: &[BoolExpr],
    env: &FoldEnv<'_>,
    out: &mut Vec<BoolExpr>,
    short_circuited: &mut bool,
) -> Result<(), SymbolError> {
    for term in terms {
        if *short_circuited {
            validate_dead_bool(term, env)?;
            continue;
        }
        if let BoolExpr::And(sub) = term {
            fold_and_terms(sub, env, out, short_circuited)?;
            continue;
        }
        match fold_bool_inner(term, env)? {
            BoolExpr::Const(true) => {}
            BoolExpr::Const(false) => {
                *short_circuited = true;
            }
            other => push_unique_bool(out, other),
        }
    }
    Ok(())
}

fn fold_or_terms(
    terms: &[BoolExpr],
    env: &FoldEnv<'_>,
    out: &mut Vec<BoolExpr>,
    short_circuited: &mut bool,
) -> Result<(), SymbolError> {
    for term in terms {
        if *short_circuited {
            validate_dead_bool(term, env)?;
            continue;
        }
        if let BoolExpr::Or(sub) = term {
            fold_or_terms(sub, env, out, short_circuited)?;
            continue;
        }
        match fold_bool_inner(term, env)? {
            BoolExpr::Const(false) => {}
            BoolExpr::Const(true) => {
                *short_circuited = true;
            }
            other => push_unique_or_bool(out, other),
        }
    }
    Ok(())
}

fn fold_bool_inner(expr: &BoolExpr, env: &FoldEnv<'_>) -> Result<BoolExpr, SymbolError> {
    match expr {
        BoolExpr::Const(b) => Ok(BoolExpr::Const(*b)),
        BoolExpr::Not(inner) => match fold_bool_inner(inner, env)? {
            BoolExpr::Const(b) => Ok(BoolExpr::Const(!b)),
            BoolExpr::Not(double_inner) => Ok(*double_inner),
            other => Ok(BoolExpr::Not(Box::new(other))),
        },
        BoolExpr::And(terms) => {
            let mut out = Vec::new();
            let mut short_circuited = false;
            fold_and_terms(terms, env, &mut out, &mut short_circuited)?;
            if short_circuited {
                return Ok(BoolExpr::Const(false));
            }
            match out.len() {
                0 => Ok(BoolExpr::Const(true)),
                1 => Ok(out.pop().expect("len == 1")),
                _ => Ok(BoolExpr::And(out)),
            }
        }
        BoolExpr::Or(terms) => {
            let mut out = Vec::new();
            let mut short_circuited = false;
            fold_or_terms(terms, env, &mut out, &mut short_circuited)?;
            if short_circuited {
                return Ok(BoolExpr::Const(true));
            }
            match out.len() {
                0 => Ok(BoolExpr::Const(false)),
                1 => Ok(out.pop().expect("len == 1")),
                _ => Ok(BoolExpr::Or(out)),
            }
        }
        BoolExpr::Cmp { op, lhs, rhs } => {
            let l = fold_formula_inner(lhs, env)?;
            let r = fold_formula_inner(rhs, env)?;
            if let (FormulaExpr::Const(lv), FormulaExpr::Const(rv)) = (&l, &r) {
                return Ok(BoolExpr::Const(op.apply(lv, rv)));
            }
            Ok(BoolExpr::Cmp {
                op: *op,
                lhs: Box::new(l),
                rhs: Box::new(r),
            })
        }
        BoolExpr::AttrEq { attr, value } => match resolve_ref(attr, env)? {
            RefResolution::Const(v) => Ok(BoolExpr::Const(v.eq_scalar(value))),
            RefResolution::Active { canonical_key, .. } => Ok(BoolExpr::AttrEq {
                attr: canonical_key,
                value: value.clone(),
            }),
        },
        BoolExpr::AttrIn { attr, values } => {
            let resolved = resolve_ref(attr, env)?;
            if values.is_empty() {
                return Ok(BoolExpr::Const(false));
            }
            match resolved {
                RefResolution::Const(v) => {
                    Ok(BoolExpr::Const(values.iter().any(|x| v.eq_scalar(x))))
                }
                RefResolution::Active { canonical_key, .. } => {
                    if values.len() == 1 {
                        Ok(BoolExpr::AttrEq {
                            attr: canonical_key,
                            value: values[0].clone(),
                        })
                    } else {
                        Ok(BoolExpr::AttrIn {
                            attr: canonical_key,
                            values: values.clone(),
                        })
                    }
                }
            }
        }
        BoolExpr::AttrContains { attr, value } => match resolve_ref(attr, env)? {
            RefResolution::Const(v) => Ok(BoolExpr::Const(v.contains_scalar(value)?)),
            RefResolution::Active {
                canonical_key,
                kind,
            } => {
                if !matches!(kind, SymbolKind::Container | SymbolKind::Scalar) {
                    return Err(SymbolError::TypeError(format!(
                        "symbol {attr:?} of kind {:?} does not support contains",
                        kind.as_str()
                    )));
                }
                Ok(BoolExpr::AttrContains {
                    attr: canonical_key,
                    value: value.clone(),
                })
            }
        },
        BoolExpr::Callback(raw) => match resolve_ref(raw, env)? {
            RefResolution::Const(v) => Ok(BoolExpr::Const(v.as_bool()?)),
            RefResolution::Active {
                canonical_key,
                kind,
            } => {
                if kind != SymbolKind::Bool {
                    return Err(SymbolError::TypeError(format!(
                        "bool callback symbol {raw:?} requires kind 'bool', got {:?}",
                        kind.as_str()
                    )));
                }
                Ok(BoolExpr::Callback(canonical_key))
            }
        },
    }
}

fn fold_neg_value(expr: FormulaExpr) -> FormulaExpr {
    match expr {
        FormulaExpr::Const(r) => FormulaExpr::Const(-r),
        FormulaExpr::Neg(inner) => *inner,
        other => FormulaExpr::Neg(Box::new(other)),
    }
}

fn flatten_add_into(
    term: FormulaExpr,
    const_sum: &mut Rational,
    dynamic: &mut Vec<FormulaExpr>,
) {
    match term {
        FormulaExpr::Const(r) => {
            *const_sum = &*const_sum + &r;
        }
        FormulaExpr::Add(sub) => {
            for s in sub {
                flatten_add_into(s, const_sum, dynamic);
            }
        }
        other => dynamic.push(other),
    }
}

fn flatten_mul_into(
    term: FormulaExpr,
    const_prod: &mut Rational,
    dynamic: &mut Vec<FormulaExpr>,
) {
    match term {
        FormulaExpr::Const(r) => {
            *const_prod = &*const_prod * &r;
        }
        FormulaExpr::Mul(sub) => {
            for s in sub {
                flatten_mul_into(s, const_prod, dynamic);
            }
        }
        other => dynamic.push(other),
    }
}

fn flatten_minmax_into(
    term: FormulaExpr,
    is_min: bool,
    const_best: &mut Option<Rational>,
    dynamic: &mut Vec<FormulaExpr>,
) {
    match term {
        FormulaExpr::Const(r) => match const_best {
            None => *const_best = Some(r),
            Some(best) => {
                if (is_min && r < *best) || (!is_min && r > *best) {
                    *best = r;
                }
            }
        },
        FormulaExpr::Min(sub) if is_min => {
            for s in sub {
                flatten_minmax_into(s, true, const_best, dynamic);
            }
        }
        FormulaExpr::Max(sub) if !is_min => {
            for s in sub {
                flatten_minmax_into(s, false, const_best, dynamic);
            }
        }
        other => {
            if !dynamic.contains(&other) {
                dynamic.push(other);
            }
        }
    }
}

fn fold_formula_inner(expr: &FormulaExpr, env: &FoldEnv<'_>) -> Result<FormulaExpr, SymbolError> {
    match expr {
        FormulaExpr::Const(r) => Ok(FormulaExpr::Const(r.clone())),
        FormulaExpr::Attr(raw) => match resolve_ref(raw, env)? {
            RefResolution::Const(v) => Ok(FormulaExpr::Const(v.as_rational()?)),
            RefResolution::Active {
                canonical_key,
                kind,
            } => {
                if matches!(kind, SymbolKind::Bool | SymbolKind::Container) {
                    return Err(SymbolError::TypeError(format!(
                        "formula attr symbol {raw:?} cannot have kind {:?}",
                        kind.as_str()
                    )));
                }
                Ok(FormulaExpr::Attr(canonical_key))
            }
        },
        FormulaExpr::Callback(raw) => match resolve_ref(raw, env)? {
            RefResolution::Const(v) => Ok(FormulaExpr::Const(v.as_rational()?)),
            RefResolution::Active {
                canonical_key,
                kind,
            } => {
                if matches!(kind, SymbolKind::Bool | SymbolKind::Container) {
                    return Err(SymbolError::TypeError(format!(
                        "formula callback symbol {raw:?} cannot have kind {:?}",
                        kind.as_str()
                    )));
                }
                Ok(FormulaExpr::Callback(canonical_key))
            }
        },
        FormulaExpr::Neg(inner) => Ok(fold_neg_value(fold_formula_inner(inner, env)?)),
        FormulaExpr::Abs(inner) => match fold_formula_inner(inner, env)? {
            FormulaExpr::Const(r) => Ok(FormulaExpr::Const(r.abs())),
            FormulaExpr::Abs(inner_abs) => Ok(FormulaExpr::Abs(inner_abs)),
            other => Ok(FormulaExpr::Abs(Box::new(other))),
        },
        FormulaExpr::Add(terms) => {
            let mut const_sum = Rational::zero();
            let mut dynamic = Vec::new();
            for term in terms {
                let folded = fold_formula_inner(term, env)?;
                flatten_add_into(folded, &mut const_sum, &mut dynamic);
            }
            if dynamic.is_empty() {
                return Ok(FormulaExpr::Const(const_sum));
            }
            if !const_sum.is_zero() {
                dynamic.push(FormulaExpr::Const(const_sum));
            }
            if dynamic.len() == 1 {
                Ok(dynamic.pop().expect("len == 1"))
            } else {
                Ok(FormulaExpr::Add(dynamic))
            }
        }
        FormulaExpr::Sub(lhs, rhs) => {
            let l = fold_formula_inner(lhs, env)?;
            let r = fold_formula_inner(rhs, env)?;
            match (&l, &r) {
                (FormulaExpr::Const(lv), FormulaExpr::Const(rv)) => {
                    Ok(FormulaExpr::Const(lv - rv))
                }
                (_, FormulaExpr::Const(rv)) if rv.is_zero() => Ok(l),
                (FormulaExpr::Const(lv), _) if lv.is_zero() => Ok(fold_neg_value(r)),
                _ => Ok(FormulaExpr::Sub(Box::new(l), Box::new(r))),
            }
        }
        FormulaExpr::Mul(terms) => {
            let mut const_prod = Rational::one();
            let mut dynamic = Vec::new();
            for term in terms {
                let folded = fold_formula_inner(term, env)?;
                flatten_mul_into(folded, &mut const_prod, &mut dynamic);
            }
            if dynamic.is_empty() {
                return Ok(FormulaExpr::Const(const_prod));
            }
            if const_prod.is_zero() {
                if dynamic.iter().all(|t| is_total_formula(t, env)) {
                    return Ok(FormulaExpr::Const(Rational::zero()));
                }
                dynamic.insert(0, FormulaExpr::Const(Rational::zero()));
                return Ok(FormulaExpr::Mul(dynamic));
            }
            if const_prod != Rational::one() {
                dynamic.push(FormulaExpr::Const(const_prod));
            }
            if dynamic.len() == 1 {
                Ok(dynamic.pop().expect("len == 1"))
            } else {
                Ok(FormulaExpr::Mul(dynamic))
            }
        }
        FormulaExpr::Div(lhs, rhs) => {
            let l = fold_formula_inner(lhs, env)?;
            let r = fold_formula_inner(rhs, env)?;
            if let FormulaExpr::Const(rv) = &r {
                if rv.is_zero() {
                    return Err(SymbolError::DivisionByZero);
                }
                if let FormulaExpr::Const(lv) = &l {
                    return Ok(FormulaExpr::Const(lv.checked_div(rv)?));
                }
                if *rv == Rational::one() {
                    return Ok(l);
                }
            }
            Ok(FormulaExpr::Div(Box::new(l), Box::new(r)))
        }
        FormulaExpr::Min(terms) => {
            if terms.is_empty() {
                return Err(SymbolError::Expr(ExprError::EmptyVariadic("min")));
            }
            let mut const_best = None;
            let mut dynamic = Vec::new();
            for term in terms {
                let folded = fold_formula_inner(term, env)?;
                flatten_minmax_into(folded, true, &mut const_best, &mut dynamic);
            }
            if let Some(best) = const_best {
                dynamic.push(FormulaExpr::Const(best));
            }
            if dynamic.len() == 1 {
                Ok(dynamic.pop().expect("len == 1"))
            } else {
                Ok(FormulaExpr::Min(dynamic))
            }
        }
        FormulaExpr::Max(terms) => {
            if terms.is_empty() {
                return Err(SymbolError::Expr(ExprError::EmptyVariadic("max")));
            }
            let mut const_best = None;
            let mut dynamic = Vec::new();
            for term in terms {
                let folded = fold_formula_inner(term, env)?;
                flatten_minmax_into(folded, false, &mut const_best, &mut dynamic);
            }
            if let Some(best) = const_best {
                dynamic.push(FormulaExpr::Const(best));
            }
            if dynamic.len() == 1 {
                Ok(dynamic.pop().expect("len == 1"))
            } else {
                Ok(FormulaExpr::Max(dynamic))
            }
        }
        FormulaExpr::Clamp { value, lo, hi } => {
            let v = fold_formula_inner(value, env)?;
            let l = fold_formula_inner(lo, env)?;
            let h = fold_formula_inner(hi, env)?;
            if let (FormulaExpr::Const(lv), FormulaExpr::Const(hv)) = (&l, &h) {
                if lv > hv {
                    return Err(SymbolError::Expr(ExprError::InvalidBounds));
                }
                if let FormulaExpr::Const(vv) = &v {
                    let clamped = if vv < lv {
                        lv.clone()
                    } else if vv > hv {
                        hv.clone()
                    } else {
                        vv.clone()
                    };
                    return Ok(FormulaExpr::Const(clamped));
                }
            }
            Ok(FormulaExpr::Clamp {
                value: Box::new(v),
                lo: Box::new(l),
                hi: Box::new(h),
            })
        }
        FormulaExpr::IfElse {
            cond,
            then_expr,
            else_expr,
        } => {
            let folded_cond = fold_bool_inner(cond, env)?;
            match folded_cond {
                BoolExpr::Const(true) => {
                    validate_dead_formula(else_expr, env)?;
                    fold_formula_inner(then_expr, env)
                }
                BoolExpr::Const(false) => {
                    validate_dead_formula(then_expr, env)?;
                    fold_formula_inner(else_expr, env)
                }
                other_cond => {
                    let t = fold_formula_inner(then_expr, env)?;
                    let e = fold_formula_inner(else_expr, env)?;
                    if t == e && is_total_bool(&other_cond, env) {
                        return Ok(t);
                    }
                    Ok(FormulaExpr::IfElse {
                        cond: Box::new(other_cond),
                        then_expr: Box::new(t),
                        else_expr: Box::new(e),
                    })
                }
            }
        }
    }
}

fn rebind_ref(raw: &str, role: &str, is_char_scoped: &dyn Fn(&str) -> bool) -> String {
    if role == DEFAULT_ROLE || raw.contains(':') {
        return raw.to_string();
    }
    if is_char_scoped(raw) {
        format!("{role}:{raw}")
    } else {
        raw.to_string()
    }
}

pub fn rebind_bool_role(
    expr: &BoolExpr,
    role: &str,
    is_char_scoped: &dyn Fn(&str) -> bool,
) -> BoolExpr {
    if role == DEFAULT_ROLE {
        return expr.clone();
    }
    match expr {
        BoolExpr::Const(b) => BoolExpr::Const(*b),
        BoolExpr::Not(inner) => BoolExpr::Not(Box::new(rebind_bool_role(
            inner,
            role,
            is_char_scoped,
        ))),
        BoolExpr::And(items) => BoolExpr::And(
            items
                .iter()
                .map(|i| rebind_bool_role(i, role, is_char_scoped))
                .collect(),
        ),
        BoolExpr::Or(items) => BoolExpr::Or(
            items
                .iter()
                .map(|i| rebind_bool_role(i, role, is_char_scoped))
                .collect(),
        ),
        BoolExpr::Cmp { op, lhs, rhs } => BoolExpr::Cmp {
            op: *op,
            lhs: Box::new(rebind_formula_role(lhs, role, is_char_scoped)),
            rhs: Box::new(rebind_formula_role(rhs, role, is_char_scoped)),
        },
        BoolExpr::AttrEq { attr, value } => BoolExpr::AttrEq {
            attr: rebind_ref(attr, role, is_char_scoped),
            value: value.clone(),
        },
        BoolExpr::AttrIn { attr, values } => BoolExpr::AttrIn {
            attr: rebind_ref(attr, role, is_char_scoped),
            values: values.clone(),
        },
        BoolExpr::AttrContains { attr, value } => BoolExpr::AttrContains {
            attr: rebind_ref(attr, role, is_char_scoped),
            value: value.clone(),
        },
        BoolExpr::Callback(name) => BoolExpr::Callback(rebind_ref(name, role, is_char_scoped)),
    }
}

pub fn rebind_formula_role(
    expr: &FormulaExpr,
    role: &str,
    is_char_scoped: &dyn Fn(&str) -> bool,
) -> FormulaExpr {
    if role == DEFAULT_ROLE {
        return expr.clone();
    }
    match expr {
        FormulaExpr::Const(r) => FormulaExpr::Const(r.clone()),
        FormulaExpr::Attr(name) => FormulaExpr::Attr(rebind_ref(name, role, is_char_scoped)),
        FormulaExpr::Callback(name) => {
            FormulaExpr::Callback(rebind_ref(name, role, is_char_scoped))
        }
        FormulaExpr::Neg(inner) => FormulaExpr::Neg(Box::new(rebind_formula_role(
            inner,
            role,
            is_char_scoped,
        ))),
        FormulaExpr::Abs(inner) => FormulaExpr::Abs(Box::new(rebind_formula_role(
            inner,
            role,
            is_char_scoped,
        ))),
        FormulaExpr::Add(items) => FormulaExpr::Add(
            items
                .iter()
                .map(|i| rebind_formula_role(i, role, is_char_scoped))
                .collect(),
        ),
        FormulaExpr::Sub(lhs, rhs) => FormulaExpr::Sub(
            Box::new(rebind_formula_role(lhs, role, is_char_scoped)),
            Box::new(rebind_formula_role(rhs, role, is_char_scoped)),
        ),
        FormulaExpr::Mul(items) => FormulaExpr::Mul(
            items
                .iter()
                .map(|i| rebind_formula_role(i, role, is_char_scoped))
                .collect(),
        ),
        FormulaExpr::Div(lhs, rhs) => FormulaExpr::Div(
            Box::new(rebind_formula_role(lhs, role, is_char_scoped)),
            Box::new(rebind_formula_role(rhs, role, is_char_scoped)),
        ),
        FormulaExpr::Min(items) => FormulaExpr::Min(
            items
                .iter()
                .map(|i| rebind_formula_role(i, role, is_char_scoped))
                .collect(),
        ),
        FormulaExpr::Max(items) => FormulaExpr::Max(
            items
                .iter()
                .map(|i| rebind_formula_role(i, role, is_char_scoped))
                .collect(),
        ),
        FormulaExpr::Clamp { value, lo, hi } => FormulaExpr::Clamp {
            value: Box::new(rebind_formula_role(value, role, is_char_scoped)),
            lo: Box::new(rebind_formula_role(lo, role, is_char_scoped)),
            hi: Box::new(rebind_formula_role(hi, role, is_char_scoped)),
        },
        FormulaExpr::IfElse {
            cond,
            then_expr,
            else_expr,
        } => FormulaExpr::IfElse {
            cond: Box::new(rebind_bool_role(cond, role, is_char_scoped)),
            then_expr: Box::new(rebind_formula_role(then_expr, role, is_char_scoped)),
            else_expr: Box::new(rebind_formula_role(else_expr, role, is_char_scoped)),
        },
    }
}

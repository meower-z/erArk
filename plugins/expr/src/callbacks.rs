use std::collections::BTreeSet;

use num_traits::Zero;

use crate::ast::{BigInt, BoolExpr, EvalCache, ExprContext, ExprError, FormulaExpr, Rational};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum RoundMode {
    Exact,
    Int,
    Floor,
    Trunc,
}

impl RoundMode {
    pub fn parse(raw: &str) -> Result<Self, String> {
        match raw {
            "exact" => Ok(Self::Exact),
            "int" => Ok(Self::Int),
            "floor" => Ok(Self::Floor),
            "trunc" => Ok(Self::Trunc),
            other => Err(format!(
                "invalid round_mode {other:?}: expected 'exact', 'int', 'floor', or 'trunc'"
            )),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum RuleScope {
    Character,
    Global,
}

impl RuleScope {
    pub fn parse(raw: &str) -> Result<Self, String> {
        match raw {
            "character" => Ok(Self::Character),
            "global" => Ok(Self::Global),
            other => Err(format!(
                "invalid scope {other:?}: expected 'character' or 'global'"
            )),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum RuleMode {
    Value,
    Add,
}

impl RuleMode {
    pub fn parse(raw: &str) -> Result<Self, String> {
        match raw {
            "value" => Ok(Self::Value),
            "add" => Ok(Self::Add),
            other => Err(format!(
                "invalid mode {other:?}: expected 'value' or 'add'"
            )),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum FastCoerced {
    SmallInt(i64),
    BigInt(BigInt),
    Exact(Rational),
}

impl FastCoerced {
    pub fn as_rational(&self) -> Rational {
        match self {
            FastCoerced::SmallInt(n) => Rational::from_i64(*n),
            FastCoerced::BigInt(n) => Rational::from_bigint(n.clone()),
            FastCoerced::Exact(r) => r.clone(),
        }
    }

    pub fn is_zero(&self) -> bool {
        match self {
            FastCoerced::SmallInt(n) => *n == 0,
            FastCoerced::BigInt(n) => n.is_zero(),
            FastCoerced::Exact(r) => r.is_zero(),
        }
    }
}

pub fn coerce_rational_fast(value: &Rational, mode: RoundMode) -> FastCoerced {
    match mode {
        RoundMode::Exact => FastCoerced::Exact(value.clone()),
        RoundMode::Int => match value.round_half_to_even_small() {
            Some(n) => FastCoerced::SmallInt(n),
            None => FastCoerced::BigInt(value.round_half_to_even()),
        },
        RoundMode::Floor => match value.floor_int_small() {
            Some(n) => FastCoerced::SmallInt(n),
            None => FastCoerced::BigInt(value.floor_int()),
        },
        RoundMode::Trunc => match value.trunc_int_small() {
            Some(n) => FastCoerced::SmallInt(n),
            None => FastCoerced::BigInt(value.trunc_int()),
        },
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum CoercedNumber {
    Exact(Rational),
    Int(BigInt),
}

impl CoercedNumber {
    pub fn as_rational(&self) -> Rational {
        match self {
            CoercedNumber::Exact(r) => r.clone(),
            CoercedNumber::Int(n) => Rational::from_bigint(n.clone()),
        }
    }

    pub fn is_zero(&self) -> bool {
        match self {
            CoercedNumber::Exact(r) => r.is_zero(),
            CoercedNumber::Int(n) => n.is_zero(),
        }
    }
}

pub fn coerce_rational(value: &Rational, mode: RoundMode) -> CoercedNumber {
    match mode {
        RoundMode::Exact => CoercedNumber::Exact(value.clone()),
        RoundMode::Int => CoercedNumber::Int(value.round_half_to_even()),
        RoundMode::Floor => CoercedNumber::Int(value.floor_int()),
        RoundMode::Trunc => CoercedNumber::Int(value.trunc_int()),
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CompiledChangeRule<R = ()> {
    pub key: String,
    pub formula: FormulaExpr,
    pub condition: Option<BoolExpr>,
    pub scope: RuleScope,
    pub mode: RuleMode,
    pub round_mode: RoundMode,
    pub min_value: Option<Rational>,
    pub max_value: Option<Rational>,
    pub action_ids: Option<BTreeSet<String>>,
    pub skip_unchanged: bool,
    pub skip_zero: bool,
    pub op: Option<String>,
    pub reason: R,
}

impl<R> CompiledChangeRule<R> {
    pub fn validate(&self) -> Result<(), String> {
        if self.key.is_empty() {
            return Err("ChangeRule key must be a non-empty string".to_string());
        }
        self.formula.validate().map_err(|e| e.to_string())?;
        if self.formula.has_callbacks() {
            return Err(
                "compiled native callbacks do not support dynamic callback nodes in formula"
                    .to_string(),
            );
        }
        if let Some(cond) = &self.condition {
            cond.validate().map_err(|e| e.to_string())?;
            if cond.has_callbacks() {
                return Err(
                    "compiled native callbacks do not support dynamic callback nodes in condition"
                        .to_string(),
                );
            }
        }
        if let (Some(lo), Some(hi)) = (&self.min_value, &self.max_value) {
            if lo > hi {
                return Err(format!("min_value ({lo}) cannot exceed max_value ({hi})"));
            }
        }
        if let Some(op) = &self.op {
            if op.is_empty() {
                return Err("ChangeRule op must be a non-empty string or None".to_string());
            }
        }
        Ok(())
    }

    pub fn matches_action_id(&self, action_id: Option<&str>) -> bool {
        match &self.action_ids {
            None => true,
            Some(allowed) => action_id.is_some_and(|id| allowed.contains(id)),
        }
    }

    pub fn eval_condition(
        &self,
        ctx: &dyn ExprContext,
        cache: &mut EvalCache,
    ) -> Result<bool, ExprError> {
        match &self.condition {
            Some(cond) => cond.eval_validated(ctx, cache),
            None => Ok(true),
        }
    }

    pub fn compute_value_fast_after_condition(
        &self,
        current_num: Option<&Rational>,
        old_coerced: Option<&FastCoerced>,
        ctx: &dyn ExprContext,
        cache: &mut EvalCache,
    ) -> Result<Option<FastCoerced>, ExprError> {
        let computed = self.formula.eval_validated(ctx, cache)?;
        let base_num = match self.mode {
            RuleMode::Add => current_num.cloned().unwrap_or_else(Rational::zero),
            RuleMode::Value => Rational::zero(),
        };
        let mut raw = match self.mode {
            RuleMode::Add => &base_num + &computed,
            RuleMode::Value => computed,
        };
        if let Some(lo) = &self.min_value {
            if &raw < lo {
                raw = lo.clone();
            }
        }
        if let Some(hi) = &self.max_value {
            if &raw > hi {
                raw = hi.clone();
            }
        }
        let coerced = coerce_rational_fast(&raw, self.round_mode);
        match self.mode {
            RuleMode::Add => {
                if self.skip_unchanged && coerced.as_rational() == base_num {
                    return Ok(None);
                }
            }
            RuleMode::Value => {
                if self.skip_zero && coerced.is_zero() {
                    return Ok(None);
                }
                if self.op.is_none()
                    && self.skip_unchanged
                    && old_coerced.is_some_and(|old| old == &coerced)
                {
                    return Ok(None);
                }
            }
        }
        Ok(Some(coerced))
    }

    pub fn eval_condition_uncached(&self, ctx: &dyn ExprContext) -> Result<bool, ExprError> {
        match &self.condition {
            None => Ok(true),
            Some(cond) => cond.eval_validated_uncached(ctx),
        }
    }

    pub fn compute_value_fast_after_condition_uncached(
        &self,
        current_num: Option<&Rational>,
        old_coerced: Option<&FastCoerced>,
        ctx: &dyn ExprContext,
    ) -> Result<Option<FastCoerced>, ExprError> {
        let computed = self.formula.eval_validated_uncached(ctx)?;
        let base_num = match self.mode {
            RuleMode::Add => current_num.cloned().unwrap_or_else(Rational::zero),
            RuleMode::Value => Rational::zero(),
        };
        let mut raw = match self.mode {
            RuleMode::Add => &base_num + &computed,
            RuleMode::Value => computed,
        };
        if let Some(lo) = &self.min_value {
            if &raw < lo {
                raw = lo.clone();
            }
        }
        if let Some(hi) = &self.max_value {
            if &raw > hi {
                raw = hi.clone();
            }
        }
        let coerced = coerce_rational_fast(&raw, self.round_mode);
        match self.mode {
            RuleMode::Add => {
                if self.skip_unchanged && coerced.as_rational() == base_num {
                    return Ok(None);
                }
            }
            RuleMode::Value => {
                if self.skip_zero && coerced.is_zero() {
                    return Ok(None);
                }
                if self.op.is_none()
                    && self.skip_unchanged
                    && old_coerced.is_some_and(|old| old == &coerced)
                {
                    return Ok(None);
                }
            }
        }
        Ok(Some(coerced))
    }

    pub fn compute_value_after_condition(
        &self,
        current_num: Option<&Rational>,
        old_coerced: Option<&CoercedNumber>,
        ctx: &dyn ExprContext,
        cache: &mut EvalCache,
    ) -> Result<Option<CoercedNumber>, ExprError> {
        let computed = self.formula.eval_validated(ctx, cache)?;
        let base_num = match self.mode {
            RuleMode::Add => current_num.cloned().unwrap_or_else(Rational::zero),
            RuleMode::Value => Rational::zero(),
        };
        let mut raw = match self.mode {
            RuleMode::Add => &base_num + &computed,
            RuleMode::Value => computed,
        };
        if let Some(lo) = &self.min_value {
            if &raw < lo {
                raw = lo.clone();
            }
        }
        if let Some(hi) = &self.max_value {
            if &raw > hi {
                raw = hi.clone();
            }
        }
        let coerced = coerce_rational(&raw, self.round_mode);
        match self.mode {
            RuleMode::Add => {
                if self.skip_unchanged && coerced.as_rational() == base_num {
                    return Ok(None);
                }
            }
            RuleMode::Value => {
                if self.skip_zero && coerced.is_zero() {
                    return Ok(None);
                }
                if self.op.is_none()
                    && self.skip_unchanged
                    && old_coerced.is_some_and(|old| old == &coerced)
                {
                    return Ok(None);
                }
            }
        }
        Ok(Some(coerced))
    }

    pub fn compute_value(
        &self,
        current_num: Option<&Rational>,
        old_coerced: Option<&CoercedNumber>,
        ctx: &dyn ExprContext,
        cache: &mut EvalCache,
    ) -> Result<Option<CoercedNumber>, ExprError> {
        if !self.eval_condition(ctx, cache)? {
            return Ok(None);
        }
        self.compute_value_after_condition(current_num, old_coerced, ctx, cache)
    }
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;

    use super::*;
    use crate::ast::{CmpOp, ScalarValue};

    struct MapCtx {
        nums: HashMap<String, Rational>,
        scalars: HashMap<String, ScalarValue>,
    }

    impl ExprContext for MapCtx {
        fn get_scalar_attr(&self, attr: &str) -> Result<Option<ScalarValue>, ExprError> {
            Ok(Some(
                self.scalars
                    .get(attr)
                    .cloned()
                    .unwrap_or(ScalarValue::Null),
            ))
        }

        fn get_rational_attr(&self, attr: &str) -> Result<Rational, ExprError> {
            Ok(self.nums.get(attr).cloned().unwrap_or_else(Rational::zero))
        }

        fn attr_contains(&self, _attr: &str, _value: &ScalarValue) -> Result<bool, ExprError> {
            Ok(false)
        }

        fn eval_bool_callback(&self, name: &str) -> Result<bool, ExprError> {
            Err(ExprError::MissingCallback(name.to_string()))
        }

        fn eval_formula_callback(&self, name: &str) -> Result<Rational, ExprError> {
            Err(ExprError::MissingCallback(name.to_string()))
        }
    }

    fn rat(n: i64, d: i64) -> Rational {
        Rational::from_ratio(BigInt::from(n), BigInt::from(d)).unwrap()
    }

    #[test]
    fn rounding_modes_match_python_semantics() {
        let cases: &[(i64, i64, i64, i64, i64)] = &[
            // (n, d, round_half_even, floor, trunc)
            (5, 2, 2, 2, 2),
            (7, 2, 4, 3, 3),
            (-5, 2, -2, -3, -2),
            (-7, 2, -4, -4, -3),
            (1, 2, 0, 0, 0),
            (-1, 2, 0, -1, 0),
            (2, 3, 1, 0, 0),
            (-2, 3, -1, -1, 0),
            (-1, 3, 0, -1, 0),
            (4, 2, 2, 2, 2),
            (-4, 2, -2, -2, -2),
        ];
        for &(n, d, exp_int, exp_floor, exp_trunc) in cases {
            let r = rat(n, d);
            assert_eq!(
                coerce_rational(&r, RoundMode::Exact),
                CoercedNumber::Exact(r.clone())
            );
            assert_eq!(
                coerce_rational(&r, RoundMode::Int),
                CoercedNumber::Int(BigInt::from(exp_int)),
                "round_half_to_even({n}/{d})"
            );
            assert_eq!(
                coerce_rational(&r, RoundMode::Floor),
                CoercedNumber::Int(BigInt::from(exp_floor)),
                "floor({n}/{d})"
            );
            assert_eq!(
                coerce_rational(&r, RoundMode::Trunc),
                CoercedNumber::Int(BigInt::from(exp_trunc)),
                "trunc({n}/{d})"
            );
        }
    }

    #[test]
    fn rule_validation_and_add_mode_clamping_skip_unchanged() {
        let rule = CompiledChangeRule {
            key: "meter".to_string(),
            formula: FormulaExpr::Mul(vec![
                FormulaExpr::Attr("delta".to_string()),
                FormulaExpr::Const(rat(3, 2)),
            ]),
            condition: Some(BoolExpr::Cmp {
                op: CmpOp::Gt,
                lhs: Box::new(FormulaExpr::Attr("delta".to_string())),
                rhs: Box::new(FormulaExpr::Const(Rational::zero())),
            }),
            scope: RuleScope::Character,
            mode: RuleMode::Add,
            round_mode: RoundMode::Floor,
            min_value: Some(Rational::from_i64(0)),
            max_value: Some(Rational::from_i64(100)),
            action_ids: Some(BTreeSet::from(["act.work".to_string()])),
            skip_unchanged: true,
            skip_zero: false,
            op: None,
            reason: (),
        };
        assert!(rule.validate().is_ok());
        assert!(rule.matches_action_id(Some("act.work")));
        assert!(!rule.matches_action_id(Some("act.rest")));
        assert!(!rule.matches_action_id(None));

        let ctx = MapCtx {
            nums: HashMap::from([("delta".to_string(), Rational::from_i64(5))]),
            scalars: HashMap::new(),
        };
        let mut cache = EvalCache::new();
        // 95 + 7.5 = 102.5 -> clamped 100 -> floor 100
        let res = rule
            .compute_value(Some(&Rational::from_i64(95)), None, &ctx, &mut cache)
            .unwrap();
        assert_eq!(res, Some(CoercedNumber::Int(BigInt::from(100))));

        // Already at 100 -> clamped 100 -> skip_unchanged returns None
        let mut cache2 = EvalCache::new();
        let skipped = rule
            .compute_value(Some(&Rational::from_i64(100)), None, &ctx, &mut cache2)
            .unwrap();
        assert_eq!(skipped, None);
    }

    #[test]
    fn value_mode_skip_unchanged_strict_type_and_op_semantics() {
        let ctx = MapCtx {
            nums: HashMap::new(),
            scalars: HashMap::new(),
        };
        let rule_int = CompiledChangeRule {
            key: "x".to_string(),
            formula: FormulaExpr::Const(Rational::from_i64(1)),
            condition: None,
            scope: RuleScope::Character,
            mode: RuleMode::Value,
            round_mode: RoundMode::Int,
            min_value: None,
            max_value: None,
            action_ids: None,
            skip_unchanged: true,
            skip_zero: false,
            op: None,
            reason: (),
        };
        let old_int = CoercedNumber::Int(BigInt::from(1));
        let old_exact = CoercedNumber::Exact(Rational::from_i64(1));
        let mut cache = EvalCache::new();
        // Same variant and value -> skipped
        assert_eq!(
            rule_int
                .compute_value(None, Some(&old_int), &ctx, &mut cache)
                .unwrap(),
            None
        );
        // Int(1) != Exact(1/1) -> emitted
        assert_eq!(
            rule_int
                .compute_value(None, Some(&old_exact), &ctx, &mut cache)
                .unwrap(),
            Some(old_int.clone())
        );
        // Non-number (e.g., Bool(true) represented as None) -> emitted
        assert_eq!(
            rule_int
                .compute_value(None, None, &ctx, &mut cache)
                .unwrap(),
            Some(old_int.clone())
        );

        let mut rule_with_op = rule_int.clone();
        rule_with_op.op = Some("set".to_string());
        // With op != None, do not suppress against old_coerced
        assert_eq!(
            rule_with_op
                .compute_value(None, Some(&old_int), &ctx, &mut cache)
                .unwrap(),
            Some(old_int.clone())
        );

        let mut rule_no_skip = rule_int;
        rule_no_skip.skip_unchanged = false;
        assert_eq!(
            rule_no_skip
                .compute_value(None, Some(&old_int), &ctx, &mut cache)
                .unwrap(),
            Some(old_int)
        );
    }

    #[test]
    fn rule_rejects_callbacks_and_inverted_bounds() {
        let bad_cb = CompiledChangeRule {
            key: "k".to_string(),
            formula: FormulaExpr::Callback("cb".to_string()),
            condition: None,
            scope: RuleScope::Character,
            mode: RuleMode::Value,
            round_mode: RoundMode::Exact,
            min_value: None,
            max_value: None,
            action_ids: None,
            skip_unchanged: true,
            skip_zero: false,
            op: None,
            reason: (),
        };
        assert!(bad_cb.validate().is_err());

        let bad_bounds = CompiledChangeRule {
            key: "k".to_string(),
            formula: FormulaExpr::Const(Rational::one()),
            condition: None,
            scope: RuleScope::Character,
            mode: RuleMode::Value,
            round_mode: RoundMode::Exact,
            min_value: Some(Rational::from_i64(10)),
            max_value: Some(Rational::from_i64(5)),
            action_ids: None,
            skip_unchanged: true,
            skip_zero: false,
            op: None,
            reason: (),
        };
        assert!(bad_bounds.validate().is_err());
    }
}

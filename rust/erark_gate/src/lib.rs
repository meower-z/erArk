use std::collections::{HashMap, HashSet};
use std::fmt;

pub const LEAF_GROUP_THRESHOLD: usize = 16;

pub type GateId = u32;
pub type GateSortKey = (u8, String, String, String);

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum GateError {
    InvalidGateId { gate_id: GateId, spec_count: usize },
    MissingPredicateEvaluator(String),
    ExternalError(String),
}

impl fmt::Display for GateError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            GateError::InvalidGateId {
                gate_id,
                spec_count,
            } => write!(
                f,
                "invalid gate id {gate_id}: only {spec_count} gate specs registered"
            ),
            GateError::MissingPredicateEvaluator(name) => {
                write!(f, "cannot evaluate predicate {name:?}: missing evaluator")
            }
            GateError::ExternalError(msg) => write!(f, "{msg}"),
        }
    }
}

impl std::error::Error for GateError {}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub enum GateValue {
    Null,
    Bool(bool),
    Int(i64),
    Str(String),
    Tuple(Vec<GateValue>),
}

impl GateValue {
    pub fn type_name(&self) -> &'static str {
        match self {
            GateValue::Null => "NoneType",
            GateValue::Bool(_) => "bool",
            GateValue::Int(_) => "int",
            GateValue::Str(_) => "str",
            GateValue::Tuple(_) => "tuple",
        }
    }

    pub fn sort_repr(&self) -> String {
        match self {
            GateValue::Null => "None".to_string(),
            GateValue::Bool(true) => "True".to_string(),
            GateValue::Bool(false) => "False".to_string(),
            GateValue::Int(n) => n.to_string(),
            GateValue::Str(s) => format!("{s:?}"),
            GateValue::Tuple(items) => {
                let mut out = String::from("(");
                for (i, item) in items.iter().enumerate() {
                    if i > 0 {
                        out.push_str(", ");
                    }
                    out.push_str(&item.sort_repr());
                }
                if items.len() == 1 {
                    out.push(',');
                }
                out.push(')');
                out
            }
        }
    }

    pub fn contains_value(&self, needle: &GateValue) -> bool {
        match self {
            GateValue::Tuple(items) => items.iter().any(|item| item == needle),
            GateValue::Str(haystack) => match needle {
                GateValue::Str(sub) => haystack.contains(sub.as_str()),
                _ => false,
            },
            _ => false,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub enum GateSpec {
    AttrEq {
        attr: String,
        val_id: u32,
        sort_key: GateSortKey,
    },
    AttrContains {
        attr: String,
        val_id: u32,
        sort_key: GateSortKey,
    },
    Pred {
        name: String,
        sort_key: GateSortKey,
    },
}

impl GateSpec {
    pub fn sort_key(&self) -> &GateSortKey {
        match self {
            GateSpec::AttrEq { sort_key, .. }
            | GateSpec::AttrContains { sort_key, .. }
            | GateSpec::Pred { sort_key, .. } => sort_key,
        }
    }

    pub fn is_pred(&self) -> bool {
        matches!(self, GateSpec::Pred { .. })
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ClusterNode {
    pub ready: Vec<u32>,
    pub leaves: Vec<(Vec<GateId>, Vec<u32>)>,
    pub attr_eq_clusters: Vec<(String, Vec<(u32, usize)>)>,
    pub attr_contains_clusters: Vec<(String, Vec<(u32, usize)>)>,
    pub pred_clusters: Vec<(String, usize)>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct GatePlan {
    pub specs: Vec<GateSpec>,
    pub nodes: Vec<ClusterNode>,
    pub size: usize,
}

type GroupedItem = (Vec<GateId>, Vec<u32>);

fn insert_ordered_cluster(
    order: &mut Vec<String>,
    map: &mut HashMap<String, Vec<(u32, usize)>>,
    attr: &str,
    val_id: u32,
    child_idx: usize,
) {
    if let Some(entries) = map.get_mut(attr) {
        if let Some(existing) = entries.iter_mut().find(|(vid, _)| *vid == val_id) {
            existing.1 = child_idx;
        } else {
            entries.push((val_id, child_idx));
        }
    } else {
        order.push(attr.to_string());
        map.insert(attr.to_string(), vec![(val_id, child_idx)]);
    }
}

fn build_cluster_node(
    specs: &[GateSpec],
    groups: Vec<GroupedItem>,
    nodes: &mut Vec<ClusterNode>,
) -> usize {
    let node_idx = nodes.len();
    nodes.push(ClusterNode::default());

    let mut ready = Vec::new();
    let mut rem_list: Vec<GroupedItem> = Vec::new();
    for (rem, payloads) in groups {
        if rem.is_empty() {
            ready.extend(payloads);
        } else {
            rem_list.push((rem, payloads));
        }
    }
    if rem_list.is_empty() {
        nodes[node_idx] = ClusterNode {
            ready,
            ..ClusterNode::default()
        };
        return node_idx;
    }

    let total = rem_list.len();
    let mut freq: HashMap<GateId, usize> = HashMap::new();
    for (rem, _) in &rem_list {
        for &gid in rem {
            *freq.entry(gid).or_insert(0) += 1;
        }
    }

    if total <= LEAF_GROUP_THRESHOLD {
        let mut leaves = Vec::with_capacity(total);
        for (mut rem, payloads) in rem_list {
            rem.sort_by(|a, b| {
                let sa = &specs[*a as usize];
                let sb = &specs[*b as usize];
                let ka = (sa.is_pred(), freq[a], sa.sort_key());
                let kb = (sb.is_pred(), freq[b], sb.sort_key());
                ka.cmp(&kb)
            });
            leaves.push((rem, payloads));
        }
        nodes[node_idx] = ClusterNode {
            ready,
            leaves,
            ..ClusterNode::default()
        };
        return node_idx;
    }

    let head_key = |gid: GateId| -> (u8, isize, &GateSortKey) {
        let spec = &specs[gid as usize];
        let f = freq[&gid] as isize;
        if spec.is_pred() {
            (2, -f, spec.sort_key())
        } else {
            let tier = if (f as usize) < total { 0 } else { 1 };
            (tier, f, spec.sort_key())
        }
    };

    let mut buckets: HashMap<GateId, Vec<GroupedItem>> = HashMap::new();
    for (rem, payloads) in rem_list {
        let chosen = *rem
            .iter()
            .min_by(|&&a, &&b| head_key(a).cmp(&head_key(b)))
            .expect("rem is non-empty");
        let next_rem: Vec<GateId> = rem.into_iter().filter(|&g| g != chosen).collect();
        buckets.entry(chosen).or_default().push((next_rem, payloads));
    }

    let mut sorted_buckets: Vec<(GateId, Vec<GroupedItem>)> = buckets.into_iter().collect();
    sorted_buckets.sort_by(|(ga, ba), (gb, bb)| {
        let ka = (-(ba.len() as isize), specs[*ga as usize].sort_key());
        let kb = (-(bb.len() as isize), specs[*gb as usize].sort_key());
        ka.cmp(&kb)
    });

    let mut eq_order: Vec<String> = Vec::new();
    let mut eq_map: HashMap<String, Vec<(u32, usize)>> = HashMap::new();
    let mut in_order: Vec<String> = Vec::new();
    let mut in_map: HashMap<String, Vec<(u32, usize)>> = HashMap::new();
    let mut pred_clusters: Vec<(String, usize)> = Vec::new();

    for (gid, bucket_groups) in sorted_buckets {
        let child_idx = build_cluster_node(specs, bucket_groups, nodes);
        match &specs[gid as usize] {
            GateSpec::AttrEq { attr, val_id, .. } => {
                insert_ordered_cluster(&mut eq_order, &mut eq_map, attr, *val_id, child_idx);
            }
            GateSpec::AttrContains { attr, val_id, .. } => {
                insert_ordered_cluster(&mut in_order, &mut in_map, attr, *val_id, child_idx);
            }
            GateSpec::Pred { name, .. } => {
                pred_clusters.push((name.clone(), child_idx));
            }
        }
    }

    let attr_eq_clusters = eq_order
        .into_iter()
        .map(|attr| {
            let entries = eq_map.remove(&attr).unwrap_or_default();
            (attr, entries)
        })
        .collect();
    let attr_contains_clusters = in_order
        .into_iter()
        .map(|attr| {
            let entries = in_map.remove(&attr).unwrap_or_default();
            (attr, entries)
        })
        .collect();

    nodes[node_idx] = ClusterNode {
        ready,
        leaves: Vec::new(),
        attr_eq_clusters,
        attr_contains_clusters,
        pred_clusters,
    };
    node_idx
}

impl GatePlan {
    pub fn build<I>(specs: Vec<GateSpec>, items: I) -> Result<Self, GateError>
    where
        I: IntoIterator<Item = (Vec<GateId>, u32)>,
    {
        let spec_count = specs.len();
        let mut group_order: Vec<Vec<GateId>> = Vec::new();
        let mut grouped: HashMap<Vec<GateId>, Vec<u32>> = HashMap::new();
        let mut size = 0usize;

        for (mut gate_ids, payload_id) in items {
            for &gid in &gate_ids {
                if (gid as usize) >= spec_count {
                    return Err(GateError::InvalidGateId {
                        gate_id: gid,
                        spec_count,
                    });
                }
            }
            gate_ids.sort_unstable();
            gate_ids.dedup();
            if let Some(list) = grouped.get_mut(&gate_ids) {
                list.push(payload_id);
            } else {
                group_order.push(gate_ids.clone());
                grouped.insert(gate_ids, vec![payload_id]);
            }
            size += 1;
        }

        if size == 0 {
            return Ok(Self {
                specs,
                nodes: vec![ClusterNode::default()],
                size: 0,
            });
        }

        let groups: Vec<GroupedItem> = group_order
            .into_iter()
            .map(|gate_set| {
                let payloads = grouped.remove(&gate_set).unwrap_or_default();
                (gate_set, payloads)
            })
            .collect();

        let mut nodes = Vec::new();
        let root_idx = build_cluster_node(&specs, groups, &mut nodes);
        debug_assert_eq!(root_idx, 0);

        Ok(Self { specs, nodes, size })
    }

    pub fn is_empty(&self) -> bool {
        self.size == 0
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub enum Gate {
    AttrEq { attr: String, value: GateValue },
    AttrContains { attr: String, value: GateValue },
    Pred(String),
}

impl Gate {
    pub fn sort_key(&self) -> GateSortKey {
        match self {
            Gate::AttrEq { attr, value } => (
                0,
                attr.clone(),
                value.type_name().to_string(),
                value.sort_repr(),
            ),
            Gate::AttrContains { attr, value } => (
                1,
                attr.clone(),
                value.type_name().to_string(),
                value.sort_repr(),
            ),
            Gate::Pred(name) => (2, name.clone(), String::new(), String::new()),
        }
    }
}

pub trait GateContext {
    fn get_attr(&self, attr: &str) -> Option<GateValue>;
    fn eval_predicate(&self, name: &str) -> Result<bool, GateError>;
}

#[derive(Clone, Debug)]
struct NativeClusterMaps {
    attr_eq: Vec<(String, HashMap<GateValue, usize>)>,
    attr_contains: Vec<(String, HashMap<GateValue, usize>, Vec<(GateValue, usize)>)>,
}

#[derive(Clone, Debug)]
pub struct GateFilter<P> {
    plan: GatePlan,
    values: Vec<GateValue>,
    payloads: Vec<P>,
    node_maps: Vec<NativeClusterMaps>,
}

impl<P> GateFilter<P> {
    pub fn build<I, G>(items: I) -> Self
    where
        I: IntoIterator<Item = (G, P)>,
        G: IntoIterator<Item = Gate>,
    {
        let mut gate_ids: HashMap<Gate, GateId> = HashMap::new();
        let mut specs: Vec<GateSpec> = Vec::new();
        let mut values: Vec<GateValue> = Vec::new();
        let mut payloads: Vec<P> = Vec::new();
        let mut encoded_items: Vec<(Vec<GateId>, u32)> = Vec::new();

        for (gates, payload) in items {
            let payload_id = payloads.len() as u32;
            payloads.push(payload);
            let mut gids = Vec::new();
            for gate in gates {
                let gid = if let Some(&existing) = gate_ids.get(&gate) {
                    existing
                } else {
                    let next_gid = specs.len() as GateId;
                    let sort_key = gate.sort_key();
                    let spec = match &gate {
                        Gate::AttrEq { attr, value } => {
                            let val_id = values.len() as u32;
                            values.push(value.clone());
                            GateSpec::AttrEq {
                                attr: attr.clone(),
                                val_id,
                                sort_key,
                            }
                        }
                        Gate::AttrContains { attr, value } => {
                            let val_id = values.len() as u32;
                            values.push(value.clone());
                            GateSpec::AttrContains {
                                attr: attr.clone(),
                                val_id,
                                sort_key,
                            }
                        }
                        Gate::Pred(name) => GateSpec::Pred {
                            name: name.clone(),
                            sort_key,
                        },
                    };
                    specs.push(spec);
                    gate_ids.insert(gate, next_gid);
                    next_gid
                };
                gids.push(gid);
            }
            encoded_items.push((gids, payload_id));
        }

        let plan = GatePlan::build(specs, encoded_items)
            .expect("locally assigned gate ids are always valid");

        let node_maps = plan
            .nodes
            .iter()
            .map(|node| {
                let attr_eq = node
                    .attr_eq_clusters
                    .iter()
                    .map(|(attr, entries)| {
                        let map = entries
                            .iter()
                            .map(|&(vid, child)| (values[vid as usize].clone(), child))
                            .collect();
                        (attr.clone(), map)
                    })
                    .collect();
                let attr_contains = node
                    .attr_contains_clusters
                    .iter()
                    .map(|(attr, entries)| {
                        let mut map = HashMap::with_capacity(entries.len());
                        let mut list = Vec::with_capacity(entries.len());
                        for &(vid, child) in entries {
                            let val = values[vid as usize].clone();
                            map.insert(val.clone(), child);
                            list.push((val, child));
                        }
                        (attr.clone(), map, list)
                    })
                    .collect();
                NativeClusterMaps {
                    attr_eq,
                    attr_contains,
                }
            })
            .collect();

        Self {
            plan,
            values,
            payloads,
            node_maps,
        }
    }

    pub fn len(&self) -> usize {
        self.plan.size
    }

    pub fn is_empty(&self) -> bool {
        self.plan.is_empty()
    }

    pub fn plan(&self) -> &GatePlan {
        &self.plan
    }

    pub fn match_ctx(&self, ctx: &dyn GateContext) -> Result<Vec<&P>, GateError> {
        let mut attr_cache = HashMap::new();
        let mut pred_cache = HashMap::new();
        self.match_ctx_with_caches(ctx, &mut attr_cache, &mut pred_cache)
    }

    pub fn match_ctx_with_caches(
        &self,
        ctx: &dyn GateContext,
        attr_cache: &mut HashMap<String, Option<GateValue>>,
        pred_cache: &mut HashMap<String, bool>,
    ) -> Result<Vec<&P>, GateError> {
        if self.plan.is_empty() {
            return Ok(Vec::new());
        }

        let mut matched: Vec<&P> = Vec::new();
        let mut stack: Vec<usize> = vec![0];

        while let Some(node_idx) = stack.pop() {
            let node = &self.plan.nodes[node_idx];
            for &pid in &node.ready {
                matched.push(&self.payloads[pid as usize]);
            }

            for (rem, leaf_payloads) in &node.leaves {
                let mut all_ok = true;
                for &gid in rem {
                    let ok = match &self.plan.specs[gid as usize] {
                        GateSpec::AttrEq { attr, val_id, .. } => {
                            let actual = get_cached_attr(ctx, attr_cache, attr);
                            actual.as_ref() == Some(&self.values[*val_id as usize])
                        }
                        GateSpec::AttrContains { attr, val_id, .. } => {
                            let actual = get_cached_attr(ctx, attr_cache, attr);
                            actual
                                .as_ref()
                                .is_some_and(|v| v.contains_value(&self.values[*val_id as usize]))
                        }
                        GateSpec::Pred { name, .. } => get_cached_pred(ctx, pred_cache, name)?,
                    };
                    if !ok {
                        all_ok = false;
                        break;
                    }
                }
                if all_ok {
                    for &pid in leaf_payloads {
                        matched.push(&self.payloads[pid as usize]);
                    }
                }
            }

            let maps = &self.node_maps[node_idx];
            for (attr, vmap) in &maps.attr_eq {
                if let Some(val) = get_cached_attr(ctx, attr_cache, attr) {
                    if let Some(&child) = vmap.get(val) {
                        stack.push(child);
                    }
                }
            }

            for (attr, vmap, entries) in &maps.attr_contains {
                if let Some(box_val) = get_cached_attr(ctx, attr_cache, attr) {
                    match box_val {
                        GateValue::Tuple(items) if items.len() <= vmap.len() => {
                            let mut seen = HashSet::new();
                            for item in items {
                                if seen.insert(item) {
                                    if let Some(&child) = vmap.get(item) {
                                        stack.push(child);
                                    }
                                }
                            }
                        }
                        other => {
                            for (k, child) in entries {
                                if other.contains_value(k) {
                                    stack.push(*child);
                                }
                            }
                        }
                    }
                }
            }

            for (name, child) in &node.pred_clusters {
                if get_cached_pred(ctx, pred_cache, name)? {
                    stack.push(*child);
                }
            }
        }

        Ok(matched)
    }
}

fn get_cached_attr<'a>(
    ctx: &dyn GateContext,
    cache: &'a mut HashMap<String, Option<GateValue>>,
    attr: &str,
) -> &'a Option<GateValue> {
    if !cache.contains_key(attr) {
        let val = ctx.get_attr(attr);
        cache.insert(attr.to_string(), val);
    }
    cache.get(attr).expect("inserted above")
}

fn get_cached_pred(
    ctx: &dyn GateContext,
    cache: &mut HashMap<String, bool>,
    name: &str,
) -> Result<bool, GateError> {
    if let Some(&cached) = cache.get(name) {
        return Ok(cached);
    }
    let res = ctx.eval_predicate(name)?;
    cache.insert(name.to_string(), res);
    Ok(res)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    struct TestCtx {
        attrs: HashMap<String, GateValue>,
        preds: HashMap<String, bool>,
        attr_reads: RefCell<HashMap<String, usize>>,
        pred_reads: RefCell<Vec<String>>,
    }

    impl TestCtx {
        fn new() -> Self {
            Self {
                attrs: HashMap::new(),
                preds: HashMap::new(),
                attr_reads: RefCell::new(HashMap::new()),
                pred_reads: RefCell::new(Vec::new()),
            }
        }
    }

    impl GateContext for TestCtx {
        fn get_attr(&self, attr: &str) -> Option<GateValue> {
            *self
                .attr_reads
                .borrow_mut()
                .entry(attr.to_string())
                .or_insert(0) += 1;
            self.attrs.get(attr).cloned()
        }

        fn eval_predicate(&self, name: &str) -> Result<bool, GateError> {
            self.pred_reads.borrow_mut().push(name.to_string());
            self.preds
                .get(name)
                .copied()
                .ok_or_else(|| GateError::MissingPredicateEvaluator(name.to_string()))
        }
    }

    #[test]
    fn empty_and_ungated_filters() {
        let empty: GateFilter<&str> = GateFilter::build(Vec::<(Vec<Gate>, &str)>::new());
        assert!(empty.is_empty());
        assert_eq!(empty.len(), 0);
        let ctx = TestCtx::new();
        assert_eq!(empty.match_ctx(&ctx).unwrap(), Vec::<&&str>::new());
        assert!(ctx.attr_reads.borrow().is_empty());

        let gf = GateFilter::build(vec![(vec![], "a"), (vec![], "b")]);
        assert_eq!(gf.len(), 2);
        assert_eq!(gf.match_ctx(&ctx).unwrap(), vec![&"a", &"b"]);
    }

    #[test]
    fn duplicate_gate_sets_grouped_preserving_order() {
        let gates = vec![
            Gate::AttrEq {
                attr: "code".to_string(),
                value: GateValue::Int(7),
            },
            Gate::Pred("shared".to_string()),
        ];
        let items: Vec<(Vec<Gate>, usize)> = (0..25).map(|i| (gates.clone(), i)).collect();
        let gf = GateFilter::build(items);
        assert_eq!(gf.len(), 25);

        let mut ctx = TestCtx::new();
        ctx.attrs.insert("code".to_string(), GateValue::Int(7));
        ctx.preds.insert("shared".to_string(), true);

        let matched: Vec<usize> = gf.match_ctx(&ctx).unwrap().into_iter().copied().collect();
        assert_eq!(matched, (0..25).collect::<Vec<_>>());
        assert_eq!(*ctx.pred_reads.borrow(), vec!["shared".to_string()]);
    }

    #[test]
    fn clustering_above_threshold_prunes_predicates_and_memoizes() {
        let items: Vec<(Vec<Gate>, usize)> = (0..32)
            .map(|i| {
                (
                    vec![
                        Gate::AttrEq {
                            attr: "zone".to_string(),
                            value: GateValue::Str("TARGET".to_string()),
                        },
                        Gate::AttrContains {
                            attr: "flags".to_string(),
                            value: GateValue::Str(format!("f{i}")),
                        },
                        Gate::Pred(format!("p{i}")),
                    ],
                    i,
                )
            })
            .collect();
        let gf = GateFilter::build(items);

        let mut ctx = TestCtx::new();
        ctx.attrs
            .insert("zone".to_string(), GateValue::Str("OTHER".to_string()));
        ctx.attrs.insert(
            "flags".to_string(),
            GateValue::Tuple(vec![GateValue::Str("f0".to_string())]),
        );

        assert!(gf.match_ctx(&ctx).unwrap().is_empty());
        assert_eq!(ctx.attr_reads.borrow().get("zone"), Some(&1));
        assert!(ctx.pred_reads.borrow().is_empty());
    }

    #[test]
    fn common_pred_short_circuits_above_threshold() {
        let items: Vec<(Vec<Gate>, usize)> = (0..40)
            .map(|i| {
                (
                    vec![
                        Gate::Pred("gate_off".to_string()),
                        Gate::Pred(format!("leaf_{i}")),
                    ],
                    i,
                )
            })
            .collect();
        let gf = GateFilter::build(items);

        let mut ctx = TestCtx::new();
        ctx.preds.insert("gate_off".to_string(), false);
        assert!(gf.match_ctx(&ctx).unwrap().is_empty());
        assert_eq!(*ctx.pred_reads.borrow(), vec!["gate_off".to_string()]);
    }

    #[test]
    fn attr_contains_deduplicates_tuple_hits() {
        let items: Vec<(Vec<Gate>, usize)> = (0..25)
            .map(|i| {
                (
                    vec![Gate::AttrContains {
                        attr: "tags".to_string(),
                        value: GateValue::Str(format!("t{i}")),
                    }],
                    i,
                )
            })
            .collect();
        let gf = GateFilter::build(items);

        let mut ctx = TestCtx::new();
        ctx.attrs.insert(
            "tags".to_string(),
            GateValue::Tuple(vec![
                GateValue::Str("t3".to_string()),
                GateValue::Str("t3".to_string()),
                GateValue::Str("t10".to_string()),
            ]),
        );

        let mut hits: Vec<usize> = gf.match_ctx(&ctx).unwrap().into_iter().copied().collect();
        hits.sort_unstable();
        assert_eq!(hits, vec![3, 10]);
    }

    #[test]
    fn shared_caches_reuse_reads_across_filters() {
        let gf_a = GateFilter::build(vec![(
            vec![
                Gate::AttrEq {
                    attr: "zone".to_string(),
                    value: GateValue::Str("Z".to_string()),
                },
                Gate::Pred("ok".to_string()),
            ],
            "a",
        )]);
        let gf_b = GateFilter::build(vec![(
            vec![
                Gate::AttrEq {
                    attr: "zone".to_string(),
                    value: GateValue::Str("Z".to_string()),
                },
                Gate::AttrContains {
                    attr: "flags".to_string(),
                    value: GateValue::Str("x".to_string()),
                },
                Gate::Pred("ok".to_string()),
            ],
            "b",
        )]);

        let mut ctx = TestCtx::new();
        ctx.attrs
            .insert("zone".to_string(), GateValue::Str("Z".to_string()));
        ctx.attrs.insert(
            "flags".to_string(),
            GateValue::Tuple(vec![GateValue::Str("x".to_string())]),
        );
        ctx.preds.insert("ok".to_string(), true);

        let mut a_cache = HashMap::new();
        let mut p_cache = HashMap::new();
        assert_eq!(
            gf_a.match_ctx_with_caches(&ctx, &mut a_cache, &mut p_cache)
                .unwrap(),
            vec![&"a"]
        );
        assert_eq!(
            gf_b.match_ctx_with_caches(&ctx, &mut a_cache, &mut p_cache)
                .unwrap(),
            vec![&"b"]
        );
        assert_eq!(ctx.attr_reads.borrow().get("zone"), Some(&1));
        assert_eq!(ctx.attr_reads.borrow().get("flags"), Some(&1));
        assert_eq!(ctx.pred_reads.borrow().len(), 1);
    }

    #[test]
    fn invalid_gate_id_is_rejected() {
        let err = GatePlan::build(vec![], vec![(vec![0], 0)]).unwrap_err();
        assert_eq!(
            err,
            GateError::InvalidGateId {
                gate_id: 0,
                spec_count: 0
            }
        );
    }

    #[test]
    fn brute_force_parity_across_scales() {
        let zones = ["Z0", "Z1", "Z2", "Z3"];
        let flags = ["F0", "F1", "F2", "F3", "F4", "F5"];
        let preds = ["P0", "P1", "P2", "P3"];

        let mut seed: u64 = 0x5EED_CAFE_1234_5678;
        let mut next_u64 = || {
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            seed
        };

        for count in [10usize, 36, 90] {
            let mut items = Vec::with_capacity(count);
            for idx in 0..count {
                let mut gates = Vec::new();
                if next_u64() % 10 < 7 {
                    gates.push(Gate::AttrEq {
                        attr: "zone".to_string(),
                        value: GateValue::Str(zones[(next_u64() as usize) % zones.len()].to_string()),
                    });
                }
                if next_u64() % 10 < 5 {
                    gates.push(Gate::AttrEq {
                        attr: "phase".to_string(),
                        value: GateValue::Int((next_u64() % 3) as i64),
                    });
                }
                if next_u64() % 10 < 6 {
                    gates.push(Gate::AttrContains {
                        attr: "flags".to_string(),
                        value: GateValue::Str(flags[(next_u64() as usize) % flags.len()].to_string()),
                    });
                }
                if next_u64() % 10 < 5 {
                    gates.push(Gate::Pred(
                        preds[(next_u64() as usize) % preds.len()].to_string(),
                    ));
                }
                items.push((gates, idx));
            }
            let gf = GateFilter::build(items.clone());

            for _ in 0..25 {
                let mut ctx = TestCtx::new();
                ctx.attrs.insert(
                    "zone".to_string(),
                    GateValue::Str(zones[(next_u64() as usize) % zones.len()].to_string()),
                );
                ctx.attrs.insert("phase".to_string(), GateValue::Int((next_u64() % 3) as i64));
                let active_flags: Vec<GateValue> = flags
                    .iter()
                    .filter(|_| next_u64() % 3 == 0)
                    .map(|f| GateValue::Str((*f).to_string()))
                    .collect();
                ctx.attrs
                    .insert("flags".to_string(), GateValue::Tuple(active_flags));
                for p in &preds {
                    ctx.preds.insert((*p).to_string(), next_u64() % 2 == 0);
                }

                let mut expected: Vec<usize> = items
                    .iter()
                    .filter(|(gates, _)| {
                        gates.iter().all(|g| match g {
                            Gate::AttrEq { attr, value } => ctx.attrs.get(attr) == Some(value),
                            Gate::AttrContains { attr, value } => ctx
                                .attrs
                                .get(attr)
                                .is_some_and(|v| v.contains_value(value)),
                            Gate::Pred(name) => ctx.preds.get(name).copied().unwrap_or(false),
                        })
                    })
                    .map(|(_, idx)| *idx)
                    .collect();
                expected.sort_unstable();

                let mut actual: Vec<usize> =
                    gf.match_ctx(&ctx).unwrap().into_iter().copied().collect();
                actual.sort_unstable();
                assert_eq!(actual, expected);
            }
        }
    }
}

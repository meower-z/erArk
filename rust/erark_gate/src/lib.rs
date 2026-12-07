use std::collections::HashMap;
use std::fmt;

pub const LEAF_GROUP_THRESHOLD: usize = 16;

pub type GateId = u32;
pub type GateSortKey = (u8, String, String, String);

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum GateError {
    InvalidGateId { gate_id: GateId, spec_count: usize },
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
        }
    }
}

impl std::error::Error for GateError {}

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

#[cfg(test)]
mod tests {
    use super::*;

    fn eq_spec(attr: &str, val_id: u32, label: &str) -> GateSpec {
        GateSpec::AttrEq {
            attr: attr.to_string(),
            val_id,
            sort_key: (0, attr.to_string(), "str".to_string(), label.to_string()),
        }
    }

    fn in_spec(attr: &str, val_id: u32, label: &str) -> GateSpec {
        GateSpec::AttrContains {
            attr: attr.to_string(),
            val_id,
            sort_key: (1, attr.to_string(), "str".to_string(), label.to_string()),
        }
    }

    fn pred_spec(name: &str) -> GateSpec {
        GateSpec::Pred {
            name: name.to_string(),
            sort_key: (2, name.to_string(), String::new(), String::new()),
        }
    }

    #[test]
    fn empty_and_ungated_plan() {
        let empty = GatePlan::build(Vec::new(), std::iter::empty()).unwrap();
        assert!(empty.is_empty());
        assert_eq!(empty.size, 0);
        assert_eq!(empty.nodes.len(), 1);
        assert!(empty.nodes[0].ready.is_empty());

        let ungated = GatePlan::build(Vec::new(), vec![(vec![], 10), (vec![], 20)]).unwrap();
        assert_eq!(ungated.size, 2);
        assert_eq!(ungated.nodes[0].ready, vec![10, 20]);
    }

    #[test]
    fn invalid_gate_id_returns_error() {
        let err = GatePlan::build(vec![pred_spec("p0")], vec![(vec![3], 0)]).unwrap_err();
        assert_eq!(
            err,
            GateError::InvalidGateId {
                gate_id: 3,
                spec_count: 1
            }
        );
    }

    #[test]
    fn duplicate_gate_sets_merged_preserving_payload_order() {
        let specs = vec![eq_spec("zone", 0, "'A'"), pred_spec("shared")];
        let items: Vec<(Vec<GateId>, u32)> = (0..25)
            .map(|i| (vec![1, 0, 0], i))
            .collect();
        let plan = GatePlan::build(specs, items).unwrap();
        assert_eq!(plan.size, 25);
        assert_eq!(plan.nodes[0].leaves.len(), 1);
        assert_eq!(plan.nodes[0].leaves[0].0, vec![0, 1]);
        assert_eq!(plan.nodes[0].leaves[0].1, (0..25).collect::<Vec<u32>>());
    }

    #[test]
    fn clustering_activates_above_leaf_threshold_and_prioritizes_attrs() {
        let mut specs = vec![eq_spec("zone", 0, "'TARGET'")];
        for i in 0..24 {
            specs.push(in_spec("flags", i + 1, &format!("'f{i}'")));
            specs.push(pred_spec(&format!("p{i}")));
        }
        let items: Vec<(Vec<GateId>, u32)> = (0..24)
            .map(|i| (vec![0, (1 + 2 * i) as u32, (2 + 2 * i) as u32], i as u32))
            .collect();
        let plan = GatePlan::build(specs, items).unwrap();
        assert_eq!(plan.size, 24);
        assert!(plan.nodes[0].leaves.is_empty());
        assert_eq!(plan.nodes[0].attr_contains_clusters.len(), 1);
        assert_eq!(plan.nodes[0].attr_contains_clusters[0].0, "flags");
        assert!(plan.nodes[0].pred_clusters.is_empty());
    }

    #[test]
    fn pred_clusters_prioritize_high_frequency_coarse_gate() {
        let mut specs = vec![pred_spec("common_off")];
        for i in 0..30 {
            specs.push(pred_spec(&format!("leaf_{i}")));
        }
        let items: Vec<(Vec<GateId>, u32)> = (0..30)
            .map(|i| (vec![0, (i + 1) as u32], i as u32))
            .collect();
        let plan = GatePlan::build(specs, items).unwrap();
        assert_eq!(plan.nodes[0].pred_clusters.len(), 1);
        assert_eq!(plan.nodes[0].pred_clusters[0].0, "common_off");
    }
}

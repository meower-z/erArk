use std::collections::{HashMap, HashSet};
use std::error::Error;
use std::fmt;

use graph::{EdgeTarget, GraphError, dijkstra_shortest_paths};

pub const PLUGIN_ID: &str = "walking_movement";
pub const DESTINATION_KEY: &str = "walking_movement.destination";
pub const WALK_ACTION_ID: &str = "walking_movement.walk";
pub const CHECK_PASSABILITY_HOOK: &str = "walking_movement.CheckPassability";
pub const SHOULD_HAND_TO_DECIDER_HOOK: &str = "walking_movement.ShouldHandToDecider";
pub const DEFAULT_HOP_DURATION: i64 = 1;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum RoutingError {
    EmptyLocationId,
    DuplicateLocation(String),
    DuplicateEdge { from: String, to: String },
    MissingNeighbor(String),
    NonPositiveWeight { from: String, to: String, weight: i64 },
    Overflow,
    UnknownEdge { from: String, to: String },
}

impl fmt::Display for RoutingError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            RoutingError::EmptyLocationId => write!(f, "location id must be a non-empty string"),
            RoutingError::DuplicateLocation(name) => {
                write!(f, "duplicate location id: {name}")
            }
            RoutingError::DuplicateEdge { from, to } => {
                write!(f, "duplicate directed edge: {from} -> {to}")
            }
            RoutingError::MissingNeighbor(name) => write!(f, "{name}"),
            RoutingError::NonPositiveWeight { from, to, weight } => {
                write!(
                    f,
                    "edge weight must be a positive integer (got {weight} for {from} -> {to})"
                )
            }
            RoutingError::Overflow => write!(f, "path distance overflowed i64"),
            RoutingError::UnknownEdge { from, to } => {
                write!(f, "no direct edge from {from} to {to}")
            }
        }
    }
}

impl Error for RoutingError {}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RoutingTable {
    version: u64,
    nodes: Vec<String>,
    node_index: HashMap<String, usize>,
    sorted_edges: Vec<Vec<(usize, i64)>>,
    edge_weights: HashMap<(usize, usize), i64>,
    distances: Vec<Option<i64>>,
    next_hops: Vec<Option<usize>>,
}

impl RoutingTable {
    pub fn from_adjacency<N, E>(
        adjacency: &[(N, Vec<(E, i64)>)],
        version: u64,
    ) -> Result<Self, RoutingError>
    where
        N: AsRef<str>,
        E: AsRef<str>,
    {
        let mut seen_nodes: HashSet<&str> = HashSet::with_capacity(adjacency.len());
        let mut nodes: Vec<String> = Vec::with_capacity(adjacency.len());
        for (node_name, _) in adjacency {
            let name = node_name.as_ref();
            if name.is_empty() {
                return Err(RoutingError::EmptyLocationId);
            }
            if !seen_nodes.insert(name) {
                return Err(RoutingError::DuplicateLocation(name.to_string()));
            }
            nodes.push(name.to_string());
        }
        nodes.sort();

        let n = nodes.len();
        let mut node_index: HashMap<String, usize> = HashMap::with_capacity(n);
        for (idx, name) in nodes.iter().enumerate() {
            node_index.insert(name.clone(), idx);
        }

        let mut sorted_edges: Vec<Vec<(usize, i64)>> = vec![Vec::new(); n];
        let mut graph_adj: Vec<Vec<(EdgeTarget, i64)>> = vec![Vec::new(); n];
        let mut edge_weights: HashMap<(usize, usize), i64> = HashMap::new();

        for (from_name, neighbors) in adjacency {
            let from_str = from_name.as_ref();
            let from_idx = node_index[from_str];
            let mut local_edges: Vec<(usize, i64)> = Vec::with_capacity(neighbors.len());
            for (to_name, weight) in neighbors {
                let to_str = to_name.as_ref();
                if to_str.is_empty() {
                    return Err(RoutingError::EmptyLocationId);
                }
                if *weight <= 0 {
                    return Err(RoutingError::NonPositiveWeight {
                        from: from_str.to_string(),
                        to: to_str.to_string(),
                        weight: *weight,
                    });
                }
                let Some(&to_idx) = node_index.get(to_str) else {
                    return Err(RoutingError::MissingNeighbor(to_str.to_string()));
                };
                if edge_weights.insert((from_idx, to_idx), *weight).is_some() {
                    return Err(RoutingError::DuplicateEdge {
                        from: from_str.to_string(),
                        to: to_str.to_string(),
                    });
                }
                local_edges.push((to_idx, *weight));
            }
            local_edges.sort_unstable_by_key(|&(to_idx, _)| to_idx);
            graph_adj[from_idx] = local_edges
                .iter()
                .map(|&(to_idx, w)| (EdgeTarget::Node(to_idx), w))
                .collect();
            sorted_edges[from_idx] = local_edges;
        }

        let mut distances: Vec<Option<i64>> = vec![None; n * n];
        for src_idx in 0..n {
            let paths = dijkstra_shortest_paths(&nodes, &graph_adj, src_idx).map_err(|err| {
                match err {
                    GraphError::MissingNeighbor(name) => RoutingError::MissingNeighbor(name),
                    GraphError::Overflow => RoutingError::Overflow,
                    GraphError::NegativeWeight => RoutingError::NonPositiveWeight {
                        from: nodes[src_idx].clone(),
                        to: String::new(),
                        weight: -1,
                    },
                    GraphError::StartNotFound | GraphError::InvalidGraph => {
                        unreachable!("validated internal adjacency representation")
                    }
                }
            })?;
            let row_offset = src_idx * n;
            for (dst_idx, path_res) in paths.into_iter().enumerate() {
                distances[row_offset + dst_idx] = path_res.distance;
            }
        }

        let mut next_hops: Vec<Option<usize>> = vec![None; n * n];
        for u in 0..n {
            let row_offset = u * n;
            for v in 0..n {
                if u == v {
                    continue;
                }
                let Some(dist_uv) = distances[row_offset + v] else {
                    continue;
                };
                for &(w, weight_uw) in &sorted_edges[u] {
                    if let Some(dist_wv) = distances[w * n + v] {
                        if weight_uw.checked_add(dist_wv) == Some(dist_uv) {
                            next_hops[row_offset + v] = Some(w);
                            break;
                        }
                    }
                }
            }
        }

        Ok(Self {
            version,
            nodes,
            node_index,
            sorted_edges,
            edge_weights,
            distances,
            next_hops,
        })
    }

    pub fn version(&self) -> u64 {
        self.version
    }

    pub fn node_count(&self) -> usize {
        self.nodes.len()
    }

    pub fn edge_count(&self) -> usize {
        self.edge_weights.len()
    }

    pub fn locations(&self) -> &[String] {
        &self.nodes
    }

    pub fn has_location(&self, loc: &str) -> bool {
        self.node_index.contains_key(loc)
    }

    pub fn has_edge(&self, from_loc: &str, next_loc: &str) -> bool {
        let (Some(&u), Some(&v)) = (self.node_index.get(from_loc), self.node_index.get(next_loc))
        else {
            return false;
        };
        self.edge_weights.contains_key(&(u, v))
    }

    pub fn neighbors(&self, loc: &str) -> Vec<&str> {
        let Some(&u) = self.node_index.get(loc) else {
            return Vec::new();
        };
        self.sorted_edges[u]
            .iter()
            .map(|&(v, _)| self.nodes[v].as_str())
            .collect()
    }

    pub fn next_hop(&self, from_loc: &str, to_loc: &str) -> Option<&str> {
        let u = *self.node_index.get(from_loc)?;
        let v = *self.node_index.get(to_loc)?;
        let hop = self.next_hops[u * self.nodes.len() + v]?;
        Some(self.nodes[hop].as_str())
    }

    pub fn hop_duration(&self, from_loc: &str, next_loc: &str) -> Result<i64, RoutingError> {
        let (Some(&u), Some(&v)) = (self.node_index.get(from_loc), self.node_index.get(next_loc))
        else {
            return Err(RoutingError::UnknownEdge {
                from: from_loc.to_string(),
                to: next_loc.to_string(),
            });
        };
        self.edge_weights
            .get(&(u, v))
            .copied()
            .ok_or_else(|| RoutingError::UnknownEdge {
                from: from_loc.to_string(),
                to: next_loc.to_string(),
            })
    }

    pub fn total_distance(&self, from_loc: &str, to_loc: &str) -> Option<i64> {
        let u = *self.node_index.get(from_loc)?;
        let v = *self.node_index.get(to_loc)?;
        self.distances[u * self.nodes.len() + v]
    }

    pub fn route(&self, from_loc: &str, to_loc: &str) -> Option<Vec<&str>> {
        let n = self.nodes.len();
        let u = *self.node_index.get(from_loc)?;
        let v = *self.node_index.get(to_loc)?;
        if u == v {
            return Some(Vec::new());
        }
        self.distances[u * n + v]?;
        let mut hops = Vec::new();
        let mut cur = u;
        while cur != v {
            let nxt = self.next_hops[cur * n + v]?;
            hops.push(self.nodes[nxt].as_str());
            cur = nxt;
        }
        Some(hops)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn computes_all_pairs_with_deterministic_lexicographical_tie_breaking() {
        let adj = vec![
            ("D", vec![]),
            ("C", vec![("D", 3)]),
            ("B", vec![("D", 2)]),
            ("A", vec![("C", 1), ("B", 2)]),
        ];
        let table = RoutingTable::from_adjacency(&adj, 7).unwrap();
        assert_eq!(table.version(), 7);
        assert_eq!(table.node_count(), 4);
        assert_eq!(table.edge_count(), 4);
        assert_eq!(table.locations(), &["A", "B", "C", "D"]);

        assert_eq!(table.total_distance("A", "A"), Some(0));
        assert_eq!(table.next_hop("A", "A"), None);
        assert_eq!(table.route("A", "A"), Some(vec![]));

        assert_eq!(table.total_distance("A", "D"), Some(4));
        assert_eq!(table.next_hop("A", "D"), Some("B"));
        assert_eq!(table.route("A", "D"), Some(vec!["B", "D"]));
        assert_eq!(table.hop_duration("A", "B"), Ok(2));
        assert_eq!(table.hop_duration("B", "D"), Ok(2));
        assert_eq!(table.hop_duration("A", "C"), Ok(1));

        assert_eq!(table.total_distance("D", "A"), None);
        assert_eq!(table.next_hop("D", "A"), None);
        assert_eq!(table.route("D", "A"), None);
    }

    #[test]
    fn tie_breaks_at_every_hop_independent_of_input_order() {
        let adj_a = vec![
            ("A", vec![("B", 1)]),
            ("B", vec![("E", 1), ("D", 2)]),
            ("D", vec![("F", 1)]),
            ("E", vec![("F", 2)]),
            ("F", vec![]),
        ];
        let adj_b = vec![
            ("F", vec![]),
            ("E", vec![("F", 2)]),
            ("D", vec![("F", 1)]),
            ("B", vec![("D", 2), ("E", 1)]),
            ("A", vec![("B", 1)]),
        ];
        let t_a = RoutingTable::from_adjacency(&adj_a, 1).unwrap();
        let t_b = RoutingTable::from_adjacency(&adj_b, 1).unwrap();
        assert_eq!(t_a, t_b);
        assert_eq!(t_a.total_distance("A", "F"), Some(4));
        assert_eq!(t_a.route("A", "F"), Some(vec!["B", "D", "F"]));
        assert_eq!(t_a.next_hop("B", "F"), Some("D"));
        assert_eq!(t_a.neighbors("B"), vec!["D", "E"]);
    }

    #[test]
    fn handles_asymmetric_directed_edges_self_loops_and_unknown_nodes() {
        let adj = vec![
            ("hall", vec![("lab", 1), ("hall", 5)]),
            ("lab", vec![("hall", 4), ("dorm", 2)]),
            ("dorm", vec![]),
            ("island", vec![]),
        ];
        let table = RoutingTable::from_adjacency(&adj, 2).unwrap();
        assert_eq!(table.total_distance("hall", "dorm"), Some(3));
        assert_eq!(table.route("hall", "dorm"), Some(vec!["lab", "dorm"]));
        assert_eq!(table.total_distance("lab", "hall"), Some(4));
        assert_eq!(table.total_distance("hall", "hall"), Some(0));
        assert_eq!(table.next_hop("hall", "hall"), None);
        assert_eq!(table.hop_duration("hall", "hall"), Ok(5));
        assert!(table.has_edge("hall", "lab"));
        assert!(!table.has_edge("hall", "dorm"));
        assert_eq!(
            table.hop_duration("hall", "dorm"),
            Err(RoutingError::UnknownEdge {
                from: "hall".to_string(),
                to: "dorm".to_string(),
            })
        );
        assert_eq!(table.total_distance("hall", "island"), None);
        assert_eq!(table.next_hop("hall", "island"), None);
        assert_eq!(table.route("hall", "island"), None);
        assert_eq!(table.total_distance("ghost", "ghost"), None);
        assert!(!table.has_location("ghost"));
    }

    #[test]
    fn validates_errors_and_empty_graph() {
        let empty: Vec<(&str, Vec<(&str, i64)>)> = Vec::new();
        let empty_tbl = RoutingTable::from_adjacency(&empty, 1).unwrap();
        assert_eq!(empty_tbl.node_count(), 0);
        assert_eq!(empty_tbl.edge_count(), 0);
        assert_eq!(empty_tbl.next_hop("A", "B"), None);
        assert_eq!(empty_tbl.total_distance("A", "A"), None);

        assert_eq!(
            RoutingTable::from_adjacency(&[("", Vec::<(&str, i64)>::new())], 1),
            Err(RoutingError::EmptyLocationId)
        );
        assert_eq!(
            RoutingTable::from_adjacency::<&str, &str>(
                &[("A", vec![]), ("A", vec![])],
                1
            ),
            Err(RoutingError::DuplicateLocation("A".to_string()))
        );
        assert_eq!(
            RoutingTable::from_adjacency(&[("A", vec![("NOPE", 1)])], 1),
            Err(RoutingError::MissingNeighbor("NOPE".to_string()))
        );
        assert_eq!(
            RoutingTable::from_adjacency(&[("A", vec![("B", 0)]), ("B", vec![])], 1),
            Err(RoutingError::NonPositiveWeight {
                from: "A".to_string(),
                to: "B".to_string(),
                weight: 0,
            })
        );
        assert_eq!(
            RoutingTable::from_adjacency(&[("A", vec![("B", -3)]), ("B", vec![])], 1),
            Err(RoutingError::NonPositiveWeight {
                from: "A".to_string(),
                to: "B".to_string(),
                weight: -3,
            })
        );
        assert_eq!(
            RoutingTable::from_adjacency(
                &[("A", vec![("B", 1), ("B", 2)]), ("B", vec![])],
                1
            ),
            Err(RoutingError::DuplicateEdge {
                from: "A".to_string(),
                to: "B".to_string(),
            })
        );
        assert_eq!(
            RoutingTable::from_adjacency(
                &[
                    ("A", vec![("B", i64::MAX)]),
                    ("B", vec![("C", 1)]),
                    ("C", vec![]),
                ],
                1
            ),
            Err(RoutingError::Overflow)
        );
    }
}

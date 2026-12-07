use std::cmp::Ordering;
use std::collections::BinaryHeap;
use std::error::Error;
use std::fmt;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum MapError {
    StartNotFound,
    InvalidGraph,
    MissingNeighbor(String),
    NegativeWeight,
    Overflow,
}

impl fmt::Display for MapError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            MapError::StartNotFound => write!(f, "start node index out of bounds"),
            MapError::InvalidGraph => write!(f, "adjacency list length does not match node count"),
            MapError::MissingNeighbor(name) => write!(f, "{name}"),
            MapError::NegativeWeight => write!(f, "edge weight must be non-negative"),
            MapError::Overflow => write!(f, "path distance overflowed i64"),
        }
    }
}

impl Error for MapError {}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum EdgeTarget {
    Node(usize),
    Missing(String),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PathResult {
    pub node_id: String,
    pub distance: Option<i64>,
    pub path: Vec<String>,
    pub path_times: Vec<i64>,
}

#[derive(Eq, PartialEq)]
struct HeapState<'a> {
    distance: i64,
    node_id: &'a str,
    idx: usize,
}

impl<'a> Ord for HeapState<'a> {
    fn cmp(&self, other: &Self) -> Ordering {
        other
            .distance
            .cmp(&self.distance)
            .then_with(|| other.node_id.cmp(self.node_id))
            .then_with(|| other.idx.cmp(&self.idx))
    }
}

impl<'a> PartialOrd for HeapState<'a> {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

pub fn dijkstra_shortest_paths(
    nodes: &[String],
    adjacency: &[Vec<(EdgeTarget, i64)>],
    start_idx: usize,
) -> Result<Vec<PathResult>, MapError> {
    let n = nodes.len();
    if start_idx >= n {
        return Err(MapError::StartNotFound);
    }
    if adjacency.len() != n {
        return Err(MapError::InvalidGraph);
    }

    let mut distances: Vec<Option<i64>> = vec![None; n];
    let mut previous: Vec<Option<usize>> = vec![None; n];
    let mut prev_edge_weight: Vec<Option<i64>> = vec![None; n];
    let mut heap: BinaryHeap<HeapState<'_>> = BinaryHeap::new();

    distances[start_idx] = Some(0);
    heap.push(HeapState {
        distance: 0,
        node_id: nodes[start_idx].as_str(),
        idx: start_idx,
    });

    while let Some(HeapState {
        distance: current_distance,
        idx: current_idx,
        ..
    }) = heap.pop()
    {
        if distances[current_idx].is_some_and(|best| current_distance > best) {
            continue;
        }
        for (target, weight) in &adjacency[current_idx] {
            if *weight < 0 {
                return Err(MapError::NegativeWeight);
            }
            let neighbor = match target {
                EdgeTarget::Node(idx) if *idx < n => *idx,
                EdgeTarget::Node(_) => return Err(MapError::InvalidGraph),
                EdgeTarget::Missing(name) => return Err(MapError::MissingNeighbor(name.clone())),
            };
            let Some(next_distance) = current_distance.checked_add(*weight) else {
                return Err(MapError::Overflow);
            };
            let is_shorter = match distances[neighbor] {
                None => true,
                Some(best) => next_distance < best,
            };
            if is_shorter {
                distances[neighbor] = Some(next_distance);
                previous[neighbor] = Some(current_idx);
                prev_edge_weight[neighbor] = Some(*weight);
                heap.push(HeapState {
                    distance: next_distance,
                    node_id: nodes[neighbor].as_str(),
                    idx: neighbor,
                });
            }
        }
    }

    let mut results = Vec::with_capacity(n);
    for vertex_idx in 0..n {
        let mut path = Vec::new();
        let mut path_times = vec![0i64];
        let mut current = Some(vertex_idx);
        while let Some(v) = current {
            path.push(nodes[v].clone());
            if let Some(prev) = previous[v] {
                let w = prev_edge_weight[v].expect("edge weight recorded with predecessor");
                path_times.push(w);
                current = Some(prev);
            } else {
                current = None;
            }
        }
        path.reverse();
        results.push(PathResult {
            node_id: nodes[vertex_idx].clone(),
            distance: distances[vertex_idx],
            path,
            path_times,
        });
    }
    Ok(results)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shortest_paths_reachable_unreachable_and_path_times_order() {
        let nodes = vec![
            "A".to_string(),
            "B".to_string(),
            "C".to_string(),
            "D".to_string(),
            "Z".to_string(),
        ];
        let adjacency = vec![
            vec![(EdgeTarget::Node(1), 2), (EdgeTarget::Node(2), 10)],
            vec![(EdgeTarget::Node(2), 3), (EdgeTarget::Node(3), 5)],
            vec![(EdgeTarget::Node(3), 1)],
            vec![],
            vec![(EdgeTarget::Missing("ghost".to_string()), 4)],
        ];
        let res = dijkstra_shortest_paths(&nodes, &adjacency, 0).unwrap();
        assert_eq!(res[0].distance, Some(0));
        assert_eq!(res[0].path, vec!["A"]);
        assert_eq!(res[0].path_times, vec![0]);

        assert_eq!(res[3].distance, Some(6));
        assert_eq!(res[3].path, vec!["A", "B", "C", "D"]);
        assert_eq!(res[3].path_times, vec![0, 1, 3, 2]);

        assert_eq!(res[4].distance, None);
        assert_eq!(res[4].path, vec!["Z"]);
        assert_eq!(res[4].path_times, vec![0]);
    }

    #[test]
    fn reachable_missing_neighbor_and_negative_weight_return_errors() {
        let nodes = vec!["A".to_string(), "B".to_string()];
        let missing_adj = vec![
            vec![(EdgeTarget::Missing("NOPE".to_string()), 1)],
            vec![],
        ];
        assert_eq!(
            dijkstra_shortest_paths(&nodes, &missing_adj, 0),
            Err(MapError::MissingNeighbor("NOPE".to_string()))
        );

        let neg_adj = vec![vec![(EdgeTarget::Node(1), -1)], vec![]];
        assert_eq!(
            dijkstra_shortest_paths(&nodes, &neg_adj, 0),
            Err(MapError::NegativeWeight)
        );
    }

    #[test]
    fn checks_lexicographical_tie_breaking_and_overflow() {
        let nodes = vec!["A".to_string(), "B".to_string(), "C".to_string(), "D".to_string()];
        let adj = vec![
            vec![(EdgeTarget::Node(2), 5), (EdgeTarget::Node(1), 5)],
            vec![(EdgeTarget::Node(3), 1)],
            vec![(EdgeTarget::Node(3), 1)],
            vec![],
        ];
        let res = dijkstra_shortest_paths(&nodes, &adj, 0).unwrap();
        assert_eq!(res[3].distance, Some(6));
        assert_eq!(res[3].path, vec!["A", "B", "D"]);

        let ovf_adj = vec![
            vec![(EdgeTarget::Node(1), i64::MAX)],
            vec![(EdgeTarget::Node(2), 1)],
            vec![],
            vec![],
        ];
        assert_eq!(
            dijkstra_shortest_paths(&nodes, &ovf_adj, 0),
            Err(MapError::Overflow)
        );
    }
}

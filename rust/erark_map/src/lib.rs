use std::cmp::Ordering;
use std::collections::{BTreeMap, BinaryHeap};
use std::error::Error;
use std::fmt;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MapError {
    StartNotFound,
    InvalidNeighbor,
    NegativeWeight,
    Overflow,
}

impl fmt::Display for MapError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            MapError::StartNotFound => write!(f, "start node index out of bounds"),
            MapError::InvalidNeighbor => write!(f, "neighbor index out of bounds"),
            MapError::NegativeWeight => write!(f, "edge weight must be non-negative"),
            MapError::Overflow => write!(f, "path distance overflowed i64"),
        }
    }
}

impl Error for MapError {}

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
    adjacency: &[Vec<(usize, i64)>],
    start_idx: usize,
) -> Result<Vec<PathResult>, MapError> {
    let n = nodes.len();
    if start_idx >= n {
        return Err(MapError::StartNotFound);
    }
    if adjacency.len() != n {
        return Err(MapError::InvalidNeighbor);
    }
    for edges in adjacency {
        for &(neighbor, weight) in edges {
            if neighbor >= n {
                return Err(MapError::InvalidNeighbor);
            }
            if weight < 0 {
                return Err(MapError::NegativeWeight);
            }
        }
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
        for &(neighbor, weight) in &adjacency[current_idx] {
            let Some(next_distance) = current_distance.checked_add(weight) else {
                return Err(MapError::Overflow);
            };
            let is_shorter = match distances[neighbor] {
                None => true,
                Some(best) => next_distance < best,
            };
            if is_shorter {
                distances[neighbor] = Some(next_distance);
                previous[neighbor] = Some(current_idx);
                prev_edge_weight[neighbor] = Some(weight);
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

pub fn hierarchical_next_hop(
    from_path: &str,
    to_path: &str,
    sep: &str,
) -> (Option<String>, usize, usize) {
    let from_parts: Vec<&str> = if sep.is_empty() {
        if from_path.is_empty() {
            Vec::new()
        } else {
            vec![from_path]
        }
    } else {
        from_path.split(sep).filter(|s| !s.is_empty()).collect()
    };
    let to_parts: Vec<&str> = if sep.is_empty() {
        if to_path.is_empty() {
            Vec::new()
        } else {
            vec![to_path]
        }
    } else {
        to_path.split(sep).filter(|s| !s.is_empty()).collect()
    };

    let lca = from_parts
        .iter()
        .zip(to_parts.iter())
        .take_while(|(a, b)| a == b)
        .count();
    let steps_up = from_parts.len() - lca;
    let steps_down = to_parts.len() - lca;
    let next_hop = if steps_up > 0 {
        Some(from_parts[..from_parts.len() - 1].join(sep))
    } else if steps_down > 0 {
        Some(to_parts[..=lca].join(sep))
    } else {
        None
    };
    (next_hop, steps_up, steps_down)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum OccupantOp {
    Remove,
    Add,
}

pub fn collapse_location_transitions(
    transitions: &[(i64, Option<String>, Option<String>)],
) -> Vec<(String, Vec<i64>, Vec<i64>)> {
    let mut per_loc: BTreeMap<String, BTreeMap<i64, OccupantOp>> = BTreeMap::new();
    for (occupant_id, old_loc, new_loc) in transitions {
        if old_loc == new_loc {
            if let Some(loc) = new_loc {
                per_loc
                    .entry(loc.clone())
                    .or_default()
                    .insert(*occupant_id, OccupantOp::Add);
            }
            continue;
        }
        if let Some(old) = old_loc {
            per_loc
                .entry(old.clone())
                .or_default()
                .insert(*occupant_id, OccupantOp::Remove);
        }
        if let Some(new) = new_loc {
            per_loc
                .entry(new.clone())
                .or_default()
                .insert(*occupant_id, OccupantOp::Add);
        }
    }

    let mut out = Vec::with_capacity(per_loc.len());
    for (loc, ops) in per_loc {
        let mut to_remove = Vec::new();
        let mut to_add = Vec::new();
        for (id, op) in ops {
            match op {
                OccupantOp::Remove => to_remove.push(id),
                OccupantOp::Add => to_add.push(id),
            }
        }
        out.push((loc, to_remove, to_add));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dijkstra_shortest_paths_and_times_match_contract() {
        let nodes = vec![
            "A".to_string(),
            "B".to_string(),
            "C".to_string(),
            "D".to_string(),
            "Z".to_string(),
        ];
        let adjacency = vec![
            vec![(1, 3), (2, 10)],
            vec![(2, 4), (3, 12)],
            vec![(3, 2)],
            vec![],
            vec![],
        ];
        let res = dijkstra_shortest_paths(&nodes, &adjacency, 0).unwrap();
        assert_eq!(res[0].distance, Some(0));
        assert_eq!(res[0].path, vec!["A"]);
        assert_eq!(res[0].path_times, vec![0]);

        assert_eq!(res[1].distance, Some(3));
        assert_eq!(res[1].path, vec!["A", "B"]);
        assert_eq!(res[1].path_times, vec![0, 3]);

        assert_eq!(res[2].distance, Some(7));
        assert_eq!(res[2].path, vec!["A", "B", "C"]);
        assert_eq!(res[2].path_times, vec![0, 4, 3]);

        assert_eq!(res[3].distance, Some(9));
        assert_eq!(res[3].path, vec!["A", "B", "C", "D"]);
        assert_eq!(res[3].path_times, vec![0, 2, 4, 3]);

        assert_eq!(res[4].distance, None);
        assert_eq!(res[4].path, vec!["Z"]);
        assert_eq!(res[4].path_times, vec![0]);
    }

    #[test]
    fn dijkstra_tie_breaking_uses_lexicographical_node_id() {
        let nodes = vec![
            "S".to_string(),
            "N2".to_string(),
            "N1".to_string(),
            "T".to_string(),
        ];
        let adjacency = vec![
            vec![(1, 5), (2, 5)],
            vec![(3, 5)],
            vec![(3, 5)],
            vec![],
        ];
        let res = dijkstra_shortest_paths(&nodes, &adjacency, 0).unwrap();
        assert_eq!(res[3].distance, Some(10));
        assert_eq!(res[3].path, vec!["S", "N1", "T"]);
        assert_eq!(res[3].path_times, vec![0, 5, 5]);
    }

    #[test]
    fn dijkstra_validates_errors() {
        let nodes = vec!["A".to_string(), "B".to_string()];
        assert_eq!(
            dijkstra_shortest_paths(&nodes, &[vec![], vec![]], 2),
            Err(MapError::StartNotFound)
        );
        assert_eq!(
            dijkstra_shortest_paths(&nodes, &[vec![(5, 1)], vec![]], 0),
            Err(MapError::InvalidNeighbor)
        );
        assert_eq!(
            dijkstra_shortest_paths(&nodes, &[vec![(1, -1)], vec![]], 0),
            Err(MapError::NegativeWeight)
        );
        assert_eq!(
            dijkstra_shortest_paths(&nodes, &[vec![(1, i64::MAX)], vec![(0, 1)]], 0),
            Err(MapError::Overflow)
        );
    }

    #[test]
    fn hierarchical_next_hop_covers_same_sibling_ancestor_descendant_and_disjoint() {
        assert_eq!(hierarchical_next_hop("A/B/C", "A/B/C", "/"), (None, 0, 0));
        assert_eq!(
            hierarchical_next_hop("A/B/C", "A/B/D", "/"),
            (Some("A/B".to_string()), 1, 1)
        );
        assert_eq!(
            hierarchical_next_hop("A/B", "A/B/D/E", "/"),
            (Some("A/B/D".to_string()), 0, 2)
        );
        assert_eq!(
            hierarchical_next_hop("A/B/C", "A", "/"),
            (Some("A/B".to_string()), 2, 0)
        );
        assert_eq!(
            hierarchical_next_hop("A/B", "X/Y", "/"),
            (Some("A".to_string()), 2, 2)
        );
        assert_eq!(
            hierarchical_next_hop("A", "X/Y", "/"),
            (Some("".to_string()), 1, 2)
        );
        assert_eq!(
            hierarchical_next_hop("", "X/Y", "/"),
            (Some("X".to_string()), 0, 2)
        );
        assert_eq!(
            hierarchical_next_hop("A\\B", "A\\C\\D", "\\"),
            (Some("A".to_string()), 1, 2)
        );
    }

    #[test]
    fn collapse_location_transitions_handles_self_ensure_and_last_write_wins() {
        let transitions = vec![
            (1, Some("A".to_string()), Some("B".to_string())),
            (1, Some("B".to_string()), Some("C".to_string())),
            (2, Some("B".to_string()), Some("B".to_string())),
            (3, Some("A".to_string()), None),
            (3, None, Some("A".to_string())),
            (4, None, Some("D".to_string())),
            (4, Some("D".to_string()), None),
            (5, None, None),
        ];
        let collapsed = collapse_location_transitions(&transitions);
        assert_eq!(
            collapsed,
            vec![
                ("A".to_string(), vec![1], vec![3]),
                ("B".to_string(), vec![1], vec![2]),
                ("C".to_string(), vec![], vec![1]),
                ("D".to_string(), vec![4], vec![]),
            ]
        );
    }
}

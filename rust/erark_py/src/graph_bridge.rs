use std::collections::HashMap;

use graph::{EdgeTarget, GraphError, dijkstra_shortest_paths as dijkstra_core};
use pyo3::exceptions::{PyKeyError, PyOverflowError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt};

type DijkstraRow = (String, Option<i64>, Vec<String>, Vec<i64>);

#[pyfunction]
pub(crate) fn dijkstra_shortest_paths(
    graph: &Bound<'_, PyDict>,
    start: &str,
) -> PyResult<Vec<DijkstraRow>> {
    let mut nodes: Vec<String> = Vec::with_capacity(graph.len());
    let mut index_map: HashMap<String, usize> = HashMap::with_capacity(graph.len());
    for (k, _) in graph.iter() {
        let name: String = k.extract()?;
        let idx = nodes.len();
        nodes.push(name.clone());
        index_map.insert(name, idx);
    }

    let Some(&start_idx) = index_map.get(start) else {
        return Err(PyKeyError::new_err(start.to_string()));
    };

    let mut adjacency: Vec<Vec<(EdgeTarget, i64)>> = Vec::with_capacity(nodes.len());
    for (_, v) in graph.iter() {
        let neighbors = v
            .downcast::<PyDict>()
            .map_err(|_| PyTypeError::new_err("graph adjacency entry must be a dict"))?;
        let mut edges = Vec::with_capacity(neighbors.len());
        for (nk, nw) in neighbors.iter() {
            let neighbor_name: String = nk.extract()?;
            if !nw.is_exact_instance_of::<PyInt>() {
                return Err(PyTypeError::new_err("edge weight must be an exact int"));
            }
            let weight: i64 = nw.extract()?;
            if weight < 0 {
                return Err(PyValueError::new_err("edge weight must be non-negative"));
            }
            let target = match index_map.get(&neighbor_name) {
                Some(&neighbor_idx) => EdgeTarget::Node(neighbor_idx),
                None => EdgeTarget::Missing(neighbor_name),
            };
            edges.push((target, weight));
        }
        adjacency.push(edges);
    }

    let results = dijkstra_core(&nodes, &adjacency, start_idx).map_err(|err| match err {
        GraphError::StartNotFound => PyKeyError::new_err(start.to_string()),
        GraphError::MissingNeighbor(name) => PyKeyError::new_err(name),
        GraphError::InvalidGraph | GraphError::NegativeWeight => {
            PyValueError::new_err(err.to_string())
        }
        GraphError::Overflow => PyOverflowError::new_err(err.to_string()),
    })?;

    Ok(results
        .into_iter()
        .map(|row| (row.node_id, row.distance, row.path, row.edge_weights))
        .collect())
}

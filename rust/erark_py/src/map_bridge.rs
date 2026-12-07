use std::collections::HashMap;

use erark_map::{
    MapError, collapse_location_transitions as collapse_transitions_core,
    dijkstra_shortest_paths as dijkstra_core, hierarchical_next_hop as next_hop_core,
};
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

    let mut adjacency: Vec<Vec<(usize, i64)>> = Vec::with_capacity(nodes.len());
    for (_, v) in graph.iter() {
        let neighbors = v.downcast::<PyDict>().map_err(|_| {
            PyTypeError::new_err("graph adjacency entry must be a dict")
        })?;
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
            let Some(&neighbor_idx) = index_map.get(&neighbor_name) else {
                return Err(PyKeyError::new_err(neighbor_name));
            };
            edges.push((neighbor_idx, weight));
        }
        adjacency.push(edges);
    }

    let results = dijkstra_core(&nodes, &adjacency, start_idx).map_err(|err| match err {
        MapError::StartNotFound => PyKeyError::new_err(start.to_string()),
        MapError::InvalidNeighbor => PyKeyError::new_err(err.to_string()),
        MapError::NegativeWeight => PyValueError::new_err(err.to_string()),
        MapError::Overflow => PyOverflowError::new_err(err.to_string()),
    })?;

    Ok(results
        .into_iter()
        .map(|row| (row.node_id, row.distance, row.path, row.path_times))
        .collect())
}

#[pyfunction]
#[pyo3(signature = (from_path, to_path, sep="/"))]
pub(crate) fn hierarchical_next_hop(
    from_path: &str,
    to_path: &str,
    sep: &str,
) -> PyResult<(Option<String>, usize, usize)> {
    if sep.is_empty() {
        return Err(PyValueError::new_err("empty separator"));
    }
    Ok(next_hop_core(from_path, to_path, sep))
}

#[pyfunction]
pub(crate) fn collapse_location_transitions(
    transitions: &Bound<'_, PyAny>,
) -> PyResult<Vec<(String, Vec<i64>, Vec<i64>)>> {
    let mut parsed: Vec<(i64, Option<String>, Option<String>)> = Vec::new();
    for item in transitions.try_iter()? {
        let entry = item?;
        let triple: (i64, Option<String>, Option<String>) = entry.extract()?;
        parsed.push(triple);
    }
    Ok(collapse_transitions_core(&parsed))
}

use pyo3::exceptions::{PyKeyError, PyOverflowError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyString, PyTuple};
use walking_movement::{
    CHECK_PASSABILITY_HOOK, DEFAULT_HOP_DURATION, DESTINATION_KEY, PLUGIN_ID, RoutingError,
    RoutingTable, SHOULD_HAND_TO_DECIDER_HOOK, WALK_ACTION_ID,
};

fn routing_err_to_py(err: RoutingError) -> PyErr {
    match err {
        RoutingError::MissingNeighbor(name) => PyKeyError::new_err(name),
        RoutingError::UnknownEdge { from, to } => PyKeyError::new_err((from, to)),
        RoutingError::Overflow => PyOverflowError::new_err(err.to_string()),
        RoutingError::EmptyLocationId
        | RoutingError::DuplicateLocation(_)
        | RoutingError::DuplicateEdge { .. }
        | RoutingError::NonPositiveWeight { .. } => PyValueError::new_err(err.to_string()),
    }
}

fn extract_str(obj: &Bound<'_, PyAny>, role: &str) -> PyResult<String> {
    if !obj.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(format!("{role} must be a str")));
    }
    obj.extract::<String>()
}

#[pyclass(name = "WalkingRoutingTable", frozen)]
pub(crate) struct PyWalkingRoutingTable {
    inner: RoutingTable,
}

#[pymethods]
impl PyWalkingRoutingTable {
    #[new]
    #[pyo3(signature = (adjacency, version=1))]
    fn new(adjacency: &Bound<'_, PyDict>, version: u64) -> PyResult<Self> {
        let mut entries: Vec<(String, Vec<(String, i64)>)> = Vec::with_capacity(adjacency.len());
        for (node_key, raw_neighbors) in adjacency.iter() {
            let from_name = extract_str(&node_key, "location id")?;
            let neighbors_dict = raw_neighbors
                .downcast::<PyDict>()
                .map_err(|_| PyTypeError::new_err("adjacency entry must be a dict"))?;
            let mut edges: Vec<(String, i64)> = Vec::with_capacity(neighbors_dict.len());
            for (nbr_key, raw_weight) in neighbors_dict.iter() {
                let to_name = extract_str(&nbr_key, "neighbor location id")?;
                if !raw_weight.is_exact_instance_of::<PyInt>() {
                    return Err(PyTypeError::new_err("edge weight must be an exact int"));
                }
                let weight: i64 = raw_weight.extract()?;
                edges.push((to_name, weight));
            }
            entries.push((from_name, edges));
        }
        let inner = RoutingTable::from_adjacency(&entries, version).map_err(routing_err_to_py)?;
        Ok(Self { inner })
    }

    #[getter]
    fn version(&self) -> u64 {
        self.inner.version()
    }

    #[getter]
    fn node_count(&self) -> usize {
        self.inner.node_count()
    }

    #[getter]
    fn edge_count(&self) -> usize {
        self.inner.edge_count()
    }

    fn locations(&self, py: Python<'_>) -> PyResult<Py<PyTuple>> {
        Ok(PyTuple::new(py, self.inner.locations())?.unbind())
    }

    fn has_location(&self, loc: &str) -> bool {
        self.inner.has_location(loc)
    }

    fn has_edge(&self, from_loc: &str, next_loc: &str) -> bool {
        self.inner.has_edge(from_loc, next_loc)
    }

    fn neighbors(&self, py: Python<'_>, loc: &str) -> PyResult<Py<PyTuple>> {
        let nbrs = self.inner.neighbors(loc);
        Ok(PyTuple::new(py, nbrs)?.unbind())
    }

    fn next_hop(&self, from_loc: &str, to_loc: &str) -> Option<&str> {
        self.inner.next_hop(from_loc, to_loc)
    }

    fn hop_duration(&self, from_loc: &str, next_loc: &str) -> PyResult<i64> {
        self.inner
            .hop_duration(from_loc, next_loc)
            .map_err(routing_err_to_py)
    }

    fn total_distance(&self, from_loc: &str, to_loc: &str) -> Option<i64> {
        self.inner.total_distance(from_loc, to_loc)
    }

    fn route(&self, py: Python<'_>, from_loc: &str, to_loc: &str) -> PyResult<Option<Py<PyTuple>>> {
        match self.inner.route(from_loc, to_loc) {
            Some(hops) => Ok(Some(PyTuple::new(py, hops)?.unbind())),
            None => Ok(None),
        }
    }
}

#[pyfunction]
pub(crate) fn walking_movement_plugin_info(py: Python<'_>) -> PyResult<Py<PyDict>> {
    let info = PyDict::new(py);
    info.set_item("plugin_id", PLUGIN_ID)?;
    info.set_item("destination_key", DESTINATION_KEY)?;
    info.set_item("walk_action_id", WALK_ACTION_ID)?;
    info.set_item("check_passability_hook", CHECK_PASSABILITY_HOOK)?;
    info.set_item("should_hand_to_decider_hook", SHOULD_HAND_TO_DECIDER_HOOK)?;
    info.set_item("default_hop_duration", DEFAULT_HOP_DURATION)?;
    info.set_item("backend", "rust")?;
    Ok(info.unbind())
}

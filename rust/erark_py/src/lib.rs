mod condition_filter_bridge;
mod graph_bridge;
mod sampling_bridge;
mod seasonal_calendar_bridge;

use std::collections::BTreeMap;

use pyo3::prelude::*;

use crate::condition_filter_bridge::PyRustConditionFilter;
use crate::graph_bridge::dijkstra_shortest_paths;
use crate::sampling_bridge::{PyRustSamplingRng, PyRustWeightedDistribution};
use crate::seasonal_calendar_bridge::PyRustSeasonalCalendar;

const ABI_VERSION: (u32, u32, u32) = (0, 33, 0);

#[pyfunction]
fn backend_info() -> BTreeMap<String, String> {
    let mut info = BTreeMap::new();
    info.insert("backend".to_string(), "rust".to_string());
    info.insert(
        "abi_version".to_string(),
        format!("{}.{}.{}", ABI_VERSION.0, ABI_VERSION.1, ABI_VERSION.2),
    );
    info.insert(
        "crate_version".to_string(),
        env!("CARGO_PKG_VERSION").to_string(),
    );
    info.insert("abi3".to_string(), "py312".to_string());
    info
}

#[pymodule]
fn _erark_rust(_py: Python<'_>, m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ABI_VERSION", ABI_VERSION)?;
    m.add_class::<PyRustConditionFilter>()?;
    m.add_class::<PyRustSamplingRng>()?;
    m.add_class::<PyRustWeightedDistribution>()?;
    m.add_class::<PyRustSeasonalCalendar>()?;
    m.add_function(wrap_pyfunction!(dijkstra_shortest_paths, m)?)?;
    m.add_function(wrap_pyfunction!(backend_info, m)?)?;
    Ok(())
}

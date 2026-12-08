use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyFloat, PyInt, PyList, PyTuple, PyType};
use sampling::{SamplingError, SamplingRng, WeightedDistribution};

fn sampling_err_to_py(err: SamplingError) -> PyErr {
    PyValueError::new_err(err.to_string())
}

fn extract_u64(obj: &Bound<'_, PyAny>, name: &str) -> PyResult<u64> {
    if obj.is_instance_of::<PyBool>() || !obj.is_instance_of::<PyInt>() {
        return Err(PyTypeError::new_err(format!("{name} must be an int")));
    }
    obj.extract::<u64>()
        .map_err(|_| PyValueError::new_err(format!("{name} must be in range [0, 2**64 - 1]")))
}

fn extract_i64(obj: &Bound<'_, PyAny>, name: &str) -> PyResult<i64> {
    if obj.is_instance_of::<PyBool>() || !obj.is_instance_of::<PyInt>() {
        return Err(PyTypeError::new_err(format!("{name} must be an int")));
    }
    obj.extract::<i64>()
        .map_err(|_| PyValueError::new_err(format!("{name} must be in range [-2**63, 2**63 - 1]")))
}

fn extract_real_f64(obj: &Bound<'_, PyAny>, name: &str) -> PyResult<f64> {
    if obj.is_instance_of::<PyBool>() {
        return Err(PyTypeError::new_err(format!(
            "{name} must be a real number"
        )));
    }
    if obj.is_instance_of::<PyFloat>() {
        return obj.extract::<f64>();
    }
    if obj.is_instance_of::<PyInt>() {
        return obj
            .extract::<f64>()
            .map_err(|_| PyValueError::new_err(format!("{name} must be finite")));
    }
    Err(PyTypeError::new_err(format!(
        "{name} must be a real number"
    )))
}

fn extract_weight(obj: &Bound<'_, PyAny>) -> PyResult<f64> {
    let w = extract_real_f64(obj, "weight")?;
    if !w.is_finite() {
        return Err(PyValueError::new_err("weight must be finite"));
    }
    if w < 0.0 {
        return Err(PyValueError::new_err("weight must be non-negative"));
    }
    Ok(w)
}

fn extract_weights(weights: &Bound<'_, PyAny>) -> PyResult<Vec<f64>> {
    if let Ok(list) = weights.downcast::<PyList>() {
        let mut out = Vec::with_capacity(list.len());
        for item in list.iter() {
            out.push(extract_weight(&item)?);
        }
        return Ok(out);
    }
    if let Ok(tup) = weights.downcast::<PyTuple>() {
        let mut out = Vec::with_capacity(tup.len());
        for item in tup.iter() {
            out.push(extract_weight(&item)?);
        }
        return Ok(out);
    }
    let mut out = Vec::new();
    for item in weights.try_iter()? {
        let item = item?;
        out.push(extract_weight(&item)?);
    }
    Ok(out)
}

#[pyclass(name = "RustSamplingRng")]
pub(crate) struct PyRustSamplingRng {
    inner: SamplingRng,
}

#[pymethods]
impl PyRustSamplingRng {
    #[new]
    fn new(seed: &Bound<'_, PyAny>) -> PyResult<Self> {
        let seed_u64 = extract_u64(seed, "seed")?;
        Ok(Self {
            inner: SamplingRng::from_seed(seed_u64),
        })
    }

    #[classmethod]
    fn from_state(_cls: &Bound<'_, PyType>, state: &Bound<'_, PyAny>) -> PyResult<Self> {
        let mut words = Vec::with_capacity(4);
        for item in state.try_iter()? {
            let item = item?;
            if words.len() == 4 {
                return Err(PyValueError::new_err(
                    "rng state must contain exactly 4 uint64 words",
                ));
            }
            words.push(extract_u64(&item, "state word")?);
        }
        if words.len() != 4 {
            return Err(PyValueError::new_err(
                "rng state must contain exactly 4 uint64 words",
            ));
        }
        let inner =
            SamplingRng::from_state([words[0], words[1], words[2], words[3]])
                .map_err(sampling_err_to_py)?;
        Ok(Self { inner })
    }

    #[getter]
    fn state(&self) -> (u64, u64, u64, u64) {
        let s = self.inner.state();
        (s[0], s[1], s[2], s[3])
    }

    fn copy(&self) -> Self {
        Self {
            inner: self.inner.clone(),
        }
    }

    fn next_u64(&mut self) -> u64 {
        self.inner.next_u64()
    }

    fn uniform_float(&mut self) -> f64 {
        self.inner.uniform_float()
    }

    fn rand_below(&mut self, bound: &Bound<'_, PyAny>) -> PyResult<u64> {
        let bound_u64 = extract_u64(bound, "bound")?;
        self.inner
            .rand_below(bound_u64)
            .map_err(sampling_err_to_py)
    }

    fn randint(&mut self, low: &Bound<'_, PyAny>, high: &Bound<'_, PyAny>) -> PyResult<i64> {
        let low_i64 = extract_i64(low, "low")?;
        let high_i64 = extract_i64(high, "high")?;
        self.inner
            .randint(low_i64, high_i64)
            .map_err(sampling_err_to_py)
    }

    fn choice_index(&mut self, count: &Bound<'_, PyAny>) -> PyResult<Option<u64>> {
        let count_u64 = extract_u64(count, "count")?;
        if count_u64 == 0 {
            return Ok(None);
        }
        let idx = self
            .inner
            .rand_below(count_u64)
            .map_err(sampling_err_to_py)?;
        Ok(Some(idx))
    }

    fn weighted_index(
        slf: &Bound<'_, Self>,
        weights: &Bound<'_, PyAny>,
    ) -> PyResult<Option<usize>> {
        let raw = extract_weights(weights)?;
        slf.borrow_mut()
            .inner
            .weighted_index(&raw)
            .map_err(sampling_err_to_py)
    }

    fn __repr__(&self) -> String {
        let s = self.inner.state();
        format!(
            "RustSamplingRng(state=({}, {}, {}, {}))",
            s[0], s[1], s[2], s[3]
        )
    }
}

#[pyclass(frozen, name = "RustWeightedDistribution")]
pub(crate) struct PyRustWeightedDistribution {
    inner: WeightedDistribution,
}

#[pymethods]
impl PyRustWeightedDistribution {
    #[new]
    fn new(weights: &Bound<'_, PyAny>) -> PyResult<Self> {
        let raw = extract_weights(weights)?;
        let inner = WeightedDistribution::new(&raw).map_err(sampling_err_to_py)?;
        Ok(Self { inner })
    }

    fn __len__(&self) -> usize {
        self.inner.len()
    }

    #[getter]
    fn total_weight(&self) -> f64 {
        self.inner.total_weight()
    }

    fn sample_index(&self, rng: &mut PyRustSamplingRng) -> Option<usize> {
        self.inner.sample_index(&mut rng.inner)
    }

    fn select_unit(&self, u: &Bound<'_, PyAny>) -> PyResult<Option<usize>> {
        let unit = extract_real_f64(u, "unit sample")?;
        self.inner.select_unit(unit).map_err(sampling_err_to_py)
    }

    fn __repr__(&self) -> String {
        format!(
            "RustWeightedDistribution(len={}, total_weight={})",
            self.inner.len(),
            self.inner.total_weight()
        )
    }
}

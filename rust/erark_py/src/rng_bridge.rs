use erark_vm::mt19937::{MT_N, MT_STATE_VERSION};
use erark_vm::{Mt19937, Mt19937State};
use pyo3::exceptions::{PyOverflowError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::GILOnceCell;
use pyo3::types::{PyBool, PyByteArray, PyBytes, PyFloat, PyInt, PyString, PyTuple};

struct RngPyRefs {
    int_from_bytes: Py<PyAny>,
    os_urandom: Py<PyAny>,
}

static RNG_PY_REFS: GILOnceCell<RngPyRefs> = GILOnceCell::new();

fn rng_py_refs(py: Python<'_>) -> PyResult<&'static RngPyRefs> {
    RNG_PY_REFS.get_or_try_init(py, || {
        let builtins = py.import("builtins")?;
        let int_cls = builtins.getattr("int")?;
        let int_from_bytes = int_cls.getattr("from_bytes")?.unbind();
        let os_urandom = py.import("os")?.getattr("urandom")?.unbind();
        Ok(RngPyRefs {
            int_from_bytes,
            os_urandom,
        })
    })
}

fn seed_v1_codepoints<I: Iterator<Item = u64>>(rng: &mut Mt19937, mut iter: I) {
    let mut x: u64 = 0;
    let mut len: u64 = 0;
    if let Some(first) = iter.next() {
        x = first.wrapping_shl(7);
        x = 1_000_003u64.wrapping_mul(x) ^ first;
        len = 1;
        for c in iter {
            x = 1_000_003u64.wrapping_mul(x) ^ c;
            len += 1;
        }
    }
    x ^= len;
    rng.seed_int(x as i128);
}

fn seed_from_py_int(rng: &mut Mt19937, obj: &Bound<'_, PyAny>) -> PyResult<()> {
    if let Ok(val) = obj.extract::<i128>() {
        rng.seed_int(val);
        return Ok(());
    }
    let abs_obj = obj.call_method0("__abs__")?;
    let bit_len: usize = abs_obj.call_method0("bit_length")?.extract()?;
    let byte_len = bit_len.div_ceil(8).max(1);
    let raw: Vec<u8> = abs_obj
        .call_method1("to_bytes", (byte_len, "little"))?
        .extract()?;
    let mut words = Vec::with_capacity(raw.len().div_ceil(4));
    for chunk in raw.chunks(4) {
        let mut buf = [0u8; 4];
        buf[..chunk.len()].copy_from_slice(chunk);
        words.push(u32::from_le_bytes(buf));
    }
    rng.seed_bigint_le_words(&words);
    Ok(())
}

fn seed_from_os_entropy(py: Python<'_>, rng: &mut Mt19937) -> PyResult<()> {
    let raw_obj = rng_py_refs(py)?
        .os_urandom
        .bind(py)
        .call1((MT_N * 4,))?;
    let raw_bytes = raw_obj.downcast::<PyBytes>()?.as_bytes();
    let mut words = [0u32; MT_N];
    for (dst, chunk) in words.iter_mut().zip(raw_bytes.chunks_exact(4)) {
        *dst = u32::from_ne_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]);
    }
    rng.seed_u32_slice(&words);
    Ok(())
}

#[pyclass(module = "Script.Kernel._erark_rust", name = "Mt19937Rng")]
pub(crate) struct PyMt19937Rng {
    pub(crate) inner: Mt19937,
}

#[pymethods]
impl PyMt19937Rng {
    #[new]
    #[pyo3(signature = (seed=None))]
    fn new(py: Python<'_>, seed: Option<&Bound<'_, PyAny>>) -> PyResult<Self> {
        let mut slf = Self {
            inner: Mt19937::default(),
        };
        slf.seed(py, seed, 2)?;
        Ok(slf)
    }

    fn random(&mut self) -> f64 {
        self.inner.random()
    }

    fn getrandbits(&mut self, py: Python<'_>, k: i64) -> PyResult<PyObject> {
        if k < 0 {
            return Err(PyValueError::new_err(
                "number of bits must be non-negative",
            ));
        }
        let bits = u32::try_from(k)
            .map_err(|_| PyOverflowError::new_err("bit count exceeds u32 range"))?;
        if bits <= 64 {
            let val = self
                .inner
                .getrandbits(bits)
                .map_err(|_| PyValueError::new_err("invalid bit count"))?;
            return Ok(val.into_pyobject(py)?.into_any().unbind());
        }
        let words = self.inner.getrandbits_words(bits);
        let mut raw = Vec::with_capacity(words.len() * 4);
        for word in words {
            raw.extend_from_slice(&word.to_le_bytes());
        }
        let py_bytes = PyBytes::new(py, &raw);
        let val = rng_py_refs(py)?
            .int_from_bytes
            .bind(py)
            .call1((py_bytes, "little"))?;
        Ok(val.unbind())
    }

    #[pyo3(signature = (a=None, version=2))]
    fn seed(
        &mut self,
        py: Python<'_>,
        a: Option<&Bound<'_, PyAny>>,
        version: i32,
    ) -> PyResult<()> {
        let Some(obj) = a else {
            return seed_from_os_entropy(py, &mut self.inner);
        };
        if obj.is_none() {
            return seed_from_os_entropy(py, &mut self.inner);
        }
        if version == 1 {
            if let Ok(s) = obj.downcast::<PyString>() {
                seed_v1_codepoints(&mut self.inner, s.to_str()?.chars().map(|c| c as u64));
                return Ok(());
            }
            if let Ok(b) = obj.downcast::<PyBytes>() {
                seed_v1_codepoints(
                    &mut self.inner,
                    b.as_bytes().iter().map(|&byte| byte as u64),
                );
                return Ok(());
            }
        } else if version == 2 {
            if let Ok(s) = obj.downcast::<PyString>() {
                self.inner.seed_str(s.to_str()?);
                return Ok(());
            }
            if let Ok(b) = obj.downcast::<PyBytes>() {
                self.inner.seed_bytes_sha512(b.as_bytes());
                return Ok(());
            }
            if let Ok(ba) = obj.downcast::<PyByteArray>() {
                let raw = ba.to_vec();
                self.inner.seed_bytes_sha512(&raw);
                return Ok(());
            }
        }
        if obj.is_exact_instance_of::<PyBool>() {
            let flag: bool = obj.extract()?;
            self.inner.seed_int(flag as i128);
            return Ok(());
        }
        if obj.is_instance_of::<PyInt>() {
            return seed_from_py_int(&mut self.inner, obj);
        }
        if obj.is_instance_of::<PyFloat>() {
            let h = obj.hash()? as usize;
            self.inner.seed_int(h as i128);
            return Ok(());
        }
        if obj.is_instance_of::<PyString>()
            || obj.is_instance_of::<PyBytes>()
            || obj.is_instance_of::<PyByteArray>()
        {
            let h = obj.hash()? as usize;
            self.inner.seed_int(h as i128);
            return Ok(());
        }
        Err(PyTypeError::new_err(
            "The only supported seed types are: None,\nint, float, str, bytes, and bytearray.",
        ))
    }

    fn getstate(&self, py: Python<'_>) -> PyResult<PyObject> {
        let st = self.inner.getstate();
        let mut raw_vec = Vec::with_capacity(MT_N + 1);
        for &word in &st.mt {
            raw_vec.push(word as u64);
        }
        raw_vec.push(st.index as u64);
        let internal = PyTuple::new(py, raw_vec)?;
        let out = PyTuple::new(
            py,
            [
                st.version.into_pyobject(py)?.into_any().unbind(),
                internal.into_any().unbind(),
                st.gauss_next.into_pyobject(py)?.into_any().unbind(),
            ],
        )?;
        Ok(out.into_any().unbind())
    }

    fn setstate(&mut self, state: &Bound<'_, PyAny>) -> PyResult<()> {
        let tup = state
            .downcast::<PyTuple>()
            .map_err(|_| PyTypeError::new_err("state must be a 3-tuple"))?;
        if tup.len() != 3 {
            return Err(PyValueError::new_err(format!(
                "state must be a 3-tuple, got length {}",
                tup.len()
            )));
        }
        let version: u32 = tup
            .get_item(0)?
            .extract()
            .map_err(|_| PyValueError::new_err("invalid state version"))?;
        if version != MT_STATE_VERSION {
            return Err(PyValueError::new_err(format!(
                "state with version {version} passed to Mt19937Rng.setstate() of version {MT_STATE_VERSION}"
            )));
        }
        let internal_any = tup.get_item(1)?;
        let internal = internal_any
            .downcast::<PyTuple>()
            .map_err(|_| PyTypeError::new_err("internal state must be a tuple"))?;
        if internal.len() != MT_N + 1 {
            return Err(PyValueError::new_err("state vector is the wrong size"));
        }
        let mut mt = [0u32; MT_N];
        for (i, slot) in mt.iter_mut().enumerate() {
            let item = internal.get_item(i)?;
            let word: i64 = item
                .extract()
                .map_err(|_| PyValueError::new_err("state vector element must be an int"))?;
            if word < 0 || word > u32::MAX as i64 {
                return Err(PyValueError::new_err("state vector element out of u32 range"));
            }
            *slot = word as u32;
        }
        let idx_raw: i64 = internal
            .get_item(MT_N)?
            .extract()
            .map_err(|_| PyValueError::new_err("invalid state"))?;
        if idx_raw < 0 || idx_raw > MT_N as i64 {
            return Err(PyValueError::new_err("invalid state"));
        }
        let gauss_item = tup.get_item(2)?;
        let gauss_next: Option<f64> = if gauss_item.is_none() {
            None
        } else {
            Some(gauss_item.extract()?)
        };
        self.inner
            .setstate(Mt19937State {
                version,
                mt,
                index: idx_raw as usize,
                gauss_next,
            })
            .map_err(|_| PyValueError::new_err("invalid state"))
    }

    #[getter]
    fn gauss_next(&self) -> Option<f64> {
        self.inner.gauss_next()
    }

    #[setter]
    fn set_gauss_next(&mut self, value: Option<f64>) {
        self.inner.set_gauss_next(value);
    }

    fn randbelow(&mut self, n: u64) -> PyResult<u64> {
        if n == 0 {
            return Err(PyValueError::new_err("n must be positive"));
        }
        self.inner
            .randbelow(n)
            .map_err(|_| PyValueError::new_err("randbelow failed"))
    }

    fn choices_index(&mut self, weights: Vec<f64>) -> PyResult<usize> {
        self.inner
            .choices_index(&weights)
            .map_err(|_| PyValueError::new_err("weights must be non-empty with positive finite total"))
    }
}

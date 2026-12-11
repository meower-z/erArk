use erark_vm::{
    FeedEvent, HostCallResult, Mt19937, ScalarUndo, VmEngine, VmHost, VmProgram, WorldSlicesMut,
    WorldView, YieldReason, LANE_CHAR_CELL, LANE_CHAR_STRUCT_PRESENT, LANE_GLOBAL_CELL,
    LANE_GLOBAL_STRUCT_PRESENT, SCOPE_CHARACTER, SCOPE_GLOBAL,
};
use pyo3::buffer::{Element, PyBuffer};
use pyo3::exceptions::{PyBufferError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PySlice, PyTuple};

use crate::rng_bridge::PyMt19937Rng;

const AUDIT_MEMO_ENV: &str = "ERARK_VM_AUDIT_MEMO";

fn env_truthy(name: &str) -> bool {
    match std::env::var(name) {
        Ok(val) => matches!(
            val.trim().to_ascii_lowercase().as_str(),
            "1" | "true" | "yes" | "on"
        ),
        Err(_) => false,
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct BufferMeta {
    abi_version: u32,
    layout_hash: u64,
    num_scale: i64,
    char_stride: usize,
    char_struct_count: usize,
    global_stride: usize,
    global_struct_count: usize,
    row_count: usize,
    row_limit: usize,
    capacity: usize,
    clock: i64,
    sub: i64,
    epoch: i64,
    roster_epoch: u64,
    feed_generation: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct BufferSnapshot {
    abi_version: u32,
    layout_hash: u64,
    num_scale: i64,
    char_stride: usize,
    char_struct_count: usize,
    global_stride: usize,
    global_struct_count: usize,
    row_limit: usize,
    capacity: usize,
    roster_epoch: u64,
    feed_generation: u64,
    ptrs: [usize; 9],
    lens: [usize; 9],
}

fn acquire_1d_buffer<T: Element>(
    obj: &Bound<'_, PyAny>,
    require_writable: bool,
    label: &str,
) -> PyResult<PyBuffer<T>> {
    let buf = PyBuffer::<T>::get(obj)?;
    if !buf.is_c_contiguous() {
        return Err(PyBufferError::new_err(format!(
            "{label} buffer must be C-contiguous"
        )));
    }
    if buf.dimensions() != 1 {
        return Err(PyBufferError::new_err(format!(
            "{label} buffer must be 1-dimensional"
        )));
    }
    if buf.item_size() != std::mem::size_of::<T>() {
        return Err(PyBufferError::new_err(format!(
            "{label} buffer itemsize mismatch"
        )));
    }
    if require_writable && buf.readonly() {
        return Err(PyBufferError::new_err(format!(
            "{label} buffer must be writable"
        )));
    }
    if buf.item_count() > 0 {
        let ptr = buf.buf_ptr();
        if ptr.is_null() {
            return Err(PyBufferError::new_err(format!(
                "{label} non-empty buffer has null data pointer"
            )));
        }
        let align = std::mem::align_of::<T>();
        if !(ptr as usize).is_multiple_of(align) {
            return Err(PyBufferError::new_err(format!(
                "{label} buffer pointer is not aligned to {align} bytes"
            )));
        }
    }
    Ok(buf)
}

fn buffer_byte_range<T: Element>(buf: &PyBuffer<T>, label: &str) -> PyResult<Option<(usize, usize)>> {
    let byte_len = buf.len_bytes();
    if byte_len == 0 {
        return Ok(None);
    }
    let start = buf.buf_ptr() as usize;
    let end = start.checked_add(byte_len).ok_or_else(|| {
        PyBufferError::new_err(format!(
            "{label} buffer byte range overflows address space"
        ))
    })?;
    Ok(Some((start, end)))
}

fn extract_col_to_struct(
    world: &Bound<'_, PyAny>,
    export: &Bound<'_, PyAny>,
    store_attr: &str,
    export_attr: &str,
    struct_count: usize,
) -> PyResult<Vec<i32>> {
    if struct_count == 0 {
        return Ok(Vec::new());
    }
    if let Ok(store) = world.getattr(store_attr) {
        if let Ok(mapping) = store.getattr("col_to_struct") {
            return mapping.extract::<Vec<i32>>();
        }
    }
    if let Ok(mapping) = export.getattr(export_attr) {
        return mapping.extract::<Vec<i32>>();
    }
    Ok(Vec::new())
}

fn buffer_as_slice<T: Element>(buf: &PyBuffer<T>) -> &[T] {
    let len = buf.item_count();
    if len == 0 {
        return &[];
    }
    let ptr = buf.buf_ptr() as *const T;
    assert!(
        !ptr.is_null() && (ptr as usize).is_multiple_of(std::mem::align_of::<T>()),
        "validated PyBuffer pointer invariant violated"
    );
    unsafe { std::slice::from_raw_parts(ptr, len) }
}

fn buffer_as_mut_slice<T: Element>(buf: &mut PyBuffer<T>) -> &mut [T] {
    assert!(
        !buf.readonly(),
        "attempted mutable slice over read-only PyBuffer"
    );
    let len = buf.item_count();
    if len == 0 {
        return &mut [];
    }
    let ptr = buf.buf_ptr() as *mut T;
    assert!(
        !ptr.is_null() && (ptr as usize).is_multiple_of(std::mem::align_of::<T>()),
        "validated mutable PyBuffer pointer invariant violated"
    );
    unsafe { std::slice::from_raw_parts_mut(ptr, len) }
}

fn invalid_world_view() -> WorldView<'static> {
    WorldView {
        abi_version: 0,
        layout_hash: 0,
        num_scale: 0,
        char_stride: 0,
        char_struct_count: 0,
        global_stride: 0,
        global_struct_count: 0,
        row_count: 0,
        row_limit: 0,
        capacity: 0,
        clock: 0,
        sub: 0,
        epoch: 0,
        roster_epoch: 0,
        feed_generation: 0,
        read_only: true,
        char_cells: &[],
        char_col_present: &[],
        char_struct_present: &[],
        char_col_to_struct: &[],
        global_cells: &[],
        global_col_present: &[],
        global_struct_present: &[],
        global_col_to_struct: &[],
        rank: &[],
        row_int_keys: &[],
        journal_feed: &[],
    }
}

struct BorrowedWorld<'py> {
    export: Bound<'py, PyAny>,
    meta: BufferMeta,
    char_col_to_struct: Vec<i32>,
    global_col_to_struct: Vec<i32>,
    char_cells: Option<PyBuffer<i64>>,
    char_col_present: Option<PyBuffer<u8>>,
    char_struct_present: Option<PyBuffer<u8>>,
    global_cells: Option<PyBuffer<i64>>,
    global_col_present: Option<PyBuffer<u8>>,
    global_struct_present: Option<PyBuffer<u8>>,
    rank: Option<PyBuffer<i64>>,
    row_int_keys: Option<PyBuffer<i64>>,
    journal_feed: Option<PyBuffer<i64>>,
}

impl Drop for BorrowedWorld<'_> {
    fn drop(&mut self) {
        self.char_cells = None;
        self.char_col_present = None;
        self.char_struct_present = None;
        self.global_cells = None;
        self.global_col_present = None;
        self.global_struct_present = None;
        self.rank = None;
        self.row_int_keys = None;
        self.journal_feed = None;
        let _ = self.export.call_method0("release");
    }
}

impl<'py> BorrowedWorld<'py> {
    fn acquire(py: Python<'py>, world: &Bound<'py, PyAny>, writable: bool) -> PyResult<Self> {
        let kwargs = PyDict::new(py);
        kwargs.set_item("writable", writable)?;
        let export = world.call_method("vm_buffer_export", (), Some(&kwargs))?;

        let mut borrowed = Self {
            export,
            meta: BufferMeta {
                abi_version: 0,
                layout_hash: 0,
                num_scale: 0,
                char_stride: 0,
                char_struct_count: 0,
                global_stride: 0,
                global_struct_count: 0,
                row_count: 0,
                row_limit: 0,
                capacity: 0,
                clock: 0,
                sub: 0,
                epoch: 0,
                roster_epoch: 0,
                feed_generation: 0,
            },
            char_col_to_struct: Vec::new(),
            global_col_to_struct: Vec::new(),
            char_cells: None,
            char_col_present: None,
            char_struct_present: None,
            global_cells: None,
            global_col_present: None,
            global_struct_present: None,
            rank: None,
            row_int_keys: None,
            journal_feed: None,
        };

        borrowed.meta = BufferMeta {
            abi_version: borrowed.export.getattr("abi_version")?.extract()?,
            layout_hash: borrowed.export.getattr("layout_hash")?.extract()?,
            num_scale: borrowed.export.getattr("num_scale")?.extract()?,
            char_stride: borrowed.export.getattr("char_stride")?.extract()?,
            char_struct_count: borrowed.export.getattr("char_struct_count")?.extract()?,
            global_stride: borrowed.export.getattr("global_stride")?.extract()?,
            global_struct_count: borrowed.export.getattr("global_struct_count")?.extract()?,
            row_count: borrowed.export.getattr("row_count")?.extract()?,
            row_limit: borrowed.export.getattr("row_limit")?.extract()?,
            capacity: borrowed.export.getattr("capacity")?.extract()?,
            clock: borrowed.export.getattr("clock")?.extract()?,
            sub: borrowed.export.getattr("sub")?.extract()?,
            epoch: borrowed.export.getattr("epoch")?.extract()?,
            roster_epoch: borrowed.export.getattr("roster_epoch")?.extract()?,
            feed_generation: borrowed.export.getattr("feed_generation")?.extract()?,
        };

        borrowed.char_col_to_struct = extract_col_to_struct(
            world,
            &borrowed.export,
            "_char_store",
            "char_col_to_struct",
            borrowed.meta.char_struct_count,
        )?;
        borrowed.global_col_to_struct = extract_col_to_struct(
            world,
            &borrowed.export,
            "_global_store",
            "global_col_to_struct",
            borrowed.meta.global_struct_count,
        )?;

        borrowed.char_cells = Some(acquire_1d_buffer::<i64>(
            &borrowed.export.getattr("char_cells")?,
            writable,
            "char_cells",
        )?);
        borrowed.char_col_present = Some(acquire_1d_buffer::<u8>(
            &borrowed.export.getattr("char_col_present")?,
            writable,
            "char_col_present",
        )?);
        borrowed.char_struct_present = Some(acquire_1d_buffer::<u8>(
            &borrowed.export.getattr("char_struct_present")?,
            writable,
            "char_struct_present",
        )?);
        borrowed.global_cells = Some(acquire_1d_buffer::<i64>(
            &borrowed.export.getattr("global_cells")?,
            writable,
            "global_cells",
        )?);
        borrowed.global_col_present = Some(acquire_1d_buffer::<u8>(
            &borrowed.export.getattr("global_col_present")?,
            writable,
            "global_col_present",
        )?);
        borrowed.global_struct_present = Some(acquire_1d_buffer::<u8>(
            &borrowed.export.getattr("global_struct_present")?,
            writable,
            "global_struct_present",
        )?);
        borrowed.rank = Some(acquire_1d_buffer::<i64>(
            &borrowed.export.getattr("rank")?,
            false,
            "rank",
        )?);
        borrowed.row_int_keys = Some(acquire_1d_buffer::<i64>(
            &borrowed.export.getattr("row_int_keys")?,
            false,
            "row_int_keys",
        )?);
        borrowed.journal_feed = Some(acquire_1d_buffer::<i64>(
            &borrowed.export.getattr("journal_feed")?,
            false,
            "journal_feed",
        )?);

        if writable {
            let ranges: [(&str, Option<(usize, usize)>); 9] = [
                (
                    "char_cells",
                    buffer_byte_range(
                        borrowed.char_cells.as_ref().expect("char_cells present"),
                        "char_cells",
                    )?,
                ),
                (
                    "char_col_present",
                    buffer_byte_range(
                        borrowed
                            .char_col_present
                            .as_ref()
                            .expect("char_col_present present"),
                        "char_col_present",
                    )?,
                ),
                (
                    "char_struct_present",
                    buffer_byte_range(
                        borrowed
                            .char_struct_present
                            .as_ref()
                            .expect("char_struct_present present"),
                        "char_struct_present",
                    )?,
                ),
                (
                    "global_cells",
                    buffer_byte_range(
                        borrowed
                            .global_cells
                            .as_ref()
                            .expect("global_cells present"),
                        "global_cells",
                    )?,
                ),
                (
                    "global_col_present",
                    buffer_byte_range(
                        borrowed
                            .global_col_present
                            .as_ref()
                            .expect("global_col_present present"),
                        "global_col_present",
                    )?,
                ),
                (
                    "global_struct_present",
                    buffer_byte_range(
                        borrowed
                            .global_struct_present
                            .as_ref()
                            .expect("global_struct_present present"),
                        "global_struct_present",
                    )?,
                ),
                (
                    "rank",
                    buffer_byte_range(borrowed.rank.as_ref().expect("rank present"), "rank")?,
                ),
                (
                    "row_int_keys",
                    buffer_byte_range(
                        borrowed
                            .row_int_keys
                            .as_ref()
                            .expect("row_int_keys present"),
                        "row_int_keys",
                    )?,
                ),
                (
                    "journal_feed",
                    buffer_byte_range(
                        borrowed
                            .journal_feed
                            .as_ref()
                            .expect("journal_feed present"),
                        "journal_feed",
                    )?,
                ),
            ];
            for i in 0..6 {
                let Some((s_i, e_i)) = ranges[i].1 else {
                    continue;
                };
                for (name_j, range_j) in ranges.iter().skip(i + 1) {
                    let Some((s_j, e_j)) = *range_j else {
                        continue;
                    };
                    if s_i < e_j && s_j < e_i {
                        return Err(PyBufferError::new_err(format!(
                            "writable buffer {} overlaps {}",
                            ranges[i].0, name_j
                        )));
                    }
                }
            }
        }

        Ok(borrowed)
    }

    fn snapshot(&self) -> BufferSnapshot {
        let cc = self.char_cells.as_ref().expect("char_cells present");
        let ccp = self
            .char_col_present
            .as_ref()
            .expect("char_col_present present");
        let csp = self
            .char_struct_present
            .as_ref()
            .expect("char_struct_present present");
        let gc = self.global_cells.as_ref().expect("global_cells present");
        let gcp = self
            .global_col_present
            .as_ref()
            .expect("global_col_present present");
        let gsp = self
            .global_struct_present
            .as_ref()
            .expect("global_struct_present present");
        let rk = self.rank.as_ref().expect("rank present");
        let ik = self.row_int_keys.as_ref().expect("row_int_keys present");
        let jf = self.journal_feed.as_ref().expect("journal_feed present");

        BufferSnapshot {
            abi_version: self.meta.abi_version,
            layout_hash: self.meta.layout_hash,
            num_scale: self.meta.num_scale,
            char_stride: self.meta.char_stride,
            char_struct_count: self.meta.char_struct_count,
            global_stride: self.meta.global_stride,
            global_struct_count: self.meta.global_struct_count,
            row_limit: self.meta.row_limit,
            capacity: self.meta.capacity,
            roster_epoch: self.meta.roster_epoch,
            feed_generation: self.meta.feed_generation,
            ptrs: [
                cc.buf_ptr() as usize,
                ccp.buf_ptr() as usize,
                csp.buf_ptr() as usize,
                gc.buf_ptr() as usize,
                gcp.buf_ptr() as usize,
                gsp.buf_ptr() as usize,
                rk.buf_ptr() as usize,
                ik.buf_ptr() as usize,
                jf.buf_ptr() as usize,
            ],
            lens: [
                cc.item_count(),
                ccp.item_count(),
                csp.item_count(),
                gc.item_count(),
                gcp.item_count(),
                gsp.item_count(),
                rk.item_count(),
                ik.item_count(),
                jf.item_count(),
            ],
        }
    }

    fn world_view(&self, read_only: bool) -> WorldView<'_> {
        let cc = self.char_cells.as_ref().expect("char_cells present");
        let ccp = self
            .char_col_present
            .as_ref()
            .expect("char_col_present present");
        let csp = self
            .char_struct_present
            .as_ref()
            .expect("char_struct_present present");
        let gc = self.global_cells.as_ref().expect("global_cells present");
        let gcp = self
            .global_col_present
            .as_ref()
            .expect("global_col_present present");
        let gsp = self
            .global_struct_present
            .as_ref()
            .expect("global_struct_present present");
        let rk = self.rank.as_ref().expect("rank present");
        let ik = self.row_int_keys.as_ref().expect("row_int_keys present");
        let jf = self.journal_feed.as_ref().expect("journal_feed present");

        WorldView {
            abi_version: self.meta.abi_version,
            layout_hash: self.meta.layout_hash,
            num_scale: self.meta.num_scale,
            char_stride: self.meta.char_stride,
            char_struct_count: self.meta.char_struct_count,
            global_stride: self.meta.global_stride,
            global_struct_count: self.meta.global_struct_count,
            row_count: self.meta.row_count,
            row_limit: self.meta.row_limit,
            capacity: self.meta.capacity,
            clock: self.meta.clock,
            sub: self.meta.sub,
            epoch: self.meta.epoch,
            roster_epoch: self.meta.roster_epoch,
            feed_generation: self.meta.feed_generation,
            read_only,
            char_cells: buffer_as_slice(cc),
            char_col_present: buffer_as_slice(ccp),
            char_struct_present: buffer_as_slice(csp),
            char_col_to_struct: &self.char_col_to_struct,
            global_cells: buffer_as_slice(gc),
            global_col_present: buffer_as_slice(gcp),
            global_struct_present: buffer_as_slice(gsp),
            global_col_to_struct: &self.global_col_to_struct,
            rank: buffer_as_slice(rk),
            row_int_keys: buffer_as_slice(ik),
            journal_feed: buffer_as_slice(jf),
        }
    }

    fn world_slices_mut(&mut self) -> WorldSlicesMut<'_> {
        let cc = self.char_cells.as_mut().expect("char_cells present");
        let ccp = self
            .char_col_present
            .as_mut()
            .expect("char_col_present present");
        let csp = self
            .char_struct_present
            .as_mut()
            .expect("char_struct_present present");
        let gc = self.global_cells.as_mut().expect("global_cells present");
        let gcp = self
            .global_col_present
            .as_mut()
            .expect("global_col_present present");
        let gsp = self
            .global_struct_present
            .as_mut()
            .expect("global_struct_present present");

        WorldSlicesMut {
            char_cells: buffer_as_mut_slice(cc),
            char_col_present: buffer_as_mut_slice(ccp),
            char_struct_present: buffer_as_mut_slice(csp),
            global_cells: buffer_as_mut_slice(gc),
            global_col_present: buffer_as_mut_slice(gcp),
            global_struct_present: buffer_as_mut_slice(gsp),
        }
    }
}

struct DepthAttrGuard<'py> {
    world: Bound<'py, PyAny>,
    attr: &'static str,
    active: bool,
}

impl<'py> DepthAttrGuard<'py> {
    fn enter_if_present(world: &Bound<'py, PyAny>, attr: &'static str) -> PyResult<Option<Self>> {
        if !world.hasattr(attr)? {
            return Ok(None);
        }
        let cur: i64 = world.getattr(attr)?.extract()?;
        world.setattr(attr, cur + 1)?;
        Ok(Some(Self {
            world: world.clone(),
            attr,
            active: true,
        }))
    }
}

impl Drop for DepthAttrGuard<'_> {
    fn drop(&mut self) {
        if self.active {
            if let Ok(val) = self.world.getattr(self.attr) {
                if let Ok(cur) = val.extract::<i64>() {
                    let _ = self.world.setattr(self.attr, cur - 1);
                }
            }
            self.active = false;
        }
    }
}

struct PyHost<'py> {
    py: Python<'py>,
    world: Bound<'py, PyAny>,
    callbacks: Option<Bound<'py, PyAny>>,
    shared_rng: Option<Bound<'py, PyMt19937Rng>>,
    borrowed: Option<BorrowedWorld<'py>>,
    expected_snap: BufferSnapshot,
    writable: bool,
    pending_err: Option<PyErr>,
}

impl<'py> PyHost<'py> {
    fn invoke_callback(&self, py_fn_id: u32, args: &[i64]) -> PyResult<Option<Bound<'py, PyAny>>> {
        let Some(ref cbs) = self.callbacks else {
            return Ok(None);
        };
        if let Ok(dict) = cbs.downcast::<PyDict>() {
            let Some(cb) = dict.get_item(py_fn_id)? else {
                return Ok(None);
            };
            if cb.is_none() {
                return Ok(None);
            }
            let py_args = PyTuple::new(self.py, args)?;
            return Ok(Some(cb.call1(py_args)?));
        }
        if let Ok(list) = cbs.downcast::<PyList>() {
            let idx = py_fn_id as usize;
            if idx >= list.len() {
                return Ok(None);
            }
            let cb = list.get_item(idx)?;
            if cb.is_none() {
                return Ok(None);
            }
            let py_args = PyTuple::new(self.py, args)?;
            return Ok(Some(cb.call1(py_args)?));
        }
        if let Ok(tup) = cbs.downcast::<PyTuple>() {
            let idx = py_fn_id as usize;
            if idx >= tup.len() {
                return Ok(None);
            }
            let cb = tup.get_item(idx)?;
            if cb.is_none() {
                return Ok(None);
            }
            let py_args = PyTuple::new(self.py, args)?;
            return Ok(Some(cb.call1(py_args)?));
        }
        if cbs.is_callable() {
            let py_args = PyTuple::new(self.py, args)?;
            return Ok(Some(cbs.call1((py_fn_id, py_args))?));
        }
        if cbs.hasattr("get")? {
            let cb = cbs.call_method1("get", (py_fn_id,))?;
            if cb.is_none() {
                return Ok(None);
            }
            let py_args = PyTuple::new(self.py, args)?;
            return Ok(Some(cb.call1(py_args)?));
        }
        Err(PyTypeError::new_err(
            "host_callbacks must be a mapping, sequence, callable, or None",
        ))
    }

    fn convert_result(&mut self, value: &Bound<'py, PyAny>) -> HostCallResult {
        if value.is_none() {
            return HostCallResult::Int(0);
        }
        if value.is_exact_instance_of::<PyBool>() {
            return match value.extract::<bool>() {
                Ok(b) => HostCallResult::Int(b as i64),
                Err(err) => {
                    self.pending_err = Some(err);
                    HostCallResult::Yield(YieldReason::StepFailed)
                }
            };
        }
        if value.is_instance_of::<PyInt>() {
            return match value.extract::<i64>() {
                Ok(v) => HostCallResult::Int(v),
                Err(_) => HostCallResult::Yield(YieldReason::DeoptOverflow),
            };
        }
        if value.is_instance_of::<PyFloat>() {
            return match value.extract::<f64>() {
                Ok(f) => HostCallResult::Float(f),
                Err(err) => {
                    self.pending_err = Some(err);
                    HostCallResult::Yield(YieldReason::StepFailed)
                }
            };
        }
        self.pending_err = Some(PyTypeError::new_err(format!(
            "CALLPY callback returned unsupported type {}",
            value
                .get_type()
                .name()
                .map(|n| n.to_string())
                .unwrap_or_default()
        )));
        HostCallResult::Yield(YieldReason::StepFailed)
    }
}

impl VmHost for PyHost<'_> {
    fn world_view(&self) -> WorldView<'_> {
        match self.borrowed.as_ref() {
            Some(b) => b.world_view(!self.writable),
            None => invalid_world_view(),
        }
    }

    fn world_slices_mut(&mut self) -> Option<WorldSlicesMut<'_>> {
        if !self.writable {
            return None;
        }
        self.borrowed.as_mut().map(|b| b.world_slices_mut())
    }

    fn call_py(&mut self, py_fn_id: u32, args: &[i64], rng: &mut Mt19937) -> HostCallResult {
        // Invariant I7: drop all PyBuffers and release export memoryviews before entering Python.
        self.borrowed = None;

        if let Some(ref py_rng) = self.shared_rng {
            let _ = py_rng.borrow_mut().inner.setstate(rng.getstate());
        }

        let call_outcome = {
            // Invariant I12: enforce world read-only guard during CALLPY with guaranteed unwind.
            match DepthAttrGuard::enter_if_present(&self.world, "_read_only_depth") {
                Ok(_ro_guard) => match self.invoke_callback(py_fn_id, args) {
                    Ok(Some(ret)) => self.convert_result(&ret),
                    Ok(None) => HostCallResult::Yield(YieldReason::ColdCallPy),
                    Err(err) => {
                        self.pending_err = Some(err);
                        HostCallResult::Yield(YieldReason::StepFailed)
                    }
                },
                Err(err) => {
                    self.pending_err = Some(err);
                    HostCallResult::Yield(YieldReason::StepFailed)
                }
            }
        };

        if let Some(ref py_rng) = self.shared_rng {
            let _ = rng.setstate(py_rng.borrow().inner.getstate());
        }

        // Invariant I7: re-acquire and re-validate metadata, lengths, and pointers after callback.
        match BorrowedWorld::acquire(self.py, &self.world, self.writable) {
            Ok(reacquired) => {
                let new_snap = reacquired.snapshot();
                if new_snap != self.expected_snap {
                    drop(reacquired);
                    if self.writable {
                        if self.pending_err.is_none() {
                            self.pending_err = Some(PyBufferError::new_err(
                                "world buffers changed during CALLPY",
                            ));
                        }
                        return HostCallResult::Yield(YieldReason::StructuralMutation);
                    }
                    return HostCallResult::Yield(YieldReason::DeoptTrap);
                }
                self.borrowed = Some(reacquired);
                call_outcome
            }
            Err(err) => {
                if self.pending_err.is_none() {
                    self.pending_err = Some(err);
                }
                if self.writable {
                    HostCallResult::Yield(YieldReason::StructuralMutation)
                } else {
                    HostCallResult::Yield(YieldReason::DeoptTrap)
                }
            }
        }
    }
}

fn bump_store_slot_rev(store: &Bound<'_, PyAny>, slot_id: i64) {
    if slot_id < 0 {
        return;
    }
    let Ok(cols) = store.getattr("cols") else {
        return;
    };
    let Ok(slot_meta) = cols.get_item(slot_id as usize) else {
        return;
    };
    if let Ok(table) = slot_meta.getattr("table") {
        let _ = store.call_method1("bump_table_rev", (table,));
    }
}

fn mark_dirty_rows_from_feed(world: &Bound<'_, PyAny>, feed_log: &[FeedEvent]) {
    let char_store = world.getattr("_char_store").ok();
    let global_store = world.getattr("_global_store").ok();
    let char_dirty = char_store
        .as_ref()
        .and_then(|s| s.getattr("dirty_rows").ok());
    let global_dirty = global_store
        .as_ref()
        .and_then(|s| s.getattr("dirty_rows").ok());
    for ev in feed_log {
        if ev.scope_code == SCOPE_CHARACTER && ev.row_id >= 0 {
            if let Some(ref dirty) = char_dirty {
                let _ = dirty.call_method1("add", (ev.row_id,));
            }
            if let Some(ref store) = char_store {
                bump_store_slot_rev(store, ev.slot_id);
            }
        } else if ev.scope_code == SCOPE_GLOBAL {
            if let Some(ref dirty) = global_dirty {
                let _ = dirty.call_method1("add", (0i64,));
            }
            if let Some(ref store) = global_store {
                bump_store_slot_rev(store, ev.slot_id);
            }
        }
    }
}

fn truncate_journal_array(
    py: Python<'_>,
    journal: &Bound<'_, PyAny>,
    attr: &str,
    prev_len: usize,
) {
    if let Ok(arr) = journal.getattr(attr) {
        if let Ok(cur_len) = arr.len() {
            if cur_len > prev_len {
                let slice = PySlice::new(py, prev_len as isize, cur_len as isize, 1);
                let _ = arr.del_item(slice);
            }
        }
    }
}

fn apply_scalar_undo_to_slices(slices: &mut WorldSlicesMut<'_>, undo_log: &[ScalarUndo]) {
    for rec in undo_log.iter().rev() {
        let flat = rec.flat_index as usize;
        match rec.lane_tag {
            LANE_CHAR_CELL => {
                if flat < slices.char_cells.len() && flat < slices.char_col_present.len() {
                    slices.char_cells[flat] = rec.old_cell;
                    slices.char_col_present[flat] = rec.old_present as u8;
                }
            }
            LANE_GLOBAL_CELL => {
                if flat < slices.global_cells.len() && flat < slices.global_col_present.len() {
                    slices.global_cells[flat] = rec.old_cell;
                    slices.global_col_present[flat] = rec.old_present as u8;
                }
            }
            LANE_CHAR_STRUCT_PRESENT => {
                if flat < slices.char_struct_present.len() {
                    slices.char_struct_present[flat] = rec.old_cell as u8;
                }
            }
            LANE_GLOBAL_STRUCT_PRESENT => {
                if flat < slices.global_struct_present.len() {
                    slices.global_struct_present[flat] = rec.old_cell as u8;
                }
            }
            _ => {}
        }
    }
}

fn rollback_unflushed_writes(
    py: Python<'_>,
    world: &Bound<'_, PyAny>,
    undo_log: &[ScalarUndo],
    feed_log: &[FeedEvent],
) {
    if undo_log.is_empty() {
        return;
    }
    if world.hasattr("apply_scalar_undo").unwrap_or(false) {
        let mut all_ok = true;
        for rec in undo_log.iter().rev() {
            if world
                .call_method1(
                    "apply_scalar_undo",
                    (rec.lane_tag, rec.flat_index, rec.old_cell, rec.old_present),
                )
                .is_err()
            {
                all_ok = false;
                break;
            }
        }
        if all_ok {
            return;
        }
    }
    if let Ok(_lock) = DepthAttrGuard::enter_if_present(world, "_buffer_lock_depth") {
        if let Ok(mut borrowed) = BorrowedWorld::acquire(py, world, true) {
            let mut slices = borrowed.world_slices_mut();
            apply_scalar_undo_to_slices(&mut slices, undo_log);
            mark_dirty_rows_from_feed(world, feed_log);
            return;
        }
    }
    mark_dirty_rows_from_feed(world, feed_log);
}

fn flush_journal_logs(
    py: Python<'_>,
    world: &Bound<'_, PyAny>,
    engine: &mut VmEngine,
) -> PyResult<()> {
    if engine.undo_log.is_empty() && engine.feed_log.is_empty() {
        return Ok(());
    }
    let undo_log = std::mem::take(&mut engine.undo_log);
    let feed_log = std::mem::take(&mut engine.feed_log);
    let Ok(journal) = world.getattr("journal") else {
        mark_dirty_rows_from_feed(world, &feed_log);
        return Ok(());
    };
    let prev_feed_len = journal.getattr("_feed").and_then(|f| f.len()).ok();
    let prev_scalar_len = journal.getattr("_scalar").and_then(|s| s.len()).ok();
    let flush_step = (|| -> PyResult<()> {
        for ev in &feed_log {
            journal.call_method1("record_change", (ev.scope_code, ev.row_id, ev.slot_id))?;
        }
        let mark_depth: usize = journal
            .getattr("mark_depth")
            .and_then(|v| v.extract())
            .unwrap_or(0);
        if mark_depth > 0 {
            for rec in &undo_log {
                journal.call_method1(
                    "record_scalar",
                    (rec.lane_tag, rec.flat_index, rec.old_cell, rec.old_present),
                )?;
            }
        }
        Ok(())
    })();

    if let Err(err) = flush_step {
        if let Some(prev) = prev_feed_len {
            truncate_journal_array(py, &journal, "_feed", prev);
        }
        if let Some(prev) = prev_scalar_len {
            truncate_journal_array(py, &journal, "_scalar", prev);
        }
        rollback_unflushed_writes(py, world, &undo_log, &feed_log);
        return Err(err);
    }
    mark_dirty_rows_from_feed(world, &feed_log);
    Ok(())
}

#[pyclass(module = "Script.Kernel._erark_rust", name = "VmProgram", frozen)]
pub(crate) struct PyVmProgram {
    pub(crate) inner: VmProgram,
}

#[pymethods]
impl PyVmProgram {
    #[staticmethod]
    fn from_bytes(data: &[u8]) -> PyResult<Self> {
        let inner =
            VmProgram::from_bytes(data).map_err(|err| PyValueError::new_err(err.to_string()))?;
        Ok(Self { inner })
    }

    fn to_bytes<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new(py, &self.inner.to_bytes())
    }

    #[getter]
    fn layout_hash(&self) -> u64 {
        self.inner.layout_hash
    }

    #[getter]
    fn format_version(&self) -> u32 {
        self.inner.format_version
    }

    #[getter]
    fn abi_version(&self) -> u32 {
        self.inner.abi_version
    }

    #[getter]
    fn num_functions(&self) -> usize {
        self.inner.functions.len()
    }

    #[getter]
    fn num_premises(&self) -> usize {
        self.inner.premises.len()
    }

    #[getter]
    fn num_targets(&self) -> usize {
        self.inner.targets.len()
    }

    #[getter]
    fn num_tiers(&self) -> usize {
        self.inner.tiers.len()
    }

    fn __repr__(&self) -> String {
        format!(
            "VmProgram(format_version={}, abi_version={}, layout_hash=0x{:016x}, functions={}, premises={}, targets={}, tiers={})",
            self.inner.format_version,
            self.inner.abi_version,
            self.inner.layout_hash,
            self.inner.functions.len(),
            self.inner.premises.len(),
            self.inner.targets.len(),
            self.inner.tiers.len(),
        )
    }
}

#[pyclass(module = "Script.Kernel._erark_rust", name = "VmEngine")]
pub(crate) struct PyVmEngine {
    program: Py<PyVmProgram>,
    rng: Option<Py<PyMt19937Rng>>,
    last_world: Option<Py<PyAny>>,
    inner: VmEngine,
}

impl PyVmEngine {
    fn bind_world_for_memo(&mut self, py: Python<'_>, world: &Bound<'_, PyAny>) {
        let same_world = self
            .last_world
            .as_ref()
            .is_some_and(|prev| world.is(prev.bind(py)));
        if !same_world {
            self.inner
                .memo
                .reset_for_program(self.inner.memo.premise_count());
            self.last_world = Some(world.clone().unbind());
        }
    }

    fn sync_rng_in(&mut self, py: Python<'_>) {
        if let Some(ref py_rng) = self.rng {
            let _ = self.inner.rng.setstate(py_rng.borrow(py).inner.getstate());
        }
    }

    fn sync_rng_out(&self, py: Python<'_>) {
        if let Some(ref py_rng) = self.rng {
            let _ = py_rng.borrow_mut(py).inner.setstate(self.inner.rng.getstate());
        }
    }

    fn run_with_world<R, F>(
        &mut self,
        py: Python<'_>,
        world: &Bound<'_, PyAny>,
        host_callbacks: Option<&Bound<'_, PyAny>>,
        op_budget: Option<u64>,
        writable: bool,
        op: F,
    ) -> PyResult<R>
    where
        F: FnOnce(&mut VmEngine, &VmProgram, &mut PyHost<'_>) -> R,
    {
        self.bind_world_for_memo(py, world);

        let _buf_lock_guard = if writable {
            DepthAttrGuard::enter_if_present(world, "_buffer_lock_depth")?
        } else {
            None
        };

        let borrowed = BorrowedWorld::acquire(py, world, writable)?;
        let expected_snap = borrowed.snapshot();

        self.sync_rng_in(py);
        let pre_rng_state = self.inner.rng.getstate();
        let prev_op_limit = self.inner.op_limit;
        if let Some(limit) = op_budget {
            self.inner.op_limit = limit;
        }
        let outbox_mark = self.inner.outbox.len();

        let program_ref = self.program.bind(py);
        let program_inner = &program_ref.get().inner;

        let mut host = PyHost {
            py,
            world: world.clone(),
            callbacks: host_callbacks.filter(|o| !o.is_none()).cloned(),
            shared_rng: self.rng.as_ref().map(|r| r.bind(py).clone()),
            borrowed: Some(borrowed),
            expected_snap,
            writable,
            pending_err: None,
        };

        let result = op(&mut self.inner, program_inner, &mut host);
        host.borrowed = None;
        drop(_buf_lock_guard);

        self.inner.op_limit = prev_op_limit;

        let flush_res = flush_journal_logs(py, world, &mut self.inner);

        if flush_res.is_err() {
            self.inner.outbox.truncate(outbox_mark);
            let _ = self.inner.rng.setstate(pre_rng_state);
            self.inner
                .memo
                .reset_for_program(self.inner.memo.premise_count());
            self.inner.stats.rollbacks += 1;
        }
        self.sync_rng_out(py);

        if let Some(err) = host.pending_err.take() {
            self.inner.outbox.truncate(outbox_mark);
            return Err(err);
        }
        flush_res?;
        Ok(result)
    }
}

#[pymethods]
impl PyVmEngine {
    #[new]
    #[pyo3(signature = (program, rng=None, audit_memo=None))]
    fn new(
        py: Python<'_>,
        program: Py<PyVmProgram>,
        rng: Option<Py<PyMt19937Rng>>,
        audit_memo: Option<bool>,
    ) -> Self {
        let mut inner = VmEngine::for_program(&program.bind(py).get().inner, 0);
        inner.audit_memo = audit_memo.unwrap_or_else(|| env_truthy(AUDIT_MEMO_ENV));
        if let Some(ref py_rng) = rng {
            let _ = inner.rng.setstate(py_rng.borrow(py).inner.getstate());
        }
        Self {
            program,
            rng,
            last_world: None,
            inner,
        }
    }

    #[getter]
    fn program(&self, py: Python<'_>) -> Py<PyVmProgram> {
        self.program.clone_ref(py)
    }

    #[getter]
    fn rng(&self, py: Python<'_>) -> Option<Py<PyMt19937Rng>> {
        self.rng.as_ref().map(|r| r.clone_ref(py))
    }

    #[pyo3(signature = (rng=None))]
    fn set_rng(&mut self, py: Python<'_>, rng: Option<Py<PyMt19937Rng>>) {
        if let Some(ref py_rng) = rng {
            let _ = self.inner.rng.setstate(py_rng.borrow(py).inner.getstate());
        }
        self.rng = rng;
    }

    #[getter]
    fn audit_memo(&self) -> bool {
        self.inner.audit_memo
    }

    fn set_audit_memo(&mut self, enabled: bool) {
        self.inner.audit_memo = enabled;
    }

    fn set_fn_override(&mut self, fn_id: u32, overridden: bool) {
        self.inner.set_fn_override(fn_id, overridden);
    }

    fn is_fn_overridden(&self, fn_id: u32) -> bool {
        self.inner.is_fn_overridden(fn_id)
    }

    fn invalidate_memo(&mut self) {
        self.last_world = None;
        self.inner
            .memo
            .reset_for_program(self.inner.memo.premise_count());
    }

    fn reset_stats(&mut self) {
        self.inner.stats.reset();
    }

    fn drain_outbox(&mut self) -> Vec<(u32, Vec<i64>)> {
        self.inner
            .outbox
            .drain(..)
            .map(|ev| (ev.sink_id, ev.args))
            .collect()
    }

    fn stats<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let s = &self.inner.stats;
        let dict = PyDict::new(py);
        dict.set_item("ops_executed", s.ops_executed)?;
        dict.set_item("rule_calls", s.rule_calls)?;
        dict.set_item("host_calls", s.host_calls)?;
        dict.set_item("memo_hits", s.memo_hits)?;
        dict.set_item("memo_misses", s.memo_misses)?;
        dict.set_item("known_false_skips", s.known_false_skips)?;
        dict.set_item("tier_scans", s.tier_scans)?;
        dict.set_item("emits", s.emits)?;
        dict.set_item("rollbacks", s.rollbacks)?;
        let yields = PyDict::new(py);
        for raw in 0..(YieldReason::COUNT as u8) {
            if let Some(reason) = YieldReason::from_u8(raw) {
                yields.set_item(reason.to_string(), s.yield_count(reason))?;
            }
        }
        dict.set_item("yield_counts", yields)?;
        Ok(dict)
    }

    #[pyo3(signature = (world, premise_id, row, host_callbacks=None, op_budget=None))]
    fn eval_premise(
        &mut self,
        py: Python<'_>,
        world: &Bound<'_, PyAny>,
        premise_id: u32,
        row: usize,
        host_callbacks: Option<&Bound<'_, PyAny>>,
        op_budget: Option<u64>,
    ) -> PyResult<(String, f64)> {
        let res = self.run_with_world(
            py,
            world,
            host_callbacks,
            op_budget,
            false,
            |engine, prog, host| engine.eval_premise(prog, host, row, premise_id),
        )?;
        match res {
            Ok(weight) => Ok((YieldReason::Completed.to_string(), weight)),
            Err(reason) => Ok((reason.to_string(), 0.0)),
        }
    }

    #[pyo3(signature = (world, tier_id, row, host_callbacks=None, op_budget=None, first_only=false))]
    fn eval_scan_tier(
        &mut self,
        py: Python<'_>,
        world: &Bound<'_, PyAny>,
        tier_id: u32,
        row: usize,
        host_callbacks: Option<&Bound<'_, PyAny>>,
        op_budget: Option<u64>,
        first_only: bool,
    ) -> PyResult<(String, i64)> {
        let res = self.run_with_world(
            py,
            world,
            host_callbacks,
            op_budget,
            false,
            |engine, prog, host| engine.eval_scan_tier(prog, host, row, tier_id, first_only),
        )?;
        match res {
            Ok(outcome_id) => Ok((YieldReason::Completed.to_string(), outcome_id)),
            Err(reason) => Ok((reason.to_string(), -1)),
        }
    }

    #[pyo3(signature = (world, fn_id, args=None, host_callbacks=None, op_budget=None, writable=false))]
    fn exec_func(
        &mut self,
        py: Python<'_>,
        world: &Bound<'_, PyAny>,
        fn_id: u32,
        args: Option<Vec<i64>>,
        host_callbacks: Option<&Bound<'_, PyAny>>,
        op_budget: Option<u64>,
        writable: bool,
    ) -> PyResult<(String, i64, u64)> {
        let call_args = args.unwrap_or_default();
        let outcome = self.run_with_world(
            py,
            world,
            host_callbacks,
            op_budget,
            writable,
            |engine, prog, host| engine.exec_func(prog, host, fn_id, &call_args),
        )?;
        Ok((
            outcome.reason.to_string(),
            outcome.value,
            outcome.ops_executed,
        ))
    }
}

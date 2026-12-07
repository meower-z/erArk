use std::collections::HashMap;

use condition_filter::{ConditionError, ConditionPlan, ConditionSortKey, ConditionSpec};
use pyo3::exceptions::{PyAttributeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFrozenSet, PyInt, PyList, PySet, PyString, PyTuple};

fn condition_err_to_py(err: ConditionError) -> PyErr {
    PyValueError::new_err(err.to_string())
}

fn extract_exact_i64(obj: &Bound<'_, PyAny>) -> PyResult<Option<i64>> {
    if obj.is_exact_instance_of::<PyBool>() {
        let b = obj.extract::<bool>()?;
        return Ok(Some(if b { 1 } else { 0 }));
    }
    if obj.is_exact_instance_of::<PyInt>() {
        return Ok(obj.extract::<i64>().ok());
    }
    Ok(None)
}

struct PyClusterMap {
    str_children: Option<HashMap<String, usize>>,
    int_children: Option<HashMap<i64, usize>>,
    py_map: Py<PyDict>,
    entries: Vec<(Py<PyAny>, usize)>,
}

impl PyClusterMap {
    fn build(py: Python<'_>, raw_entries: &[(u32, usize)], values: &[Py<PyAny>]) -> PyResult<Self> {
        let py_map = PyDict::new(py);
        let mut entries = Vec::with_capacity(raw_entries.len());
        let mut all_str = !raw_entries.is_empty();
        let mut all_int = !raw_entries.is_empty();

        for &(vid, child_idx) in raw_entries {
            let key_obj = values
                .get(vid as usize)
                .ok_or_else(|| PyValueError::new_err(format!("invalid value id {vid}")))?;
            let bound = key_obj.bind(py);
            if all_str && !bound.is_exact_instance_of::<PyString>() {
                all_str = false;
            }
            if all_int
                && !((bound.is_exact_instance_of::<PyInt>()
                    || bound.is_exact_instance_of::<PyBool>())
                    && extract_exact_i64(bound)?.is_some())
            {
                all_int = false;
            }
            py_map.set_item(bound, child_idx)?;
            entries.push((key_obj.clone_ref(py), child_idx));
        }

        let str_children = if all_str {
            let mut map = HashMap::with_capacity(entries.len());
            for (k, child_idx) in &entries {
                let s = k.bind(py).extract::<String>()?;
                map.insert(s, *child_idx);
            }
            Some(map)
        } else {
            None
        };

        let int_children = if !all_str && all_int {
            let mut map = HashMap::with_capacity(entries.len());
            for (k, child_idx) in &entries {
                if let Some(n) = extract_exact_i64(k.bind(py))? {
                    map.insert(n, *child_idx);
                }
            }
            Some(map)
        } else {
            None
        };

        Ok(Self {
            str_children,
            int_children,
            py_map: py_map.unbind(),
            entries,
        })
    }

    fn lookup_eq(
        &self,
        py: Python<'_>,
        val: &Bound<'_, PyAny>,
        stack: &mut Vec<usize>,
    ) -> PyResult<()> {
        if let Some(ref map) = self.str_children {
            if val.is_exact_instance_of::<PyString>() {
                let s: &str = val.extract()?;
                if let Some(&child) = map.get(s) {
                    stack.push(child);
                }
                return Ok(());
            }
        }
        if let Some(ref map) = self.int_children {
            if val.is_exact_instance_of::<PyInt>() || val.is_exact_instance_of::<PyBool>() {
                if let Some(n) = extract_exact_i64(val)? {
                    if let Some(&child) = map.get(&n) {
                        stack.push(child);
                    }
                }
                return Ok(());
            }
        }

        let lookup_res: PyResult<Option<usize>> = (|| {
            if !val.eq(val)? {
                return Ok(None);
            }
            match self.py_map.bind(py).get_item(val)? {
                Some(child_obj) => Ok(Some(child_obj.extract::<usize>()?)),
                None => Ok(None),
            }
        })();

        match lookup_res {
            Ok(Some(child)) => stack.push(child),
            Ok(None) => {}
            Err(err) if err.is_instance_of::<PyTypeError>(py) => {
                for (k, child_idx) in &self.entries {
                    if val.eq(k.bind(py))? {
                        stack.push(*child_idx);
                    }
                }
            }
            Err(err) => return Err(err),
        }
        Ok(())
    }

    fn lookup_contains(
        &self,
        py: Python<'_>,
        box_val: &Bound<'_, PyAny>,
        stack: &mut Vec<usize>,
    ) -> PyResult<()> {
        let is_set = box_val.is_exact_instance_of::<PySet>();
        let is_frozenset = box_val.is_exact_instance_of::<PyFrozenSet>();
        let is_dict = box_val.is_exact_instance_of::<PyDict>();
        let is_tuple = box_val.is_exact_instance_of::<PyTuple>();
        let is_list = box_val.is_exact_instance_of::<PyList>();
        let is_unique = is_set || is_frozenset || is_dict;
        let is_seq = is_tuple || is_list;

        if (is_unique || is_seq) && box_val.len()? <= self.entries.len() {
            if is_unique {
                let mut hits: Vec<usize> = Vec::new();
                let dict_map = self.py_map.bind(py);
                let iter_res: PyResult<()> = (|| {
                    if is_dict {
                        let d = box_val.downcast::<PyDict>()?;
                        for (elem, _) in d.iter() {
                            if let Some(child) = self.fast_get_unique(dict_map, &elem)? {
                                hits.push(child);
                            }
                        }
                    } else if is_set {
                        let s = box_val.downcast::<PySet>()?;
                        for elem in s.iter() {
                            if let Some(child) = self.fast_get_unique(dict_map, &elem)? {
                                hits.push(child);
                            }
                        }
                    } else {
                        let fs = box_val.downcast::<PyFrozenSet>()?;
                        for elem in fs.iter() {
                            if let Some(child) = self.fast_get_unique(dict_map, &elem)? {
                                hits.push(child);
                            }
                        }
                    }
                    Ok(())
                })();
                match iter_res {
                    Ok(()) => {
                        stack.extend(hits);
                        return Ok(());
                    }
                    Err(err) if err.is_instance_of::<PyTypeError>(py) => {}
                    Err(err) => return Err(err),
                }
            } else {
                if let Some(hits) = self.try_fast_seq_contains(box_val, is_tuple)? {
                    stack.extend(hits);
                    return Ok(());
                }
                let set_res: PyResult<Vec<usize>> = (|| {
                    let unique = PySet::empty(py)?;
                    if is_tuple {
                        let tup = box_val.downcast::<PyTuple>()?;
                        for elem in tup.iter() {
                            unique.add(elem)?;
                        }
                    } else {
                        let list = box_val.downcast::<PyList>()?;
                        for elem in list.iter() {
                            unique.add(elem)?;
                        }
                    }
                    let dict_map = self.py_map.bind(py);
                    let mut hits = Vec::new();
                    for elem in unique.iter() {
                        if let Some(child) = self.fast_get_unique(dict_map, &elem)? {
                            hits.push(child);
                        }
                    }
                    Ok(hits)
                })();
                match set_res {
                    Ok(hits) => {
                        stack.extend(hits);
                        return Ok(());
                    }
                    Err(err) if err.is_instance_of::<PyTypeError>(py) => {}
                    Err(err) => return Err(err),
                }
            }
        }

        for (k, child_idx) in &self.entries {
            if box_val.contains(k.bind(py))? {
                stack.push(*child_idx);
            }
        }
        Ok(())
    }

    fn fast_get_unique(
        &self,
        dict_map: &Bound<'_, PyDict>,
        elem: &Bound<'_, PyAny>,
    ) -> PyResult<Option<usize>> {
        if let Some(ref map) = self.str_children {
            if elem.is_exact_instance_of::<PyString>() {
                let s: &str = elem.extract()?;
                return Ok(map.get(s).copied());
            }
        }
        if let Some(ref map) = self.int_children {
            if elem.is_exact_instance_of::<PyInt>() || elem.is_exact_instance_of::<PyBool>() {
                if let Some(n) = extract_exact_i64(elem)? {
                    return Ok(map.get(&n).copied());
                }
                return Ok(None);
            }
        }
        match dict_map.get_item(elem)? {
            Some(child_obj) => Ok(Some(child_obj.extract::<usize>()?)),
            None => Ok(None),
        }
    }

    fn try_fast_seq_contains(
        &self,
        box_val: &Bound<'_, PyAny>,
        is_tuple: bool,
    ) -> PyResult<Option<Vec<usize>>> {
        if let Some(ref map) = self.str_children {
            let mut hits: Vec<usize> = Vec::new();
            let check = |elem: Bound<'_, PyAny>, hits: &mut Vec<usize>| -> PyResult<bool> {
                if !elem.is_exact_instance_of::<PyString>() {
                    return Ok(false);
                }
                let s: &str = elem.extract()?;
                if let Some(&child) = map.get(s) {
                    if !hits.contains(&child) {
                        hits.push(child);
                    }
                }
                Ok(true)
            };
            if is_tuple {
                for elem in box_val.downcast::<PyTuple>()?.iter() {
                    if !check(elem, &mut hits)? {
                        return Ok(None);
                    }
                }
            } else {
                for elem in box_val.downcast::<PyList>()?.iter() {
                    if !check(elem, &mut hits)? {
                        return Ok(None);
                    }
                }
            }
            return Ok(Some(hits));
        }

        if let Some(ref map) = self.int_children {
            let mut hits: Vec<usize> = Vec::new();
            let check = |elem: Bound<'_, PyAny>, hits: &mut Vec<usize>| -> PyResult<bool> {
                if !(elem.is_exact_instance_of::<PyInt>() || elem.is_exact_instance_of::<PyBool>())
                {
                    return Ok(false);
                }
                if let Some(n) = extract_exact_i64(&elem)? {
                    if let Some(&child) = map.get(&n) {
                        if !hits.contains(&child) {
                            hits.push(child);
                        }
                    }
                }
                Ok(true)
            };
            if is_tuple {
                for elem in box_val.downcast::<PyTuple>()?.iter() {
                    if !check(elem, &mut hits)? {
                        return Ok(None);
                    }
                }
            } else {
                for elem in box_val.downcast::<PyList>()?.iter() {
                    if !check(elem, &mut hits)? {
                        return Ok(None);
                    }
                }
            }
            return Ok(Some(hits));
        }

        Ok(None)
    }
}

struct PyClusterNode {
    ready: Vec<u32>,
    leaves: Vec<(Vec<u32>, Vec<u32>)>,
    attr_eq_clusters: Vec<(String, PyClusterMap)>,
    attr_contains_clusters: Vec<(String, PyClusterMap)>,
    pred_clusters: Vec<(String, usize)>,
}

enum QueryAttrCache<'a, 'py> {
    External(&'a Bound<'py, PyDict>),
    Local(HashMap<String, Py<PyAny>>),
}

impl<'a, 'py> QueryAttrCache<'a, 'py> {
    fn get(
        &mut self,
        py: Python<'py>,
        snapshot: &Bound<'py, PyAny>,
        attr: &str,
    ) -> PyResult<Bound<'py, PyAny>> {
        match self {
            QueryAttrCache::External(dict) => {
                if let Some(val) = dict.get_item(attr)? {
                    return Ok(val);
                }
                let val = snapshot.getattr(attr)?;
                dict.set_item(attr, &val)?;
                Ok(val)
            }
            QueryAttrCache::Local(map) => {
                if let Some(val) = map.get(attr) {
                    return Ok(val.bind(py).clone());
                }
                let val = snapshot.getattr(attr)?;
                map.insert(attr.to_string(), val.clone().unbind());
                Ok(val)
            }
        }
    }
}

enum QueryPredCache<'a, 'py> {
    External(&'a Bound<'py, PyDict>),
    Local(HashMap<String, bool>),
}

impl<'a, 'py> QueryPredCache<'a, 'py> {
    fn eval(
        &mut self,
        snapshot: &Bound<'py, PyAny>,
        predicate_eval: Option<&Bound<'py, PyAny>>,
        name: &str,
    ) -> PyResult<bool> {
        match self {
            QueryPredCache::External(dict) => {
                if let Some(cached) = dict.get_item(name)? {
                    if !cached.is_none() {
                        return cached.is_truthy();
                    }
                }
                let res = eval_predicate_raw(snapshot, predicate_eval, name)?;
                dict.set_item(name, res)?;
                Ok(res)
            }
            QueryPredCache::Local(map) => {
                if let Some(&cached) = map.get(name) {
                    return Ok(cached);
                }
                let res = eval_predicate_raw(snapshot, predicate_eval, name)?;
                map.insert(name.to_string(), res);
                Ok(res)
            }
        }
    }
}

fn eval_predicate_raw(
    snapshot: &Bound<'_, PyAny>,
    predicate_eval: Option<&Bound<'_, PyAny>>,
    name: &str,
) -> PyResult<bool> {
    if let Some(eval_fn) = predicate_eval {
        return eval_fn.call1((snapshot, name))?.is_truthy();
    }
    match snapshot.getattr("eval_predicate") {
        Ok(method) => {
            if method.is_callable() {
                return method.call1((name,))?.is_truthy();
            }
        }
        Err(err) if err.is_instance_of::<PyAttributeError>(snapshot.py()) => {}
        Err(err) => return Err(err),
    }
    Err(PyTypeError::new_err(format!(
        "cannot evaluate predicate {name:?}: missing predicate evaluator"
    )))
}

#[pyclass(name = "RustConditionFilter")]
pub(crate) struct PyRustConditionFilter {
    specs: Vec<ConditionSpec>,
    nodes: Vec<PyClusterNode>,
    values: Vec<Py<PyAny>>,
    payloads: Vec<Py<PyAny>>,
    size: usize,
}

#[pymethods]
impl PyRustConditionFilter {
    #[new]
    fn new(
        py: Python<'_>,
        specs: &Bound<'_, PyAny>,
        values: &Bound<'_, PyAny>,
        items: &Bound<'_, PyAny>,
        payloads: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let mut py_values = Vec::new();
        for item in values.try_iter()? {
            py_values.push(item?.unbind());
        }

        let mut py_payloads = Vec::new();
        for item in payloads.try_iter()? {
            py_payloads.push(item?.unbind());
        }

        let mut parsed_specs = Vec::new();
        for entry in specs.try_iter()? {
            let entry = entry?;
            let (kind, name, val_id, sort_key): (u8, String, u32, ConditionSortKey) =
                entry.extract()?;
            let spec = match kind {
                0 => {
                    if (val_id as usize) >= py_values.len() {
                        return Err(PyValueError::new_err(format!(
                            "value id {val_id} out of range"
                        )));
                    }
                    ConditionSpec::AttrEq {
                        attr: name,
                        val_id,
                        sort_key,
                    }
                }
                1 => {
                    if (val_id as usize) >= py_values.len() {
                        return Err(PyValueError::new_err(format!(
                            "value id {val_id} out of range"
                        )));
                    }
                    ConditionSpec::AttrContains {
                        attr: name,
                        val_id,
                        sort_key,
                    }
                }
                2 => ConditionSpec::Pred { name, sort_key },
                other => {
                    return Err(PyValueError::new_err(format!(
                        "unknown condition spec kind {other}"
                    )));
                }
            };
            parsed_specs.push(spec);
        }

        let mut parsed_items: Vec<(Vec<u32>, u32)> = Vec::new();
        for entry in items.try_iter()? {
            let entry = entry?;
            let (cids, pid): (Vec<u32>, u32) = entry.extract()?;
            if (pid as usize) >= py_payloads.len() {
                return Err(PyValueError::new_err(format!(
                    "payload id {pid} out of range"
                )));
            }
            parsed_items.push((cids, pid));
        }

        let plan =
            ConditionPlan::build(parsed_specs, parsed_items).map_err(condition_err_to_py)?;
        let mut nodes = Vec::with_capacity(plan.nodes.len());
        for node in &plan.nodes {
            let mut attr_eq_clusters = Vec::with_capacity(node.attr_eq_clusters.len());
            for (attr, entries) in &node.attr_eq_clusters {
                attr_eq_clusters.push((
                    attr.clone(),
                    PyClusterMap::build(py, entries, &py_values)?,
                ));
            }
            let mut attr_contains_clusters = Vec::with_capacity(node.attr_contains_clusters.len());
            for (attr, entries) in &node.attr_contains_clusters {
                attr_contains_clusters.push((
                    attr.clone(),
                    PyClusterMap::build(py, entries, &py_values)?,
                ));
            }
            nodes.push(PyClusterNode {
                ready: node.ready.clone(),
                leaves: node.leaves.clone(),
                attr_eq_clusters,
                attr_contains_clusters,
                pred_clusters: node.pred_clusters.clone(),
            });
        }

        Ok(Self {
            specs: plan.specs,
            nodes,
            values: py_values,
            payloads: py_payloads,
            size: plan.size,
        })
    }

    fn __len__(&self) -> usize {
        self.size
    }

    #[pyo3(name = "match", signature = (snapshot, predicate_eval=None, *, attr_cache=None, pred_cache=None))]
    fn match_snapshot(
        &self,
        py: Python<'_>,
        snapshot: &Bound<'_, PyAny>,
        predicate_eval: Option<&Bound<'_, PyAny>>,
        attr_cache: Option<&Bound<'_, PyDict>>,
        pred_cache: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Vec<PyObject>> {
        if self.size == 0 {
            return Ok(Vec::new());
        }

        let mut a_cache = match attr_cache {
            Some(dict) => QueryAttrCache::External(dict),
            None => QueryAttrCache::Local(HashMap::new()),
        };
        let mut p_cache = match pred_cache {
            Some(dict) => QueryPredCache::External(dict),
            None => QueryPredCache::Local(HashMap::new()),
        };

        let mut matched: Vec<PyObject> = Vec::new();
        let mut stack: Vec<usize> = vec![0];

        while let Some(node_idx) = stack.pop() {
            let node = &self.nodes[node_idx];
            for &pid in &node.ready {
                matched.push(self.payloads[pid as usize].clone_ref(py));
            }

            for (rem, leaf_payloads) in &node.leaves {
                let mut all_ok = true;
                for &cid in rem {
                    let ok = match &self.specs[cid as usize] {
                        ConditionSpec::AttrEq { attr, val_id, .. } => {
                            let actual = a_cache.get(py, snapshot, attr)?;
                            actual.eq(self.values[*val_id as usize].bind(py))?
                        }
                        ConditionSpec::AttrContains { attr, val_id, .. } => {
                            let actual = a_cache.get(py, snapshot, attr)?;
                            actual.contains(self.values[*val_id as usize].bind(py))?
                        }
                        ConditionSpec::Pred { name, .. } => {
                            p_cache.eval(snapshot, predicate_eval, name)?
                        }
                    };
                    if !ok {
                        all_ok = false;
                        break;
                    }
                }
                if all_ok {
                    for &pid in leaf_payloads {
                        matched.push(self.payloads[pid as usize].clone_ref(py));
                    }
                }
            }

            for (attr, cmap) in &node.attr_eq_clusters {
                let val = a_cache.get(py, snapshot, attr)?;
                cmap.lookup_eq(py, &val, &mut stack)?;
            }

            for (attr, cmap) in &node.attr_contains_clusters {
                let box_val = a_cache.get(py, snapshot, attr)?;
                cmap.lookup_contains(py, &box_val, &mut stack)?;
            }

            for (name, child_idx) in &node.pred_clusters {
                if p_cache.eval(snapshot, predicate_eval, name)? {
                    stack.push(*child_idx);
                }
            }
        }

        Ok(matched)
    }
}

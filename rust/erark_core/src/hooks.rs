use std::collections::{HashMap, HashSet};
use std::sync::Arc;

/// Precompiled input and output callback chains for a single hook point.
///
/// Each element is `(plugin_order_index, callback_id)`.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct CompiledHookChain {
    pub inputs: Vec<(usize, u64)>,
    pub outputs: Vec<(usize, u64)>,
}

/// Pure-Rust sparse hook table indexed by hook point name and compiled in plugin load order.
///
/// Mirrors `Script/Kernel/hooks.py::HookTable`:
/// - Input hooks execute outer-to-inner across loaded plugins (reverse order index) and
///   last-registered-first within each plugin module.
/// - Output hooks execute inner-to-outer across loaded plugins (forward order index) and
///   first-registered-first within each plugin module.
/// - Duplicate module entries in the plugin sequence are preserved at their respective
///   order positions so `Intercept` cuts strictly at the intercepting layer index.
#[derive(Clone, Debug, Default)]
pub struct HookIndex {
    inputs: HashMap<Arc<str>, HashMap<Arc<str>, Vec<u64>>>,
    outputs: HashMap<Arc<str>, HashMap<Arc<str>, Vec<u64>>>,
    hook_modules: HashMap<Arc<str>, HashSet<Arc<str>>>,
    plugins: Vec<Arc<str>>,
    loaded_set: HashSet<Arc<str>>,
    compiled: HashMap<Arc<str>, CompiledHookChain>,
}

impl HookIndex {
    pub fn new() -> Self {
        Self::default()
    }

    /// Register an input hook callback ID under `(module, name)`.
    ///
    /// Returns `true` if `module` is currently loaded and `name` was recompiled immediately.
    pub fn add_input(
        &mut self,
        module: impl Into<Arc<str>>,
        name: impl Into<Arc<str>>,
        cb_id: u64,
    ) -> bool {
        let mod_arc: Arc<str> = module.into();
        let name_arc: Arc<str> = name.into();
        self.hook_modules
            .entry(name_arc.clone())
            .or_default()
            .insert(mod_arc.clone());
        self.inputs
            .entry(mod_arc.clone())
            .or_default()
            .entry(name_arc.clone())
            .or_default()
            .push(cb_id);
        if self.loaded_set.contains(mod_arc.as_ref()) {
            self.compile_one(&name_arc);
            return true;
        }
        false
    }

    /// Register an output hook callback ID under `(module, name)`.
    ///
    /// Returns `true` if `module` is currently loaded and `name` was recompiled immediately.
    pub fn add_output(
        &mut self,
        module: impl Into<Arc<str>>,
        name: impl Into<Arc<str>>,
        cb_id: u64,
    ) -> bool {
        let mod_arc: Arc<str> = module.into();
        let name_arc: Arc<str> = name.into();
        self.hook_modules
            .entry(name_arc.clone())
            .or_default()
            .insert(mod_arc.clone());
        self.outputs
            .entry(mod_arc.clone())
            .or_default()
            .entry(name_arc.clone())
            .or_default()
            .push(cb_id);
        if self.loaded_set.contains(mod_arc.as_ref()) {
            self.compile_one(&name_arc);
            return true;
        }
        false
    }

    /// Recompile the sparse dispatch map for the given inner-to-outer plugin sequence.
    pub fn load<S, I>(&mut self, plugins: I)
    where
        S: Into<Arc<str>>,
        I: IntoIterator<Item = S>,
    {
        self.plugins = plugins.into_iter().map(Into::into).collect();
        self.loaded_set = self.plugins.iter().cloned().collect();
        self.compiled.clear();

        let mut in_by_name: HashMap<Arc<str>, Vec<(usize, u64)>> = HashMap::new();
        let mut out_by_name: HashMap<Arc<str>, Vec<(usize, u64)>> = HashMap::new();

        for order in (0..self.plugins.len()).rev() {
            let module = &self.plugins[order];
            if let Some(mod_inputs) = self.inputs.get(module) {
                for (name, hooks) in mod_inputs {
                    let entry = in_by_name.entry(name.clone()).or_default();
                    for &cb_id in hooks.iter().rev() {
                        entry.push((order, cb_id));
                    }
                }
            }
        }

        for (order, module) in self.plugins.iter().enumerate() {
            if let Some(mod_outputs) = self.outputs.get(module) {
                for (name, hooks) in mod_outputs {
                    let entry = out_by_name.entry(name.clone()).or_default();
                    for &cb_id in hooks {
                        entry.push((order, cb_id));
                    }
                }
            }
        }

        for (name, inputs) in in_by_name {
            let outputs = out_by_name.remove(&name).unwrap_or_default();
            self.compiled
                .insert(name, CompiledHookChain { inputs, outputs });
        }
        for (name, outputs) in out_by_name {
            self.compiled.insert(
                name,
                CompiledHookChain {
                    inputs: Vec::new(),
                    outputs,
                },
            );
        }
    }

    pub fn is_loaded(&self, module: &str) -> bool {
        self.loaded_set.contains(module)
    }

    pub fn loaded_plugins(&self) -> &[Arc<str>] {
        &self.plugins
    }

    /// Return all module names that registered any input or output hook on `name`.
    pub fn modules_for(&self, name: &str) -> HashSet<Arc<str>> {
        self.hook_modules.get(name).cloned().unwrap_or_default()
    }

    /// Return currently loaded module names that registered any input or output hook on `name`.
    pub fn loaded_modules_for(&self, name: &str) -> HashSet<Arc<str>> {
        self.hook_modules
            .get(name)
            .map(|mods| {
                mods.iter()
                    .filter(|m| self.loaded_set.contains(m.as_ref()))
                    .cloned()
                    .collect()
            })
            .unwrap_or_default()
    }

    pub fn get(&self, name: &str) -> Option<&CompiledHookChain> {
        self.compiled.get(name)
    }

    pub fn compiled_all(&self) -> &HashMap<Arc<str>, CompiledHookChain> {
        &self.compiled
    }

    pub fn compile_one(&mut self, name: &Arc<str>) -> Option<&CompiledHookChain> {
        let mut inputs: Vec<(usize, u64)> = Vec::new();
        let mut outputs: Vec<(usize, u64)> = Vec::new();

        for order in (0..self.plugins.len()).rev() {
            if let Some(hooks) = self
                .inputs
                .get(&self.plugins[order])
                .and_then(|m| m.get(name))
            {
                for &cb_id in hooks.iter().rev() {
                    inputs.push((order, cb_id));
                }
            }
        }

        for (order, module) in self.plugins.iter().enumerate() {
            if let Some(hooks) = self.outputs.get(module).and_then(|m| m.get(name)) {
                for &cb_id in hooks {
                    outputs.push((order, cb_id));
                }
            }
        }

        if inputs.is_empty() && outputs.is_empty() {
            self.compiled.remove(name);
            None
        } else {
            self.compiled
                .insert(name.clone(), CompiledHookChain { inputs, outputs });
            self.compiled.get(name)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn multi_module_and_same_module_ordering() {
        let mut idx = HookIndex::new();
        assert!(!idx.add_input("inner", "pt", 1));
        assert!(!idx.add_input("inner", "pt", 2));
        assert!(!idx.add_input("outer", "pt", 3));
        assert!(!idx.add_input("unloaded", "pt", 99));
        assert!(!idx.add_output("inner", "pt", 10));
        assert!(!idx.add_output("inner", "pt", 11));
        assert!(!idx.add_output("outer", "pt", 12));

        idx.load(["core", "inner", "middle", "outer"]);
        assert!(idx.is_loaded("inner"));
        assert!(!idx.is_loaded("unloaded"));

        let chain = idx.get("pt").expect("pt compiled");
        assert_eq!(chain.inputs, vec![(3, 3), (1, 2), (1, 1)]);
        assert_eq!(chain.outputs, vec![(1, 10), (1, 11), (3, 12)]);
        assert_eq!(idx.compiled_all().len(), 1);
    }

    #[test]
    fn late_registration_and_duplicate_modules() {
        let mut idx = HookIndex::new();
        idx.add_output("a", "dup", 1);
        idx.add_input("b", "dup", 2);
        idx.load(["core", "a", "b", "a"]);

        let chain = idx.get("dup").expect("dup compiled");
        assert_eq!(chain.inputs, vec![(2, 2)]);
        assert_eq!(chain.outputs, vec![(1, 1), (3, 1)]);

        // Late registration on loaded module triggers immediate recompile.
        assert!(idx.add_input("a", "dup", 3));
        let chain2 = idx.get("dup").expect("dup recompiled");
        assert_eq!(chain2.inputs, vec![(3, 3), (2, 2), (1, 3)]);

        // Late registration on unloaded module does not recompile.
        assert!(!idx.add_output("unloaded", "other", 4));
        assert!(idx.get("other").is_none());

        // Reloading with empty plugin list clears sparse dispatch.
        idx.load(["core"]);
        assert!(idx.compiled_all().is_empty());
    }
}

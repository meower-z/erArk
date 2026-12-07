use std::collections::BTreeMap;
use std::fmt;
use std::sync::Arc;

use crate::schema::{KeySpec, SchemaError, SchemaRegistry};

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub enum CallbackTarget {
    RustNative(Arc<str>),
    ExternalHandle(u64),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum HookKind {
    Action,
    ActionEnd,
    InputHook,
    OutputHook,
    StateRule,
    IndexMaintainer,
    KernelEvent,
}

impl HookKind {
    pub fn as_str(&self) -> &'static str {
        match self {
            HookKind::Action => "action",
            HookKind::ActionEnd => "action_end",
            HookKind::InputHook => "input_hook",
            HookKind::OutputHook => "output_hook",
            HookKind::StateRule => "state_rule",
            HookKind::IndexMaintainer => "index_maintainer",
            HookKind::KernelEvent => "kernel_event",
        }
    }
}

impl fmt::Display for HookKind {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct HookEntry {
    pub kind: HookKind,
    pub target_name: Arc<str>,
    pub callback: CallbackTarget,
    pub priority: i32,
    pub metadata: BTreeMap<Arc<str>, Arc<str>>,
}

impl HookEntry {
    pub fn new(
        kind: HookKind,
        target_name: impl Into<Arc<str>>,
        callback: CallbackTarget,
    ) -> Self {
        Self {
            kind,
            target_name: target_name.into(),
            callback,
            priority: 0,
            metadata: BTreeMap::new(),
        }
    }

    pub fn with_priority(mut self, priority: i32) -> Self {
        self.priority = priority;
        self
    }

    pub fn with_meta(mut self, key: impl Into<Arc<str>>, val: impl Into<Arc<str>>) -> Self {
        self.metadata.insert(key.into(), val.into());
        self
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct PluginManifest {
    pub name: Arc<str>,
    pub schemas: Vec<KeySpec>,
    pub hooks: Vec<HookEntry>,
}

impl PluginManifest {
    pub fn new(name: impl Into<Arc<str>>) -> Self {
        Self {
            name: name.into(),
            schemas: Vec::new(),
            hooks: Vec::new(),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum PluginError {
    EmptyPluginName,
    AlreadyLoaded(String),
    NotLoaded(String),
    EmptyHookTarget { plugin: String, kind: HookKind },
    EmptyNativeSymbol { plugin: String, target: String },
    Schema(SchemaError),
}

impl fmt::Display for PluginError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            PluginError::EmptyPluginName => write!(f, "plugin name cannot be empty"),
            PluginError::AlreadyLoaded(name) => write!(f, "plugin {name:?} is already loaded"),
            PluginError::NotLoaded(name) => write!(f, "plugin {name:?} is not loaded"),
            PluginError::EmptyHookTarget { plugin, kind } => {
                write!(f, "plugin {plugin:?} has empty target name for {kind} hook")
            }
            PluginError::EmptyNativeSymbol { plugin, target } => write!(
                f,
                "plugin {plugin:?} hook {target:?} has empty RustNative symbol"
            ),
            PluginError::Schema(err) => write!(f, "plugin schema error: {err}"),
        }
    }
}

impl std::error::Error for PluginError {}

impl From<SchemaError> for PluginError {
    fn from(value: SchemaError) -> Self {
        PluginError::Schema(value)
    }
}

#[derive(Clone, Debug, Default)]
pub struct PluginRegistry {
    order: Vec<Arc<str>>,
    manifests: BTreeMap<Arc<str>, PluginManifest>,
    schemas: SchemaRegistry,
}

impl PluginRegistry {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn load(&mut self, manifest: PluginManifest) -> Result<(), PluginError> {
        if manifest.name.is_empty() {
            return Err(PluginError::EmptyPluginName);
        }
        if self.manifests.contains_key(&manifest.name) {
            return Err(PluginError::AlreadyLoaded(manifest.name.to_string()));
        }
        for hook in &manifest.hooks {
            if hook.target_name.is_empty() {
                return Err(PluginError::EmptyHookTarget {
                    plugin: manifest.name.to_string(),
                    kind: hook.kind,
                });
            }
            if let CallbackTarget::RustNative(sym) = &hook.callback {
                if sym.is_empty() {
                    return Err(PluginError::EmptyNativeSymbol {
                        plugin: manifest.name.to_string(),
                        target: hook.target_name.to_string(),
                    });
                }
            }
        }
        let snap = self.schemas.snapshot();
        for spec in &manifest.schemas {
            if let Err(err) = self.schemas.register_key(spec.clone()) {
                self.schemas.rollback(snap);
                return Err(PluginError::Schema(err));
            }
        }
        let name = manifest.name.clone();
        self.order.push(name.clone());
        self.manifests.insert(name, manifest);
        Ok(())
    }

    pub fn unload(&mut self, name: &str) -> Result<PluginManifest, PluginError> {
        let Some(removed) = self.manifests.remove(name) else {
            return Err(PluginError::NotLoaded(name.to_string()));
        };
        self.order.retain(|n| n.as_ref() != name);
        let mut rebuilt = SchemaRegistry::new();
        for loaded_name in &self.order {
            let manifest = &self.manifests[loaded_name];
            for spec in &manifest.schemas {
                rebuilt.register_key(spec.clone())?;
            }
        }
        self.schemas = rebuilt;
        Ok(removed)
    }

    pub fn loaded_plugins(&self) -> &[Arc<str>] {
        &self.order
    }

    pub fn get(&self, name: &str) -> Option<&PluginManifest> {
        self.manifests.get(name)
    }

    pub fn schemas(&self) -> &SchemaRegistry {
        &self.schemas
    }

    pub fn hooks_by_kind(&self, kind: HookKind) -> Vec<(&Arc<str>, &HookEntry)> {
        let mut out = Vec::new();
        for name in &self.order {
            let manifest = &self.manifests[name];
            for hook in &manifest.hooks {
                if hook.kind == kind {
                    out.push((name, hook));
                }
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::schema::{FieldType, KeyScope};
    use crate::value::Value;

    #[test]
    fn deterministic_load_rollback_and_unload() {
        let mut reg = PluginRegistry::new();

        let mut p1 = PluginManifest::new("plugin_a");
        p1.schemas.push(KeySpec::new(
            "counter",
            KeyScope::Global,
            FieldType::Int,
            Value::from(0i64),
            false,
        ));
        p1.hooks.push(HookEntry::new(
            HookKind::Action,
            "tick",
            CallbackTarget::RustNative(Arc::from("plugin_a::on_tick")),
        ));
        reg.load(p1).unwrap();

        // Duplicate plugin name rejected.
        assert!(matches!(
            reg.load(PluginManifest::new("plugin_a")),
            Err(PluginError::AlreadyLoaded(_))
        ));

        // Conflicting schema rolls back partial registrations cleanly.
        let mut bad = PluginManifest::new("plugin_bad");
        bad.schemas.push(KeySpec::new(
            "new_key",
            KeyScope::Global,
            FieldType::Bool,
            Value::Bool(true),
            false,
        ));
        bad.schemas.push(KeySpec::new(
            "counter",
            KeyScope::Global,
            FieldType::Int,
            Value::from(1i64),
            false,
        ));
        assert!(matches!(reg.load(bad), Err(PluginError::Schema(_))));
        assert!(reg.get("plugin_bad").is_none());
        assert!(reg.schemas().slot_of(KeyScope::Global, "new_key").is_none());

        // External handle callback plugin loads cleanly and unloads cleanly.
        let mut p2 = PluginManifest::new("plugin_ext");
        p2.schemas.push(KeySpec::new(
            "flag",
            KeyScope::Character,
            FieldType::Bool,
            Value::Bool(false),
            false,
        ));
        p2.hooks.push(HookEntry::new(
            HookKind::InputHook,
            "before_step",
            CallbackTarget::ExternalHandle(77),
        ));
        reg.load(p2).unwrap();
        assert_eq!(reg.loaded_plugins().len(), 2);
        assert!(reg.schemas().slot_of(KeyScope::Character, "flag").is_some());

        let removed = reg.unload("plugin_ext").unwrap();
        assert_eq!(removed.name.as_ref(), "plugin_ext");
        assert_eq!(reg.loaded_plugins().len(), 1);
        assert!(reg.schemas().slot_of(KeyScope::Character, "flag").is_none());
        assert!(reg.schemas().slot_of(KeyScope::Global, "counter").is_some());
    }
}

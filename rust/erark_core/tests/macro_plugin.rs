use erark_core::{
    CallbackTarget, FieldType, HookKind, KeyScope, PluginRegistry, Rational, Value,
};
use erark_macros::erark_plugin;

#[erark_plugin("demo_macro_plugin")]
mod demo_plugin {
    use erark_core::{FieldType, Rational, Value};

    #[state_schema(
        scope = "global",
        key = "demo.counter",
        field_type = FieldType::Int,
        default = Value::from(0i64),
        has_rule = true
    )]
    pub const COUNTER_KEY: &str = "demo.counter";

    #[state_schema(
        scope = "character",
        key = "demo.ratio",
        field_type = FieldType::Rational,
        default = Value::Rational(Rational::one())
    )]
    pub const RATIO_KEY: &str = "demo.ratio";

    #[action("demo.step", priority = 5)]
    pub fn handle_step(x: i64) -> i64 {
        x + 1
    }

    #[action_end("demo.step")]
    pub fn handle_step_end() {}

    #[input_hook("kernel.before_step", priority = -10)]
    pub fn on_before_step() {}

    #[output_hook("kernel.after_step")]
    pub fn on_after_step() {}

    #[state_rule("demo.counter")]
    pub fn clamp_counter(v: i64) -> i64 {
        v.max(0)
    }

    #[index_maintainer("demo.by_ratio", scope = "character", watches = ["demo.ratio"])]
    pub fn maintain_ratio_index() {}

    #[kernel_event("kernel.reset")]
    pub fn on_reset() {}
}

#[test]
fn macro_plugin_preserves_plain_rust_and_emits_manifest() {
    // Plain Rust items remain completely untouched and directly callable.
    assert_eq!(demo_plugin::COUNTER_KEY, "demo.counter");
    assert_eq!(demo_plugin::RATIO_KEY, "demo.ratio");
    assert_eq!(demo_plugin::handle_step(41), 42);
    demo_plugin::handle_step_end();
    demo_plugin::on_before_step();
    demo_plugin::on_after_step();
    assert_eq!(demo_plugin::clamp_counter(-5), 0);
    demo_plugin::maintain_ratio_index();
    demo_plugin::on_reset();

    let manifest = demo_plugin::plugin_manifest();
    assert_eq!(manifest.name.as_ref(), "demo_macro_plugin");
    assert_eq!(manifest.schemas.len(), 2);
    assert_eq!(manifest.schemas[0].name.as_ref(), "demo.counter");
    assert_eq!(manifest.schemas[0].scope, KeyScope::Global);
    assert_eq!(manifest.schemas[0].field_type, FieldType::Int);
    assert!(manifest.schemas[0].has_rule);
    assert_eq!(manifest.schemas[1].name.as_ref(), "demo.ratio");
    assert_eq!(manifest.schemas[1].scope, KeyScope::Character);
    assert_eq!(
        manifest.schemas[1].default,
        Value::Rational(Rational::one())
    );
    assert!(!manifest.schemas[1].has_rule);

    assert_eq!(manifest.hooks.len(), 7);
    let kinds: Vec<HookKind> = manifest.hooks.iter().map(|h| h.kind).collect();
    assert_eq!(
        kinds,
        vec![
            HookKind::Action,
            HookKind::ActionEnd,
            HookKind::InputHook,
            HookKind::OutputHook,
            HookKind::StateRule,
            HookKind::IndexMaintainer,
            HookKind::KernelEvent,
        ]
    );
    assert_eq!(manifest.hooks[0].priority, 5);
    assert_eq!(
        manifest.hooks[0].callback,
        CallbackTarget::RustNative("demo_macro_plugin::handle_step".into())
    );
    assert_eq!(manifest.hooks[2].priority, -10);
    assert_eq!(
        manifest.hooks[5].metadata.get("scope").map(|s| s.as_ref()),
        Some("character")
    );
    assert_eq!(
        manifest.hooks[5].metadata.get("watches").map(|s| s.as_ref()),
        Some("demo.ratio")
    );

    // Manifest loads cleanly into PluginRegistry and registers schemas deterministically.
    let mut registry = PluginRegistry::new();
    registry.load(manifest).unwrap();
    assert!(registry
        .schemas()
        .slot_of(KeyScope::Global, "demo.counter")
        .is_some());
    assert!(registry
        .schemas()
        .slot_of(KeyScope::Character, "demo.ratio")
        .is_some());
}

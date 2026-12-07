use proc_macro::TokenStream;
use proc_macro2::TokenStream as TokenStream2;
use quote::quote;
use syn::parse::{Parse, ParseStream};
use syn::spanned::Spanned;
use syn::{
    Attribute, Expr, Ident, Item, ItemMod, LitBool, LitInt, LitStr, Token, bracketed,
    parse_macro_input,
};

struct PluginArgs {
    name: Option<LitStr>,
}

impl Parse for PluginArgs {
    fn parse(input: ParseStream<'_>) -> syn::Result<Self> {
        if input.is_empty() {
            return Ok(Self { name: None });
        }
        if input.peek(LitStr) {
            let lit: LitStr = input.parse()?;
            if lit.value().is_empty() {
                return Err(syn::Error::new(lit.span(), "plugin name cannot be empty"));
            }
            if !input.is_empty() {
                return Err(input.error("unexpected trailing tokens in #[erark_plugin(...)]"));
            }
            return Ok(Self { name: Some(lit) });
        }
        let key: Ident = input.parse()?;
        if key != "name" {
            return Err(syn::Error::new(
                key.span(),
                format!("unknown argument `{key}` in #[erark_plugin(...)], expected `name`"),
            ));
        }
        input.parse::<Token![=]>()?;
        let lit: LitStr = input.parse()?;
        if lit.value().is_empty() {
            return Err(syn::Error::new(lit.span(), "plugin name cannot be empty"));
        }
        if !input.is_empty() {
            return Err(input.error("unexpected trailing tokens in #[erark_plugin(...)]"));
        }
        Ok(Self { name: Some(lit) })
    }
}

struct StateSchemaArgs {
    scope: LitStr,
    key: LitStr,
    field_type: Expr,
    default: Expr,
    has_rule: bool,
}

impl Parse for StateSchemaArgs {
    fn parse(input: ParseStream<'_>) -> syn::Result<Self> {
        let mut scope: Option<LitStr> = None;
        let mut key: Option<LitStr> = None;
        let mut field_type: Option<Expr> = None;
        let mut default: Option<Expr> = None;
        let mut has_rule: Option<LitBool> = None;

        while !input.is_empty() {
            let ident: Ident = input.parse()?;
            input.parse::<Token![=]>()?;
            match ident.to_string().as_str() {
                "scope" => {
                    let lit: LitStr = input.parse()?;
                    match lit.value().as_str() {
                        "global" | "character" => {}
                        other => {
                            return Err(syn::Error::new(
                                lit.span(),
                                format!(
                                    "invalid scope {other:?}, expected \"global\" or \"character\""
                                ),
                            ));
                        }
                    }
                    scope = Some(lit);
                }
                "key" => {
                    let lit: LitStr = input.parse()?;
                    if lit.value().is_empty() {
                        return Err(syn::Error::new(lit.span(), "schema key cannot be empty"));
                    }
                    key = Some(lit);
                }
                "field_type" => {
                    field_type = Some(input.parse()?);
                }
                "default" => {
                    default = Some(input.parse()?);
                }
                "has_rule" => {
                    has_rule = Some(input.parse()?);
                }
                other => {
                    return Err(syn::Error::new(
                        ident.span(),
                        format!(
                            "unknown #[state_schema] argument `{other}`; expected scope, key, field_type, default, or has_rule"
                        ),
                    ));
                }
            }
            if input.peek(Token![,]) {
                input.parse::<Token![,]>()?;
            } else if !input.is_empty() {
                return Err(input.error("expected `,` between #[state_schema] arguments"));
            }
        }

        let scope = scope
            .ok_or_else(|| input.error("missing required argument `scope` in #[state_schema]"))?;
        let key = key
            .ok_or_else(|| input.error("missing required argument `key` in #[state_schema]"))?;
        let field_type = field_type.ok_or_else(|| {
            input.error("missing required argument `field_type` in #[state_schema]")
        })?;
        let default = default
            .ok_or_else(|| input.error("missing required argument `default` in #[state_schema]"))?;
        Ok(Self {
            scope,
            key,
            field_type,
            default,
            has_rule: has_rule.map(|b| b.value).unwrap_or(false),
        })
    }
}

struct HookArgs {
    target: LitStr,
    priority: i32,
    scope: Option<LitStr>,
    watches: Vec<LitStr>,
}

fn parse_signed_i32(input: ParseStream<'_>) -> syn::Result<i32> {
    let neg = if input.peek(Token![-]) {
        input.parse::<Token![-]>()?;
        true
    } else {
        false
    };
    let lit: LitInt = input.parse()?;
    let val = if neg {
        format!("-{}", lit.base10_digits())
            .parse::<i32>()
            .map_err(|e| syn::Error::new(lit.span(), e))?
    } else {
        lit.base10_parse::<i32>()?
    };
    Ok(val)
}

impl Parse for HookArgs {
    fn parse(input: ParseStream<'_>) -> syn::Result<Self> {
        let target: LitStr = input.parse()?;
        if target.value().is_empty() {
            return Err(syn::Error::new(
                target.span(),
                "hook target name cannot be empty",
            ));
        }
        let mut priority = 0i32;
        let mut scope: Option<LitStr> = None;
        let mut watches: Vec<LitStr> = Vec::new();

        while input.peek(Token![,]) {
            input.parse::<Token![,]>()?;
            if input.is_empty() {
                break;
            }
            let ident: Ident = input.parse()?;
            input.parse::<Token![=]>()?;
            match ident.to_string().as_str() {
                "priority" => {
                    priority = parse_signed_i32(input)?;
                }
                "scope" => {
                    let lit: LitStr = input.parse()?;
                    match lit.value().as_str() {
                        "global" | "character" => {}
                        other => {
                            return Err(syn::Error::new(
                                lit.span(),
                                format!(
                                    "invalid scope {other:?}, expected \"global\" or \"character\""
                                ),
                            ));
                        }
                    }
                    scope = Some(lit);
                }
                "watches" => {
                    let content;
                    bracketed!(content in input);
                    while !content.is_empty() {
                        let key: LitStr = content.parse()?;
                        if key.value().is_empty() {
                            return Err(syn::Error::new(
                                key.span(),
                                "watched key name cannot be empty",
                            ));
                        }
                        watches.push(key);
                        if content.peek(Token![,]) {
                            content.parse::<Token![,]>()?;
                        } else if !content.is_empty() {
                            return Err(content.error("expected `,` in `watches` list"));
                        }
                    }
                }
                other => {
                    return Err(syn::Error::new(
                        ident.span(),
                        format!(
                            "unknown hook argument `{other}`; expected priority, scope, or watches"
                        ),
                    ));
                }
            }
        }
        if !input.is_empty() {
            return Err(input.error("unexpected trailing tokens in hook attribute"));
        }

        Ok(Self {
            target,
            priority,
            scope,
            watches,
        })
    }
}

fn hook_kind_tokens(attr_name: &str) -> Option<TokenStream2> {
    match attr_name {
        "action" => Some(quote!(::erark_core::HookKind::Action)),
        "action_end" => Some(quote!(::erark_core::HookKind::ActionEnd)),
        "input_hook" => Some(quote!(::erark_core::HookKind::InputHook)),
        "output_hook" => Some(quote!(::erark_core::HookKind::OutputHook)),
        "state_rule" => Some(quote!(::erark_core::HookKind::StateRule)),
        "index_maintainer" => Some(quote!(::erark_core::HookKind::IndexMaintainer)),
        "kernel_event" => Some(quote!(::erark_core::HookKind::KernelEvent)),
        _ => None,
    }
}

fn item_attrs_mut(item: &mut Item) -> Option<&mut Vec<Attribute>> {
    match item {
        Item::Const(i) => Some(&mut i.attrs),
        Item::Enum(i) => Some(&mut i.attrs),
        Item::Fn(i) => Some(&mut i.attrs),
        Item::Mod(i) => Some(&mut i.attrs),
        Item::Static(i) => Some(&mut i.attrs),
        Item::Struct(i) => Some(&mut i.attrs),
        Item::Trait(i) => Some(&mut i.attrs),
        Item::Type(i) => Some(&mut i.attrs),
        Item::Use(i) => Some(&mut i.attrs),
        _ => None,
    }
}

fn expand_erark_plugin(args: PluginArgs, mut module: ItemMod) -> syn::Result<TokenStream2> {
    let Some((_, ref mut items)) = module.content else {
        return Err(syn::Error::new(
            module.span(),
            "#[erark_plugin] requires an inline `mod name { ... }` block",
        ));
    };

    let plugin_name = args
        .name
        .map(|lit| lit.value())
        .unwrap_or_else(|| module.ident.to_string());

    let mut schema_pushes: Vec<TokenStream2> = Vec::new();
    let mut hook_pushes: Vec<TokenStream2> = Vec::new();

    for item in items.iter_mut() {
        if let Item::Fn(func) = item {
            if func.sig.ident == "plugin_manifest" {
                return Err(syn::Error::new(
                    func.sig.ident.span(),
                    "#[erark_plugin] generates `pub fn plugin_manifest()`; remove the manual definition",
                ));
            }
        }

        let fn_ident = match item {
            Item::Fn(func) => Some(func.sig.ident.clone()),
            _ => None,
        };
        let item_span = item.span();

        let Some(attrs) = item_attrs_mut(item) else {
            continue;
        };

        let mut kept_attrs = Vec::with_capacity(attrs.len());
        for attr in attrs.drain(..) {
            let Some(attr_ident) = attr.path().get_ident() else {
                kept_attrs.push(attr);
                continue;
            };
            let attr_name = attr_ident.to_string();

            if attr_name == "state_schema" {
                let parsed: StateSchemaArgs = attr.parse_args()?;
                let scope_tok = match parsed.scope.value().as_str() {
                    "global" => quote!(::erark_core::KeyScope::Global),
                    "character" => quote!(::erark_core::KeyScope::Character),
                    _ => unreachable!("validated during parsing"),
                };
                let key_lit = parsed.key;
                let field_type = parsed.field_type;
                let default = parsed.default;
                let has_rule = parsed.has_rule;
                schema_pushes.push(quote! {
                    manifest.schemas.push(::erark_core::KeySpec::new(
                        #key_lit,
                        #scope_tok,
                        #field_type,
                        #default,
                        #has_rule,
                    ));
                });
                continue;
            }

            if let Some(kind_tok) = hook_kind_tokens(&attr_name) {
                let Some(ref ident) = fn_ident else {
                    return Err(syn::Error::new(
                        item_span,
                        format!("#[{attr_name}(...)] may only be applied to `fn` items"),
                    ));
                };
                let parsed: HookArgs = attr.parse_args()?;
                if attr_name != "index_maintainer"
                    && (parsed.scope.is_some() || !parsed.watches.is_empty())
                {
                    return Err(syn::Error::new(
                        attr.span(),
                        format!(
                            "`scope` and `watches` arguments are only valid on #[index_maintainer(...)]"
                        ),
                    ));
                }
                let target_lit = parsed.target;
                let priority = parsed.priority;
                let symbol = format!("{plugin_name}::{ident}");
                let mut meta_inserts: Vec<TokenStream2> = Vec::new();
                if let Some(scope_lit) = parsed.scope {
                    meta_inserts.push(quote! {
                        entry = entry.with_meta("scope", #scope_lit);
                    });
                }
                if !parsed.watches.is_empty() {
                    let joined = parsed
                        .watches
                        .iter()
                        .map(|w| w.value())
                        .collect::<Vec<_>>()
                        .join(",");
                    meta_inserts.push(quote! {
                        entry = entry.with_meta("watches", #joined);
                    });
                }
                hook_pushes.push(quote! {
                    {
                        let mut entry = ::erark_core::HookEntry::new(
                            #kind_tok,
                            #target_lit,
                            ::erark_core::CallbackTarget::RustNative(::std::sync::Arc::from(#symbol)),
                        )
                        .with_priority(#priority);
                        #(#meta_inserts)*
                        manifest.hooks.push(entry);
                    }
                });
                continue;
            }

            kept_attrs.push(attr);
        }
        *attrs = kept_attrs;
    }

    let manifest_fn: Item = syn::parse2(quote! {
        pub fn plugin_manifest() -> ::erark_core::PluginManifest {
            let mut manifest = ::erark_core::PluginManifest::new(#plugin_name);
            #(#schema_pushes)*
            #(#hook_pushes)*
            manifest
        }
    })?;
    items.push(manifest_fn);

    Ok(quote!(#module))
}

/// Transparent attribute macro for Rust plugins.
///
/// Scans items inside an inline `mod` for `#[state_schema(...)]`, `#[action("...")]`,
/// `#[action_end("...")]`, `#[input_hook("...")]`, `#[output_hook("...")]`,
/// `#[state_rule("...")]`, `#[index_maintainer(...)]`, and `#[kernel_event("...")]`,
/// keeps every item body untouched as plain Rust, and appends `pub fn plugin_manifest()`.
#[proc_macro_attribute]
pub fn erark_plugin(attr: TokenStream, item: TokenStream) -> TokenStream {
    let args = parse_macro_input!(attr as PluginArgs);
    let module = parse_macro_input!(item as ItemMod);
    match expand_erark_plugin(args, module) {
        Ok(tokens) => tokens.into(),
        Err(err) => err.to_compile_error().into(),
    }
}

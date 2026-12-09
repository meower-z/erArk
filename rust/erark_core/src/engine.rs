use std::cell::RefCell;
use std::collections::{BTreeSet, HashMap, HashSet};
use std::fmt;
use std::sync::Arc;

use crate::commit::{
    CommitCause, CommitDelta, CommitRouter, MaintainerEntry, NativeMaintainer, WatchSpec,
    build_delta_with_cause,
};
use crate::hooks::HookIndex;
use crate::lifecycle::{EventTableCore, LifecycleError, PluginLifecycleCore};
use crate::scheduler::{ActionMeta, ActionSchedulerCore};
use crate::slot::Slot;
use crate::state::{Action, ActionStatus, GameState, StateBatch, StateError};
use crate::triggers::{
    EventConfig, OrderMode, SortKey, TriggerError, TriggerEventScope, TriggerTrackerCore,
};
use crate::value::{IntVal, PersistentMap, Value};

pub const CYCLE_LIMIT: u64 = 2000;
pub const IDLE_ACTION: &str = "kernel.Idle";
pub const HOOK_PICK_NEXT_ACTION: &str = "kernel.PickNextAction";
pub const HOOK_START_ACTION: &str = "kernel.StartAction";
pub const HOOK_END_ACTION: &str = "kernel.EndAction";
pub const HOOK_CLAMP_TIME_ELAPSE: &str = "kernel.ClampTimeElapse";
pub const HOOK_TIME_ELAPSE: &str = "kernel.TimeElapse";
pub const HOOK_APPLY_EFFECTS: &str = "kernel.ApplyEffects";
pub const HOOK_RESET: &str = "kernel.Reset";
pub const HOOK_STEP_FAILED: &str = "kernel.StepFailed";

/// Execution phase of the kernel step loop.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash)]
pub enum StepPhase {
    #[default]
    Idle,
    Pick,
    Settle,
}

impl StepPhase {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Idle => "idle",
            Self::Pick => "pick",
            Self::Settle => "settle",
        }
    }
}

/// Errors produced by the pure-Rust kernel step engine.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum EngineError {
    StepInsideStep,
    LoadInsideStep,
    UnloadInsideStep,
    LifecycleReentrancy(String),
    ResetInSettlement,
    ResetInLifecycle,
    HookOnlyDirectCall(String),
    HookSealed(String),
    InvalidArgument(String),
    UnregisteredAction(String),
    ActionAlreadyHasEnd(String),
    InvalidActionStatus(String),
    ActionIdMismatch { expected: String, actual: String },
    InvalidPickResult(String),
    InvalidClampEnd { got: String, start: i64, end: i64 },
    ClockChangedByReset,
    ClockChangedByMaintainer,
    RuleKeyDirectChange(String),
    MissingRuleOwner(String),
    DuplicateRuleOwner { key: String, owner: String },
    StateChangeMismatch(String),
    InvalidRuleReturn(String),
    InvalidBodyReturn(String),
    UnknownHookPoint(String),
    TriggerReturnedFalse(String),
    EventStillTrue { name: String, data: String },
    EventCycle(u64),
    DroppedChanges(String),
    PickAborted,
    NoFutureActions,
    State(StateError),
    Lifecycle(LifecycleError),
    Trigger(TriggerError),
    HostError(String),
}

impl fmt::Display for EngineError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::StepInsideStep => write!(f, "step() inside a step"),
            Self::LoadInsideStep => write!(f, "load() inside a step"),
            Self::UnloadInsideStep => write!(f, "unload() inside a step"),
            Self::LifecycleReentrancy(op) => write!(f, "{op} inside a lifecycle callback"),
            Self::ResetInSettlement => write!(f, "reset_state is forbidden during settlement"),
            Self::ResetInLifecycle => write!(f, "reset_state() inside a lifecycle callback"),
            Self::HookOnlyDirectCall(name) => {
                write!(f, "{name} is called only by the kernel loop")
            }
            Self::HookSealed(msg) => write!(f, "{msg}"),
            Self::InvalidArgument(msg) => write!(f, "{msg}"),
            Self::UnregisteredAction(name) => write!(f, "{name} is not a registered action"),
            Self::ActionAlreadyHasEnd(name) => write!(f, "{name} already has an end"),
            Self::InvalidActionStatus(msg) => write!(f, "{msg}"),
            Self::ActionIdMismatch { expected, actual } => {
                write!(f, "{expected} got an action of {actual}")
            }
            Self::InvalidPickResult(msg) => write!(f, "{msg}"),
            Self::InvalidClampEnd { got, start, end } => write!(
                f,
                "clamp_time_elapse returned {got}, expected int in [{start}, {end}]"
            ),
            Self::ClockChangedByReset => write!(f, "a Reset hook changed the clock"),
            Self::ClockChangedByMaintainer => write!(f, "on_commit hook changed the clock"),
            Self::RuleKeyDirectChange(key) => {
                write!(f, "{key} changes only by its owner's rule")
            }
            Self::MissingRuleOwner(key) => write!(f, "{key} has no owner's rule"),
            Self::DuplicateRuleOwner { key, owner } => write!(f, "{key} is owned by {owner}"),
            Self::StateChangeMismatch(msg) => write!(f, "{msg}"),
            Self::InvalidRuleReturn(msg) => write!(f, "{msg}"),
            Self::InvalidBodyReturn(msg) => write!(f, "{msg}"),
            Self::UnknownHookPoint(name) => write!(f, "unknown hook point {name:?}"),
            Self::TriggerReturnedFalse(name) => {
                write!(f, "{name}'s trigger returned False, not None")
            }
            Self::EventStillTrue { name, data } => {
                write!(f, "{name} for {data} is still true")
            }
            Self::EventCycle(limit) => {
                write!(
                    f,
                    "exceeded {limit} consecutive event or action-end steps without action start or time elapse"
                )
            }
            Self::DroppedChanges(msg) => write!(f, "{msg}"),
            Self::PickAborted => write!(f, "pick aborted by reset_state"),
            Self::NoFutureActions => write!(f, "min() iterable argument is empty"),
            Self::State(err) => write!(f, "{err}"),
            Self::Lifecycle(err) => write!(f, "{err}"),
            Self::Trigger(err) => write!(f, "{err}"),
            Self::HostError(msg) => write!(f, "{msg}"),
        }
    }
}

impl std::error::Error for EngineError {}

impl From<StateError> for EngineError {
    fn from(value: StateError) -> Self {
        match value {
            StateError::ClockChangedByMaintainer => Self::ClockChangedByMaintainer,
            other => Self::State(other),
        }
    }
}

impl From<LifecycleError> for EngineError {
    fn from(value: LifecycleError) -> Self {
        Self::Lifecycle(value)
    }
}

impl From<TriggerError> for EngineError {
    fn from(value: TriggerError) -> Self {
        Self::Trigger(value)
    }
}

/// Payload for rule-governed `Effect::Change`.
#[derive(Clone, Debug, PartialEq)]
pub struct ChangePayload {
    pub who: Option<Arc<str>>,
    pub key: Arc<str>,
    pub op: Arc<str>,
    pub operand: Value,
    pub reason: Value,
}

/// Immutable kernel effect variants matching `Script/Kernel/effects.py`.
#[derive(Clone, Debug, PartialEq)]
pub enum Effect {
    StateChange {
        who: Option<Arc<str>>,
        key: Arc<str>,
        old: Value,
        new: Value,
    },
    Change(ChangePayload),
    Interrupt {
        who: Arc<str>,
    },
    AddCharacter {
        who: Arc<str>,
        data: PersistentMap,
    },
    RemoveCharacter {
        who: Arc<str>,
    },
    Notice {
        port: Arc<str>,
        args: Vec<HookValue>,
    },
}

/// Typed value flowing across `Native | Host` hook points.
#[derive(Clone, Debug, PartialEq)]
pub enum HookValue {
    Value(Value),
    Action(Action),
    GameState(GameState),
    Effect(Effect),
    Effects(Vec<Effect>),
    Tuple(Vec<HookValue>),
}

impl HookValue {
    pub fn as_i64(&self) -> Option<i64> {
        match self {
            Self::Value(Value::Int(IntVal::Small(n))) => Some(*n),
            _ => None,
        }
    }

    pub fn as_str(&self) -> Option<&str> {
        match self {
            Self::Value(Value::Str(s)) => Some(s.as_ref()),
            _ => None,
        }
    }

    pub fn into_action(self) -> Result<Action, EngineError> {
        match self {
            Self::Action(act) => Ok(act),
            other => Err(EngineError::InvalidBodyReturn(format!(
                "expected Action, got {other:?}"
            ))),
        }
    }

    pub fn into_game_state(self) -> Result<GameState, EngineError> {
        match self {
            Self::GameState(game) => Ok(game),
            other => Err(EngineError::InvalidBodyReturn(format!(
                "expected GameState, got {other:?}"
            ))),
        }
    }

    pub fn into_effects(self) -> Result<Vec<Effect>, EngineError> {
        match self {
            Self::Effects(effs) => Ok(effs),
            Self::Effect(e) => Ok(vec![e]),
            Self::Tuple(parts) => {
                let mut out = Vec::new();
                for part in parts {
                    out.extend(part.into_effects()?);
                }
                Ok(out)
            }
            Self::Value(Value::Seq(seq)) if seq.is_empty() => Ok(Vec::new()),
            other => Err(EngineError::InvalidBodyReturn(format!(
                "expected Effects, got {other:?}"
            ))),
        }
    }
}

/// Return outcome of an input hook: continue with transformed args or intercept with result.
#[derive(Clone, Debug, PartialEq)]
pub enum InputOutcome {
    Continue(Vec<HookValue>),
    Intercept(HookValue),
}

/// Read-only kernel context view exposed to native Rust callbacks without borrowing `&mut KernelEngine`.
#[derive(Clone, Debug)]
pub struct KernelView {
    pub boundary: GameState,
    pub state_clock: i64,
    pub sub: u64,
    pub phase: StepPhase,
    pub current_action: Option<Action>,
}

impl KernelView {
    pub fn state(&self) -> &GameState {
        &self.boundary
    }

    pub fn clock(&self) -> i64 {
        self.boundary.clock
    }

    pub fn instant(&self) -> (i64, u64) {
        (self.boundary.clock, self.sub)
    }

    pub fn in_settlement(&self) -> bool {
        self.phase == StepPhase::Settle
    }

    pub fn current_action(&self) -> Option<&Action> {
        self.current_action.as_ref()
    }

    pub fn new_action(
        &self,
        action_id: impl Into<Arc<str>>,
        who: impl Into<Arc<str>>,
        duration: i64,
        data: Value,
    ) -> Result<Action, StateError> {
        Action::in_progress(who, action_id, data, self.state_clock, duration)
    }
}

/// Fine-grained read-tracking view over `&GameState` for pure-Rust native event triggers.
pub struct TrackedState<'a> {
    game: &'a GameState,
    reads: RefCell<Vec<Slot>>,
}

impl<'a> TrackedState<'a> {
    pub fn new(game: &'a GameState) -> Self {
        Self {
            game,
            reads: RefCell::new(Vec::new()),
        }
    }

    pub fn raw(&self) -> &'a GameState {
        self.game
    }

    pub fn mark_untracked(&self) {
        self.reads.borrow_mut().push(Slot::Untracked);
    }

    pub fn clock(&self) -> i64 {
        self.reads.borrow_mut().push(Slot::Clock);
        self.game.clock
    }

    pub fn value(&self, who: Option<&str>, key: &str) -> Result<Option<&'a Value>, StateError> {
        match who {
            None => {
                self.reads.borrow_mut().push(Slot::global(key));
                Ok(self.game.data.get(key))
            }
            Some(w) => {
                self.reads.borrow_mut().push(Slot::char_key(w, key));
                let ch = self
                    .game
                    .characters
                    .get(w)
                    .ok_or_else(|| StateError::CharacterNotFound(w.to_string()))?;
                Ok(ch.data.get(key))
            }
        }
    }

    pub fn global_contains(&self, key: &str) -> bool {
        self.reads.borrow_mut().push(Slot::global_present(key));
        self.game.data.contains_key(key)
    }

    pub fn global_sub(&self, key: &str, sub: &str) -> Option<&'a Value> {
        match self.game.data.get(key) {
            Some(Value::Map(m)) => {
                self.reads.borrow_mut().push(Slot::global_sub(key, sub));
                m.get(sub)
            }
            _ => {
                self.reads.borrow_mut().push(Slot::global(key));
                None
            }
        }
    }

    pub fn index_value(&self, key: &str) -> Option<&'a Value> {
        self.reads.borrow_mut().push(Slot::index(key));
        self.game.index.get(key)
    }

    pub fn index_sub(&self, key: &str, sub: &str) -> Option<&'a Value> {
        match self.game.index.get(key) {
            Some(Value::Map(m)) => {
                self.reads.borrow_mut().push(Slot::index_sub(key, sub));
                m.get(sub)
            }
            _ => {
                self.reads.borrow_mut().push(Slot::index(key));
                None
            }
        }
    }

    pub fn character_exists(&self, who: &str) -> bool {
        self.reads.borrow_mut().push(Slot::char_exists(who));
        self.game.characters.contains_key(who)
    }

    pub fn action_of(&self, who: &str) -> Option<&'a Action> {
        self.reads.borrow_mut().push(Slot::char_action(who));
        self.game.characters.get(who).map(|c| &c.action)
    }

    pub fn roster_keys(&self) -> Vec<Arc<str>> {
        self.reads.borrow_mut().push(Slot::Roster);
        self.game
            .characters
            .sorted_entries()
            .into_iter()
            .map(|(k, _)| k.clone())
            .collect()
    }

    pub fn into_reads(self) -> Vec<Slot> {
        self.reads.into_inner()
    }
}

/// Pure-Rust native callback function types.
pub type NativeInputHook =
    Arc<dyn Fn(&KernelView, Vec<HookValue>) -> Result<InputOutcome, EngineError> + Send + Sync>;
pub type NativeOutputHook =
    Arc<dyn Fn(&KernelView, HookValue) -> Result<HookValue, EngineError> + Send + Sync>;
pub type NativeBody =
    Arc<dyn Fn(&KernelView, Vec<HookValue>) -> Result<HookValue, EngineError> + Send + Sync>;
pub type NativeTrigger =
    Arc<dyn Fn(&TrackedState<'_>, Option<&str>) -> Result<Option<Value>, EngineError> + Send + Sync>;
pub type NativeLifecycle = Arc<dyn Fn() -> Result<(), EngineError> + Send + Sync>;

/// Unified `Native | Host` input hook callback.
#[derive(Clone)]
pub enum InputCallback {
    Native(NativeInputHook),
    Host(u64),
}

/// Unified `Native | Host` output hook callback.
#[derive(Clone)]
pub enum OutputCallback {
    Native(NativeOutputHook),
    Host(u64),
}

/// Unified `Native | Host` hook body callback.
#[derive(Clone)]
pub enum BodyCallback {
    Native(NativeBody),
    Host(u64),
}

/// Unified `Native | Host` event trigger callback.
#[derive(Clone)]
pub enum TriggerCallback {
    Native(NativeTrigger),
    Host(u64),
}

/// Unified `Native | Host` plugin lifecycle callback.
#[derive(Clone)]
pub enum LifecycleCallbackEntry {
    Native(NativeLifecycle),
    Host(u64),
}

/// Event specification registered with `KernelEngine`.
#[derive(Clone)]
pub struct EventSpecCore {
    pub name: Arc<str>,
    pub scope: TriggerEventScope,
    pub order_mode: OrderMode,
    pub priority: IntVal,
    pub trigger: TriggerCallback,
}

impl EventSpecCore {
    pub fn global(
        name: impl Into<Arc<str>>,
        priority: impl Into<IntVal>,
        trigger: TriggerCallback,
    ) -> Self {
        Self {
            name: name.into(),
            scope: TriggerEventScope::Global,
            order_mode: OrderMode::Global,
            priority: priority.into(),
            trigger,
        }
    }

    pub fn per_protagonist(
        name: impl Into<Arc<str>>,
        order_mode: OrderMode,
        priority: impl Into<IntVal>,
        trigger: TriggerCallback,
    ) -> Self {
        Self {
            name: name.into(),
            scope: TriggerEventScope::PerProtagonist,
            order_mode,
            priority: priority.into(),
            trigger,
        }
    }
}

/// Single-owner hook seal registry matching `core.seal` / `core.unseal`.
#[derive(Clone, Debug, Default)]
pub struct SealTable {
    sealed: HashMap<Arc<str>, Arc<str>>,
    active_seals: HashMap<Arc<str>, Arc<str>>,
}

impl SealTable {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn seal(
        &mut self,
        name: impl Into<Arc<str>>,
        owner: impl Into<Arc<str>>,
        hooks: &HookIndex,
    ) -> Result<(), EngineError> {
        let name_arc: Arc<str> = name.into();
        let owner_arc: Arc<str> = owner.into();
        if owner_arc.is_empty() {
            return Err(EngineError::InvalidArgument(
                "seal owner must be a non-empty module name".to_string(),
            ));
        }
        if let Some(existing) = self.sealed.get(name_arc.as_ref()) {
            if existing.as_ref() != owner_arc.as_ref() {
                return Err(EngineError::HookSealed(format!(
                    "{name_arc} is already sealed by {existing}"
                )));
            }
        }
        if hooks.is_loaded(owner_arc.as_ref()) {
            let mut offenders: Vec<String> = hooks
                .loaded_modules_for(name_arc.as_ref())
                .into_iter()
                .filter(|m| m.as_ref() != owner_arc.as_ref())
                .map(|m| m.to_string())
                .collect();
            offenders.sort();
            if !offenders.is_empty() {
                return Err(EngineError::HookSealed(format!(
                    "{name_arc} is sealed by {owner_arc}; loaded module(s) {offenders:?} cannot hook it"
                )));
            }
            self.active_seals
                .insert(name_arc.clone(), owner_arc.clone());
        }
        self.sealed.insert(name_arc, owner_arc);
        Ok(())
    }

    pub fn unseal(&mut self, name: &str, owner: &str) -> Result<(), EngineError> {
        let Some(existing) = self.sealed.get(name) else {
            return Ok(());
        };
        if existing.as_ref() != owner {
            return Err(EngineError::HookSealed(format!(
                "{name} is sealed by {existing}, not {owner}"
            )));
        }
        self.sealed.remove(name);
        self.active_seals.remove(name);
        Ok(())
    }

    pub fn validate_for_load(
        &self,
        plugins: &[Arc<str>],
        hooks: &HookIndex,
    ) -> Result<(), EngineError> {
        if self.sealed.is_empty() {
            return Ok(());
        }
        let loaded: HashSet<&str> = plugins.iter().map(|p| p.as_ref()).collect();
        for (name, owner) in &self.sealed {
            if !loaded.contains(owner.as_ref()) {
                continue;
            }
            let mut offenders: Vec<String> = hooks
                .modules_for(name.as_ref())
                .into_iter()
                .filter(|m| loaded.contains(m.as_ref()) && m.as_ref() != owner.as_ref())
                .map(|m| m.to_string())
                .collect();
            offenders.sort();
            if !offenders.is_empty() {
                return Err(EngineError::HookSealed(format!(
                    "{name} is sealed by {owner}; loaded module(s) {offenders:?} cannot hook it"
                )));
            }
        }
        Ok(())
    }

    pub fn refresh_active(&mut self, plugins: &[Arc<str>]) {
        let loaded: HashSet<&str> = plugins.iter().map(|p| p.as_ref()).collect();
        self.active_seals.clear();
        for (name, owner) in &self.sealed {
            if loaded.contains(owner.as_ref()) {
                self.active_seals.insert(name.clone(), owner.clone());
            }
        }
    }

    pub fn check_hook_registration(
        &self,
        name: &str,
        module: &str,
        hooks: &HookIndex,
    ) -> Result<(), EngineError> {
        if let Some(owner) = self.active_seals.get(name) {
            if hooks.is_loaded(module) && module != owner.as_ref() {
                return Err(EngineError::HookSealed(format!(
                    "{name} is sealed by {owner}; {module} cannot hook it"
                )));
            }
        }
        Ok(())
    }

    pub fn owner_of(&self, name: &str) -> Option<&str> {
        self.sealed.get(name).map(|s| s.as_ref())
    }

    pub fn active_owner_of(&self, name: &str) -> Option<&str> {
        self.active_seals.get(name).map(|s| s.as_ref())
    }

    pub fn sealed_entries(&self) -> &HashMap<Arc<str>, Arc<str>> {
        &self.sealed
    }

    pub fn active_entries(&self) -> &HashMap<Arc<str>, Arc<str>> {
        &self.active_seals
    }
}

/// Host adapter trait implemented by embedding runtimes (e.g., PyO3 in `erark_py`).
pub trait KernelHost {
    fn call_input_hook(
        &mut self,
        callback_id: u64,
        view: &KernelView,
        args: Vec<HookValue>,
    ) -> Result<InputOutcome, EngineError>;

    fn call_output_hook(
        &mut self,
        callback_id: u64,
        view: &KernelView,
        value: HookValue,
    ) -> Result<HookValue, EngineError>;

    fn call_body(
        &mut self,
        callback_id: u64,
        view: &KernelView,
        args: Vec<HookValue>,
    ) -> Result<HookValue, EngineError>;

    fn call_trigger(
        &mut self,
        callback_id: u64,
        spec_name: &str,
        who: Option<&str>,
        state: &GameState,
        view: &KernelView,
    ) -> Result<(Option<Value>, Vec<Slot>), EngineError>;

    fn call_maintainer(
        &mut self,
        callback_id: u64,
        before: &GameState,
        current: &GameState,
        delta: &CommitDelta,
    ) -> Result<GameState, EngineError>;

    fn call_lifecycle(&mut self, callback_id: u64) -> Result<(), EngineError>;

    fn external_sort_key(
        &mut self,
        _event_idx: usize,
        _event_name: &str,
        _who: &str,
    ) -> Result<SortKey, EngineError> {
        Err(EngineError::HostError(
            "external sort key not supported by host".to_string(),
        ))
    }

    fn verify_settled(&mut self, _result: &HookValue) -> Result<(), EngineError> {
        Ok(())
    }
}

/// Zero-host adapter for pure-Rust native execution.
#[derive(Clone, Copy, Debug, Default)]
pub struct NoopHost;

impl KernelHost for NoopHost {
    fn call_input_hook(
        &mut self,
        callback_id: u64,
        _view: &KernelView,
        _args: Vec<HookValue>,
    ) -> Result<InputOutcome, EngineError> {
        Err(EngineError::HostError(format!(
            "NoopHost cannot execute host input hook {callback_id}"
        )))
    }

    fn call_output_hook(
        &mut self,
        callback_id: u64,
        _view: &KernelView,
        _value: HookValue,
    ) -> Result<HookValue, EngineError> {
        Err(EngineError::HostError(format!(
            "NoopHost cannot execute host output hook {callback_id}"
        )))
    }

    fn call_body(
        &mut self,
        callback_id: u64,
        _view: &KernelView,
        _args: Vec<HookValue>,
    ) -> Result<HookValue, EngineError> {
        Err(EngineError::HostError(format!(
            "NoopHost cannot execute host body {callback_id}"
        )))
    }

    fn call_trigger(
        &mut self,
        callback_id: u64,
        spec_name: &str,
        _who: Option<&str>,
        _state: &GameState,
        _view: &KernelView,
    ) -> Result<(Option<Value>, Vec<Slot>), EngineError> {
        Err(EngineError::HostError(format!(
            "NoopHost cannot execute host trigger {callback_id} for {spec_name}"
        )))
    }

    fn call_maintainer(
        &mut self,
        callback_id: u64,
        _before: &GameState,
        _current: &GameState,
        _delta: &CommitDelta,
    ) -> Result<GameState, EngineError> {
        Err(EngineError::HostError(format!(
            "NoopHost cannot execute host maintainer {callback_id}"
        )))
    }

    fn call_lifecycle(&mut self, callback_id: u64) -> Result<(), EngineError> {
        Err(EngineError::HostError(format!(
            "NoopHost cannot execute host lifecycle callback {callback_id}"
        )))
    }
}

/// Trait implemented by pure-Rust native plugins to register hooks/maintainers directly on `KernelEngine`.
pub trait NativePluginRegistrar {
    fn module_name(&self) -> &str;
    fn register(&self, engine: &mut KernelEngine) -> Result<(), EngineError>;
}

/// Output of `apply_round` including incremental scheduler and trigger tracking deltas.
#[derive(Clone, Debug)]
pub struct ApplyRoundResult {
    pub state: GameState,
    pub touched: BTreeSet<Arc<str>>,
    pub needs_rebuild: bool,
    pub changed_slots: Vec<Slot>,
    pub roster_touched: BTreeSet<Arc<str>>,
    pub trig_needs_rebuild: bool,
}

#[derive(Clone)]
enum ResolvedBody {
    BuiltinPickNextAction,
    BuiltinStartAction,
    BuiltinEndAction,
    BuiltinClampTimeElapse,
    BuiltinTimeElapse,
    BuiltinApplyEffects,
    BuiltinReset,
    BuiltinStepFailed,
    BuiltinIdle,
    Trigger(EventSpecCore),
    Registered(BodyCallback),
}

fn diff_persistent_map_keys(before: &PersistentMap, after: &PersistentMap) -> Vec<Arc<str>> {
    if before.ptr_eq(after) {
        return Vec::new();
    }
    let mut keys: Vec<Arc<str>> = Vec::new();
    for (k, av) in after.iter() {
        match before.get(k.as_ref()) {
            Some(bv) if bv.py_eq(av) => {}
            _ => keys.push(k.clone()),
        }
    }
    for k in before.keys() {
        if !after.contains_key(k.as_ref()) {
            keys.push(k.clone());
        }
    }
    keys
}

/// Compute fine-grained written slots and roster/scheduler changes between two `GameState` snapshots
/// using O(1) `ptr_eq` pruning on persistent tries and `Arc<Character>` nodes.
pub fn diff_state_delta(
    before: &GameState,
    after: &GameState,
) -> (Vec<Slot>, BTreeSet<Arc<str>>, bool) {
    let mut slots: Vec<Slot> = Vec::new();
    let mut roster: BTreeSet<Arc<str>> = BTreeSet::new();
    let mut sched_needs_rebuild = before.clock != after.clock;

    if !before.characters.ptr_eq(&after.characters) {
        for who in before.characters.keys() {
            if !after.characters.contains_key(who.as_ref()) {
                roster.insert(who.clone());
                sched_needs_rebuild = true;
            }
        }
        for (who, after_c) in after.characters.iter() {
            let Some(before_c) = before.characters.get(who.as_ref()) else {
                roster.insert(who.clone());
                sched_needs_rebuild = true;
                continue;
            };
            if Arc::ptr_eq(before_c, after_c) {
                continue;
            }
            if !before_c.action.py_eq(&after_c.action) {
                slots.push(Slot::CharAction(who.clone()));
                sched_needs_rebuild = true;
            }
            if !before_c.data.ptr_eq(&after_c.data) {
                for key in diff_persistent_map_keys(&before_c.data, &after_c.data) {
                    slots.push(Slot::Char(who.clone(), key));
                }
            }
        }
    }

    if !before.data.ptr_eq(&after.data) {
        for key in diff_persistent_map_keys(&before.data, &after.data) {
            match (before.data.get(key.as_ref()), after.data.get(key.as_ref())) {
                (Some(Value::Map(bm)), Some(Value::Map(am))) => {
                    for sub in diff_persistent_map_keys(bm, am) {
                        slots.push(Slot::GlobalSub(key.clone(), sub));
                    }
                }
                _ => slots.push(Slot::Global(key)),
            }
        }
    }

    if !before.index.ptr_eq(&after.index) {
        for key in diff_persistent_map_keys(&before.index, &after.index) {
            match (before.index.get(key.as_ref()), after.index.get(key.as_ref())) {
                (Some(Value::Map(bm)), Some(Value::Map(am))) => {
                    for sub in diff_persistent_map_keys(bm, am) {
                        slots.push(Slot::IndexSub(key.clone(), sub));
                    }
                }
                _ => slots.push(Slot::Index(key)),
            }
        }
    }

    (slots, roster, sched_needs_rebuild)
}

/// Pure-Rust domain-agnostic kernel step engine supporting `Native | Host` callbacks.
pub struct KernelEngine {
    core_module: Arc<str>,
    state: GameState,
    boundary: GameState,
    phase: StepPhase,
    sub: u64,
    unsettled: u64,
    cycle_limit: u64,
    commit_cause: CommitCause,
    current_action: Option<Action>,

    hooks: HookIndex,
    commit_router: CommitRouter,
    event_table: EventTableCore,
    lifecycle: PluginLifecycleCore,
    scheduler: ActionSchedulerCore,
    triggers: TriggerTrackerCore,
    seals: SealTable,

    scheduler_synced: bool,
    triggers_synced: bool,

    input_callbacks: Vec<InputCallback>,
    output_callbacks: Vec<OutputCallback>,
    bodies: HashMap<Arc<str>, BodyCallback>,
    hook_only: HashSet<Arc<str>>,
    actions: HashSet<Arc<str>>,
    ends: HashSet<Arc<str>>,
    owners: HashMap<Arc<str>, Arc<str>>,
    event_specs: HashMap<Arc<str>, EventSpecCore>,
    active_specs: Vec<EventSpecCore>,
    on_load_callbacks: HashMap<Arc<str>, Vec<LifecycleCallbackEntry>>,
    on_unload_callbacks: HashMap<Arc<str>, Vec<LifecycleCallbackEntry>>,
}

impl KernelEngine {
    pub fn new(core_module: impl Into<Arc<str>>) -> Self {
        let core_mod: Arc<str> = core_module.into();
        let empty = GameState::empty(0);
        let mut actions = HashSet::new();
        actions.insert(Arc::from(IDLE_ACTION));
        let mut hook_only = HashSet::new();
        for name in [
            IDLE_ACTION,
            HOOK_PICK_NEXT_ACTION,
            HOOK_START_ACTION,
            HOOK_END_ACTION,
            HOOK_CLAMP_TIME_ELAPSE,
            HOOK_TIME_ELAPSE,
            HOOK_APPLY_EFFECTS,
            HOOK_RESET,
            HOOK_STEP_FAILED,
        ] {
            hook_only.insert(Arc::from(name));
        }

        let mut engine = Self {
            lifecycle: PluginLifecycleCore::new(core_mod.clone()),
            core_module: core_mod.clone(),
            state: empty.clone(),
            boundary: empty,
            phase: StepPhase::Idle,
            sub: 0,
            unsettled: 0,
            cycle_limit: CYCLE_LIMIT,
            commit_cause: CommitCause::Direct,
            current_action: None,
            hooks: HookIndex::new(),
            commit_router: CommitRouter::new(),
            event_table: EventTableCore::new(),
            scheduler: ActionSchedulerCore::new(),
            triggers: TriggerTrackerCore::new(),
            seals: SealTable::new(),
            scheduler_synced: false,
            triggers_synced: false,
            input_callbacks: Vec::new(),
            output_callbacks: Vec::new(),
            bodies: HashMap::new(),
            hook_only,
            actions,
            ends: HashSet::new(),
            owners: HashMap::new(),
            event_specs: HashMap::new(),
            active_specs: Vec::new(),
            on_load_callbacks: HashMap::new(),
            on_unload_callbacks: HashMap::new(),
        };
        engine.activate_plugins(&[core_mod]);
        engine
    }

    pub fn set_cycle_limit(&mut self, limit: u64) {
        self.cycle_limit = limit;
    }

    pub fn cycle_limit(&self) -> u64 {
        self.cycle_limit
    }

    pub fn core_module(&self) -> &str {
        self.core_module.as_ref()
    }

    pub fn state(&self) -> &GameState {
        &self.boundary
    }

    pub fn live_state(&self) -> &GameState {
        &self.state
    }

    pub fn instant(&self) -> (i64, u64) {
        (self.boundary.clock, self.sub)
    }

    pub fn phase(&self) -> StepPhase {
        self.phase
    }

    pub fn in_settlement(&self) -> bool {
        self.phase == StepPhase::Settle
    }

    pub fn current_action(&self) -> Option<&Action> {
        self.current_action.as_ref()
    }

    pub fn commit_cause(&self) -> CommitCause {
        self.commit_cause
    }

    pub fn loaded_plugins(&self) -> Vec<Arc<str>> {
        self.lifecycle.loaded()
    }

    pub fn has_end(&self, action_id: &str) -> bool {
        self.ends.contains(action_id)
    }

    pub fn is_registered_action(&self, action_id: &str) -> bool {
        self.actions.contains(action_id)
    }

    pub fn hooks(&self) -> &HookIndex {
        &self.hooks
    }

    pub fn commit_router(&self) -> &CommitRouter {
        &self.commit_router
    }

    pub fn seals(&self) -> &SealTable {
        &self.seals
    }

    pub fn new_action(
        &self,
        action_id: impl Into<Arc<str>>,
        who: impl Into<Arc<str>>,
        duration: i64,
        data: Value,
    ) -> Result<Action, StateError> {
        Action::in_progress(who, action_id, data, self.state.clock, duration)
    }

    fn view(&self) -> KernelView {
        KernelView {
            boundary: self.boundary.clone(),
            state_clock: self.state.clock,
            sub: self.sub,
            phase: self.phase,
            current_action: self.current_action.clone(),
        }
    }

    pub fn install_native_plugin<P: NativePluginRegistrar>(
        &mut self,
        plugin: &P,
    ) -> Result<(), EngineError> {
        plugin.register(self)
    }

    pub fn register_export(&mut self, name: impl Into<Arc<str>>, body: BodyCallback) {
        let name_arc: Arc<str> = name.into();
        self.hook_only.remove(name_arc.as_ref());
        self.bodies.insert(name_arc, body);
    }

    pub fn register_hook_only(&mut self, name: impl Into<Arc<str>>, body: BodyCallback) {
        let name_arc: Arc<str> = name.into();
        self.hook_only.insert(name_arc.clone());
        self.bodies.insert(name_arc, body);
    }

    pub fn register_action(&mut self, name: impl Into<Arc<str>>, body: BodyCallback) {
        let name_arc: Arc<str> = name.into();
        self.actions.insert(name_arc.clone());
        self.register_hook_only(name_arc, body);
    }

    pub fn register_action_end(
        &mut self,
        action_name: &str,
        body: BodyCallback,
    ) -> Result<(), EngineError> {
        if !self.actions.contains(action_name) {
            return Err(EngineError::UnregisteredAction(action_name.to_string()));
        }
        if self.ends.contains(action_name) {
            return Err(EngineError::ActionAlreadyHasEnd(action_name.to_string()));
        }
        let end_name: Arc<str> = Arc::from(format!("{action_name}.end"));
        self.ends.insert(Arc::from(action_name));
        self.register_hook_only(end_name, body);
        self.invalidate_caches();
        Ok(())
    }

    pub fn register_rule(
        &mut self,
        key: impl Into<Arc<str>>,
        module: impl Into<Arc<str>>,
        body: BodyCallback,
    ) -> Result<(), EngineError> {
        let key_arc: Arc<str> = key.into();
        let mod_arc: Arc<str> = module.into();
        if let Some(existing) = self.owners.get(key_arc.as_ref()) {
            if existing.as_ref() != mod_arc.as_ref() {
                return Err(EngineError::DuplicateRuleOwner {
                    key: key_arc.to_string(),
                    owner: existing.to_string(),
                });
            }
        } else {
            self.owners.insert(key_arc.clone(), mod_arc);
        }
        self.register_hook_only(format!("apply {key_arc}"), body);
        Ok(())
    }

    pub fn register_event(
        &mut self,
        module: impl Into<Arc<str>>,
        spec: EventSpecCore,
        body: BodyCallback,
    ) {
        let mod_arc: Arc<str> = module.into();
        let name = spec.name.clone();
        self.hook_only.insert(Arc::from(format!("{name}.trigger")));
        self.register_hook_only(name.clone(), body);
        let priority = spec.priority.clone();
        self.event_specs.insert(name.clone(), spec);
        if self.event_table.add_with_priority(name, mod_arc, priority) {
            self.invalidate_triggers();
        }
    }

    pub fn add_input_hook(
        &mut self,
        module: impl Into<Arc<str>>,
        hook_name: impl Into<Arc<str>>,
        callback: InputCallback,
    ) -> Result<u64, EngineError> {
        let mod_arc: Arc<str> = module.into();
        let name_arc: Arc<str> = hook_name.into();
        self.seals
            .check_hook_registration(name_arc.as_ref(), mod_arc.as_ref(), &self.hooks)?;
        let cb_id = self.input_callbacks.len() as u64;
        self.input_callbacks.push(callback);
        if self.hooks.add_input(mod_arc, name_arc, cb_id) {
            self.invalidate_triggers();
        }
        Ok(cb_id)
    }

    pub fn add_output_hook(
        &mut self,
        module: impl Into<Arc<str>>,
        hook_name: impl Into<Arc<str>>,
        callback: OutputCallback,
    ) -> Result<u64, EngineError> {
        let mod_arc: Arc<str> = module.into();
        let name_arc: Arc<str> = hook_name.into();
        self.seals
            .check_hook_registration(name_arc.as_ref(), mod_arc.as_ref(), &self.hooks)?;
        let cb_id = self.output_callbacks.len() as u64;
        self.output_callbacks.push(callback);
        if self.hooks.add_output(mod_arc, name_arc, cb_id) {
            self.invalidate_triggers();
        }
        Ok(cb_id)
    }

    pub fn add_native_commit_maintainer(
        &mut self,
        module: impl Into<Arc<str>>,
        watch: WatchSpec,
        callback: NativeMaintainer,
    ) -> Result<(), EngineError> {
        let mod_arc: Arc<str> = module.into();
        self.commit_router
            .add_native(mod_arc.clone(), watch, callback)?;
        if self.commit_router.is_loaded(mod_arc.as_ref()) {
            self.invalidate_triggers();
        }
        Ok(())
    }

    pub fn add_host_commit_maintainer(
        &mut self,
        module: impl Into<Arc<str>>,
        watch: WatchSpec,
        callback_id: u64,
    ) -> Result<(), EngineError> {
        let mod_arc: Arc<str> = module.into();
        self.commit_router
            .add_host(mod_arc.clone(), watch, callback_id)?;
        if self.commit_router.is_loaded(mod_arc.as_ref()) {
            self.invalidate_triggers();
        }
        Ok(())
    }

    pub fn add_on_load(&mut self, module: impl Into<Arc<str>>, cb: LifecycleCallbackEntry) {
        self.on_load_callbacks
            .entry(module.into())
            .or_default()
            .push(cb);
    }

    pub fn add_on_unload(&mut self, module: impl Into<Arc<str>>, cb: LifecycleCallbackEntry) {
        self.on_unload_callbacks
            .entry(module.into())
            .or_default()
            .push(cb);
    }

    pub fn seal(
        &mut self,
        hook_name: impl Into<Arc<str>>,
        owner: impl Into<Arc<str>>,
    ) -> Result<(), EngineError> {
        self.seals.seal(hook_name, owner, &self.hooks)
    }

    pub fn unseal(&mut self, hook_name: &str, owner: &str) -> Result<(), EngineError> {
        self.seals.unseal(hook_name, owner)
    }

    fn invalidate_triggers(&mut self) {
        self.triggers.invalidate();
        self.triggers_synced = false;
    }

    fn invalidate_caches(&mut self) {
        self.scheduler.invalidate();
        self.scheduler_synced = false;
        self.triggers.invalidate();
        self.triggers_synced = false;
    }

    fn activate_plugins(&mut self, plugins: &[Arc<str>]) {
        self.hooks.load(plugins.iter().cloned());
        self.commit_router.load(plugins.iter().cloned());
        self.event_table.load(plugins.iter().cloned());
        self.seals.refresh_active(plugins);
        self.invalidate_caches();
    }

    fn run_lifecycle_entry(
        entry: &LifecycleCallbackEntry,
        host: &mut dyn KernelHost,
    ) -> Result<(), EngineError> {
        match entry {
            LifecycleCallbackEntry::Native(f) => f(),
            LifecycleCallbackEntry::Host(cid) => host.call_lifecycle(*cid),
        }
    }

    /// Load plugins in inner-to-outer order (core module is always prepended first).
    pub fn load<S, I>(&mut self, load_order: I, host: &mut dyn KernelHost) -> Result<(), EngineError>
    where
        S: Into<Arc<str>>,
        I: IntoIterator<Item = S>,
    {
        if self.phase != StepPhase::Idle {
            return Err(EngineError::LoadInsideStep);
        }
        if self.lifecycle.in_transition() {
            return Err(EngineError::LifecycleReentrancy("load()".to_string()));
        }
        let mut plugins: Vec<Arc<str>> = vec![self.core_module.clone()];
        plugins.extend(load_order.into_iter().map(Into::into));
        self.seals.validate_for_load(&plugins, &self.hooks)?;
        self.transition_plugins(plugins, host)
    }

    /// Unload all plugins, returning to core-only state.
    pub fn unload(&mut self, host: &mut dyn KernelHost) -> Result<(), EngineError> {
        if self.phase != StepPhase::Idle {
            return Err(EngineError::UnloadInsideStep);
        }
        if self.lifecycle.in_transition() {
            return Err(EngineError::LifecycleReentrancy("unload()".to_string()));
        }
        self.transition_plugins(vec![self.core_module.clone()], host)
    }

    fn transition_plugins(
        &mut self,
        plugins: Vec<Arc<str>>,
        host: &mut dyn KernelHost,
    ) -> Result<(), EngineError> {
        let plan = self.lifecycle.begin_transition(plugins.clone())?;
        let res = (|| -> Result<(), EngineError> {
            if !plan.departing.is_empty() {
                self.activate_plugins(&plan.retained);
                self.lifecycle.set_retained()?;
                let mut first_err: Option<EngineError> = None;
                for mod_name in &plan.departing {
                    let cbs = self
                        .on_unload_callbacks
                        .get(mod_name)
                        .cloned()
                        .unwrap_or_default();
                    for cb in cbs.iter().rev() {
                        if let Err(err) = Self::run_lifecycle_entry(cb, host) {
                            if first_err.is_none() {
                                first_err = Some(err);
                            }
                        }
                    }
                }
                if let Some(err) = first_err {
                    return Err(err);
                }
            }
            self.activate_plugins(&plan.target);
            self.lifecycle.set_target()?;
            if !plan.arriving.is_empty() {
                let mut mounted: Vec<Arc<str>> = Vec::new();
                for mod_name in &plan.arriving {
                    let cbs = self
                        .on_load_callbacks
                        .get(mod_name)
                        .cloned()
                        .unwrap_or_default();
                    for cb in &cbs {
                        if let Err(err) = Self::run_lifecycle_entry(cb, host) {
                            self.activate_plugins(&plan.retained);
                            let _ = self.lifecycle.set_retained();
                            for done_mod in mounted.iter().rev() {
                                let undo = self
                                    .on_unload_callbacks
                                    .get(done_mod)
                                    .cloned()
                                    .unwrap_or_default();
                                for ucb in undo.iter().rev() {
                                    let _ = Self::run_lifecycle_entry(ucb, host);
                                }
                            }
                            return Err(err);
                        }
                    }
                    mounted.push(mod_name.clone());
                }
            }
            Ok(())
        })();
        self.lifecycle.finish_transition();
        res
    }

    fn resolve_body(&self, name: &str) -> Result<ResolvedBody, EngineError> {
        if let Some(cb) = self.bodies.get(name) {
            return Ok(ResolvedBody::Registered(cb.clone()));
        }
        match name {
            HOOK_PICK_NEXT_ACTION => Ok(ResolvedBody::BuiltinPickNextAction),
            HOOK_START_ACTION => Ok(ResolvedBody::BuiltinStartAction),
            HOOK_END_ACTION => Ok(ResolvedBody::BuiltinEndAction),
            HOOK_CLAMP_TIME_ELAPSE => Ok(ResolvedBody::BuiltinClampTimeElapse),
            HOOK_TIME_ELAPSE => Ok(ResolvedBody::BuiltinTimeElapse),
            HOOK_APPLY_EFFECTS => Ok(ResolvedBody::BuiltinApplyEffects),
            HOOK_RESET => Ok(ResolvedBody::BuiltinReset),
            HOOK_STEP_FAILED => Ok(ResolvedBody::BuiltinStepFailed),
            IDLE_ACTION => Ok(ResolvedBody::BuiltinIdle),
            _ => {
                if let Some(ev_name) = name.strip_suffix(".trigger") {
                    if let Some(spec) = self.event_specs.get(ev_name) {
                        return Ok(ResolvedBody::Trigger(spec.clone()));
                    }
                }
                Err(EngineError::UnknownHookPoint(name.to_string()))
            }
        }
    }

    /// Invoke an exported hook point (rejects `hook_only` points).
    pub fn call_export(
        &mut self,
        name: &str,
        args: Vec<HookValue>,
        host: &mut dyn KernelHost,
    ) -> Result<HookValue, EngineError> {
        if self.hook_only.contains(name) {
            return Err(EngineError::HookOnlyDirectCall(name.to_string()));
        }
        self.send(name, args, host)
    }

    /// Dispatch a hook point through outer-to-inner inputs, body, and inner-to-outer outputs.
    pub fn send(
        &mut self,
        name: &str,
        args: Vec<HookValue>,
        host: &mut dyn KernelHost,
    ) -> Result<HookValue, EngineError> {
        if self.phase != StepPhase::Settle {
            let prev_action = self.current_action.clone();
            let res = self.send_inner(name, args, host);
            self.current_action = prev_action;
            return res;
        }
        self.send_inner(name, args, host)
    }

    fn send_inner(
        &mut self,
        name: &str,
        mut args: Vec<HookValue>,
        host: &mut dyn KernelHost,
    ) -> Result<HookValue, EngineError> {
        let chain = self.hooks.get(name).cloned();
        let Some(chain) = chain else {
            return self.invoke_body(name, args, host);
        };
        for (order, cb_id) in &chain.inputs {
            let cb = self.input_callbacks[*cb_id as usize].clone();
            let view = self.view();
            let outcome = match cb {
                InputCallback::Native(f) => f(&view, args)?,
                InputCallback::Host(hid) => host.call_input_hook(hid, &view, args)?,
            };
            match outcome {
                InputOutcome::Intercept(val) => {
                    return self.run_outputs(&chain.outputs, val, Some(*order), host);
                }
                InputOutcome::Continue(next_args) => {
                    args = next_args;
                }
            }
        }
        let body_result = self.invoke_body(name, args, host)?;
        self.run_outputs(&chain.outputs, body_result, None, host)
    }

    fn run_outputs(
        &mut self,
        outputs: &[(usize, u64)],
        mut result: HookValue,
        after_order: Option<usize>,
        host: &mut dyn KernelHost,
    ) -> Result<HookValue, EngineError> {
        for &(order, cb_id) in outputs {
            if after_order.is_none_or(|ao| order > ao) {
                let cb = self.output_callbacks[cb_id as usize].clone();
                let view = self.view();
                result = match cb {
                    OutputCallback::Native(f) => f(&view, result)?,
                    OutputCallback::Host(hid) => host.call_output_hook(hid, &view, result)?,
                };
            }
        }
        Ok(result)
    }

    fn resolve_hook(
        &mut self,
        name: &str,
        args: Vec<HookValue>,
        host: &mut dyn KernelHost,
    ) -> Result<HookValue, EngineError> {
        let result = self.send(name, args, host)?;
        host.verify_settled(&result)?;
        Ok(result)
    }

    fn invoke_body(
        &mut self,
        name: &str,
        args: Vec<HookValue>,
        host: &mut dyn KernelHost,
    ) -> Result<HookValue, EngineError> {
        match self.resolve_body(name)? {
            ResolvedBody::BuiltinPickNextAction => {
                let who = args
                    .first()
                    .and_then(HookValue::as_str)
                    .ok_or_else(|| {
                        EngineError::InvalidArgument("PickNextAction expects (who,)".to_string())
                    })?;
                let act = self.new_action(IDLE_ACTION, who, 1, Value::Null)?;
                Ok(HookValue::Action(act))
            }
            ResolvedBody::BuiltinStartAction => {
                let act = args
                    .into_iter()
                    .next()
                    .ok_or_else(|| {
                        EngineError::InvalidArgument("StartAction expects (Action,)".to_string())
                    })?
                    .into_action()?;
                if !self.actions.contains(act.action_id.as_ref()) {
                    return Err(EngineError::UnregisteredAction(act.action_id.to_string()));
                }
                if act.status != ActionStatus::InProgress {
                    return Err(EngineError::InvalidActionStatus(format!(
                        "{} cannot start with {:?}",
                        act.action_id, act.status
                    )));
                }
                let mut started = act;
                started.start = self.state.clock;
                started.validate()?;
                self.current_action = Some(started.clone());
                self.set_action(started.who.as_ref(), started.clone())?;
                let aid = started.action_id.clone();
                self.send(aid.as_ref(), vec![HookValue::Action(started)], host)
            }
            ResolvedBody::BuiltinEndAction => {
                let act = args
                    .into_iter()
                    .next()
                    .ok_or_else(|| {
                        EngineError::InvalidArgument("EndAction expects (Action,)".to_string())
                    })?
                    .into_action()?;
                self.current_action = Some(act.clone());
                let end_hook = format!("{}.end", act.action_id);
                self.send(&end_hook, vec![HookValue::Action(act)], host)
            }
            ResolvedBody::BuiltinClampTimeElapse => {
                let end = args.get(1).and_then(HookValue::as_i64).ok_or_else(|| {
                    EngineError::InvalidArgument(
                        "ClampTimeElapse expects (start: int, end: int)".to_string(),
                    )
                })?;
                Ok(HookValue::Value(Value::from(end)))
            }
            ResolvedBody::BuiltinTimeElapse => Ok(HookValue::Effects(Vec::new())),
            ResolvedBody::BuiltinApplyEffects => {
                let effects = args
                    .into_iter()
                    .next()
                    .ok_or_else(|| {
                        EngineError::InvalidArgument("ApplyEffects expects (Effects,)".to_string())
                    })?
                    .into_effects()?;
                let before = self.state.clone();
                let cause = self.commit_cause;
                self.commit_cause = CommitCause::Direct;
                let res = (|| -> Result<(), EngineError> {
                    let applied = self.apply_round(&before, &effects, true, cause, host)?;
                    self.state = applied.state;
                    self.update_scheduler_after_round(
                        &applied.touched,
                        applied.needs_rebuild,
                    );
                    self.update_triggers_after_round(
                        &before,
                        &applied.changed_slots,
                        &applied.roster_touched,
                        applied.trig_needs_rebuild,
                        host,
                    )?;
                    for eff in &effects {
                        if let Effect::Notice { port, args } = eff {
                            let _ = self.send(port.as_ref(), args.clone(), host)?;
                        }
                    }
                    Ok(())
                })();
                self.commit_cause = cause;
                res?;
                Ok(HookValue::Value(Value::Bool(true)))
            }
            ResolvedBody::BuiltinReset => args.into_iter().next().ok_or_else(|| {
                EngineError::InvalidArgument("Reset expects (GameState, Data)".to_string())
            }),
            ResolvedBody::BuiltinStepFailed => Ok(HookValue::Value(Value::Null)),
            ResolvedBody::BuiltinIdle => Ok(HookValue::Effects(Vec::new())),
            ResolvedBody::Trigger(spec) => {
                let game = match args.first() {
                    Some(HookValue::GameState(g)) => g,
                    _ => {
                        return Err(EngineError::InvalidArgument(format!(
                            "{}.trigger expects (GameState, [who])",
                            spec.name
                        )));
                    }
                };
                let who = args.get(1).and_then(HookValue::as_str);
                let (data, _reads) = self.invoke_trigger_body(&spec, who, game, host)?;
                Ok(HookValue::Value(data.unwrap_or(Value::Null)))
            }
            ResolvedBody::Registered(body) => {
                if self.actions.contains(name) {
                    if let Some(HookValue::Action(act)) = args.first() {
                        if act.action_id.as_ref() != name {
                            return Err(EngineError::ActionIdMismatch {
                                expected: name.to_string(),
                                actual: act.action_id.to_string(),
                            });
                        }
                    }
                }
                let view = self.view();
                match body {
                    BodyCallback::Native(f) => f(&view, args),
                    BodyCallback::Host(hid) => host.call_body(hid, &view, args),
                }
            }
        }
    }

    fn set_action(&mut self, who: &str, act: Action) -> Result<(), EngineError> {
        let next = self.state.with_action(who, act.clone())?;
        self.state = next;
        if self.scheduler_synced {
            self.scheduler
                .on_action_change(who, Some(ActionMeta::from_action(&act)));
        }
        if self.triggers_synced {
            self.triggers.on_action_change(who, true, true)?;
        }
        Ok(())
    }

    fn ensure_scheduler(&mut self) {
        if !self.scheduler_synced {
            self.scheduler
                .rebuild_from_state(&self.state, self.ends.iter().cloned());
            self.scheduler_synced = true;
        }
    }

    fn update_scheduler_after_round(&mut self, touched: &BTreeSet<Arc<str>>, needs_rebuild: bool) {
        if needs_rebuild || !self.scheduler_synced {
            self.scheduler_synced = false;
            return;
        }
        if touched.is_empty() {
            return;
        }
        let mut changed: Vec<(Arc<str>, ActionMeta)> = Vec::new();
        let mut removed: Vec<Arc<str>> = Vec::new();
        for who in touched {
            match self.state.characters.get(who.as_ref()) {
                Some(ch) => changed.push((who.clone(), ActionMeta::from_action(&ch.action))),
                None => removed.push(who.clone()),
            }
        }
        self.scheduler.apply_delta(changed, removed, None);
    }

    fn update_triggers_after_round(
        &mut self,
        before: &GameState,
        changed_slots: &[Slot],
        roster_touched: &BTreeSet<Arc<str>>,
        needs_rebuild: bool,
        host: &mut dyn KernelHost,
    ) -> Result<(), EngineError> {
        if needs_rebuild || !self.triggers_synced {
            self.triggers_synced = false;
            return Ok(());
        }
        let clock_changed = before.clock != self.state.clock;
        if changed_slots.is_empty() && roster_touched.is_empty() && !clock_changed {
            return Ok(());
        }
        let mut roster_changes: Vec<(Arc<str>, bool, bool)> = Vec::new();
        for who in roster_touched {
            let in_before = before.characters.contains_key(who.as_ref());
            let in_after = self.state.characters.contains_key(who.as_ref());
            if !in_before && in_after {
                for (idx, spec) in self.active_specs.iter().enumerate() {
                    if spec.scope == TriggerEventScope::PerProtagonist
                        && spec.order_mode == OrderMode::External
                    {
                        let sk = host.external_sort_key(idx, spec.name.as_ref(), who.as_ref())?;
                        self.triggers.set_external_sort_key(idx, who.clone(), sk)?;
                    }
                }
            }
            roster_changes.push((who.clone(), in_before, in_after));
        }
        self.triggers
            .apply_delta_with_roster(changed_slots, &roster_changes, clock_changed)?;
        Ok(())
    }

    fn ensure_triggers(&mut self, host: &mut dyn KernelHost) -> Result<(), EngineError> {
        if self.triggers_synced {
            return Ok(());
        }
        let active_names = self.event_table.active().to_vec();
        let mut specs: Vec<EventSpecCore> = Vec::with_capacity(active_names.len());
        let mut configs: Vec<EventConfig> = Vec::with_capacity(active_names.len());
        let mut ext_keys: HashMap<(usize, Arc<str>), SortKey> = HashMap::new();
        let whos: Vec<Arc<str>> = self.state.characters.keys().cloned().collect();

        for (idx, name) in active_names.iter().enumerate() {
            let spec = self.event_specs.get(name.as_ref()).cloned().ok_or_else(|| {
                EngineError::UnknownHookPoint(format!("missing event spec {name}"))
            })?;
            configs.push(EventConfig {
                scope: spec.scope,
                order_mode: spec.order_mode,
                priority: spec.priority.clone(),
            });
            if spec.order_mode == OrderMode::External {
                for who in &whos {
                    let sk = host.external_sort_key(idx, name.as_ref(), who.as_ref())?;
                    ext_keys.insert((idx, who.clone()), sk);
                }
            }
            specs.push(spec);
        }

        self.triggers.rebuild_configured(configs, whos, ext_keys)?;
        self.active_specs = specs;
        self.triggers_synced = true;
        Ok(())
    }

    /// Apply a batch of effects onto `game`, running matched `Native | Host` commit maintainers.
    pub fn apply_round(
        &mut self,
        game: &GameState,
        effects: &[Effect],
        track: bool,
        cause: CommitCause,
        host: &mut dyn KernelHost,
    ) -> Result<ApplyRoundResult, EngineError> {
        if effects.is_empty() {
            return Ok(ApplyRoundResult {
                state: game.clone(),
                touched: BTreeSet::new(),
                needs_rebuild: false,
                changed_slots: Vec::new(),
                roster_touched: BTreeSet::new(),
                trig_needs_rebuild: false,
            });
        }
        let round_before = game.clone();
        let has_maintainers = self.commit_router.has_loaded();
        let collect_delta = track || has_maintainers;
        let mut current = game.clone();
        let mut batch = StateBatch::new(current.clone());
        let mut touched: BTreeSet<Arc<str>> = BTreeSet::new();
        let mut needs_rebuild = false;
        let mut changed_slots: Vec<Slot> = Vec::new();
        let mut roster_touched: BTreeSet<Arc<str>> = BTreeSet::new();
        let trig_needs_rebuild = false;

        for effect in effects {
            match effect {
                Effect::StateChange { who, key, old, new } => {
                    if self.owners.contains_key(key.as_ref()) {
                        return Err(EngineError::RuleKeyDirectChange(key.to_string()));
                    }
                    let cur = batch
                        .value(who.as_deref(), key.as_ref())?
                        .cloned()
                        .unwrap_or(Value::Null);
                    if !cur.py_eq(old) {
                        return Err(EngineError::StateChangeMismatch(format!(
                            "StateChange({who:?}, {key:?}, {old:?} -> {new:?}) does not follow {cur:?}"
                        )));
                    }
                    batch.set_value(who.as_deref(), key.clone(), new.clone())?;
                    if collect_delta {
                        match who {
                            None => changed_slots.push(Slot::Global(key.clone())),
                            Some(w) => changed_slots.push(Slot::Char(w.clone(), key.clone())),
                        }
                    }
                }
                Effect::Change(payload) => {
                    if !self.owners.contains_key(payload.key.as_ref()) {
                        return Err(EngineError::MissingRuleOwner(payload.key.to_string()));
                    }
                    let pre_rule = batch.finish();
                    let rule_hook = format!("apply {}", payload.key);
                    let returned = self.send(
                        &rule_hook,
                        vec![
                            HookValue::GameState(pre_rule.clone()),
                            HookValue::Effect(Effect::Change(payload.clone())),
                        ],
                        host,
                    )?;
                    let post_rule = match returned {
                        HookValue::GameState(gs) => gs,
                        other => {
                            return Err(EngineError::InvalidRuleReturn(format!(
                                "{}'s rule returned {other:?}",
                                payload.key
                            )));
                        }
                    };
                    let (rule_slots, rule_roster, rule_sched_rebuild) =
                        diff_state_delta(&pre_rule, &post_rule);
                    if rule_sched_rebuild {
                        needs_rebuild = true;
                    }
                    if collect_delta {
                        changed_slots.extend(rule_slots);
                        roster_touched.extend(rule_roster);
                    }
                    current = post_rule;
                    batch = StateBatch::new(current.clone());
                }
                Effect::Interrupt { who } => {
                    let act = batch.action_of(who.as_ref())?.clone();
                    if act.status == ActionStatus::InProgress
                        && act.start <= current.clock
                        && current.clock < act.start.saturating_add(act.duration)
                    {
                        let mut updated = act;
                        updated.status = ActionStatus::Interrupted;
                        updated.interrupted_at = Some(current.clock);
                        batch.set_action(who.as_ref(), updated)?;
                        touched.insert(who.clone());
                        if track {
                            changed_slots.push(Slot::CharAction(who.clone()));
                        }
                    }
                }
                Effect::AddCharacter { who, data } => {
                    let act = Action {
                        who: who.clone(),
                        action_id: Arc::from(IDLE_ACTION),
                        action_data: Value::Null,
                        start: current.clock,
                        duration: 0,
                        status: ActionStatus::Finished,
                        interrupted_at: None,
                        end_settled: true,
                    };
                    batch.add_character(who.clone(), act, data.clone())?;
                    touched.insert(who.clone());
                    if collect_delta {
                        roster_touched.insert(who.clone());
                    }
                }
                Effect::RemoveCharacter { who } => {
                    batch.remove_character(who.as_ref())?;
                    touched.insert(who.clone());
                    if collect_delta {
                        roster_touched.insert(who.clone());
                    }
                }
                Effect::Notice { .. } => {}
            }
        }

        let mut after = batch.finish();
        if self.commit_router.has_loaded() {
            let delta = build_delta_with_cause(
                &round_before,
                &after,
                &changed_slots,
                &roster_touched,
                trig_needs_rebuild,
                cause,
            );
            let matched = self.commit_router.match_delta(&delta);
            for entry in matched {
                let prev_clock = after.clock;
                let next = match entry {
                    MaintainerEntry::Native(func) => func(&round_before, &after, &delta)?,
                    MaintainerEntry::Host(cid) => {
                        host.call_maintainer(cid, &round_before, &after, &delta)?
                    }
                };
                if next.clock != prev_clock {
                    return Err(EngineError::ClockChangedByMaintainer);
                }
                let (m_slots, m_roster, m_sched_rebuild) = diff_state_delta(&after, &next);
                if m_sched_rebuild {
                    needs_rebuild = true;
                }
                if collect_delta {
                    changed_slots.extend(m_slots);
                    roster_touched.extend(m_roster);
                }
                after = next;
            }
        }

        Ok(ApplyRoundResult {
            state: after,
            touched,
            needs_rebuild,
            changed_slots,
            roster_touched,
            trig_needs_rebuild,
        })
    }

    /// Preview applying effects onto `game` without mutating engine state or emitting notices.
    pub fn preview(
        &mut self,
        game: &GameState,
        effects: &[Effect],
        host: &mut dyn KernelHost,
    ) -> Result<GameState, EngineError> {
        let applied = self.apply_round(game, effects, false, CommitCause::Direct, host)?;
        Ok(applied.state)
    }

    fn apply_effects_internal(
        &mut self,
        effects: Vec<Effect>,
        cause: CommitCause,
        host: &mut dyn KernelHost,
    ) -> Result<(), EngineError> {
        let prev = self.commit_cause;
        self.commit_cause = cause;
        let res = self.send(HOOK_APPLY_EFFECTS, vec![HookValue::Effects(effects)], host);
        self.commit_cause = prev;
        res?;
        Ok(())
    }

    fn check_game(&self, game: &GameState) -> Result<(), EngineError> {
        for (who, ch) in game.characters.iter() {
            if ch.action.who.as_ref() != who.as_ref() {
                return Err(EngineError::InvalidActionStatus(format!(
                    "{who:?} holds an action of {:?}",
                    ch.action.who
                )));
            }
            if !self.actions.contains(ch.action.action_id.as_ref()) {
                return Err(EngineError::UnregisteredAction(
                    ch.action.action_id.to_string(),
                ));
            }
            ch.action.validate()?;
        }
        Ok(())
    }

    /// Replace the engine's game state, running `kernel.Reset` hooks with atomic rollback on error.
    pub fn reset_state(
        &mut self,
        new_game: GameState,
        why: PersistentMap,
        host: &mut dyn KernelHost,
    ) -> Result<(), EngineError> {
        if self.lifecycle.in_transition() {
            return Err(EngineError::ResetInLifecycle);
        }
        if self.phase == StepPhase::Settle {
            return Err(EngineError::ResetInSettlement);
        }
        let in_pick = self.phase == StepPhase::Pick;
        self.phase = StepPhase::Settle;
        let before_state = self.state.clone();
        let before_boundary = self.boundary.clone();
        let before_action = self.current_action.take();

        let res = (|| -> Result<GameState, EngineError> {
            self.check_game(&new_game)?;
            let incoming_clock = new_game.clock;
            self.state = new_game.clone();
            self.boundary = new_game.clone();
            let hooked = self.send(
                HOOK_RESET,
                vec![
                    HookValue::GameState(new_game),
                    HookValue::Value(Value::Map(why)),
                ],
                host,
            )?;
            let final_game = hooked.into_game_state()?;
            self.check_game(&final_game)?;
            if final_game.clock != incoming_clock {
                return Err(EngineError::ClockChangedByReset);
            }
            Ok(final_game)
        })();

        self.phase = if in_pick {
            StepPhase::Pick
        } else {
            StepPhase::Idle
        };

        let game = match res {
            Ok(g) => g,
            Err(err) => {
                self.state = before_state;
                self.boundary = before_boundary;
                self.current_action = before_action;
                return Err(err);
            }
        };

        self.current_action = None;
        self.state = game.clone();
        self.boundary = game;
        self.scheduler
            .rebuild_from_state(&self.state, self.ends.iter().cloned());
        self.scheduler_synced = true;
        self.invalidate_triggers();
        self.sub = 0;
        self.unsettled = 0;
        if in_pick {
            return Err(EngineError::PickAborted);
        }
        Ok(())
    }

    fn invoke_trigger_body(
        &self,
        spec: &EventSpecCore,
        who: Option<&str>,
        game: &GameState,
        host: &mut dyn KernelHost,
    ) -> Result<(Option<Value>, Vec<Slot>), EngineError> {
        match &spec.trigger {
            TriggerCallback::Native(func) => {
                let tracked = TrackedState::new(game);
                let data = func(&tracked, who)?;
                Ok((data, tracked.into_reads()))
            }
            TriggerCallback::Host(cid) => {
                let view = self.view();
                host.call_trigger(*cid, spec.name.as_ref(), who, game, &view)
            }
        }
    }

    fn eval_trigger(
        &mut self,
        spec: &EventSpecCore,
        who: Option<&str>,
        game: &GameState,
        host: &mut dyn KernelHost,
    ) -> Result<(Option<Value>, Vec<Slot>), EngineError> {
        let trigger_hook = format!("{}.trigger", spec.name);
        let chain_opt = self.hooks.get(&trigger_hook).cloned();
        let Some(chain) = chain_opt else {
            let (data, reads) = self.invoke_trigger_body(spec, who, game, host)?;
            if matches!(data, Some(Value::Bool(false))) {
                return Err(EngineError::TriggerReturnedFalse(spec.name.to_string()));
            }
            return Ok((data, reads));
        };

        let mut args = match who {
            None => vec![HookValue::GameState(game.clone())],
            Some(w) => vec![
                HookValue::GameState(game.clone()),
                HookValue::Value(Value::Str(Arc::from(w))),
            ],
        };
        let mut reads: Vec<Slot> = Vec::new();
        if !chain.inputs.is_empty() || !chain.outputs.is_empty() {
            reads.push(Slot::Untracked);
        }

        let mut raw_out: Option<HookValue> = None;
        for &(order, cb_id) in &chain.inputs {
            let cb = self.input_callbacks[cb_id as usize].clone();
            let view = self.view();
            let outcome = match cb {
                InputCallback::Native(f) => f(&view, args)?,
                InputCallback::Host(hid) => host.call_input_hook(hid, &view, args)?,
            };
            match outcome {
                InputOutcome::Intercept(val) => {
                    raw_out = Some(self.run_outputs(&chain.outputs, val, Some(order), host)?);
                    args = Vec::new();
                    break;
                }
                InputOutcome::Continue(next_args) => {
                    args = next_args;
                }
            }
        }

        let raw_out = match raw_out {
            Some(v) => v,
            None => {
                let eff_game = match args.first() {
                    Some(HookValue::GameState(g)) => g,
                    _ => game,
                };
                let eff_who = match args.get(1) {
                    Some(HookValue::Value(Value::Str(s))) => Some(s.as_ref()),
                    _ => who,
                };
                let (body_data, body_reads) =
                    self.invoke_trigger_body(spec, eff_who, eff_game, host)?;
                reads.extend(body_reads);
                let body_hv = HookValue::Value(body_data.unwrap_or(Value::Null));
                self.run_outputs(&chain.outputs, body_hv, None, host)?
            }
        };

        let data = match raw_out {
            HookValue::Value(Value::Null) => None,
            HookValue::Value(Value::Bool(false)) => {
                return Err(EngineError::TriggerReturnedFalse(spec.name.to_string()));
            }
            HookValue::Value(v) => Some(v),
            other => {
                return Err(EngineError::InvalidBodyReturn(format!(
                    "{}'s trigger hook returned {other:?}",
                    spec.name
                )));
            }
        };
        Ok((data, reads))
    }

    fn fire_event(&mut self, host: &mut dyn KernelHost) -> Result<bool, EngineError> {
        self.ensure_triggers(host)?;
        self.triggers.enqueue_always()?;

        let found = loop {
            let Some(cid) = self.triggers.pop_candidate() else {
                break None;
            };
            let spec = self.active_specs[cid.event_idx].clone();
            let game_snap = self.state.clone();
            let (data, reads) = self.eval_trigger(&spec, cid.who.as_deref(), &game_snap, host)?;
            self.triggers.update_deps(cid.clone(), reads)?;
            if let Some(val) = data {
                break Some((cid, spec, val));
            }
        };

        let Some((cid, spec, data)) = found else {
            return Ok(false);
        };
        let effs = self
            .resolve_hook(
                spec.name.as_ref(),
                vec![HookValue::Value(data.clone())],
                host,
            )?
            .into_effects()?;
        self.apply_effects_internal(effs, CommitCause::Event, host)?;

        let post_game = self.state.clone();
        if spec.scope == TriggerEventScope::PerProtagonist {
            if let Some(w) = cid.who.as_deref() {
                if !post_game.characters.contains_key(w) {
                    return Ok(true);
                }
            }
        }
        let (post_data, post_reads) =
            self.eval_trigger(&spec, cid.who.as_deref(), &post_game, host)?;
        if post_data.as_ref().is_some_and(|pd| pd.py_eq(&data)) {
            return Err(EngineError::EventStillTrue {
                name: spec.name.to_string(),
                data: format!("{data:?}"),
            });
        }
        if self.triggers_synced {
            self.triggers
                .after_fire(cid, post_data.is_some(), post_reads)?;
        }
        Ok(true)
    }

    fn end_one(&mut self, host: &mut dyn KernelHost) -> Result<bool, EngineError> {
        self.ensure_scheduler();
        let Some(ready_who) = self.scheduler.peek_ready_end() else {
            return Ok(false);
        };
        let mut act = self
            .state
            .characters
            .get(ready_who.as_ref())
            .ok_or_else(|| StateError::CharacterNotFound(ready_who.to_string()))?
            .action
            .clone();
        if act.status != ActionStatus::Interrupted {
            act.status = ActionStatus::Finished;
        }
        self.current_action = Some(act.clone());
        let res = (|| -> Result<(), EngineError> {
            let effs = self
                .resolve_hook(HOOK_END_ACTION, vec![HookValue::Action(act.clone())], host)?
                .into_effects()?;
            let mut settled = act;
            settled.end_settled = true;
            self.set_action(ready_who.as_ref(), settled)?;
            self.apply_effects_internal(effs, CommitCause::ActionEnd, host)
        })();
        self.current_action = None;
        res?;
        Ok(true)
    }

    fn finish_no_end(&mut self, who: &str) -> Result<(), EngineError> {
        let Some(ch) = self.state.characters.get(who) else {
            return Ok(());
        };
        let act = &ch.action;
        if act.status == ActionStatus::InProgress
            && !self.ends.contains(act.action_id.as_ref())
            && act.end_time() <= self.state.clock
        {
            let mut done = act.clone();
            done.status = ActionStatus::Finished;
            done.end_settled = true;
            self.set_action(who, done)?;
        }
        Ok(())
    }

    fn step_inner(&mut self, host: &mut dyn KernelHost) -> Result<(), EngineError> {
        self.phase = StepPhase::Settle;
        if self.fire_event(host)? || self.end_one(host)? {
            self.unsettled += 1;
            if self.unsettled > self.cycle_limit {
                return Err(EngineError::EventCycle(self.cycle_limit));
            }
            return Ok(());
        }
        self.unsettled = 0;
        self.ensure_scheduler();
        if let Some(ready_who) = self.scheduler.peek_ready_pick() {
            self.phase = StepPhase::Pick;
            let picked = self.resolve_hook(
                HOOK_PICK_NEXT_ACTION,
                vec![HookValue::Value(Value::Str(ready_who.clone()))],
                host,
            )?;
            self.phase = StepPhase::Settle;
            let act = match picked {
                HookValue::Action(act) if act.who.as_ref() == ready_who.as_ref() => act,
                other => {
                    return Err(EngineError::InvalidPickResult(format!(
                        "{ready_who}'s pick returned {other:?}"
                    )));
                }
            };
            self.current_action = Some(act.clone());
            let res = (|| -> Result<(), EngineError> {
                let effs = self
                    .resolve_hook(HOOK_START_ACTION, vec![HookValue::Action(act)], host)?
                    .into_effects()?;
                self.apply_effects_internal(effs, CommitCause::ActionStart, host)?;
                self.finish_no_end(ready_who.as_ref())
            })();
            self.current_action = None;
            return res;
        }

        let start_clock = self.state.clock;
        let next_end = self
            .scheduler
            .next_end()
            .ok_or(EngineError::NoFutureActions)?;
        let clamped_val = self.resolve_hook(
            HOOK_CLAMP_TIME_ELAPSE,
            vec![
                HookValue::Value(Value::from(start_clock)),
                HookValue::Value(Value::from(next_end)),
            ],
            host,
        )?;
        let clamped_end = match clamped_val.as_i64() {
            Some(v) if start_clock <= v && v <= next_end => v,
            _ => {
                return Err(EngineError::InvalidClampEnd {
                    got: format!("{clamped_val:?}"),
                    start: start_clock,
                    end: next_end,
                });
            }
        };

        let before_clock = self.state.clock;
        let expired = self.scheduler.on_clock_change(clamped_end);
        let mut after_clock = self.state.with_clock(clamped_end);
        if !expired.is_empty() {
            let mut batch = StateBatch::new(after_clock);
            for who in &expired {
                let mut act = batch.action_of(who.as_ref())?.clone();
                act.status = ActionStatus::Finished;
                act.end_settled = true;
                batch.set_action(who.as_ref(), act)?;
            }
            after_clock = batch.finish();
        }
        self.state = after_clock;
        if self.triggers_synced {
            if clamped_end != before_clock {
                self.triggers.on_clock_change()?;
            }
            for who in &expired {
                self.triggers.on_action_change(who.as_ref(), true, true)?;
            }
        }
        self.boundary = self.state.clone();

        let elapsed = self
            .resolve_hook(
                HOOK_TIME_ELAPSE,
                vec![
                    HookValue::Value(Value::from(start_clock)),
                    HookValue::Value(Value::from(clamped_end)),
                ],
                host,
            )?
            .into_effects()?;
        self.apply_effects_internal(elapsed, CommitCause::TimeElapse, host)
    }

    /// Execute one atomic kernel step with rollback and `kernel.StepFailed` on error.
    pub fn step(&mut self, host: &mut dyn KernelHost) -> Result<(), EngineError> {
        if self.phase != StepPhase::Idle {
            return Err(EngineError::StepInsideStep);
        }
        if self.lifecycle.in_transition() {
            return Err(EngineError::LifecycleReentrancy("step()".to_string()));
        }
        let before = self.state.clone();
        self.boundary = before.clone();
        let outcome = self.step_inner(host);
        let result = match outcome {
            Ok(()) => {
                let moved = self.state.clock != before.clock;
                self.sub = if moved { 0 } else { self.sub + 1 };
                Ok(())
            }
            Err(EngineError::PickAborted) => Ok(()),
            Err(err) => {
                self.state = before.clone();
                self.boundary = before;
                self.invalidate_caches();
                match self.send(HOOK_STEP_FAILED, Vec::new(), host) {
                    Ok(_) => Err(err),
                    Err(hook_err) => Err(hook_err),
                }
            }
        };
        self.phase = StepPhase::Idle;
        self.boundary = self.state.clone();
        result
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::state::{Character, Characters};
    use std::collections::BTreeMap;
    use std::sync::Mutex;

    fn mk_idle_state(clock: i64, ends: &[(&str, i64)], char_data: &[(&str, &str, Value)]) -> GameState {
        let mut by_char: BTreeMap<&str, PersistentMap> = BTreeMap::new();
        for (who, key, val) in char_data {
            let entry = by_char.entry(*who).or_insert_with(PersistentMap::empty);
            *entry = entry.insert(*key, val.clone());
        }
        let chars = Characters::from_entries(ends.iter().map(|(who, end)| {
            let data = by_char.remove(who).unwrap_or_else(PersistentMap::empty);
            let act = Action::in_progress(*who, IDLE_ACTION, Value::Null, clock, end - clock).unwrap();
            (*who, Arc::new(Character::new(act, data)))
        }));
        GameState::new(clock, chars, PersistentMap::empty(), PersistentMap::empty())
    }

    #[test]
    fn four_phase_step_loop_native_callbacks_causes_and_current_action() {
        let mut engine = KernelEngine::new("kernel");
        let trace: Arc<Mutex<Vec<String>>> = Arc::new(Mutex::new(Vec::new()));
        let causes: Arc<Mutex<Vec<CommitCause>>> = Arc::new(Mutex::new(Vec::new()));

        // Rule for "counter"
        let t_rule = trace.clone();
        engine
            .register_rule(
                "counter",
                "plug",
                BodyCallback::Native(Arc::new(move |_view, args| {
                    let game = args[0].clone().into_game_state()?;
                    let HookValue::Effect(Effect::Change(ch)) = &args[1] else {
                        unreachable!();
                    };
                    let cur = match game.value(ch.who.as_deref(), ch.key.as_ref())? {
                        Some(Value::Int(IntVal::Small(n))) => *n,
                        _ => 0,
                    };
                    let add = match ch.operand {
                        Value::Int(IntVal::Small(n)) => n,
                        _ => 0,
                    };
                    t_rule.lock().unwrap().push(format!("rule:+{add}"));
                    Ok(HookValue::GameState(game.with_value(
                        ch.who.as_deref(),
                        ch.key.clone(),
                        Value::from(cur + add),
                    )?))
                })),
            )
            .unwrap();

        // Action "plug.Work" with end handler
        let t_start = trace.clone();
        engine.register_action(
            "plug.Work",
            BodyCallback::Native(Arc::new(move |view, args| {
                let act = args[0].clone().into_action()?;
                assert_eq!(
                    view.current_action().map(|a| a.action_id.as_ref()),
                    Some("plug.Work")
                );
                t_start
                    .lock()
                    .unwrap()
                    .push(format!("start:{}:{}", act.who, act.start));
                Ok(HookValue::Effects(vec![Effect::Change(ChangePayload {
                    who: Some(act.who),
                    key: Arc::from("counter"),
                    op: Arc::from("add"),
                    operand: Value::from(1i64),
                    reason: Value::Null,
                })]))
            })),
        );

        let t_end = trace.clone();
        engine
            .register_action_end(
                "plug.Work",
                BodyCallback::Native(Arc::new(move |view, args| {
                    let act = args[0].clone().into_action()?;
                    assert_eq!(act.status, ActionStatus::Finished);
                    assert_eq!(
                        view.current_action().map(|a| a.status),
                        Some(ActionStatus::Finished)
                    );
                    t_end
                        .lock()
                        .unwrap()
                        .push(format!("end:{}:{}", act.who, act.end_time()));
                    Ok(HookValue::Effects(vec![Effect::Change(ChangePayload {
                        who: Some(act.who),
                        key: Arc::from("counter"),
                        op: Arc::from("add"),
                        operand: Value::from(10i64),
                        reason: Value::Null,
                    })]))
                })),
            )
            .unwrap();

        // Event "plug.Ping" firing when a.ping == true
        let t_ev = trace.clone();
        engine.register_event(
            "plug",
            EventSpecCore::global(
                "plug.Ping",
                0i64,
                TriggerCallback::Native(Arc::new(|tracked, _| {
                    if matches!(tracked.value(Some("a"), "ping")?, Some(Value::Bool(true))) {
                        Ok(Some(Value::from("a")))
                    } else {
                        Ok(None)
                    }
                })),
            ),
            BodyCallback::Native(Arc::new(move |view, args| {
                assert!(view.current_action().is_none());
                let who = args[0].as_str().unwrap().to_string();
                t_ev.lock().unwrap().push(format!("event:{who}"));
                Ok(HookValue::Effects(vec![
                    Effect::StateChange {
                        who: Some(Arc::from(who.as_str())),
                        key: Arc::from("ping"),
                        old: Value::Bool(true),
                        new: Value::Bool(false),
                    },
                    Effect::Change(ChangePayload {
                        who: Some(Arc::from(who)),
                        key: Arc::from("counter"),
                        op: Arc::from("add"),
                        operand: Value::from(100i64),
                        reason: Value::Null,
                    }),
                ]))
            })),
        );

        // PickNextAction input hook selecting plug.Work(duration=10)
        engine
            .add_input_hook(
                "plug",
                HOOK_PICK_NEXT_ACTION,
                InputCallback::Native(Arc::new(|view, args| {
                    let who = args[0].as_str().unwrap();
                    let act = view.new_action("plug.Work", who, 10, Value::Null)?;
                    Ok(InputOutcome::Intercept(HookValue::Action(act)))
                })),
            )
            .unwrap();

        // Two-step ClampTimeElapse (clamps 0..10 to 4) + TimeElapse (checks boundary clock == 0)
        let t_elapse = trace.clone();
        engine
            .add_input_hook(
                "plug",
                HOOK_CLAMP_TIME_ELAPSE,
                InputCallback::Native(Arc::new(|_view, args| {
                    let start = args[0].as_i64().unwrap();
                    let end = args[1].as_i64().unwrap();
                    let clamped = if start < 4 && end > 4 { 4 } else { end };
                    Ok(InputOutcome::Continue(vec![
                        HookValue::Value(Value::from(start)),
                        HookValue::Value(Value::from(clamped)),
                    ]))
                })),
            )
            .unwrap();

        engine
            .add_output_hook(
                "plug",
                HOOK_TIME_ELAPSE,
                OutputCallback::Native(Arc::new(move |view, result| {
                    let mut effs = result.into_effects()?;
                    t_elapse
                        .lock()
                        .unwrap()
                        .push(format!("elapse_boundary_clock:{}", view.clock()));
                    effs.push(Effect::Change(ChangePayload {
                        who: Some(Arc::from("a")),
                        key: Arc::from("counter"),
                        op: Arc::from("add"),
                        operand: Value::from(1000i64),
                        reason: Value::Null,
                    }));
                    Ok(HookValue::Effects(effs))
                })),
            )
            .unwrap();

        // Commit maintainer capturing CommitDelta.cause
        let c_log = causes.clone();
        engine
            .add_native_commit_maintainer(
                "plug",
                WatchSpec::new(["counter"], Vec::<&str>::new(), false).unwrap(),
                Arc::new(move |_before, after, delta| {
                    c_log.lock().unwrap().push(delta.cause);
                    Ok(after.with_index("seen_cause", Value::from(delta.cause.as_str())))
                }),
            )
            .unwrap();

        let mut host = NoopHost;
        engine.load(["plug"], &mut host).unwrap();
        let init = mk_idle_state(0, &[("a", 0)], &[("a", "ping", Value::Bool(true))]);
        engine.reset_state(init.clone(), PersistentMap::empty(), &mut host).unwrap();

        // Preview produces CommitCause::Direct and does not mutate engine state.
        let prev = engine
            .preview(
                &init,
                &[Effect::Change(ChangePayload {
                    who: Some(Arc::from("a")),
                    key: Arc::from("counter"),
                    op: Arc::from("add"),
                    operand: Value::from(5i64),
                    reason: Value::Null,
                })],
                &mut host,
            )
            .unwrap();
        assert_eq!(prev.value(Some("a"), "counter").unwrap(), Some(&Value::from(5i64)));
        assert_eq!(engine.state().value(Some("a"), "counter").unwrap(), None);

        // Step 1: Event
        engine.step(&mut host).unwrap();
        assert_eq!(engine.state().clock, 0);
        assert_eq!(engine.instant(), (0, 1));
        assert!(engine.current_action().is_none());

        // Step 2: Pick + StartAction (Work, 0..10)
        engine.step(&mut host).unwrap();
        assert_eq!(engine.state().clock, 0);
        assert_eq!(engine.instant(), (0, 2));

        // Step 3: ClampTimeElapse clamps 0..10 -> 4, boundary advances to 4 before TimeElapse
        engine.step(&mut host).unwrap();
        assert_eq!(engine.state().clock, 4);
        assert_eq!(engine.instant(), (4, 0));

        // Step 4: TimeElapse 4..10, boundary advances to 10 before TimeElapse
        engine.step(&mut host).unwrap();
        assert_eq!(engine.state().clock, 10);
        assert_eq!(engine.instant(), (10, 0));

        // Step 5: EndAction for plug.Work
        engine.step(&mut host).unwrap();
        assert_eq!(engine.state().clock, 10);
        assert_eq!(engine.instant(), (10, 1));
        assert!(engine.state().characters.get("a").unwrap().action.end_settled);
        assert_eq!(
            engine.state().value(Some("a"), "counter").unwrap(),
            Some(&Value::from(2111i64))
        );

        assert_eq!(
            *causes.lock().unwrap(),
            vec![
                CommitCause::Direct,
                CommitCause::Event,
                CommitCause::ActionStart,
                CommitCause::TimeElapse,
                CommitCause::TimeElapse,
                CommitCause::ActionEnd,
            ]
        );
        assert_eq!(
            *trace.lock().unwrap(),
            vec![
                "rule:+5",
                "event:a",
                "rule:+100",
                "start:a:0",
                "rule:+1",
                "elapse_boundary_clock:4",
                "rule:+1000",
                "elapse_boundary_clock:10",
                "rule:+1000",
                "end:a:10",
                "rule:+10",
            ]
        );
    }

    #[test]
    fn rollback_step_failed_event_cycle_and_seal_enforcement() {
        let mut engine = KernelEngine::new("kernel");
        let failed_hits = Arc::new(Mutex::new(0u32));
        let fh = failed_hits.clone();

        engine
            .add_output_hook(
                "plug",
                HOOK_STEP_FAILED,
                OutputCallback::Native(Arc::new(move |_view, val| {
                    *fh.lock().unwrap() += 1;
                    Ok(val)
                })),
            )
            .unwrap();

        // Failing clamp_time_elapse (returns out-of-bounds end) triggers rollback + StepFailed.
        engine
            .add_output_hook(
                "bad_clamp",
                HOOK_CLAMP_TIME_ELAPSE,
                OutputCallback::Native(Arc::new(|_view, _val| Ok(HookValue::Value(Value::from(999i64))))),
            )
            .unwrap();

        let mut host = NoopHost;
        engine.load(["plug", "bad_clamp"], &mut host).unwrap();
        let s0 = mk_idle_state(0, &[("a", 10)], &[]);
        engine.reset_state(s0.clone(), PersistentMap::empty(), &mut host).unwrap();
        let err = engine.step(&mut host).unwrap_err();
        assert!(matches!(err, EngineError::InvalidClampEnd { .. }));
        assert_eq!(*engine.state(), s0);
        assert_eq!(*failed_hits.lock().unwrap(), 1);

        // Seal enforcement: sealing PickNextAction to owner rejects rogue module on load.
        engine.seal(HOOK_PICK_NEXT_ACTION, "owner").unwrap();
        engine
            .add_input_hook(
                "rogue",
                HOOK_PICK_NEXT_ACTION,
                InputCallback::Native(Arc::new(|_v, a| Ok(InputOutcome::Continue(a)))),
            )
            .unwrap();
        assert!(matches!(
            engine.load(["owner", "rogue"], &mut host),
            Err(EngineError::HookSealed(_))
        ));
        engine.unseal(HOOK_PICK_NEXT_ACTION, "owner").unwrap();

        // EventCycle after cycle_limit consecutive event steps.
        engine.set_cycle_limit(3);
        engine.register_event(
            "loop_mod",
            EventSpecCore::global(
                "loop_mod.Tick",
                0i64,
                TriggerCallback::Native(Arc::new(|tracked, _| {
                    let n = match tracked.value(None, "n")? {
                        Some(Value::Int(IntVal::Small(v))) => *v,
                        _ => 0,
                    };
                    Ok(Some(Value::from(n)))
                })),
            ),
            BodyCallback::Native(Arc::new(|_view, args| {
                let n = args[0].as_i64().unwrap();
                Ok(HookValue::Effects(vec![Effect::StateChange {
                    who: None,
                    key: Arc::from("n"),
                    old: if n == 0 { Value::Null } else { Value::from(n) },
                    new: Value::from(n + 1),
                }]))
            })),
        );
        engine.load(["plug", "loop_mod"], &mut host).unwrap();
        engine
            .reset_state(mk_idle_state(0, &[("a", 10)], &[]), PersistentMap::empty(), &mut host)
            .unwrap();
        for _ in 0..3 {
            engine.step(&mut host).unwrap();
        }
        let cyc = engine.step(&mut host).unwrap_err();
        assert_eq!(cyc, EngineError::EventCycle(3));
        assert_eq!(engine.state().value(None, "n").unwrap(), Some(&Value::from(3i64)));
        assert_eq!(*failed_hits.lock().unwrap(), 2);
    }

    #[test]
    fn mixed_native_and_host_callbacks_interoperate_in_load_order() {
        struct RecordingHost {
            log: Vec<String>,
        }
        impl KernelHost for RecordingHost {
            fn call_input_hook(
                &mut self,
                callback_id: u64,
                _view: &KernelView,
                args: Vec<HookValue>,
            ) -> Result<InputOutcome, EngineError> {
                let s = args[0].as_str().unwrap();
                self.log.push(format!("host_in:{callback_id}:{s}"));
                Ok(InputOutcome::Continue(vec![HookValue::Value(Value::from(
                    format!("{s}>h{callback_id}"),
                ))]))
            }
            fn call_output_hook(
                &mut self,
                callback_id: u64,
                _view: &KernelView,
                value: HookValue,
            ) -> Result<HookValue, EngineError> {
                let s = value.as_str().unwrap();
                self.log.push(format!("host_out:{callback_id}:{s}"));
                Ok(HookValue::Value(Value::from(format!("{s}<h{callback_id}"))))
            }
            fn call_body(
                &mut self,
                callback_id: u64,
                _view: &KernelView,
                args: Vec<HookValue>,
            ) -> Result<HookValue, EngineError> {
                let s = args[0].as_str().unwrap();
                self.log.push(format!("host_body:{callback_id}:{s}"));
                Ok(HookValue::Value(Value::from(format!("body({s})"))))
            }
            fn call_trigger(
                &mut self,
                _: u64,
                _: &str,
                _: Option<&str>,
                _: &GameState,
                _: &KernelView,
            ) -> Result<(Option<Value>, Vec<Slot>), EngineError> {
                Ok((None, Vec::new()))
            }
            fn call_maintainer(
                &mut self,
                _: u64,
                _: &GameState,
                cur: &GameState,
                _: &CommitDelta,
            ) -> Result<GameState, EngineError> {
                Ok(cur.clone())
            }
            fn call_lifecycle(&mut self, _: u64) -> Result<(), EngineError> {
                Ok(())
            }
        }

        let mut engine = KernelEngine::new("kernel");
        engine.register_export("demo.Pipe", BodyCallback::Host(10));
        // inner = Native, outer = Host
        engine
            .add_input_hook(
                "inner",
                "demo.Pipe",
                InputCallback::Native(Arc::new(|_v, args| {
                    let s = args[0].as_str().unwrap();
                    Ok(InputOutcome::Continue(vec![HookValue::Value(Value::from(
                        format!("{s}>nat"),
                    ))]))
                })),
            )
            .unwrap();
        engine
            .add_output_hook(
                "inner",
                "demo.Pipe",
                OutputCallback::Native(Arc::new(|_v, val| {
                    let s = val.as_str().unwrap();
                    Ok(HookValue::Value(Value::from(format!("{s}<nat"))))
                })),
            )
            .unwrap();
        engine
            .add_input_hook("outer", "demo.Pipe", InputCallback::Host(1))
            .unwrap();
        engine
            .add_output_hook("outer", "demo.Pipe", OutputCallback::Host(2))
            .unwrap();

        let mut host = RecordingHost { log: Vec::new() };
        engine.load(["inner", "outer"], &mut host).unwrap();
        let out = engine
            .call_export("demo.Pipe", vec![HookValue::Value(Value::from("x"))], &mut host)
            .unwrap();
        assert_eq!(out.as_str(), Some("body(x>h1>nat)<nat<h2"));
        assert_eq!(
            host.log,
            vec![
                "host_in:1:x",
                "host_body:10:x>h1>nat",
                "host_out:2:body(x>h1>nat)<nat",
            ]
        );
    }

    #[test]
    fn step_failed_error_propagates_and_restores_boundary_and_phase() {
        let mut engine = KernelEngine::new("kernel");
        let observed_boundary_clock = Arc::new(Mutex::new(None::<i64>));
        let obc = observed_boundary_clock.clone();

        engine
            .add_output_hook(
                "plug",
                HOOK_TIME_ELAPSE,
                OutputCallback::Native(Arc::new(|view, _val| {
                    // Boundary has already advanced to 10 before HOOK_TIME_ELAPSE.
                    assert_eq!(view.clock(), 10);
                    Err(EngineError::HostError("elapse_boom".to_string()))
                })),
            )
            .unwrap();
        engine
            .add_output_hook(
                "plug",
                HOOK_STEP_FAILED,
                OutputCallback::Native(Arc::new(move |view, _val| {
                    // Rollback must restore boundary to 0 before StepFailed runs.
                    *obc.lock().unwrap() = Some(view.clock());
                    Err(EngineError::HostError("step_failed_boom".to_string()))
                })),
            )
            .unwrap();

        let mut host = NoopHost;
        engine.load(["plug"], &mut host).unwrap();
        let s0 = mk_idle_state(0, &[("a", 10)], &[]);
        engine
            .reset_state(s0.clone(), PersistentMap::empty(), &mut host)
            .unwrap();

        let err = engine.step(&mut host).unwrap_err();
        assert_eq!(err, EngineError::HostError("step_failed_boom".to_string()));
        assert_eq!(*observed_boundary_clock.lock().unwrap(), Some(0));
        assert_eq!(engine.phase(), StepPhase::Idle);
        assert_eq!(*engine.state(), s0);
    }

    #[test]
    fn trigger_hooks_external_sort_key_add_char_and_current_action_hygiene() {
        struct ExtKeyHost {
            seen_ext: Vec<String>,
        }
        impl KernelHost for ExtKeyHost {
            fn call_input_hook(
                &mut self,
                _: u64,
                _: &KernelView,
                _: Vec<HookValue>,
            ) -> Result<InputOutcome, EngineError> {
                unreachable!()
            }
            fn call_output_hook(
                &mut self,
                _: u64,
                _: &KernelView,
                _: HookValue,
            ) -> Result<HookValue, EngineError> {
                unreachable!()
            }
            fn call_body(
                &mut self,
                _: u64,
                _: &KernelView,
                _: Vec<HookValue>,
            ) -> Result<HookValue, EngineError> {
                unreachable!()
            }
            fn call_trigger(
                &mut self,
                _: u64,
                _: &str,
                _: Option<&str>,
                _: &GameState,
                _: &KernelView,
            ) -> Result<(Option<Value>, Vec<Slot>), EngineError> {
                unreachable!()
            }
            fn call_maintainer(
                &mut self,
                _: u64,
                _: &GameState,
                cur: &GameState,
                _: &CommitDelta,
            ) -> Result<GameState, EngineError> {
                Ok(cur.clone())
            }
            fn call_lifecycle(&mut self, _: u64) -> Result<(), EngineError> {
                Ok(())
            }
            fn external_sort_key(
                &mut self,
                _event_idx: usize,
                _event_name: &str,
                who: &str,
            ) -> Result<SortKey, EngineError> {
                self.seen_ext.push(who.to_string());
                // Reverse rank so "z" sorts before "a".
                let rank = if who == "z" { 0 } else { 10 };
                Ok(SortKey::Int(IntVal::Small(rank)))
            }
        }

        let mut engine = KernelEngine::new("kernel");
        let fired = Arc::new(Mutex::new(Vec::<String>::new()));
        let fired_ev = fired.clone();

        // Register per-protagonist External-order event and hook its `.trigger` point.
        engine.register_event(
            "plug",
            EventSpecCore::per_protagonist(
                "plug.Greet",
                OrderMode::External,
                5i64,
                TriggerCallback::Native(Arc::new(|tracked, who| {
                    let w = who.unwrap();
                    if matches!(tracked.value(Some(w), "greet")?, Some(Value::Bool(true))) {
                        Ok(Some(Value::from(w)))
                    } else {
                        Ok(None)
                    }
                })),
            ),
            BodyCallback::Native(Arc::new(move |_view, args| {
                let tag = args[0].as_str().unwrap().to_string();
                let who = tag.trim_start_matches("hooked:").to_string();
                fired_ev.lock().unwrap().push(tag);
                Ok(HookValue::Effects(vec![Effect::StateChange {
                    who: Some(Arc::from(who)),
                    key: Arc::from("greet"),
                    old: Value::Bool(true),
                    new: Value::Bool(false),
                }]))
            })),
        );

        // `.trigger` is hook-only, so call_export must reject direct invocation.
        let mut host = ExtKeyHost {
            seen_ext: Vec::new(),
        };
        assert!(matches!(
            engine.call_export("plug.Greet.trigger", Vec::new(), &mut host),
            Err(EngineError::HookOnlyDirectCall(_))
        ));

        // Output hook on `plug.Greet.trigger` transforms truthy trigger data.
        engine
            .add_output_hook(
                "plug",
                "plug.Greet.trigger",
                OutputCallback::Native(Arc::new(|_view, val| match val {
                    HookValue::Value(Value::Str(s)) => {
                        Ok(HookValue::Value(Value::from(format!("hooked:{s}"))))
                    }
                    other => Ok(other),
                })),
            )
            .unwrap();

        // Action that adds a new character "z" with greet=true.
        engine.register_action(
            "plug.Spawn",
            BodyCallback::Native(Arc::new(|view, _args| {
                assert_eq!(
                    view.current_action().map(|a| a.action_id.as_ref()),
                    Some("plug.Spawn")
                );
                Ok(HookValue::Effects(vec![Effect::AddCharacter {
                    who: Arc::from("z"),
                    data: PersistentMap::empty().insert("greet", Value::Bool(true)),
                }]))
            })),
        );
        engine
            .register_action_end(
                "plug.Spawn",
                BodyCallback::Native(Arc::new(|view, _args| {
                    assert_eq!(
                        view.current_action().map(|a| a.action_id.as_ref()),
                        Some("plug.Spawn")
                    );
                    Ok(HookValue::Effects(Vec::new()))
                })),
            )
            .unwrap();
        engine
            .add_input_hook(
                "plug",
                HOOK_PICK_NEXT_ACTION,
                InputCallback::Native(Arc::new(|view, args| {
                    let who = args[0].as_str().unwrap();
                    let act = view.new_action("plug.Spawn", who, 5, Value::Null)?;
                    Ok(InputOutcome::Intercept(HookValue::Action(act)))
                })),
            )
            .unwrap();

        // Reset hook checking that current_action is None during kernel.Reset.
        let seen_reset_action = Arc::new(Mutex::new(Some("not_called".to_string())));
        let sra = seen_reset_action.clone();
        engine
            .add_output_hook(
                "plug",
                HOOK_RESET,
                OutputCallback::Native(Arc::new(move |view, val| {
                    *sra.lock().unwrap() =
                        view.current_action().map(|a| a.action_id.to_string());
                    Ok(val)
                })),
            )
            .unwrap();

        engine.load(["plug"], &mut host).unwrap();
        let init = mk_idle_state(0, &[("a", 0)], &[]);
        engine
            .reset_state(init.clone(), PersistentMap::empty(), &mut host)
            .unwrap();
        assert_eq!(*seen_reset_action.lock().unwrap(), None);
        assert!(engine.current_action().is_none());

        // Step 1: pick + start plug.Spawn, adding "z" while triggers are synced.
        engine.step(&mut host).unwrap();
        assert!(host.seen_ext.iter().any(|w| w == "z"));

        // Step 2: plug.Greet fires for newly added "z" through its hooked `.trigger`.
        engine.step(&mut host).unwrap();
        assert_eq!(*fired.lock().unwrap(), vec!["hooked:z"]);

        // Direct external send(HOOK_START_ACTION / HOOK_END_ACTION) while phase != Settle
        // must not leak current_action.
        let direct_act = engine
            .new_action("plug.Spawn", "a", 2, Value::Null)
            .unwrap();
        engine
            .send(
                HOOK_START_ACTION,
                vec![HookValue::Action(direct_act.clone())],
                &mut host,
            )
            .unwrap();
        assert!(engine.current_action().is_none());

        let mut finished = direct_act;
        finished.status = ActionStatus::Finished;
        engine
            .send(
                HOOK_END_ACTION,
                vec![HookValue::Action(finished)],
                &mut host,
            )
            .unwrap();
        assert!(engine.current_action().is_none());

        // Reset rollback preserves previous current_action if reset fails, clears on success.
        let leaked = engine
            .new_action("plug.Spawn", "a", 2, Value::Null)
            .unwrap();
        engine.current_action = Some(leaked.clone());
        let bad_game = GameState::new(
            0,
            Characters::from_entries([(
                "a",
                Arc::new(Character::new(
                    Action::in_progress("a", "unknown.Act", Value::Null, 0, 1).unwrap(),
                    PersistentMap::empty(),
                )),
            )]),
            PersistentMap::empty(),
            PersistentMap::empty(),
        );
        assert!(
            engine
                .reset_state(bad_game, PersistentMap::empty(), &mut host)
                .is_err()
        );
        assert_eq!(engine.current_action(), Some(&leaked));
        engine
            .reset_state(init, PersistentMap::empty(), &mut host)
            .unwrap();
        assert!(engine.current_action().is_none());
    }
}

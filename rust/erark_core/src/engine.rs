use std::collections::{HashMap, HashSet};
use std::fmt;
use std::sync::Arc;

use crate::hooks::HookIndex;
use crate::lifecycle::LifecycleError;
use crate::state::StateError;
use crate::triggers::TriggerError;
use crate::value::{PersistentMap, Value};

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

/// Errors produced by the kernel step engine and hook seal table.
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
            Self::InvalidClampEnd { got, start, end } => {
                write!(
                    f,
                    "clamp_time_elapse returned {got}, expected int in [{start}, {end}]"
                )
            }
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
    },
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn seal_table_enforces_single_owner_and_load_validation() {
        let mut hooks = HookIndex::new();
        hooks.add_input("mod_owner", HOOK_PICK_NEXT_ACTION, 1);
        hooks.add_input("mod_other", HOOK_PICK_NEXT_ACTION, 2);

        let mut seals = SealTable::new();
        seals
            .seal(HOOK_PICK_NEXT_ACTION, "mod_owner", &hooks)
            .expect("unloaded owner seal succeeds");

        assert!(matches!(
            seals.seal(HOOK_PICK_NEXT_ACTION, "mod_other", &hooks),
            Err(EngineError::HookSealed(_))
        ));

        let both: Vec<Arc<str>> = vec![Arc::from("mod_owner"), Arc::from("mod_other")];
        assert!(matches!(
            seals.validate_for_load(&both, &hooks),
            Err(EngineError::HookSealed(_))
        ));

        let owner_only: Vec<Arc<str>> = vec![Arc::from("mod_owner")];
        seals
            .validate_for_load(&owner_only, &hooks)
            .expect("owner-only load succeeds");
        hooks.load(owner_only.iter().cloned());
        seals.refresh_active(&owner_only);
        assert_eq!(
            seals.active_owner_of(HOOK_PICK_NEXT_ACTION),
            Some("mod_owner")
        );

        assert!(matches!(
            seals.unseal(HOOK_PICK_NEXT_ACTION, "mod_other"),
            Err(EngineError::HookSealed(_))
        ));
        seals
            .unseal(HOOK_PICK_NEXT_ACTION, "mod_owner")
            .expect("owner unseal succeeds");
        assert_eq!(seals.owner_of(HOOK_PICK_NEXT_ACTION), None);
    }
}

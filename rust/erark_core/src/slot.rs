use std::sync::Arc;

/// Strongly-typed state dependency / write tracking slot.
///
/// Mirrors the tuple slot vocabulary in `Script/Kernel/read_views.py`
/// without carrying any domain-specific semantics.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum Slot {
    Clock,
    Roster,
    GlobalAll,
    IndexAll,
    Untracked,
    Global(Arc<str>),
    GlobalPresent(Arc<str>),
    GlobalSub(Arc<str>, Arc<str>),
    Index(Arc<str>),
    IndexPresent(Arc<str>),
    IndexSub(Arc<str>, Arc<str>),
    Char(Arc<str>, Arc<str>),
    CharField(Arc<str>, Arc<str>, Arc<str>),
    GlobalField(Arc<str>, Arc<str>),
    CharAll(Arc<str>),
    CharAction(Arc<str>),
    CharExists(Arc<str>),
}

impl Slot {
    pub fn global(key: impl Into<Arc<str>>) -> Self {
        Self::Global(key.into())
    }

    pub fn global_present(key: impl Into<Arc<str>>) -> Self {
        Self::GlobalPresent(key.into())
    }

    pub fn global_sub(key: impl Into<Arc<str>>, sub: impl Into<Arc<str>>) -> Self {
        Self::GlobalSub(key.into(), sub.into())
    }

    pub fn index(key: impl Into<Arc<str>>) -> Self {
        Self::Index(key.into())
    }

    pub fn index_present(key: impl Into<Arc<str>>) -> Self {
        Self::IndexPresent(key.into())
    }

    pub fn index_sub(key: impl Into<Arc<str>>, sub: impl Into<Arc<str>>) -> Self {
        Self::IndexSub(key.into(), sub.into())
    }

    pub fn char_key(who: impl Into<Arc<str>>, key: impl Into<Arc<str>>) -> Self {
        Self::Char(who.into(), key.into())
    }

    pub fn char_all(who: impl Into<Arc<str>>) -> Self {
        Self::CharAll(who.into())
    }

    pub fn char_action(who: impl Into<Arc<str>>) -> Self {
        Self::CharAction(who.into())
    }

    pub fn char_exists(who: impl Into<Arc<str>>) -> Self {
        Self::CharExists(who.into())
    }

    pub fn tag(&self) -> &'static str {
        match self {
            Self::Clock => "clock",
            Self::Roster => "roster",
            Self::GlobalAll => "global_all",
            Self::IndexAll => "index_all",
            Self::Untracked => "untracked",
            Self::Global(_) => "g",
            Self::GlobalPresent(_) => "gp",
            Self::GlobalSub(_, _) => "gs",
            Self::Index(_) => "i",
            Self::IndexPresent(_) => "ip",
            Self::IndexSub(_, _) => "is",
            Self::Char(_, _) => "c",
            Self::CharField(_, _, _) => "cf",
            Self::GlobalField(_, _) => "gf",
            Self::CharAll(_) => "ca",
            Self::CharAction(_) => "a",
            Self::CharExists(_) => "e",
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeSet;

    #[test]
    fn slot_tags_and_ordering() {
        let slots = [
            Slot::Clock,
            Slot::Roster,
            Slot::GlobalAll,
            Slot::IndexAll,
            Slot::Untracked,
            Slot::global("k"),
            Slot::global_present("k"),
            Slot::global_sub("k", "sub"),
            Slot::index("idx"),
            Slot::index_present("idx"),
            Slot::index_sub("idx", "sub"),
            Slot::char_key("0", "pos"),
            Slot::char_all("0"),
            Slot::char_action("0"),
            Slot::char_exists("0"),
        ];
        let set: BTreeSet<Slot> = slots.iter().cloned().collect();
        assert_eq!(set.len(), slots.len());
        assert_eq!(Slot::Clock.tag(), "clock");
        assert_eq!(Slot::global_sub("k", "s").tag(), "gs");
        assert_eq!(Slot::index_sub("i", "s").tag(), "is");
        assert_eq!(Slot::char_key("0", "k").tag(), "c");
        assert_eq!(Slot::char_action("0").tag(), "a");
        assert_eq!(Slot::char_exists("0").tag(), "e");
    }
}

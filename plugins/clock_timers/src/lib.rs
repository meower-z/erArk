use std::error::Error;
use std::fmt;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TimerError {
    NonPositiveInterval,
    Overflow,
}

impl fmt::Display for TimerError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            TimerError::NonPositiveInterval => {
                write!(f, "periodic timer interval must be positive")
            }
            TimerError::Overflow => write!(f, "timer stop minute overflowed i64"),
        }
    }
}

impl Error for TimerError {}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TimerSpec {
    OneShot { at: i64 },
    Periodic { interval: i64, anchor: i64 },
}

impl TimerSpec {
    pub fn one_shot(at: i64) -> Self {
        Self::OneShot { at }
    }

    pub fn periodic(interval: i64, anchor: i64) -> Result<Self, TimerError> {
        if interval <= 0 {
            return Err(TimerError::NonPositiveInterval);
        }
        Ok(Self::Periodic { interval, anchor })
    }

    fn next_stop_after_i128(&self, now: i64) -> Result<Option<i128>, TimerError> {
        match *self {
            TimerSpec::OneShot { at } => {
                if at > now {
                    Ok(Some(i128::from(at)))
                } else {
                    Ok(None)
                }
            }
            TimerSpec::Periodic { interval, anchor } => {
                if interval <= 0 {
                    return Err(TimerError::NonPositiveInterval);
                }
                let interval_128 = i128::from(interval);
                let diff = i128::from(now) - i128::from(anchor);
                let rem = diff.rem_euclid(interval_128);
                let step = interval_128 - rem;
                Ok(Some(i128::from(now) + step))
            }
        }
    }

    pub fn next_stop_after(&self, now: i64) -> Result<Option<i64>, TimerError> {
        match self.next_stop_after_i128(now)? {
            None => Ok(None),
            Some(next) => i64::try_from(next)
                .map(Some)
                .map_err(|_| TimerError::Overflow),
        }
    }
}

fn earliest_stop_i128<I>(timers: I, now: i64) -> Result<Option<i128>, TimerError>
where
    I: IntoIterator<Item = TimerSpec>,
{
    let mut earliest: Option<i128> = None;
    for spec in timers {
        if let Some(candidate) = spec.next_stop_after_i128(now)? {
            earliest = match earliest {
                Some(best) if best <= candidate => Some(best),
                _ => Some(candidate),
            };
        }
    }
    Ok(earliest)
}

pub fn next_stop_after<I>(timers: I, now: i64) -> Result<Option<i64>, TimerError>
where
    I: IntoIterator<Item = TimerSpec>,
{
    match earliest_stop_i128(timers, now)? {
        None => Ok(None),
        Some(stop) => i64::try_from(stop)
            .map(Some)
            .map_err(|_| TimerError::Overflow),
    }
}

pub fn clamp_time_elapse<I>(timers: I, start: i64, end: i64) -> Result<i64, TimerError>
where
    I: IntoIterator<Item = TimerSpec>,
{
    if end <= start {
        return Ok(end);
    }
    let end_128 = i128::from(end);
    match earliest_stop_i128(timers, start)? {
        Some(stop) if stop < end_128 => Ok(stop as i64),
        _ => Ok(end),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn oneshot_strictly_greater_than_now_and_stale_ignored() {
        let past = TimerSpec::one_shot(10);
        let exact = TimerSpec::one_shot(20);
        let future = TimerSpec::one_shot(25);

        assert_eq!(past.next_stop_after(20), Ok(None));
        assert_eq!(exact.next_stop_after(20), Ok(None));
        assert_eq!(future.next_stop_after(20), Ok(Some(25)));

        assert_eq!(next_stop_after([past, exact], 20), Ok(None));
        assert_eq!(clamp_time_elapse([past, exact], 20, 100), Ok(100));
        assert_eq!(clamp_time_elapse([past, exact, future], 20, 100), Ok(25));
    }

    #[test]
    fn periodic_zero_anchor_and_shifted_anchor_beats() {
        let five_min = TimerSpec::periodic(5, 0).unwrap();
        assert_eq!(five_min.next_stop_after(0), Ok(Some(5)));
        assert_eq!(five_min.next_stop_after(1), Ok(Some(5)));
        assert_eq!(five_min.next_stop_after(4), Ok(Some(5)));
        assert_eq!(five_min.next_stop_after(5), Ok(Some(10)));
        assert_eq!(five_min.next_stop_after(-1), Ok(Some(0)));
        assert_eq!(five_min.next_stop_after(-5), Ok(Some(0)));
        assert_eq!(five_min.next_stop_after(-6), Ok(Some(-5)));

        let daily_six = TimerSpec::periodic(1440, 360).unwrap();
        assert_eq!(daily_six.next_stop_after(0), Ok(Some(360)));
        assert_eq!(daily_six.next_stop_after(359), Ok(Some(360)));
        assert_eq!(daily_six.next_stop_after(360), Ok(Some(1800)));
        assert_eq!(daily_six.next_stop_after(1440), Ok(Some(1800)));

        let shifted = TimerSpec::periodic(10, 1003).unwrap();
        assert_eq!(shifted.next_stop_after(0), Ok(Some(3)));
        assert_eq!(shifted.next_stop_after(3), Ok(Some(13)));
    }

    #[test]
    fn periodic_rejects_non_positive_interval() {
        assert_eq!(
            TimerSpec::periodic(0, 0),
            Err(TimerError::NonPositiveInterval)
        );
        assert_eq!(
            TimerSpec::periodic(-5, 0),
            Err(TimerError::NonPositiveInterval)
        );
        let raw_bad = TimerSpec::Periodic {
            interval: 0,
            anchor: 0,
        };
        assert_eq!(
            raw_bad.next_stop_after(10),
            Err(TimerError::NonPositiveInterval)
        );
    }

    #[test]
    fn concurrent_oneshot_and_periodic_pick_minimum_strictly_after_now() {
        let timers = [
            TimerSpec::one_shot(5),
            TimerSpec::one_shot(10),
            TimerSpec::one_shot(23),
            TimerSpec::periodic(15, 0).unwrap(),
            TimerSpec::periodic(1440, 0).unwrap(),
        ];

        assert_eq!(next_stop_after(timers, 10), Ok(Some(15)));
        assert_eq!(clamp_time_elapse(timers, 10, 100), Ok(15));
        assert_eq!(next_stop_after(timers, 15), Ok(Some(23)));
        assert_eq!(clamp_time_elapse(timers, 15, 100), Ok(23));
        assert_eq!(next_stop_after(timers, 23), Ok(Some(30)));
        assert_eq!(clamp_time_elapse(timers, 23, 25), Ok(25));
    }

    #[test]
    fn empty_non_advancing_and_i64_boundary_behavior() {
        let empty: [TimerSpec; 0] = [];
        assert_eq!(next_stop_after(empty, 42), Ok(None));
        assert_eq!(clamp_time_elapse(empty, 42, 100), Ok(100));

        let beat = TimerSpec::periodic(5, 0).unwrap();
        assert_eq!(clamp_time_elapse([beat], 10, 10), Ok(10));
        assert_eq!(clamp_time_elapse([beat], 10, 5), Ok(5));

        let near_max = i64::MAX - 2;
        let wide_periodic = TimerSpec::periodic(10, 0).unwrap();
        assert_eq!(
            wide_periodic.next_stop_after(near_max),
            Err(TimerError::Overflow)
        );
        assert_eq!(
            clamp_time_elapse([wide_periodic], near_max, i64::MAX),
            Ok(i64::MAX)
        );
        let earlier_oneshot = TimerSpec::one_shot(i64::MAX - 1);
        assert_eq!(
            next_stop_after([wide_periodic, earlier_oneshot], near_max),
            Ok(Some(i64::MAX - 1))
        );
        assert_eq!(
            clamp_time_elapse([wide_periodic, earlier_oneshot], near_max, i64::MAX),
            Ok(i64::MAX - 1)
        );

        let extreme_anchor = TimerSpec::periodic(7, i64::MIN).unwrap();
        let next_from_max = extreme_anchor.next_stop_after(0).unwrap().unwrap();
        assert!(next_from_max > 0 && next_from_max <= 7);
    }
}

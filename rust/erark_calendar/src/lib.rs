use std::error::Error;
use std::fmt;

const SECONDS_PER_DAY: i64 = 86_400;
const MINUTES_PER_DAY: i64 = 1_440;
const MICROSECONDS_PER_SECOND: i64 = 1_000_000;
const MICROSECONDS_PER_MINUTE: i128 = 60_000_000;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CalendarError {
    EmptySeasons,
    InvalidSeasonMonths,
    ZeroDaysPerSeason,
    InvalidWeekday,
}

impl fmt::Display for CalendarError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            CalendarError::EmptySeasons => write!(f, "season_months must not be empty"),
            CalendarError::InvalidSeasonMonths => {
                write!(f, "season_months must be strictly increasing within 1..=12")
            }
            CalendarError::ZeroDaysPerSeason => {
                write!(f, "days_per_season must be at least 1")
            }
            CalendarError::InvalidWeekday => write!(f, "anchor_weekday must be within 0..=6"),
        }
    }
}

impl Error for CalendarError {}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CyclicCalendar {
    season_months: Vec<u8>,
    days_per_season: u32,
    year_days: u32,
    anchor_day_index: i64,
    anchor_weekday: u8,
}

fn normalize_parts(days: i64, seconds: i64, microseconds: i64) -> (i64, u32, u32) {
    let extra_sec = microseconds.div_euclid(MICROSECONDS_PER_SECOND);
    let norm_us = microseconds.rem_euclid(MICROSECONDS_PER_SECOND) as u32;
    let total_sec = seconds + extra_sec;
    let extra_days = total_sec.div_euclid(SECONDS_PER_DAY);
    let norm_sec = total_sec.rem_euclid(SECONDS_PER_DAY) as u32;
    (days + extra_days, norm_sec, norm_us)
}

impl CyclicCalendar {
    pub fn new(
        season_months: Vec<u8>,
        days_per_season: u32,
        anchor_year: i32,
        anchor_month: u8,
        anchor_day: u8,
        anchor_weekday: u8,
    ) -> Result<Self, CalendarError> {
        if season_months.is_empty() {
            return Err(CalendarError::EmptySeasons);
        }
        let mut prev = 0u8;
        for &m in &season_months {
            if !(1..=12).contains(&m) || m <= prev {
                return Err(CalendarError::InvalidSeasonMonths);
            }
            prev = m;
        }
        if days_per_season == 0 {
            return Err(CalendarError::ZeroDaysPerSeason);
        }
        if anchor_weekday >= 7 {
            return Err(CalendarError::InvalidWeekday);
        }
        let year_days = (season_months.len() as u32).saturating_mul(days_per_season);
        let mut cal = Self {
            season_months,
            days_per_season,
            year_days,
            anchor_day_index: 0,
            anchor_weekday,
        };
        let (anchor_day_index, _, _) =
            cal.to_play_parts(anchor_year, anchor_month, anchor_day, 0, 0, 0, 0);
        cal.anchor_day_index = anchor_day_index;
        Ok(cal)
    }

    #[inline]
    fn year_days_i64(&self) -> i64 {
        let _ = self.year_days;
        (self.season_months.len() as i64) * (self.days_per_season as i64)
    }

    pub fn season_month(&self, month: u8) -> u8 {
        if month == 0 {
            return 0;
        }
        self.season_months
            .iter()
            .copied()
            .find(|&m| m >= month)
            .unwrap_or(month)
    }

    #[allow(clippy::too_many_arguments)]
    pub fn to_play_parts(
        &self,
        year: i32,
        month: u8,
        day: u8,
        hour: u8,
        minute: u8,
        second: u8,
        microsecond: u32,
    ) -> (i64, u32, u32) {
        let year_days = self.year_days_i64();
        let dps = self.days_per_season as i64;
        let Some(season_idx) = self.season_months.iter().position(|&m| m >= month) else {
            return ((year as i64 + 1) * year_days, 0, 0);
        };
        let season_month = self.season_months[season_idx];
        let day_index = (year as i64) * year_days + (season_idx as i64) * dps;
        if season_month != month {
            return (day_index, 0, 0);
        }
        if (day as u32) > self.days_per_season {
            return (day_index + dps, 0, 0);
        }
        let days = day_index + (day as i64) - 1;
        let seconds = (hour as i64) * 3_600 + (minute as i64) * 60 + (second as i64);
        normalize_parts(days, seconds, microsecond as i64)
    }

    pub fn from_play_parts(
        &self,
        days: i64,
        seconds: u32,
        microseconds: u32,
    ) -> (i32, u8, u8, u8, u8, u8, u32) {
        let (norm_days, norm_sec, norm_us) =
            normalize_parts(days, seconds as i64, microseconds as i64);
        let year_days = self.year_days_i64();
        let dps = self.days_per_season as i64;
        let year = norm_days
            .div_euclid(year_days)
            .clamp(i32::MIN as i64, i32::MAX as i64) as i32;
        let rem_year = norm_days.rem_euclid(year_days);
        let season_idx = rem_year.div_euclid(dps) as usize;
        let day = (rem_year.rem_euclid(dps) + 1) as u8;
        let hour = (norm_sec / 3_600) as u8;
        let rem_sec = norm_sec % 3_600;
        let minute = (rem_sec / 60) as u8;
        let second = (rem_sec % 60) as u8;
        (
            year,
            self.season_months[season_idx],
            day,
            hour,
            minute,
            second,
            norm_us,
        )
    }

    pub fn minutes_to_date(&self, total_minutes: i64) -> (i32, u8, u8, u8, u8) {
        let days = total_minutes.div_euclid(MINUTES_PER_DAY);
        let rem_min = total_minutes.rem_euclid(MINUTES_PER_DAY) as u32;
        let year_days = self.year_days_i64();
        let dps = self.days_per_season as i64;
        let year = days
            .div_euclid(year_days)
            .clamp(i32::MIN as i64, i32::MAX as i64) as i32;
        let rem_year = days.rem_euclid(year_days);
        let season_idx = rem_year.div_euclid(dps) as usize;
        let day = (rem_year.rem_euclid(dps) + 1) as u8;
        let hour = (rem_min / 60) as u8;
        let minute = (rem_min % 60) as u8;
        (year, self.season_months[season_idx], day, hour, minute)
    }

    #[allow(clippy::too_many_arguments)]
    pub fn to_minutes(
        &self,
        year: i32,
        month: u8,
        day: u8,
        hour: u8,
        minute: u8,
        second: u8,
        microsecond: u32,
    ) -> i64 {
        let (days, seconds, microseconds) =
            self.to_play_parts(year, month, day, hour, minute, second, microsecond);
        let total_us = ((days as i128) * (SECONDS_PER_DAY as i128) + (seconds as i128))
            * (MICROSECONDS_PER_SECOND as i128)
            + (microseconds as i128);
        (total_us / MICROSECONDS_PER_MINUTE) as i64
    }

    pub fn weekday_from_parts(&self, year: i32, month: u8, day: u8) -> u8 {
        let (days, _, _) = self.to_play_parts(year, month, day, 0, 0, 0, 0);
        let delta =
            (days as i128) - (self.anchor_day_index as i128) + (self.anchor_weekday as i128);
        delta.rem_euclid(7) as u8
    }

    pub fn day_index(total_minutes: i64) -> i64 {
        total_minutes.div_euclid(MINUTES_PER_DAY)
    }

    pub fn next_midnight(total_minutes: i64) -> i64 {
        (total_minutes.div_euclid(MINUTES_PER_DAY) + 1) * MINUTES_PER_DAY
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn standard_calendar() -> CyclicCalendar {
        CyclicCalendar::new(vec![3, 6, 9, 12], 30, 2019, 3, 1, 4).unwrap()
    }

    #[test]
    fn validates_constructor_arguments() {
        assert_eq!(
            CyclicCalendar::new(vec![], 30, 2019, 3, 1, 4),
            Err(CalendarError::EmptySeasons)
        );
        assert_eq!(
            CyclicCalendar::new(vec![0, 6], 30, 2019, 6, 1, 0),
            Err(CalendarError::InvalidSeasonMonths)
        );
        assert_eq!(
            CyclicCalendar::new(vec![3, 13], 30, 2019, 3, 1, 0),
            Err(CalendarError::InvalidSeasonMonths)
        );
        assert_eq!(
            CyclicCalendar::new(vec![6, 3], 30, 2019, 3, 1, 0),
            Err(CalendarError::InvalidSeasonMonths)
        );
        assert_eq!(
            CyclicCalendar::new(vec![3, 3], 30, 2019, 3, 1, 0),
            Err(CalendarError::InvalidSeasonMonths)
        );
        assert_eq!(
            CyclicCalendar::new(vec![3, 6, 9, 12], 0, 2019, 3, 1, 0),
            Err(CalendarError::ZeroDaysPerSeason)
        );
        assert_eq!(
            CyclicCalendar::new(vec![3, 6, 9, 12], 30, 2019, 3, 1, 7),
            Err(CalendarError::InvalidWeekday)
        );
    }

    #[test]
    fn season_month_mapping_and_out_of_range() {
        let cal = standard_calendar();
        let expected = [
            (0, 0),
            (1, 3),
            (2, 3),
            (3, 3),
            (4, 6),
            (5, 6),
            (6, 6),
            (7, 9),
            (8, 9),
            (9, 9),
            (10, 12),
            (11, 12),
            (12, 12),
            (13, 13),
        ];
        for (m, exp) in expected {
            assert_eq!(cal.season_month(m), exp);
        }
    }

    #[test]
    fn to_and_from_play_parts_roundtrip_and_skipped_rollover() {
        let cal = standard_calendar();
        let parts = cal.to_play_parts(2019, 3, 1, 8, 30, 45, 123_456);
        assert_eq!(parts, (2019 * 120, 8 * 3600 + 30 * 60 + 45, 123_456));
        assert_eq!(
            cal.from_play_parts(parts.0, parts.1, parts.2),
            (2019, 3, 1, 8, 30, 45, 123_456)
        );

        let skipped = cal.to_play_parts(2019, 4, 15, 12, 34, 56, 789);
        assert_eq!(skipped, (2019 * 120 + 30, 0, 0));
        assert_eq!(
            cal.from_play_parts(skipped.0, skipped.1, skipped.2),
            (2019, 6, 1, 0, 0, 0, 0)
        );

        let day31 = cal.to_play_parts(2019, 3, 31, 23, 59, 59, 999_999);
        assert_eq!(day31, (2019 * 120 + 30, 0, 0));
        assert_eq!(
            cal.from_play_parts(day31.0, day31.1, day31.2),
            (2019, 6, 1, 0, 0, 0, 0)
        );

        let dec31 = cal.to_play_parts(2019, 12, 31, 10, 0, 0, 0);
        assert_eq!(dec31, (2020 * 120, 0, 0));
        assert_eq!(
            cal.from_play_parts(dec31.0, dec31.1, dec31.2),
            (2020, 3, 1, 0, 0, 0, 0)
        );

        let carried = cal.from_play_parts(2019 * 120, 86_400 + 3_661, 1_500_000);
        assert_eq!(carried, (2019, 3, 2, 1, 1, 2, 500_000));
    }

    #[test]
    fn custom_two_season_calendar() {
        let cal = CyclicCalendar::new(vec![2, 8], 15, 100, 2, 1, 2).unwrap();
        assert_eq!(cal.season_month(1), 2);
        assert_eq!(cal.season_month(2), 2);
        assert_eq!(cal.season_month(3), 8);
        assert_eq!(cal.season_month(8), 8);
        assert_eq!(cal.season_month(9), 9);

        let end_s1 = cal.to_play_parts(100, 2, 15, 23, 59, 0, 0);
        assert_eq!(end_s1, (100 * 30 + 14, 23 * 3600 + 59 * 60, 0));
        assert_eq!(
            cal.from_play_parts(end_s1.0 + 1, 0, 0),
            (100, 8, 1, 0, 0, 0, 0)
        );

        let rollover = cal.to_play_parts(100, 2, 16, 12, 0, 0, 0);
        assert_eq!(rollover, (100 * 30 + 15, 0, 0));
        assert_eq!(
            cal.from_play_parts(rollover.0, 0, 0),
            (100, 8, 1, 0, 0, 0, 0)
        );

        let after_last = cal.to_play_parts(100, 10, 5, 12, 0, 0, 0);
        assert_eq!(after_last, (101 * 30, 0, 0));
        assert_eq!(
            cal.from_play_parts(after_last.0, 0, 0),
            (101, 2, 1, 0, 0, 0, 0)
        );

        assert_eq!(cal.weekday_from_parts(100, 2, 1), 2);
        assert_eq!(cal.weekday_from_parts(100, 2, 15), (2 + 14) % 7);
        assert_eq!(cal.weekday_from_parts(100, 8, 1), (2 + 15) % 7);
    }

    #[test]
    fn negative_minutes_and_days_match_euclidean_divmod() {
        let cal = standard_calendar();
        assert_eq!(cal.from_play_parts(-1, 0, 0), (-1, 12, 30, 0, 0, 0, 0));
        assert_eq!(cal.minutes_to_date(-1), (-1, 12, 30, 23, 59));
        assert_eq!(cal.minutes_to_date(-1440), (-1, 12, 30, 0, 0));
        assert_eq!(cal.minutes_to_date(-1441), (-1, 12, 29, 23, 59));
        assert_eq!(CyclicCalendar::day_index(-1), -1);
        assert_eq!(CyclicCalendar::day_index(-1440), -1);
        assert_eq!(CyclicCalendar::day_index(-1441), -2);
        assert_eq!(CyclicCalendar::next_midnight(0), 1440);
        assert_eq!(CyclicCalendar::next_midnight(1439), 1440);
        assert_eq!(CyclicCalendar::next_midnight(1440), 2880);
        assert_eq!(CyclicCalendar::next_midnight(-1), 0);
        assert_eq!(CyclicCalendar::next_midnight(-1440), 0);
        assert_eq!(CyclicCalendar::next_midnight(-1441), -1440);
    }

    #[test]
    fn weekday_continuity_across_seasons_and_years() {
        let cal = standard_calendar();
        assert_eq!(cal.weekday_from_parts(2019, 3, 1), 4);
        assert_eq!(cal.weekday_from_parts(2019, 3, 30), 5);
        assert_eq!(cal.weekday_from_parts(2019, 6, 1), 6);
        assert_eq!(cal.weekday_from_parts(2019, 6, 2), 0);
        assert_eq!(cal.weekday_from_parts(2018, 12, 30), 3);
        assert_eq!(cal.weekday_from_parts(2019, 4, 15), 6);
        assert_eq!(cal.weekday_from_parts(2019, 3, 31), 6);
    }

    #[test]
    fn to_minutes_truncates_toward_zero() {
        let cal = standard_calendar();
        let base_min = (2019i64 * 120) * 1440;
        assert_eq!(cal.to_minutes(2019, 3, 1, 0, 0, 0, 0), base_min);
        assert_eq!(cal.to_minutes(2019, 3, 1, 0, 0, 59, 999_999), base_min);
        assert_eq!(cal.to_minutes(2019, 3, 1, 0, 1, 0, 0), base_min + 1);
        assert_eq!(cal.to_minutes(-1, 12, 30, 23, 59, 30, 0), 0);
        assert_eq!(cal.to_minutes(-1, 12, 30, 23, 59, 0, 0), -1);
        assert_eq!(cal.to_minutes(-1, 12, 30, 23, 58, 59, 999_999), -1);
    }
}

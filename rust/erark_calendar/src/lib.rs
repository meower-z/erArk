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
    InvalidDaysPerSeason,
    InvalidWeekday,
    Overflow,
}

impl fmt::Display for CalendarError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            CalendarError::EmptySeasons => write!(f, "season_months must not be empty"),
            CalendarError::InvalidSeasonMonths => {
                write!(f, "season_months must be strictly increasing within 1..=12")
            }
            CalendarError::InvalidDaysPerSeason => {
                write!(f, "days_per_season must be within 1..=255")
            }
            CalendarError::InvalidWeekday => write!(f, "anchor_weekday must be within 0..=6"),
            CalendarError::Overflow => write!(f, "calendar arithmetic overflow"),
        }
    }
}

impl Error for CalendarError {}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CyclicCalendar {
    season_months: Vec<u8>,
    days_per_season: u8,
    year_days: i64,
    anchor_day_index: i64,
    anchor_weekday: u8,
}

fn normalize_parts(
    days: i64,
    seconds: i64,
    microseconds: i64,
) -> Result<(i64, u32, u32), CalendarError> {
    let extra_sec = microseconds.div_euclid(MICROSECONDS_PER_SECOND);
    let norm_us = microseconds.rem_euclid(MICROSECONDS_PER_SECOND) as u32;
    let total_sec = seconds
        .checked_add(extra_sec)
        .ok_or(CalendarError::Overflow)?;
    let extra_days = total_sec.div_euclid(SECONDS_PER_DAY);
    let norm_sec = total_sec.rem_euclid(SECONDS_PER_DAY) as u32;
    let norm_days = days
        .checked_add(extra_days)
        .ok_or(CalendarError::Overflow)?;
    Ok((norm_days, norm_sec, norm_us))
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
        if days_per_season == 0 || days_per_season > u8::MAX as u32 {
            return Err(CalendarError::InvalidDaysPerSeason);
        }
        if anchor_weekday >= 7 {
            return Err(CalendarError::InvalidWeekday);
        }
        let dps_u8 = days_per_season as u8;
        let year_days = (season_months.len() as i64) * (dps_u8 as i64);
        let mut cal = Self {
            season_months,
            days_per_season: dps_u8,
            year_days,
            anchor_day_index: 0,
            anchor_weekday,
        };
        let (anchor_day_index, _, _) =
            cal.to_play_parts(anchor_year, anchor_month, anchor_day, 0, 0, 0, 0)?;
        cal.anchor_day_index = anchor_day_index;
        Ok(cal)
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
    ) -> Result<(i64, u32, u32), CalendarError> {
        let dps = self.days_per_season as i64;
        let Some(season_idx) = self.season_months.iter().position(|&m| m >= month) else {
            let next_year = (year as i64)
                .checked_add(1)
                .ok_or(CalendarError::Overflow)?;
            let days = next_year
                .checked_mul(self.year_days)
                .ok_or(CalendarError::Overflow)?;
            return Ok((days, 0, 0));
        };
        let season_month = self.season_months[season_idx];
        let year_offset = (year as i64)
            .checked_mul(self.year_days)
            .ok_or(CalendarError::Overflow)?;
        let day_index = year_offset
            .checked_add((season_idx as i64) * dps)
            .ok_or(CalendarError::Overflow)?;
        if season_month != month {
            return Ok((day_index, 0, 0));
        }
        if day > self.days_per_season {
            let next_days = day_index.checked_add(dps).ok_or(CalendarError::Overflow)?;
            return Ok((next_days, 0, 0));
        }
        let days = day_index
            .checked_add((day as i64) - 1)
            .ok_or(CalendarError::Overflow)?;
        let seconds = (hour as i64) * 3_600 + (minute as i64) * 60 + (second as i64);
        normalize_parts(days, seconds, microsecond as i64)
    }

    pub fn from_play_parts(
        &self,
        days: i64,
        seconds: u32,
        microseconds: u32,
    ) -> Result<(i32, u8, u8, u8, u8, u8, u32), CalendarError> {
        let (norm_days, norm_sec, norm_us) =
            normalize_parts(days, seconds as i64, microseconds as i64)?;
        let dps = self.days_per_season as i64;
        let year_i64 = norm_days.div_euclid(self.year_days);
        let year = i32::try_from(year_i64).map_err(|_| CalendarError::Overflow)?;
        let rem_year = norm_days.rem_euclid(self.year_days);
        let season_idx = rem_year.div_euclid(dps) as usize;
        let day = (rem_year.rem_euclid(dps) + 1) as u8;
        let hour = (norm_sec / 3_600) as u8;
        let rem_sec = norm_sec % 3_600;
        let minute = (rem_sec / 60) as u8;
        let second = (rem_sec % 60) as u8;
        Ok((
            year,
            self.season_months[season_idx],
            day,
            hour,
            minute,
            second,
            norm_us,
        ))
    }

    pub fn minutes_to_date(
        &self,
        total_minutes: i64,
    ) -> Result<(i32, u8, u8, u8, u8), CalendarError> {
        let days = total_minutes.div_euclid(MINUTES_PER_DAY);
        let rem_min = total_minutes.rem_euclid(MINUTES_PER_DAY) as u32;
        let dps = self.days_per_season as i64;
        let year_i64 = days.div_euclid(self.year_days);
        let year = i32::try_from(year_i64).map_err(|_| CalendarError::Overflow)?;
        let rem_year = days.rem_euclid(self.year_days);
        let season_idx = rem_year.div_euclid(dps) as usize;
        let day = (rem_year.rem_euclid(dps) + 1) as u8;
        let hour = (rem_min / 60) as u8;
        let minute = (rem_min % 60) as u8;
        Ok((year, self.season_months[season_idx], day, hour, minute))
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
    ) -> Result<i64, CalendarError> {
        let (days, seconds, microseconds) =
            self.to_play_parts(year, month, day, hour, minute, second, microsecond)?;
        let total_us = ((days as i128) * (SECONDS_PER_DAY as i128) + (seconds as i128))
            * (MICROSECONDS_PER_SECOND as i128)
            + (microseconds as i128);
        i64::try_from(total_us / MICROSECONDS_PER_MINUTE).map_err(|_| CalendarError::Overflow)
    }

    pub fn weekday_from_parts(
        &self,
        year: i32,
        month: u8,
        day: u8,
    ) -> Result<u8, CalendarError> {
        let (days, _, _) = self.to_play_parts(year, month, day, 0, 0, 0, 0)?;
        let delta =
            (days as i128) - (self.anchor_day_index as i128) + (self.anchor_weekday as i128);
        Ok(delta.rem_euclid(7) as u8)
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
            CyclicCalendar::new(vec![3, 3], 30, 2019, 3, 1, 4),
            Err(CalendarError::InvalidSeasonMonths)
        );
        assert_eq!(
            CyclicCalendar::new(vec![0, 6], 30, 2019, 3, 1, 4),
            Err(CalendarError::InvalidSeasonMonths)
        );
        assert_eq!(
            CyclicCalendar::new(vec![3, 13], 30, 2019, 3, 1, 4),
            Err(CalendarError::InvalidSeasonMonths)
        );
        assert_eq!(
            CyclicCalendar::new(vec![3, 6], 0, 2019, 3, 1, 4),
            Err(CalendarError::InvalidDaysPerSeason)
        );
        assert_eq!(
            CyclicCalendar::new(vec![3, 6], 256, 2019, 3, 1, 4),
            Err(CalendarError::InvalidDaysPerSeason)
        );
        assert_eq!(
            CyclicCalendar::new(vec![3, 6], 30, 2019, 3, 1, 7),
            Err(CalendarError::InvalidWeekday)
        );
    }

    #[test]
    fn round_trips_standard_calendar_and_rollovers() {
        let cal = standard_calendar();
        let (days, secs, us) = cal.to_play_parts(2019, 3, 30, 23, 59, 59, 999_999).unwrap();
        assert_eq!(
            cal.from_play_parts(days, secs, us).unwrap(),
            (2019, 3, 30, 23, 59, 59, 999_999)
        );
        assert_eq!(
            cal.from_play_parts(days + 1, 0, 0).unwrap(),
            (2019, 6, 1, 0, 0, 0, 0)
        );
        assert_eq!(
            cal.to_play_parts(2019, 4, 15, 12, 30, 0, 0).unwrap(),
            cal.to_play_parts(2019, 6, 1, 0, 0, 0, 0).unwrap()
        );
        assert_eq!(
            cal.to_play_parts(2019, 3, 31, 8, 0, 0, 0).unwrap(),
            cal.to_play_parts(2019, 6, 1, 0, 0, 0, 0).unwrap()
        );
        assert_eq!(
            cal.to_play_parts(2019, 12, 31, 10, 0, 0, 0).unwrap(),
            cal.to_play_parts(2020, 3, 1, 0, 0, 0, 0).unwrap()
        );
    }

    #[test]
    fn checks_weekday_continuity_and_custom_calendar() {
        let cal = standard_calendar();
        assert_eq!(cal.weekday_from_parts(2019, 3, 1).unwrap(), 4);
        let w_end = cal.weekday_from_parts(2019, 3, 30).unwrap();
        let w_next = cal.weekday_from_parts(2019, 6, 1).unwrap();
        assert_eq!((w_end + 1) % 7, w_next);

        let custom = CyclicCalendar::new(vec![2, 8], 15, 100, 2, 1, 0).unwrap();
        let (d, _, _) = custom.to_play_parts(100, 2, 15, 0, 0, 0, 0).unwrap();
        assert_eq!(custom.from_play_parts(d + 1, 0, 0).unwrap(), (100, 8, 1, 0, 0, 0, 0));
        assert_eq!(custom.weekday_from_parts(100, 8, 1).unwrap(), 1);
    }

    #[test]
    fn checks_minutes_truncation_and_overflow_rejection() {
        let cal = standard_calendar();
        let m_base = cal.to_minutes(2019, 3, 1, 0, 0, 0, 0).unwrap();
        assert_eq!(
            cal.to_minutes(2019, 3, 1, 0, 0, 59, 999_999).unwrap(),
            m_base
        );
        assert_eq!(cal.minutes_to_date(m_base).unwrap(), (2019, 3, 1, 0, 0));
        assert_eq!(
            cal.from_play_parts(i64::MAX, 86_400, 0),
            Err(CalendarError::Overflow)
        );
        assert_eq!(
            cal.from_play_parts(i64::MAX / 2, 0, 0),
            Err(CalendarError::Overflow)
        );
        assert_eq!(
            cal.minutes_to_date(i64::MAX),
            Err(CalendarError::Overflow)
        );
    }
}

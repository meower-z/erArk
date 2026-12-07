use erark_calendar::CyclicCalendar;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

#[pyclass(frozen, name = "RustCyclicCalendar")]
pub(crate) struct PyRustCyclicCalendar {
    inner: CyclicCalendar,
}

#[pymethods]
impl PyRustCyclicCalendar {
    #[new]
    fn new(
        season_months: Vec<u8>,
        days_per_season: u32,
        anchor_year: i32,
        anchor_month: u8,
        anchor_day: u8,
        anchor_weekday: u8,
    ) -> PyResult<Self> {
        let inner = CyclicCalendar::new(
            season_months,
            days_per_season,
            anchor_year,
            anchor_month,
            anchor_day,
            anchor_weekday,
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Self { inner })
    }

    fn season_month(&self, month: u8) -> u8 {
        self.inner.season_month(month)
    }

    #[allow(clippy::too_many_arguments)]
    fn to_play_parts(
        &self,
        year: i32,
        month: u8,
        day: u8,
        hour: u8,
        minute: u8,
        second: u8,
        microsecond: u32,
    ) -> (i64, u32, u32) {
        self.inner
            .to_play_parts(year, month, day, hour, minute, second, microsecond)
    }

    fn from_play_parts(
        &self,
        days: i64,
        seconds: u32,
        microseconds: u32,
    ) -> (i32, u8, u8, u8, u8, u8, u32) {
        self.inner.from_play_parts(days, seconds, microseconds)
    }

    fn minutes_to_date(&self, total_minutes: i64) -> (i32, u8, u8, u8, u8) {
        self.inner.minutes_to_date(total_minutes)
    }

    #[allow(clippy::too_many_arguments)]
    fn to_minutes(
        &self,
        year: i32,
        month: u8,
        day: u8,
        hour: u8,
        minute: u8,
        second: u8,
        microsecond: u32,
    ) -> i64 {
        self.inner
            .to_minutes(year, month, day, hour, minute, second, microsecond)
    }

    fn weekday_from_parts(&self, year: i32, month: u8, day: u8) -> u8 {
        self.inner.weekday_from_parts(year, month, day)
    }

    #[staticmethod]
    fn day_index(total_minutes: i64) -> i64 {
        CyclicCalendar::day_index(total_minutes)
    }

    #[staticmethod]
    fn next_midnight(total_minutes: i64) -> i64 {
        CyclicCalendar::next_midnight(total_minutes)
    }
}

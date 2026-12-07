use erark_calendar::{CalendarError, CyclicCalendar};
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;

fn calendar_err_to_py(err: CalendarError) -> PyErr {
    match err {
        CalendarError::Overflow => PyOverflowError::new_err(err.to_string()),
        _ => PyValueError::new_err(err.to_string()),
    }
}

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
        .map_err(calendar_err_to_py)?;
        Ok(Self { inner })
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
    ) -> PyResult<(i64, u32, u32)> {
        self.inner
            .to_play_parts(year, month, day, hour, minute, second, microsecond)
            .map_err(calendar_err_to_py)
    }

    fn from_play_parts(
        &self,
        days: i64,
        seconds: u32,
        microseconds: u32,
    ) -> PyResult<(i32, u8, u8, u8, u8, u8, u32)> {
        self.inner
            .from_play_parts(days, seconds, microseconds)
            .map_err(calendar_err_to_py)
    }

    fn minutes_to_date(&self, total_minutes: i64) -> PyResult<(i32, u8, u8, u8, u8)> {
        self.inner
            .minutes_to_date(total_minutes)
            .map_err(calendar_err_to_py)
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
    ) -> PyResult<i64> {
        self.inner
            .to_minutes(year, month, day, hour, minute, second, microsecond)
            .map_err(calendar_err_to_py)
    }

    fn weekday_from_parts(&self, year: i32, month: u8, day: u8) -> PyResult<u8> {
        self.inner
            .weekday_from_parts(year, month, day)
            .map_err(calendar_err_to_py)
    }
}

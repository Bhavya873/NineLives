//! `take_rows`: the row copy that builds each minibatch of the PPO update from the
//! rollout buffer (`ninelives.rollout_buffer`).

use numpy::ndarray::Array2;
use numpy::{IntoPyArray, PyArray2, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// A new float32 array holding the rows of `table` named by `rows`, in that order; a row
/// may be named more than once. `table` must be C-contiguous, and row numbers count from 0
/// (negative ones are refused, not counted from the end).
#[pyfunction]
pub fn take_rows<'py>(
    py: Python<'py>,
    table: PyReadonlyArray2<'py, f32>,
    rows: PyReadonlyArray1<'py, i64>,
) -> PyResult<Bound<'py, PyArray2<f32>>> {
    if !table.is_c_contiguous() {
        return Err(PyValueError::new_err(
            "take_rows: the table must be C-contiguous (see numpy.ascontiguousarray)",
        ));
    }
    let (row_count, width) = table.as_array().dim();
    let values = table.as_slice()?;
    let rows = rows.as_array();
    let mut taken = Vec::with_capacity(rows.len() * width);
    for &row in rows {
        let start = usize::try_from(row)
            .ok()
            .filter(|&index| index < row_count)
            .ok_or_else(|| {
                PyValueError::new_err(format!(
                    "take_rows: row {row} is outside a table of {row_count} rows"
                ))
            })?
            * width;
        taken.extend_from_slice(&values[start..start + width]);
    }
    let taken = Array2::from_shape_vec((rows.len(), width), taken)
        .map_err(|error| PyValueError::new_err(format!("take_rows: {error}")))?;
    Ok(taken.into_pyarray(py))
}

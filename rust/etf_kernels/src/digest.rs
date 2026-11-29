//! CSV body rows of `provenance.sha256_dataframe`: the bytes pandas writes for `astype(str)` columns
//! joined by "," with `sep` after each row, for cells that need no CSV quoting (the caller checks that).
//! Column kinds: ("f", float64[]) as Python `repr(float)`; ("i", int64[]) as `str(int)`;
//! ("c", int64 codes[], list[str]) = Python-made text of each distinct value, picked per row by its code.
use numpy::PyReadonlyArray1;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyList, PyTuple};
use rayon::prelude::*;
use std::fmt::Write as _;

enum Col<'a> {
    F(&'a [f64]),
    I(&'a [i64]),
    C(&'a [i64], &'a [Vec<u8>]),
}

impl Col<'_> {
    fn len(&self) -> usize {
        match self {
            Col::F(v) => v.len(),
            Col::I(v) => v.len(),
            Col::C(c, _) => c.len(),
        }
    }
}

/// Python `repr(float)`: the shortest round-trip digits (ties to even), fixed notation for
/// exponents -4..16, else `d.ddde+XX`.
fn py_float(x: f64, out: &mut Vec<u8>, tmp: &mut String) {
    if x.is_nan() {
        out.extend_from_slice(b"nan");
        return;
    }
    if x.is_infinite() {
        out.extend_from_slice(if x > 0.0 { b"inf" } else { b"-inf" });
        return;
    }
    tmp.clear();
    write!(tmp, "{:e}", x).unwrap(); // shortest round-trip digits; on a tie Rust rounds up, Python to even
    let n = tmp.split_once('e').unwrap().0.bytes().filter(|b| b.is_ascii_digit()).count();
    let mut exact = String::new(); // the same count, exactly rounded with ties to even
    write!(exact, "{:.*e}", n - 1, x).unwrap();
    if exact.parse::<f64>() == Ok(x) {
        *tmp = exact; // else (next to a power of two) only the shortest form round-trips
    }
    let (mant, exp) = tmp.split_once('e').unwrap();
    let exp: i32 = exp.parse().unwrap();
    let (neg, mant) = match mant.strip_prefix('-') {
        Some(m) => (true, m),
        None => (false, mant),
    };
    let digits: Vec<u8> = mant.bytes().filter(|b| *b != b'.').collect();
    if neg {
        out.push(b'-');
    }
    if (-4..16).contains(&exp) {
        if exp < 0 {
            out.extend_from_slice(b"0.");
            out.resize(out.len() + (-exp - 1) as usize, b'0');
            out.extend_from_slice(&digits);
        } else {
            let int_len = exp as usize + 1;
            if digits.len() <= int_len {
                out.extend_from_slice(&digits);
                out.resize(out.len() + int_len - digits.len(), b'0');
                out.extend_from_slice(b".0");
            } else {
                out.extend_from_slice(&digits[..int_len]);
                out.push(b'.');
                out.extend_from_slice(&digits[int_len..]);
            }
        }
    } else {
        out.push(digits[0]);
        if digits.len() > 1 {
            out.push(b'.');
            out.extend_from_slice(&digits[1..]);
        }
        let e = format!("e{}{:02}", if exp < 0 { '-' } else { '+' }, exp.unsigned_abs());
        out.extend_from_slice(e.as_bytes());
    }
}

fn rows(cols: &[Col], lo: usize, hi: usize, sep: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity((hi - lo) * 16 * cols.len());
    let mut tmp = String::new();
    for r in lo..hi {
        for (k, c) in cols.iter().enumerate() {
            if k > 0 {
                out.push(b',');
            }
            match c {
                Col::F(v) => py_float(v[r], &mut out, &mut tmp),
                Col::I(v) => {
                    tmp.clear();
                    write!(tmp, "{}", v[r]).unwrap();
                    out.extend_from_slice(tmp.as_bytes());
                }
                Col::C(codes, u) => out.extend_from_slice(&u[codes[r] as usize]),
            }
        }
        out.extend_from_slice(sep);
    }
    out
}

#[pyfunction]
pub fn csv_rows<'py>(py: Python<'py>, cols: Bound<'py, PyList>, sep: &str) -> PyResult<Bound<'py, PyBytes>> {
    let (mut f_arr, mut i_arr, mut c_arr, mut kinds) = (Vec::new(), Vec::new(), Vec::new(), Vec::new());
    for item in cols.iter() {
        let t = item.cast::<PyTuple>()?.clone();
        let kind: String = t.get_item(0)?.extract()?;
        match kind.as_str() {
            "f" => {
                f_arr.push(t.get_item(1)?.extract::<PyReadonlyArray1<f64>>()?);
                kinds.push((0u8, f_arr.len() - 1));
            }
            "i" => {
                i_arr.push(t.get_item(1)?.extract::<PyReadonlyArray1<i64>>()?);
                kinds.push((1, i_arr.len() - 1));
            }
            "c" => {
                let codes = t.get_item(1)?.extract::<PyReadonlyArray1<i64>>()?;
                let u: Vec<String> = t.get_item(2)?.extract()?;
                if codes.as_slice()?.iter().any(|&c| c < 0 || c as usize >= u.len()) {
                    return Err(PyValueError::new_err("codes must index the text list"));
                }
                c_arr.push((codes, u.into_iter().map(String::into_bytes).collect::<Vec<_>>()));
                kinds.push((2, c_arr.len() - 1));
            }
            _ => return Err(PyValueError::new_err("column kind must be 'f', 'i' or 'c'")),
        }
    }
    let mut view = Vec::with_capacity(kinds.len());
    for (k, j) in &kinds {
        view.push(match k {
            0 => Col::F(f_arr[*j].as_slice()?),
            1 => Col::I(i_arr[*j].as_slice()?),
            _ => Col::C(c_arr[*j].0.as_slice()?, &c_arr[*j].1),
        });
    }
    let n = view.first().map_or(0, Col::len);
    if view.iter().any(|c| c.len() != n) {
        return Err(PyValueError::new_err("columns must have the same length"));
    }
    let sep = sep.as_bytes();
    let body: Vec<u8> = py.detach(|| {
        let step = 65_536;
        let parts: Vec<Vec<u8>> = (0..n.div_ceil(step))
            .into_par_iter()
            .map(|p| rows(&view, p * step, ((p + 1) * step).min(n), sep))
            .collect();
        parts.concat()
    });
    Ok(PyBytes::new(py, &body))
}

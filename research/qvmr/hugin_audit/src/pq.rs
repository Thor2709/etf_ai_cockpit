//! Parquet row access (parquet crate record API, no arrow) and value helpers.

use parquet::file::reader::{ChunkReader, FileReader, SerializedFileReader};
use parquet::record::Field;
use parquet::schema::types::Type;

pub fn open_bytes(data: Vec<u8>) -> SerializedFileReader<bytes::Bytes> {
    SerializedFileReader::new(bytes::Bytes::from(data)).expect("not a parquet file")
}

/// Call `f` once per row with the named columns in order; a column the file does not have is `None`.
pub fn rows<R: ChunkReader + 'static>(reader: &SerializedFileReader<R>, cols: &[&str], mut f: impl FnMut(&[Option<&Field>])) {
    let root = reader.metadata().file_metadata().schema();
    let present: Vec<_> = cols.iter().filter_map(|c| root.get_fields().iter().find(|t| t.name() == *c).cloned()).collect();
    if present.is_empty() {
        return;
    }
    let proj = Type::group_type_builder(root.name()).with_fields(present).build().unwrap();
    // The row reader returns columns in file order, not projection order: map them by name.
    let mut slot: Option<Vec<Option<usize>>> = None;
    for row in reader.get_row_iter(Some(proj)).expect("row iterator") {
        let row = row.expect("row");
        let slot = slot.get_or_insert_with(|| {
            let names: Vec<&String> = row.get_column_iter().map(|(n, _)| n).collect();
            cols.iter().map(|c| names.iter().position(|n| n.as_str() == *c)).collect()
        });
        let values: Vec<&Field> = row.get_column_iter().map(|(_, v)| v).collect();
        let out: Vec<Option<&Field>> = slot.iter().map(|s| s.map(|i| values[i]).filter(|v| !matches!(v, Field::Null))).collect();
        f(&out);
    }
}

pub fn s(f: Option<&Field>) -> Option<&str> {
    match f {
        Some(Field::Str(v)) => Some(v.as_str()),
        _ => None,
    }
}

pub fn i(f: Option<&Field>) -> Option<i64> {
    match f {
        Some(Field::Long(v)) => Some(*v),
        Some(Field::Int(v)) => Some(*v as i64),
        Some(Field::Short(v)) => Some(*v as i64),
        Some(Field::ULong(v)) => Some(*v as i64),
        Some(Field::UInt(v)) => Some(*v as i64),
        _ => None,
    }
}

pub fn x(f: Option<&Field>) -> Option<f64> {
    match f {
        Some(Field::Double(v)) => Some(*v),
        Some(Field::Float(v)) => Some(*v as f64),
        Some(Field::Str(v)) => v.trim().parse().ok(),
        Some(Field::Decimal(d)) => Some(decimal(d.data(), d.scale())),
        other => i(other).map(|v| v as f64),
    }
}

/// The index `output_files` column: list of (archive_member, row_count).
pub fn files(f: Option<&Field>) -> Vec<(String, i64)> {
    let Some(Field::ListInternal(list)) = f else { return Vec::new() };
    list.elements()
        .iter()
        .filter_map(|e| {
            let Field::Group(row) = e else { return None };
            let (mut member, mut rows) = (None, None);
            for (k, v) in row.get_column_iter() {
                match (k.as_str(), v) {
                    ("archive_member", Field::Str(s)) => member = Some(s.clone()),
                    ("row_count", other) => rows = i(Some(other)),
                    _ => {}
                }
            }
            Some((member?, rows?))
        })
        .collect()
}

/// Big-endian two's-complement unscaled value (≤ 16 bytes) divided by 10^scale.
pub fn decimal(bytes: &[u8], scale: i32) -> f64 {
    assert!(bytes.len() <= 16, "decimal wider than 128 bits");
    let fill = if bytes.first().is_some_and(|b| b & 0x80 != 0) { 0xFF } else { 0 };
    let mut buf = [fill; 16];
    buf[16 - bytes.len()..].copy_from_slice(bytes);
    i128::from_be_bytes(buf) as f64 / 10f64.powi(scale)
}

/// Days since 1970-01-01 from a date, a timestamp or an ISO date string (first 10 characters).
pub fn day(f: Option<&Field>) -> Option<i32> {
    match f {
        Some(Field::Date(d)) => Some(*d),
        Some(Field::TimestampMillis(v)) => Some(v.div_euclid(86_400_000) as i32),
        Some(Field::TimestampMicros(v)) => Some(v.div_euclid(86_400_000_000) as i32),
        Some(Field::Str(v)) => parse_day(v),
        _ => None,
    }
}

pub fn parse_day(v: &str) -> Option<i32> {
    let b = v.as_bytes();
    if b.len() < 10 || b[4] != b'-' || b[7] != b'-' {
        return None;
    }
    let (y, m, d) = (v[0..4].parse().ok()?, v[5..7].parse().ok()?, v[8..10].parse().ok()?);
    Some(days_from_civil(y, m, d))
}

/// Howard Hinnant's civil-date algorithms.
pub fn days_from_civil(y: i32, m: u32, d: u32) -> i32 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = y.div_euclid(400);
    let yoe = y - era * 400;
    let mp = (m + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy as i32;
    era * 146_097 + doe - 719_468
}

pub fn civil(z: i32) -> (i32, u32, u32) {
    let z = z + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (yoe + era * 400 + (m <= 2) as i32, m, d)
}

pub fn year(z: i32) -> i32 {
    civil(z).0
}

pub fn iso(z: i32) -> String {
    let (y, m, d) = civil(z);
    format!("{y:04}-{m:02}-{d:02}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn civil_round_trip() {
        assert_eq!(days_from_civil(1970, 1, 1), 0);
        assert_eq!(days_from_civil(2000, 3, 1), 11_017);
        for z in [-40_000, -1, 0, 59, 10_957, 20_000, 23_000] {
            let (y, m, d) = civil(z);
            assert_eq!(days_from_civil(y, m, d), z);
        }
        assert_eq!(parse_day("2026-12-16"), Some(days_from_civil(2026, 12, 16)));
        assert_eq!(iso(days_from_civil(1999, 12, 31)), "1999-12-31");
    }

    #[test]
    fn decimal_signs() {
        // 38.3712 at scale 12 = 38_371_200_000_000; -0.125 at scale 12 = -125_000_000_000.
        let pos = 38_371_200_000_000i128.to_be_bytes();
        let neg = (-125_000_000_000i128).to_be_bytes();
        assert!((decimal(&pos, 12) - 38.3712).abs() < 1e-12);
        assert!((decimal(&neg[8..], 12) + 0.125).abs() < 1e-12);
    }
}

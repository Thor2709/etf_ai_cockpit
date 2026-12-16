//! S3 listings and delistings, S4 identity conflicts, both from the security master (`master.tsv`).

use crate::master::{self, ENDED_BEFORE};
use crate::{out_dir, pq};
use std::collections::{BTreeMap, HashMap};
use std::fs::File;
use std::io::{BufWriter, Write};

type Row = HashMap<String, String>;

fn get<'a>(r: &'a Row, k: &str) -> &'a str {
    r.get(k).map_or("", String::as_str)
}

pub fn class(r: &Row) -> &'static str {
    let t = if get(r, "Type").is_empty() { get(r, "list_type") } else { get(r, "Type") };
    match t.to_ascii_lowercase().as_str() {
        "common stock" => "stock",
        "etf" => "etf",
        "fund" | "mutual fund" => "fund",
        "preferred stock" => "preferred",
        "" => "unknown",
        _ => "other",
    }
}

/// Exchange label; the EODHD "US" code mixes listed and OTC venues, so it is split by the venue field.
pub fn venue(r: &Row) -> String {
    let exch = get(r, "exchange");
    if exch != "US" {
        return exch.to_string();
    }
    let v = if get(r, "Exchange").is_empty() { get(r, "list_exchange") } else { get(r, "Exchange") }.to_ascii_uppercase();
    let major = ["NYSE", "NASDAQ", "NYSE MKT", "AMEX", "NYSE ARCA", "BATS", "NMS", "NYSE AMERICAN", "CBOE BZX"];
    if major.contains(&v.as_str()) {
        "US-major".into()
    } else if v.is_empty() {
        "US-unknown".into()
    } else {
        "US-otc".into()
    }
}

fn flagged(r: &Row) -> bool {
    get(r, "IsDelisted").eq_ignore_ascii_case("true") || get(r, "list_delisted") == "1"
}

/// Name says the "stock" is a warrant, unit, right, preferred, note or depositary share (EODHD types many as Common Stock).
pub fn derivative_name(r: &Row) -> bool {
    let name = if get(r, "Name").is_empty() { get(r, "list_name") } else { get(r, "Name") }.to_ascii_lowercase();
    [" warrant", " wt", " unit", " right", "preferred", " pref", " notes", " note ", "depositary", "%", " debenture"].iter().any(|k| name.contains(k))
}

fn priced(r: &Row) -> bool {
    get(r, "rows").parse::<i64>().unwrap_or(0) > 0 && !get(r, "first").is_empty()
}

pub fn run() {
    let rows = master::load();
    let mut by_year: BTreeMap<(String, &str, i32), [u64; 4]> = BTreeMap::new();
    let mut summary: BTreeMap<(String, &str), [u64; 8]> = BTreeMap::new();
    for r in &rows {
        let (v, c) = (venue(r), class(r));
        let (first, last) = (get(r, "first"), get(r, "last"));
        let s = summary.entry((v.clone(), c)).or_default();
        let is_priced = priced(r);
        let ended = is_priced && last < ENDED_BEFORE;
        s[0] += 1;
        s[1] += is_priced as u64;
        s[2] += (get(r, "list_active") == "1") as u64;
        s[3] += (get(r, "list_delisted") == "1") as u64;
        s[4] += (get(r, "list_delisted") == "1" && !is_priced) as u64;
        s[5] += (ended && !flagged(r)) as u64;
        s[6] += (flagged(r) && is_priced && last >= ENDED_BEFORE) as u64;
        s[7] += (is_priced && derivative_name(r)) as u64;
        let delisted_year = get(r, "DelistedDate").get(..4).and_then(|y| y.parse::<i32>().ok());
        if let Some(y) = delisted_year {
            by_year.entry((v.clone(), c, y)).or_default()[3] += 1;
        }
        if !is_priced {
            continue;
        }
        let (y0, y1): (i32, i32) = (first[..4].parse().unwrap(), last[..4].parse().unwrap());
        for y in y0..=y1 {
            by_year.entry((v.clone(), c, y)).or_default()[0] += 1;
        }
        if ended {
            let e = by_year.entry((v.clone(), c, y1)).or_default();
            e[1] += 1;
            e[2] += flagged(r) as u64;
        }
    }
    let mut out = BufWriter::new(File::create(out_dir().join("listings_by_year.csv")).unwrap());
    writeln!(out, "venue,class,year,priced,series_ended,ended_flagged_delisted,delisted_date_in_year").unwrap();
    for ((v, c, y), n) in &by_year {
        writeln!(out, "{v},{c},{y},{},{},{},{}", n[0], n[1], n[2], n[3]).unwrap();
    }
    let mut out = BufWriter::new(File::create(out_dir().join("listings_summary.csv")).unwrap());
    writeln!(out, "venue,class,symbols,priced,in_active_list,in_delisted_list,delisted_list_no_prices,ended_not_flagged,flagged_still_priced,priced_derivative_name").unwrap();
    for ((v, c), n) in &summary {
        writeln!(out, "{v},{c},{}", n.iter().map(u64::to_string).collect::<Vec<_>>().join(",")).unwrap();
    }
    identity(&rows);
}

/// S4: one security under several symbols, or one symbol with conflicting identifiers. Nothing is merged.
fn identity(rows: &[Row]) {
    let mut out = BufWriter::new(File::create(out_dir().join("identity_conflicts.csv")).unwrap());
    writeln!(out, "kind,key,symbols,spans,relation").unwrap();
    let mut counts: BTreeMap<String, u64> = BTreeMap::new();
    for r in rows.iter().filter(|r| priced(r)) {
        let (a, b) = (get(r, "ISIN"), get(r, "list_isin"));
        if !a.is_empty() && !b.is_empty() && a != b {
            writeln!(out, "isin_mismatch,{a}|{b},{},{}..{},", get(r, "symbol"), get(r, "first"), get(r, "last")).unwrap();
            *counts.entry(format!("isin_mismatch,{}", venue(r))).or_default() += 1;
        }
    }
    for (kind, field) in [("shared_isin", "ISIN"), ("shared_cik", "CIK")] {
        let mut groups: BTreeMap<(String, String), Vec<&Row>> = BTreeMap::new();
        for r in rows.iter().filter(|r| priced(r) && class(r) == "stock") {
            let key = if field == "ISIN" && get(r, "ISIN").is_empty() { get(r, "list_isin") } else { get(r, field) };
            let key = key.trim_start_matches('0');
            if !key.is_empty() {
                groups.entry((venue(r), key.to_string())).or_default().push(r);
            }
        }
        for ((v, key), members) in groups.iter().filter(|(_, m)| m.len() > 1) {
            let mut spans: Vec<(&str, &str)> = members.iter().map(|r| (get(r, "first"), get(r, "last"))).collect();
            spans.sort();
            // overlap: two series of one identifier trade at the same time (share classes or a duplicated history);
            // sequence: one ends before the next starts (a ticker change split into two series).
            let overlap = spans.windows(2).any(|w| w[1].0 <= w[0].1);
            // same start (within 5 days): one history stored twice (rename kept under both symbols)
            let day = |s: &str| pq::parse_day(s).unwrap_or(0);
            let same_start = spans.windows(2).any(|w| (day(w[1].0) - day(w[0].0)).abs() <= 5);
            let relation = match (overlap, same_start) { (true, true) => "overlap_same_start", (true, false) => "overlap", _ => "sequence" };
            let syms: Vec<&str> = members.iter().map(|r| get(r, "symbol")).collect();
            let sp: Vec<String> = members.iter().map(|r| format!("{}..{}", get(r, "first"), get(r, "last"))).collect();
            writeln!(out, "{kind},{key},{},{},{relation}", syms.join("|"), sp.join("|")).unwrap();
            *counts.entry(format!("{kind}_{relation},{v}")).or_default() += 1;
        }
    }
    let mut out = BufWriter::new(File::create(out_dir().join("identity_summary.csv")).unwrap());
    writeln!(out, "kind,venue,groups").unwrap();
    for (k, n) in counts {
        writeln!(out, "{k},{n}").unwrap();
    }
}

//! S5 S&P 500 membership coverage, S6 price quality and corporate actions, S7 point-in-time fundamentals.
//! One read pass over the S&P-linked symbols plus fixed random samples (seed 20261216) of US and European stocks.
//! Rules fixed in PLAN.md §6-§7 before measurement. Nothing is imputed; a missing value is counted as missing.

use crate::{archive, listings, master, out_dir, pq, Rng, SEED};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs::File;
use std::io::{BufRead, BufReader, BufWriter, Write};

const FJA: &str = r"C:\dev\queues\DATA\work2\data\raw\univ1_sp500\sources\fja_history.csv";
const WIKI: &str = r"C:\dev\queues\DATA\work2\data\raw\univ1_sp500\sources\wikipedia_changes.html";
const SLACK: i32 = 5; // days: span rule of strat-ae survivorship.py
const NEAR: i32 = 10; // days: a series end this close to a removal makes the removal a terminal exit
const BREAK_GAP: i32 = 60; // S4 rule: a gap of >= 60 calendar days ...
const SAMPLE: usize = 300;
const STALE: i32 = 200; // days: a quarterly statement older than this at the decision date is not current
const LAG: i32 = 90; // days: conservative availability lag when the filing date is missing (labelled scenario)
pub const EUROPE: [&str; 18] =
    ["LSE", "XETRA", "F", "PA", "AS", "BR", "LS", "MI", "MC", "SW", "VI", "ST", "OL", "CO", "HE", "IR", "WAR", "AT"];

struct Interval {
    ticker: String,
    from: i32,
    to: Option<i32>,
}

#[derive(Default)]
struct Period {
    filing: Option<i32>,
    revenue: bool,
    net_income: bool,
    assets: bool,
    equity: bool,
    shares: Option<f64>,
}

#[derive(Default)]
struct Data {
    prices: HashMap<String, Vec<(i32, f64, f64)>>, // day, close, adjusted close
    dup_conflicts: HashMap<String, u64>,
    divs: HashMap<String, Vec<(i32, f64)>>,   // ex-day, unadjusted amount
    splits: HashMap<String, Vec<(i32, f64)>>, // ex-day, new/old
    periods: HashMap<String, BTreeMap<i32, Period>>, // quarterly, by period end
}

fn fja() -> (Vec<Interval>, i32) {
    let text = std::fs::read_to_string(FJA).expect("fja_history.csv");
    let mut snaps: Vec<(i32, HashSet<String>)> = text
        .lines()
        .skip(1)
        .filter_map(|l| {
            let (d, rest) = l.split_once(',')?;
            let set = rest.trim().trim_matches('"').split(',').map(|t| t.trim().to_string()).filter(|t| !t.is_empty()).collect();
            Some((pq::parse_day(d)?, set))
        })
        .collect();
    snaps.sort_by_key(|s| s.0);
    let (mut open, mut out, mut prev) = (HashMap::new(), Vec::new(), HashSet::new());
    for (day, set) in &snaps {
        for t in set.difference(&prev) {
            open.insert(t.clone(), *day);
        }
        for t in prev.difference(set) {
            out.push(Interval { ticker: t.clone(), from: open.remove(t).unwrap(), to: Some(*day) });
        }
        prev = set.clone();
    }
    out.extend(open.into_iter().map(|(ticker, from)| Interval { ticker, from, to: None }));
    (out, snaps.last().unwrap().0)
}

fn strip_tags(s: &str) -> String {
    let (mut out, mut inside) = (String::new(), false);
    for ch in s.chars() {
        match ch {
            '<' => inside = true,
            '>' => inside = false,
            _ if !inside => out.push(ch),
            _ => {}
        }
    }
    out.replace("&amp;", "&").replace("&#160;", " ").replace("&nbsp;", " ").trim().to_string()
}

fn month_day(s: &str) -> Option<i32> {
    // "September 22, 2025"
    const M: [&str; 12] = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"];
    let parts: Vec<&str> = s.split(|c: char| c == ' ' || c == ',').filter(|p| !p.is_empty()).collect();
    if parts.len() != 3 {
        return None;
    }
    let m = M.iter().position(|n| *n == parts[0].to_ascii_lowercase())? as u32 + 1;
    Some(pq::days_from_civil(parts[2].parse().ok()?, m, parts[1].parse().ok()?))
}

/// Removals in the Wikipedia change table: (removed ticker, effective day, reason).
fn wiki() -> Vec<(String, i32, String)> {
    let html = std::fs::read_to_string(WIKI).expect("wikipedia_changes.html");
    let (mut out, mut date, mut reason) = (Vec::new(), None, String::new());
    for row in html.split("<tr").skip(1) {
        let cells: Vec<String> = row.split("<td").skip(1).map(|c| strip_tags(&format!("<td{c}"))).collect();
        if cells.is_empty() {
            continue;
        }
        let start = match month_day(&cells[0]) {
            Some(d) => {
                date = Some(d);
                1
            }
            None => 0,
        };
        let rest = &cells[start..];
        if rest.len() < 4 {
            continue;
        }
        if let Some(r) = rest.get(4).filter(|r| !r.starts_with('[') && !r.is_empty()) {
            reason = r.clone();
        }
        if let (Some(d), t) = (date, rest[2].trim()) {
            if !t.is_empty() {
                out.push((t.to_string(), d, reason.clone()));
            }
        }
    }
    out
}

fn reason_class(r: &str) -> &'static str {
    let r = r.to_ascii_lowercase();
    match () {
        _ if r.is_empty() => "none",
        _ if r.contains("bankrupt") || r.contains("chapter 11") => "bankruptcy",
        _ if r.contains("acqui") || r.contains("merg") || r.contains("bought") || r.contains("purchase") => "acquisition",
        _ if r.contains("spun") || r.contains("spin") => "spin-off",
        _ if r.contains("cap") || r.contains("400") || r.contains("600") || r.contains("index") || r.contains("rebalanc") => "index migration",
        _ => "other",
    }
}

pub fn eodhd_symbol(ticker: &str) -> String {
    format!("{}.US", ticker.replace('.', "-"))
}

fn symbol_and_kind(member: &str) -> Option<(String, &'static str)> {
    let kind = if member.contains("/normalised/daily/v2/") {
        "daily"
    } else if member.contains("/normalised/dividends/v2/") {
        "dividends"
    } else if member.contains("/normalised/splits/v2/") {
        "splits"
    } else if member.contains("/normalised/fundamentals/v2/") && member.contains("/statements/") {
        "statements"
    } else {
        return None;
    };
    let comps: Vec<&str> = member.split('/').collect();
    let sym = comps.iter().find_map(|c| c.strip_prefix("symbol=")).or_else(|| comps.get(comps.iter().position(|c| *c == "v2")? + 1).copied())?;
    Some((sym.to_string(), kind))
}

fn read(symbols: &HashSet<String>) -> Data {
    let cache = out_dir().join("cache").join("zip_dir.tsv.zst");
    let reader = BufReader::new(zstd::stream::read::Decoder::new(File::open(&cache).unwrap()).unwrap());
    let wanted: HashSet<String> = reader
        .lines()
        .map(Result::unwrap)
        .filter_map(|l| l.split('\t').next().map(str::to_string))
        .filter(|m| m.ends_with(".parquet") && symbol_and_kind(m).is_some_and(|(s, _)| symbols.contains(&s)))
        .collect();
    eprintln!("reading {} members for {} symbols", wanted.len(), symbols.len());
    let found = archive::lookup(&cache, &wanted);
    let mut d = Data::default();
    archive::for_each_member(&found, |name, bytes| {
        let (sym, kind) = symbol_and_kind(name).unwrap();
        let reader = pq::open_bytes(bytes);
        match kind {
            "daily" => {
                let v = d.prices.entry(sym).or_default();
                pq::rows(&reader, &["date", "close", "adjusted_close"], |r| {
                    if let (Some(day), Some(c), Some(a)) = (pq::day(r[0]), pq::x(r[1]), pq::x(r[2])) {
                        v.push((day, c, a));
                    }
                });
            }
            "dividends" => {
                let v = d.divs.entry(sym).or_default();
                pq::rows(&reader, &["ex_date", "unadjusted_amount_supplied", "amount"], |r| {
                    if let (Some(day), Some(a)) = (pq::day(r[0]), pq::x(r[1]).or(pq::x(r[2]))) {
                        v.push((day, a));
                    }
                });
            }
            "splits" => {
                let v = d.splits.entry(sym).or_default();
                pq::rows(&reader, &["ex_date", "split_ratio"], |r| {
                    let ratio = pq::s(r[1]).and_then(|s| s.split_once('/')).and_then(|(a, b)| Some(a.parse::<f64>().ok()? / b.parse::<f64>().ok()?));
                    if let (Some(day), Some(q)) = (pq::day(r[0]), ratio.filter(|q| q.is_finite() && *q > 0.0)) {
                        v.push((day, q));
                    }
                });
            }
            _ => {
                let v = d.periods.entry(sym).or_default();
                pq::rows(&reader, &["statement", "frequency", "period_end", "field", "value_text", "filing_date_supplied"], |r| {
                    let (Some("quarterly"), Some(end)) = (pq::s(r[1]), pq::day(r[2])) else { return };
                    let p = v.entry(end).or_default();
                    if let Some(f) = pq::day(r[5]) {
                        p.filing = Some(p.filing.map_or(f, |g: i32| g.min(f)));
                    }
                    let value = pq::x(r[4]);
                    match (pq::s(r[0]), pq::s(r[3])) {
                        (Some("Income_Statement"), Some("totalRevenue")) => p.revenue |= value.is_some(),
                        (Some("Income_Statement"), Some("netIncome")) => p.net_income |= value.is_some(),
                        (Some("Balance_Sheet"), Some("totalAssets")) => p.assets |= value.is_some(),
                        (Some("Balance_Sheet"), Some("totalStockholderEquity")) => p.equity |= value.is_some(),
                        // provider zeros are missing values (S1 note)
                        (Some("Balance_Sheet"), Some("commonStockSharesOutstanding")) => p.shares = value.filter(|s| *s > 0.0),
                        _ => {}
                    }
                });
            }
        }
    });
    for (sym, v) in d.prices.iter_mut() {
        v.sort_by(|a, b| a.0.cmp(&b.0));
        let before = v.len();
        let mut conflicts = 0;
        v.dedup_by(|b, a| {
            let same = a.0 == b.0;
            conflicts += (same && (a.1 != b.1 || a.2 != b.2)) as u64;
            same
        });
        if before != v.len() {
            d.dup_conflicts.insert(sym.clone(), conflicts);
        }
    }
    for v in d.divs.values_mut().chain(d.splits.values_mut()) {
        v.sort_by(|a, b| a.0.cmp(&b.0));
    }
    d
}

fn sample_pools(rows: &[HashMap<String, String>], sp_symbols: &HashSet<String>) -> (Vec<String>, Vec<String>, HashSet<String>) {
    let pick = |filter: &dyn Fn(&HashMap<String, String>) -> bool| -> Vec<String> {
        let mut pool: Vec<String> = rows
            .iter()
            .filter(|r| listings::class(r) == "stock" && r["rows"].parse::<i64>().unwrap_or(0) >= 252 && !sp_symbols.contains(&r["symbol"]) && filter(r))
            .map(|r| r["symbol"].clone())
            .collect();
        pool.sort();
        let mut rng = Rng::new(SEED);
        (0..SAMPLE.min(pool.len())).map(|_| pool.swap_remove(rng.below(pool.len()))).collect()
    };
    let us_sample = pick(&|r| listings::venue(r) == "US-major");
    let eu_sample = pick(&|r| EUROPE.contains(&r["exchange"].as_str()));
    let present: HashSet<&str> = rows.iter().map(|r| r["symbol"].as_str()).collect();
    let mut wanted: HashSet<String> = sp_symbols.iter().filter(|s| present.contains(s.as_str())).cloned().collect();
    wanted.extend(us_sample.iter().cloned());
    wanted.extend(eu_sample.iter().cloned());
    wanted.insert("SPY.US".into());
    (us_sample, eu_sample, wanted)
}

/// Exact symbol set read by `members` (fja S&P 500 present in master + US/EU samples + SPY.US).
pub fn audit_symbols() -> HashSet<String> {
    let rows = master::load();
    let (intervals, _) = fja();
    let sp_symbols: HashSet<String> = intervals.iter().map(|i| eodhd_symbol(&i.ticker)).collect();
    sample_pools(&rows, &sp_symbols).2
}

pub fn run() {
    let rows = master::load();
    let by_symbol: HashMap<&str, &HashMap<String, String>> = rows.iter().map(|r| (r["symbol"].as_str(), r)).collect();
    let (intervals, last_snapshot) = fja();
    let removals = wiki();
    eprintln!("fja: {} intervals, last snapshot {}; wikipedia: {} removals", intervals.len(), pq::iso(last_snapshot), removals.len());

    // samples of priced stocks for broad price quality (fixed seed, sorted lists)
    let sp_symbols: HashSet<String> = intervals.iter().map(|i| eodhd_symbol(&i.ticker)).collect();
    let (us_sample, eu_sample, wanted) = sample_pools(&rows, &sp_symbols);
    let data = read(&wanted);

    let spy: Vec<i32> = data.prices.get("SPY.US").expect("SPY.US prices").iter().map(|p| p.0).collect();
    let sessions: HashSet<i32> = spy.iter().copied().collect();
    // last SPY session of each month inside the fja window
    let mut eval: Vec<i32> = Vec::new();
    for w in spy.windows(2) {
        if pq::civil(w[0]).1 != pq::civil(w[1]).1 && w[0] >= intervals.iter().map(|i| i.from).min().unwrap() && w[0] <= last_snapshot {
            eval.push(w[0]);
        }
    }
    membership(&intervals, &eval, &by_symbol, &data, &removals, last_snapshot);
    quality(&[("sp500", sp_symbols.iter().cloned().collect()), ("us_sample", us_sample), ("eu_sample", eu_sample)], &data, &sessions);
    lags(&sp_symbols, &data);
}

fn membership(
    intervals: &[Interval], eval: &[i32], by_symbol: &HashMap<&str, &HashMap<String, String>>, data: &Data,
    removals: &[(String, i32, String)], last_snapshot: i32,
) {
    let span = |sym: &str| -> Option<(i32, i32)> {
        let r = by_symbol.get(sym)?;
        Some((pq::parse_day(&r["first"])?, pq::parse_day(&r["last"])?))
    };
    // interval match: the series spans the whole interval (identity safety against reused tickers)
    let matched: Vec<bool> = intervals
        .iter()
        .map(|i| {
            span(&eodhd_symbol(&i.ticker)).is_some_and(|(f, l)| {
                f <= i.from + SLACK && i.to.map_or(l >= last_snapshot - SLACK, |to| l >= to - 1 - SLACK)
            })
        })
        .collect();
    let mut un = BufWriter::new(File::create(out_dir().join("membership_unmatched.csv")).unwrap());
    writeln!(un, "ticker,valid_from,valid_to,eodhd_symbol,series_first,series_last,why").unwrap();
    for (i, _) in intervals.iter().zip(&matched).filter(|(_, m)| !**m) {
        let sym = eodhd_symbol(&i.ticker);
        let (f, l) = span(&sym).map_or((String::new(), String::new()), |(f, l)| (pq::iso(f), pq::iso(l)));
        let why = if f.is_empty() { "no_series" } else { "partial_span" };
        writeln!(un, "{},{},{},{sym},{f},{l},{why}", i.ticker, pq::iso(i.from), i.to.map_or(String::new(), pq::iso)).unwrap();
    }
    // per year: [dates, expected, matched, covered, priced, cap, closed_exp, closed_match, open_exp, open_match, m4_filing, m4_lag, m4_any_stmt]
    let mut agg: BTreeMap<i32, [u64; 13]> = BTreeMap::new();
    let price_on = |sym: &str, d: i32| -> Option<f64> {
        let v = data.prices.get(sym)?;
        v.binary_search_by_key(&d, |p| p.0).ok().map(|k| v[k].1)
    };
    for &d in eval {
        let a = agg.entry(pq::year(d)).or_default();
        a[0] += 1;
        for (i, &m) in intervals.iter().zip(&matched) {
            if !(i.from <= d && i.to.map_or(true, |t| d < t)) {
                continue;
            }
            let sym = eodhd_symbol(&i.ticker);
            a[1] += 1;
            a[2] += m as u64;
            let closed = i.to.is_some();
            a[if closed { 6 } else { 8 }] += 1;
            a[if closed { 7 } else { 9 }] += m as u64;
            if span(&sym).is_some_and(|(f, l)| f <= d && d <= l) {
                a[3] += 1;
                let close = price_on(&sym, d);
                a[4] += close.is_some() as u64;
                let periods = data.periods.get(&sym);
                let latest = |admissible: &dyn Fn(i32, &Period) -> bool| {
                    periods.and_then(|ps| ps.range(d - STALE..=d).rev().find(|(e, p)| admissible(**e, p)).map(|(_, p)| p))
                };
                let key = |p: &Period| p.revenue && p.net_income && p.assets && p.equity;
                let by_filing = latest(&|_, p| p.filing.is_some_and(|f| f <= d));
                a[5] += (close.is_some() && by_filing.and_then(|p| p.shares).is_some()) as u64;
                a[10] += by_filing.is_some_and(key) as u64;
                a[11] += latest(&|e, p| p.filing.map_or(e + LAG <= d, |f| f <= d)).is_some_and(key) as u64;
                a[12] += latest(&|e, _| e <= d).is_some() as u64;
            }
        }
    }
    let mut out = BufWriter::new(File::create(out_dir().join("membership_coverage_by_year.csv")).unwrap());
    writeln!(out, "year,eval_dates,expected_member_days,matched_full_span,covered_on_date,priced_on_date,cap_known,\
removed_expected,removed_matched,open_expected,open_matched,fund_by_filing_date,fund_by_filing_or_lag90,any_statement,\
M1,M1_lenient,M3,M7_pp,M4,M4_lag90").unwrap();
    let pct = |a: u64, b: u64| if b == 0 { String::new() } else { format!("{:.2}", 100.0 * a as f64 / b as f64) };
    for (y, a) in &agg {
        let m7 = if a[6] == 0 || a[8] == 0 { String::new() } else {
            format!("{:.2}", 100.0 * (a[7] as f64 / a[6] as f64 - a[9] as f64 / a[8] as f64))
        };
        writeln!(out, "{y},{},{},{},{},{},{}", a.iter().take(13).map(u64::to_string).collect::<Vec<_>>().join(","),
            pct(a[2], a[1]), pct(a[3], a[1]), pct(a[4], a[3]), m7, format!("{},{}", pct(a[10], a[1]), pct(a[11], a[1]))).unwrap();
    }
    // M5: exits = closed intervals; terminal when the matched series ends within NEAR days of the removal
    let mut out = BufWriter::new(File::create(out_dir().join("terminal_exits.csv")).unwrap());
    writeln!(out, "ticker,removed,eodhd_symbol,matched,series_last,terminal,reason_class,reason").unwrap();
    for (i, &m) in intervals.iter().zip(&matched) {
        let Some(to) = i.to else { continue };
        let sym = eodhd_symbol(&i.ticker);
        let last = span(&sym).map(|s| s.1);
        let terminal = last.is_some_and(|l| (l - to).abs() <= NEAR);
        let reason = removals.iter().find(|(t, d, _)| *t == i.ticker && (d - to).abs() <= 7).map_or("", |r| r.2.as_str());
        writeln!(out, "{},{},{sym},{m},{},{terminal},{},\"{}\"", i.ticker, pq::iso(to), last.map_or(String::new(), pq::iso),
            reason_class(reason), reason.replace('"', "'")).unwrap();
    }
}

fn quality(groups: &[(&str, Vec<String>)], data: &Data, sessions: &HashSet<i32>) {
    let mut out = BufWriter::new(File::create(out_dir().join("price_quality_by_year.csv")).unwrap());
    writeln!(out, "group,year,symbols,rows,expected_rows,expected_basis,nonpositive_close,abs_return_gt_50pct_no_split,breaks,\
dup_day_conflicts,dividends,dividends_with_rows,dividends_agree,unrecorded_adjustments,splits,splits_price_consistent").unwrap();
    let mut breaks = BufWriter::new(File::create(out_dir().join("price_breaks.csv")).unwrap());
    writeln!(breaks, "symbol,before,after,gap_days,log_jump").unwrap();
    for (group, symbols) in groups {
        let us = *group != "eu_sample";
        let mut agg: BTreeMap<i32, [u64; 14]> = BTreeMap::new();
        for sym in symbols {
            let Some(p) = data.prices.get(sym) else { continue };
            if p.is_empty() {
                continue;
            }
            let divs: HashMap<i32, f64> = data.divs.get(sym).map(|v| v.iter().copied().collect()).unwrap_or_default();
            let splits: HashMap<i32, f64> = data.splits.get(sym).map(|v| v.iter().copied().collect()).unwrap_or_default();
            let (first, last) = (p[0].0, p[p.len() - 1].0);
            let mut years: HashSet<i32> = HashSet::new();
            for d in first..=last {
                let wd = (d + 3).rem_euclid(7); // 0 = Monday (1970-01-01 was a Thursday)
                let expected = if us { sessions.contains(&d) } else { wd < 5 };
                if expected {
                    agg.entry(pq::year(d)).or_default()[2] += 1;
                }
            }
            for (k, &(d, c, a)) in p.iter().enumerate() {
                let e = agg.entry(pq::year(d)).or_default();
                years.insert(pq::year(d));
                e[1] += 1;
                e[3] += (c <= 0.0 || a <= 0.0) as u64;
                if k == 0 {
                    continue;
                }
                let (d0, c0, a0) = p[k - 1];
                if a0 > 0.0 && a > 0.0 {
                    let jump = (a / a0).ln();
                    e[4] += ((a / a0 - 1.0).abs() > 0.5 && !splits.contains_key(&d)) as u64;
                    if d - d0 >= BREAK_GAP && jump.abs() > std::f64::consts::LN_2 {
                        e[5] += 1;
                        writeln!(breaks, "{sym},{},{},{},{jump:.3}", pq::iso(d0), pq::iso(d), d - d0).unwrap();
                    }
                }
                if c0 > 0.0 && c > 0.0 && a0 > 0.0 && a > 0.0 {
                    // f = adjusted/close; back-adjustment changes f only on ex-dates. Adjusted closes carry 4 decimals.
                    let ratio = (a0 / c0) / (a / c);
                    let rounding = 0.00005 / a0 + 0.00005 / a;
                    if let Some(&q) = splits.get(&d) {
                        e[12] += 1;
                        e[13] += (((c0 / c) / q - 1.0).abs() < 0.25) as u64;
                    } else if let Some(&div) = divs.get(&d) {
                        let implied = c0 * (1.0 - ratio);
                        let tol = (0.01 * div).max(0.005) + c0 * ratio * rounding;
                        e[9] += 1;
                        e[10] += ((implied - div).abs() <= tol) as u64;
                    } else if (ratio - 1.0).abs() > 2.0 * rounding + 1e-4 {
                        e[11] += 1;
                    }
                }
            }
            for (d, _) in data.divs.get(sym).into_iter().flatten() {
                if (first..=last).contains(d) {
                    agg.entry(pq::year(*d)).or_default()[8] += 1;
                }
            }
            if let Some(n) = data.dup_conflicts.get(sym) {
                agg.entry(pq::year(first)).or_default()[6] += n;
            }
            for y in years {
                agg.entry(y).or_default()[0] += 1;
            }
        }
        for (y, a) in &agg {
            let basis = if us { "SPY sessions" } else { "weekdays" };
            writeln!(out, "{group},{y},{},{},{},{basis},{},{},{},{},{},{},{},{},{},{}", a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[8], a[9], a[10], a[11], a[12], a[13]).unwrap();
        }
    }
}

/// S7: filing lag of quarterly statements of S&P-linked symbols, by period-end year.
fn lags(sp: &HashSet<String>, data: &Data) {
    let mut by_year: BTreeMap<i32, Vec<i32>> = BTreeMap::new();
    let mut counts: BTreeMap<i32, [u64; 4]> = BTreeMap::new(); // periods, with filing, filing before period end, key fields
    for sym in sp {
        for (end, p) in data.periods.get(sym).into_iter().flatten() {
            let c = counts.entry(pq::year(*end)).or_default();
            c[0] += 1;
            c[3] += (p.revenue && p.net_income && p.assets && p.equity) as u64;
            if let Some(f) = p.filing {
                c[1] += 1;
                c[2] += (f < *end) as u64;
                by_year.entry(pq::year(*end)).or_default().push(f - end);
            }
        }
    }
    let mut out = BufWriter::new(File::create(out_dir().join("fundamentals_pit_by_year.csv")).unwrap());
    writeln!(out, "period_end_year,quarterly_periods,with_filing_date,filing_before_period_end,with_key_fields,lag_p10,lag_p50,lag_p90").unwrap();
    for (y, c) in &counts {
        let mut l = by_year.get(y).cloned().unwrap_or_default();
        l.sort();
        let q = |p: f64| if l.is_empty() { String::new() } else { l[((l.len() - 1) as f64 * p) as usize].to_string() };
        writeln!(out, "{y},{},{},{},{},{},{},{}", c[0], c[1], c[2], c[3], q(0.1), q(0.5), q(0.9)).unwrap();
    }
}

//! Stage 2 S2.1–S2.2: audit the local `root-ae` ETF universe, FX rates, VWRL.AS->VWCE splice, ECB overnight rates,
//! and PIT execution costs. Reads local files only (0 GB Google Drive reads). Computes zero strategy returns.

use crate::{out_dir, pq};
use parquet::file::reader::SerializedFileReader;
use parquet::record::Field;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs::File;
use std::io::{BufReader, BufWriter, Write};

const PRICES: &str = r"C:\dev\research\root-ae\data\validated\prices\prices_daily.parquet";
const FX: &str = r"C:\dev\research\root-ae\data\clean\fx.parquet";
const ECB: &str = r"C:\dev\research\root-ae\data\reference\ecb_overnight_rates.parquet";
const VWRL_PROXY: &str = r"C:\dev\research\root-ae\data\reference\vwce_proxy_vwrl_as.parquet";
const COSTS: &str = r"C:\dev\research\root-ae\data\reference\pit_execution_costs_v1.parquet";
const STORE: &str = r"C:\Users\thor2\Desktop\Trading App\etf_ai_cockpit\configs\universe_store.json";
const VWCE_SPLICE: &str = "2019-07-29";
const ESTR_SPLIT: &str = "2019-10-01";
const MAX_ECB_GAP: i32 = 5; // matches src/etf_cockpit/data/ecb_cash.py::MAX_RATE_GAP_DAYS

struct Meta {
    source: &'static str,
    name: String,
    isin: String,
    ticker: String,
    tier: String,
    enabled: bool,
    leveraged: bool,
    inverse: bool,
    lifecycle: String,
    currency: String,
    region: String,
    sector: String,
    theme: String,
}

#[derive(Default)]
struct PriceAgg {
    provider_symbol: String,
    currencies: BTreeSet<String>,
    points: Vec<(i32, f64, bool)>, // (day, adjusted_close, has_split)
    nonpos_close: u64,
    nonpos_adj: u64,
    zero_vol: u64,
    div_events: u64,
    split_events: u64,
    not_adjusted: u64,
}

#[derive(Default)]
struct CostAgg {
    rows: u64,
    last: String,
    latest_bps: Option<f64>,
    latest_adv: Option<f64>,
    bps: Vec<f64>,
    adv: Vec<f64>,
}

#[derive(Default)]
struct FxAgg {
    base: String,
    quote: String,
    days: Vec<i32>,
    nonpos: u64,
    sources: BTreeSet<String>,
}

fn day_ns(f: Option<&Field>) -> Option<i32> {
    pq::day(f).or_else(|| pq::i(f).map(|ns| ns.div_euclid(86_400_000_000_000) as i32))
}

fn csv_esc(s: &str) -> String {
    let clean = s.replace(['\r', '\n'], " ");
    if clean.contains([',', '"']) {
        format!("\"{}\"", clean.replace('"', "'"))
    } else {
        clean
    }
}

fn median(mut v: Vec<f64>) -> Option<f64> {
    if v.is_empty() {
        return None;
    }
    v.sort_by(f64::total_cmp);
    let m = v.len() / 2;
    Some(if v.len() % 2 == 1 { v[m] } else { 0.5 * (v[m - 1] + v[m]) })
}

fn fmt_opt(v: Option<f64>, prec: usize) -> String {
    v.map_or(String::new(), |x| format!("{x:.prec$}"))
}

/// Chaining multiplier `own / proxy` on the splice date; `None` if either anchor is missing, non-finite, or `<= 0`.
pub(crate) fn splice_factor(own_anchor: Option<f64>, proxy_anchor: Option<f64>) -> Option<f64> {
    match (own_anchor, proxy_anchor) {
        (Some(o), Some(p)) if o.is_finite() && p.is_finite() && o > 0.0 && p > 0.0 => Some(o / p),
        _ => None,
    }
}

/// Count Mon–Fri days in `[first, last]` inclusive (1970-01-01 = day 0 = Thursday).
pub(crate) fn count_weekdays(first: i32, last: i32) -> u64 {
    if last < first {
        return 0;
    }
    let total = (last - first + 1) as i64;
    let full = total / 7;
    let rem = total % 7;
    let mut extra = 0i64;
    for k in 0..rem {
        let wd = ((first as i64 + full * 7 + k) + 3).rem_euclid(7); // 0 = Mon .. 6 = Sun
        if wd < 5 {
            extra += 1;
        }
    }
    (full * 5 + extra) as u64
}

/// Maximum calendar-day gap between consecutive sorted days (0 if fewer than 2 points).
pub(crate) fn max_gap(sorted_days: &[i32]) -> i32 {
    sorted_days.windows(2).map(|w| w[1] - w[0]).max().unwrap_or(0)
}

/// Count consecutive sorted `(day, adj, has_split)` pairs with `|adj/prev - 1| > 0.20` and no split on `day`.
pub(crate) fn count_large_returns(sorted: &[(i32, f64, bool)]) -> u64 {
    sorted
        .windows(2)
        .filter(|w| !w[1].2 && w[0].1.is_finite() && w[1].1.is_finite() && w[0].1 > 0.0 && (w[1].1 / w[0].1 - 1.0).abs() > 0.20)
        .count() as u64
}

fn load_store() -> (HashMap<String, Meta>, HashMap<String, String>) {
    let f = BufReader::new(File::open(STORE).expect("open universe_store.json"));
    let root: serde_json::Value = serde_json::from_reader(f).expect("parse universe_store.json");
    let mut etfs = HashMap::new();
    let mut all_types = HashMap::new();
    let str_of = |v: &serde_json::Value, k: &str| v.get(k).and_then(|x| x.as_str()).unwrap_or("").to_string();
    let bool_of = |v: &serde_json::Value, k: &str| v.get(k).and_then(|x| x.as_bool()).unwrap_or(false);
    for rec in root.get("records").and_then(|r| r.as_array()).expect("records array") {
        let id = str_of(rec, "instrument_id");
        if id.is_empty() {
            continue;
        }
        let asset_type = str_of(rec, "asset_type").to_ascii_lowercase();
        all_types.insert(id.clone(), asset_type.clone());
        if asset_type == "etf" {
            etfs.insert(
                id,
                Meta {
                    source: "universe_store",
                    name: str_of(rec, "name"),
                    isin: str_of(rec, "isin"),
                    ticker: str_of(rec, "ticker"),
                    tier: str_of(rec, "tier"),
                    enabled: bool_of(rec, "enabled"),
                    leveraged: bool_of(rec, "leveraged"),
                    inverse: bool_of(rec, "inverse"),
                    lifecycle: str_of(rec, "lifecycle"),
                    currency: str_of(rec, "currency"),
                    region: str_of(rec, "region"),
                    sector: str_of(rec, "sector"),
                    theme: str_of(rec, "theme"),
                },
            );
        }
    }
    (etfs, all_types)
}

pub fn run() {
    let (mut etfs, all_types) = load_store();
    eprintln!("universe_store: {} total records, {} asset_type=etf", all_types.len(), etfs.len());
    // Also index EODHD-typed ETFs from Stage 1's local master.tsv so unlisted ETFs in prices_daily are audited too.
    let eodhd_etfs: HashMap<String, (String, String, String)> = crate::master::load()
        .into_iter()
        .filter(|r| {
            r.get("Type")
                .filter(|v| !v.is_empty())
                .or_else(|| r.get("list_type"))
                .is_some_and(|t| t.eq_ignore_ascii_case("etf"))
        })
        .map(|r| {
            let name = r.get("Name").filter(|v| !v.is_empty()).or_else(|| r.get("list_name")).cloned().unwrap_or_default();
            let isin = r.get("ISIN").filter(|v| !v.is_empty()).or_else(|| r.get("list_isin")).cloned().unwrap_or_default();
            let curr = r.get("CurrencyCode").cloned().unwrap_or_default();
            (r["symbol"].clone(), (name, isin, curr))
        })
        .collect();

    let mut seen_ids: HashSet<String> = HashSet::new();
    let mut aggs: HashMap<String, PriceAgg> = HashMap::new();
    let mut undated = 0u64;
    let reader = SerializedFileReader::new(File::open(PRICES).expect("open prices_daily.parquet")).unwrap();
    pq::rows(
        &reader,
        &["date", "etf_id", "provider_symbol", "currency", "close", "adjusted_close", "volume", "dividends", "stock_splits", "is_adjusted"],
        |r| {
            let Some(id) = pq::s(r[1]) else { return };
            if !seen_ids.contains(id) {
                seen_ids.insert(id.to_string());
                if !all_types.contains_key(id) {
                    if let Some(eod) = crate::splice::eodhd_of_yahoo(id) {
                        if let Some((name, isin, currency)) = eodhd_etfs.get(&eod) {
                            etfs.insert(
                                id.to_string(),
                                Meta {
                                    source: "eodhd_master",
                                    name: name.clone(),
                                    isin: isin.clone(),
                                    ticker: id.to_string(),
                                    tier: "unlisted".into(),
                                    enabled: false,
                                    leveraged: false,
                                    inverse: false,
                                    lifecycle: String::new(),
                                    currency: currency.clone(),
                                    region: String::new(),
                                    sector: String::new(),
                                    theme: String::new(),
                                },
                            );
                        }
                    }
                }
            }
            if !etfs.contains_key(id) {
                return;
            }
            let Some(day) = day_ns(r[0]) else {
                undated += 1;
                return;
            };
            let a = aggs.entry(id.to_string()).or_default();
            if a.provider_symbol.is_empty() {
                if let Some(ps) = pq::s(r[2]) {
                    a.provider_symbol = ps.to_string();
                }
            }
            if let Some(c) = pq::s(r[3]) {
                if !c.is_empty() {
                    a.currencies.insert(c.to_string());
                }
            }
            let close = pq::x(r[4]);
            let adj = pq::x(r[5]);
            if close.is_some_and(|v| !v.is_finite() || v <= 0.0) || close.is_none() {
                a.nonpos_close += 1;
            }
            let adj_ok = adj.filter(|v| v.is_finite() && *v > 0.0);
            if adj_ok.is_none() {
                a.nonpos_adj += 1;
            }
            if pq::i(r[6]).is_some_and(|v| v <= 0) {
                a.zero_vol += 1;
            }
            if pq::x(r[7]).is_some_and(|v| v.is_finite() && v > 0.0) {
                a.div_events += 1;
            }
            let has_split = pq::x(r[8]).is_some_and(|v| v.is_finite() && v > 0.0 && (v - 1.0).abs() > 1e-12);
            if has_split {
                a.split_events += 1;
            }
            if matches!(r[9], Some(Field::Bool(false))) {
                a.not_adjusted += 1;
            }
            a.points.push((day, adj_ok.unwrap_or(f64::NAN), has_split));
        },
    );
    assert_eq!(undated, 0, "ETF rows in prices_daily with unreadable date");

    let mut type_counts: BTreeMap<String, u64> = BTreeMap::new();
    let mut unlisted_etf_n = 0u64;
    let mut unlisted_suffix: BTreeMap<String, u64> = BTreeMap::new();
    for id in &seen_ids {
        match all_types.get(id) {
            Some(t) => *type_counts.entry(t.clone()).or_default() += 1,
            None => {
                *type_counts.entry("unlisted".into()).or_default() += 1;
                if etfs.contains_key(id) {
                    unlisted_etf_n += 1;
                } else {
                    let suf = id.rsplit_once('.').map_or("(none)", |(_, s)| s).to_string();
                    *unlisted_suffix.entry(suf).or_default() += 1;
                }
            }
        }
    }
    eprintln!(
        "prices_daily distinct ids: {}, breakdown: {:?}, unlisted_eodhd_etf: {}, remaining_unlisted_suffixes: {:?}",
        seen_ids.len(), type_counts, unlisted_etf_n, unlisted_suffix
    );

    // Load PIT execution costs for ETFs present in prices_daily.
    let mut costs: HashMap<String, CostAgg> = HashMap::new();
    let creader = SerializedFileReader::new(File::open(COSTS).expect("open pit_execution_costs_v1.parquet")).unwrap();
    pq::rows(&creader, &["instrument_id", "known_at", "round_trip_cost_bps", "adv_eur"], |r| {
        let (Some(id), Some(k)) = (pq::s(r[0]), pq::s(r[1])) else { return };
        if !aggs.contains_key(id) {
            return;
        }
        let d = k.get(..10).unwrap_or(k);
        let c = costs.entry(id.to_string()).or_default();
        c.rows += 1;
        let bps = pq::x(r[2]).filter(|v| v.is_finite());
        let adv = pq::x(r[3]).filter(|v| v.is_finite());
        if let Some(v) = bps {
            c.bps.push(v);
        }
        if let Some(v) = adv {
            c.adv.push(v);
        }
        if c.last.is_empty() || d >= c.last.as_str() {
            c.last = d.to_string();
            c.latest_bps = bps;
            c.latest_adv = adv;
        }
    });

    // Write etf_universe_inventory.csv.
    let mut ids: Vec<String> = aggs.keys().cloned().collect();
    ids.sort();
    let mut out = BufWriter::new(File::create(out_dir().join("etf_universe_inventory.csv")).unwrap());
    writeln!(
        out,
        "instrument_id,source_catalog,provider_symbol,ticker,isin,tier,enabled,leveraged,inverse,lifecycle,currency,price_currencies,\
region,sector,theme,rows,first_date,last_date,weekdays_span,coverage_pct,max_gap_days,dup_days,nonpositive_close,\
nonpositive_adj,zero_vol_days,not_adjusted_rows,div_events,split_events,abs_ret_gt_20pct,cost_rows,median_rt_bps,\
latest_rt_bps,median_adv_eur,latest_adv_eur,name"
    )
    .unwrap();

    let mut vwce_series: BTreeMap<i32, f64> = BTreeMap::new();
    let mut vusa_days: Vec<i32> = Vec::new();
    for id in &ids {
        let m = &etfs[id];
        let a = aggs.get_mut(id).unwrap();
        a.points.sort_by_key(|p| p.0);
        let before = a.points.len();
        a.points.dedup_by_key(|p| p.0);
        let dups = (before - a.points.len()) as u64;
        let days: Vec<i32> = a.points.iter().map(|p| p.0).collect();
        let (first, last) = (days[0], days[days.len() - 1]);
        let wd = count_weekdays(first, last);
        let cov = if wd > 0 { 100.0 * a.points.len() as f64 / wd as f64 } else { 0.0 };
        let mg = max_gap(&days);
        let jumps = count_large_returns(&a.points);
        if id == "VWCE" {
            for &(d, adj, _) in &a.points {
                if adj.is_finite() {
                    vwce_series.insert(d, adj);
                }
            }
        } else if id == "VUSA" {
            vusa_days = days;
        }
        let (c_rows, med_bps, lat_bps, med_adv, lat_adv) = match costs.remove(id) {
            Some(c) => (c.rows, median(c.bps), c.latest_bps, median(c.adv), c.latest_adv),
            None => (0, None, None, None, None),
        };
        let pcurr: String = a.currencies.iter().cloned().collect::<Vec<_>>().join("|");
        writeln!(
            out,
            "{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{cov:.2},{mg},{dups},{},{},{},{},{},{},{jumps},{c_rows},{},{},{},{},{}",
            csv_esc(id), m.source, csv_esc(&a.provider_symbol), csv_esc(&m.ticker), csv_esc(&m.isin), csv_esc(&m.tier),
            m.enabled, m.leveraged, m.inverse, csv_esc(&m.lifecycle), csv_esc(&m.currency), csv_esc(&pcurr),
            csv_esc(&m.region), csv_esc(&m.sector), csv_esc(&m.theme), a.points.len(), pq::iso(first), pq::iso(last), wd,
            a.nonpos_close, a.nonpos_adj, a.zero_vol, a.not_adjusted, a.div_events, a.split_events,
            fmt_opt(med_bps, 2), fmt_opt(lat_bps, 2), fmt_opt(med_adv, 0), fmt_opt(lat_adv, 0), csv_esc(&m.name)
        )
        .unwrap();
    }

    // FX inventory.
    let mut fx: BTreeMap<String, FxAgg> = BTreeMap::new();
    let fxr = SerializedFileReader::new(File::open(FX).expect("open fx.parquet")).unwrap();
    pq::rows(&fxr, &["as_of_date", "base_currency", "quote_currency", "pair", "rate", "source"], |r| {
        let (Some(day), Some(pair)) = (pq::day(r[0]), pq::s(r[3])) else { return };
        let e = fx.entry(pair.to_string()).or_default();
        if e.base.is_empty() {
            e.base = pq::s(r[1]).unwrap_or("").to_string();
            e.quote = pq::s(r[2]).unwrap_or("").to_string();
        }
        if pq::x(r[4]).is_some_and(|v| v.is_finite() && v > 0.0) {
            e.days.push(day);
        } else {
            e.nonpos += 1;
        }
        if let Some(s) = pq::s(r[5]) {
            e.sources.insert(s.to_string());
        }
    });
    let mut fx_out = BufWriter::new(File::create(out_dir().join("etf_fx_inventory.csv")).unwrap());
    writeln!(fx_out, "pair,base_currency,quote_currency,rows,first_date,last_date,dup_days,max_gap_days,nonpositive_rate,sources").unwrap();
    for (pair, mut e) in fx {
        e.days.sort();
        let before = e.days.len();
        e.days.dedup();
        let dups = before - e.days.len();
        let (first, last) = if e.days.is_empty() {
            (String::new(), String::new())
        } else {
            (pq::iso(e.days[0]), pq::iso(*e.days.last().unwrap()))
        };
        let srcs: String = e.sources.into_iter().collect::<Vec<_>>().join("|");
        writeln!(fx_out, "{},{},{},{},{first},{last},{dups},{},{},{}", csv_esc(&pair), csv_esc(&e.base), csv_esc(&e.quote), e.days.len(), max_gap(&e.days), e.nonpos, csv_esc(&srcs)).unwrap();
    }

    // VWRL.AS proxy and VWCE splice check.
    let splice_day = pq::parse_day(VWCE_SPLICE).unwrap();
    let mut proxy_rows = 0u64;
    let mut proxy_nonpos = 0u64;
    let mut proxy_map: BTreeMap<i32, f64> = BTreeMap::new();
    let mut proxy_dups = 0u64;
    let pr = SerializedFileReader::new(File::open(VWRL_PROXY).expect("open vwce_proxy_vwrl_as.parquet")).unwrap();
    pq::rows(&pr, &["date", "adjusted_close"], |r| {
        proxy_rows += 1;
        let Some(d) = day_ns(r[0]) else { return };
        match pq::x(r[1]).filter(|v| v.is_finite() && *v > 0.0) {
            Some(v) => {
                if proxy_map.insert(d, v).is_some() {
                    proxy_dups += 1;
                }
            }
            None => proxy_nonpos += 1,
        }
    });
    let proxy_days: Vec<i32> = proxy_map.keys().copied().collect();
    let vwce_days: Vec<i32> = vwce_series.keys().copied().collect();
    let vwce_before = vwce_days.iter().filter(|&&d| d < splice_day).count();
    let vwce_from: Vec<i32> = vwce_days.iter().copied().filter(|&d| d >= splice_day).collect();
    let own_anchor = vwce_series.get(&splice_day).copied();
    let proxy_anchor = proxy_map.get(&splice_day).copied();
    let factor = splice_factor(own_anchor, proxy_anchor);
    let mut spliced_days: BTreeSet<i32> = proxy_days.iter().copied().filter(|&d| d < splice_day).collect();
    spliced_days.extend(vwce_from.iter().copied());
    let spliced_vec: Vec<i32> = spliced_days.iter().copied().collect();

    // ECB overnight rates check.
    let estr_day = pq::parse_day(ESTR_SPLIT).unwrap();
    let mut ecb_all: Vec<i32> = Vec::new();
    let mut eonia_n = 0u64;
    let mut estr_n = 0u64;
    let mut ecb_bad_split = 0u64;
    let mut ecb_nonfinite = 0u64;
    let mut min_rate = f64::INFINITY;
    let mut max_rate = f64::NEG_INFINITY;
    let er = SerializedFileReader::new(File::open(ECB).expect("open ecb_overnight_rates.parquet")).unwrap();
    pq::rows(&er, &["rate_date", "rate_pct", "source"], |r| {
        let Some(d) = pq::day(r[0]) else { return };
        ecb_all.push(d);
        match pq::x(r[1]).filter(|v| v.is_finite()) {
            Some(v) => {
                min_rate = min_rate.min(v);
                max_rate = max_rate.max(v);
            }
            None => ecb_nonfinite += 1,
        }
        match pq::s(r[2]) {
            Some("eonia") => {
                eonia_n += 1;
                if d >= estr_day {
                    ecb_bad_split += 1;
                }
            }
            Some("estr") => {
                estr_n += 1;
                if d < estr_day {
                    ecb_bad_split += 1;
                }
            }
            _ => ecb_bad_split += 1,
        }
    });
    ecb_all.sort();
    let ecb_before = ecb_all.len();
    ecb_all.dedup();
    let ecb_dups = ecb_before - ecb_all.len();
    let ecb_gaps_gt5 = ecb_all.windows(2).filter(|w| w[1] - w[0] > MAX_ECB_GAP).count();
    let ecb_last = *ecb_all.last().unwrap();
    let vwce_after_ecb = spliced_vec.iter().filter(|&&d| d > ecb_last).count();

    let vusa_set: HashSet<i32> = vusa_days.iter().copied().collect();
    let overlap_vusa_vwce = spliced_vec.iter().filter(|d| vusa_set.contains(d)).count();

    let mut ref_out = BufWriter::new(File::create(out_dir().join("etf_reference_checks.csv")).unwrap());
    writeln!(ref_out, "check,value").unwrap();
    let mut kv = |k: &str, v: String| writeln!(ref_out, "{k},{}", csv_esc(&v)).unwrap();
    kv("prices_daily_distinct_ids", seen_ids.len().to_string());
    kv("prices_daily_etf_ids", ids.len().to_string());
    kv("prices_daily_etf_universe_store", (ids.len() as u64 - unlisted_etf_n).to_string());
    kv("prices_daily_etf_eodhd_unlisted", unlisted_etf_n.to_string());
    kv("prices_daily_stock_ids", type_counts.get("stock").copied().unwrap_or(0).to_string());
    kv("prices_daily_unlisted_ids", type_counts.get("unlisted").copied().unwrap_or(0).to_string());
    kv("vwce_splice_date", VWCE_SPLICE.into());
    kv("vwrl_proxy_rows", proxy_rows.to_string());
    kv("vwrl_proxy_first", proxy_days.first().map_or(String::new(), |&d| pq::iso(d)));
    kv("vwrl_proxy_last", proxy_days.last().map_or(String::new(), |&d| pq::iso(d)));
    kv("vwrl_proxy_dups", proxy_dups.to_string());
    kv("vwrl_proxy_nonpos", proxy_nonpos.to_string());
    kv("vwrl_proxy_max_gap_days", max_gap(&proxy_days).to_string());
    kv("vwrl_anchor_adj", fmt_opt(proxy_anchor, 6));
    kv("vwce_own_rows", vwce_days.len().to_string());
    kv("vwce_own_first", vwce_days.first().map_or(String::new(), |&d| pq::iso(d)));
    kv("vwce_own_last", vwce_days.last().map_or(String::new(), |&d| pq::iso(d)));
    kv("vwce_own_rows_before_splice", vwce_before.to_string());
    kv("vwce_anchor_adj", fmt_opt(own_anchor, 6));
    kv("vwce_splice_factor", fmt_opt(factor, 8));
    kv("vwce_spliced_rows", spliced_vec.len().to_string());
    kv("vwce_spliced_max_gap_days", max_gap(&spliced_vec).to_string());
    kv("vusa_rows", vusa_days.len().to_string());
    kv("vusa_first", vusa_days.first().map_or(String::new(), |&d| pq::iso(d)));
    kv("vusa_last", vusa_days.last().map_or(String::new(), |&d| pq::iso(d)));
    kv("vusa_max_gap_days", max_gap(&vusa_days).to_string());
    kv("overlap_vusa_and_spliced_vwce", overlap_vusa_vwce.to_string());
    kv("ecb_rows", ecb_all.len().to_string());
    kv("ecb_eonia_rows", eonia_n.to_string());
    kv("ecb_estr_rows", estr_n.to_string());
    kv("ecb_first", pq::iso(ecb_all[0]));
    kv("ecb_last", pq::iso(ecb_last));
    kv("ecb_dups", ecb_dups.to_string());
    kv("ecb_nonfinite", ecb_nonfinite.to_string());
    kv("ecb_bad_split_rows", ecb_bad_split.to_string());
    kv("ecb_max_gap_days", max_gap(&ecb_all).to_string());
    kv("ecb_gaps_gt_5d", ecb_gaps_gt5.to_string());
    kv("ecb_min_rate_pct", format!("{min_rate:.4}"));
    kv("ecb_max_rate_pct", format!("{max_rate:.4}"));
    kv("vwce_spliced_sessions_after_ecb_last", vwce_after_ecb.to_string());
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splice_factor_computes_ratio_and_rejects_invalid() {
        let f = splice_factor(Some(72.0), Some(80.0)).unwrap();
        assert!((f - 0.9).abs() < 1e-12);
        assert_eq!(splice_factor(None, Some(80.0)), None);
        assert_eq!(splice_factor(Some(72.0), Some(0.0)), None);
        assert_eq!(splice_factor(Some(-1.0), Some(80.0)), None);
        assert_eq!(splice_factor(Some(f64::NAN), Some(80.0)), None);
    }

    #[test]
    fn weekdays_gaps_and_large_returns_match_rules() {
        let mon = pq::days_from_civil(2024, 1, 1); // Monday
        let sun = pq::days_from_civil(2024, 1, 7); // Sunday
        assert_eq!(count_weekdays(mon, sun), 5);
        assert_eq!(count_weekdays(mon, mon), 1);
        assert_eq!(count_weekdays(sun, sun), 0);
        assert_eq!(max_gap(&[mon, mon + 1, mon + 4, mon + 7]), 3);
        let pts = vec![
            (mon, 100.0, false),
            (mon + 1, 125.0, false), // +25% no split -> counted
            (mon + 2, 62.5, true),   // -50% with split -> ignored
            (mon + 3, 70.0, false),  // +12% -> ignored
        ];
        assert_eq!(count_large_returns(&pts), 1);
    }
}

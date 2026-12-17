//! Stage 3: offline ETF-first backtest engine over `out/trial_registry.csv` (`PREREGISTRATION.md`).
//! Reads local `C:\dev\research\root-ae` parquets only (0 GB Google Drive reads).
//! By default evaluates development windows strictly with `exit_date <= 2019-12-31` (no 2020+ rows retained or used).

use crate::{etf_audit, etf_infer, grade, out_dir, pq};
use parquet::file::reader::SerializedFileReader;
use parquet::record::Field;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs::File;
use std::io::{BufWriter, Write};

const PRICES: &str = r"C:\dev\research\root-ae\data\validated\prices\prices_daily.parquet";
pub(crate) const FX: &str = r"C:\dev\research\root-ae\data\clean\fx.parquet";
pub(crate) const ECB: &str = r"C:\dev\research\root-ae\data\reference\ecb_overnight_rates.parquet";
const VWRL_PROXY: &str = r"C:\dev\research\root-ae\data\reference\vwce_proxy_vwrl_as.parquet";
const COSTS: &str = r"C:\dev\research\root-ae\data\reference\pit_execution_costs_v1.parquet";
const VWCE_SPLICE: &str = "2019-07-29";
const DEV_END: &str = "2019-12-31";
const OUTER_START: &str = "2020-01-01";
const OUTER_END: &str = "2026-11-23";
const MAX_ECB_GAP: i32 = 5;
const MAX_FX_BDAYS: u64 = 5;
pub(crate) const BOOT: usize = 1999;
pub(crate) const BLOCK_MAIN: usize = 12;
pub(crate) const BLOCK_TAIL: usize = 6;
pub(crate) const SEED: u64 = 20_261_217;

const ASSETS: [&str; 15] = [
    "VUSA", "VWCE", "SXRV_NASDAQ100", "IMAE.AS", "SXRJ_EMU_SMALL", "VFEM", "ITPS.SW", "CSEMAS.SW",
    "IWMO.L", "IWQU.L", "IWVL.L", "XDEW.L", "IWDA.L", "EIMI.L", "XEON.DE",
];

pub(crate) type Series = Vec<(i32, f64)>; // sorted, deduped, strictly > 0 finite EUR-adjusted prices
pub(crate) type Weights = BTreeMap<String, f64>;

#[derive(Clone)]
struct Trial {
    id: String,
    family: String,
    is_baseline: bool,
    universe: String,
    assets: Vec<String>,
    cash: String,
    rule: String,
    lookback: usize,
    skip: usize,
    top_k: usize,
}

#[derive(Clone, Default)]
struct MonthObs {
    decision: i32,
    entry: i32,
    exit: i32,
    r_gross: f64,
    r_pit: f64,
    r_2x: f64,
    r_10: f64,
    r_20: f64,
    r_40: f64,
    r_ecb_cash: f64,
    turnover: f64,
    r_ecb: f64,
}

fn day_ns(f: Option<&Field>) -> Option<i32> {
    pq::day(f).or_else(|| pq::i(f).map(|ns| ns.div_euclid(86_400_000_000_000) as i32))
}

pub(crate) fn fmt_f(v: f64, p: usize) -> String {
    if v.is_finite() { format!("{v:.p$}") } else { String::new() }
}

/// Exact-date or backward-carried FX rate within `MAX_FX_BDAYS` weekdays; returns `(rate, carried_bdays)`.
pub(crate) fn fx_at(fx: &[(i32, f64)], day: i32) -> Option<(f64, u64)> {
    let pos = match fx.binary_search_by_key(&day, |x| x.0) {
        Ok(i) => i,
        Err(0) => return None,
        Err(i) => i - 1,
    };
    let (d0, rate) = fx[pos];
    if d0 == day {
        return Some((rate, 0));
    }
    let bdays = etf_audit::count_weekdays(d0, day).saturating_sub(1);
    if bdays <= MAX_FX_BDAYS { Some((rate, bdays)) } else { None }
}

/// Compound ECB overnight rates (ACT/360) from `start` to `end` matching `ecb_cash.py::forward_cash_returns`.
pub(crate) fn ecb_return(ecb: &[(i32, f64)], start: i32, end: i32) -> Option<f64> {
    if end <= start || ecb.is_empty() {
        return None;
    }
    let mut idx = match ecb.binary_search_by_key(&start, |x| x.0) {
        Ok(i) => i,
        Err(0) => return None,
        Err(i) => i - 1,
    };
    let mut growth = 1.0f64;
    let mut cursor = start;
    while cursor < end {
        if idx + 1 >= ecb.len() || ecb[idx + 1].0 - ecb[idx].0 > MAX_ECB_GAP {
            return None;
        }
        let stop = ecb[idx + 1].0.min(end);
        growth *= 1.0 + ecb[idx].1 / 100.0 * (stop - cursor) as f64 / 360.0;
        cursor = stop;
        idx += 1;
    }
    Some(growth - 1.0)
}

pub(crate) fn price_exact(s: &Series, day: i32) -> Option<f64> {
    s.binary_search_by_key(&day, |x| x.0).ok().map(|i| s[i].1)
}

pub(crate) fn lookback_ret(s: &Series, t: i32, lookback: usize, skip: usize) -> Option<f64> {
    let idx_t = s.binary_search_by_key(&t, |x| x.0).ok()?;
    let idx_end = idx_t.checked_sub(skip)?;
    let idx_start = idx_end.checked_sub(lookback)?;
    let max_wd = (1.15 * lookback as f64).ceil() as u64;
    if etf_audit::count_weekdays(s[idx_start].0, s[idx_end].0).saturating_sub(1) > max_wd {
        return None;
    }
    if skip > 0 {
        let max_skip = (1.15 * skip as f64).ceil() as u64 + 2;
        if etf_audit::count_weekdays(s[idx_end].0, t).saturating_sub(1) > max_skip {
            return None;
        }
    }
    Some(s[idx_end].1 / s[idx_start].1 - 1.0)
}

pub(crate) fn sma_above(s: &Series, t: i32, lookback: usize) -> Option<bool> {
    let idx_t = s.binary_search_by_key(&t, |x| x.0).ok()?;
    let idx_start = idx_t.checked_sub(lookback - 1)?;
    let max_wd = (1.15 * lookback as f64).ceil() as u64;
    if etf_audit::count_weekdays(s[idx_start].0, t) > max_wd {
        return None;
    }
    let avg = s[idx_start..=idx_t].iter().map(|x| x.1).sum::<f64>() / lookback as f64;
    Some(s[idx_t].1 > avg)
}

pub(crate) fn realized_vol(s: &Series, t: i32, lookback: usize) -> Option<f64> {
    let idx_t = s.binary_search_by_key(&t, |x| x.0).ok()?;
    let idx_start = idx_t.checked_sub(lookback)?;
    let max_wd = (1.15 * lookback as f64).ceil() as u64;
    if etf_audit::count_weekdays(s[idx_start].0, t).saturating_sub(1) > max_wd {
        return None;
    }
    let rets: Vec<f64> = s[idx_start..=idx_t].windows(2).map(|w| (w[1].1 / w[0].1).ln()).collect();
    let sd = etf_infer::std_sample(&rets);
    (sd.is_finite() && sd > 0.0).then(|| sd * 252f64.sqrt())
}

/// Apply one rebalance step: returns `(turnover, c_pit, r_gross, r_pit, w_drift_end)`.
pub(crate) fn step_portfolio(
    w_prev: &Weights,
    w_new: &Weights,
    p_entry: &HashMap<&str, f64>,
    p_exit: &HashMap<&str, f64>,
    rt_bps: &HashMap<&str, f64>,
) -> Option<(f64, f64, f64, f64, Weights)> {
    let mut keys: BTreeSet<&str> = BTreeSet::new();
    for k in w_prev.keys() {
        keys.insert(k.as_str());
    }
    for k in w_new.keys() {
        keys.insert(k.as_str());
    }
    let mut abs_sum = 0.0;
    let mut c_pit = 0.0;
    for k in keys {
        let wp = w_prev.get(k).copied().unwrap_or(0.0);
        let wn = w_new.get(k).copied().unwrap_or(0.0);
        let dw = (wn - wp).abs();
        if dw > 0.0 {
            abs_sum += dw;
            c_pit += dw * rt_bps.get(k).copied()? / 20_000.0;
        }
    }
    let mut port_gross = 0.0;
    let mut w_end = Weights::new();
    for (k, &wn) in w_new {
        if wn <= 0.0 {
            continue;
        }
        let pe = *p_entry.get(k.as_str())?;
        let px = *p_exit.get(k.as_str())?;
        let g = wn * (px / pe);
        port_gross += g;
        w_end.insert(k.clone(), g);
    }
    if !port_gross.is_finite() || port_gross <= 0.0 {
        return None;
    }
    for v in w_end.values_mut() {
        *v /= port_gross;
    }
    let r_gross = port_gross - 1.0;
    let r_pit = port_gross * (1.0 - c_pit) - 1.0;
    Some((0.5 * abs_sum, c_pit, r_gross, r_pit, w_end))
}

pub(crate) fn dual_mom_weights(scores: &[(&str, f64)], r_cash: f64, top_k: usize, cash: &str, gate: bool) -> Weights {
    let mut ranked: Vec<(&str, f64)> = scores.to_vec();
    ranked.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(b.0)));
    let mut w = Weights::new();
    let slot = 1.0 / top_k as f64;
    for &(id, r) in ranked.iter().take(top_k) {
        let dest = if gate && r <= r_cash { cash } else { id };
        *w.entry(dest.to_string()).or_default() += slot;
    }
    w
}

pub(crate) fn vol_target_weights(asset: &str, cash: &str, vol: f64, target: f64) -> Weights {
    let wa = (target / vol).clamp(0.0, 1.0);
    let mut w = Weights::new();
    if wa > 0.0 {
        w.insert(asset.to_string(), wa);
    }
    if 1.0 - wa > 0.0 {
        w.insert(cash.to_string(), 1.0 - wa);
    }
    w
}

fn target_weights(tr: &Trial, t: i32, prices: &HashMap<String, Series>, by_id: &HashMap<String, Trial>) -> Option<Weights> {
    let get = |id: &str| prices.get(id);
    let mut w = Weights::new();
    match tr.rule.as_str() {
        "buy_and_hold" => {
            price_exact(get(&tr.assets[0])?, t)?;
            w.insert(tr.assets[0].clone(), 1.0);
        }
        "equal_weight" => {
            for a in &tr.assets {
                price_exact(get(a)?, t)?;
                w.insert(a.clone(), 1.0 / tr.assets.len() as f64);
            }
        }
        "sma_above" => {
            let above = sma_above(get(&tr.assets[0])?, t, tr.lookback)?;
            w.insert(if above { tr.assets[0].clone() } else { tr.cash.clone() }, 1.0);
        }
        "tsmom_vs_cash" => {
            let ra = lookback_ret(get(&tr.assets[0])?, t, tr.lookback, tr.skip)?;
            let rc = lookback_ret(get(&tr.cash)?, t, tr.lookback, tr.skip)?;
            w.insert(if ra > rc { tr.assets[0].clone() } else { tr.cash.clone() }, 1.0);
        }
        "tsmom_blend_63_126_252" => {
            let sa = get(&tr.assets[0])?;
            let sc = get(&tr.cash)?;
            let mut sum = 0.0;
            for l in [63usize, 126, 252] {
                sum += lookback_ret(sa, t, l, 0)? - lookback_ret(sc, t, l, 0)?;
            }
            w.insert(if sum > 0.0 { tr.assets[0].clone() } else { tr.cash.clone() }, 1.0);
        }
        "dual_mom" | "cs_mom" => {
            let mut scores = Vec::with_capacity(tr.assets.len());
            for a in &tr.assets {
                scores.push((a.as_str(), lookback_ret(get(a)?, t, tr.lookback, tr.skip)?));
            }
            let rc = if tr.rule == "dual_mom" { lookback_ret(get(&tr.cash)?, t, tr.lookback, tr.skip)? } else { f64::NEG_INFINITY };
            w = dual_mom_weights(&scores, rc, tr.top_k, &tr.cash, tr.rule == "dual_mom");
        }
        "inv_vol" => {
            let mut inv = Vec::with_capacity(tr.assets.len());
            let mut total = 0.0;
            for a in &tr.assets {
                let v = realized_vol(get(a)?, t, tr.lookback)?;
                let iv = 1.0 / v;
                total += iv;
                inv.push((a.as_str(), iv));
            }
            for (a, iv) in inv {
                w.insert(a.to_string(), iv / total);
            }
        }
        "vol_target_10pct" | "vol_target_14pct" => {
            let tgt = if tr.rule == "vol_target_10pct" { 0.10 } else { 0.14 };
            let v = realized_vol(get(&tr.assets[0])?, t, tr.lookback)?;
            w = vol_target_weights(&tr.assets[0], &tr.cash, v, tgt);
        }
        "low_vol_bottom_k" => {
            let mut vols = Vec::with_capacity(tr.assets.len());
            for a in &tr.assets {
                vols.push((a.as_str(), realized_vol(get(a)?, t, tr.lookback)?));
            }
            vols.sort_by(|a, b| a.1.total_cmp(&b.1).then(a.0.cmp(b.0)));
            let slot = 1.0 / tr.top_k as f64;
            for &(a, _) in vols.iter().take(tr.top_k) {
                w.insert(a.to_string(), slot);
            }
        }
        "blend_50_50_C01" | "blend_70_30" | "blend_50_50" | "blend_60_40" => {
            let (wa, wb, sub_id) = match tr.rule.as_str() {
                "blend_50_50_C01" => (0.50, 0.50, "C01"),
                "blend_70_30" => (0.70, 0.30, tr.assets[1].as_str()),
                "blend_50_50" => (0.50, 0.50, tr.assets[1].as_str()),
                _ => (0.60, 0.40, tr.assets[1].as_str()),
            };
            let core = &tr.assets[0];
            price_exact(get(core)?, t)?;
            let sub = target_weights(&by_id[sub_id], t, prices, by_id)?;
            *w.entry(core.clone()).or_default() += wa;
            for (k, v) in sub {
                *w.entry(k).or_default() += wb * v;
            }
        }
        other => panic!("unknown rule: {other}"),
    }
    Some(w)
}

fn load_data(max_day: i32) -> (HashMap<String, Series>, Vec<(i32, f64)>, HashMap<String, Vec<(i32, f64)>>) {
    // 1. USD/EUR FX
    let mut fx: Vec<(i32, f64)> = Vec::new();
    let fxr = SerializedFileReader::new(File::open(FX).expect("open fx.parquet")).unwrap();
    pq::rows(&fxr, &["as_of_date", "pair", "rate"], |r| {
        if pq::s(r[1]) == Some("USD/EUR") {
            if let (Some(d), Some(v)) = (pq::day(r[0]).filter(|&d| d <= max_day), pq::x(r[2]).filter(|v| v.is_finite() && *v > 0.0)) {
                fx.push((d, v));
            }
        }
    });
    fx.sort_by_key(|x| x.0);
    fx.dedup_by_key(|x| x.0);

    // 2. ECB overnight rates
    let mut ecb: Vec<(i32, f64)> = Vec::new();
    let er = SerializedFileReader::new(File::open(ECB).expect("open ecb")).unwrap();
    pq::rows(&er, &["rate_date", "rate_pct"], |r| {
        if let (Some(d), Some(v)) = (pq::day(r[0]).filter(|&d| d <= max_day), pq::x(r[1]).filter(|v| v.is_finite())) {
            ecb.push((d, v));
        }
    });
    ecb.sort_by_key(|x| x.0);
    ecb.dedup_by_key(|x| x.0);

    // 3. Raw prices for the 15 needed assets (retaining only rows with date <= max_day)
    let wanted: HashSet<&str> = ASSETS.iter().copied().collect();
    let mut raw: HashMap<String, Vec<(i32, f64, String)>> = HashMap::new();
    let pr = SerializedFileReader::new(File::open(PRICES).expect("open prices_daily.parquet")).unwrap();
    pq::rows(&pr, &["date", "etf_id", "adjusted_close", "currency"], |r| {
        let Some(id) = pq::s(r[1]).filter(|s| wanted.contains(s)) else { return };
        let (Some(d), Some(a), Some(c)) = (
            day_ns(r[0]).filter(|&d| d <= max_day),
            pq::x(r[2]).filter(|v| v.is_finite() && *v > 0.0),
            pq::s(r[3]),
        ) else {
            return;
        };
        raw.entry(id.to_string()).or_default().push((d, a, c.to_string()));
    });

    let (mut fx_exact, mut fx_carry, mut fx_fail) = (0u64, 0u64, 0u64);
    let mut prices: HashMap<String, Series> = HashMap::new();
    for (id, mut pts) in raw {
        pts.sort_by_key(|x| x.0);
        pts.dedup_by_key(|x| x.0);
        let mut s = Vec::with_capacity(pts.len());
        for (d, a, c) in pts {
            match c.as_str() {
                "EUR" => s.push((d, a)),
                "USD" => match fx_at(&fx, d) {
                    Some((rate, 0)) => {
                        fx_exact += 1;
                        s.push((d, a * rate));
                    }
                    Some((rate, _)) => {
                        fx_carry += 1;
                        s.push((d, a * rate));
                    }
                    None => fx_fail += 1,
                },
                other => panic!("unexpected currency {other} for {id}"),
            }
        }
        prices.insert(id, s);
    }
    eprintln!("FX conversions (USD->EUR, <= {}): exact={fx_exact}, carry_1_5_bdays={fx_carry}, dropped_gap_gt_5={fx_fail}", pq::iso(max_day));

    // 4. VWRL.AS -> VWCE splice (exact benchmark_reference.py formula)
    let splice_day = pq::parse_day(VWCE_SPLICE).unwrap();
    let mut proxy: Series = Vec::new();
    let vr = SerializedFileReader::new(File::open(VWRL_PROXY).expect("open vwrl proxy")).unwrap();
    pq::rows(&vr, &["date", "adjusted_close"], |r| {
        if let (Some(d), Some(a)) = (day_ns(r[0]).filter(|&d| d <= max_day), pq::x(r[1]).filter(|v| v.is_finite() && *v > 0.0)) {
            proxy.push((d, a));
        }
    });
    proxy.sort_by_key(|x| x.0);
    proxy.dedup_by_key(|x| x.0);
    let own_vwce = prices.get("VWCE").expect("VWCE prices");
    let own_anchor = price_exact(own_vwce, splice_day);
    let proxy_anchor = price_exact(&proxy, splice_day);
    let factor = etf_audit::splice_factor(own_anchor, proxy_anchor).expect("valid VWCE splice anchors");
    let mut spliced: Series = proxy.into_iter().filter(|x| x.0 < splice_day).map(|(d, a)| (d, a * factor)).collect();
    spliced.extend(own_vwce.iter().copied().filter(|x| x.0 >= splice_day));
    prices.insert("VWCE_SPLICED".into(), spliced);

    // 5. PIT execution costs
    let mut costs: HashMap<String, Vec<(i32, f64)>> = HashMap::new();
    let cr = SerializedFileReader::new(File::open(COSTS).expect("open costs")).unwrap();
    pq::rows(&cr, &["instrument_id", "known_at", "round_trip_cost_bps"], |r| {
        let Some(id) = pq::s(r[0]).filter(|s| wanted.contains(s)) else { return };
        if let (Some(d), Some(bps)) = (pq::s(r[1]).and_then(pq::parse_day).filter(|&d| d <= max_day), pq::x(r[2]).filter(|v| v.is_finite() && *v >= 0.0)) {
            costs.entry(id.to_string()).or_default().push((d, bps));
        }
    });
    for v in costs.values_mut() {
        v.sort_by_key(|x| x.0);
        v.dedup_by_key(|x| x.0);
    }
    if let Some(vc) = costs.get("VWCE").cloned() {
        costs.insert("VWCE_SPLICED".into(), vc);
    }
    (prices, ecb, costs)
}

fn cost_at(costs: &HashMap<String, Vec<(i32, f64)>>, id: &str, t: i32) -> (f64, bool) {
    let v = costs.get(id).unwrap_or_else(|| panic!("no costs for {id}"));
    match v.binary_search_by_key(&t, |x| x.0) {
        Ok(i) => (v[i].1, false),
        Err(0) => (v[0].1, true), // fallback to earliest known cost (logged)
        Err(i) => (v[i - 1].1, false),
    }
}

fn build_calendar(prices: &HashMap<String, Series>, six_cal: bool) -> Vec<i32> {
    let vusa = &prices["VUSA"];
    let vwce = &prices["VWCE_SPLICED"];
    let iwda = &prices["IWDA.L"];
    let xeon: HashSet<i32> = prices["XEON.DE"].iter().map(|x| x.0).collect();
    let itps: Option<HashSet<i32>> = six_cal.then(|| prices["ITPS.SW"].iter().map(|x| x.0).collect());
    let csemas: Option<HashSet<i32>> = six_cal.then(|| prices["CSEMAS.SW"].iter().map(|x| x.0).collect());
    let vusa_first = vusa[0].0;
    let vwce_first = vwce[0].0;
    let vwce_set: HashSet<i32> = vwce.iter().map(|x| x.0).collect();
    let ok_six = |d: i32| itps.as_ref().is_none_or(|s| s.contains(&d)) && csemas.as_ref().is_none_or(|s| s.contains(&d));
    let mut cal: Vec<i32> = iwda.iter().map(|x| x.0).filter(|&d| d < vusa_first && xeon.contains(&d)).collect();
    for &(d, _) in vusa {
        if xeon.contains(&d) && (d < vwce_first || vwce_set.contains(&d)) && ok_six(d) {
            cal.push(d);
        }
    }
    cal.sort();
    cal.dedup();
    cal
}

fn load_trials() -> Vec<Trial> {
    grade::csv("trial_registry.csv")
        .into_iter()
        .map(|r| Trial {
            id: r["trial_id"].clone(),
            family: r["family"].clone(),
            is_baseline: r["is_baseline"] == "true",
            universe: r["universe"].clone(),
            assets: r["assets"].split('|').map(str::to_string).collect(),
            cash: r["cash_asset"].clone(),
            rule: r["rule"].clone(),
            lookback: r["lookback_d"].parse().unwrap(),
            skip: r["skip_d"].parse().unwrap(),
            top_k: r["top_k"].parse().unwrap(),
        })
        .collect()
}

pub(crate) fn max_dd(rets: &[f64]) -> f64 {
    let (mut eq, mut peak, mut dd) = (1.0f64, 1.0f64, 0.0f64);
    for &r in rets {
        eq *= 1.0 + r;
        if eq > peak {
            peak = eq;
        }
        let cur = eq / peak - 1.0;
        if cur < dd {
            dd = cur;
        }
    }
    dd
}

pub(crate) fn cagr(rets: &[f64]) -> f64 {
    if rets.is_empty() {
        return f64::NAN;
    }
    let g: f64 = rets.iter().map(|r| 1.0 + r).product();
    if g <= 0.0 { f64::NAN } else { g.powf(12.0 / rets.len() as f64) - 1.0 }
}

pub(crate) fn select_windows(cal: &[i32], min_entry: i32, max_exit: i32) -> Vec<(i32, i32, i32)> {
    let mut decisions: Vec<(i32, i32)> = Vec::new();
    for k in 0..cal.len().saturating_sub(1) {
        let m0 = (pq::civil(cal[k]).0, pq::civil(cal[k]).1);
        let m1 = (pq::civil(cal[k + 1]).0, pq::civil(cal[k + 1]).1);
        if m0 != m1 {
            decisions.push((cal[k], cal[k + 1]));
        }
    }
    decisions
        .windows(2)
        .filter(|w| w[0].1 >= min_entry && w[1].1 <= max_exit)
        .map(|w| (w[0].0, w[0].1, w[1].1))
        .collect()
}

pub fn run(include_outer: bool, six_cal: bool) {
    let dev_end = pq::parse_day(DEV_END).unwrap();
    let outer_start = pq::parse_day(OUTER_START).unwrap();
    let outer_end = pq::parse_day(OUTER_END).unwrap();
    let max_day = if include_outer { outer_end } else { dev_end };
    let (prices, ecb, costs) = load_data(max_day);
    let trials = load_trials();
    match (include_outer, six_cal) {
        (false, false) => run_slice("stage3_dev", i32::MIN, dev_end, &prices, &ecb, &costs, &trials, false, true),
        (false, true) => run_slice("stage4b_six_dev", i32::MIN, dev_end, &prices, &ecb, &costs, &trials, true, false),
        (true, false) => run_slice("stage4_outer", outer_start, outer_end, &prices, &ecb, &costs, &trials, false, true),
        (true, true) => {
            run_slice("stage4b_six_dev", i32::MIN, dev_end, &prices, &ecb, &costs, &trials, true, false);
            run_slice("stage4b_six_outer", outer_start, outer_end, &prices, &ecb, &costs, &trials, true, false);
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn run_slice(
    prefix: &str,
    min_entry: i32,
    max_exit: i32,
    prices: &HashMap<String, Series>,
    ecb: &[(i32, f64)],
    costs: &HashMap<String, Vec<(i32, f64)>>,
    trials: &[Trial],
    six_cal: bool,
    write_monthly: bool,
) {
    let cal = build_calendar(prices, six_cal);
    let windows = select_windows(&cal, min_entry, max_exit);
    eprintln!(
        "{prefix} windows: {} ({} -> {})",
        windows.len(),
        pq::iso(windows.first().unwrap().1),
        pq::iso(windows.last().unwrap().2)
    );

    let by_id: HashMap<String, Trial> = trials.iter().map(|t| (t.id.clone(), t.clone())).collect();

    let mut all_obs: HashMap<String, Vec<MonthObs>> = HashMap::new();
    let mut missing_counts: HashMap<String, (u64, u64)> = HashMap::new(); // (missing, total_after_start)
    let mut cost_fb: HashMap<String, u64> = HashMap::new();
    let mut parity_errs: HashMap<String, f64> = HashMap::new();

    for tr in trials {
        let mut obs = Vec::new();
        let mut w_prev = Weights::new();
        let mut started = false;
        let mut consecutive = false;
        let (mut miss, mut elig_total, mut fb) = (0u64, 0u64, 0u64);
        for &(t, entry, exit) in &windows {
            let w_opt = if tr.rule == "buy_and_hold" && started && consecutive {
                Some(w_prev.clone())
            } else {
                target_weights(tr, t, prices, &by_id)
            };
            let Some(w_new) = w_opt else {
                if started {
                    miss += 1;
                    elig_total += 1;
                    consecutive = false;
                }
                continue;
            };
            let prev_for_turn = if consecutive { w_prev.clone() } else { Weights::new() };
            let mut pe = HashMap::new();
            let mut px = HashMap::new();
            let mut rt = HashMap::new();
            let mut ok = true;
            let mut fb_step = 0u64;
            for k in w_new.keys().chain(prev_for_turn.keys()) {
                if !pe.contains_key(k.as_str()) {
                    let Some(s) = prices.get(k) else { ok = false; break; };
                    let Some(a) = price_exact(s, entry) else { ok = false; break; };
                    pe.insert(k.as_str(), a);
                    if w_new.get(k).copied().unwrap_or(0.0) > 0.0 {
                        let Some(b) = price_exact(s, exit) else { ok = false; break; };
                        px.insert(k.as_str(), b);
                    }
                    let (bps, is_fb) = cost_at(costs, k, t);
                    rt.insert(k.as_str(), bps);
                    fb_step += is_fb as u64;
                }
            }
            let r_ecb = ecb_return(ecb, entry, exit);
            if !ok || r_ecb.is_none() {
                if started {
                    miss += 1;
                    elig_total += 1;
                    consecutive = false;
                }
                continue;
            }
            let r_ecb = r_ecb.unwrap();
            let Some((to, c_pit, r_gross, r_pit, w_end)) = step_portfolio(&prev_for_turn, &w_new, &pe, &px, &rt) else {
                if started {
                    miss += 1;
                    elig_total += 1;
                    consecutive = false;
                }
                continue;
            };
            // ECB-cash sensitivity: swap XEON.DE return with ECB ACT/360 and 0 cost on XEON.DE leg.
            let mut r_gross_ecb = 0.0;
            for (k, &wn) in &w_new {
                if wn <= 0.0 { continue; }
                r_gross_ecb += wn * if k == &tr.cash { r_ecb } else { px[k.as_str()] / pe[k.as_str()] - 1.0 };
            }
            let mut c_no_cash = 0.0;
            let mut all_k: BTreeSet<&str> = prev_for_turn.keys().map(String::as_str).collect();
            all_k.extend(w_new.keys().map(String::as_str));
            for k in all_k {
                if k == tr.cash.as_str() {
                    continue;
                }
                let dw = (w_new.get(k).copied().unwrap_or(0.0) - prev_for_turn.get(k).copied().unwrap_or(0.0)).abs();
                c_no_cash += dw * rt[k] / 20_000.0;
            }
            let r_ecb_cash = (1.0 + r_gross_ecb) * (1.0 - c_no_cash) - 1.0;

            started = true;
            consecutive = true;
            elig_total += 1;
            fb += fb_step;
            w_prev = w_end;
            obs.push(MonthObs {
                decision: t,
                entry,
                exit,
                r_gross,
                r_pit,
                r_2x: (1.0 + r_gross) * (1.0 - 2.0 * c_pit) - 1.0,
                r_10: (1.0 + r_gross) * (1.0 - to * 10.0 / 10_000.0) - 1.0,
                r_20: (1.0 + r_gross) * (1.0 - to * 20.0 / 10_000.0) - 1.0,
                r_40: (1.0 + r_gross) * (1.0 - to * 40.0 / 10_000.0) - 1.0,
                r_ecb_cash,
                turnover: if obs.is_empty() { 0.0 } else { to },
                r_ecb,
            });
        }
        if tr.rule == "buy_and_hold" && !obs.is_empty() && miss == 0 {
            let s = &prices[&tr.assets[0]];
            let direct = price_exact(s, obs.last().unwrap().exit).unwrap() / price_exact(s, obs[0].entry).unwrap();
            let chained: f64 = obs.iter().map(|o| 1.0 + o.r_gross).product();
            let err = (chained - direct).abs();
            assert!(err < 1e-12, "{} parity failed: err={err}", tr.id);
            parity_errs.insert(tr.id.clone(), err);
        }
        missing_counts.insert(tr.id.clone(), (miss, elig_total));
        cost_fb.insert(tr.id.clone(), fb);
        all_obs.insert(tr.id.clone(), obs);
    }

    // Benchmark maps keyed by exit day (net-of-entry B01/B02? Use gross benchmark buy-and-hold, matching standard practice).
    let b_vusa: HashMap<i32, f64> = all_obs["B01"].iter().map(|o| (o.exit, o.r_gross)).collect();
    let b_vwce: HashMap<i32, f64> = all_obs["B02"].iter().map(|o| (o.exit, o.r_gross)).collect();

    // Compute per-trial summary metrics and collect monthly Sharpe for DSR cross-trial variance.
    let mut sr_m_abs_active = Vec::new();
    let mut sr_m_vusa_active = Vec::new();
    let mut sr_m_vwce_active = Vec::new();
    let active_ids: Vec<&str> = trials.iter().filter(|t| !t.is_baseline).map(|t| t.id.as_str()).collect();
    for &id in &active_ids {
        let obs = &all_obs[id];
        if obs.len() >= 12 {
            let rx: Vec<f64> = obs.iter().map(|o| o.r_pit - o.r_ecb).collect();
            let s = etf_infer::std_sample(&rx);
            if s.is_finite() && s > 1e-12 {
                sr_m_abs_active.push(etf_infer::mean(&rx) / s);
            }
            let ex_s: Vec<f64> = obs.iter().filter_map(|o| b_vusa.get(&o.exit).map(|b| (1.0 + o.r_pit).ln() - (1.0 + b).ln())).collect();
            let ss = etf_infer::std_sample(&ex_s);
            if ex_s.len() >= 12 && ss.is_finite() && ss > 1e-12 {
                sr_m_vusa_active.push(etf_infer::mean(&ex_s) / ss);
            }
            let ex_w: Vec<f64> = obs.iter().filter_map(|o| b_vwce.get(&o.exit).map(|b| (1.0 + o.r_pit).ln() - (1.0 + b).ln())).collect();
            let sw = etf_infer::std_sample(&ex_w);
            if ex_w.len() >= 12 && sw.is_finite() && sw > 1e-12 {
                sr_m_vwce_active.push(etf_infer::mean(&ex_w) / sw);
            }
        }
    }
    let var_of = |v: &[f64]| {
        let s = etf_infer::std_sample(v);
        if s.is_finite() { s * s } else { 0.0 }
    };
    let (var_abs, var_s, var_w) = (var_of(&sr_m_abs_active), var_of(&sr_m_vusa_active), var_of(&sr_m_vwce_active));
    let n_active = active_ids.len();

    // Aligned multiple-testing cohorts (only active trials with complete coverage over the cohort window).
    let all_u: &[&str] = &["U0_BENCH", "U1_EUR", "U2_MULTI", "U3_FACTOR"];
    let core_u: &[&str] = &["U0_BENCH", "U1_EUR", "U2_MULTI"];
    let cohort_defs: Vec<(&str, i32, &[&str])> = if min_entry > i32::MIN {
        vec![("outer_all_2020_2026", min_entry, all_u)]
    } else {
        vec![
            ("all_common_2015_2019", pq::parse_day("2015-12-01").unwrap(), all_u),
            ("core_2014_2019", pq::parse_day("2014-08-01").unwrap(), core_u),
        ]
    };
    let mut rw_vusa_map: HashMap<String, (f64, f64, &str)> = HashMap::new();
    let mut rw_vwce_map: HashMap<String, (f64, f64, &str)> = HashMap::new();
    let mut coh_out = BufWriter::new(File::create(out_dir().join(format!("{prefix}_cohorts.csv"))).unwrap());
    writeln!(coh_out, "cohort,benchmark,start_exit,end_exit,months,n_trials,p_spa,p_rw_best,best_trial,pbo_cscv_s8_p1").unwrap();
    for (cname, min_exit, univs) in cohort_defs {
        let c_dates: Vec<i32> = all_obs["B02"].iter().map(|o| o.exit).filter(|&d| d >= min_exit && b_vusa.contains_key(&d)).collect();
        let mut members: Vec<&str> = Vec::new();
        for tr in trials {
            if tr.is_baseline || !univs.contains(&tr.universe.as_str()) {
                continue;
            }
            let by_d: HashSet<i32> = all_obs[&tr.id].iter().map(|o| o.exit).collect();
            if c_dates.iter().all(|d| by_d.contains(d)) {
                members.push(tr.id.as_str());
            }
        }
        if members.len() < 2 || c_dates.len() < 12 {
            continue;
        }
        for (bname, bmap, out_map, seed_off) in [("VUSA", &b_vusa, &mut rw_vusa_map, 1u64), ("VWCE", &b_vwce, &mut rw_vwce_map, 2u64)] {
            let cols: Vec<Vec<f64>> = members
                .iter()
                .map(|&id| {
                    let m: HashMap<i32, f64> = all_obs[id].iter().map(|o| (o.exit, o.r_pit)).collect();
                    c_dates.iter().map(|d| (1.0 + m[d]).ln() - (1.0 + bmap[d]).ln()).collect()
                })
                .collect();
            let refs: Vec<&[f64]> = cols.iter().map(Vec::as_slice).collect();
            let (rw, spa) = etf_infer::romano_wolf_spa(&refs, BLOCK_MAIN, BOOT, SEED + seed_off + cname.len() as u64);
            let pbo = etf_infer::pbo_cscv(&refs, 8, 1);
            let (best_i, best_rw) = rw.iter().copied().enumerate().min_by(|a, b| a.1.total_cmp(&b.1)).unwrap();
            writeln!(
                coh_out,
                "{cname},{bname},{},{},{},{},{},{},{},{}",
                pq::iso(c_dates[0]), pq::iso(*c_dates.last().unwrap()), c_dates.len(), members.len(),
                fmt_f(spa, 5), fmt_f(best_rw, 5), members[best_i], fmt_f(pbo, 4)
            )
            .unwrap();
            for (i, &id) in members.iter().enumerate() {
                out_map.entry(id.to_string()).or_insert((rw[i], spa, cname));
            }
        }
    }

    // Write results, inference, and optional monthly CSVs.
    let mut res = BufWriter::new(File::create(out_dir().join(format!("{prefix}_results.csv"))).unwrap());
    writeln!(
        res,
        "trial_id,family,is_baseline,universe,months,missing_windows,missing_pct,first_entry,last_exit,\
cagr_gross,cagr_pit,cagr_2x,cagr_10bps,cagr_20bps,cagr_40bps,cagr_ecb_cash,vol_ann,sharpe_pit,sortino_pit,\
max_dd_pit,calmar_pit,turnover_ann,mean_log_ex_vusa_ann,mean_log_ex_vwce_ann,n_ex_vusa,n_ex_vwce,cost_fallbacks,parity_err"
    )
    .unwrap();
    let mut inf = BufWriter::new(File::create(out_dir().join(format!("{prefix}_inference.csv"))).unwrap());
    writeln!(
        inf,
        "trial_id,n_vusa,p_cbb_vusa,lcb95_vusa_ann,n_vwce,p_cbb_vwce,lcb95_vwce_ann,p_joint_ex,\
sr_diff_vusa,p_sr_vusa,sr_diff_vwce,p_sr_vwce,p_joint_sr,p_rw_vusa,p_rw_vwce,p_spa_vusa,p_spa_vwce,\
dsr_abs,dsr_vusa,dsr_vwce,p95_rel_loss,p95_ucb99,es95_rel_loss,cohort"
    )
    .unwrap();
    let mut mon = write_monthly.then(|| {
        let mut w = BufWriter::new(File::create(out_dir().join(format!("{prefix}_monthly.csv"))).unwrap());
        writeln!(w, "trial_id,decision_date,entry_date,exit_date,r_gross,r_net_pit,turnover,r_vusa,r_vwce,r_ecb").unwrap();
        w
    });

    for (ti, tr) in trials.iter().enumerate() {
        let obs = &all_obs[&tr.id];
        let (miss, elig) = missing_counts[&tr.id];
        let mpct = if elig > 0 { 100.0 * miss as f64 / elig as f64 } else { 100.0 };
        let r_gross: Vec<f64> = obs.iter().map(|o| o.r_gross).collect();
        let r_pit: Vec<f64> = obs.iter().map(|o| o.r_pit).collect();
        let r_2x: Vec<f64> = obs.iter().map(|o| o.r_2x).collect();
        let r_10: Vec<f64> = obs.iter().map(|o| o.r_10).collect();
        let r_20: Vec<f64> = obs.iter().map(|o| o.r_20).collect();
        let r_40: Vec<f64> = obs.iter().map(|o| o.r_40).collect();
        let r_ec: Vec<f64> = obs.iter().map(|o| o.r_ecb_cash).collect();
        let rx: Vec<f64> = obs.iter().map(|o| o.r_pit - o.r_ecb).collect();
        let cg_pit = cagr(&r_pit);
        let vol = etf_infer::std_sample(&r_pit) * 12f64.sqrt();
        let sr_m = if etf_infer::std_sample(&rx) > 1e-12 { etf_infer::mean(&rx) / etf_infer::std_sample(&rx) } else { f64::NAN };
        let sharpe = sr_m * 12f64.sqrt();
        let down = (rx.iter().map(|&v| v.min(0.0).powi(2)).sum::<f64>() / rx.len().max(1) as f64).sqrt();
        let sortino = if down > 1e-12 { etf_infer::mean(&rx) / down * 12f64.sqrt() } else { f64::NAN };
        let dd = max_dd(&r_pit);
        let calmar = if dd < -1e-12 { cg_pit / -dd } else { f64::NAN };
        let to_ann = if obs.len() > 1 { obs[1..].iter().map(|o| o.turnover).sum::<f64>() / (obs.len() - 1) as f64 * 12.0 } else { 0.0 };

        let ex_vusa: Vec<f64> = obs.iter().filter_map(|o| b_vusa.get(&o.exit).map(|b| (1.0 + o.r_pit).ln() - (1.0 + b).ln())).collect();
        let ex_vwce: Vec<f64> = obs.iter().filter_map(|o| b_vwce.get(&o.exit).map(|b| (1.0 + o.r_pit).ln() - (1.0 + b).ln())).collect();
        let mex_s = if ex_vusa.is_empty() { f64::NAN } else { etf_infer::mean(&ex_vusa) * 12.0 };
        let mex_w = if ex_vwce.is_empty() { f64::NAN } else { etf_infer::mean(&ex_vwce) * 12.0 };
        let (fe, lx) = if obs.is_empty() {
            (String::new(), String::new())
        } else {
            (pq::iso(obs[0].entry), pq::iso(obs.last().unwrap().exit))
        };
        let pe_str = parity_errs.get(&tr.id).map_or(String::new(), |e| format!("{e:.2e}"));
        writeln!(
            res,
            "{},{},{},{},{},{miss},{mpct:.2},{fe},{lx},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{pe_str}",
            tr.id, tr.family, tr.is_baseline, tr.universe, obs.len(),
            fmt_f(cagr(&r_gross), 5), fmt_f(cg_pit, 5), fmt_f(cagr(&r_2x), 5), fmt_f(cagr(&r_10), 5),
            fmt_f(cagr(&r_20), 5), fmt_f(cagr(&r_40), 5), fmt_f(cagr(&r_ec), 5),
            fmt_f(vol, 5), fmt_f(sharpe, 4), fmt_f(sortino, 4), fmt_f(dd, 5), fmt_f(calmar, 4), fmt_f(to_ann, 4),
            fmt_f(mex_s, 5), fmt_f(mex_w, 5), ex_vusa.len(), ex_vwce.len(), cost_fb[&tr.id]
        )
        .unwrap();

        let seed_t = SEED ^ ((ti as u64 + 1) * 0x9E37_79B9_7F4A_7C15);
        let (ps, ls) = etf_infer::cbb_mean(&ex_vusa, BLOCK_MAIN, BOOT, seed_t + 10);
        let (pw, lw) = etf_infer::cbb_mean(&ex_vwce, BLOCK_MAIN, BOOT, seed_t + 20);
        let pj_ex = if ps.is_finite() && pw.is_finite() { ps.max(pw) } else { f64::NAN };

        let (rxp_s, rxb_s): (Vec<f64>, Vec<f64>) = obs.iter().filter_map(|o| b_vusa.get(&o.exit).map(|b| (o.r_pit - o.r_ecb, b - o.r_ecb))).unzip();
        let (rxp_w, rxb_w): (Vec<f64>, Vec<f64>) = obs.iter().filter_map(|o| b_vwce.get(&o.exit).map(|b| (o.r_pit - o.r_ecb, b - o.r_ecb))).unzip();
        let (srd_s, psr_s) = etf_infer::cbb_sharpe_diff(&rxp_s, &rxb_s, BLOCK_MAIN, BOOT, seed_t + 30);
        let (srd_w, psr_w) = etf_infer::cbb_sharpe_diff(&rxp_w, &rxb_w, BLOCK_MAIN, BOOT, seed_t + 40);
        let pj_sr = if psr_s.is_finite() && psr_w.is_finite() { psr_s.max(psr_w) } else { f64::NAN };

        let (sk_a, ku_a) = etf_infer::skew_kurt(&rx);
        let dsr_a = etf_infer::dsr(sr_m, rx.len(), sk_a, ku_a, n_active, var_abs);
        let (sk_s, ku_s) = etf_infer::skew_kurt(&ex_vusa);
        let srm_s = if etf_infer::std_sample(&ex_vusa) > 1e-12 { etf_infer::mean(&ex_vusa) / etf_infer::std_sample(&ex_vusa) } else { f64::NAN };
        let dsr_s = etf_infer::dsr(srm_s, ex_vusa.len(), sk_s, ku_s, n_active, var_s);
        let (sk_w, ku_w) = etf_infer::skew_kurt(&ex_vwce);
        let srm_w = if etf_infer::std_sample(&ex_vwce) > 1e-12 { etf_infer::mean(&ex_vwce) / etf_infer::std_sample(&ex_vwce) } else { f64::NAN };
        let dsr_w = etf_infer::dsr(srm_w, ex_vwce.len(), sk_w, ku_w, n_active, var_w);

        let mut lp = Vec::new();
        let mut ls_v = Vec::new();
        let mut lw_v = Vec::new();
        for o in obs {
            if let (Some(bs), Some(bw)) = (b_vusa.get(&o.exit), b_vwce.get(&o.exit)) {
                lp.push((1.0 + o.r_pit).ln());
                ls_v.push((1.0 + bs).ln());
                lw_v.push((1.0 + bw).ln());
            }
        }
        let [p95, ucb99, es95] = etf_infer::tail_p95(&lp, &ls_v, &lw_v, BLOCK_TAIL, BOOT, seed_t + 50);
        let (rws, spas, coh) = rw_vusa_map.get(&tr.id).copied().unwrap_or((f64::NAN, f64::NAN, ""));
        let (rww, spaw, _) = rw_vwce_map.get(&tr.id).copied().unwrap_or((f64::NAN, f64::NAN, ""));
        writeln!(
            inf,
            "{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{coh}",
            tr.id, ex_vusa.len(), fmt_f(ps, 5), fmt_f(ls * 12.0, 5), ex_vwce.len(), fmt_f(pw, 5), fmt_f(lw * 12.0, 5),
            fmt_f(pj_ex, 5), fmt_f(srd_s, 4), fmt_f(psr_s, 5), fmt_f(srd_w, 4), fmt_f(psr_w, 5), fmt_f(pj_sr, 5),
            fmt_f(rws, 5), fmt_f(rww, 5), fmt_f(spas, 5), fmt_f(spaw, 5),
            fmt_f(dsr_a, 4), fmt_f(dsr_s, 4), fmt_f(dsr_w, 4), fmt_f(p95, 5), fmt_f(ucb99, 5), fmt_f(es95, 5)
        )
        .unwrap();

        if let Some(mon_w) = mon.as_mut() {
            for o in obs {
                let rv = b_vusa.get(&o.exit).copied().unwrap_or(f64::NAN);
                let rwv = b_vwce.get(&o.exit).copied().unwrap_or(f64::NAN);
                writeln!(
                    mon_w,
                    "{},{},{},{},{},{},{},{},{},{}",
                    tr.id, pq::iso(o.decision), pq::iso(o.entry), pq::iso(o.exit),
                    fmt_f(o.r_gross, 8), fmt_f(o.r_pit, 8), fmt_f(o.turnover, 6), fmt_f(rv, 8), fmt_f(rwv, 8), fmt_f(o.r_ecb, 8)
                )
                .unwrap();
            }
        }
    }
    eprintln!("{prefix} complete: {} trials written (parity B01={:?}, B02={:?})", trials.len(), parity_errs.get("B01"), parity_errs.get("B02"));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn synthetic_three_asset_drift_turnover_and_costs() {
        let mut w_prev = Weights::new();
        w_prev.insert("A".into(), 2.0 / 3.0);
        w_prev.insert("B".into(), 1.0 / 3.0);
        let mut w_new = Weights::new();
        w_new.insert("A".into(), 0.5);
        w_new.insert("C".into(), 0.5);
        let pe = HashMap::from([("A", 100.0), ("B", 100.0), ("C", 200.0)]);
        let px = HashMap::from([("A", 120.0), ("B", 90.0), ("C", 220.0)]);
        let rt = HashMap::from([("A", 20.0), ("B", 40.0), ("C", 60.0)]);
        let (to, c_pit, r_gross, r_pit, w_end) = step_portfolio(&w_prev, &w_new, &pe, &px, &rt).unwrap();
        let exp_c = ((1.0 / 6.0) * 20.0 + (1.0 / 3.0) * 40.0 + 0.5 * 60.0) / 20_000.0;
        let exp_g = 0.5 * 1.2 + 0.5 * 1.1; // 1.15
        assert!((to - 0.5).abs() < 1e-12);
        assert!((c_pit - exp_c).abs() < 1e-12);
        assert!((r_gross - (exp_g - 1.0)).abs() < 1e-12);
        assert!((r_pit - (exp_g * (1.0 - exp_c) - 1.0)).abs() < 1e-12);
        assert!((w_end["A"] - 0.6 / 1.15).abs() < 1e-12);
        assert!((w_end["C"] - 0.55 / 1.15).abs() < 1e-12);
    }

    #[test]
    fn fx_lookup_respects_five_business_day_cap() {
        let fri = pq::days_from_civil(2024, 1, 5); // Friday
        let mon = pq::days_from_civil(2024, 1, 8); // Monday (1 bday)
        let next_fri = pq::days_from_civil(2024, 1, 12); // Friday (5 bdays)
        let next_mon = pq::days_from_civil(2024, 1, 15); // Monday (6 bdays)
        let fx = vec![(fri, 0.90)];
        assert_eq!(fx_at(&fx, fri), Some((0.90, 0)));
        assert_eq!(fx_at(&fx, mon), Some((0.90, 1)));
        assert_eq!(fx_at(&fx, next_fri), Some((0.90, 5)));
        assert_eq!(fx_at(&fx, next_mon), None);
    }

    #[test]
    fn ecb_cash_return_matches_act360_and_rejects_large_gap() {
        let d0 = pq::days_from_civil(2024, 1, 1);
        let ecb: Vec<(i32, f64)> = (0..=15).map(|k| (d0 + k, 3.60)).collect();
        let r = ecb_return(&ecb, d0, d0 + 10).unwrap();
        let exp = (1.0 + 3.60 / 100.0 / 360.0f64).powi(10) - 1.0;
        assert!((r - exp).abs() < 1e-14);
        let gapped = vec![(d0, 3.60), (d0 + 7, 3.60)];
        assert_eq!(ecb_return(&gapped, d0, d0 + 5), None);
    }

    #[test]
    fn dual_momentum_and_vol_target_rules() {
        let w = dual_mom_weights(&[("B", 0.05), ("A", 0.05), ("C", -0.02)], 0.01, 3, "CASH", true);
        assert!((w["A"] - 1.0 / 3.0).abs() < 1e-12);
        assert!((w["B"] - 1.0 / 3.0).abs() < 1e-12);
        assert!((w["CASH"] - 1.0 / 3.0).abs() < 1e-12);
        let w2 = dual_mom_weights(&[("B", 0.05), ("A", 0.05)], 0.01, 1, "CASH", true);
        assert_eq!(w2.get("A"), Some(&1.0)); // ascending tie-break
        let vt = vol_target_weights("X", "CASH", 0.05, 0.10);
        assert_eq!(vt.get("X"), Some(&1.0)); // capped at 1.0, no leverage
        assert!(!vt.contains_key("CASH"));
    }

    #[test]
    fn lookback_staleness_rejects_long_gap() {
        let d0 = pq::days_from_civil(2024, 1, 1); // Monday
        let s = vec![(d0, 100.0), (d0 + 14, 110.0)]; // 10 weekdays for lookback=1 -> stale
        assert_eq!(lookback_ret(&s, d0 + 14, 1, 0), None);
        let s2 = vec![(d0, 100.0), (d0 + 1, 110.0)];
        assert!((lookback_ret(&s2, d0 + 1, 1, 0).unwrap() - 0.10).abs() < 1e-12);
    }

    #[test]
    fn calendar_intersects_xeon_for_xetra_euronext_alignment() {
        let d28 = pq::days_from_civil(2018, 12, 28);
        let d31 = pq::days_from_civil(2018, 12, 31); // XETRA closed, Euronext open
        let d02 = pq::days_from_civil(2019, 1, 2);
        let prices = HashMap::from([
            ("VUSA".into(), vec![(d28, 1.0), (d31, 1.0), (d02, 1.0)]),
            ("VWCE_SPLICED".into(), vec![(d28, 1.0), (d31, 1.0), (d02, 1.0)]),
            ("IWDA.L".into(), vec![(d28, 1.0), (d02, 1.0)]),
            ("XEON.DE".into(), vec![(d28, 1.0), (d02, 1.0)]),
        ]);
        assert_eq!(build_calendar(&prices, false), vec![d28, d02]);
    }

    #[test]
    fn calendar_six_mode_excludes_swiss_holiday() {
        let j31 = pq::days_from_civil(2019, 7, 31);
        let a01 = pq::days_from_civil(2019, 8, 1); // Swiss National Day (SIX closed)
        let a02 = pq::days_from_civil(2019, 8, 2);
        let prices = HashMap::from([
            ("VUSA".into(), vec![(j31, 1.0), (a01, 1.0), (a02, 1.0)]),
            ("VWCE_SPLICED".into(), vec![(j31, 1.0), (a01, 1.0), (a02, 1.0)]),
            ("IWDA.L".into(), vec![(j31, 1.0), (a02, 1.0)]),
            ("XEON.DE".into(), vec![(j31, 1.0), (a01, 1.0), (a02, 1.0)]),
            ("ITPS.SW".into(), vec![(j31, 1.0), (a02, 1.0)]),
            ("CSEMAS.SW".into(), vec![(j31, 1.0), (a01, 1.0), (a02, 1.0)]),
        ]);
        assert_eq!(build_calendar(&prices, false), vec![j31, a01, a02]);
        assert_eq!(build_calendar(&prices, true), vec![j31, a02]);
    }

    #[test]
    fn outer_windows_exclude_dec_2019_bridge() {
        let cal = vec![
            pq::days_from_civil(2019, 10, 31),
            pq::days_from_civil(2019, 11, 1),
            pq::days_from_civil(2019, 11, 29),
            pq::days_from_civil(2019, 12, 2),
            pq::days_from_civil(2019, 12, 30),
            pq::days_from_civil(2020, 1, 2),
            pq::days_from_civil(2020, 1, 31),
            pq::days_from_civil(2020, 2, 3),
        ];
        let dev = select_windows(&cal, i32::MIN, pq::parse_day(DEV_END).unwrap());
        let outer = select_windows(&cal, pq::parse_day(OUTER_START).unwrap(), pq::parse_day(OUTER_END).unwrap());
        assert_eq!(dev.len(), 1);
        assert_eq!(pq::iso(dev[0].2), "2019-12-02");
        assert_eq!(outer.len(), 1);
        assert_eq!(pq::iso(outer[0].1), "2020-01-02");
        assert_eq!(pq::iso(outer[0].2), "2020-02-03");
    }
}

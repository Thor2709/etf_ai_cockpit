//! 20-year multi-asset & factor US-proxy backtest (`MACRO20_PLAN.md`, 2006-03 to 2026-11).
//! Reads `out/cache/macro20_prices.csv` (14 daily Yahoo adjusted closes) plus local `root-ae` FX & ECB rates.

use crate::etf_backtest::{
    cagr, dual_mom_weights, ecb_return, fmt_f, fx_at, lookback_ret, max_dd, price_exact, realized_vol, select_windows,
    sma_above, Series, Weights, BLOCK_MAIN, BLOCK_TAIL, BOOT, ECB, FX, SEED,
};
use crate::{etf_infer, out_dir, pq};
use parquet::file::reader::SerializedFileReader;
use std::collections::{BTreeSet, HashMap};
use std::fs::File;
use std::io::{BufRead, BufReader, BufWriter, Write};

const START: &str = "2006-03-01";
const END: &str = "2026-11-23";
const SPLIT: &str = "2016-01-01";
const CASH: &str = "CASH";

struct Strat {
    id: &'static str,
    family: &'static str,
    is_baseline: bool,
    rule: &'static str,
    label: &'static str,
}

const STRATS: [Strat; 20] = [
    Strat { id: "MB01", family: "baseline", is_baseline: true, rule: "spy", label: "SPY B&H (EUR)" },
    Strat { id: "MB02", family: "baseline", is_baseline: true, rule: "vt", label: "VT B&H (EUR)" },
    Strat { id: "MB03", family: "baseline", is_baseline: true, rule: "s60_40", label: "60/40 SPY+IEF" },
    Strat { id: "MS01", family: "static_ma", is_baseline: false, rule: "all_weather", label: "All-Weather" },
    Strat { id: "MS02", family: "static_ma", is_baseline: false, rule: "permanent", label: "Permanent Portfolio" },
    Strat { id: "MS03", family: "static_ma", is_baseline: false, rule: "golden_bfly", label: "Golden Butterfly" },
    Strat { id: "MS04", family: "static_ma", is_baseline: false, rule: "glob_60_40", label: "Global 60/40" },
    Strat { id: "MS05", family: "static_ma", is_baseline: false, rule: "glob_80_20_gld", label: "Global 80/20 Gold" },
    Strat { id: "MS06", family: "static_ma", is_baseline: false, rule: "spy_80_20_tlt", label: "80/20 SPY+TLT" },
    Strat { id: "MT01", family: "tactical_ma", is_baseline: false, rule: "gtaa5", label: "GTAA-5 SMA210" },
    Strat { id: "MT02", family: "tactical_ma", is_baseline: false, rule: "gtaa6", label: "GTAA-6 SMA210" },
    Strat { id: "MT03", family: "tactical_ma", is_baseline: false, rule: "gem", label: "Dual-Mom GEM+ 252d" },
    Strat { id: "MT04", family: "tactical_ma", is_baseline: false, rule: "dm_ma2", label: "Multi-Asset DM Top-2" },
    Strat { id: "MT05", family: "tactical_ma", is_baseline: false, rule: "inv_vol", label: "Multi-Asset Inv-Vol 126d" },
    Strat { id: "MT06", family: "tactical_ma", is_baseline: false, rule: "rp_10", label: "Inv-Vol 10% Vol-Target" },
    Strat { id: "MF01", family: "factor_bh", is_baseline: false, rule: "rsp", label: "RSP S&P 500 EW" },
    Strat { id: "MF02", family: "factor_bh", is_baseline: false, rule: "vbr", label: "VBR US Small-Cap Value" },
    Strat { id: "MF03", family: "factor_bh", is_baseline: false, rule: "spy_70_30_vbr", label: "70/30 SPY+VBR" },
    Strat { id: "MF04", family: "factor_bh", is_baseline: false, rule: "fac_ew3", label: "Factor EW-3 (MTUM/QUAL/VLUE)" },
    Strat { id: "MF05", family: "factor_bh", is_baseline: false, rule: "spy_50_50_fac", label: "50/50 SPY+Factor EW-3" },
];

#[derive(Clone, Copy)]
struct Obs {
    exit: i32,
    r0: f64,
    r10: f64,
    r20: f64,
    r40: f64,
    r60: f64,
    to: f64,
    r_ecb: f64,
}

fn fixed_w(pairs: &[(&str, f64)], t: i32, prices: &HashMap<String, Series>) -> Option<Weights> {
    let mut w = Weights::new();
    for &(k, v) in pairs {
        if k != CASH {
            price_exact(prices.get(k)?, t)?;
        }
        w.insert(k.to_string(), v);
    }
    Some(w)
}

pub(crate) fn gtaa_weights(assets: &[(&str, bool)]) -> Weights {
    let mut w = Weights::new();
    let slot = 1.0 / assets.len() as f64;
    for &(a, above) in assets {
        *w.entry(if above { a } else { CASH }.to_string()).or_default() += slot;
    }
    w
}

fn inv_vol_weights(assets: &[&str], t: i32, prices: &HashMap<String, Series>) -> Option<Weights> {
    let mut items = Vec::with_capacity(assets.len());
    let mut sum = 0.0;
    for &a in assets {
        let iv = 1.0 / realized_vol(prices.get(a)?, t, 126)?;
        sum += iv;
        items.push((a, iv));
    }
    let mut w = Weights::new();
    for (a, iv) in items {
        w.insert(a.to_string(), iv / sum);
    }
    Some(w)
}

fn port_vol_63(w: &Weights, t: i32, prices: &HashMap<String, Series>) -> Option<f64> {
    let spy = prices.get("SPY")?;
    let idx_t = spy.binary_search_by_key(&t, |x| x.0).ok()?;
    let idx_0 = idx_t.checked_sub(63)?;
    let mut rets = Vec::with_capacity(63);
    for k in (idx_0 + 1)..=idx_t {
        let (d0, d1) = (spy[k - 1].0, spy[k].0);
        let mut rp = 0.0;
        for (a, &wa) in w {
            if a == CASH || wa <= 0.0 {
                continue;
            }
            let s = prices.get(a)?;
            let p0 = price_exact(s, d0)?;
            let p1 = price_exact(s, d1)?;
            rp += wa * (p1 / p0 - 1.0);
        }
        rets.push(rp);
    }
    let sd = etf_infer::std_sample(&rets);
    (sd.is_finite() && sd > 0.0).then(|| sd * 252f64.sqrt())
}

fn cash_ret_252(t: i32, spy: &Series, ecb: &[(i32, f64)]) -> Option<f64> {
    let idx = spy.binary_search_by_key(&t, |x| x.0).ok()?;
    let d0 = spy[idx.checked_sub(252)?].0;
    ecb_return(ecb, d0, t)
}

fn target_w(rule: &str, t: i32, prices: &HashMap<String, Series>, ecb: &[(i32, f64)]) -> Option<Weights> {
    let ma8 = ["SPY", "EFA", "EEM", "TLT", "IEF", "TIP", "GLD", "DBC"];
    match rule {
        "spy" => fixed_w(&[("SPY", 1.0)], t, prices),
        "vt" => fixed_w(&[("VT", 1.0)], t, prices),
        "rsp" => fixed_w(&[("RSP", 1.0)], t, prices),
        "vbr" => fixed_w(&[("VBR", 1.0)], t, prices),
        "s60_40" => fixed_w(&[("SPY", 0.60), ("IEF", 0.40)], t, prices),
        "all_weather" => fixed_w(&[("SPY", 0.30), ("TLT", 0.40), ("IEF", 0.15), ("GLD", 0.075), ("DBC", 0.075)], t, prices),
        "permanent" => fixed_w(&[("SPY", 0.25), ("TLT", 0.25), ("GLD", 0.25), (CASH, 0.25)], t, prices),
        "golden_bfly" => fixed_w(&[("SPY", 0.20), ("VBR", 0.20), ("TLT", 0.20), ("IEF", 0.20), ("GLD", 0.20)], t, prices),
        "glob_60_40" => fixed_w(&[("SPY", 0.36), ("EFA", 0.18), ("EEM", 0.06), ("IEF", 0.40)], t, prices),
        "glob_80_20_gld" => fixed_w(&[("SPY", 0.48), ("EFA", 0.24), ("EEM", 0.08), ("GLD", 0.20)], t, prices),
        "spy_80_20_tlt" => fixed_w(&[("SPY", 0.80), ("TLT", 0.20)], t, prices),
        "spy_70_30_vbr" => fixed_w(&[("SPY", 0.70), ("VBR", 0.30)], t, prices),
        "fac_ew3" => fixed_w(&[("MTUM", 1.0 / 3.0), ("QUAL", 1.0 / 3.0), ("VLUE", 1.0 / 3.0)], t, prices),
        "spy_50_50_fac" => fixed_w(&[("SPY", 0.50), ("MTUM", 1.0 / 6.0), ("QUAL", 1.0 / 6.0), ("VLUE", 1.0 / 6.0)], t, prices),
        "gtaa5" => {
            let mut v = Vec::new();
            for a in ["SPY", "EFA", "IEF", "DBC", "GLD"] {
                v.push((a, sma_above(prices.get(a)?, t, 210)?));
            }
            Some(gtaa_weights(&v))
        }
        "gtaa6" => {
            let mut v = Vec::new();
            for a in ["SPY", "EFA", "EEM", "TLT", "GLD", "DBC"] {
                v.push((a, sma_above(prices.get(a)?, t, 210)?));
            }
            Some(gtaa_weights(&v))
        }
        "gem" => {
            let mut sc = Vec::new();
            for a in ["SPY", "EFA", "EEM"] {
                sc.push((a, lookback_ret(prices.get(a)?, t, 252, 0)?));
            }
            let rc = cash_ret_252(t, prices.get("SPY")?, ecb)?;
            Some(dual_mom_weights(&sc, rc, 1, "IEF", true))
        }
        "dm_ma2" => {
            let mut sc = Vec::new();
            for a in ["SPY", "EFA", "EEM", "TLT", "GLD", "DBC"] {
                sc.push((a, lookback_ret(prices.get(a)?, t, 252, 0)?));
            }
            let rc = cash_ret_252(t, prices.get("SPY")?, ecb)?;
            Some(dual_mom_weights(&sc, rc, 2, CASH, true))
        }
        "inv_vol" => inv_vol_weights(&ma8, t, prices),
        "rp_10" => {
            let base = inv_vol_weights(&ma8, t, prices)?;
            let pv = port_vol_63(&base, t, prices)?;
            let scale = (0.10 / pv).clamp(0.0, 1.0);
            let mut w = Weights::new();
            for (k, v) in base {
                if v * scale > 0.0 {
                    w.insert(k, v * scale);
                }
            }
            if 1.0 - scale > 0.0 {
                w.insert(CASH.into(), 1.0 - scale);
            }
            Some(w)
        }
        other => panic!("unknown macro20 rule {other}"),
    }
}

fn load_inputs(max_day: i32) -> (HashMap<String, Series>, Vec<(i32, f64)>) {
    let mut fx = Vec::new();
    let fxr = SerializedFileReader::new(File::open(FX).expect("open fx")).unwrap();
    pq::rows(&fxr, &["as_of_date", "pair", "rate"], |r| {
        if pq::s(r[1]) == Some("USD/EUR") {
            if let (Some(d), Some(v)) = (pq::day(r[0]).filter(|&d| d <= max_day), pq::x(r[2]).filter(|v| v.is_finite() && *v > 0.0)) {
                fx.push((d, v));
            }
        }
    });
    fx.sort_by_key(|x| x.0);
    fx.dedup_by_key(|x| x.0);

    let mut ecb = Vec::new();
    let er = SerializedFileReader::new(File::open(ECB).expect("open ecb")).unwrap();
    pq::rows(&er, &["rate_date", "rate_pct"], |r| {
        if let (Some(d), Some(v)) = (pq::day(r[0]).filter(|&d| d <= max_day), pq::x(r[1]).filter(|v| v.is_finite())) {
            ecb.push((d, v));
        }
    });
    ecb.sort_by_key(|x| x.0);
    ecb.dedup_by_key(|x| x.0);

    let path = out_dir().join("cache").join("macro20_prices.csv");
    let mut raw: HashMap<String, Vec<(i32, f64)>> = HashMap::new();
    for (i, line) in BufReader::new(File::open(&path).expect("open macro20_prices.csv")).lines().enumerate() {
        let line = line.unwrap();
        if i == 0 || line.trim().is_empty() {
            continue;
        }
        let mut p = line.split(',');
        let (Some(ds), Some(tk), Some(vs)) = (p.next(), p.next(), p.next()) else { continue };
        let (Some(d), Ok(v)) = (pq::parse_day(ds).filter(|&d| d <= max_day), vs.parse::<f64>()) else { continue };
        if v.is_finite() && v > 0.0 {
            raw.entry(tk.to_string()).or_default().push((d, v));
        }
    }
    let (mut ex, mut cy, mut dr) = (0u64, 0u64, 0u64);
    let mut prices = HashMap::new();
    for (tk, mut pts) in raw {
        pts.sort_by_key(|x| x.0);
        pts.dedup_by_key(|x| x.0);
        let mut s = Vec::with_capacity(pts.len());
        for (d, v) in pts {
            match fx_at(&fx, d) {
                Some((r, 0)) => { ex += 1; s.push((d, v * r)); }
                Some((r, _)) => { cy += 1; s.push((d, v * r)); }
                None => dr += 1,
            }
        }
        prices.insert(tk, s);
    }
    eprintln!("macro20 FX (USD->EUR): exact={ex}, carry_1_5_bdays={cy}, dropped_gap_gt_5={dr}");
    (prices, ecb)
}

fn summarize_slice(obs: &[Obs]) -> (usize, f64, f64, f64, f64, f64, f64, f64) {
    let n = obs.len();
    let r10: Vec<f64> = obs.iter().map(|o| o.r10).collect();
    let rx: Vec<f64> = obs.iter().map(|o| o.r10 - o.r_ecb).collect();
    let cg = cagr(&r10);
    let vol = etf_infer::std_sample(&r10) * 12f64.sqrt();
    let sd = etf_infer::std_sample(&rx);
    let sr = if sd.is_finite() && sd > 1e-12 { etf_infer::mean(&rx) / sd * 12f64.sqrt() } else { f64::NAN };
    let dd = max_dd(&r10);
    let cal = if dd < -1e-12 { cg / -dd } else { f64::NAN };
    let to = if n > 1 { obs[1..].iter().map(|o| o.to).sum::<f64>() / (n - 1) as f64 * 12.0 } else { 0.0 };
    (n, cg, vol, sr, dd, cal, to, cagr(&obs.iter().map(|o| o.r0).collect::<Vec<_>>()))
}

pub fn run() {
    let start = pq::parse_day(START).unwrap();
    let end = pq::parse_day(END).unwrap();
    let split = pq::parse_day(SPLIT).unwrap();
    let (prices, ecb) = load_inputs(end);
    let cal: Vec<i32> = prices["SPY"].iter().map(|x| x.0).collect();
    let windows = select_windows(&cal, start, end);
    eprintln!("macro20 windows: {} ({} -> {})", windows.len(), pq::iso(windows[0].1), pq::iso(windows.last().unwrap().2));

    let mut all_obs: HashMap<&str, Vec<Obs>> = HashMap::new();
    let mut miss_map: HashMap<&str, (u64, u64)> = HashMap::new();
    let mut parity: HashMap<&str, f64> = HashMap::new();

    for st in &STRATS {
        let mut obs = Vec::new();
        let mut w_prev = Weights::new();
        let mut started = false;
        let mut consec = false;
        let (mut miss, mut elig) = (0u64, 0u64);
        let is_bh = matches!(st.rule, "spy" | "vt" | "rsp" | "vbr");
        for &(t, entry, exit) in &windows {
            let w_opt = if is_bh && started && consec { Some(w_prev.clone()) } else { target_w(st.rule, t, &prices, &ecb) };
            let Some(w_new) = w_opt else {
                if started { miss += 1; elig += 1; consec = false; }
                continue;
            };
            let empty = Weights::new();
            let prev = if consec { &w_prev } else { &empty };
            let mut ok = true;
            let mut g_map = HashMap::new();
            let Some(r_ecb) = ecb_return(&ecb, entry, exit) else {
                if started { miss += 1; elig += 1; consec = false; }
                continue;
            };
            for (k, &wn) in &w_new {
                if wn <= 0.0 { continue; }
                if k == CASH {
                    g_map.insert(k.as_str(), 1.0 + r_ecb);
                } else if let (Some(pe), Some(px)) = (prices.get(k).and_then(|s| price_exact(s, entry)), prices.get(k).and_then(|s| price_exact(s, exit))) {
                    g_map.insert(k.as_str(), px / pe);
                } else {
                    ok = false; break;
                }
            }
            for k in prev.keys() {
                if k != CASH && prices.get(k).and_then(|s| price_exact(s, entry)).is_none() {
                    ok = false; break;
                }
            }
            if !ok {
                if started { miss += 1; elig += 1; consec = false; }
                continue;
            }
            let mut keys: BTreeSet<&str> = prev.keys().map(String::as_str).collect();
            keys.extend(w_new.keys().map(String::as_str));
            let abs_risky: f64 = keys.into_iter().filter(|&k| k != CASH)
                .map(|k| (w_new.get(k).copied().unwrap_or(0.0) - prev.get(k).copied().unwrap_or(0.0)).abs())
                .sum();
            let to = 0.5 * abs_risky;
            let mut pg = 0.0;
            let mut w_end = Weights::new();
            for (k, &wn) in &w_new {
                if wn <= 0.0 { continue; }
                let g = wn * g_map[k.as_str()];
                pg += g;
                w_end.insert(k.clone(), g);
            }
            for v in w_end.values_mut() { *v /= pg; }
            let net = |bps: f64| pg * (1.0 - to * bps / 10_000.0) - 1.0;
            started = true; consec = true; elig += 1; w_prev = w_end;
            obs.push(Obs { exit, r0: pg - 1.0, r10: net(10.0), r20: net(20.0), r40: net(40.0), r60: net(60.0), to: if obs.is_empty() { 0.0 } else { to }, r_ecb });
        }
        if is_bh && !obs.is_empty() && miss == 0 {
            let tk = st.rule.to_ascii_uppercase();
            let s = &prices[&tk];
            let first_entry = windows.iter().find(|w| w.2 == obs[0].exit).unwrap().1;
            let direct = price_exact(s, obs.last().unwrap().exit).unwrap() / price_exact(s, first_entry).unwrap();
            let chained: f64 = obs.iter().map(|o| 1.0 + o.r0).product();
            let err = (chained - direct).abs();
            assert!(err < 1e-12, "{} parity failed: {err}", st.id);
            parity.insert(st.id, err);
        }
        miss_map.insert(st.id, (miss, elig));
        all_obs.insert(st.id, obs);
    }

    let b_spy: HashMap<i32, f64> = all_obs["MB01"].iter().map(|o| (o.exit, o.r0)).collect();
    let b_vt: HashMap<i32, f64> = all_obs["MB02"].iter().map(|o| (o.exit, o.r0)).collect();

    // Aligned cohorts (2008-08..2026-11 common with VT for 15 long-history active; 2013-08..2026-11 for all 17 active)
    let mut coh_out = BufWriter::new(File::create(out_dir().join("macro20_cohorts.csv")).unwrap());
    writeln!(coh_out, "cohort,benchmark,start_exit,end_exit,months,n_trials,p_spa,p_rw_best,best_trial,pbo_cscv_s8_p1").unwrap();
    let mut rw_spy: HashMap<&str, f64> = HashMap::new();
    let mut rw_vt: HashMap<&str, f64> = HashMap::new();
    for (cname, min_d) in [("common_2014_2026", pq::parse_day("2014-01-01").unwrap()), ("long_2008_2026", pq::parse_day("2008-08-01").unwrap())] {
        let dates: Vec<i32> = all_obs["MB02"].iter().map(|o| o.exit).filter(|&d| d >= min_d && b_spy.contains_key(&d)).collect();
        let members: Vec<&str> = STRATS.iter().filter(|s| !s.is_baseline).map(|s| s.id).filter(|&id| {
            let set: BTreeSet<i32> = all_obs[id].iter().map(|o| o.exit).collect();
            dates.iter().all(|d| set.contains(d))
        }).collect();
        for (bn, bm, out_m, so) in [("SPY", &b_spy, &mut rw_spy, 1u64), ("VT", &b_vt, &mut rw_vt, 2u64)] {
            let cols: Vec<Vec<f64>> = members.iter().map(|&id| {
                let m: HashMap<i32, f64> = all_obs[id].iter().map(|o| (o.exit, o.r10)).collect();
                dates.iter().map(|d| (1.0 + m[d]).ln() - (1.0 + bm[d]).ln()).collect()
            }).collect();
            let refs: Vec<&[f64]> = cols.iter().map(Vec::as_slice).collect();
            let (rw, spa) = etf_infer::romano_wolf_spa(&refs, BLOCK_MAIN, BOOT, SEED + 500 + so + cname.len() as u64);
            let pbo = etf_infer::pbo_cscv(&refs, 8, 1);
            let (bi, brw) = rw.iter().copied().enumerate().min_by(|a, b| a.1.total_cmp(&b.1)).unwrap();
            writeln!(coh_out, "{cname},{bn},{},{},{},{},{},{},{},{}", pq::iso(dates[0]), pq::iso(*dates.last().unwrap()), dates.len(), members.len(), fmt_f(spa, 5), fmt_f(brw, 5), members[bi], fmt_f(pbo, 4)).unwrap();
            for (i, &id) in members.iter().enumerate() { out_m.entry(id).or_insert(rw[i]); }
        }
    }

    let mut res = BufWriter::new(File::create(out_dir().join("macro20_results.csv")).unwrap());
    writeln!(res, "id,family,label,months,miss,cagr_gross,cagr_10,cagr_20,cagr_40,cagr_60,vol,sharpe,max_dd,calmar,to_ann,ex_spy,p_spy,ex_vt,p_vt,p_j_ex,srd_spy,p_sr_spy,srd_vt,p_sr_vt,p_j_sr,rw_spy,rw_vt,p95,ucb99,cagr_gfc,dd_gfc,cagr_late,dd_late,parity_err").unwrap();

    for (ti, st) in STRATS.iter().enumerate() {
        let obs = &all_obs[st.id];
        let (miss, _) = miss_map[st.id];
        let (n, cg10, vol, sr, dd, cal, to, cg0) = summarize_slice(obs);
        let gfc: Vec<Obs> = obs.iter().filter(|o| o.exit < split).map(|o| Obs { ..*o }).collect();
        let late: Vec<Obs> = obs.iter().filter(|o| o.exit >= split).map(|o| Obs { ..*o }).collect();
        let (_, cg_g, _, _, dd_g, _, _, _) = summarize_slice(&gfc);
        let (_, cg_l, _, _, dd_l, _, _, _) = summarize_slice(&late);
        let ex_s: Vec<f64> = obs.iter().filter_map(|o| b_spy.get(&o.exit).map(|b| (1.0 + o.r10).ln() - (1.0 + b).ln())).collect();
        let ex_v: Vec<f64> = obs.iter().filter_map(|o| b_vt.get(&o.exit).map(|b| (1.0 + o.r10).ln() - (1.0 + b).ln())).collect();
        let seed_t = SEED ^ ((ti as u64 + 100) * 0x9E37_79B9_7F4A_7C15);
        let (ps, _) = etf_infer::cbb_mean(&ex_s, BLOCK_MAIN, BOOT, seed_t + 1);
        let (pv, _) = etf_infer::cbb_mean(&ex_v, BLOCK_MAIN, BOOT, seed_t + 2);
        let pj_ex = if ps.is_finite() && pv.is_finite() { ps.max(pv) } else { f64::NAN };
        let (rxp_s, rxb_s): (Vec<f64>, Vec<f64>) = obs.iter().filter_map(|o| b_spy.get(&o.exit).map(|b| (o.r10 - o.r_ecb, b - o.r_ecb))).unzip();
        let (rxp_v, rxb_v): (Vec<f64>, Vec<f64>) = obs.iter().filter_map(|o| b_vt.get(&o.exit).map(|b| (o.r10 - o.r_ecb, b - o.r_ecb))).unzip();
        let (sds, psrs) = etf_infer::cbb_sharpe_diff(&rxp_s, &rxb_s, BLOCK_MAIN, BOOT, seed_t + 3);
        let (sdv, psrv) = etf_infer::cbb_sharpe_diff(&rxp_v, &rxb_v, BLOCK_MAIN, BOOT, seed_t + 4);
        let pj_sr = if psrs.is_finite() && psrv.is_finite() { psrs.max(psrv) } else { f64::NAN };
        let (mut lp, mut ls, mut lv) = (Vec::new(), Vec::new(), Vec::new());
        for o in obs {
            if let (Some(bs), Some(bv)) = (b_spy.get(&o.exit), b_vt.get(&o.exit)) {
                lp.push((1.0 + o.r10).ln()); ls.push((1.0 + bs).ln()); lv.push((1.0 + bv).ln());
            }
        }
        let [p95, ucb, _] = etf_infer::tail_p95(&lp, &ls, &lv, BLOCK_TAIL, BOOT, seed_t + 5);
        let rws = rw_spy.get(st.id).copied().unwrap_or(f64::NAN);
        let rwv = rw_vt.get(st.id).copied().unwrap_or(f64::NAN);
        let pe = parity.get(st.id).map_or(String::new(), |e| format!("{e:.2e}"));
        writeln!(
            res,
            "{},{},{},{n},{miss},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{pe}",
            st.id, st.family, st.label, fmt_f(cg0, 5), fmt_f(cg10, 5),
            fmt_f(cagr(&obs.iter().map(|o| o.r20).collect::<Vec<_>>()), 5),
            fmt_f(cagr(&obs.iter().map(|o| o.r40).collect::<Vec<_>>()), 5),
            fmt_f(cagr(&obs.iter().map(|o| o.r60).collect::<Vec<_>>()), 5),
            fmt_f(vol, 5), fmt_f(sr, 4), fmt_f(dd, 5), fmt_f(cal, 4), fmt_f(to, 4),
            fmt_f(etf_infer::mean(&ex_s) * 12.0, 5), fmt_f(ps, 4),
            fmt_f(etf_infer::mean(&ex_v) * 12.0, 5), fmt_f(pv, 4), fmt_f(pj_ex, 4),
            fmt_f(sds, 4), fmt_f(psrs, 4), fmt_f(sdv, 4), fmt_f(psrv, 4), fmt_f(pj_sr, 4),
            fmt_f(rws, 4), fmt_f(rwv, 4), fmt_f(p95, 5), fmt_f(ucb, 5),
            fmt_f(cg_g, 5), fmt_f(dd_g, 5), fmt_f(cg_l, 5), fmt_f(dd_l, 5)
        ).unwrap();
    }
    eprintln!("macro20 complete: parity={parity:?}");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn gtaa_routes_below_sma_slots_to_cash() {
        let w = gtaa_weights(&[("SPY", true), ("EFA", false), ("GLD", true), ("DBC", false)]);
        assert!((w["SPY"] - 0.25).abs() < 1e-12);
        assert!((w["GLD"] - 0.25).abs() < 1e-12);
        assert!((w["CASH"] - 0.50).abs() < 1e-12);
        assert!(!w.contains_key("EFA") && !w.contains_key("DBC"));
    }
}

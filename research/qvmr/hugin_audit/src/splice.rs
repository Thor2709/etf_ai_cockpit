//! S8 benchmark and FX inventory; S9 yfinance (frozen root-ae copy) versus EODHD daily returns where both exist.

use crate::{archive, master, out_dir, pq};
use parquet::file::reader::SerializedFileReader;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs::File;
use std::io::{BufRead, BufReader, BufWriter, Write};

const YF_PRICES: &str = r"C:\dev\research\root-ae\data\validated\prices\prices_daily.parquet";
const SPLICE_FROM: i32 = 19_723; // 2024-01-01: overlap window for S9
const TOL: f64 = 0.001; // |daily adjusted return difference| above 0.1 % counts as a disagreement

/// Candidate benchmark proxies (S&P 500, MSCI World, FTSE All-World, broad US); presence is measured, not assumed.
const BENCH: [&str; 24] = [
    "SPY.US", "IVV.US", "VOO.US", "VTI.US", "VT.US", "ACWI.US", "URTH.US", "EFA.US", "VEA.US", "VGK.US", "IWDA.AS", "IWDA.LSE",
    "SWDA.LSE", "EUNL.XETRA", "VWRL.AS", "VWRL.LSE", "VWCE.XETRA", "VWCE.F", "CSPX.LSE", "SXR8.XETRA", "IUSA.LSE", "VUSA.AS",
    "VUSA.LSE", "MDY.US",
];

fn cache_names(filter: impl Fn(&str) -> bool) -> Vec<String> {
    let reader = BufReader::new(zstd::stream::read::Decoder::new(File::open(out_dir().join("cache").join("zip_dir.tsv.zst")).unwrap()).unwrap());
    reader.lines().map(Result::unwrap).filter_map(|l| l.split('\t').next().map(str::to_string)).filter(|n| filter(n)).collect()
}

pub fn bench() {
    let rows = master::load();
    let by: HashMap<&str, &HashMap<String, String>> = rows.iter().map(|r| (r["symbol"].as_str(), r)).collect();
    let with_divs: HashSet<String> = cache_names(|n| n.contains("/normalised/dividends/v2/") && n.ends_with(".parquet"))
        .iter()
        .filter_map(|n| n.split('/').find_map(|c| c.strip_prefix("symbol=")).map(str::to_string).or_else(|| n.split('/').nth(5).map(str::to_string)))
        .collect();
    let mut out = BufWriter::new(File::create(out_dir().join("benchmarks_fx_inventory.csv")).unwrap());
    writeln!(out, "kind,symbol,present,first,last,rows,dividend_file,name").unwrap();
    for s in BENCH {
        match by.get(s) {
            Some(r) => writeln!(out, "etf_proxy,{s},true,{},{},{},{},\"{}\"", r["first"], r["last"], r["rows"], with_divs.contains(s),
                r.get("Name").filter(|v| !v.is_empty()).unwrap_or(&r["list_name"]).replace('"', "'")).unwrap(),
            None => writeln!(out, "etf_proxy,{s},false,,,,,").unwrap(),
        }
    }
    // FX and rate reference series: FOREX pairs and ECB reference rates with EUR, plus money-market rates.
    let members: HashSet<String> = cache_names(|n| n.contains("/normalised/reference_series/v2/symbol=") && n.ends_with(".parquet")
        && (n.contains(".FOREX/") || n.contains("ECBEUR") || n.contains("EONIA") || n.contains("EURIBOR") || n.contains("EFFR") || n.contains("LIBORUSD")))
        .into_iter()
        .collect();
    let found = archive::lookup(&out_dir().join("cache").join("zip_dir.tsv.zst"), &members);
    let mut spans: BTreeMap<String, (i32, i32, u64)> = BTreeMap::new();
    archive::for_each_member(&found, |name, data| {
        let sym = name.split('/').find_map(|c| c.strip_prefix("symbol=")).unwrap().to_string();
        let reader = pq::open_bytes(data);
        let e = spans.entry(sym).or_insert((i32::MAX, i32::MIN, 0));
        pq::rows(&reader, &["date", "observed_date_supplied"], |r| {
            if let Some(d) = pq::day(r[0]).or(pq::day(r[1])) {
                e.0 = e.0.min(d);
                e.1 = e.1.max(d);
                e.2 += 1;
            }
        });
    });
    for (s, (f, l, n)) in spans {
        let (f, l) = if n == 0 { (String::new(), String::new()) } else { (pq::iso(f), pq::iso(l)) };
        writeln!(out, "fx_or_rate,{s},true,{f},{l},{n},,").unwrap();
    }
}

/// Yahoo suffix -> EODHD exchange code, for the venues the app uses.
pub(crate) fn eodhd_of_yahoo(y: &str) -> Option<String> {
    let map = [("L", "LSE"), ("DE", "XETRA"), ("F", "F"), ("PA", "PA"), ("AS", "AS"), ("BR", "BR"), ("LS", "LS"), ("MI", "MI"),
        ("MC", "MC"), ("SW", "SW"), ("VI", "VI"), ("ST", "ST"), ("OL", "OL"), ("CO", "CO"), ("HE", "HE"), ("IR", "IR"), ("WA", "WAR"), ("AT", "AT")];
    match y.rsplit_once('.') {
        None => Some(format!("{y}.US")),
        Some((base, suffix)) => map.iter().find(|(k, _)| *k == suffix).map(|(_, e)| format!("{base}.{e}")),
    }
}

fn member_symbol(path: &str) -> Option<&str> {
    let comps: Vec<&str> = path.split('/').collect();
    comps.iter().find_map(|c| c.strip_prefix("symbol=")).or_else(|| {
        let v2 = comps.iter().position(|c| *c == "v2")?;
        comps.get(v2 + 1).copied()
    })
}

fn filter_pairs(pairs: Vec<(String, String)>, allowed: Option<&HashSet<String>>) -> Vec<(String, String)> {
    match allowed {
        Some(set) => pairs.into_iter().filter(|(_, e)| set.contains(e)).collect(),
        None => pairs,
    }
}

pub fn splice(audit_subset: bool) {
    let allowed = audit_subset.then(crate::membership::audit_symbols);
    // yfinance adjusted closes from 2024 on, by Yahoo symbol
    let reader = SerializedFileReader::new(File::open(YF_PRICES).expect("root-ae prices")).unwrap();
    let mut yf: HashMap<String, Vec<(i32, f64)>> = HashMap::new();
    let mut undated = 0u64;
    pq::rows(&reader, &["date", "provider_symbol", "adjusted_close"], |r| {
        let (Some(sym), Some(a)) = (pq::s(r[1]), pq::x(r[2])) else { return };
        // TIMESTAMP(NANOS) has no legacy converted type, so the record API returns the raw i64 nanoseconds.
        let Some(d) = pq::day(r[0]).or_else(|| pq::i(r[0]).map(|ns| ns.div_euclid(86_400_000_000_000) as i32)) else {
            undated += 1;
            return;
        };
        if d >= SPLICE_FROM {
            yf.entry(sym.to_string()).or_default().push((d, a));
        }
    });
    assert_eq!(undated, 0, "yfinance rows with an unreadable date");
    let pairs = filter_pairs(yf.keys().filter_map(|y| eodhd_of_yahoo(y).map(|e| (y.clone(), e))).collect(), allowed.as_ref());
    let wanted_syms: HashSet<&str> = pairs.iter().map(|p| p.1.as_str()).collect();
    let members: HashSet<String> = cache_names(|n| {
        n.contains("/normalised/") && (n.contains("/daily/v2/") || n.contains("/gap_daily/v2/")) && n.ends_with(".parquet")
            && ["year=2024/", "year=2025/", "year=2026/"].iter().any(|y| n.contains(y))
            && member_symbol(n).is_some_and(|s| wanted_syms.contains(s))
    })
    .into_iter()
    .collect();
    eprintln!(
        "splice: {} members for {} mapped symbols (audit_subset={audit_subset}{})",
        members.len(),
        wanted_syms.len(),
        allowed.as_ref().map_or(String::new(), |a| format!(", allowed={}", a.len()))
    );
    let found = archive::lookup(&out_dir().join("cache").join("zip_dir.tsv.zst"), &members);
    let mut eod: HashMap<String, BTreeMap<i32, f64>> = HashMap::new();
    archive::for_each_member(&found, |name, data| {
        let sym = member_symbol(name).unwrap().to_string();
        let v = eod.entry(sym).or_default();
        pq::rows(&pq::open_bytes(data), &["date", "adjusted_close"], |r| {
            if let (Some(d), Some(a)) = (pq::day(r[0]), pq::x(r[1])) {
                v.insert(d, a); // gap fill and daily overlap only at the seam; the later file wins
            }
        });
    });
    let mut out = BufWriter::new(File::create(out_dir().join("yf_eodhd_overlap.csv")).unwrap());
    writeln!(out, "yahoo,eodhd,yf_days,eodhd_days,common_return_days,disagree_gt_0p1pct,eodhd_last,yf_last").unwrap();
    let (mut n_inst, mut n_days, mut n_bad, mut unmatched) = (0u64, 0u64, 0u64, 0u64);
    for (y, e) in &pairs {
        let mut v = yf[y].clone();
        v.sort_by(|a, b| a.0.cmp(&b.0));
        v.dedup_by_key(|p| p.0);
        let Some(m) = eod.get(e) else {
            unmatched += 1;
            continue;
        };
        let (mut days, mut bad) = (0u64, 0u64);
        for w in v.windows(2) {
            let (Some(e0), Some(e1)) = (m.get(&w[0].0), m.get(&w[1].0)) else { continue };
            if w[0].1 > 0.0 && *e0 > 0.0 {
                days += 1;
                bad += ((w[1].1 / w[0].1 - e1 / e0).abs() > TOL) as u64;
            }
        }
        n_inst += (days > 0) as u64;
        n_days += days;
        n_bad += bad;
        writeln!(out, "{y},{e},{},{},{days},{bad},{},{}", v.len(), m.len(), m.keys().last().map_or(String::new(), |d| pq::iso(*d)),
            pq::iso(v[v.len() - 1].0)).unwrap();
    }
    eprintln!("splice: {} yahoo symbols, {} mapped, {unmatched} mapped without EODHD data, {n_inst} compared, {n_days} return days, {n_bad} > 0.1 %",
        yf.len(), pairs.len());
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn member_symbol_handles_old_and_new_layout() {
        assert_eq!(
            member_symbol("data_private/eodhd/data04/normalised/daily/v2/AAPL.US/year=2025/x.parquet"),
            Some("AAPL.US")
        );
        assert_eq!(
            member_symbol("data_private/eodhd/data04/normalised/daily/v2/symbol=MSFT.US/year=2025/x.parquet"),
            Some("MSFT.US")
        );
    }

    #[test]
    fn filter_pairs_restricts_to_allowed_subset() {
        let pairs = vec![("AAPL".into(), "AAPL.US".into()), ("XYZ".into(), "XYZ.US".into())];
        let allowed: HashSet<String> = ["AAPL.US".into()].into_iter().collect();
        assert_eq!(filter_pairs(pairs.clone(), Some(&allowed)), vec![("AAPL".into(), "AAPL.US".into())]);
        assert_eq!(filter_pairs(pairs.clone(), None), pairs);
    }
}

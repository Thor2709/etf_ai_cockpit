//! S11: apply the grading rules of PLAN.md §6 to the step outputs and write `out/report_tables.md`.
//! Every number in the report tables comes from the CSVs written by the earlier steps.
//! A condition that cannot be measured is not met.

use crate::out_dir;
use std::collections::BTreeMap;
use std::fmt::Write as _;

pub const PERIODS: [(&str, i32, i32); 5] =
    [("1990-1999", 1990, 1999), ("2000-2009", 2000, 2009), ("2010-2015", 2010, 2015), ("2016-2019", 2016, 2019), ("2020-2026", 2020, 2026)];

/// Minimal CSV reader (double-quoted fields may hold commas).
pub fn csv(name: &str) -> Vec<BTreeMap<String, String>> {
    let text = std::fs::read_to_string(out_dir().join(name)).unwrap_or_else(|_| panic!("missing {name}"));
    let split = |line: &str| -> Vec<String> {
        let (mut out, mut cur, mut quoted) = (Vec::new(), String::new(), false);
        for ch in line.chars() {
            match ch {
                '"' => quoted = !quoted,
                ',' if !quoted => out.push(std::mem::take(&mut cur)),
                _ => cur.push(ch),
            }
        }
        out.push(cur);
        out
    };
    let mut lines = text.lines();
    let head = split(lines.next().unwrap());
    lines.map(|l| head.iter().cloned().zip(split(l)).collect()).collect()
}

fn n(r: &BTreeMap<String, String>, k: &str) -> f64 {
    r.get(k).and_then(|v| v.parse().ok()).unwrap_or(0.0)
}

fn in_period(r: &BTreeMap<String, String>, key: &str, p: (&str, i32, i32)) -> bool {
    r.get(key).and_then(|v| v.get(..4)).and_then(|y| y.parse::<i32>().ok()).is_some_and(|y| (p.1..=p.2).contains(&y))
}

fn pct(a: f64, b: f64) -> Option<f64> {
    (b > 0.0).then(|| 100.0 * a / b)
}

fn show(v: Option<f64>) -> String {
    v.map_or("n/m".into(), |x| format!("{x:.1}"))
}

#[derive(Default)]
struct Metrics {
    m1: Option<f64>,
    m2: Option<f64>,
    m3: Option<f64>,
    m4: Option<f64>,
    m4_lag: Option<f64>,
    m5: Option<f64>,
    m6: Option<f64>,
    m7: Option<f64>,
}

fn price_grade(m: &Metrics) -> char {
    let ge = |v: Option<f64>, t: f64| v.is_some_and(|x| x >= t);
    let b = ge(m.m1, 98.0) && ge(m.m2, 99.0) && ge(m.m3, 99.0) && ge(m.m5, 95.0) && m.m6 == Some(0.0) && m.m7.is_some_and(|x| x.abs() <= 5.0);
    let c = ge(m.m1, 90.0) && ge(m.m3, 97.0) && m.m6.is_some();
    if b { 'B' } else if c { 'C' } else { 'D' }
}

fn fundamental_grade(m: &Metrics, price: char) -> char {
    let ge = |v: Option<f64>, t: f64| v.is_some_and(|x| x >= t);
    match price {
        'B' if ge(m.m4, 90.0) => 'B',
        'B' | 'C' if ge(m.m4, 70.0) || ge(m.m4_lag, 70.0) => 'C',
        _ => 'D',
    }
}

fn exit_resolution(exits: &[&BTreeMap<String, String>]) -> Option<f64> {
    let denom = exits.iter().filter(|r| r["terminal"] == "true" || r["matched"] == "false").count() as f64;
    let classified = exits.iter().filter(|r| r["terminal"] == "true" && r["reason_class"] != "none").count() as f64;
    pct(classified, denom)
}

fn group_breaks(quality: &[BTreeMap<String, String>], group: &str, p: (&str, i32, i32)) -> f64 {
    quality.iter().filter(|r| r["group"] == group && in_period(r, "year", p)).map(|r| n(r, "breaks")).sum()
}

pub fn run() {
    let cov = csv("membership_coverage_by_year.csv");
    let exits = csv("terminal_exits.csv");
    let quality = csv("price_quality_by_year.csv");
    let mut md = String::new();
    writeln!(md, "## Grades by period: US S&P 500 universe (fja05680 membership)\n").unwrap();
    writeln!(md, "| Period | Member-days | M1 matched % | M2 cap % | M3 priced % | M4 filing % | M4 filing or 90-day lag % | M5 classified exits % | M6 breaks | M7 removed − open pp | Price grade | Fundamental grade |").unwrap();
    writeln!(md, "|---|---|---|---|---|---|---|---|---|---|---|---|").unwrap();
    let mut grades = Vec::new();
    for p in PERIODS {
        let rows: Vec<_> = cov.iter().filter(|r| in_period(r, "year", p)).collect();
        let sum = |k: &str| rows.iter().map(|r| n(r, k)).sum::<f64>();
        let expected = sum("expected_member_days");
        let mut m = Metrics::default();
        if expected > 0.0 {
            m.m1 = pct(sum("matched_full_span"), expected);
            // cap weights need the caps of the missing names too: measurable only with full membership coverage
            m.m2 = if m.m1 == Some(100.0) { pct(sum("cap_known"), sum("covered_on_date")) } else { None };
            m.m3 = pct(sum("priced_on_date"), sum("covered_on_date"));
            m.m4 = pct(sum("fund_by_filing_date"), expected);
            m.m4_lag = pct(sum("fund_by_filing_or_lag90"), expected);
            m.m7 = match (pct(sum("removed_matched"), sum("removed_expected")), pct(sum("open_matched"), sum("open_expected"))) {
                (Some(a), Some(b)) => Some(a - b),
                _ => None,
            };
            let ex: Vec<_> = exits.iter().filter(|r| in_period(r, "removed", p)).collect();
            m.m5 = exit_resolution(&ex);
            m.m6 = Some(group_breaks(&quality, "sp500", p));
        }
        let pg = if expected > 0.0 { price_grade(&m) } else { 'D' };
        let fg = fundamental_grade(&m, pg);
        grades.push((p.0, pg, fg));
        writeln!(md, "| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {pg} | {fg} |", p.0, expected, show(m.m1), show(m.m2), show(m.m3),
            show(m.m4), show(m.m4_lag), show(m.m5), m.m6.map_or("n/m".into(), |v| format!("{v}")), show(m.m7)).unwrap();
    }
    writeln!(md, "\nn/m = not measurable (counts as not met). M6 counts price-series breaks (gap ≥ 60 days with |log jump| > ln 2) \
in the S&P-linked series; they are listed in `price_breaks.csv` and quarantined, not merged. \
1990–1995 has no membership source, so the 1990–1999 row covers 1996–1999 only and is graded on that.\n").unwrap();

    writeln!(md, "## Price quality by group and period\n").unwrap();
    writeln!(md, "| Group | Period | Symbol-years | Rows / expected % | Expected basis | Non-positive | |r| > 50 % no split | Breaks | Dividends checked | Dividend agrees % | Unrecorded adjustments per 10k rows | Splits price-consistent % |").unwrap();
    writeln!(md, "|---|---|---|---|---|---|---|---|---|---|---|---|").unwrap();
    for g in ["sp500", "us_sample", "eu_sample"] {
        for p in PERIODS {
            let rows: Vec<_> = quality.iter().filter(|r| r["group"] == g && in_period(r, "year", p)).collect();
            if rows.is_empty() {
                continue;
            }
            let sum = |k: &str| rows.iter().map(|r| n(r, k)).sum::<f64>();
            writeln!(md, "| {g} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |", p.0, sum("symbols"), show(pct(sum("rows"), sum("expected_rows"))),
                rows[0]["expected_basis"], sum("nonpositive_close"), sum("abs_return_gt_50pct_no_split"), sum("breaks"), sum("dividends_with_rows"),
                show(pct(sum("dividends_agree"), sum("dividends_with_rows"))), show(pct(sum("unrecorded_adjustments") * 100.0, sum("rows"))),
                show(pct(sum("splits_price_consistent"), sum("splits")))).unwrap();
        }
    }

    writeln!(md, "\n## Point-in-time fundamentals (S&P-linked symbols, quarterly statements)\n").unwrap();
    writeln!(md, "| Period (period end) | Quarterly periods | With filing date % | Filing before period end | With key fields % | Lag p10 / p50 / p90 days (last year of period) |").unwrap();
    writeln!(md, "|---|---|---|---|---|---|").unwrap();
    let lag = csv("fundamentals_pit_by_year.csv");
    for p in PERIODS {
        let rows: Vec<_> = lag.iter().filter(|r| in_period(r, "period_end_year", p)).collect();
        let sum = |k: &str| rows.iter().map(|r| n(r, k)).sum::<f64>();
        let last = rows.last().map_or("n/m".into(), |r| format!("{} / {} / {}", r["lag_p10"], r["lag_p50"], r["lag_p90"]));
        writeln!(md, "| {} | {} | {} | {} | {} | {last} |", p.0, sum("quarterly_periods"), show(pct(sum("with_filing_date"), sum("quarterly_periods"))),
            sum("filing_before_period_end"), show(pct(sum("with_key_fields"), sum("quarterly_periods")))).unwrap();
    }

    writeln!(md, "\n## Terminal exits (S&P removals)\n").unwrap();
    writeln!(md, "| Period | Removals | Unmatched (no EODHD series over the interval) | Series ends within 10 days (terminal) | Terminal by reason: acquisition / bankruptcy / spin-off / migration / other / none |").unwrap();
    writeln!(md, "|---|---|---|---|---|").unwrap();
    for p in PERIODS {
        let ex: Vec<_> = exits.iter().filter(|r| in_period(r, "removed", p)).collect();
        let t: Vec<_> = ex.iter().filter(|r| r["terminal"] == "true").collect();
        let c = |k: &str| t.iter().filter(|r| r["reason_class"] == k).count();
        writeln!(md, "| {} | {} | {} | {} | {} / {} / {} / {} / {} / {} |", p.0, ex.len(), ex.iter().filter(|r| r["matched"] == "false").count(), t.len(),
            c("acquisition"), c("bankruptcy"), c("spin-off"), c("index migration"), c("other"), c("none")).unwrap();
    }
    writeln!(md, "\nA classified exit names the event type only. No local source gives the cash or share consideration, so no terminal \
return is verified (finding F-1 applies to the app as well).\n").unwrap();

    listings_table(&mut md);
    let mut out = String::new();
    writeln!(out, "| Period | Price grade (S&P 500) | Fundamental grade (S&P 500) |\n|---|---|---|").unwrap();
    for (p, pg, fg) in &grades {
        writeln!(out, "| {p} | {pg} | {fg} |").unwrap();
    }
    std::fs::write(out_dir().join("report_tables.md"), format!("## Grade summary\n\n{out}\n{md}")).unwrap();
    println!("{out}");
}

fn listings_table(md: &mut String) {
    let rows = csv("listings_by_year.csv");
    writeln!(md, "## Listings and delistings (stocks, from the security master)\n").unwrap();
    writeln!(md, "| Venue | Period | Priced symbol-years | Series ended | Ended and flagged delisted % | DelistedDate in period |").unwrap();
    writeln!(md, "|---|---|---|---|---|---|").unwrap();
    let europe = crate::membership::EUROPE;
    for (label, pick) in [("US-major", &(|v: &str| v == "US-major") as &dyn Fn(&str) -> bool), ("US-otc", &|v: &str| v == "US-otc"),
        ("Europe (18 venues)", &|v: &str| europe.contains(&v))] {
        for p in PERIODS {
            let r: Vec<_> = rows.iter().filter(|r| r["class"] == "stock" && pick(&r["venue"]) && in_period(r, "year", p)).collect();
            let sum = |k: &str| r.iter().map(|r| n(r, k)).sum::<f64>();
            writeln!(md, "| {label} | {} | {} | {} | {} | {} |", p.0, sum("priced"), sum("series_ended"),
                show(pct(sum("ended_flagged_delisted"), sum("series_ended"))), sum("delisted_date_in_year")).unwrap();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(pairs: &[(&str, &str)]) -> BTreeMap<String, String> {
        pairs.iter().map(|(k, v)| ((*k).to_string(), (*v).to_string())).collect()
    }

    #[test]
    fn exit_resolution_does_not_double_count_unmatched_terminal() {
        let a = row(&[("terminal", "true"), ("matched", "false"), ("reason_class", "acquisition")]);
        let b = row(&[("terminal", "false"), ("matched", "false"), ("reason_class", "none")]);
        assert_eq!(exit_resolution(&[&a, &b]), Some(50.0));
    }

    #[test]
    fn group_breaks_ignores_other_groups() {
        let rows = vec![
            row(&[("group", "sp500"), ("year", "2021"), ("breaks", "1")]),
            row(&[("group", "eu_sample"), ("year", "2021"), ("breaks", "5")]),
        ];
        assert_eq!(group_breaks(&rows, "sp500", ("2020-2026", 2020, 2026)), 1.0);
    }
}

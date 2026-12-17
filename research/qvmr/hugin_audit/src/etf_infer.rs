//! Stage 3 inference: Bartlett NW, Götze–Künsch studentised circular block bootstrap (CBB), paired Sharpe-difference
//! CBB, Romano–Wolf step-down, Hansen SPA, 6-month CBB rolling-12m P95/ES95 UCB (ported from
//! `strat-ae/research/strategy_ae/bootcal/src/main.rs`), plus Bailey–López de Prado DSR and CSCV PBO.
//! Zero external dependencies; deterministic xoshiro256** RNG.

pub struct Rng(u64, u64, u64, u64);

impl Rng {
    pub fn new(seed: u64) -> Self {
        let mut z = seed;
        let mut next = || {
            z = z.wrapping_add(0x9E37_79B9_7F4A_7C15);
            let mut x = z;
            x = (x ^ (x >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
            x = (x ^ (x >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
            x ^ (x >> 31)
        };
        Self(next(), next(), next(), next())
    }

    fn u64(&mut self) -> u64 {
        let r = self.1.wrapping_mul(5).rotate_left(7).wrapping_mul(9);
        let t = self.1 << 17;
        self.2 ^= self.0;
        self.3 ^= self.1;
        self.1 ^= self.2;
        self.0 ^= self.3;
        self.2 ^= t;
        self.3 = self.3.rotate_left(45);
        r
    }

    pub fn below(&mut self, n: usize) -> usize {
        ((self.u64() >> 11) as f64 / (1u64 << 53) as f64 * n as f64) as usize % n
    }
}

pub fn mean(x: &[f64]) -> f64 {
    if x.is_empty() { 0.0 } else { x.iter().sum::<f64>() / x.len() as f64 }
}

pub fn std_sample(x: &[f64]) -> f64 {
    if x.len() < 2 {
        return f64::NAN;
    }
    let m = mean(x);
    let ss: f64 = x.iter().map(|v| (v - m) * (v - m)).sum();
    (ss / (x.len() - 1) as f64).sqrt()
}

/// (skewness, raw_kurtosis) of `x` (population moments, NaN if len < 3 or zero variance).
pub fn skew_kurt(x: &[f64]) -> (f64, f64) {
    let n = x.len() as f64;
    if x.len() < 3 {
        return (0.0, 3.0);
    }
    let m = mean(x);
    let (mut m2, mut m3, mut m4) = (0.0, 0.0, 0.0);
    for &v in x {
        let d = v - m;
        let d2 = d * d;
        m2 += d2;
        m3 += d2 * d;
        m4 += d2 * d2;
    }
    m2 /= n;
    if m2 <= 1e-30 {
        return (0.0, 3.0);
    }
    let s = m2.sqrt();
    ((m3 / n) / (s * s * s), (m4 / n) / (m2 * m2))
}

/// Bartlett-kernel HAC standard error of the sample mean.
pub fn nw_se(x: &[f64], lags: usize) -> f64 {
    let n = x.len();
    if n < 2 {
        return f64::NAN;
    }
    let m = mean(x);
    let c: Vec<f64> = x.iter().map(|v| v - m).collect();
    let mut s: f64 = c.iter().map(|v| v * v).sum::<f64>() / n as f64;
    for l in 1..=lags.min(n - 1) {
        let g: f64 = (l..n).map(|i| c[i] * c[i - l]).sum::<f64>() / n as f64;
        s += 2.0 * (1.0 - l as f64 / (lags as f64 + 1.0)) * g;
    }
    (s.max(1e-300) / n as f64).sqrt()
}

pub fn norm_cdf(z: f64) -> f64 {
    // Abramowitz & Stegun 7.1.26 (error < 1.5e-7)
    let sign = if z < 0.0 { -1.0 } else { 1.0 };
    let x = z.abs() / std::f64::consts::SQRT_2;
    let t = 1.0 / (1.0 + 0.327_591_1 * x);
    let y = 1.0
        - (((((1.061_405_429 * t - 1.453_152_027) * t) + 1.421_413_741) * t - 0.284_496_736) * t + 0.254_829_592)
            * t
            * (-x * x).exp();
    0.5 * (1.0 + sign * y)
}

pub fn norm_inv(p: f64) -> f64 {
    // Peter John Acklam rational approximation (relative error < 1.15e-9)
    let p = p.clamp(1e-15, 1.0 - 1e-15);
    let (a, b, c, d) = (
        [-3.969_683_028_665_376e1, 2.209_460_984_245_205e2, -2.759_285_104_469_687e2, 1.383_577_518_672_690e2, -3.066_479_806_614_716e1, 2.506_628_277_459_239],
        [-5.447_609_879_822_406e1, 1.615_858_368_580_409e2, -1.556_989_798_598_866e2, 6.680_131_188_771_972e1, -1.328_068_155_288_572e1],
        [-7.784_894_002_430_293e-3, -3.223_964_580_411_365e-1, -2.400_758_277_161_838, -2.549_732_539_343_734, 4.374_664_141_464_968, 2.938_163_982_698_783],
        [7.784_695_709_041_462e-3, 3.224_671_290_700_398e-1, 2.445_134_137_142_996, 3.754_408_661_907_416],
    );
    let (plo, phi) = (0.02425, 1.0 - 0.02425);
    if p < plo {
        let q = (-2.0 * p.ln()).sqrt();
        (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    } else if p <= phi {
        let q = p - 0.5;
        let r = q * q;
        (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
            / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
    } else {
        let q = (-2.0 * (1.0 - p).ln()).sqrt();
        -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    }
}

fn draw_cbb_indices(n: usize, block: usize, rng: &mut Rng, idx: &mut [usize]) {
    let b = block.max(1).min(n);
    let mut i = 0;
    while i < n {
        let start = rng.below(n);
        let mut q = 0;
        while q < b && i < n {
            idx[i] = (start + q) % n;
            i += 1;
            q += 1;
        }
    }
}

/// Götze–Künsch studentised circular block bootstrap (one-sided H0: mean <= 0, 95% lower bound).
pub fn cbb_mean(x: &[f64], block: usize, boot: usize, seed: u64) -> (f64, f64) {
    let n = x.len();
    let b = block.max(1);
    if n < 2 * b {
        return (f64::NAN, f64::NAN);
    }
    let m = mean(x);
    let se = nw_se(x, b.saturating_sub(1));
    if m == 0.0 && se <= 1e-100 {
        return (1.0, 0.0);
    }
    let t0 = m / se;
    let mut rng = Rng::new(seed);
    let mut tstar = Vec::with_capacity(boot);
    let mut buf = vec![0.0; n];
    let mut sums: Vec<(f64, usize)> = Vec::with_capacity(n / b + 2);
    for _ in 0..boot {
        sums.clear();
        let mut i = 0;
        while i < n {
            let start = rng.below(n);
            let mut s = 0.0;
            let mut k = 0;
            while k < b && i < n {
                let v = x[(start + k) % n];
                buf[i] = v;
                s += v;
                i += 1;
                k += 1;
            }
            sums.push((s, k));
        }
        let ms = mean(&buf);
        let v: f64 = sums.iter().map(|(s, k)| { let d = s - *k as f64 * ms; d * d }).sum::<f64>() / (n as f64 * n as f64);
        let v_floor = 1e-24 * (se * se).max(1e-24);
        let ts = if v <= v_floor {
            if (ms - m).abs() <= 1e-15 { 0.0 } else if ms > m { f64::INFINITY } else { f64::NEG_INFINITY }
        } else {
            (ms - m) / v.sqrt()
        };
        tstar.push(ts);
    }
    tstar.sort_by(f64::total_cmp);
    let p = (1 + tstar.iter().filter(|&&t| t >= t0).count()) as f64 / (boot + 1) as f64;
    let q95 = tstar[((0.95 * boot as f64).ceil() as usize).min(boot - 1)];
    let lcb = if q95.is_finite() { m - q95 * se } else { f64::NAN };
    (p, lcb)
}

fn sharpe_monthly(x: &[f64]) -> f64 {
    let s = std_sample(x);
    if !s.is_finite() || s <= 1e-12 { f64::NAN } else { mean(x) / s }
}

/// Paired circular block bootstrap of annualized Sharpe difference `SR_p - SR_b` (H0: SR_p <= SR_b).
pub fn cbb_sharpe_diff(rx_p: &[f64], rx_b: &[f64], block: usize, boot: usize, seed: u64) -> (f64, f64) {
    let n = rx_p.len();
    let b = block.max(1);
    if n != rx_b.len() || n < 2 * b {
        return (f64::NAN, f64::NAN);
    }
    let (sp, sb) = (sharpe_monthly(rx_p), sharpe_monthly(rx_b));
    if !sp.is_finite() || !sb.is_finite() {
        return (f64::NAN, f64::NAN);
    }
    let ann = 12f64.sqrt();
    let d0 = (sp - sb) * ann;
    let mut rng = Rng::new(seed);
    let mut idx = vec![0usize; n];
    let (mut bp, mut bb) = (vec![0.0; n], vec![0.0; n]);
    let mut hits = 0usize;
    let mut valid = 0usize;
    for _ in 0..boot {
        draw_cbb_indices(n, block, &mut rng, &mut idx);
        for (i, &j) in idx.iter().enumerate() {
            bp[i] = rx_p[j];
            bb[i] = rx_b[j];
        }
        let (bsp, bsb) = (sharpe_monthly(&bp), sharpe_monthly(&bb));
        if bsp.is_finite() && bsb.is_finite() {
            let ds = (bsp - bsb) * ann;
            if ds - d0 >= d0 {
                hits += 1;
            }
            valid += 1;
        }
    }
    let p = if valid == 0 { f64::NAN } else { (1 + hits) as f64 / (valid + 1) as f64 };
    (d0, p)
}

/// Romano–Wolf step-down adjusted p-values and Hansen SPA consistent family p-value over aligned series.
pub fn romano_wolf_spa(series: &[&[f64]], block: usize, boot: usize, seed: u64) -> (Vec<f64>, f64) {
    let k = series.len();
    if k == 0 || series[0].len() < 3 {
        return (vec![f64::NAN; k], f64::NAN);
    }
    let n = series[0].len();
    assert!(series.iter().all(|v| v.len() == n), "romano_wolf_spa: series must be aligned");
    let b = block.max(1).min(n);
    let m: Vec<f64> = series.iter().map(|v| mean(v)).collect();
    let se: Vec<f64> = series.iter().map(|v| nw_se(v, b.saturating_sub(1))).collect();
    let t: Vec<f64> = (0..k).map(|j| if m[j] == 0.0 && se[j] <= 1e-100 { 0.0 } else { m[j] / se[j] }).collect();
    let threshold = if n >= 3 { -(2.0 * (n as f64).ln().ln().max(0.0)).sqrt() } else { -1.0 };
    let mut rng = Rng::new(seed);
    let mut draws: Vec<Vec<f64>> = Vec::with_capacity(boot);
    let mut spa: Vec<f64> = Vec::with_capacity(boot);
    let mut idx = vec![0usize; n];
    for _ in 0..boot {
        draw_cbb_indices(n, b, &mut rng, &mut idx);
        let mut row = Vec::with_capacity(k);
        let mut best_spa = 0.0f64;
        for j in 0..k {
            let ms = idx.iter().map(|&r| series[j][r]).sum::<f64>() / n as f64;
            row.push((ms - m[j]) / se[j]);
            let recentred = if t[j] <= threshold { m[j] } else { 0.0 };
            best_spa = best_spa.max((ms - m[j] + recentred) / se[j]);
        }
        spa.push(best_spa);
        draws.push(row);
    }
    let mut order: Vec<usize> = (0..k).collect();
    order.sort_by(|&a, &b| t[b].total_cmp(&t[a]).then(a.cmp(&b)));
    let mut adjusted = vec![1.0; k];
    let mut running = 0.0f64;
    for (step, &j) in order.iter().enumerate() {
        let rem = &order[step..];
        let hits = draws.iter().filter(|row| rem.iter().map(|&r| row[r]).fold(f64::NEG_INFINITY, f64::max) >= t[j]).count();
        let p = (1 + hits) as f64 / (boot + 1) as f64;
        running = running.max(p);
        adjusted[j] = running;
    }
    let t_spa = t.iter().copied().fold(0.0f64, f64::max);
    let p_spa = (1 + spa.iter().filter(|&&v| v >= t_spa).count()) as f64 / (boot + 1) as f64;
    (adjusted, p_spa)
}

fn joint_losses(p: &[f64], s: &[f64], w: &[f64]) -> Vec<f64> {
    if p.len() < 12 {
        return vec![];
    }
    (11..p.len())
        .map(|t| {
            let r = |x: &[f64]| x[t - 11..=t].iter().sum::<f64>().exp() - 1.0;
            r(s).max(r(w)) - r(p)
        })
        .collect()
}

fn q_es95(mut l: Vec<f64>) -> (f64, f64) {
    l.sort_by(f64::total_cmp);
    let n = l.len();
    let h = 0.95 * (n - 1) as f64;
    let lo = h.floor() as usize;
    let q = l[lo] + (h - lo as f64) * (l[(lo + 1).min(n - 1)] - l[lo]);
    let tail = 0.05 * n as f64;
    let whole = tail.floor() as usize;
    let mut sum: f64 = l[n - whole..].iter().sum();
    if whole < n {
        sum += (tail - whole as f64) * l[n - whole - 1];
    }
    (q, sum / tail)
}

/// Rolling 12-month joint relative loss `max(R_S, R_W) - R_p` from monthly log returns: `[p95, p95_ucb99, es95]`.
pub fn tail_p95(p: &[f64], s: &[f64], w: &[f64], block: usize, boot: usize, seed: u64) -> [f64; 3] {
    let n = p.len();
    if n < 24 || s.len() != n || w.len() != n {
        return [f64::NAN; 3];
    }
    let (q, es) = q_es95(joint_losses(p, s, w));
    let mut rng = Rng::new(seed);
    let mut idx = vec![0usize; n];
    let (mut bp, mut bs, mut bw) = (vec![0.0; n], vec![0.0; n], vec![0.0; n]);
    let mut qs = Vec::with_capacity(boot);
    for _ in 0..boot {
        draw_cbb_indices(n, block, &mut rng, &mut idx);
        for (i, &j) in idx.iter().enumerate() {
            bp[i] = p[j];
            bs[i] = s[j];
            bw[i] = w[j];
        }
        qs.push(q_es95(joint_losses(&bp, &bs, &bw)).0);
    }
    qs.sort_by(f64::total_cmp);
    let ucb99 = qs[((0.99 * boot as f64).ceil() as usize).min(boot - 1)];
    [q, ucb99, es]
}

const EULER_GAMMA: f64 = 0.577_215_664_901_532_9;

/// Bailey & López de Prado (2014) Deflated Sharpe Ratio using monthly Sharpe and raw kurtosis.
pub fn dsr(sr_m: f64, n: usize, skew: f64, kurt: f64, n_trials: usize, var_sr: f64) -> f64 {
    if n < 3 || !sr_m.is_finite() {
        return f64::NAN;
    }
    let sr_star = if n_trials <= 1 || !var_sr.is_finite() || var_sr <= 0.0 {
        0.0
    } else {
        let nf = n_trials as f64;
        let z1 = norm_inv(1.0 - 1.0 / nf);
        let z2 = norm_inv(1.0 - 1.0 / (nf * std::f64::consts::E));
        var_sr.sqrt() * ((1.0 - EULER_GAMMA) * z1 + EULER_GAMMA * z2)
    };
    let denom = (1.0 - skew * sr_m + 0.25 * (kurt - 1.0) * sr_m * sr_m).max(1e-12).sqrt();
    norm_cdf((sr_m - sr_star) * ((n - 1) as f64).sqrt() / denom)
}

/// CSCV Probability of Backtest Overfitting (Bailey et al. 2017) with `n_blocks` even and `purge` boundary months.
pub fn pbo_cscv(cols: &[&[f64]], n_blocks: usize, purge: usize) -> f64 {
    let k = cols.len();
    if k < 2 || n_blocks < 4 || n_blocks % 2 != 0 || n_blocks > 14 {
        return f64::NAN;
    }
    let t = cols[0].len();
    let blen = t / n_blocks;
    if blen < purge + 3 || !cols.iter().all(|c| c.len() == t) {
        return f64::NAN;
    }
    let usable = blen * n_blocks;
    let half = (n_blocks / 2) as u32;
    let mut splits = 0usize;
    let mut overfit = 0usize;
    let mut is_buf = Vec::with_capacity(usable / 2);
    let mut oos_buf = Vec::with_capacity(usable / 2);
    let mut sr_oos = vec![0.0; k];
    for mask in 0u32..(1u32 << n_blocks) {
        if mask.count_ones() != half {
            continue;
        }
        let is_in_is = |i: usize| (mask >> (i / blen)) & 1 == 1;
        let mut is_idx = Vec::with_capacity(usable / 2);
        let mut oos_idx = Vec::with_capacity(usable / 2);
        for i in 0..usable {
            if is_in_is(i) {
                let lo = i.saturating_sub(purge);
                let hi = (i + purge).min(usable - 1);
                if (lo..=hi).all(is_in_is) {
                    is_idx.push(i);
                }
            } else {
                oos_idx.push(i);
            }
        }
        if is_idx.len() < 4 || oos_idx.len() < 4 {
            continue;
        }
        let (mut best_j, mut best_sr) = (0usize, f64::NEG_INFINITY);
        for j in 0..k {
            is_buf.clear();
            is_buf.extend(is_idx.iter().map(|&i| cols[j][i]));
            let sr = sharpe_monthly(&is_buf);
            if sr.is_finite() && sr > best_sr {
                best_sr = sr;
                best_j = j;
            }
            oos_buf.clear();
            oos_buf.extend(oos_idx.iter().map(|&i| cols[j][i]));
            sr_oos[j] = sharpe_monthly(&oos_buf);
        }
        if !best_sr.is_finite() || !sr_oos[best_j].is_finite() {
            continue;
        }
        let valid_k = sr_oos.iter().filter(|v| v.is_finite()).count();
        if valid_k < 2 {
            continue;
        }
        let target = sr_oos[best_j];
        let less = sr_oos.iter().filter(|&&v| v.is_finite() && v < target).count() as f64;
        let tied = sr_oos.iter().enumerate().filter(|&(j, &v)| j != best_j && v.is_finite() && v == target).count() as f64;
        let rank = 1.0 + less + 0.5 * tied;
        let w_bar = (rank / (valid_k + 1) as f64).clamp(1e-9, 1.0 - 1e-9);
        if (w_bar / (1.0 - w_bar)).ln() <= 0.0 {
            overfit += 1;
        }
        splits += 1;
    }
    if splits == 0 { f64::NAN } else { overfit as f64 / splits as f64 }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn norm_cdf_inv_round_trip() {
        for z in [-3.0, -1.96, -0.5, 0.0, 0.5, 1.96, 3.0] {
            let back = norm_inv(norm_cdf(z));
            // A&S 7.1.26 has 1.5e-7 probability error, amplified by 1/phi(3) ~= 225 -> ~3.4e-5 in z.
            assert!((back - z).abs() < 5e-5, "z={z} back={back}");
        }
        assert!((norm_cdf(1.96) - 0.975_002_1).abs() < 1e-6);
    }

    #[test]
    fn cbb_mean_detects_strong_positive_shift() {
        let x: Vec<f64> = (0..120).map(|i| 0.02 + if i % 2 == 0 { 0.005 } else { -0.005 }).collect();
        let (p, lo) = cbb_mean(&x, 6, 499, 42);
        assert!(p < 0.01, "p={p}");
        assert!(lo > 0.015, "lo={lo}");
    }

    #[test]
    fn cbb_sharpe_diff_detects_higher_sharpe() {
        let p_ret: Vec<f64> = (0..120).map(|i| 0.03 + if i % 2 == 0 { 0.004 } else { -0.004 }).collect();
        let b_ret: Vec<f64> = (0..120).map(|i| 0.005 + if i % 3 == 0 { 0.01 } else { -0.005 }).collect();
        let (diff, p) = cbb_sharpe_diff(&p_ret, &b_ret, 6, 499, 7);
        assert!(diff > 5.0, "diff={diff}");
        assert!(p < 0.05, "p={p}");
    }

    #[test]
    fn romano_wolf_is_monotone_and_spa_flags_winner() {
        let win: Vec<f64> = (0..100).map(|i| 0.03 + if i % 2 == 0 { 0.005 } else { -0.005 }).collect();
        let zero: Vec<f64> = (0..100).map(|i| if i % 2 == 0 { 0.01 } else { -0.01 }).collect();
        let lose: Vec<f64> = (0..100).map(|i| -0.02 + if i % 2 == 0 { 0.005 } else { -0.005 }).collect();
        let (rw, spa) = romano_wolf_spa(&[&win, &zero, &lose], 6, 499, 99);
        assert!(rw[0] < 0.02 && spa < 0.02, "rw={rw:?} spa={spa}");
        assert!(rw[0] <= rw[1] + 1e-12 && rw[1] <= rw[2] + 1e-12, "rw={rw:?}");
    }

    #[test]
    fn dsr_penalizes_more_trials_and_short_samples() {
        // With var_sr = 0.01 and n_trials = 50, SR* ~= 0.228 < 0.30, so longer samples raise DSR above 0.5.
        let d1 = dsr(0.30, 120, 0.0, 3.0, 1, 0.01);
        let d50 = dsr(0.30, 120, 0.0, 3.0, 50, 0.01);
        let dshort = dsr(0.30, 36, 0.0, 3.0, 50, 0.01);
        assert!(d1 > d50 && d50 > dshort && dshort > 0.5, "d1={d1} d50={d50} dshort={dshort}");
        assert!(d1 > 0.99);
        // When sr_m < SR* (var_sr = 0.04 -> SR* ~= 0.455 > 0.30), longer samples push DSR further below 0.5.
        let d_below_long = dsr(0.30, 120, 0.0, 3.0, 50, 0.04);
        let d_below_short = dsr(0.30, 36, 0.0, 3.0, 50, 0.04);
        assert!(d_below_long < d_below_short && d_below_short < 0.5, "long={d_below_long} short={d_below_short}");
    }

    #[test]
    fn pbo_is_zero_when_dominant_strategy_always_wins() {
        let good: Vec<f64> = (0..64).map(|i| 0.02 + if i % 2 == 0 { 0.001 } else { -0.001 }).collect();
        let mid: Vec<f64> = (0..64).map(|i| 0.005 + if i % 2 == 0 { 0.002 } else { -0.002 }).collect();
        let bad: Vec<f64> = (0..64).map(|i| -0.01 + if i % 2 == 0 { 0.003 } else { -0.003 }).collect();
        let pbo = pbo_cscv(&[&good, &mid, &bad], 8, 1);
        assert_eq!(pbo, 0.0);
    }

    #[test]
    fn tail_p95_matches_constant_gap() {
        // p = 0% monthly, s = w = 1% log return monthly -> 12m loss = exp(0.12) - 1
        let p = vec![0.0; 36];
        let s = vec![0.01; 36];
        let w = vec![0.01; 36];
        let [p95, ucb, es95] = tail_p95(&p, &s, &w, 6, 199, 11);
        let expected = 0.12f64.exp() - 1.0;
        assert!((p95 - expected).abs() < 1e-12 && (ucb - expected).abs() < 1e-12 && (es95 - expected).abs() < 1e-12);
    }

    #[test]
    fn cbb_rejects_short_series_and_avoids_degenerate_lcb_overflow() {
        // Fewer than 2*block observations -> cannot estimate CBB12 variance; must return NaN.
        let short = vec![0.01, -0.02, 0.03, -0.01, 0.02];
        let (ps, ls) = cbb_mean(&short, 12, 199, 5);
        assert!(ps.is_nan() && ls.is_nan(), "ps={ps} ls={ls}");
        let (ds, pds) = cbb_sharpe_diff(&short, &short, 12, 199, 5);
        assert!(ds.is_nan() && pds.is_nan(), "ds={ds} pds={pds}");
        // Single-spike series (like B&H net minus gross entry cost): p finite in [0,1], lcb never overflows.
        let mut spike = vec![0.0; 90];
        spike[0] = -0.003;
        let (p, lcb) = cbb_mean(&spike, 12, 499, 42);
        assert!(p.is_finite() && (0.0..=1.0).contains(&p), "p={p}");
        assert!(lcb.is_nan() || lcb.abs() < 10.0, "lcb overflowed: {lcb}");
    }
}

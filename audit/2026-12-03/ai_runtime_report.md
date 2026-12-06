# AI & Optional Dependency Runtime Report (2026-12-03)

- **Generated (UTC):** `2026-12-03T02:40:18Z` (consolidated & verified `2026-12-03T03:07:00Z`)
- **Host / GPU:** Windows 11 AMD64, 20 logical cores, `torch 2.12.1+cu130`, `CUDA=True`, `NVIDIA GeForce RTX 5070 Laptop GPU` (7.93 GiB VRAM).
- **Policy Guards:** `execution_allowed=false`, `controls.paper.enabled=false`, `rank_authority=false`, `promotion_applied=false`, `chronos2.enabled=false` (shadow-only), `lightgbm.enabled=false`, `ensemble.allow_dynamic_weights=false`, `local_files_only=true`, `allow_remote_download=false`.
- **Scope Separation:** Every `PASS` row below validates **real local runtime execution** (pinned local weights/libraries, zero mocks/stubs). Predictive accuracy and rank utility are evaluated separately in `rank_validation_report.md`.

## Verified Optional AI & Quant Runtime Matrix

| Component | Device | Status | Version | Weights / Artifact | Load (ms) | Infer (ms) | Peak RSS (MiB) | Peak VRAM (MiB) | Verification Details |
|---|---|---|---|---|---:|---:|---:|---:|---|
| `Chronos-2 (shadow)` | `cpu` | `PASS` | `2.3.2` | `models/chronos/chronos-2` (`f237a5492986b406` head1MiB) | 590.6 | 119.0 | n/a | 0.0 | shape=(1, 20, 3), finite=True, monotone `q10 <= q50 <= q90`=True, shadow-only |
| `Chronos-2 (shadow)` | `cuda` | `PASS` | `2.3.2` | `models/chronos/chronos-2` (`f237a5492986b406` head1MiB) | 513.7 | 17304.4 | n/a | 488.2 | shape=(1, 20, 3), finite=True, monotone=True, `cpu_gpu_max_abs_diff=7.63e-06` |
| `TimesFM-3.0 (TimesFM3Forecaster)` | `cpu` | `PASS` | `3.0.2` | `models/timesfm/timesfm-3.0-pytorch` (`d16c37ddb8cead3b` head1MiB) | 1931.4 | 172.6 | 1864.9 | 0.0 | `fc_shape=(20,)`, `q_shape=(20, 9)`, finite=True (exceeds 1,024 MiB core app RAM budget) |
| `TimesFM-3.0 (TimesFM3Forecaster)` | `cuda` | `PASS` | `3.0.2` | `models/timesfm/timesfm-3.0-pytorch` (`d16c37ddb8cead3b` head1MiB) | 1396.7 | 16651.4 | 2549.1 | 1294.0 | `fc_shape=(20,)`, `q_shape=(20, 9)`, finite=True, `cpu_gpu_max_abs_diff=7.63e-06` |
| `Toto-2.0-4m (TotoAdapter.forecast_etf)` | `cpu` | `PASS` | `2.0.0` | `models/toto/Toto-2.0-4m` | 4266.9 | 38.9 | n/a | 0.0 | `status=ok`, `exp=0.00708`, `q10=-0.06727`, `q50=0.00708`, `q90=0.07973` |
| `Toto-2.0-4m (TotoAdapter.forecast_etf)` | `cuda` | `PASS` | `2.0.0` | `models/toto/Toto-2.0-4m` | 110.9 | 14064.7 | n/a | 61.3 | `status=ok`, `cpu_gpu_exp_diff=3.06e-08`, monotone quantiles |
| `LightGBM` | `cpu` | `PASS` | `4.7.0` | in-memory tabular | 15.1 | 0.8 | n/a | n/a | `oos_corr=0.4548`, `n_train=1600`, `n_test=400` (`lightgbm.enabled=false` by default) |
| `skfolio (PortfolioOptimiser.solve)` | `cpu` | `PASS` | `1.12.9` | native solver | 0.0 | 891.7 | 978.2 | n/a | `sk_mean_variance`, `sk_min_cvar`, `sk_hrp` all sum to `1.0` |
| `ARCH (GARCH 1,1)` | `cpu` | `PASS` | `9.0.0` | native | 0.0 | 15.4 | n/a | n/a | `mean_5d_var=1.3475`, finite |
| `statsmodels (Markov regime)` | `cpu` | `PASS` | `0.15.0` | native | 0.0 | 443.1 | n/a | n/a | `status=available`, `prob=0.999880` |
| `FastEmbed (bge-small-en-v1.5-onnx-Q)` | `cpu` | `PASS` | `0.9.1` | `models/fastembed/bge-small-en-v1.5-onnx-Q` (`ab53e038fe10400f` head1MiB) | 332.6 | 29.1 | n/a | n/a | `dim=384`, offline local ONNX inference, top match accurate |
| `Docling (application.docling_worker)` | `cpu` | `PASS` | `2.150.0` | `models/docling` (offline child worker) | 0.0 | 11840.5 | 979.0 | n/a | `status=ok`, `pages=1`, extracted real PDF text without network calls |
| `EdgarTools` | `cpu` | `PASS` | `6.1.0` | offline XBRL standardization maps | 0.0 | 0.8 | n/a | n/a | Loaded all 5 GAAP/concept/display/section/total JSON mappings offline |
| `mcp` (MCP HTTP/stdio runtime) | `cpu` | `BLOCKED_NOT_INSTALLED` | `not_installed` | n/a | n/a | n/a | n/a | n/a | Optional `mcp>=2,<3` extra is not installed in `.venv`; live MCP HTTP server untested |
| `pypdf` | `cpu` | `BLOCKED_NOT_INSTALLED` | `not_installed` | n/a | n/a | n/a | n/a | n/a | Listed in `requirements-release-parsers.txt` (`pypdf==7.1.0`) but missing from `.venv` (`pdfplumber` + `docling` active) |
| `pip-audit` | `cpu` | `BLOCKED_NOT_INSTALLED` | `not_installed` | n/a | n/a | n/a | n/a | n/a | Listed in `requirements-release.txt` (`pip-audit==2.10.1`) but missing from `.venv`; blocks local CVE scan |

## Resource & Budget Conflicts Documented
- **§8 Peak RAM Budget vs Optional Foundation Models:** Core application peak RSS is `203.0 MiB` (`<= 1,024 MiB` budget, `PASS`), whereas loading optional `TimesFM-3.0` pushes process RSS to `1,864.9 MiB` (CPU) / `2,549.1 MiB` + `1,294.0 MiB` VRAM (CUDA). Optional foundation model inference must remain isolated in an explicit optional worker profile outside the `1,024 MiB` core app envelope.
- **Note on Default Configured Sizes:** `configs/model_settings.yaml` sets `toto.model_size: 1b` (`models/toto/Toto-2.0-1B`) and `timesfm` to `timesfm-2.5-200m-transformers`; this runtime pass validated `Toto-2.0-4m` and `TimesFM-3.0` (both present locally) on CPU and CUDA, leaving `Toto-2.0-1B` and `TimesFM-2.5-200m` runtime execution `INSUFFICIENT_EVIDENCE` for this session.

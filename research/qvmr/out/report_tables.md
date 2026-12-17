## Grade summary

| Period | Price grade (S&P 500) | Fundamental grade (S&P 500) |
|---|---|---|
| 1990-1999 | D | D |
| 2000-2009 | D | D |
| 2010-2015 | D | D |
| 2016-2019 | C | C |
| 2020-2026 | C | C |

## Grades by period: US S&P 500 universe (fja05680 membership)

| Period | Member-days | M1 matched % | M2 cap % | M3 priced % | M4 filing % | M4 filing or 90-day lag % | M5 classified exits % | M6 breaks | M7 removed − open pp | Price grade | Fundamental grade |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1990-1999 | 23475 | 49.6 | n/m | 99.2 | 43.6 | 43.6 | 0.0 | 4 | -73.8 | D | D |
| 2000-2009 | 59483 | 69.9 | n/m | 99.5 | 58.4 | 64.6 | 1.4 | 8 | -51.6 | D | D |
| 2010-2015 | 35855 | 84.6 | n/m | 100.0 | 79.2 | 81.9 | 31.0 | 9 | -33.9 | D | D |
| 2016-2019 | 24261 | 92.0 | n/m | 100.0 | 89.6 | 89.8 | 32.8 | 4 | -23.2 | C | C |
| 2020-2026 | 39794 | 98.2 | n/m | 100.0 | 96.3 | 96.3 | 59.4 | 1 | -7.3 | C | C |

n/m = not measurable (counts as not met). M6 counts price-series breaks (gap ≥ 60 days with |log jump| > ln 2) in the S&P-linked series; they are listed in `price_breaks.csv` and quarantined, not merged. 1990–1995 has no membership source, so the 1990–1999 row covers 1996–1999 only and is graded on that.

## Price quality by group and period

| Group | Period | Symbol-years | Rows / expected % | Expected basis | Non-positive | |r| > 50 % no split | Breaks | Dividends checked | Dividend agrees % | Unrecorded adjustments per 10k rows | Splits price-consistent % |
|---|---|---|---|---|---|---|---|---|---|---|---|
| sp500 | 1990-1999 | 4915 | 131.9 | SPY sessions | 0 | 289 | 4 | 12598 | 97.4 | 24.8 | 93.9 |
| sp500 | 2000-2009 | 7194 | 98.2 | SPY sessions | 0 | 1047 | 8 | 17173 | 94.0 | 15.5 | 90.6 |
| sp500 | 2010-2015 | 4743 | 98.5 | SPY sessions | 0 | 1435 | 9 | 12326 | 97.6 | 1.0 | 96.4 |
| sp500 | 2016-2019 | 3215 | 99.3 | SPY sessions | 0 | 1044 | 4 | 8751 | 99.2 | 0.9 | 95.5 |
| sp500 | 2020-2026 | 5339 | 99.8 | SPY sessions | 0 | 421 | 1 | 14062 | 99.4 | 6.8 | 92.6 |
| us_sample | 1990-1999 | 396 | 111.1 | SPY sessions | 0 | 89 | 0 | 382 | 99.7 | 171.8 | 72.0 |
| us_sample | 2000-2009 | 950 | 92.8 | SPY sessions | 0 | 681 | 3 | 879 | 79.1 | 98.3 | 64.2 |
| us_sample | 2010-2015 | 585 | 93.2 | SPY sessions | 0 | 358 | 1 | 828 | 95.9 | 69.6 | 75.0 |
| us_sample | 2016-2019 | 440 | 95.1 | SPY sessions | 0 | 295 | 6 | 627 | 97.0 | 34.5 | 61.5 |
| us_sample | 2020-2026 | 784 | 98.0 | SPY sessions | 0 | 647 | 2 | 720 | 99.6 | 49.6 | 80.0 |
| eu_sample | 1990-1999 | 171 | 68.1 | weekdays | 0 | 14 | 5 | 82 | 29.3 | 1998.8 | 100.0 |
| eu_sample | 2000-2009 | 735 | 79.7 | weekdays | 0 | 161 | 3 | 340 | 38.2 | 3760.9 | 100.0 |
| eu_sample | 2010-2015 | 913 | 78.2 | weekdays | 0 | 751 | 9 | 685 | 24.4 | 3476.2 | 81.2 |
| eu_sample | 2016-2019 | 785 | 82.2 | weekdays | 0 | 467 | 9 | 733 | 30.2 | 3028.3 | 73.9 |
| eu_sample | 2020-2026 | 1564 | 90.7 | weekdays | 0 | 1720 | 6 | 1739 | 30.7 | 3192.3 | 68.6 |

## Point-in-time fundamentals (S&P-linked symbols, quarterly statements)

| Period (period end) | Quarterly periods | With filing date % | Filing before period end | With key fields % | Lag p10 / p50 / p90 days (last year of period) |
|---|---|---|---|---|---|
| 1990-1999 | 16924 | 99.4 | 29 | 91.2 | 0 / 44 / 84 |
| 2000-2009 | 26917 | 84.5 | 19 | 94.9 | 9 / 37 / 57 |
| 2010-2015 | 18052 | 93.9 | 28 | 96.7 | 21 / 36 / 56 |
| 2016-2019 | 12129 | 98.3 | 22 | 98.1 | 21 / 35 / 56 |
| 2020-2026 | 19274 | 99.5 | 7 | 98.7 | 22 / 31 / 38 |

## Terminal exits (S&P removals)

| Period | Removals | Unmatched (no EODHD series over the interval) | Series ends within 10 days (terminal) | Terminal by reason: acquisition / bankruptcy / spin-off / migration / other / none |
|---|---|---|---|---|
| 1990-1999 | 120 | 108 | 5 | 0 / 0 / 0 / 0 / 0 / 5 |
| 2000-2009 | 276 | 188 | 32 | 3 / 0 / 0 / 0 / 0 / 29 |
| 2010-2015 | 113 | 54 | 24 | 20 / 0 / 1 / 0 / 1 / 2 |
| 2016-2019 | 108 | 44 | 24 | 21 / 0 / 0 / 0 / 0 / 3 |
| 2020-2026 | 142 | 18 | 48 | 35 / 0 / 0 / 0 / 3 / 10 |

A classified exit names the event type only. No local source gives the cash or share consideration, so no terminal return is verified (finding F-1 applies to the app as well).

## Listings and delistings (stocks, from the security master)

| Venue | Period | Priced symbol-years | Series ended | Ended and flagged delisted % | DelistedDate in period |
|---|---|---|---|---|---|
| US-major | 1990-1999 | 27274 | 771 | 100.0 | 747 |
| US-major | 2000-2009 | 62419 | 3322 | 100.0 | 3202 |
| US-major | 2010-2015 | 37895 | 1464 | 100.0 | 1408 |
| US-major | 2016-2019 | 27368 | 1926 | 100.0 | 1858 |
| US-major | 2020-2026 | 51697 | 5563 | 99.8 | 5371 |
| US-otc | 1990-1999 | 5652 | 0 | n/m | 0 |
| US-otc | 2000-2009 | 34248 | 0 | n/m | 0 |
| US-otc | 2010-2015 | 38265 | 1 | 100.0 | 1 |
| US-otc | 2016-2019 | 31850 | 0 | n/m | 0 |
| US-otc | 2020-2026 | 71432 | 488 | 2.5 | 26 |
| Europe (18 venues) | 1990-1999 | 17135 | 1 | 100.0 | 0 |
| Europe (18 venues) | 2000-2009 | 75131 | 6 | 100.0 | 0 |
| Europe (18 venues) | 2010-2015 | 93574 | 542 | 100.0 | 0 |
| Europe (18 venues) | 2016-2019 | 80884 | 2997 | 99.9 | 0 |
| Europe (18 venues) | 2020-2026 | 157848 | 8695 | 99.1 | 0 |

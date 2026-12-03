# Resilience, Fault-Injection & Recovery Report (2026-12-03)

- **Generated (UTC):** `2026-12-03T02:50:59.203097+00:00`
- **Isolation:** Executed exclusively on disposable scratch directories; zero production or `work2` writes.

| Drill | Status | Evidence |
|---|---|---|
| `DRILL-01 Transaction Rollback Atomicity` | `PASS` | rolled_back=True, pre_existing={'balance': 40000.0}, uncommitted_leaked=None |
| `DRILL-02 Corrupt DB Backup/Restore & RPO/RTO` | `PASS` | backup_ms=5.5, restore_RTO_ms=111.9, RPO=0_bytes, sha_match=True |
| `DRILL-03 Encrypted Backup Wrong-Key Rejection & Restore` | `PASS` | wrong_key_valid=False, right_key_ok=True |
| `DRILL-04 3-Gen Incremental Chain Retention Protection` | `PASS` | b1_exists=True, b2_exists=True, b3_exists=True, removed=0 |
| `DRILL-05 Corrupt SQLite File Fail-Closed` | `PASS` | failed_closed=True, exc=DatabaseError |
| `DRILL-06 Long-Duration 24h/72h Soak` | `INSUFFICIENT_EVIDENCE` | No 24h or 72h continuous wall-clock soak executed during this bounded session; must be run separately on an isolated runner before claiming unattended soak readiness. |

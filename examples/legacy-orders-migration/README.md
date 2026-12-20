# Legacy Orders Migration Example

This runnable example demonstrates reconciling a fictional legacy orders export
(`legacy_orders.csv`) against a migrated orders table (`orders.csv`) with
different column names, timezone representations, null tokens, and rounding
drift. All data is synthetic.

## Run it

From the repository root:

```bash
# Terminal summary (exits with code 1 because discrepancies exist)
datareconcile run \
  examples/legacy-orders-migration/legacy_orders.csv \
  examples/legacy-orders-migration/orders.csv \
  --mapping examples/legacy-orders-migration/mapping.yaml

# Deterministic JSON report
datareconcile run \
  examples/legacy-orders-migration/legacy_orders.csv \
  examples/legacy-orders-migration/orders.csv \
  --mapping examples/legacy-orders-migration/mapping.yaml \
  --format json --output /tmp/legacy-orders-report.json

# Self-contained HTML report
datareconcile run \
  examples/legacy-orders-migration/legacy_orders.csv \
  examples/legacy-orders-migration/orders.csv \
  --mapping examples/legacy-orders-migration/mapping.yaml \
  --format html --output /tmp/legacy-orders-report.html
```

## What it demonstrates

### Tolerated differences (not reported)

* **ORD-1001**: whitespace and casing in email, decimal drift of `0.004`
  (within the `0.01` tolerance on `amount_eur`), naive `Europe/Madrid`
  summer timestamp (`2026-05-10T10:30:00`) matching UTC
  `2026-05-10T08:30:00Z`, boolean `1` matching `true`, and null token
  `N/A` matching empty string.
* **ORD-1002**: winter `Europe/Madrid` naive timestamp (UTC+1) matching UTC,
  boolean `0` matching `false`, casefolding and whitespace trimming.
* **ORD-1003**: `.000Z` fractional zeros normalized to `Z`, `yes` matching
  `true`, and `NULL` matching `-`.

### Discrepancies (5 reported)

(Keys appear in lowercase because `casefold_strings: true` is enabled in `mapping.yaml`.)

| Key | Kind | Details |
| --- | --- | --- |
| `ord-1004` | `VALUE_MISMATCH` | `amount_eur`: `310.00 -> 315.00`; `is_shipped`: `false -> true` |
| `ord-1005` | `MISSING_IN_TARGET` | Present in `legacy_orders.csv`, absent from `orders.csv` |
| `ord-1006` | `VALUE_MISMATCH` | `customer_email`: `dmitri.k@example.com -> dmitri.wrong@example.com` |
| `ord-1007` | `DUPLICATE_SOURCE_KEY` | Appears twice in `legacy_orders.csv` |
| `ord-1008` | `EXTRA_IN_TARGET` | Exists only in `orders.csv` |

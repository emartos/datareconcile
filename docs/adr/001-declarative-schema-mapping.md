# ADR 001: Declarative schema mapping

- Status: Accepted
- Date: 2026-12-18

## Context

DataReconcile compares a source dataset with a target dataset that was produced
by a migration. The two datasets rarely share column names, and the same logical
value is often stored differently: "1,234.50" versus "1234.5", timestamps in
different time zones, or different spellings of null ("", "NULL", "N/A").

The tool needs a way to describe, for each migration:

- which source column corresponds to which target column;
- which columns form the record key on each side;
- the logical type each column is normalized to before comparison;
- how raw values are normalized (trimming, case, null tokens, decimal scale,
  assumed time zone);
- how much numeric difference is acceptable per column.

## Decision

Mappings are **declarative YAML files**, parsed into the immutable
SchemaMapping domain model (src/datareconcile/models.py). The mapping is data,
not code: it can be reviewed, versioned next to the migration, and reused.

File format, as read by datareconcile.mapping.load_mapping (an optional
top-level version: 1 is accepted for forward compatibility):

    name: legacy-orders
    source_key: order_id
    target_key: id
    columns:
      - { source: order_id, target: id, type: integer, nullable: false }
      - { source: cust_name, target: customer_name, type: string }
      - { source: amount, target: total, type: decimal }
      - { source: created, target: created_at, type: datetime }
    normalization:
      trim_strings: true
      casefold_strings: false
      null_tokens: ["", "NULL", "null"]
      decimal_places: 2
      assume_timezone: UTC
    tolerances:
      - { column: total, absolute: "0.01" }

Rules enforced by the domain model:

- Column names and the mapping name must be non-empty.
- Source columns and target columns are each mapped at most once.
- source_key and target_key must be among the mapped columns.
- A tolerance refers to a **target** column, and that column must be numeric
  (integer or decimal).
- Tolerance bounds are Decimal values. They may be written as quoted strings
  in YAML; floats are rejected so that a value such as 0.1 cannot silently
  become a binary approximation.

## Alternatives considered

- **Mapping defined in Python code.** More expressive, but it requires writing
  and reviewing code for every migration, and it cannot be validated or diffed
  as plain data.
- **Inferring the mapping automatically** (by name similarity or value
  overlap). Convenient for exploration, but inference is not reproducible and
  can hide real migration errors behind a "best guess". It may be added later
  as a helper that *proposes* a YAML mapping for a human to review.
- **Embedding the mapping in CLI flags.** Works for trivial renames, but keys,
  types, normalization and tolerances do not fit well on a command line.

## Consequences

- The domain model validates a mapping once, at load time, so the engine can
  assume a consistent mapping.
- The YAML loader converts YAML scalars carefully: it uses a SafeLoader
  subclass that never builds Python floats, rejects unquoted floats with their
  line and column, rejects unknown keys with a close-match suggestion, and
  prefixes every error with the file path.
- Mappings are part of the reconciliation input, so reports record the mapping
  name to make results traceable.

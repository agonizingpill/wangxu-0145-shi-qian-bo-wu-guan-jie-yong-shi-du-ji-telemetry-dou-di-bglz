# Persistent state

SQLite uses WAL and foreign keys. Each successful command writes one runtime event inside the same transaction as its domain changes. The audit process appends a deterministic digest to its ordered event chain without storing request bodies.

The storage process creates a consistent SQLite backup and checks its integrity before atomically replacing `latest.snapshot`. Copy it outside the active volume before removing the volume. Restore to a separate database while the service is stopped, open the copy and run `PRAGMA integrity_check` before switching the configured path.

Schema initialization applies the root domain schema once. Ordered migration files are named by their intended application order and are applied under a write lock.

Migration `060_handovers.sql` rebuilds `humidity_samples` so `observed_at` keeps epoch milliseconds (legacy whole-second rows are multiplied by 1000) and adds `handover_trips`. The handover primary key is the canonicalized loan pair, with separate indexes on each participating loan so the per-slip handover lookup is a single indexed point query; the `handover_at % 1000 = 800` check enforces the whole-second 800 ms arrival slot at the storage boundary.

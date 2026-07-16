# Task 3 report — atomic staging allocation

Implemented a shared rollback journal for staging allocation. `ResolveStagingItems`
now collects every `AllocationResult`, rejects failed allocation for identity
resolution, and invokes the journal rollback before the SQLAlchemy rollback. A
successful filesystem move/copy therefore cannot leave the database in a failed
transaction state; unresolved items remain unresolved on allocation failure.

`StagingAllocationService.rollback_allocations` is also available to callers
which own a transaction boundary. Existing ingestion allocation rules and the
canonical/secondary-copy behavior are unchanged.

Verification (`gpu_env`, focused): **21 passed, 2 warnings**
(`test_staging_allocation_service.py`, `test_grpc_staging.py`,
`test_organizer.py`; `--basetemp D:\\tmp\\fvpytest-task3r`). Coverage includes
the actual RPC commit-failure rollback (source restored and staging unresolved),
restart reconciliation after interruption, batch item-two failure rollback,
organizer copy failure, collision destination updates, and retention of the
journal when copy cleanup fails. Warnings are the existing nullable staging
preview warnings.

The journal is durable at `<output_dir>/.facevault-allocation-journal.json`,
written atomically and removed after commit/rollback. `init_db` reconciles any
unfinished entries during startup, restoring canonical sources and removing
secondary copies. A restart-recovery test covers this path.

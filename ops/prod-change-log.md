# Production change log

One entry per change to the production database, written by the person
responsible for it. Complete the evidence fields below before running
`./ops/prod-migrate.sh --apply`.

---

## Change 1 — reservation integrity repair and database enforcement

**Date / operator**

- Draft prepared: 2026-12-05.
- Operator: not recorded in this repository review; enter the actual operator
  before approval.
- Status: **PRE-APPLY DRAFT — NOT EXECUTED**.

**What is being changed and why**

The incident reports and source review indicate that reservation state can
become inconsistent across the reservation row, session capacity, and audit
trail. The current service implementation has several concrete gaps:

- `reserve()` dereferences a missing session instead of returning the required
  `404 Session not found`.
- It does not reject an already-active reservation for the same user/session.
- It decrements `available_slots` without serializing competing bookings or
  relying on a database uniqueness rule, so concurrent requests can overbook.
- It commits the reservation and slot decrement before inserting the audit row.
  An audit-write failure can therefore leave a partially recorded operation.
- `cancel()` does not verify that the requesting user owns the reservation.
- Repeated cancellation can increment `available_slots` and write additional
  cancellation audit rows.
- The `/api/reservations/me?status=active` query does not currently add an
  `active` status predicate.

The intended change is confined to the backend and persistence layer. Preserve
the existing public API paths, methods, status codes, response fields, service
module/function signatures, model/table names, and stored status strings.

The production data migration must repair records in place. It must not delete
reservations or change their IDs, user IDs, session IDs, or `created_at` values.
The repair policy follows the product rules:

1. For duplicate active reservations belonging to the same user and session,
   keep the earliest `created_at`; use the lower reservation ID to break ties.
2. After duplicate removal, if a session still exceeds capacity, keep the
   earliest active reservations in that same order up to capacity.
3. Mark only the displaced reservations as `cancelled`, using one shared
   migration timestamp for their `cancelled_at` values. Do not create user
   cancellation audit rows for system repairs.
4. Recalculate every session's `available_slots` as capacity minus its final
   active-reservation count.
5. Preserve all existing audit rows and all other reservation fields.
6. Add database-level enforcement for one active reservation per
   (user_id, session_id), and for `available_slots` to remain between zero and
   `capacity`. Add a new Alembic revision on top of production's
   `0001_initial`; do not rewrite or rename that applied revision.

The application changes must make reservation state, session capacity, and the
corresponding audit row commit or roll back together. Booking must be safe under
concurrency; cancellation must be owner-checked and idempotent.


**Learning-clone implementation status**

The implementation is being developed on branch `fix/reservation-integrity`.
The following code changes are present in that branch:

- `backend/app/services/reservation_service.py`: session-row locking,
  duplicate-active rejection, capacity calculation from active rows, one
  transaction for reservation/capacity/audit, owner-checked cancellation, and
  idempotent repeated cancellation.
- `backend/app/api/reservations.py`: missing-session `404`, conflict `409`,
  and an explicit status predicate for both dashboard filters.
- `backend/app/models.py`: partial unique index metadata and the slot upper
  bound check constraint.
- `backend/migrations/versions/0002_reservation_integrity.py`: new revision
  based on `0001_initial`; deterministic duplicate and capacity repair,
  one shared timestamp, slot recalculation, and database constraints.
- `tests/test_reservation_integrity.py`: regression coverage for missing
  sessions, full capacity, ownership, cancellation idempotency, dashboard
  filtering, audit rollback, concurrent bookings, and installed constraints.

**Execution evidence:** these edits were committed to the learning branch, but
the PostgreSQL test runner and local snapshot rehearsal have not yet been run
from this repository-editing environment. Do not mark those checks as passed
until they have been executed locally and their actual output reviewed.
No production dry run or production apply was run. The production change log
remains a pre-apply plan, not a completed production record.

**What the dry run showed**

**NOT RUN — no production dry run was executed during this review. Do not apply
this change based on this draft.**

After implementation and local rehearsal, run:

```bash
./ops/prod-migrate.sh --dry-run
```

Replace this section with facts copied from the actual output and generated
`ops/dry-runs/*.diff` file:

- Dry-run timestamp / diff filename: **PENDING**
- Production revision before migration: **PENDING**
- Proposed revision after migration: **PENDING**
- Number of reservations changed to cancelled: **PENDING**
- Reservation IDs changed, grouped by session: **PENDING**
- Sessions whose `available_slots` values change, with before/after values:
  **PENDING**
- Invariant-check results against the migrated copy: **PENDING**
- Unexpected changes or anomalies: **PENDING / explicitly state “none” only
  after reviewing the output**

Important limitation: the current dry-run diff's `state_dump()` compares
reservation ID/status/cancellation time and session available-slot counts. It
does not, by itself, prove that every other reservation column and every
existing audit row stayed unchanged. Supplement the review with read-only
before/after checks for reservation identity fields and audit-row contents or
counts. Do not describe the dry run as a complete row-by-row database diff.

**Rehearsed locally?**

**NOT RUN during this review.**

Before production approval:

1. Restore the sanitized snapshot into the disposable local database with
   `./ops/local-restore-snapshot.sh`. This replaces local data only.
2. Run the new migration against that restored snapshot:
   `(cd backend && alembic upgrade head)`.
3. Run the backend regression suite using the supported test runner:
   `./scripts/test-postgres.sh`.
4. Verify the repaired records, deterministic tie-breaking, slot counts,
   database constraints, and migration idempotency.

Record the actual run date, commands, test results, and any limitations here.
The snapshot is an extract, not a full production copy; a successful local
rehearsal proves the migration runs against the sample, not that production
contains no additional edge cases.

- Rehearsal timestamp: **PENDING**
- Migration result / resulting revision: **PENDING**
- Test result: **PENDING**
- What the snapshot did not cover: production-only rows and any data patterns
  absent from the sanitized extract.

**Backup / rollback plan**

Before applying:

- Confirm that the production checkpoint is current and successful. The
  operations helper stores the checkpoint at `ops/.prod-restore.sql`; the
  checkpoint is written through a temporary file and replaces the previous
  checkpoint only after `pg_dump` succeeds. A failed checkpoint preserves the
  previous dump and creates a failure marker.
- Record the checkpoint timestamp and verify that the checkpoint command
  completed successfully. Do not hand-edit the checkpoint or treat a stale
  checkpoint as current.
- Confirm the migration performs the data repair and constraint creation in a
  transaction, so a failure rolls back the repair and leaves the applied
  Alembic revision unchanged. Avoid non-transactional DDL or external side
  effects in this migration.

Rollback/recovery:

- Do not reset, recreate, seed, or restore the production database as a routine
  rollback. Production must remain available, and the repository provides no
  ordinary production reset path.
- If the migration fails, stop and inspect the actual database revision and
  affected records before retrying. Do not assume that a failed command means
  nothing changed unless the migration's transactional behavior and database
  state confirm it.
- If a successful migration has an incorrect result, prefer a reviewed,
  forward corrective migration. Restoring the checkpoint is a disaster-recovery
  action only, subject to an approved recovery procedure and availability plan;
  the checkpoint file alone is not a complete, tested rollback procedure.

- Checkpoint timestamp / evidence: **PENDING**
- Checkpoint file verified: **PENDING**
- Recovery owner / escalation path: **PENDING**

**Verification after the change**

**NOT RUN — production has not been modified.**

After a successful apply, run:

```bash
./ops/prod-verify.sh
```

Record the actual output and inspect `ops/prod-verify-report.json`. The
provided verifier checks:

- no duplicate active reservation for a user/session;
- active reservations do not exceed session capacity;
- `available_slots` equals capacity minus active reservations;
- `available_slots` is within the allowed range;
- cancelled reservations have `cancelled_at`;
- active reservations do not have `cancelled_at`;
- reservation statuses are valid.

Also perform read-only, targeted checks that the standard verifier does not
fully cover:

- reservation IDs, user IDs, session IDs, and `created_at` values are preserved;
- only the intended reservations changed status and cancellation timestamp;
- pre-existing audit rows are unchanged and no repair-generated user audit rows
  were added;
- the partial unique index and capacity check constraint exist and reject
  invalid future writes;
- the public API still returns the required response shapes and status codes;
- a repeated cancellation does not release a second place or add another audit
  row, and a non-owner cannot cancel another user's reservation.

- Production revision after apply: **PENDING**
- Verification report status: **PENDING**
- Seven standard invariant checks: **PENDING**
- Additional preservation / constraint checks: **PENDING**
- API smoke/regression checks: **PENDING**
- Follow-up actions: **PENDING / explicitly state “none” only after review**

**Outcome**

**NOT APPLIED.** This is a pre-apply change plan, not evidence of a completed
production operation. Approval is blocked until the migration is implemented,
the local rehearsal and tests pass, the real production dry-run diff is reviewed
and recorded above, and the checkpoint is confirmed. After apply, replace this
outcome with the actual timestamp, revision, verification result, and operator.

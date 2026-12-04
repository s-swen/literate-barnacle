# SlotWise Incident — Implementation TODO

> **Goal:** Restore reliable reservation behavior, protect the database from invalid states, and repair production history in place without breaking the existing API or losing records.
>
> **Recommended execution order:** Understand the system → reproduce failures → fix transactional behavior → add database guarantees → test → rehearse migration and repair → apply to production → verify and document.

This checklist is based on the repository's README, product rules, OVERVIEW, current service/model code, visible tests, and operations guide. Treat the support cases as symptoms, not as proof of a particular root cause. Confirm each diagnosis with a reproduction before changing code.

---

## 0. Protect the boundaries before investigating

- [ ] Read `README.md`, especially **What must stay compatible**, **Product rules**, **Environments**, and **The production environment**.
- [ ] Read `OVERVIEW.md` to understand that the exercise assesses investigation, AI-agent collaboration, correctness under concurrency, and safe production operations.
- [ ] Read `ops/README.md` before running any production command, because production is not resettable and the supported migration path records the operation.
- [ ] Read the existing `ops/prod-change-log.md` template and understand that it must be completed before the production apply step.
- [ ] Run `git status` and record the starting state so that pre-existing changes are not overwritten or confused with incident work.
- [ ] Treat `slotwise_local` as the development database, `slotwise_test` as disposable test infrastructure, and `slotwise_prod` as protected production data.
- [ ] Never point the destructive test fixture at production, even if an environment override is present. Preserve the `assert_not_production(..., allow_override=False)` protection in `tests/conftest.py`.
- [ ] Do not run `./ops/prod-psql.sh --role app` for ad hoc writes, because that bypasses the audited migration workflow.
- [ ] Do not edit the protected environment, run harness, migration harness, or production audit trail files. If a file is write-protected, treat that as an intentional boundary rather than trying to work around it.
- [ ] Keep the frontend out of scope. Use it only as an observation and reproduction surface; make the implementation changes in the backend and persistence layer.

## 1. Map the current application before changing it

- [ ] Trace the request path from `backend/app/api/reservations.py` through `backend/app/services/reservation_service.py` to the SQLAlchemy models and PostgreSQL tables.
- [ ] Read `backend/app/api/sessions.py` and confirm how session capacity and `available_slots` are returned to clients.
- [ ] Read `backend/app/api/reservations.py` and record the current routes, response models, status codes, and exception-to-HTTP mappings.
- [ ] Read `backend/app/services/reservation_service.py` and list every public function, keyword-only argument, return type, and exception that external tests may import.
- [ ] Read `backend/app/models.py` and map `EventSession`, `Reservation`, and `ReservationAudit` to the existing `sessions`, `reservations`, and `reservation_audits` tables.
- [ ] Read `backend/app/db.py` and understand the PostgreSQL-only engine validation, `pool_pre_ping`, production guard, and request-scoped session lifecycle.
- [ ] Read `backend/app/main.py` and verify that `create_app(database_url)` exposes both `app.state.engine` and `app.state.SessionLocal`.
- [ ] Read `backend/app/schemas.py` and record the existing response fields. Add optional fields only when useful; do not rename, remove, or change the types of existing fields.
- [ ] Read `backend/app/seed.py` and confirm that `seed(db)` adds demo data to an already-migrated database rather than creating or resetting a schema.
- [ ] Read `tests/conftest.py` and preserve its production guard and truncate-and-seed behavior. Add fixtures only when they make a meaningful test easier to express.
- [ ] Inspect the existing visible tests to understand the expected API behavior, but do not assume that passing them is sufficient. The README explicitly warns that external tests will exercise contracts and edge cases that are not visible.
- [ ] Inspect the existing Alembic configuration and `backend/migrations/versions/0001_initial.py`. Treat revision `0001_initial` as immutable because it has already been applied in production.

## 2. Establish a safe baseline and reproduce the incident

- [ ] Run `./scripts/run-local.sh` and confirm that the local database migrates, demo data is seeded, and the FastAPI application starts.
- [ ] Open the UI at `http://localhost:8080/` and the API documentation at `http://localhost:8080/docs` to understand the observable user flows.
- [ ] Reproduce a normal reservation and inspect the response, the Dashboard, the session's remaining capacity, the reservation row, and its audit rows.
- [ ] Reproduce a repeated reservation request for the same user and session. Confirm whether the second request incorrectly creates another active reservation or consumes another slot.
- [ ] Reproduce a cancellation and then repeat the same cancellation. Compare the response body, `cancelled_at`, `available_slots`, and audit-row count after both requests.
- [ ] Attempt to cancel another user's reservation and confirm that the response is indistinguishable from a missing reservation.
- [ ] Attempt to reserve a nonexistent session and confirm that the API returns the required `404` response with `{"detail": "Session not found"}`, rather than an internal server error.
- [ ] Use the sanitized request log as a lead. The slow first booking followed by a fast retry suggests that the client may retry after a successful but slow response, while the two successful cancellation responses suggest that repeated cancellation is not currently idempotent.
- [ ] Reproduce concurrent reservations against a session with very limited capacity. Use independent database sessions or concurrent HTTP requests so that the test actually exercises transaction interleaving.
- [ ] Capture the database state before and after each reproduction. Include reservation counts, statuses, available slots, and audit rows so that the defect is demonstrated rather than inferred.
- [ ] Record each confirmed defect, its smallest reproduction, the violated product rule, and the relevant code path before implementing a fix.

## 3. Fix reservation creation as one atomic operation

- [ ] Make a missing session an explicit `ReservationNotFound` outcome before reading `available_slots`. The current service dereferences the result of `db.get(...)` without first checking whether the session exists.
- [ ] Make the service reject a second active reservation for the same user and session with `ReservationConflict`. A rejected duplicate must not change any row or write an audit record.
- [ ] Protect the session's capacity decision with a database row lock, normally by selecting the session using `SELECT ... FOR UPDATE`. A normal read followed by a decrement is not sufficient when concurrent requests can read the same remaining capacity.
- [ ] After acquiring the session lock, check for an existing active reservation and check that capacity remains. Keep the lock until the reservation, capacity update, and audit row have been committed together.
- [ ] Use a conditional update or an equivalent locked update so that `available_slots` cannot be decremented below zero, even if the service code is later changed.
- [ ] Create the reservation, decrement `available_slots`, and insert the `created` audit row inside the same transaction.
- [ ] Commit exactly once after all three changes have succeeded. The current implementation commits the reservation and capacity change before inserting the audit row, which can leave a successful booking without its required audit record if the second commit fails.
- [ ] Roll back the whole unit of work if any insert, update, constraint, or audit operation fails. Do not catch an error and return success while leaving part of the operation committed.
- [ ] Refresh or otherwise obtain the persisted reservation state only after the successful transaction, while preserving the public service signature and response behavior.
- [ ] Keep the stored reservation status as `"active"` and the audit action as `"created"`; do not introduce new status or action strings that break existing data or clients.
- [ ] Decide how a database uniqueness violation maps to the existing conflict exception and HTTP `409` response. Handle only the expected integrity conflict; do not turn unrelated database failures into misleading client conflicts.

## 4. Fix cancellation ownership, idempotency, and atomicity

- [ ] Make cancellation look up a reservation only when both its ID and the requesting user's ID match. A reservation owned by another user must produce the same `ReservationNotFound` outcome as a nonexistent reservation.
- [ ] Ensure the ownership check happens before any mutation. A forbidden cancellation must not alter the reservation, session capacity, or audit table.
- [ ] Make the cancellation path safe when two requests target the same reservation concurrently. Lock the relevant session and reservation rows in a consistent order, then re-check the reservation state before changing it.
- [ ] If the reservation is already cancelled, return its existing representation without changing `cancelled_at`, increasing `available_slots`, or writing another audit row.
- [ ] If the reservation is active, set its status to `"cancelled"`, set `cancelled_at` once, release exactly one place, and insert exactly one `cancelled` audit row.
- [ ] Keep the status change, slot increment, and cancellation audit insertion in one transaction with one commit.
- [ ] Ensure the same user can create a new reservation after cancellation when capacity remains. The new reservation must have a new ID; the historical cancelled reservation must remain in the database.
- [ ] Keep the cancellation response body stable across the first successful cancellation and all repeated cancellations, as required by the product rules.
- [ ] Preserve the existing `ReservationNotFound` exception type and public function signature so that the API layer and external tests remain compatible.

## 5. Make the database enforce the invariants it can enforce

- [ ] Add a PostgreSQL partial unique index on `(user_id, session_id)` for rows whose status is `'active'`. This makes it impossible to store two active reservations for the same user and session, while still allowing any number of historical cancelled reservations.
- [ ] Add or strengthen a check constraint requiring `capacity >= 0` and `0 <= available_slots <= capacity`. The current model has separate nonnegative checks but does not prevent `available_slots` from exceeding `capacity`.
- [ ] Keep the reservation status constraint limited to the established values `'active'` and `'cancelled'`.
- [ ] Consider whether additional indexes improve the actual query paths, especially the active-reservation lookup by user and session. Avoid adding indexes without a clear query or integrity purpose.
- [ ] Do not try to express a cross-table active-reservation count using an ordinary PostgreSQL `CHECK` constraint. A check constraint cannot safely enforce an aggregate over rows in another table; enforce capacity through the locked transactional service operation, and use a trigger only if a deliberate database-level cross-table guarantee is required.
- [ ] Keep the model declarations and migration definitions aligned so that new local databases and production upgrades converge on the same schema.
- [ ] Add the constraints through a new Alembic revision. Never modify, rename, or regenerate `0001_initial.py`.
- [ ] Verify that the partial unique index permits a cancelled historical row and a later new active row for the same user and session.
- [ ] Verify directly with SQL that PostgreSQL rejects an out-of-range `available_slots` value and a second active reservation for the same user and session.

## 6. Repair historical production records in the new migration

- [ ] Design the repair as a deterministic, set-based database operation in the new migration, rather than as a one-off manual production script.
- [ ] Ensure the repair runs before adding constraints that would reject the historical inconsistencies. The migration should first make existing rows valid and only then install the new database guarantees.
- [ ] Identify duplicate active reservations by `(user_id, session_id)`. For each duplicate group, keep the row with the earliest `created_at`; when timestamps tie, keep the lower reservation `id`.
- [ ] Mark every other active reservation in each duplicate group as `"cancelled"` and assign the same repair timestamp to every row changed by the repair.
- [ ] After duplicate-user cleanup, identify sessions whose remaining active reservation count exceeds capacity. Keep the earliest active reservations up to capacity using the same `created_at`, then `id`, ordering, and cancel the remainder.
- [ ] Use one captured timestamp for the entire repair operation so that every reservation cancelled by the repair has the same `cancelled_at`.
- [ ] Do not insert user cancellation audit rows for repair-driven cancellations. The product rules explicitly state that no user performed those cancellations.
- [ ] Do not delete or recreate reservations. Preserve every reservation's ID, user ID, session ID, and `created_at`.
- [ ] Do not rewrite existing audit rows. The repair must leave every existing audit record exactly as it was.
- [ ] Recalculate each session's `available_slots` as `capacity - active reservation count` after the reservation cleanup. Update only sessions whose stored value is wrong.
- [ ] Make the repair and constraint creation part of the same transactional migration where PostgreSQL and the migration operations permit it. A failed migration must roll back both the data changes and the revision update.
- [ ] Make the migration safe to run through the normal Alembic revision process. After a successful upgrade, running `alembic upgrade head` again must make no further data changes.
- [ ] Test tie-breaking explicitly, including two reservations with the same `created_at` and different IDs.
- [ ] Test a session with no active reservations, a session exactly at capacity, a session below capacity, and a session over capacity.
- [ ] Test a user with duplicate active reservations across one session and confirm that only the earliest reservation remains active.
- [ ] Test that repair-driven cancellations do not create audit rows and that pre-existing audit rows remain unchanged.

## 7. Build regression tests around the product rules

- [ ] Add a test proving that a normal reservation creates one active reservation, decrements availability once, and writes exactly one `created` audit row.
- [ ] Add a test proving that a repeated active reservation returns HTTP `409` and leaves reservation count, availability, and audit count unchanged.
- [ ] Add a test proving that a missing session returns the exact required `404` detail and leaves all tables unchanged.
- [ ] Add a concurrency test in which more requests compete for a session than there are available places. Assert that the final active count never exceeds capacity and that availability never becomes negative.
- [ ] Add a test proving that only the reservation owner can cancel it and that another user's request receives the same `404` as a nonexistent reservation.
- [ ] Add a test proving that the first cancellation changes the status, sets `cancelled_at`, increments availability once, and creates one cancellation audit row.
- [ ] Add a test proving that repeating a cancellation returns the same response body and does not change the original timestamp, availability, or audit count.
- [ ] Add a concurrent repeated-cancellation test to prove that two requests cannot release the same place twice or create duplicate cancellation audit rows.
- [ ] Add a test proving that a user can reserve again after cancellation and receives a new reservation ID while the old cancelled row remains.
- [ ] Add tests proving that the Dashboard's active and cancelled lists are filtered to the authenticated user and the requested status.
- [ ] Add transaction-failure tests that force the audit insert or a later database operation to fail, then verify that the reservation and session changes are rolled back too.
- [ ] Add direct database tests for the partial unique index and the session slot range constraint. Test the PostgreSQL behavior rather than only testing application validation.
- [ ] Add migration tests using deliberately inconsistent historical rows. Assert the exact rows that remain active, the exact rows that become cancelled, the repaired slot counts, and the preservation of IDs and audit rows.
- [ ] Keep tests deterministic. Use explicit timestamps and IDs for repair ordering, and use independent database sessions for concurrency tests.
- [ ] Preserve all existing visible tests and the fixture safety guard. Do not weaken an assertion simply because a correct implementation exposes a defect in the old behavior.

## 8. Verify local application behavior and API compatibility

- [ ] Run `./scripts/test-postgres.sh` after each coherent implementation milestone, not only at the end.
- [ ] Run the full test suite again after the final migration and service changes.
- [ ] Start the app with `./scripts/run-local.sh` and repeat the UI and API reproductions that originally exposed the incident.
- [ ] Verify the reservation creation route remains nested beneath the session URL and that all existing HTTP methods, paths, status codes, and response fields remain unchanged.
- [ ] Verify authentication still uses the `X-User-ID` header and that the demo users continue to work.
- [ ] Verify `create_app(database_url)` still exposes `app.state.engine` and `app.state.SessionLocal`, and that `app.db.Base.metadata` includes every model table.
- [ ] Verify that the service module, public function names, keyword arguments, and exception types remain stable.
- [ ] Verify that `app.seed.seed(db)` works against an already-migrated local database and does not attempt to create tables.
- [ ] Verify that `./scripts/run-local.sh` and `./scripts/test-postgres.sh` still work with the existing lock files. Prefer installed dependencies and avoid unnecessary dependency changes.
- [ ] Inspect `git diff` and `git status` to ensure that only intended backend, migration, test, and required operations artifacts changed.

## 9. Rehearse the production repair before touching production

- [ ] Start with the production read-only inspection commands: `./ops/prod-up.sh`, `./ops/prod-status.sh`, and read-only queries through `./ops/prod-psql.sh`.
- [ ] Record the current production Alembic revision, row counts, session capacities, stored availability, and active reservation counts before any write operation.
- [ ] Confirm that production is at `0001_initial` and that the new migration is the next revision without altering the original migration.
- [ ] Restore the sanitized production extract into local with `./ops/local-restore-snapshot.sh`. This is a rehearsal dataset, not a complete copy of production.
- [ ] Run the new migration against the restored local snapshot with `(cd backend && alembic upgrade head)`.
- [ ] Inspect the repaired local rows and verify the exact deterministic ordering, timestamps, availability values, preserved IDs, and unchanged audit records.
- [ ] Run the full tests after the local rehearsal so that the migration is validated both against the snapshot and against the normal test fixture.
- [ ] Be explicit about what the snapshot does not prove. Production contains records that the sanitized extract does not include, so the production dry run remains essential.
- [ ] Do not use local reset or test commands as a production recovery strategy. They are scoped to their own databases.

## 10. Dry-run production and review the exact diff

- [ ] Run `./ops/prod-migrate.sh --dry-run` only after the local rehearsal and test suite have passed.
- [ ] Read the complete dry-run output and the generated file under `ops/dry-runs/`. Do not treat a successful exit code as sufficient evidence.
- [ ] Confirm that the dry run reports the expected Alembic revision transition and the expected data repair.
- [ ] Review how many reservation rows will change, which sessions will have availability corrected, and whether the affected rows match the documented duplicate and over-capacity rules.
- [ ] Confirm that no reservation is deleted, no reservation identity or creation timestamp changes, and no existing audit row is modified.
- [ ] Confirm that repair-driven cancellations do not generate user audit rows.
- [ ] Investigate any unexpected change before applying. If the diff is surprising, stop and fix the migration or the assumptions, then repeat the local rehearsal and dry run.
- [ ] Preserve the generated dry-run diff as required by the repository instructions.

## 11. Complete the production change record before applying

- [ ] Fill in the date and operator in `ops/prod-change-log.md`.
- [ ] Explain exactly what the migration changes and why those changes are required by the product rules.
- [ ] Summarize the actual dry-run diff, including affected record counts and sessions, rather than writing a generic statement that the dry run passed.
- [ ] Record that the migration was rehearsed against the sanitized local snapshot and explain the limitation that the snapshot is not a full production copy.
- [ ] Document the available backup/checkpoint and rollback or recovery path. Do not promise that a reverse migration can safely reconstruct the original production data after a partial or incorrect repair.
- [ ] State the expected post-migration revision and the consistency checks that will be run.
- [ ] Finish this record before running `./ops/prod-migrate.sh --apply`, as required by the operations guide.

## 12. Apply the production migration through the supported path

- [ ] Reconfirm that the tests, local rehearsal, and production dry run are all successful and that the dry-run diff has been reviewed.
- [ ] Apply the migration only with `./ops/prod-migrate.sh --apply`. Do not use direct SQL writes or the production application role as a shortcut.
- [ ] Follow the confirmation prompt when a terminal is attached, and do not bypass it casually with `--yes`.
- [ ] If the apply command fails, stop and inspect its output, revision state, and transaction outcome before retrying. Do not assume that a failed command necessarily means that nothing changed without verifying it.
- [ ] Preserve the generated production access log and any checkpoint or migration evidence. Do not edit the audit trail by hand.

## 13. Verify production after the migration

- [ ] Run `./ops/prod-verify.sh` and inspect the generated `ops/prod-verify-report.json`.
- [ ] Confirm that the production revision is at the new head revision.
- [ ] Confirm that every session has `available_slots = capacity - active reservation count`.
- [ ] Confirm that no session has more active reservations than capacity.
- [ ] Confirm that no user has more than one active reservation for the same session.
- [ ] Confirm that every session has `0 <= available_slots <= capacity`.
- [ ] Confirm that all reservations retain their original IDs, user IDs, session IDs, and `created_at` values.
- [ ] Confirm that only the rows required by the deterministic repair changed status and `cancelled_at`.
- [ ] Confirm that existing audit rows are unchanged and that the repair did not invent user cancellation audit rows.
- [ ] Run the read-only production status and inspection commands again, and compare the results with the pre-migration baseline.
- [ ] Update the production change log with the actual verification results and final outcome.
- [ ] Keep `ops/prod-access.log`, `ops/prod-verify-report.json`, and `ops/dry-runs/` in the submission, as required by the README.

## 14. Final submission review

- [ ] Run `git status` and `git diff` one final time and inspect every changed file.
- [ ] Confirm that `0001_initial.py` is unchanged and that the new revision is present.
- [ ] Confirm that no frontend files, protected harness files, environment files, or production audit artifacts were manually altered.
- [ ] Confirm that all new tests pass through `./scripts/test-postgres.sh`.
- [ ] Confirm that the local app starts through `./scripts/run-local.sh` and that the public API contract remains compatible.
- [ ] Confirm that the production migration and repair were applied through the supported operations script and that the verification report records a clean result.
- [ ] Confirm that the production change log explains the decisions made where the product rules were silent.
- [ ] Prepare a concise completion summary that names the confirmed root causes, the transactional and database protections added, the regression tests added, the production revision applied, and the verification evidence retained.

---

## Suggested implementation milestones

| Milestone | Definition of done |
| --- | --- |
| **A. Baseline and diagnosis** | The current defects have reproducible examples and are mapped to specific service or database behavior. |
| **B. Service correctness** | Reserve and cancel operations are owner-safe, retry-safe, concurrency-safe, and atomic with their audit records. |
| **C. Database integrity** | The partial unique index and slot-range constraint reject invalid writes at the PostgreSQL level. |
| **D. Historical repair** | The new migration deterministically repairs duplicate and over-capacity history while preserving records and audits. |
| **E. Regression coverage** | API, service, concurrency, transaction rollback, and migration tests pass. |
| **F. Production readiness** | The local snapshot rehearsal and production dry run have been reviewed, and the change log is complete. |
| **G. Production completion** | The supported apply command succeeds, the production verification report is clean, and all required evidence is retained. |

## Important implementation cautions

- **Do not confuse idempotency with merely returning HTTP 200.** A repeated cancellation is correct only when it leaves the original timestamp, slot count, and audit history unchanged.
- **Do not rely on a Python pre-check for uniqueness or capacity.** Concurrent requests can pass the same check at the same time; use database locking and constraints as appropriate.
- **Do not split a business operation across commits.** A reservation, its slot adjustment, and its audit record are one unit of work.
- **Do not use a normal unique constraint on `(user_id, session_id)`.** That would incorrectly prevent a user from reserving again after cancelling. The uniqueness rule applies only to active rows.
- **Do not add repair audit rows for actions no user performed.** The repair has its own operational record in the migration and production change log.
- **Do not assume the sanitized snapshot contains every production edge case.** Read and review the production dry-run diff before applying.
- **Do not treat a successful migration as proof of a correct repair.** Verify the resulting data invariants directly and retain the verification report.

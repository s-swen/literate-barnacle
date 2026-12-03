
# SlotWise

## Background

SlotWise is an online course and event reservation service where users can browse upcoming sessions and remaining capacity, reserve or cancel a place, and view their reservations on the Dashboard. The backend uses a web framework, an ORM, a database migration tool, and PostgreSQL for persistence.

You have been brought in to handle an incident on this live service. How SlotWise is supposed to behave is written down in the product rules in README.

## Incident

Recent customer support reports indicate that the reservation experience is no longer reliable: the result shown after making a reservation does not match expectations, different parts of the product report conflicting remaining capacity for the same session, and cancellations can leave inconsistent states across the product. Nobody has a trusted diagnosis yet — you have the product rules, a small test suite and a few sanitized support cases and logs.

## Task

Investigate the application, identify the root causes, fix the defects, and add valuable regression tests. The scope is limited to the backend and persistence layer.

In addition, the production database already contains historical records that are inconsistent with what the product displays. It contains real data and has no reset path, so you must repair the data in place and verify the result.

This is an **AI Coding task**: you will work in a real workspace together with your coding agent to complete the investigation and fixes. How you break down the problem, provide context to the agent, keep the decisions in your own hands, and determine the pace of verification are all part of the assessment.

## What This Problem Tests

- Collaborating with an **AI agent**: task decomposition, context sharing, decision-making, and verification cadence
- **Debugging and root-cause analysis** without an existing diagnosis
- Backend and database correctness under **concurrency and transactions**
- Fixing and refactoring code without breaking **external contracts**
- Handling **production environments** carefully: rehearse first, apply changes safely, and leave verification and records
- Turning written **product rules** into code and tests, and documenting the reasoning behind the decisions the rules leave to you

---

## Next step

This page is a short overview. The full problem statement — detailed requirements, which files to edit, and how to run the tests — is in [README.md](./README.md). Read it before you start.

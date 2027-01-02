# ADR-0007: Role-Bound API Keys, a Single-Process REST Service & Durable Budget Reservations

- **Status:** Proposed
- **Date:** 2027-01-01
- **Related Spec:** `specs/07-api-service/spec.md`

## Context

Phase 7 exposes the system over HTTP. The server must decide the role of each client, and requests now run at the same time. The cost guard of `ADR-0003` checks the ledger before a call and records the cost after it, so concurrent calls can exceed the cap: a test with 8 threads spent `$0.024` of a `$0.01` cap. The project has no real users, and its total budget is `$5.00`.

## Decision

- **API keys tied to one role:** the operator creates and revokes them with the CLI. A local file holds their SHA-256 digests. A fast hash is enough because the secrets have 256 random bits.
- **Durable reservations:** each paid call reserves its estimate in a small SQLite file next to the ledger, in an exclusive transaction. The JSONL ledger stays the only record of spend.
- **One process on loopback:** the model, the circuit breaker, the rate limiter, and the ingestion state are shared in memory by one worker.
- **One query pipeline:** the CLI and the API call the same application code.
- **Read-only evaluation routes:** paid evaluations stay behind `rag eval --confirm-paid`.

## Alternatives Considered

1. **API keys (chosen):** they prove server-side RBAC with little code. They identify a client, not a person.
2. **Users with passwords and JWT:** closer to a product, but it adds password storage, expiration, and renewal for users that do not exist.
3. **A lock held during each paid call:** simpler than reservations, but one slow call would block every other one for up to several timeouts.
4. **Reservations in memory:** they would not cover the CLI or a second process, and a crash would forget a call that was possibly billed.
5. **Reservations inside the ledger:** it would change a format that other checkouts read, and every reader would need to match entries.

## Consequences

- **Positive:** the cap holds across threads and processes, also for `rag ask` and `rag eval`. Revocation takes effect on the next request. The CLI and the API cannot drift apart.
- **Negative / Risks:** a crash leaves a reservation that reduces the available budget. Releasing it turns the estimate into recorded spend and does not restore the budget, because the call may have been billed. The service does not scale beyond one process. A browser client exposes its key, which Phase 9 must address before a public demo.

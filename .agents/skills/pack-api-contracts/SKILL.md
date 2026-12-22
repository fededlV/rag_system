---
name: pack-api-contracts
description: Enforce versioned OpenAPI contracts, explicit route authorization, idempotency keys, and RFC 9457 error responses for API services.
---

# API Contracts Pack Skill

Apply when adding or modifying HTTP/RPC endpoints in this repository:
1. Keep OpenAPI spec in sync with handler schemas; fail CI on unannounced breaking response changes.
2. Enforce explicit authentication and object-level authorization checks on every non-public route.
3. Require idempotency keys for retryable state transitions and bounded pagination on list endpoints.
4. Emit structured RFC 9457 error payloads without stack traces, SQL fragments, or credential values.

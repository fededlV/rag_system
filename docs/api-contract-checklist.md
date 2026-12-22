# API Contract Checklist

- Version all public endpoints (`/v1/...`) and document breaking-change deprecation windows.
- Validate request/response schemas against OpenAPI 3.1 (`Schemathesis` or `Pact` contract tests).
- Require idempotency keys on mutating payment/stateful POST endpoints and enforce explicit authz per route.
- Return RFC 9457 Problem Details JSON on 4xx/5xx without leaking stack traces or internal secrets.

## Contract-First OpenAPI & AsyncAPI
- Author and review `openapi.yaml` (OpenAPI 3.1 for HTTP/REST) or `asyncapi.yaml` (AsyncAPI 3.0 for events/queues) before implementing handlers.
- Define explicit request/response examples, error schemas, pagination cursors, and rate-limit headers (`Retry-After`).
- Gate PRs with `ci/openapi-diff.yml` (`oasdiff breaking`) so breaking schema changes require a new major version and deprecation window.

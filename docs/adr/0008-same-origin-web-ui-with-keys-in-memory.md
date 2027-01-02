# ADR-0008: Same-Origin Web Interface with API Keys in Tab Memory

- **Status:** Accepted
- **Date:** 2027-01-02
- **Related Spec:** `specs/08-web-ui-chat/spec.md`

## Context

Phase 8 adds a web chat that must show role-based access. The API takes the role only from the API key (`ADR-0007`), has no CORS, and listens on loopback. `AGENTS.md` forbids trusting a role sent by the client. Answers can hold confidential compensation data.

## Decision

- **Same origin:** the FastAPI process serves the static build, with a strict Content Security Policy.
- **Keys in memory:** the user adds one key for each role. The page keeps them in the memory of the tab, and a reload forgets them. Changing the role means using another key.
- **One conversation for each key:** the messages of a role are never shown with another role.
- **Complete answers:** there is no streaming, because citations are checked after the generation ends.
- **Types written by hand:** a test compares them with the published OpenAPI contract.

## Alternatives Considered

1. **Keys in memory (chosen):** nothing stays on disk. The user adds the keys again after a reload.
2. **Keys in `sessionStorage`:** they survive a reload, but any script of the page can read them and the browser can write them to disk.
3. **Keys on the server and a role sent by the page:** the most comfortable demonstration, but the client would choose its role.
4. **A separate web server with CORS:** it opens the API to another origin and adds a process, without a benefit on one machine.
5. **Streaming with SSE:** the first words arrive sooner, but text without a valid citation could be shown and then withdrawn.
6. **Types generated with `openapi-typescript`:** the package is deprecated and fails with TypeScript 7.

## Consequences

- **Positive:** the page cannot raise its own role, no secret is stored, and the API keeps its closed origin.
- **Negative / Risks:** the user waits for the complete answer, about 3 to 5 seconds in the live check of Phase 7. Malicious code in a dependency could still read the keys in memory. A public demonstration needs another way to give access, which Phase 9 must decide.

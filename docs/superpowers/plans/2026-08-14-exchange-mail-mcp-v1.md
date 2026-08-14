# Exchange Mail MCP Server V1 Implementation Plan

**Goal:** Build a secure, auditable, single-instance Python MCP server for application-scoped Exchange mailbox access through EWS impersonation.

**Architecture:** MCP SDK 2.0 owns Streamable HTTP and Bearer authentication. A principal-aware authorization and mail service layer mediates every operation, backed by append-only SQLite auditing and an ExchangePort implemented by deterministic Mock and EWS adapters.

**Tech Stack:** Python 3.13, MCP Python SDK 2.0, PyJWT, Pydantic, SQLite, BeautifulSoup, exchangelib 5.6, pytest, ruff, mypy, uvicorn.

## Execution checkpoints

1. Freeze `docs/security-design.md`, `docs/contracts.md`, and `docs/exchange-checklist.md`.
2. Establish packaging, strict configuration, JWT verification, SQLite migrations and single-process startup guard using TDD.
3. Implement keyrings, signed references, append-only audit chain, emergency event file, idempotency and quotas using TDD.
4. Implement domain DTOs, authorization, MailService and a deterministic MockAdapter; cover the full role matrix.
5. Register seven MCP Tools and test both in-memory and Streamable HTTP boundaries.
6. Add a read-first EWS capability probe, then implement EwsAdapter only against verified exchangelib APIs.
7. Deliver admin/audit CLI, offline wheel scripts, secure sample configuration and operational documentation.
8. Run pytest with at least 90% coverage, ruff, mypy and secret-leak checks before declaring completion.

The detailed normative requirements are the approved V1 plan and the two contract documents beside this file. Production code follows red-green-refactor: each behavior is first expressed as a failing test, then minimally implemented and refactored after the suite passes.

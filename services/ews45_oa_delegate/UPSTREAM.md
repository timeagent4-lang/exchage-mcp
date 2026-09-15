# Pinned upstream source

Repository: https://github.com/azizmazrou/ews-mcp

Commit: `d34f69f148c9e67f8324f84add0f803c516fecf6`

Source directory: `v5/`, version `4.5.0a1`.

The import contains the complete Python package, upstream offline tests,
DESIGN/API documentation and the documentation/audit verification scripts.
The root MIT license is retained in `LICENSE.upstream`. Per-file original
Git blob IDs are recorded in `upstream-manifest.json`.

`ewsmcp/`, original `tests/`, `DESIGN.md`, `docs/API.md` and the two imported
scripts initially match their upstream blobs without modification. Original
test paths are preserved because some tests locate package files relative to
their parent directory. New adapter tests live in `tests/adapter/`.

Local packaging is separate: Python 3.12+, project name `ews-mcp-oa-delegate`,
explicit requests/Starlette dependencies, no installed upstream entry point,
and the `offline_guard` pytest plugin. New configuration/adapter code is not
part of the upstream provenance manifest.

## Implementation state

The isolated OA/DELEGATE adapter is implemented under `ews_oa/` and exposes
28 default names through its own SSE entry point. Use this directory's README,
not the retained original DESIGN/API documents, for adapted semantics.
Offline verification is recorded in docs/VALIDATION.md. Live OA/Exchange and
Linux/Docker remain untested; this is an intranet test candidate, not production approval.

## Local changes to imported files

Original import commit: `7528152d5d77bd8b8d5b1ea89af419cfec25ed13`.
The machine-readable `upstream-patches.json` names every imported file
changed locally and its reason. Provenance tests require unmodified files
to match original blobs; changed files must be listed and their original
blobs remain verifiable in Git. Use a normal (not history-less) clone for tests.

Four original business packs route raw item reads through the scoped gateway.
Original test doubles implement that interface, and the original main entry
refuses unscoped startup. All runtime dispatch targets are adapter handlers;
the original destructive/cache fallback handlers are not reachable through
the exposed service. Native SDK boundary tests verify actual DeleteItem,
SendItem, CreateItem and UpdateItem arguments, beyond mock method names.

Intentional differences: all writes preview/confirm; no permanent deletion;
scoped persistent handles/ledger; independent known-folder resolution;
mirror is opt-in bounded snapshots, used only for follow-up, not default
content serving; no Contacts mirror or semantic index. Public schemas and
descriptions reflect these restrictions rather than retaining unsafe claims.

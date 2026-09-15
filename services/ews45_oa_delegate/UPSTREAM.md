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

Source baseline only. The OA adapter and safe multi-mailbox entry point have
not been implemented yet. Do not deploy or run this as the promised adapted
service. Importing all upstream tools is not a production-readiness claim.

## Local changes to imported files

None at the original source import. Future changes must name the affected
files and the safety or compatibility reason here, retaining this pinned
source revision as the comparison baseline.

# Verification record

## Pinned upstream baseline — 2026-09-15

- Python 3.12.14, Windows amd64, isolated `.venv`.
- Fixed upstream import: 52 files, original Git blob checks all passed.
- `python -m pytest tests -q`: **253 passed in 14.51s** (252 upstream + 1 provenance).
- `python -m pip check`: no broken requirements.
- Original package and test source unchanged at this checkpoint.
- Tests block non-loopback socket connections; no OA or Exchange was contacted.
- Linux Python 3.12 installation and live intranet behavior: **not tested**.
- Versions captured from installed distribution metadata (`pip list`); `pip freeze`
  could not handle the editable Chinese-path Git worktree on this host.
- This is a source/dependency baseline, not the adapted service or deployment approval.

## Resumed adapter verification — 2026-09-15

Scope: the isolated `services/ews45_oa_delegate/` service on
`codex-ews45-oa-delegate`, resumed from committed checkpoint `d6d3acf`
and the existing uncommitted implementation. The old service and its
environment were not changed or revalidated.

### Fresh evidence

| Check | Result |
| --- | --- |
| Inherited working-tree baseline, existing `.venv` | 362 passed in 18.57s |
| Same baseline, existing `.venv-check` | 362 passed in 18.67s |
| New explicit-self-Cc regression before the fix | 2 failed, 11 passed; both failures were the missing explicit Cc in reply/reply_all previews |
| SDK reply/recipient and snapshot tests after the fix | 16 passed in 1.04s |
| Fresh environment created at `.venv-check/recovery-01`, installed from `requirements-dev.lock`, then `pip install --no-deps -e .` | Installation succeeded; `pip check`: no broken requirements |
| Full adapted suite in that fresh environment | **368 passed in 17.57s** |
| `python -m compileall -q ews_oa ewsmcp` | Exit 0 |
| `python -m ruff check ews_oa tests/adapter scripts/verify_contract.py` | All checks passed |
| `python scripts/verify_contract.py` | TOOL_COUNT=28; all names resolve to OA adapter handlers; no live service calls |
| `git diff --check` | Exit 0 |

Runtime dependency versions reported by the contract check:
`exchangelib=5.0.3`, `mcp=1.30.0`, `starlette=1.6.0`, `pydantic=2.13.5`.
The fresh environment is Windows/Python 3.12; reusing downloaded package
cache does not reuse the previous environment's installed packages.

The 368 tests include the retained upstream tests, adapter tests, real local
MCP/SSE discovery and error/preview transport, and intercepted native SDK
DeleteItem/SendItem/CreateItem/UpdateItem boundaries. Real SDK objects are
used, but Exchange service responses are synthetic. Passing these tests is
not proof that all 28 tools work against a particular Exchange installation.

### Recovery change

`ews_oa.mail.reply_addresses` now excludes the employee's own address only
from inferred Cc recipients. Explicit Cc is preserved, with To/Cc duplicates
still removed. Six added cases cover reply and reply_all previews/native
CreateItem recipients, inference and deduplication. No sending or permission
policy was relaxed.

### Pending / not claimed

- The user subsequently approved publishing only the independent branch.
  The delivery receipt must include a remotely read-back commit; local files
  or commits alone are not a GitHub delivery. No merge, PR or deployment is authorized.
- Live OA, live Exchange, actual gateway integration, Linux installation and
  Docker build/run have **not** been tested here.
- No real message was created, sent, moved or deleted; no calendar, task, OOF,
  Exchange permission or production service was changed.
- OA name matching is not caller authentication. Trusted gateway identity
  binding remains an intranet precondition, not an offline test result.
- Mirror/attachment/recurrence/unknown-operation limits remain as documented
  in README. No automatic reconciliation or repeat-send capability was added.

Recovery progress and the next handoff boundary are recorded in
[RESUMPTION.md](RESUMPTION.md).

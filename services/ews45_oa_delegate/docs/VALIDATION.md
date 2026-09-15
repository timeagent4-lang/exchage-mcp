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


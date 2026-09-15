"""Reject incomplete or altered upstream source imports before adaptation."""

import hashlib
import json
import subprocess
from pathlib import Path


def test_imported_files_match_pinned_blobs():
    root = Path(__file__).resolve().parents[2]
    manifest_path = root / "upstream-manifest.json"
    assert manifest_path.is_file(), "Pinned upstream source manifest has not been imported"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    assert manifest["commit"] == "d34f69f148c9e67f8324f84add0f803c516fecf6"
    assert manifest["files"], "An empty source manifest cannot establish provenance"
    paths = [entry["destination_path"] for entry in manifest["files"]]
    assert len(paths) == len(set(paths))
    assert "LICENSE.upstream" in paths
    assert "ewsmcp/tools/writes.py" in paths
    for entry in manifest["files"]:
        path = (root / entry["destination_path"]).resolve()
        assert path.is_relative_to(root), "Manifest destination escaped the service directory"
        assert path.is_file(), f"Missing imported file: {entry['destination_path']}"
        data = path.read_bytes()
        header = f"blob {len(data)}\0".encode()
        digest = hashlib.sha1(header + data).hexdigest()
        patches = json.loads((root / "upstream-patches.json").read_text("utf-8"))
        if digest != entry["blob_sha"]:
            assert patches.get(entry["destination_path"]), entry["destination_path"]
            original = subprocess.check_output(
                ["git", "cat-file", "blob", entry["blob_sha"]], cwd=root
            )
            original_header = f"blob {len(original)}\0".encode()
            assert hashlib.sha1(original_header + original).hexdigest() == entry["blob_sha"]

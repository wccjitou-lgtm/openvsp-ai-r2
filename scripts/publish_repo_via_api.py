# -*- coding: utf-8 -*-
"""Publish the staged tree via GitHub Git Data API when git HTTPS is blocked."""
from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

OWNER = "wccjitou-lgtm"
REPO = "openvsp-ai-r2"
ROOT = Path(r"D:\Zcoding\OpenVSP-AI-R2-repo")
GH = r"C:\Program Files\GitHub CLI\gh.exe"


def gh_api(method: str, endpoint: str, payload: dict | None = None) -> dict:
    cmd = [GH, "api", "--method", method, endpoint]
    inp = None
    if payload is not None:
        inp = json.dumps(payload, ensure_ascii=False)
        cmd.extend(["--input", "-"])
    result = subprocess.run(cmd, input=inp, capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise RuntimeError(f"gh api {method} {endpoint} failed: {result.stderr[-2000:]}")
    try:
        return json.loads(result.stdout) if result.stdout.strip() else {}
    except json.JSONDecodeError:
        return {"raw": result.stdout}


def main() -> None:
    # Git Data API rejects blobs on a completely empty repo.  Seed the repo
    # with README via the Contents API first, then write the full tree.
    readme = ROOT / "README.md"
    init_payload = {
        "message": "Initialize OpenVSP AI R2 repository",
        "content": base64.b64encode(readme.read_bytes()).decode("ascii"),
        "branch": "main",
    }
    init = gh_api("PUT", f"repos/{OWNER}/{REPO}/contents/README.md", init_payload)
    init_commit_sha = init["commit"]["sha"]
    init_commit = gh_api("GET", f"repos/{OWNER}/{REPO}/git/commits/{init_commit_sha}")
    base_tree = init_commit["tree"]["sha"]
    print("seed commit", init_commit_sha, "base tree", base_tree, flush=True)

    listing = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z"],
        capture_output=True, check=True).stdout
    rels = [x.decode("utf-8") for x in listing.split(b"\x00") if x]
    files = [ROOT / rel for rel in rels if rel != "README.md"]
    print("tracked files", len(rels), "blobs to write", len(files))
    blobs = []
    for i, p in enumerate(files, 1):
        rel = p.relative_to(ROOT).as_posix()
        content = base64.b64encode(p.read_bytes()).decode("ascii")
        blob = gh_api("POST", f"repos/{OWNER}/{REPO}/git/blobs",
                      {"content": content, "encoding": "base64"})
        blobs.append({"path": rel, "mode": "100644", "type": "blob",
                      "sha": blob["sha"]})
        if i % 20 == 0 or i == len(files):
            print("blobs", i, "/", len(files), flush=True)
    tree = gh_api("POST", f"repos/{OWNER}/{REPO}/git/trees",
                  {"base_tree": base_tree, "tree": blobs})
    commit = gh_api("POST", f"repos/{OWNER}/{REPO}/git/commits",
                    {"message": "Initial OpenVSP AI R2 source overlay",
                     "tree": tree["sha"], "parents": [init_commit_sha]})
    gh_api("PATCH", f"repos/{OWNER}/{REPO}/git/refs/heads/main",
           {"sha": commit["sha"], "force": False})
    print("published", commit["sha"])


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Cross-project estate verification crawler for job-app-helix.

Crawls job-app-helix and each project it involves (per
manifests/portfolio_repositories.json), verifies each is at its highest
potential by running its test suite, lint, and integrity checks, and emits
a structured E0 evidence report.

Usage:
    python3 scripts/crawl_verify_estate.py [--projects-dir DIR] [--output PATH]

Exit code 0 if all locally-present projects pass; 1 if any fail.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
PORTFOLIO_MANIFEST = REPO_ROOT / "manifests" / "portfolio_repositories.json"
DEFAULT_PROJECTS_DIR = Path("/root/workspace/projects")
DEFAULT_OUTPUT = REPO_ROOT / "reports" / "estate_crawl_verification.json"


def load_portfolio_manifest() -> dict[str, Any]:
    if not PORTFOLIO_MANIFEST.is_file():
        raise SystemExit(f"portfolio manifest not found: {PORTFOLIO_MANIFEST}")
    return json.loads(PORTFOLIO_MANIFEST.read_text(encoding="utf-8"))


def discover_local_projects(
    manifest: dict[str, Any], projects_dir: Path
) -> list[dict[str, Any]]:
    """Return projects from the manifest that exist locally, plus job-app-helix itself."""
    workspace_names = manifest.get("workspace_repositories", [])
    found: list[dict[str, Any]] = []
    for name in workspace_names:
        local = projects_dir / name
        if local.is_dir() and (local / ".git").exists():
            found.append(
                {
                    "name": name,
                    "path": str(local.resolve()),
                    "family": manifest.get("owner", "unknown"),
                    "source": "portfolio_repositories.json",
                }
            )
    # Always include job-app-helix itself (the control plane)
    helix_local = REPO_ROOT
    if helix_local not in [Path(p["path"]) for p in found]:
        found.insert(
            0,
            {
                "name": "job-app-helix",
                "path": str(helix_local.resolve()),
                "family": "GlacierEQ-core",
                "source": "self",
            },
        )
    return found


def git_status(path: Path) -> dict[str, Any]:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "status", "--porcelain=v1", "--untracked-files=all"],
            capture_output=True,
            text=True,
            errors="surrogateescape",
            timeout=10,
        )
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        return {
            "clean": result.returncode == 0 and not lines,
            "output": lines[:10],
            "error": result.stderr.strip() if result.returncode != 0 else None,
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {"clean": False, "output": [], "error": str(exc)}


def run_pytest(path: Path) -> dict[str, Any]:
    tests_dir = path / "tests"
    if not tests_dir.is_dir() or not any(tests_dir.rglob("*.py")):
        return {"skipped": True, "reason": "no python tests"}
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", str(tests_dir), "-q"],
            capture_output=True,
            text=True,
            timeout=300,
            cwd=str(path),
            env={**__import__("os").environ, "PYTHONPATH": str(path / "src")},
        )
        last_line = result.stdout.splitlines()[-1] if result.stdout else ""
        return {
            "skipped": False,
            "passed": result.returncode == 0,
            "returncode": result.returncode,
            "summary": last_line,
            "error": result.stderr.strip()[:500] if result.stderr else None,
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {"skipped": False, "passed": False, "error": str(exc)}


def run_ruff(path: Path) -> dict[str, Any]:
    src_dir = path / "src"
    if not src_dir.is_dir():
        return {"skipped": True, "reason": "no src directory"}
    try:
        result = subprocess.run(
            ["ruff", "check", str(src_dir)],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=str(path),
        )
        return {
            "skipped": False,
            "passed": result.returncode == 0,
            "returncode": result.returncode,
            "output": result.stdout.strip()[:300] if result.stdout else "",
            "error": result.stderr.strip()[:300] if result.stderr else None,
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {"skipped": False, "passed": False, "error": str(exc)}


def run_node_tests(path: Path) -> dict[str, Any]:
    pkg = path / "package.json"
    if not pkg.is_file():
        return {"skipped": True, "reason": "no package.json"}
    try:
        data = json.loads(pkg.read_text(encoding="utf-8"))
        scripts = data.get("scripts", {})
        if scripts.get("test"):
            npm_cmd = ["npm", "test"]
        elif scripts.get("test:unit"):
            npm_cmd = ["npm", "run", "test:unit"]
        else:
            return {"skipped": True, "reason": "no test script in package.json"}
        result = subprocess.run(
            npm_cmd,
            capture_output=True,
            text=True,
            timeout=120,
            cwd=str(path),
        )
        return {
            "skipped": False,
            "passed": result.returncode == 0,
            "returncode": result.returncode,
            "summary": (result.stdout or result.stderr).splitlines()[-1]
            if (result.stdout or result.stderr)
            else "",
            "error": result.stderr.strip()[:500] if result.stderr else None,
        }
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        return {"skipped": False, "passed": False, "error": str(exc)}


def verify_project(info: dict[str, Any]) -> dict[str, Any]:
    path = Path(info["path"])
    result: dict[str, Any] = {
        "name": info["name"],
        "path": info["path"],
        "family": info["family"],
        "source": info["source"],
        "git": git_status(path),
        "tests": None,
        "lint": None,
        "node_tests": None,
        "overall": "unknown",
    }

    # Python tests
    result["tests"] = run_pytest(path)
    # Python lint
    result["lint"] = run_ruff(path)
    # Node tests (for JS/TS projects)
    result["node_tests"] = run_node_tests(path)

    # Determine overall status
    checks = []
    if not result["tests"].get("skipped", True):
        checks.append(result["tests"].get("passed", False))
    if not result["lint"].get("skipped", True):
        checks.append(result["lint"].get("passed", False))
    if not result["node_tests"].get("skipped", True):
        checks.append(result["node_tests"].get("passed", False))

    if not checks:
        result["overall"] = "no_checks"
    elif all(checks):
        result["overall"] = "pass"
    else:
        result["overall"] = "fail"

    return result


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Crawl job-app-helix estate and verify each project"
    )
    parser.add_argument(
        "--projects-dir",
        default=str(DEFAULT_PROJECTS_DIR),
        help="Directory containing project checkouts",
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT),
        help="Write JSON report to PATH",
    )
    args = parser.parse_args()

    projects_dir = Path(args.projects_dir)
    output_path = Path(args.output)

    manifest = load_portfolio_manifest()
    projects = discover_local_projects(manifest, projects_dir)

    results = [verify_project(p) for p in projects]

    passed = sum(1 for r in results if r["overall"] == "pass")
    failed = sum(1 for r in results if r["overall"] == "fail")
    skipped = sum(1 for r in results if r["overall"] in ("no_checks",))

    report = {
        "generated_at": __import__("datetime").datetime.now(
            __import__("datetime").UTC
        ).isoformat(),
        "control_plane": "job-app-helix",
        "manifest": str(PORTFOLIO_MANIFEST),
        "projects_dir": str(projects_dir.resolve()),
        "total_local_projects": len(results),
        "passed": passed,
        "failed": failed,
        "no_checks": skipped,
        "results": results,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(f"Estate crawl verification: {passed} passed, {failed} failed, {skipped} no-checks")
    print(f"Report written to: {output_path}")
    for r in results:
        status_mark = "PASS" if r["overall"] == "pass" else ("FAIL" if r["overall"] == "fail" else "SKIP")
        print(f"  [{status_mark}] {r['name']} ({r['family']})")

    return 1 if failed > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())

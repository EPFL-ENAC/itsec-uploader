"""Bulk-upload driver for the EPFL IT Security code auditor.

Reads a JSON list of projects (Notion export format), classifies each
GitHub URL, submits public GitHub repos by link, saves the resulting
markdown report as <project_id>-<title-slug>.md, and lists repos that
cannot be automated (GitLab, private GitHub, other hosts) on stdout.

Usage:
  uv run python bulk_upload.py --dry-run          # classify only
  uv run python bulk_upload.py --limit 1          # first task only (test)
  uv run python bulk_upload.py                    # full run
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path

import requests

from core import (
    Repo,
    RepoKind,
    classify_repo,
    load_state,
    report_filename,
    save_state,
    task_key,
)

HERE = Path(__file__).parent
BASE_URL = "https://itsec-codeauditor.epfl.ch"
DEFAULT_INPUT = HERE / "projects.json"
DEFAULT_REPORTS = HERE / "reports"
DEFAULT_STATE = HERE / "state.json"


class AuditorClient:
    """Drives itsec-codeauditor.epfl.ch with the saved SSO session.

    The app is server-rendered with a JSON API, so plain HTTP with the
    SSO cookies is sufficient (a browser is only needed for the one-time
    login).

    API map (recon 2026-12-07):
      GET  /                    -> form with csrf_token + prefilled email
      POST /api/jobs            -> JSON {csrf_token, submission_type: git,
                                    repo, ref, base_ref, audit_type, email}
                                    (header X-CSRF-Token) -> {view_url}
      GET  /api/jobs/<job_id>   -> job JSON {status, report_ready, ...}
      GET  /download/<job_id>   -> text/markdown report
    """

    def __init__(self, storage_state: Path):
        if not storage_state.exists():
            raise SystemExit(
                f"No session found at {storage_state}.\n"
                "Run `uv run python login.py` first and log in once."
            )
        state = json.loads(storage_state.read_text())
        self.session = requests.Session()
        for cookie in state.get("cookies", []):
            self.session.cookies.set(
                cookie["name"],
                cookie["value"],
                domain=cookie.get("domain"),
                path=cookie.get("path", "/"),
            )
        self.base = BASE_URL
        self.email: str | None = None

    def check(self) -> bool:
        """True if the stored session still works."""
        r = self.session.get(self.base, timeout=30, allow_redirects=False)
        return r.status_code == 200

    def _home(self) -> str:
        r = self.session.get(self.base, timeout=30)
        r.raise_for_status()
        return r.text

    def _csrf_and_email(self) -> tuple[str, str]:
        html = self._home()
        m = re.search(r'name="csrf_token" value="([^"]+)"', html)
        if not m:
            raise RuntimeError("csrf_token not found on the home page")
        e = re.search(r'id="email"[^>]*value="([^"]+)"', html)
        email = e.group(1) if e else ""
        return m.group(1), email

    # --- submission ------------------------------------------------------

    def submit_link(self, repo_url: str) -> str:
        """Submit a public repo URL for a full audit; returns the job id."""
        csrf, email = self._csrf_and_email()
        self.email = email
        r = self.session.post(
            self.base + "/api/jobs",
            json={
                "csrf_token": csrf,
                "submission_type": "git",
                "repo": repo_url,
                "ref": "",
                "base_ref": "",
                "audit_type": "full",
                "email": email,
            },
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
            timeout=60,
        )
        try:
            data = r.json()
        except ValueError:
            raise RuntimeError(f"submit {repo_url}: HTTP {r.status_code}: {r.text[:200]}")
        if r.ok and data.get("view_url"):
            return data["view_url"].rstrip("/").split("/")[-1]
        raise RuntimeError(f"submit {repo_url}: {data}")

    def job(self, job_id: str) -> dict:
        r = self.session.get(f"{self.base}/api/jobs/{job_id}", timeout=30)
        r.raise_for_status()
        return r.json()

    def wait_report(self, job_id: str, timeout: float = 7200.0,
                    poll_every: float = 15.0) -> str:
        """Poll until the analysis finishes; returns the markdown report."""
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            info = self.job(job_id)
            status = info.get("status")
            if status != last:
                last = status
                print(f"  [{job_id}] status: {status}", flush=True)
            if status == "failed":
                raise RuntimeError(f"job {job_id} failed: {info.get('error_message')}")
            if status == "success" and info.get("report_ready"):
                return self.download(info.get("download_url") or f"/download/{job_id}")
            time.sleep(poll_every)
        raise TimeoutError(f"job {job_id} still not done after {timeout}s")

    def download(self, path: str) -> str:
        r = self.session.get(self.base + path, timeout=120)
        r.raise_for_status()
        return r.text


def gather_tasks(projects: list[dict]) -> tuple[list[tuple[dict, Repo]], list[Repo]]:
    """Classify every repo of every project.

    Returns (automatable, manual) task lists.
    """
    automatable, manual = [], []
    for project in projects:
        urls = project.get("github") or []
        if not urls:
            print(
                f"WARNING: project {project.get('project_id')} "
                f"({project.get('title')!r}) has no 'github' URLs",
                file=sys.stderr,
            )
            continue
        for url in urls:
            repo = Repo(project=project, url=url, kind=classify_repo(url))
            if repo.automatable:
                automatable.append((project, repo))
            else:
                manual.append(repo)
    return automatable, manual


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    ap.add_argument("--reports-dir", type=Path, default=DEFAULT_REPORTS)
    ap.add_argument("--state-file", type=Path, default=DEFAULT_STATE)
    ap.add_argument("--limit", type=int, default=0, help="max tasks to run (0 = all)")
    ap.add_argument("--only", default=None, help="run only this project_id")
    ap.add_argument("--timeout", type=float, default=7200,
                    help="max seconds to wait per job (default 7200)")
    ap.add_argument("--dry-run", action="store_true", help="classify only, submit nothing")
    args = ap.parse_args()

    projects = json.loads(args.input.read_text())
    print(f"Loaded {len(projects)} projects from {args.input.name}")

    automatable, manual = gather_tasks(projects)

    print(f"\n=== {len(manual)} repo(s) cannot be automated (need manual archive upload) ===")
    manual_lines = []
    for repo in manual:
        line = (
            f"MANUAL  [{repo.kind.value:<18}] {repo.project['project_id']} "
            f"{repo.project['title']!r} -> {repo.url}"
        )
        manual_lines.append(line)
        print("  " + line)
    (HERE / "manual_repos.txt").write_text("\n".join(manual_lines) + "\n")

    print(f"\n=== {len(automatable)} repo(s) can be submitted by link ===")
    if args.only:
        automatable = [(p, r) for p, r in automatable if p["project_id"] == args.only]
    if args.limit:
        automatable = automatable[: args.limit]

    for project, repo in automatable:
        fname = report_filename(project, repo, repo_count=len(project.get("github") or []))
        done_marker = "done" if (args.reports_dir / fname).exists() else "todo"
        print(f"  LINK    {project['project_id']} {project['title']!r} -> {repo.url}  [{done_marker} -> {fname}]")

    if args.dry_run:
        print("\nDry run: nothing submitted.")
        return 0

    if not automatable:
        print("\nNothing to submit.")
        return 0

    client = AuditorClient(HERE / "storage_state.json")
    if not client.check():
        print("\nStored session is no longer valid — run `uv run python login.py` again.", file=sys.stderr)
        return 2

    args.reports_dir.mkdir(exist_ok=True)
    state = load_state(args.state_file)
    failures = []

    for project, repo in automatable:
        fname = report_filename(project, repo, repo_count=len(project.get("github") or []))
        out_path = args.reports_dir / fname
        key = task_key(project, repo)

        if out_path.exists() or state.get(key) == "done":
            print(f"\nSKIP {fname} (already done)")
            continue

        print(f"\nSUBMIT {repo.url}  (project {project['project_id']} — {project['title']})")
        try:
            pending = state.get(key, "")
            if pending.startswith("pending:"):
                job_id = pending.split(":", 1)[1]
                print(f"  resuming existing job {job_id}", flush=True)
            else:
                job_id = client.submit_link(repo.url)
                state[key] = f"pending:{job_id}"
                save_state(args.state_file, state)
                print(f"  job id: {job_id}", flush=True)
            report = client.wait_report(job_id, timeout=args.timeout)
            out_path.write_text(report)
            state[key] = "done"
            save_state(args.state_file, state)
            print(f"  saved {out_path}", flush=True)
        except TimeoutError as exc:
            failures.append((fname, repo.url, exc))
            # keep state[key] = "pending:<job_id>" so a rerun resumes it
            print(f"  TIMEOUT (job kept pending, rerun resumes it): {exc}",
                  file=sys.stderr, flush=True)
        except Exception as exc:  # keep going through the rest of the batch
            failures.append((fname, repo.url, exc))
            state[key] = f"error: {exc}"
            save_state(args.state_file, state)
            print(f"  FAILED: {exc}", file=sys.stderr, flush=True)
        time.sleep(2)  # be polite to the service

    if failures:
        print(f"\n{len(failures)} task(s) failed:", file=sys.stderr)
        for fname, url, exc in failures:
            print(f"  {fname}  {url}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

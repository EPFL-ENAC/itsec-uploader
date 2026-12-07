# itsec-uploader

Bulk driver for the EPFL IT Security code auditor
(<https://itsec-codeauditor.epfl.ch/>): submits project repositories for
analysis and collects the markdown reports.

## How it works

The auditor is a server-rendered app with a JSON API. The script uses
plain HTTP with the SSO session cookie:

1. `login.py` opens a real Chromium window once; you log in with EPFL
   SSO; the session lands in `storage_state.json` (gitignored).
2. `bulk_upload.py` reads `projects.json` (Notion export format), and for
   every entry in the `github` array:
   - **Public on github.com or gitlab.epfl.ch** → `POST /api/jobs` with
     the HTTPS repo URL (`audit_type=full`).
   - **Anything else** (private GitHub, other GitLab hosts, unknown) →
     printed as `MANUAL …` on stdout and collected in `manual_repos.txt`;
     upload those zips by hand.
3. Each job is polled (`GET /api/jobs/<job_id>`) until it reports
   `success` + `report_ready`, then the report is downloaded from
   `GET /download/<job_id>` and saved as
   `reports/<project_id>-<title-slug>.md`
   (e.g. `0014-resslab-hub-5-explore.md`). Projects with several repos
   get one report per repo, suffixed with the repo name.

`state.json` tracks each task as `pending:<job-id>` → `done`; reruns
resume pending jobs instead of resubmitting. Analyses can take from
minutes to ~2 h (queued on EPFL RCP AIaaS).

## Setup

```bash
uv sync                          # deps: playwright, requests
uv run playwright install chromium
```

## One-time login (EPFL SSO)

```bash
uv run python login.py
```

Works with any tab the login completes in (context-level detection) and
uses a persistent profile (`browser_profile/`), so an interrupted login
is recoverable by rerunning. Rerun `login.py` whenever the session
expires (bulk run will tell you: "Stored session is no longer valid").

## Usage

```bash
# 1. put the project list in projects.json (format: see projects.example.json)
# 2. preview classification without submitting:
uv run python bulk_upload.py --input projects.json --dry-run

# 3. test on a single project:
uv run python bulk_upload.py --input projects.json --only 0014

# 4. full run (resumable):
uv run python bulk_upload.py --input projects.json
```

## Files

| File | Purpose |
| --- | --- |
| `login.py` | one-time headed SSO login → `storage_state.json` |
| `core.py` | repo classification, slug naming, resume state |
| `bulk_upload.py` | bulk driver CLI |
| `projects.example.json` | expected input format |
| `reports/` | downloaded analysis reports (gitignored) |
| `state.json` | per-task status (`pending:<job-id>` / `done`), resumable runs (gitignored) |

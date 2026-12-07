"""Core helpers: repo classification, naming, and resume state."""

import json
import re
import time
import unicodedata
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from urllib.parse import quote, urlparse

import requests


class RepoKind(Enum):
    GITHUB_PUBLIC = "github_public"        # submit the link directly
    GITLAB_EPFL_PUBLIC = "gitlab_epfl_public"  # public on gitlab.epfl.ch: link works too
    GITHUB_PRIVATE = "github_private"      # manual (needs archive)
    GITLAB_OTHER = "gitlab_other"          # manual (needs archive)
    OTHER = "other"                        # manual (unknown host)


@dataclass
class Repo:
    project: dict
    url: str
    kind: RepoKind

    @property
    def name(self) -> str:
        """Repository name, e.g. 'resslab-hub'."""
        path = urlparse(self.url).path.strip("/")
        return path.split("/")[-1] if path else self.url

    @property
    def automatable(self) -> bool:
        return self.kind is RepoKind.GITHUB_PUBLIC


def slugify(text: str) -> str:
    """'RESSLAB Hub #5 (Explore)' -> 'resslab-hub-5-explore'."""
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).lower()
    return text.strip("-")


def classify_repo(url: str, timeout: float = 15.0) -> RepoKind:
    """Decide how a repo can be analyzed.

    Per the auditor's docs, public repos on github.com AND
    gitlab.epfl.ch can be audited straight from their HTTPS URL.
    """
    host = (urlparse(url).hostname or "").lower()
    if host in ("github.com", "www.github.com"):
        return RepoKind.GITHUB_PUBLIC if github_repo_is_public(url, timeout) else RepoKind.GITHUB_PRIVATE
    if host == "gitlab.epfl.ch":
        return RepoKind.GITLAB_EPFL_PUBLIC if gitlab_epfl_repo_is_public(url, timeout) else RepoKind.GITLAB_OTHER
    if "gitlab" in host:
        return RepoKind.GITLAB_OTHER
    return RepoKind.OTHER


def github_repo_is_public(url: str, timeout: float = 15.0) -> bool | None:
    """True if the GitHub repo is public, None if we cannot tell
    (network error, rate limit, redirect ambiguity)."""
    path = urlparse(url).path.strip("/")
    owner_repo = "/".join(p for p in path.split("/")[:2] if p)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", owner_repo):
        return None
    try:
        r = requests.get(
            f"https://api.github.com/repos/{owner_repo}",
            timeout=timeout,
            headers={"Accept": "application/vnd.github+json"},
        )
    except requests.RequestException:
        return None
    if r.status_code == 200:
        try:
            return r.json().get("private") is False
        except ValueError:
            return None
    return None  # 404 (private or gone), 403 (rate limit), ...


def gitlab_epfl_repo_is_public(url: str, timeout: float = 15.0) -> bool | None:
    """True if the project is publicly readable on gitlab.epfl.ch.

    The GitLab API v4 returns 200 for public projects without auth,
    and 401/403/404 for private/internal ones.
    """
    path = urlparse(url).path.strip("/")
    path = re.sub(r"\.git$", "", path)
    parts = [p for p in path.split("/") if p]
    if not parts:
        return None
    quoted = quote("/".join(parts), safe="")
    try:
        r = requests.get(
            f"https://gitlab.epfl.ch/api/v4/projects/{quoted}",
            timeout=timeout,
        )
    except requests.RequestException:
        return None
    if r.status_code == 200:
        try:
            return r.json().get("visibility") == "public"
        except ValueError:
            return None
    return None


def report_filename(project: dict, repo: Repo, repo_count: int) -> str:
    """Report file name for one (project, repo) pair.

    Single-repo projects:  <project_id>-<title-slug>.md
    Multi-repo projects:   <project_id>-<title-slug>-<repo-name>.md
    """
    base = f"{project['project_id']}-{slugify(project['title'])}"
    if repo_count > 1:
        base = f"{base}-{slugify(repo.name)}"
    return f"{base}.md"


def task_key(project: dict, repo: Repo) -> str:
    return f"{project['project_id']}::{repo.url}"


def load_state(path: Path) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text())
        except ValueError:
            pass
    return {}


def save_state(path: Path, state: dict) -> None:
    path.write_text(json.dumps(state, indent=2, sort_keys=True))

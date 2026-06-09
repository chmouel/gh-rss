"""GitHub API interactions and event fetching.

Handles GitHub API calls, caching, state management, and event collection.
"""

import sqlite3
import sys
from datetime import datetime, timezone
from fnmatch import fnmatch

import PyRSS2Gen
import requests

import db
from config import EVENT_TYPE_TO_KEY, log_message

API_BASE = "https://api.github.com"


def is_bot_event(event: dict) -> bool:
    """Check if an event was created by a bot account."""
    login = event.get("actor", {}).get("login", "")
    if login.endswith("[bot]"):
        return True
    payload = event.get("payload", {})
    for key in ("comment", "pull_request", "review", "issue"):
        obj = payload.get(key)
        if isinstance(obj, dict):
            user = obj.get("user")
            if isinstance(user, dict) and user.get("type") == "Bot":
                return True
    return False


def parse_timestamp(value: str) -> datetime:
    """Parse GitHub timestamp string to datetime."""
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def format_timestamp(value: datetime) -> str:
    """Format datetime to GitHub timestamp string."""
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def github_session(token: str) -> requests.Session:
    """Create a requests session configured for GitHub API."""
    session = requests.Session()
    session.headers.update(
        {
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "github-activity-rss",
        }
    )
    return session


def get_authenticated_user(session: requests.Session) -> str | None:
    """Fetch the authenticated user's login."""
    try:
        response = session.get(f"{API_BASE}/user")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json().get("login")
    except (requests.RequestException, ValueError):
        return None


def get_repo_stars(session: requests.Session, repo: str) -> int | None:
    """Fetch the current star count for a repository."""
    try:
        response = session.get(f"{API_BASE}/repos/{repo}")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json().get("stargazers_count")
    except (requests.RequestException, ValueError):
        return None


def github_paginated(session: requests.Session, url: str, params: dict | None = None):
    """Paginate through GitHub API results."""
    while url:
        response = session.get(url, params=params)
        if (
            response.status_code == 403
            and response.headers.get("X-RateLimit-Remaining") == "0"
        ):
            reset = response.headers.get("X-RateLimit-Reset")
            if reset:
                reset_time = datetime.fromtimestamp(int(reset), tz=timezone.utc)
                raise RuntimeError(
                    f"GitHub rate limit exceeded, resets at {reset_time.isoformat()}"
                )
            raise RuntimeError("GitHub rate limit exceeded.")
        response.raise_for_status()
        yield response
        url = response.links.get("next", {}).get("url")
        params = None


def detect_owner_type(session: requests.Session, owner: str) -> str:
    """Detect if owner is a User or Organization."""
    response = session.get(f"{API_BASE}/users/{owner}")
    if response.status_code == 404:
        raise RuntimeError(f"owner not found: {owner}")
    response.raise_for_status()
    return response.json().get("type", "User")


def list_repos(session: requests.Session, owner: str, owner_type: str) -> list[str]:
    """List all non-fork, non-archived repos for an owner."""
    if owner_type == "Organization":
        url = f"{API_BASE}/orgs/{owner}/repos"
        params = {"per_page": 100, "type": "all"}
    else:
        url = f"{API_BASE}/users/{owner}/repos"
        params = {"per_page": 100, "type": "owner"}
    repos = []
    for response in github_paginated(session, url, params=params):
        for repo in response.json():
            if repo.get("fork") or repo.get("archived"):
                continue
            repos.append(repo.get("name", ""))
    return [repo for repo in repos if repo]


def has_glob(value: str) -> bool:
    """Check if a string contains glob characters."""
    return any(char in value for char in "*?[")


def expand_repos(
    session: requests.Session,
    patterns: list[str],
    conn: sqlite3.Connection,
    cache_days: int,
    verbose: bool,
) -> list[str]:
    """Expand repo patterns (including globs) to concrete repo names."""
    expanded = set()
    for pattern in patterns:
        if "/" not in pattern:
            raise RuntimeError(f"invalid repo pattern (expected owner/name): {pattern}")
        owner, repo_part = pattern.split("/", 1)
        if has_glob(repo_part):
            repos = db.get_cached_owner_repos(conn, owner, cache_days)
            if repos is None:
                owner_type = db.get_cached_owner_type(conn, owner) or detect_owner_type(
                    session, owner
                )
                log_message(
                    f"cache miss: fetching repos for {owner} ({owner_type})", verbose
                )
                repos = list_repos(session, owner, owner_type)
                db.update_owner_cache(conn, owner, owner_type, repos)
                log_message(f"fetched {len(repos)} repos for {owner}", verbose)
            else:
                log_message(f"cache hit: repos for {owner}", verbose)
            matches = [
                repo_name for repo_name in repos if fnmatch(repo_name, repo_part)
            ]
            if not matches:
                print(f"warning: no repos matched {pattern}", file=sys.stderr)
            for repo_name in matches:
                expanded.add(f"{owner}/{repo_name}")
        else:
            expanded.add(pattern)
            log_message(f"explicit repo: {pattern}", verbose)
    return sorted(expanded)


def fetch_pull_request(
    session: requests.Session, repo: str, payload: dict
) -> dict | None:
    """Fetch full PR details from API."""
    pr = payload.get("pull_request") or {}
    url = pr.get("url")
    number = pr.get("number") or payload.get("number")
    if not url and not number:
        return None
    fetch_url = url or f"{API_BASE}/repos/{repo}/pulls/{number}"
    response = session.get(fetch_url)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json()


def collect_repo_items(
    session: requests.Session,
    repo: str,
    selected_types: list[str],
    cutoff_by_type: dict[str, datetime],
    conn: sqlite3.Connection,
    authenticated_user: str | None = None,
) -> list[tuple[datetime, PyRSS2Gen.RSSItem, bool]]:
    """Collect RSS items for a repository's events.

    This function is imported by rss.py through the build_item function.
    We need to import build_item here to avoid circular dependency.
    """
    # Import build_item locally to avoid circular import
    from rss import build_item

    type_states = {}
    seen_sets = {}
    for type_key in selected_types:
        seen_list = db.get_seen_ids(conn, repo, type_key)
        type_states[type_key] = {
            "new_events": [],
            "latest": None,
        }
        seen_sets[type_key] = set(seen_list)

    global_cutoff = min(cutoff_by_type.values())
    items = []
    url = f"{API_BASE}/repos/{repo}/events"
    params = {"per_page": 100}
    stop = False
    for response in github_paginated(session, url, params=params):
        for event in response.json():
            created_at = parse_timestamp(event["created_at"])
            if created_at < global_cutoff:
                stop = True
                break
            type_key = EVENT_TYPE_TO_KEY.get(event.get("type"))
            if type_key not in selected_types:
                continue
            cutoff = cutoff_by_type[type_key]
            event_id = str(
                event.get("id")
                or f"{repo}:{event.get('type')}:{event.get('created_at')}"
            )
            seen_set = seen_sets[type_key]
            if created_at < cutoff:
                continue
            if created_at == cutoff and event_id in seen_set:
                continue
            if event_id in seen_set:
                continue
            # Skip events from the authenticated user
            if authenticated_user:
                actor = event.get("actor", {}).get("login", "")
                if actor == authenticated_user:
                    continue
            if event.get("type") == "PullRequestEvent":
                payload = event.get("payload", {})
                pr = payload.get("pull_request") or {}
                if not pr.get("title") or (
                    not pr.get("html_url") and not pr.get("url")
                ):
                    try:
                        details = fetch_pull_request(session, repo, payload)
                    except requests.HTTPError:
                        details = None
                    if details:
                        payload["pull_request"] = details
                        event["payload"] = payload
            item = build_item(repo, event, created_at, session)
            if item:
                items.append((created_at, item, is_bot_event(event)))
            seen_set.add(event_id)
            type_states[type_key]["new_events"].append(
                (event_id, db.format_timestamp(created_at))
            )
            latest = type_states[type_key]["latest"]
            if latest is None or created_at > latest:
                type_states[type_key]["latest"] = created_at
        if stop:
            break

    for type_key, info in type_states.items():
        last_seen = None
        if info["latest"] is not None:
            last_seen = format_timestamp(info["latest"])
        db.update_seen_events(conn, repo, type_key, info["new_events"], last_seen)

    return items

"""Configuration management for github-activity-rss.

Handles argument parsing, configuration file loading, and type validation.
"""

import argparse
import sys
from pathlib import Path

import yaml

# Event type mappings
EVENT_TYPES = {
    "stars": "WatchEvent",
    "issues": "IssuesEvent",
    "prs": "PullRequestEvent",
    "pushes": "PushEvent",
    "releases": "ReleaseEvent",
    "issue-comments": "IssueCommentEvent",
    "pr-reviews": "PullRequestReviewEvent",
    "pr-review-comments": "PullRequestReviewCommentEvent",
    "commit-comments": "CommitCommentEvent",
    "create": "CreateEvent",
    "delete": "DeleteEvent",
    "forks": "ForkEvent",
    "deployments": "DeploymentEvent",
    "deployment-status": "DeploymentStatusEvent",
    "wiki": "GollumEvent",
}
EVENT_TYPE_TO_KEY = {value: key for key, value in EVENT_TYPES.items()}

# Sub-types refine a parent type by payload action (used in custom feed routing only).
# Each entry maps sub-type -> (parent_type, set of matching title actions).
EVENT_SUB_TYPES = {
    "prs-opened": ("prs", {"opened", "reopened"}),
    "prs-closed": ("prs", {"closed", "merged"}),
}


def parse_types(value: str) -> list[str]:
    """Parse comma-separated event types and validate them."""
    types = [item.strip().lower() for item in value.split(",") if item.strip()]
    if not types:
        raise argparse.ArgumentTypeError("types must not be empty")
    invalid = [item for item in types if item not in EVENT_TYPES]
    if invalid:
        raise argparse.ArgumentTypeError(
            f"invalid types: {', '.join(sorted(set(invalid)))}"
        )
    return types


def load_config_file(path: Path | None = None) -> dict:
    """Load configuration from YAML file."""
    if path is None:
        path = Path.home() / ".config" / "github-activity-rss" / "config.yaml"

    if not path.exists():
        return {}

    try:
        content = path.read_text()
        config = yaml.safe_load(content) or {}
        if not isinstance(config, dict):
            raise RuntimeError(
                f"config file must be a YAML object, got {type(config).__name__}"
            )
        return config
    except yaml.YAMLError as exc:
        raise RuntimeError(f"config file is not valid YAML: {path}") from exc


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments and merge with config file."""
    parser = argparse.ArgumentParser(
        description="Generate an RSS feed from GitHub repo activity.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="Path to config file (default: ~/.config/github-activity-rss/config.yaml).",
    )
    parser.add_argument(
        "--repo",
        action="append",
        help="Repo or glob (owner/name or owner/pattern). Repeatable.",
    )
    parser.add_argument(
        "--state-file",
        help="Path to the SQLite database file.",
    )
    parser.add_argument(
        "--types",
        type=parse_types,
        default=parse_types(
            "stars,issues,prs,pushes,releases,issue-comments,pr-reviews,"
            "pr-review-comments,commit-comments,create,delete,forks,deployments,"
            "deployment-status,wiki"
        ),
        help=(
            "Comma-separated list: stars,issues,prs,pushes,releases,issue-comments,"
            "pr-reviews,pr-review-comments,commit-comments,create,delete,forks,"
            "deployments,deployment-status,wiki."
        ),
    )
    parser.add_argument(
        "--since-days",
        type=int,
        default=7,
        help="Look back window in days, default: 7.",
    )
    parser.add_argument(
        "--repo-cache-days",
        type=int,
        default=7,
        help="Days to cache owner repo listings, default: 7.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print verbose progress to stderr.",
    )
    parser.add_argument(
        "--feed-organization",
        choices=["single", "by-type", "custom"],
        default="single",
        help="Feed organization: 'single' for one feed, 'by-type' for separate feeds per event type, 'custom' for user-defined groupings. Default: single.",
    )
    parser.add_argument(
        "--output-dir",
        help="Output directory for feeds (used with --feed-organization=by-type). Default: current directory.",
    )

    # Parse arguments and load config file
    args = parser.parse_args()
    config = load_config_file(args.config)

    # Merge config file values with CLI args (CLI takes precedence)
    if config:
        if not args.repo and "repo" in config:
            repo_config = config["repo"]
            if isinstance(repo_config, list):
                args.repo = repo_config
            elif isinstance(repo_config, str):
                args.repo = [repo_config]

        if not args.state_file and "state-file" in config:
            args.state_file = str(Path(config["state-file"]).expanduser())

        if "html_url" in config:
            args.html_url = config["html_url"]

        if "types" in config and args.types == parse_types(
            "stars,issues,prs,pushes,releases,issue-comments,pr-reviews,"
            "pr-review-comments,commit-comments,create,delete,forks,deployments,"
            "deployment-status,wiki"
        ):
            args.types = parse_types(config["types"])

        if "since-days" in config:
            args.since_days = config["since-days"]

        if "repo-cache-days" in config:
            args.repo_cache_days = config["repo-cache-days"]

        if not args.verbose and "verbose" in config:
            args.verbose = bool(config["verbose"])

        if args.feed_organization == "single" and "feed-organization" in config:
            args.feed_organization = config["feed-organization"]

        if not args.output_dir:
            output_dir_value = config.get("output-dir") or config.get("output_dir")
            if output_dir_value:
                args.output_dir = str(Path(output_dir_value).expanduser())

    # Store custom-feeds config for later (from config file)
    args.custom_feeds_config = config.get("custom-feeds") if config else None

    # Validate required arguments
    if not args.repo:
        parser.error("--repo is required (either from CLI or config file)")

    if not args.state_file:
        parser.error("--state-file is required (either from CLI or config file)")

    return args


def has_glob(value: str) -> bool:
    """Check if a string contains glob characters."""
    return any(char in value for char in "*?[")


def log_message(message: str, verbose: bool) -> None:
    """Print a message to stderr if verbose mode is enabled."""
    if verbose:
        print(message, file=sys.stderr)

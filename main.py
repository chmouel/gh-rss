#!/usr/bin/env -S uv --quiet run --script
# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "PyRSS2Gen",
#     "requests",
#     "PyYAML",
#     "mistune",
# ]
# ///
"""GitHub Activity RSS Generator - Main Entry Point.

This script generates RSS feeds from GitHub repository activity.
It supports multiple feed organization modes and caches state between runs.
"""

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

import db
from config import parse_args, log_message
from api import (
    github_session,
    get_authenticated_user,
    expand_repos,
    collect_repo_items,
    parse_timestamp,
)
from rss import (
    organize_items_by_type,
    organize_items_by_custom_feeds,
    parse_custom_feeds,
    generate_rss_feed,
    generate_opml,
    get_feed_filename_for_type,
)


def main() -> int:
    """Main entry point for github-activity-rss."""
    # 1. Parse configuration
    args = parse_args()

    # 2. Validate arguments
    if args.since_days < 0:
        print("--since-days must be >= 0", file=sys.stderr)
        return 2
    if args.repo_cache_days < 0:
        print("--repo-cache-days must be >= 0", file=sys.stderr)
        return 2

    # 3. Initialize
    log_message("starting github-activity-rss", args.verbose)
    token = os.getenv("GITHUB_TOKEN")
    if not token:
        print("GITHUB_TOKEN is required", file=sys.stderr)
        return 2

    # 4. Initialize database
    db_path = Path(args.state_file)
    if not db_path.parent.exists():
        print(f"database directory does not exist: {db_path.parent}", file=sys.stderr)
        return 2

    log_message(f"initializing database at {db_path}", args.verbose)
    try:
        conn = db.init_db(db_path)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    try:
        session = github_session(token)
        authenticated_user = get_authenticated_user(session)
        if authenticated_user:
            log_message(f"authenticated as: {authenticated_user}", args.verbose)

        # 5. Expand repos
        repos = expand_repos(
            session, args.repo, conn, args.repo_cache_days, args.verbose
        )
        if not repos:
            print("no repositories selected", file=sys.stderr)
            return 1
        log_message(f"selected {len(repos)} repos", args.verbose)

        # 6. Collect events
        since_cutoff = datetime.now(timezone.utc) - timedelta(days=args.since_days)
        selected_types = args.types
        log_message(
            f"types={','.join(selected_types)} since_days={args.since_days}",
            args.verbose,
        )

        all_items = []
        for repo in repos:
            cutoff_by_type = {}
            for type_key in selected_types:
                last_seen = db.get_last_seen(conn, repo, type_key)
                last_seen_dt = parse_timestamp(last_seen) if last_seen else None
                cutoff = since_cutoff
                if last_seen_dt and last_seen_dt > cutoff:
                    cutoff = last_seen_dt
                cutoff_by_type[type_key] = cutoff
            try:
                log_message(f"fetching events for {repo}", args.verbose)
                repo_items = collect_repo_items(
                    session,
                    repo,
                    selected_types,
                    cutoff_by_type,
                    conn,
                    authenticated_user,
                )
                all_items.extend(repo_items)
                log_message(f"{repo}: {len(repo_items)} items", args.verbose)
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response else "unknown"
                print(f"error fetching {repo}: {status}", file=sys.stderr)
                # If repo is not found (404) remove it from the state DB to avoid
                # repeatedly trying to fetch a repo that no longer exists.
                try:
                    if exc.response is not None and exc.response.status_code == 404:
                        log_message(
                            f"repo not found, removing from state DB: {repo}",
                            args.verbose,
                        )
                        try:
                            db.remove_repo(conn, repo)
                        except RuntimeError as err:
                            # Log removal failure but continue processing other repos
                            print(
                                f"failed to remove {repo} from state DB: {err}",
                                file=sys.stderr,
                            )
                except Exception:
                    # Be defensive: don't let unexpected errors stop the main loop
                    pass
            except RuntimeError as exc:
                print(str(exc), file=sys.stderr)
                return 1

        # 7. Separate bot items from human items
        human_items = [(dt, item) for dt, item, is_bot in all_items if not is_bot]
        bot_items = [(dt, item) for dt, item, is_bot in all_items if is_bot]
        log_message(
            f"partitioned: {len(human_items)} human, {len(bot_items)} bot items",
            args.verbose,
        )

        # Sort human items for feed generation
        human_items.sort(key=lambda item: item[0], reverse=True)
        rss_items = [item for _, item in human_items]

        # 8. Organize and write feeds based on organization mode
        opml_entries = None
        output_dir = None
        if args.feed_organization == "custom":
            # Create feeds based on custom configuration
            custom_feeds = parse_custom_feeds(args.custom_feeds_config)
            if not custom_feeds:
                print(
                    "error: feed-organization=custom requires custom-feeds configuration",
                    file=sys.stderr,
                )
                return 1

            output_dir = Path(args.output_dir) if args.output_dir else Path(".")
            output_dir.mkdir(parents=True, exist_ok=True)

            organized = organize_items_by_custom_feeds(human_items, custom_feeds)
            opml_entries = []

            total_items = 0
            for feed_name, items_tuple_list in organized.items():
                filename = f"{feed_name}.xml"
                output_file = output_dir / filename
                title = custom_feeds[feed_name]["title"]
                image = custom_feeds[feed_name].get("image")

                if not items_tuple_list:
                    log_message(f"custom feed '{feed_name}': no items", args.verbose)
                else:
                    # Sort items for this feed
                    items_tuple_list.sort(key=lambda item: item[0], reverse=True)
                    rss_feed_items = [item for _, item in items_tuple_list]
                    total_items += len(rss_feed_items)

                    generate_rss_feed(title, rss_feed_items, str(output_file), image)
                    log_message(
                        f"wrote {len(rss_feed_items)} items to custom feed '{feed_name}' -> {output_file}",
                        args.verbose,
                    )

                # Always include in OPML if the feed file exists on disk
                if output_file.exists():
                    opml_entries.append((title, f"{args.html_url}/{filename}"))

            log_message(
                f"total: {total_items} items written to {output_dir}", args.verbose
            )

        elif args.feed_organization == "by-type":
            # Create separate feeds for each event type
            output_dir = Path(args.output_dir) if args.output_dir else Path(".")
            output_dir.mkdir(parents=True, exist_ok=True)

            organized = organize_items_by_type(human_items, selected_types)
            opml_entries = []

            total_items = 0
            for type_key, items_tuple_list in organized.items():
                filename = get_feed_filename_for_type(type_key)
                output_file = output_dir / filename
                title = f"GitHub {type_key.replace('-', ' ').title()} Activity"

                if items_tuple_list:
                    # Sort items for this type
                    items_tuple_list.sort(key=lambda item: item[0], reverse=True)
                    rss_feed_items = [item for _, item in items_tuple_list]
                    total_items += len(rss_feed_items)

                    generate_rss_feed(title, rss_feed_items, str(output_file))
                    log_message(
                        f"wrote {len(rss_feed_items)} {type_key} items to {output_file}",
                        args.verbose,
                    )

                # Always include in OPML if the feed file exists on disk
                if output_file.exists():
                    opml_entries.append((title, filename))

            log_message(
                f"total: {total_items} items written to {output_dir}", args.verbose
            )
        else:
            # Single combined feed (original behavior)
            log_message(f"writing {len(rss_items)} rss items", args.verbose)
            generate_rss_feed("GitHub Repo Activity", rss_items, None)

        # 9. Generate bot feed if there are bot items
        if bot_items:
            bot_items.sort(key=lambda item: item[0], reverse=True)
            bot_rss_items = [item for _, item in bot_items]
            if args.feed_organization in ("by-type", "custom"):
                output_dir = Path(args.output_dir) if args.output_dir else Path(".")
                output_dir.mkdir(parents=True, exist_ok=True)
                bot_output = output_dir / "bots.xml"
                generate_rss_feed("GitHub Bot Activity", bot_rss_items, str(bot_output))
            else:
                generate_rss_feed("GitHub Bot Activity", bot_rss_items, "bots.xml")
            log_message(
                f"wrote {len(bot_rss_items)} bot items to bots.xml", args.verbose
            )

        # Include bots.xml in OPML if the file exists on disk
        if opml_entries is not None and output_dir is not None:
            bot_file = output_dir / "bots.xml"
            if bot_file.exists():
                opml_entries.append(
                    ("GitHub Bot Activity", f"{args.html_url}/bots.xml")
                )

        # 10. Write dynamic OPML when multiple feeds were generated
        if opml_entries is not None and output_dir is not None:
            opml_path = output_dir / "feeds.opml"
            generate_opml(opml_entries, opml_path)
            log_message(f"wrote OPML to {opml_path}", args.verbose)

        return 0
    finally:
        conn.close()
        log_message(f"closed database connection at {db_path}", args.verbose)


if __name__ == "__main__":
    raise SystemExit(main())

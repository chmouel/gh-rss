"""RSS feed generation and HTML formatting.

Handles RSS item building, HTML formatting, emoji conversion, and feed organization.
"""
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from datetime import datetime, timezone

import PyRSS2Gen
import mistune
import requests

from config import EVENT_TYPES, EVENT_TYPE_TO_KEY, EVENT_SUB_TYPES

# Event type badges: emoji and color
EVENT_BADGES = {
    "WatchEvent": ("⭐", "#FBD473"),
    "IssuesEvent": ("🟠", "#FB8500"),
    "PullRequestEvent": ("🔵", "#4A90E2"),
    "PushEvent": ("🟢", "#28A745"),
    "ReleaseEvent": ("🏷️", "#6F42C1"),
    "IssueCommentEvent": ("💬", "#FFC107"),
    "PullRequestReviewEvent": ("👁️", "#17A2B8"),
    "PullRequestReviewCommentEvent": ("💭", "#20C997"),
    "CommitCommentEvent": ("📝", "#E83E8C"),
    "CreateEvent": ("✨", "#5A7CFA"),
    "DeleteEvent": ("🗑️", "#DC3545"),
    "ForkEvent": ("🍴", "#6C757D"),
    "DeploymentEvent": ("🚀", "#FF6B6B"),
    "DeploymentStatusEvent": ("📊", "#4ECDC4"),
    "GollumEvent": ("📄", "#A29BFE"),
}

# GitHub emoji mapping - common ones used in issues/PRs
GITHUB_EMOJIS = {
    "smile": "😄",
    "laughing": "😆",
    "blush": "😊",
    "heart": "❤️",
    "heart_eyes": "😍",
    "kissing_heart": "😘",
    "wink": "😉",
    "grin": "😁",
    "stuck_out_tongue_winking_eye": "😜",
    "stuck_out_tongue_closed_eyes": "😝",
    "sleeping": "😴",
    "worried": "😟",
    "frowning": "☹️",
    "anguished": "😧",
    "angry": "😠",
    "rage": "😡",
    "cry": "😢",
    "disappointed_relieved": "😥",
    "sweat": "😓",
    "sunglasses": "😎",
    "dizzy_face": "😵",
    "thinking": "🤔",
    "raised_hand": "✋",
    "thumbsup": "👍",
    "thumbsdown": "👎",
    "ok_hand": "👌",
    "punch": "👊",
    "fist": "✊",
    "clap": "👏",
    "fire": "🔥",
    "tada": "🎉",
    "confetti_ball": "🎊",
    "100": "💯",
    "checkmark": "✓",
    "x": "❌",
    "warning": "⚠️",
    "bug": "🐛",
    "construction": "🔨",
    "rocket": "🚀",
    "eyes": "👀",
    "star": "⭐",
    "sparkles": "✨",
    "wave": "👋",
    "pray": "🙏",
}


def snippet_from_text(text: str | None, length: int = 20) -> str | None:
    """Extract a short snippet from text."""
    if not text:
        return None
    collapsed = " ".join(text.split())
    if not collapsed:
        return None
    if len(collapsed) <= length:
        return collapsed
    return f"{collapsed[:length]}..."


def format_user_name(username: str) -> str:
    """Format user name, converting bots to 'Bot botname' format."""
    if "[bot]" in username:
        clean_name = username.replace(" [bot]", "").replace("[bot]", "")
        return f"🤖 Bot {clean_name}"
    return username


def get_event_badge(event_type: str) -> tuple[str, str]:
    """Get emoji and color badge for an event type."""
    return EVENT_BADGES.get(event_type, ("•", "#6C757D"))


def convert_github_emojis(text: str) -> str:
    """Convert GitHub-style emojis (:name:) to unicode emojis."""
    import re

    def replace_emoji(match):
        emoji_name = match.group(1)
        return GITHUB_EMOJIS.get(emoji_name, match.group(0))

    return re.sub(r":([a-z_0-9]+):", replace_emoji, text)


def get_status_badges(event_type: str, payload: dict) -> str:
    """Generate status badges for PRs and Issues."""
    badges = []

    if event_type == "PullRequestEvent":
        pr = payload.get("pull_request", {})
        if pr.get("draft"):
            badges.append(
                '<span style="display: inline-block; padding: 2px 6px; margin: 0 4px 0 0; background: #FFC107; color: #000; border-radius: 3px; font-size: 0.8em; font-weight: bold;">[DRAFT]</span>'
            )
        if pr.get("merged"):
            badges.append(
                '<span style="display: inline-block; padding: 2px 6px; margin: 0 4px 0 0; background: #6F42C1; color: #fff; border-radius: 3px; font-size: 0.8em; font-weight: bold;">[MERGED]</span>'
            )
        elif pr.get("state") == "closed":
            badges.append(
                '<span style="display: inline-block; padding: 2px 6px; margin: 0 4px 0 0; background: #DC3545; color: #fff; border-radius: 3px; font-size: 0.8em; font-weight: bold;">[CLOSED]</span>'
            )

        # Check review state
        if event_type == "PullRequestEvent":
            action = payload.get("action", "")
            if "review" in str(payload).lower():
                review_state = payload.get("review", {}).get("state", "")
                if review_state == "approved":
                    badges.append(
                        '<span style="display: inline-block; padding: 2px 6px; margin: 0 4px 0 0; background: #28A745; color: #fff; border-radius: 3px; font-size: 0.8em; font-weight: bold;">[APPROVED]</span>'
                    )
                elif review_state == "changes_requested":
                    badges.append(
                        '<span style="display: inline-block; padding: 2px 6px; margin: 0 4px 0 0; background: #FD7E14; color: #fff; border-radius: 3px; font-size: 0.8em; font-weight: bold;">[CHANGES REQUESTED]</span>'
                    )

    elif event_type == "IssuesEvent":
        issue = payload.get("issue", {})
        if issue.get("state") == "closed":
            badges.append(
                '<span style="display: inline-block; padding: 2px 6px; margin: 0 4px 0 0; background: #DC3545; color: #fff; border-radius: 3px; font-size: 0.8em; font-weight: bold;">[CLOSED]</span>'
            )

    return "".join(badges)


def format_body(body: str | None, max_lines: int = 10) -> str:
    """Format issue/PR/comment body as HTML, converting markdown and emojis to HTML."""
    if not body:
        return ""
    # Convert GitHub-style emojis first
    body = convert_github_emojis(body)
    lines = body.strip().split("\n")
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines.append("...")
    text = "\n".join(lines)
    try:
        # Use mistune to convert markdown to HTML
        markdown = mistune.create_markdown(escape=True, hard_wrap=True)
        html = markdown(text).strip()
        # Remove the wrapper <p> tags that mistune adds for simple content
        if html.startswith("<p>") and html.endswith("</p>"):
            html = html[3:-4]
    except Exception:
        # Fallback: simple HTML escaping if markdown parsing fails
        html = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        html = html.replace("\n", "<br/>")
    return f"<div style='margin-top: 8px; padding: 8px; background: #f6f8fa; border-left: 3px solid #0969da; font-size: 0.9em; line-height: 1.5;'>{html}</div>"


def pr_title_or_number(pr: dict, number: str) -> str:
    """Get PR title or fallback to number."""
    title = pr.get("title")
    if title:
        return title
    if number != "unknown":
        return f"PR{number}"
    return "(no title)"


def to_html_url(url: str | None) -> str | None:
    """Convert GitHub API URL to HTML URL."""
    if not url:
        return None
    if "api.github.com/repos/" not in url:
        return None
    html = url.replace("https://api.github.com/repos", "https://github.com")
    return html.replace("/pulls/", "/pull/")


def ref_link(repo: str, ref_type: str | None, ref: str | None) -> str:
    """Generate GitHub URL for a ref (branch/tag)."""
    if not ref_type or not ref:
        return f"https://github.com/{repo}"
    if ref_type == "branch":
        return f"https://github.com/{repo}/tree/{ref}"
    if ref_type == "tag":
        return f"https://github.com/{repo}/releases/tag/{ref}"
    return f"https://github.com/{repo}"


def deployments_link(repo: str) -> str:
    """Generate GitHub deployments URL."""
    return f"https://github.com/{repo}/deployments"


def build_item(
    repo: str,
    event: dict,
    created_at: datetime,
    session: requests.Session | None = None,
) -> PyRSS2Gen.RSSItem | None:
    """Build an RSS item from a GitHub event.

    This is the core function that transforms GitHub events into RSS items.
    It handles all event types and formats them appropriately.
    """
    # Import get_repo_stars locally to avoid circular import
    from api import get_repo_stars

    event_id = (
        event.get("id") or f"{repo}:{event.get('type')}:{event.get('created_at')}"
    )
    actor = event.get("actor", {}).get("login", "unknown")
    actor_avatar = event.get("actor", {}).get("avatar_url", "")
    payload = event.get("payload", {})
    event_type = event.get("type")

    def add_avatar(text: str) -> str:
        if not actor_avatar:
            return text
        return f'<img src="{actor_avatar}&s=32" width="24" height="24" style="vertical-align: middle; margin-right: 6px; border-radius: 3px; opacity: 0.9;"> {text}'

    if event_type == "WatchEvent":
        badge_emoji, _ = get_event_badge(event_type)
        title = f"{badge_emoji} [{repo}] Starred by {actor}"
        link = f"https://github.com/{repo}/stargazers"
        base_description = add_avatar(f"{actor} starred {repo}.")

        # Fetch and add star count if session is available
        star_count = None
        if session:
            star_count = get_repo_stars(session, repo)

        if star_count is not None:
            star_text = f"<div style='margin-top: 6px; font-size: 0.9em; color: #57606a;'>⭐ {star_count:,} star{'s' if star_count != 1 else ''}</div>"
            description = base_description + star_text
        else:
            description = base_description
    elif event_type == "IssuesEvent":
        issue = payload.get("issue", {})
        action = payload.get("action", "updated")
        number = issue.get("number", "unknown")
        title_text = issue.get("title") or "(no title)"
        link = (
            issue.get("html_url")
            or to_html_url(issue.get("url"))
            or f"https://github.com/{repo}/issues"
        )
        author = issue.get("user", {}).get("login", "unknown")
        badge_emoji, _ = get_event_badge(event_type)
        status_badges = get_status_badges(event_type, payload)
        title = f"{badge_emoji} [{repo}] Issue {action}: {title_text}"
        body = format_body(issue.get("body"))
        status_html = (
            f"<div style='margin-bottom: 8px;'>{status_badges}</div>"
            if status_badges
            else ""
        )
        description = (
            add_avatar(f"Issue #{number} {action} by {author}.") + status_html + body
        )
    elif event_type == "PullRequestEvent":
        pr = payload.get("pull_request", {})
        action = payload.get("action", "updated")
        if action == "closed" and pr.get("merged"):
            action = "merged"
        number = pr.get("number", "unknown")
        title_text = pr_title_or_number(pr, str(number))
        link = (
            pr.get("html_url")
            or to_html_url(pr.get("url"))
            or f"https://github.com/{repo}/pulls"
        )
        author = pr.get("user", {}).get("login", "unknown")
        badge_emoji, _ = get_event_badge(event_type)
        status_badges = get_status_badges(event_type, payload)
        title = f"{badge_emoji} [{repo}] PR {action}: {title_text}"
        additions = pr.get("additions", 0)
        deletions = pr.get("deletions", 0)
        changed_files = pr.get("changed_files", 0)
        stats = "<div style='margin-top: 4px; font-size: 0.9em; color: #57606a;'>"
        if changed_files:
            stats += (
                f"📄 {changed_files} file{'s' if changed_files != 1 else ''} changed"
            )
        if additions or deletions:
            stats += f" <span style='color: #1a7f37;'>+{additions}</span> <span style='color: #cf222e;'>-{deletions}</span>"
        stats += "</div>"
        status_html = (
            f"<div style='margin-bottom: 8px;'>{status_badges}</div>"
            if status_badges
            else ""
        )
        body = format_body(pr.get("body"))
        description = (
            add_avatar(f"PR #{number} {action} by {author}.")
            + status_html
            + stats
            + body
        )
    elif event_type == "PushEvent":
        ref = payload.get("ref", "")
        branch = ref.split("/")[-1] if ref else "unknown"
        size = payload.get("size", 0)
        link = payload.get("compare") or f"https://github.com/{repo}/commits/{branch}"
        commits = payload.get("commits", [])[:5]
        plural = "s" if size != 1 else ""
        badge_emoji, _ = get_event_badge(event_type)
        title = f"{badge_emoji} [{repo}] Push to {branch} by {actor} ({size} commit{plural})"
        lines = [add_avatar(f"{size} commit{plural} to {branch} by {actor}.")]
        lines.append(
            "<div style='margin-top: 8px; font-family: monospace; font-size: 0.9em;'>"
        )
        for commit in commits:
            sha = commit.get("sha", "")[:7]
            message_lines = commit.get("message", "").split("\n")
            first_line = message_lines[0].strip()
            author_name = commit.get("author", {}).get("name", "")
            escaped_msg = (
                first_line.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            lines.append(
                f"<div style='margin: 4px 0;'><strong>{sha}</strong> {escaped_msg}"
            )
            if author_name:
                lines.append(f" <span style='color: #57606a;'>— {author_name}</span>")
            # Add full message if multi-line
            if len(message_lines) > 1:
                body_text = "\n".join(message_lines[1:]).strip()
                if body_text:
                    escaped_body = (
                        body_text.replace("&", "&amp;")
                        .replace("<", "&lt;")
                        .replace(">", "&gt;")
                    )
                    lines.append(
                        f"<div style='margin-left: 16px; color: #57606a; font-size: 0.95em;'>{escaped_body.replace(chr(10), '<br/>')}</div>"
                    )
            lines.append("</div>")
        lines.append("</div>")
        description = "\n".join(lines)
    elif event_type == "ReleaseEvent":
        release = payload.get("release", {})
        action = payload.get("action", "published")
        name = release.get("name") or release.get("tag_name") or "(no tag)"
        link = (
            release.get("html_url")
            or to_html_url(release.get("url"))
            or f"https://github.com/{repo}/releases"
        )
        author = release.get("author", {}).get("login", "unknown")
        badge_emoji, _ = get_event_badge(event_type)
        title = f"{badge_emoji} [{repo}] Release {action}: {name}"
        body = format_body(release.get("body"))
        description = add_avatar(f"Release {name} {action} by {author}.") + body
    elif event_type == "IssueCommentEvent":
        issue = payload.get("issue", {})
        comment = payload.get("comment", {})
        action = payload.get("action", "created")
        issue_title = issue.get("title") or "(no title)"
        number = issue.get("number", "unknown")
        link = (
            comment.get("html_url")
            or to_html_url(comment.get("url"))
            or issue.get("html_url")
            or to_html_url(issue.get("url"))
            or f"https://github.com/{repo}/issues"
        )
        author = comment.get("user", {}).get("login", "unknown")
        formatted_author = format_user_name(author)
        badge_emoji, _ = get_event_badge(event_type)
        title = f"{badge_emoji} [{repo}] Issue comment {action} by {formatted_author}: {issue_title}"
        body = format_body(comment.get("body"))
        description = (
            add_avatar(f"Issue #{number} comment {action} by {author}.") + body
        )
    elif event_type == "PullRequestReviewEvent":
        pr = payload.get("pull_request", {})
        review = payload.get("review", {})
        action = payload.get("action", "submitted")
        state = review.get("state") or action
        number = pr.get("number", "unknown")
        pr_title = pr_title_or_number(pr, str(number))
        review_snippet = snippet_from_text(review.get("body"))
        link = (
            review.get("html_url")
            or to_html_url(review.get("url"))
            or pr.get("html_url")
            or to_html_url(pr.get("url"))
            or f"https://github.com/{repo}/pulls"
        )
        author = review.get("user", {}).get("login", "unknown")
        formatted_author = format_user_name(author)
        badge_emoji, _ = get_event_badge(event_type)
        title = f"{badge_emoji} [{repo}] PR #{number} review {state} by {formatted_author}: {pr_title}"
        if review_snippet:
            title = f"{title} - {review_snippet}"
        body = format_body(review.get("body"))
        description = add_avatar(f"Review {state} by {author}.\n") + body
    elif event_type == "PullRequestReviewCommentEvent":
        pr = payload.get("pull_request", {})
        comment = payload.get("comment", {})
        number = pr.get("number", "unknown")
        pr_title = pr_title_or_number(pr, str(number))
        comment_snippet = snippet_from_text(comment.get("body"))
        path = comment.get("path")
        line = comment.get("line") or comment.get("position")
        location = ""
        if path and line:
            location = f" ({path}:{line})"
        elif path:
            location = f" ({path})"
        link = (
            comment.get("html_url")
            or to_html_url(comment.get("url"))
            or pr.get("html_url")
            or to_html_url(pr.get("url"))
            or f"https://github.com/{repo}/pulls"
        )
        author = comment.get("user", {}).get("login", "unknown")
        formatted_author = format_user_name(author)
        badge_emoji, _ = get_event_badge(event_type)
        title = f"{badge_emoji} [{repo}] PR review comment by {formatted_author}: {pr_title}"
        if comment_snippet:
            title = f"{title} - {comment_snippet}"
        body = format_body(comment.get("body"))
        description = add_avatar(f"Review comment by {author}{location}.") + body
    elif event_type == "CommitCommentEvent":
        comment = payload.get("comment", {})
        sha = (comment.get("commit_id") or "")[:7]
        link = (
            comment.get("html_url")
            or to_html_url(comment.get("url"))
            or f"https://github.com/{repo}/commits"
        )
        author = comment.get("user", {}).get("login", "unknown")
        formatted_author = format_user_name(author)
        badge_emoji, _ = get_event_badge(event_type)
        title = (
            f"{badge_emoji} [{repo}] Commit comment by {formatted_author} {sha}".strip()
        )
        description = add_avatar(f"Commit comment by {author} on {sha}.")
    elif event_type == "CreateEvent":
        ref_type = payload.get("ref_type") or "ref"
        ref = payload.get("ref") or "unknown"
        link = ref_link(repo, ref_type, ref)
        badge_emoji, _ = get_event_badge(event_type)
        if ref_type == "repository":
            title = f"{badge_emoji} [{repo}] Repository created"
            description = add_avatar(f"Repository created by {actor}.")
        else:
            title = f"{badge_emoji} [{repo}] Created {ref_type}: {ref}"
            description = add_avatar(f"{ref_type} {ref} created by {actor}.")
    elif event_type == "DeleteEvent":
        ref_type = payload.get("ref_type") or "ref"
        ref = payload.get("ref") or "unknown"
        link = ref_link(repo, ref_type, ref)
        badge_emoji, _ = get_event_badge(event_type)
        title = f"{badge_emoji} [{repo}] Deleted {ref_type}: {ref}"
        description = add_avatar(f"{ref_type} {ref} deleted by {actor}.")
    elif event_type == "ForkEvent":
        forkee = payload.get("forkee", {})
        full_name = forkee.get("full_name") or forkee.get("name") or "fork"
        link = (
            forkee.get("html_url")
            or to_html_url(forkee.get("url"))
            or f"https://github.com/{repo}"
        )
        badge_emoji, _ = get_event_badge(event_type)
        title = f"{badge_emoji} [{repo}] Forked by {actor} to {full_name}"
        description = add_avatar(f"{actor} forked to {full_name}.")
    elif event_type == "DeploymentEvent":
        deployment = payload.get("deployment", {})
        environment = deployment.get("environment", "unknown")
        ref = deployment.get("ref") or (deployment.get("sha") or "")[:7]
        creator = deployment.get("creator", {}).get("login", "unknown")
        link = deployments_link(repo)
        badge_emoji, _ = get_event_badge(event_type)
        title = f"{badge_emoji} [{repo}] Deployment created: {environment}"
        description = add_avatar(f"Deployment to {environment} for {ref} by {creator}.")
    elif event_type == "DeploymentStatusEvent":
        status = payload.get("deployment_status", {})
        state = status.get("state", "updated")
        environment = (
            status.get("environment")
            or payload.get("deployment", {}).get("environment")
            or "unknown"
        )
        creator = status.get("creator", {}).get("login", "unknown")
        link = status.get("target_url") or deployments_link(repo)
        badge_emoji, _ = get_event_badge(event_type)
        title = f"{badge_emoji} [{repo}] Deployment {state}: {environment}"
        description = add_avatar(f"Deployment {state} for {environment} by {creator}.")
    elif event_type == "GollumEvent":
        pages = payload.get("pages") or []
        page = pages[0] if pages else {}
        action = page.get("action", "updated")
        page_title = page.get("title") or "(no title)"
        link = page.get("html_url") or f"https://github.com/{repo}/wiki"
        badge_emoji, _ = get_event_badge(event_type)
        title = f"{badge_emoji} [{repo}] Wiki {action}: {page_title}"
        description = add_avatar(f"Wiki page {action} by {actor}.")
    else:
        return None

    return PyRSS2Gen.RSSItem(
        title=title,
        link=link,
        description=description,
        guid=PyRSS2Gen.Guid(str(event_id)),
        pubDate=created_at,
    )


def organize_items_by_type(
    items: list[tuple[datetime, PyRSS2Gen.RSSItem]], selected_types: list[str]
) -> dict[str, list[tuple[datetime, PyRSS2Gen.RSSItem]]]:
    """Organize RSS items by event type extracted from title."""
    organized = {type_key: [] for type_key in selected_types}

    for created_at, item in items:
        # Extract event type from title by looking for badges
        # Format: "emoji [repo] Event Type: ..."
        found = False
        for event_type, (badge_emoji, _) in EVENT_BADGES.items():
            type_key = EVENT_TYPE_TO_KEY.get(event_type)
            if type_key and badge_emoji in item.title:
                organized[type_key].append((created_at, item))
                found = True
                break

        # Fallback: group misc events
        if not found:
            if "comment" in item.title.lower():
                organized.setdefault("issue-comments", []).append((created_at, item))
            elif "review" in item.title.lower():
                organized.setdefault("pr-reviews", []).append((created_at, item))

    return organized


def emoji_to_unicode_url(emoji: str) -> str:
    """Convert emoji to a data URL for RSS icon field."""
    # For now, just return GitHub's favicon or use emoji-to-image service
    # Alternative: use GitHub's raw emoji CDN or a simple URL
    return f"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'%3E%3Ctext y='75' font-size='75'{emoji}%3C/text%3E%3C/svg%3E"


def generate_rss_feed(
    title: str,
    items: list[PyRSS2Gen.RSSItem],
    output_file: str | None = None,
    image: str | None = None,
) -> str:
    """Generate RSS feed and return as string or write to file."""
    rss = PyRSS2Gen.RSS2(
        title=title,
        link="https://github.com/",
        description="Recent GitHub activity for configured repositories.",
        lastBuildDate=datetime.now(timezone.utc),
        items=items,
    )

    # Add image to RSS if provided
    if image:
        # Create an image element for the RSS feed
        # PyRSS2Gen.Image takes (url, title, link)
        rss_image = PyRSS2Gen.Image(
            url=emoji_to_unicode_url(image), title=title, link="https://github.com/"
        )
        rss.image = rss_image

    if output_file:
        with open(output_file, "w", encoding="utf-8") as f:
            rss.write_xml(f, encoding="utf-8")
        return output_file
    else:
        import io

        output = io.StringIO()
        rss.write_xml(output, encoding="utf-8")
        return output.getvalue()


def get_feed_filename_for_type(type_key: str) -> str:
    """Get the feed filename for a given event type."""
    # Special grouping for comments
    if "comment" in type_key:
        return "comments.xml"
    # Deployment types
    if "deployment" in type_key:
        return "deployments.xml"
    # Standard mapping
    type_filename_map = {
        "pushes": "pushes.xml",
        "prs": "prs.xml",
        "issues": "issues.xml",
        "releases": "releases.xml",
        "pr-reviews": "reviews.xml",
        "stars": "stars.xml",
    }
    return type_filename_map.get(type_key, "other.xml")


def generate_opml(
    feed_entries: list[tuple[str, str]],
    output_path: Path,
    base_url: str | None = None,
) -> None:
    """Generate OPML 2.0 file listing RSS feeds.

    feed_entries: list of (title, filename) for each feed.
    output_path: path to write the OPML file.
    base_url: optional base URL for absolute xmlUrl; if None, use relative filename.
    """
    opml = ET.Element("opml", version="2.0")
    head = ET.SubElement(opml, "head")
    ET.SubElement(head, "title").text = "GitHub Activity Feeds"
    body = ET.SubElement(opml, "body")
    for title, filename in feed_entries:
        xml_url = (
            f"{base_url.rstrip('/')}/{filename}" if base_url else filename
        )
        outline = ET.SubElement(
            body,
            "outline",
            type="rss",
            text=title,
            xmlUrl=xml_url,
        )
    tree = ET.ElementTree(opml)
    ET.indent(tree, space="  ")
    with open(output_path, "wb") as f:
        tree.write(
            f,
            encoding="utf-8",
            xml_declaration=True,
            default_namespace="",
            method="xml",
        )


def get_default_icon_for_types(types: list[str]) -> str:
    """Get a sensible default icon based on event types."""
    # Map of type priorities to icons
    if "prs" in types or "prs-opened" in types or "prs-closed" in types or "pr-reviews" in types:
        return "🔵"  # Blue for pull requests
    if "pushes" in types:
        return "🟢"  # Green for pushes
    if "issues" in types or "issue-comments" in types:
        return "🟠"  # Orange for issues
    if "releases" in types:
        return "🏷️"  # Tag for releases
    if "deployments" in types or "deployment-status" in types:
        return "🚀"  # Rocket for deployments
    if "stars" in types:
        return "⭐"  # Star for stars
    if "pr-review-comments" in types or "commit-comments" in types:
        return "💬"  # Speech bubble for comments
    # Generic fallback
    return "📦"


def parse_custom_feeds(custom_feeds_config: dict | None) -> dict[str, dict] | None:
    """Parse and validate custom feeds configuration.

    Returns dict mapping feed_name -> {types: list, title: str}
    or None if config is invalid/empty.
    """
    if not custom_feeds_config or not isinstance(custom_feeds_config, dict):
        return None

    result = {}
    for feed_name, feed_config in custom_feeds_config.items():
        if not isinstance(feed_config, dict):
            print(
                f"warning: custom feed '{feed_name}' config must be a dict, skipping",
                file=sys.stderr,
            )
            continue

        types_config = feed_config.get("types", [])
        if not isinstance(types_config, list):
            print(
                f"warning: custom feed '{feed_name}' types must be a list, skipping",
                file=sys.stderr,
            )
            continue

        # Validate types
        valid_types = []
        for type_key in types_config:
            if type_key == "all":
                # Special keyword to include all types
                valid_types = list(EVENT_TYPES.keys())
                break
            elif type_key in EVENT_TYPES or type_key in EVENT_SUB_TYPES:
                valid_types.append(type_key)
            else:
                print(
                    f"warning: custom feed '{feed_name}' references invalid type '{type_key}', skipping it",
                    file=sys.stderr,
                )

        if not valid_types:
            print(
                f"warning: custom feed '{feed_name}' has no valid types, skipping feed",
                file=sys.stderr,
            )
            continue

        title = feed_config.get("title", f"GitHub {feed_name.title()} Activity")
        image = feed_config.get("image")

        # Use provided image or generate default
        if image:
            # Validate image is a single character/emoji
            if len(image) > 2:  # Allow emoji which can be multi-byte
                print(
                    f"warning: custom feed '{feed_name}' image is too long, using default",
                    file=sys.stderr,
                )
                image = get_default_icon_for_types(valid_types)
        else:
            image = get_default_icon_for_types(valid_types)

        result[feed_name] = {"types": valid_types, "title": title, "image": image}

    return result if result else None


def get_custom_feed_mappings(custom_feeds: dict[str, dict]) -> dict[str, list[str]]:
    """Create reverse mapping: type_key -> list of custom feed names.

    Used to know which output files should contain each event type.
    """
    mappings = {}
    for feed_name, feed_config in custom_feeds.items():
        for type_key in feed_config["types"]:
            if type_key not in mappings:
                mappings[type_key] = []
            mappings[type_key].append(feed_name)
    return mappings


def _extract_title_action(title: str, parent_type: str) -> str | None:
    """Extract the action word from an RSS item title for sub-type matching."""
    if parent_type == "prs":
        # Title format: "🔵 [repo] PR {action}: {title}"
        marker = "] PR "
        idx = title.find(marker)
        if idx >= 0:
            after = title[idx + len(marker) :]
            return after.split(":")[0].strip().lower()
    return None


def organize_items_by_custom_feeds(
    items: list[tuple[datetime, PyRSS2Gen.RSSItem]],
    custom_feeds: dict[str, dict],
) -> dict[str, list[tuple[datetime, PyRSS2Gen.RSSItem]]]:
    """Organize RSS items by custom feed mappings."""
    organized = {feed_name: [] for feed_name in custom_feeds}
    mappings = get_custom_feed_mappings(custom_feeds)

    for created_at, item in items:
        # Extract event type from title by looking for badges
        found_type = None
        for event_type, (badge_emoji, _) in EVENT_BADGES.items():
            type_key = EVENT_TYPE_TO_KEY.get(event_type)
            if type_key and badge_emoji in item.title:
                found_type = type_key
                break

        if not found_type:
            continue

        # Direct match with parent type
        if found_type in mappings:
            for feed_name in mappings[found_type]:
                organized[feed_name].append((created_at, item))

        # Check sub-type matches
        for sub_type, (parent, actions) in EVENT_SUB_TYPES.items():
            if parent == found_type and sub_type in mappings:
                action = _extract_title_action(item.title, parent)
                if action and action in actions:
                    for feed_name in mappings[sub_type]:
                        organized[feed_name].append((created_at, item))

    return organized

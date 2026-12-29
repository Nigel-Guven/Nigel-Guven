#!/usr/bin/env python3
"""Fetch GitHub telemetry, persist a metrics.json snapshot, and render SVG cards."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field
from datetime import datetime
import html
import json
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

import aiohttp


HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")


def resolve_workflow_dir() -> Path:
    """Resolve src/workflow regardless of current working directory or runner path."""
    env_workspace = os.getenv("GITHUB_WORKSPACE")
    if env_workspace:
        candidate = Path(env_workspace) / "src" / "workflow"
        if candidate.exists():
            return candidate

    script_path = Path(__file__).resolve()
    # Expected layout: <repo>/src/workflow/python/generate_images.py
    if len(script_path.parents) >= 3 and script_path.parents[1].name == "workflow":
        return script_path.parents[1]

    return Path.cwd() / "src" / "workflow"


def parse_csv_set(raw: Optional[str]) -> Set[str]:
    if not raw:
        return set()
    return {item.strip() for item in raw.split(",") if item.strip()}


def parse_bool(raw: Optional[str], default: bool = False) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def safe_color(value: Optional[str], fallback: str = "#6e7681") -> str:
    if value and HEX_COLOR_RE.match(value.strip()):
        return value.strip()
    return fallback


@dataclass
class LanguageStat:
    size: int = 0
    occurrences: int = 0
    color: str = "#6e7681"
    prop: float = 0.0


@dataclass
class RepoSummary:
    name_with_owner: str
    is_shared: bool
    pushed_at: str
    stars: int
    forks: int


@dataclass
class ProfileMetrics:
    username: str
    name: str
    generated_at_utc: str
    timezone: str
    stars: int = 0
    forks: int = 0
    contributions: int = 0
    repos_count: int = 0
    solo_repos_count: int = 0
    shared_repos_count: int = 0
    additions: int = 0
    deletions: int = 0
    views_14d: int = 0
    commit_hours: List[int] = field(default_factory=lambda: [0] * 24)
    commit_weekdays: List[int] = field(default_factory=lambda: [0] * 7)
    languages: Dict[str, LanguageStat] = field(default_factory=dict)
    repos: List[RepoSummary] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


class GitHubClient:
    """Async GraphQL + REST client with bounded concurrency and error handling."""

    def __init__(
        self,
        access_token: str,
        session: aiohttp.ClientSession,
        max_connections: int = 8,
    ) -> None:
        self.access_token = access_token
        self.session = session
        self.semaphore = asyncio.Semaphore(max_connections)

    async def graphql(self, query: str) -> Tuple[Dict[str, Any], Optional[str]]:
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/vnd.github+json",
        }
        try:
            async with self.semaphore:
                async with self.session.post(
                    "https://api.github.com/graphql",
                    headers=headers,
                    json={"query": query},
                ) as resp:
                    if resp.status >= 400:
                        return {}, f"GraphQL HTTP {resp.status}"
                    payload = await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            return {}, f"GraphQL error: {exc}"

        if not isinstance(payload, dict):
            return {}, "GraphQL returned non-object payload"
        if payload.get("errors"):
            msgs = "; ".join(
                str(err.get("message", err)) for err in payload["errors"][:3]
            )
            return payload.get("data") or {}, f"GraphQL partial error: {msgs}"
        return payload.get("data") or {}, None

    async def rest(
        self,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        max_202_retries: int = 12,
    ) -> Tuple[Any, Optional[str]]:
        rel_path = path.lstrip("/")
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/vnd.github+json",
        }

        for attempt in range(max_202_retries):
            try:
                async with self.semaphore:
                    async with self.session.get(
                        f"https://api.github.com/{rel_path}",
                        headers=headers,
                        params=params,
                    ) as resp:
                        if resp.status == 202:
                            await asyncio.sleep(min(2.0 * (attempt + 1), 10.0))
                            continue
                        if resp.status in (403, 404):
                            return None, f"REST {rel_path} returned {resp.status}"
                        if resp.status >= 400:
                            return None, f"REST {rel_path} HTTP {resp.status}"
                        return await resp.json(content_type=None), None
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                return None, f"REST {rel_path} error: {exc}"

        return None, f"REST {rel_path} timed out after {max_202_retries} retries (202)"


def repos_overview_query(
    owned_cursor: Optional[str], contrib_cursor: Optional[str]
) -> str:
    owned_after = "null" if owned_cursor is None else json.dumps(owned_cursor)
    contrib_after = "null" if contrib_cursor is None else json.dumps(contrib_cursor)
    return f"""
query {{
  viewer {{
    login
    name
    repositories(
      first: 100,
      orderBy: {{ field: UPDATED_AT, direction: DESC }},
      isFork: false,
      after: {owned_after}
    ) {{
      pageInfo {{ hasNextPage endCursor }}
      nodes {{
        nameWithOwner
        pushedAt
        stargazers {{ totalCount }}
        forkCount
        languages(first: 15, orderBy: {{ field: SIZE, direction: DESC }}) {{
          edges {{
            size
            node {{ name color }}
          }}
        }}
      }}
    }}
    repositoriesContributedTo(
      first: 100,
      includeUserRepositories: false,
      orderBy: {{ field: UPDATED_AT, direction: DESC }},
      contributionTypes: [COMMIT, REPOSITORY],
      after: {contrib_after}
    ) {{
      pageInfo {{ hasNextPage endCursor }}
      nodes {{
        nameWithOwner
        pushedAt
        stargazers {{ totalCount }}
        forkCount
        languages(first: 15, orderBy: {{ field: SIZE, direction: DESC }}) {{
          edges {{
            size
            node {{ name color }}
          }}
        }}
      }}
    }}
  }}
}}
"""


def contribs_all_years_query(years: List[int]) -> str:
    blocks = "\n".join(
        f"""
    y{year}: contributionsCollection(
      from: "{year}-01-01T00:00:00Z",
      to: "{year + 1}-01-01T00:00:00Z"
    ) {{
      contributionCalendar {{ totalContributions }}
    }}
"""
        for year in years
    )
    return f"query {{ viewer {{ {blocks} }} }}"


async def collect_metrics(
    client: GitHubClient,
    username: str,
    exclude_repos: Set[str],
    exclude_langs: Set[str],
    shared_repos: Set[str],
    ignore_forked_repos: bool,
    tz_name: str,
) -> ProfileMetrics:
    metrics = ProfileMetrics(
        username=username,
        name=username,
        generated_at_utc=datetime.now(ZoneInfo("UTC")).isoformat(timespec="seconds"),
        timezone=tz_name,
    )
    tz = ZoneInfo(tz_name)

    seen_repos: Set[str] = set()
    next_owned: Optional[str] = None
    next_contrib: Optional[str] = None

    while True:
        data, err = await client.graphql(
            repos_overview_query(next_owned, next_contrib)
        )
        if err:
            metrics.warnings.append(err)
        viewer = data.get("viewer") or {}
        if viewer.get("name"):
            metrics.name = viewer["name"]
        elif viewer.get("login"):
            metrics.name = viewer["login"]

        owned_conn = viewer.get("repositories") or {}
        contrib_conn = viewer.get("repositoriesContributedTo") or {}

        candidates = list(owned_conn.get("nodes") or [])
        if not ignore_forked_repos:
            candidates.extend(contrib_conn.get("nodes") or [])

        for repo in candidates:
            if not isinstance(repo, dict):
                continue
            full_name = repo.get("nameWithOwner")
            if not full_name or full_name in seen_repos or full_name in exclude_repos:
                continue
            seen_repos.add(full_name)

            is_shared = full_name in shared_repos
            stars = int((repo.get("stargazers") or {}).get("totalCount") or 0)
            forks = int(repo.get("forkCount") or 0)
            pushed_at = str(repo.get("pushedAt") or "")

            metrics.stars += stars
            metrics.forks += forks
            if is_shared:
                metrics.shared_repos_count += 1
            else:
                metrics.solo_repos_count += 1

            metrics.repos.append(
                RepoSummary(
                    name_with_owner=full_name,
                    is_shared=is_shared,
                    pushed_at=pushed_at,
                    stars=stars,
                    forks=forks,
                )
            )

            edges = (repo.get("languages") or {}).get("edges") or []
            for edge in edges:
                if not isinstance(edge, dict):
                    continue
                node = edge.get("node") or {}
                lang_name = node.get("name") or "Other"
                if lang_name in exclude_langs:
                    continue
                size = int(edge.get("size") or 0)
                color = safe_color(node.get("color"))
                entry = metrics.languages.setdefault(
                    lang_name, LanguageStat(color=color)
                )
                entry.size += size
                entry.occurrences += 1

        owned_page = owned_conn.get("pageInfo") or {}
        contrib_page = contrib_conn.get("pageInfo") or {}
        has_more = bool(owned_page.get("hasNextPage")) or (
            not ignore_forked_repos and bool(contrib_page.get("hasNextPage"))
        )
        if not has_more:
            break
        next_owned = owned_page.get("endCursor")
        next_contrib = contrib_page.get("endCursor")

    metrics.repos_count = len(seen_repos)

    total_lang_size = sum(stat.size for stat in metrics.languages.values())
    if total_lang_size > 0:
        for stat in metrics.languages.values():
            stat.prop = 100.0 * stat.size / total_lang_size

    # Contribution years & totals
    years_data, err = await client.graphql(
        "query { viewer { contributionsCollection { contributionYears } } }"
    )
    if err:
        metrics.warnings.append(err)
    years = (
        ((years_data.get("viewer") or {}).get("contributionsCollection") or {})
        .get("contributionYears")
        or []
    )
    if years:
        contrib_data, err = await client.graphql(
            contribs_all_years_query([int(y) for y in years])
        )
        if err:
            metrics.warnings.append(err)
        viewer_contribs = contrib_data.get("viewer") or {}
        for block in viewer_contribs.values():
            if isinstance(block, dict):
                cal = (block.get("contributionCalendar") or {})
                metrics.contributions += int(cal.get("totalContributions") or 0)

    # Per-repo contributor stats, traffic views, and recent commit clock (bounded)
    sorted_repos = sorted(metrics.repos, key=lambda r: r.pushed_at, reverse=True)

    async def inspect_repo(repo: RepoSummary) -> None:
        contrib_stats, c_err = await client.rest(
            f"/repos/{repo.name_with_owner}/stats/contributors"
        )
        if c_err:
            metrics.warnings.append(c_err)
        elif isinstance(contrib_stats, list):
            for item in contrib_stats:
                if not isinstance(item, dict):
                    continue
                author_login = ((item.get("author") or {}).get("login") or "").lower()
                if author_login != username.lower():
                    continue
                for week in item.get("weeks") or []:
                    if isinstance(week, dict):
                        metrics.additions += int(week.get("a") or 0)
                        metrics.deletions += int(week.get("d") or 0)

        views_payload, v_err = await client.rest(
            f"/repos/{repo.name_with_owner}/traffic/views"
        )
        if v_err:
            # 403 is common on shared repos without push/admin traffic access.
            if "403" not in v_err:
                metrics.warnings.append(v_err)
        elif isinstance(views_payload, dict):
            for view in views_payload.get("views") or []:
                if isinstance(view, dict):
                    metrics.views_14d += int(view.get("count") or 0)

    async def inspect_commit_clock(repo: RepoSummary) -> None:
        commits, err_msg = await client.rest(
            f"/repos/{repo.name_with_owner}/commits",
            params={"author": username, "per_page": 50},
        )
        if err_msg or not isinstance(commits, list):
            return
        for c in commits:
            if not isinstance(c, dict):
                continue
            ts = (((c.get("commit") or {}).get("author") or {}).get("date"))
            if not ts:
                continue
            try:
                dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(tz)
                metrics.commit_hours[dt.hour] += 1
                metrics.commit_weekdays[dt.weekday()] += 1
            except ValueError:
                continue

    await asyncio.gather(
        *(inspect_repo(r) for r in metrics.repos),
        *(inspect_commit_clock(r) for r in sorted_repos[:12]),
    )

    return metrics


def render_overview(workflow_dir: Path, metrics: ProfileMetrics) -> None:
    template_path = workflow_dir / "overview.svg"
    if not template_path.exists():
        return
    template = template_path.read_text(encoding="utf-8")
    lines_changed = metrics.additions + metrics.deletions

    replacements = {
        "{{ name }}": html.escape(metrics.name),
        "{{ stars }}": f"{metrics.stars:,}",
        "{{ forks }}": f"{metrics.forks:,}",
        "{{ contributions }}": f"{metrics.contributions:,}",
        "{{ lines_changed }}": f"{lines_changed:,}",
        "{{ views }}": f"{metrics.views_14d:,}",
        "{{ repos }}": f"{metrics.repos_count:,}",
        "{{ solo_repos }}": f"{metrics.solo_repos_count:,}",
        "{{ shared_repos }}": f"{metrics.shared_repos_count:,}",
    }
    rendered = template
    for token, value in replacements.items():
        rendered = rendered.replace(token, value)

    out_path = workflow_dir / "generated" / "overview.svg"
    out_path.write_text(rendered, encoding="utf-8")


def render_languages(workflow_dir: Path, metrics: ProfileMetrics) -> None:
    template_path = workflow_dir / "languages.svg"
    if not template_path.exists():
        return
    template = template_path.read_text(encoding="utf-8")

    sorted_langs = sorted(
        metrics.languages.items(),
        key=lambda item: item[1].size,
        reverse=True,
    )
    progress_parts: List[str] = []
    list_parts: List[str] = []
    delay_ms = 150

    for idx, (lang, stat) in enumerate(sorted_langs):
        color = safe_color(stat.color)
        escaped_lang = html.escape(lang)
        progress_parts.append(
            f'<span style="background-color: {color};'
            f'width: {stat.prop:0.3f}%;" class="progress-item"></span>'
        )
        list_parts.append(
            f'\n<li style="animation-delay: {idx * delay_ms}ms;">'
            f'<svg xmlns="http://www.w3.org/2000/svg" class="octicon" '
            f'style="fill:{color};" viewBox="0 0 16 16" width="16" height="16">'
            f'<path fill-rule="evenodd" d="M8 4a4 4 0 100 8 4 4 0 000-8z"></path>'
            f'</svg>'
            f'<span class="lang">{escaped_lang}</span>'
            f'<span class="percent">{stat.prop:0.2f}%</span>'
            f'</li>'
        )

    rendered = template.replace("{{ progress }}", "".join(progress_parts))
    rendered = rendered.replace("{{ lang_list }}", "".join(list_parts))

    out_path = workflow_dir / "generated" / "languages.svg"
    out_path.write_text(rendered, encoding="utf-8")


def write_metrics_snapshot(workflow_dir: Path, metrics: ProfileMetrics) -> None:
    out_dir = workflow_dir / "generated"
    out_dir.mkdir(parents=True, exist_ok=True)
    snapshot_path = out_dir / "metrics.json"
    payload = asdict(metrics)
    snapshot_path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


async def main() -> None:
    access_token = os.getenv("ACCESS_TOKEN") or os.getenv("GITHUB_TOKEN")
    if not access_token:
        raise RuntimeError("ACCESS_TOKEN (or GITHUB_TOKEN) is required.")

    username = os.getenv("GITHUB_ACTOR") or os.getenv("GITHUB_REPOSITORY_OWNER")
    if not username:
        raise RuntimeError("GITHUB_ACTOR is required.")

    exclude_repos = parse_csv_set(os.getenv("EXCLUDED"))
    exclude_langs = parse_csv_set(os.getenv("EXCLUDED_LANGS"))
    shared_repos = parse_csv_set(os.getenv("SHARED_REPOS"))
    ignore_forked_repos = parse_bool(os.getenv("EXCLUDE_FORKED_REPOS"), default=False)
    tz_name = os.getenv("COMMIT_TZ", "Europe/Dublin")

    workflow_dir = resolve_workflow_dir()
    timeout = aiohttp.ClientTimeout(total=30)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        client = GitHubClient(access_token=access_token, session=session)
        metrics = await collect_metrics(
            client=client,
            username=username,
            exclude_repos=exclude_repos,
            exclude_langs=exclude_langs,
            shared_repos=shared_repos,
            ignore_forked_repos=ignore_forked_repos,
            tz_name=tz_name,
        )

    write_metrics_snapshot(workflow_dir, metrics)

    for name, fn in (
        ("overview.svg", render_overview),
        ("languages.svg", render_languages),
    ):
        try:
            fn(workflow_dir, metrics)
        except Exception as exc:
            print(f"Warning: failed to render {name}: {exc}")

    if metrics.warnings:
        print("Warnings during collection:")
        for w in metrics.warnings:
            print(f"  - {w}")


if __name__ == "__main__":
    asyncio.run(main())
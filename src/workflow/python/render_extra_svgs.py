#!/usr/bin/env python3
"""Render commit_clock.svg and repo_split.svg from generated/metrics.json."""

from __future__ import annotations

import html
import json
import os
from pathlib import Path
from typing import Any, Dict, List


WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def resolve_generated_dir() -> Path:
    env_workspace = os.getenv("GITHUB_WORKSPACE")
    if env_workspace:
        candidate = Path(env_workspace) / "src" / "workflow" / "generated"
        if candidate.exists():
            return candidate

    script_path = Path(__file__).resolve()
    if len(script_path.parents) >= 3 and script_path.parents[1].name == "workflow":
        return script_path.parents[1] / "generated"

    return Path.cwd() / "src" / "workflow" / "generated"


def load_metrics(generated_dir: Path) -> Dict[str, Any]:
    snapshot = generated_dir / "metrics.json"
    if not snapshot.exists():
        raise FileNotFoundError(f"Missing snapshot: {snapshot}")
    return json.loads(snapshot.read_text(encoding="utf-8"))


def _base_css() -> str:
    return """
    svg {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
    }
    .card {
      fill: #ffffff;
      stroke: #d0d7de;
      stroke-width: 1;
    }
    .title {
      fill: #1f2328;
      font-size: 14px;
      font-weight: 600;
    }
    .muted {
      fill: #656d76;
      font-size: 11px;
    }
    .value {
      fill: #1f2328;
      font-size: 12px;
      font-weight: 600;
    }
    .track {
      fill: #eaeef2;
    }
    .bar-solo {
      fill: #0969da;
    }
    .bar-shared {
      fill: #8250df;
    }
    @media (prefers-color-scheme: dark) {
      .card {
        fill: #0d1117;
        stroke: #30363d;
      }
      .title, .value {
        fill: #e6edf3;
      }
      .muted {
        fill: #8b949e;
      }
      .track {
        fill: #21262d;
      }
      .bar-solo {
        fill: #58a6ff;
      }
      .bar-shared {
        fill: #a371f7;
      }
    }
    @keyframes growY {
      from { transform: scaleY(0); }
      to { transform: scaleY(1); }
    }
    @keyframes growX {
      from { transform: scaleX(0); }
      to { transform: scaleX(1); }
    }
    .anim-bar-y {
      transform-box: fill-box;
      transform-origin: bottom;
      animation: growY 0.6s ease-out forwards;
    }
    .anim-bar-x {
      transform-box: fill-box;
      transform-origin: left;
      animation: growX 0.7s ease-out forwards;
    }
    """


def _heat_color(ratio: float) -> str:
    if ratio <= 0:
        return "var(--heat-0, #ebedf0)"
    if ratio < 0.25:
        return "var(--heat-1, #9be9a8)"
    if ratio < 0.55:
        return "var(--heat-2, #40c463)"
    if ratio < 0.85:
        return "var(--heat-3, #30a14e)"
    return "var(--heat-4, #216e39)"


def render_commit_clock(metrics: Dict[str, Any], out_path: Path) -> None:
    hours: List[int] = list(metrics.get("commit_hours") or [0] * 24)
    weekdays: List[int] = list(metrics.get("commit_weekdays") or [0] * 7)
    tz_name = html.escape(str(metrics.get("timezone") or "UTC"))

    hours = (hours + [0] * 24)[:24]
    weekdays = (weekdays + [0] * 7)[:7]

    max_h = max(hours) if max(hours) > 0 else 1
    max_w = max(weekdays) if max(weekdays) > 0 else 1
    total_recent = sum(hours)

    # 24-hour bars (top section)
    hour_bars: List[str] = []
    chart_x = 24
    chart_y = 54
    chart_h = 64
    bar_w = 13
    gap = 4

    for h, count in enumerate(hours):
        x = chart_x + h * (bar_w + gap)
        ratio = count / max_h if count else 0.0
        bh = max(3, int(round(ratio * chart_h))) if count else 3
        y = chart_y + chart_h - bh
        color = _heat_color(ratio)
        delay = f"{h * 18}ms"
        hour_bars.append(
            f'<rect class="anim-bar-y" x="{x}" y="{y}" width="{bar_w}" height="{bh}" '
            f'rx="2" fill="{color}" style="animation-delay:{delay}">'
            f'<title>{h:02d}:00 — {count} commits</title></rect>'
        )
        if h % 4 == 0 or h == 23:
            hour_bars.append(
                f'<text class="muted" x="{x + bar_w / 2:.1f}" y="{chart_y + chart_h + 15}" '
                f'text-anchor="middle">{h:02d}</text>'
            )

    # 7-day heatmap cells (bottom section)
    day_cells: List[str] = []
    dy = 156
    cell_w = 50
    cell_h = 18
    day_gap = 8

    for idx, count in enumerate(weekdays):
        x = chart_x + idx * (cell_w + day_gap)
        ratio = count / max_w if count else 0.0
        color = _heat_color(ratio)
        day_cells.append(
            f'<rect x="{x}" y="{dy}" width="{cell_w}" height="{cell_h}" rx="3" fill="{color}">'
            f'<title>{WEEKDAYS[idx]} — {count} commits</title></rect>'
            f'<text class="muted" x="{x + cell_w / 2:.1f}" y="{dy + cell_h + 14}" '
            f'text-anchor="middle">{WEEKDAYS[idx]}</text>'
        )

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="452" height="206" viewBox="0 0 452 206" role="img" aria-label="Commit clock heatmap">
  <style>
    :root {{
      --heat-0: #ebedf0;
      --heat-1: #9be9a8;
      --heat-2: #40c463;
      --heat-3: #30a14e;
      --heat-4: #216e39;
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        --heat-0: #161b22;
        --heat-1: #0e4429;
        --heat-2: #006d32;
        --heat-3: #26a641;
        --heat-4: #39d353;
      }}
    }}
    {_base_css()}
  </style>
  <rect class="card" x="0.5" y="0.5" width="451" height="205" rx="8"/>
  <text class="title" x="24" y="28">Commit Clock</text>
  <text class="muted" x="428" y="28" text-anchor="end">{total_recent} recent commits · {tz_name}</text>
  {"".join(hour_bars)}
  <text class="muted" x="24" y="148">By Day of Week</text>
  {"".join(day_cells)}
</svg>
"""
    out_path.write_text(svg, encoding="utf-8")


def render_repo_split(metrics: Dict[str, Any], out_path: Path) -> None:
    solo = int(metrics.get("solo_repos_count") or 0)
    shared = int(metrics.get("shared_repos_count") or 0)
    total = solo + shared
    solo_pct = (100.0 * solo / total) if total > 0 else 0.0
    shared_pct = (100.0 * shared / total) if total > 0 else 0.0

    bar_x = 24
    bar_y = 58
    bar_w = 404
    bar_h = 12
    solo_w = round((solo / total) * bar_w, 2) if total > 0 else 0.0
    shared_w = round(bar_w - solo_w, 2) if (total > 0 and shared > 0) else 0.0

    repos: List[Dict[str, Any]] = list(metrics.get("repos") or [])
    repos_sorted = sorted(
        repos, key=lambda r: str(r.get("pushed_at") or ""), reverse=True
    )[:4]

    repo_rows: List[str] = []
    start_y = 122
    row_gap = 20
    for idx, repo in enumerate(repos_sorted):
        y = start_y + idx * row_gap
        full_name = html.escape(str(repo.get("name_with_owner") or ""))
        short_name = full_name.split("/")[-1] if not repo.get("is_shared") else full_name
        pushed = str(repo.get("pushed_at") or "")[:10]
        dot_class = "bar-shared" if repo.get("is_shared") else "bar-solo"
        label = "Shared" if repo.get("is_shared") else "Solo"
        repo_rows.append(
            f'<circle class="{dot_class}" cx="29" cy="{y - 4}" r="3.5"/>'
            f'<text class="value" x="40" y="{y}">{short_name}</text>'
            f'<text class="muted" x="428" y="{y}" text-anchor="end">{label} · {pushed}</text>'
        )

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="452" height="206" viewBox="0 0 452 206" role="img" aria-label="Solo versus shared repositories">
  <style>
    {_base_css()}
  </style>
  <rect class="card" x="0.5" y="0.5" width="451" height="205" rx="8"/>
  <text class="title" x="24" y="28">Repository Split</text>
  <text class="muted" x="428" y="28" text-anchor="end">{total} tracked repos</text>

  <rect class="track" x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="6"/>
  <rect class="bar-solo anim-bar-x" x="{bar_x}" y="{bar_y}" width="{solo_w}" height="{bar_h}" rx="6"/>
  <rect class="bar-shared anim-bar-x" x="{bar_x + solo_w}" y="{bar_y}" width="{shared_w}" height="{bar_h}" rx="6"/>

  <circle class="bar-solo" cx="29" cy="88" r="4"/>
  <text class="muted" x="39" y="92">Solo: <tspan class="value">{solo}</tspan> ({solo_pct:.1f}%)</text>
  <circle class="bar-shared" cx="195" cy="88" r="4"/>
  <text class="muted" x="205" y="92">Shared: <tspan class="value">{shared}</tspan> ({shared_pct:.1f}%)</text>

  <line x1="24" y1="104" x2="428" y2="104" stroke="#d0d7de" stroke-opacity="0.35"/>
  {"".join(repo_rows)}
</svg>
"""
    out_path.write_text(svg, encoding="utf-8")


def main() -> None:
    generated_dir = resolve_generated_dir()
    metrics = load_metrics(generated_dir)
    render_commit_clock(metrics, generated_dir / "commit_clock.svg")
    render_repo_split(metrics, generated_dir / "repo_split.svg")
    print(f"Rendered commit_clock.svg and repo_split.svg into {generated_dir}")


if __name__ == "__main__":
    main()
"""Shared HTML rendering components, URL helpers, and thread-safe token store."""

from __future__ import annotations

import html
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlencode

from fastapi.responses import HTMLResponse

from app.web.assets import BRAND_MARK_SVG, PAGE_JS_TAG, STYLE_TAG

NAV_ITEMS = (
    ("/", "Attempts"),
    ("/challenges", "Challenges"),
    ("/lifecycle", "Scoring & history"),
    ("/achievements", "Achievements"),
    ("/announcements", "Announcements"),
    ("/users", "Users"),
    ("/settings", "Settings"),
)


class TokenStore:
    """Thread-safe, bounded, TTL-expiring one-use token/receipt store."""

    def __init__(self, *, max_items: int = 256, ttl_seconds: float = 1800.0):
        self._items: dict[str, tuple[float, Any]] = {}
        self._lock = threading.RLock()
        self._max_items = max_items
        self._ttl = ttl_seconds

    def _prune(self, now: float) -> None:
        for key in list(self._items):
            if self._items[key][0] <= now:
                del self._items[key]
        while len(self._items) >= self._max_items:
            del self._items[next(iter(self._items))]

    def issue(self, payload: Any = True) -> str:
        now = time.monotonic()
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._prune(now)
            self._items[token] = (now + self._ttl, payload)
        return token

    def consume(self, token: str) -> tuple[bool, Any]:
        now = time.monotonic()
        with self._lock:
            entry = self._items.pop(token, None)
        if not entry or entry[0] <= now:
            return False, None
        return True, entry[1]

    def get(self, token: str) -> Any | None:
        now = time.monotonic()
        with self._lock:
            entry = self._items.get(token)
            if not entry or entry[0] <= now:
                return None
            return entry[1]

    @property
    def lock(self) -> threading.RLock:
        return self._lock


def _esc(v: object) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def url_path(segment: object) -> str:
    """Percent-encode a single URL path segment safely."""
    return quote("" if segment is None else str(segment), safe="")


def _qs(**parts: object) -> str:
    pairs = []
    for k, v in parts.items():
        if v is None or v == "" or v is False:
            continue
        if v is True:
            pairs.append((k, "1"))
        else:
            pairs.append((k, str(v)))
    return urlencode(pairs)


def url_with(base: str, **parts: object) -> str:
    query = _qs(**parts)
    return f"{base}?{query}" if query else base


def _parse_iso_dt(iso: str | None) -> datetime | None:
    if not iso:
        return None
    s = str(iso).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0)


def _rel_phrase(dt: datetime, *, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    secs = (dt - now).total_seconds()
    future = secs > 0
    s = abs(secs)
    if s < 45:
        return "just now"
    if s < 3600:
        n = max(1, int(s // 60))
        unit = "m"
    elif s < 86400:
        n = max(1, int(s // 3600))
        unit = "h"
    elif s < 86400 * 14:
        n = max(1, int(s // 86400))
        unit = "d"
    else:
        return ""
    return f"in {n}{unit}" if future else f"{n}{unit} ago"


def _human_when(iso: str | None, *, now: datetime | None = None) -> str:
    dt = _parse_iso_dt(iso)
    if not dt:
        return "—"
    abs_s = f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b %Y %H:%M')} UTC"
    rel = _rel_phrase(dt, now=now)
    return f"{abs_s} · {rel}" if rel else abs_s


def _when_cell(iso: str | None, *, label: str = "") -> str:
    dt = _parse_iso_dt(iso)
    if not dt:
        return "—"
    now = datetime.now(timezone.utc)
    if dt.year == now.year:
        abs_s = f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b')} {dt.strftime('%H:%M')}"
    else:
        abs_s = f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b %Y')} {dt.strftime('%H:%M')}"
    rel = _rel_phrase(dt, now=now)
    head = f"{_esc(label)} {_esc(abs_s)}".strip() if label else _esc(abs_s)
    sub = _esc(rel) if rel else "UTC"
    title = _esc(_human_when(iso, now=now))
    return f'<span title="{title}">{head}</span><span class="sub">{sub}</span>'


def _iso_to_date_time(iso: str | None, *, seconds: bool = False) -> tuple[str, str]:
    dt = _parse_iso_dt(iso)
    if not dt:
        return "", ""
    return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M:%S" if seconds else "%H:%M")


def _date_time_to_iso(date_s: str, time_s: str) -> str | None:
    date_s = (date_s or "").strip()
    time_s = (time_s or "").strip()
    if not date_s:
        return None
    if not time_s:
        time_s = "00:00"
    if len(time_s.split(":")) == 2:
        time_s = time_s + ":00"
    try:
        dt = datetime.fromisoformat(f"{date_s}T{time_s}").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return dt.replace(microsecond=0).isoformat()


def _flash_html(saved: str = "", err: str = "", extra: str = "") -> str:
    bits = []
    if saved:
        msg = saved if saved not in ("1", "true") else "Saved."
        bits.append(f'<p class="msg" role="status">{_esc(msg)}</p>')
    if err:
        bits.append(f'<p class="err" role="alert">{_esc(err)}</p>')
    if extra:
        bits.append(extra)
    return "".join(bits)


def status_badge(status: str | None, label: str | None = None) -> str:
    raw = (status or "").strip().lower()
    cls = raw if raw in {
        "active", "scheduled", "completed", "expired", "abandoned", "void",
        "linked", "unlinked", "published", "removed", "retired", "new",
        "updated", "pending",
    } else ""
    text = label if label is not None else (raw or "unknown")
    return f'<span class="badge {cls}">{_esc(text)}</span>'


def tier_badge(tier: str | None) -> str:
    raw = (tier or "").strip().lower()
    cls = f"tier-{raw}" if raw in {"easy", "medium", "hard", "ota_master", "special"} else ""
    label = raw.replace("_", " ") if raw else "—"
    return f'<span class="badge {cls}">{_esc(label)}</span>'


def verify_badge(verify: str | None) -> str:
    raw = (verify or "tadoku").strip().lower()
    cls = f"verify-{raw}" if raw in {"tadoku", "honor"} else ""
    return f'<span class="badge {cls}">{_esc(raw)}</span>'


def category_badge(category: str | None) -> str:
    raw = (category or "ota").strip().lower()
    cls = f"cat-{raw}" if raw in {"ota", "physical"} else ""
    return f'<span class="badge {cls}">{_esc(raw)}</span>'


def _select_opts(options: tuple[str, ...] | list[str], selected: str, *, labels: dict[str, str] | None = None) -> str:
    out = []
    sel = (selected or "").strip()
    found = False
    for o in options:
        is_sel = o == sel
        found = found or is_sel
        lbl = labels.get(o, o) if labels else o
        out.append(
            f'<option value="{_esc(o)}"{" selected" if is_sel else ""}>{_esc(lbl)}</option>'
        )
    if sel and not found:
        out.insert(0, f'<option value="{_esc(sel)}" selected>{_esc(sel)}</option>')
    return "".join(out)


def _inject_control_attrs(control: str, *, describedby: str = "", invalid: bool = False) -> str:
    extra = []
    if describedby and "aria-describedby=" not in control:
        extra.append(f'aria-describedby="{_esc(describedby)}"')
    if invalid and "aria-invalid=" not in control:
        extra.append('aria-invalid="true"')
    if not extra:
        return control
    attr_str = " " + " ".join(extra)
    return re.sub(r"(<(?:input|select|textarea)\b)", lambda m: m.group(1) + attr_str, control, count=1)


def field_wrap(
    field_id: str,
    label: str,
    control: str,
    *,
    hint: str = "",
    help_text: str = "",
    help_html: str = "",
    after_html: str = "",
    invalid: bool = False,
    span2: bool = False,
    extra_class: str = "",
) -> str:
    """Wrap a form field with an associated label, optional aria-describedby help, and block footer.

    `help_text` is always HTML-escaped; `help_html` accepts inline pre-escaped HTML;
    `after_html` renders block-level elements outside `<p class="field-help">`.
    """
    classes = ["field"]
    if span2:
        classes.append("span-2")
    if extra_class:
        classes.append(extra_class)
    hint_html = f' <span class="hint">{_esc(hint)}</span>' if hint else ""
    help_content = help_html if help_html else (_esc(help_text) if help_text else "")
    help_id = f"{field_id}-help" if help_content else ""
    help_el = f'<p class="field-help" id="{_esc(help_id)}">{help_content}</p>' if help_content else ""
    bound_control = _inject_control_attrs(control, describedby=help_id, invalid=invalid)
    return (
        f'<div class="{" ".join(classes)}">'
        f'<label for="{_esc(field_id)}">{_esc(label)}{hint_html}</label>'
        f"{bound_control}{after_html}{help_el}</div>"
    )


def _bool_check(
    name: str,
    on: bool,
    label: str,
    desc: str = "",
    *,
    value: str = "true",
    required: bool = False,
    id_: str | None = None,
) -> str:
    fid = id_ or name
    checked = " checked" if on else ""
    req = " required" if required else ""
    d = f'<span class="desc">{_esc(desc)}</span>' if desc else ""
    return (
        f'<div class="check-row">'
        f'<input type="checkbox" name="{_esc(name)}" id="{_esc(fid)}" value="{_esc(value)}"{checked}{req}/>'
        f'<label for="{_esc(fid)}">{_esc(label)}{d}</label>'
        f"</div>"
    )


def _verify_seg(
    selected: str = "tadoku",
    name: str = "verify",
    *,
    legend: str = "Verification",
    id_prefix: str = "seg-verify",
) -> str:
    selected = (selected or "tadoku").lower()
    opts = (("tadoku", "Tadoku"), ("honor", "Honor / manual"))
    parts = []
    for val, label in opts:
        checked = " checked" if selected == val else ""
        rid = f"{id_prefix}-{val}"
        parts.append(
            f'<label for="{_esc(rid)}">'
            f'<input id="{_esc(rid)}" type="radio" name="{_esc(name)}" value="{val}"{checked}/>'
            f"<span>{label}</span></label>"
        )
    return (
        f'<fieldset class="seg-group">'
        f'<legend>{_esc(legend)}</legend>'
        f'<div class="seg">{"".join(parts)}</div>'
        f"</fieldset>"
    )


def filter_chip(href: str, label: str, active: bool, *, count: int | None = None) -> str:
    cls = ' class="on"' if active else ""
    cur = ' aria-current="true"' if active else ""
    cnt = f' <span class="n">{int(count)}</span>' if count is not None else ""
    return f'<a{cls}{cur} href="{_esc(href)}">{_esc(label)}{cnt}</a>'


def sort_header(label: str, href: str, active: bool) -> str:
    cls = "sort-link active" if active else "sort-link"
    arrow = ' <span aria-hidden="true">▾</span>' if active else ""
    cur = ' aria-current="true"' if active else ""
    return f'<a class="{cls}"{cur} href="{_esc(href)}">{_esc(label)}{arrow}</a>'


def table_card(
    headers: list[str] | tuple[str, ...],
    rows_html: str,
    empty_html: str,
    *,
    title: str = "",
    actions_html: str = "",
    raw_headers: list[str] | tuple[str, ...] | None = None,
) -> str:
    head_bar = ""
    if title or actions_html:
        title_el = f"<h2>{_esc(title)}</h2>" if title else ""
        head_bar = f'<div class="card-head">{title_el}{actions_html}</div>'
    if rows_html:
        if raw_headers is not None:
            ths = "".join(f'<th scope="col">{h}</th>' for h in raw_headers)
        else:
            ths = "".join(f'<th scope="col">{_esc(h)}</th>' for h in headers)
        inner = (
            f'<div class="table-wrap"><table><thead><tr>{ths}</tr></thead>'
            f"<tbody>{rows_html}</tbody></table></div>"
        )
    else:
        inner = empty_html
    return f'<div class="card flush">{head_bar}{inner}</div>'


def pager_html(
    base_path: str,
    page_n: int,
    pages: int,
    total_matched: int,
    *,
    query_params: dict[str, object] | None = None,
    noun: str = "match",
) -> str:
    if pages <= 1:
        return ""
    params = dict(query_params or {})
    if page_n > 1:
        prev_href = url_with(base_path, **{**params, "page": page_n - 1 if page_n > 2 else None})
        prev_el = f'<a class="btn secondary tiny" href="{_esc(prev_href)}">Prev</a>'
    else:
        prev_el = '<span class="btn secondary tiny pager-disabled" aria-disabled="true">Prev</span>'
    if page_n < pages:
        next_href = url_with(base_path, **{**params, "page": page_n + 1})
        next_el = f'<a class="btn secondary tiny" href="{_esc(next_href)}">Next</a>'
    else:
        next_el = '<span class="btn secondary tiny pager-disabled" aria-disabled="true">Next</span>'
    return (
        f'<nav class="pager" aria-label="Pagination">'
        f"{prev_el}"
        f'<span class="muted">Page <b>{page_n}</b> / {pages} · {total_matched} {_esc(noun)}</span>'
        f"{next_el}"
        f"</nav>"
    )


def _nav(path: str, *, bot: object = None, show_nav: bool = True) -> str:
    nav_html = ""
    status_html = ""
    if show_nav:
        links = []
        for href, label in NAV_ITEMS:
            is_active = path == href or (href != "/" and path.startswith(href))
            cls = ' class="active" aria-current="page"' if is_active else ""
            links.append(f'<a{cls} href="{href}">{_esc(label)}</a>')
        nav_html = f'<nav class="nav" aria-label="Primary">{"".join(links)}</nav>'
        if bot is not None:
            ready = bool(getattr(bot, "is_ready", lambda: False)())
            if ready:
                status_html = (
                    '<span class="bot-status online" title="Discord bot connected and ready">'
                    '<span class="dot" aria-hidden="true"></span>Bot online</span>'
                )
            else:
                status_html = (
                    '<span class="bot-status offline" title="Discord bot connecting or not ready">'
                    '<span class="dot" aria-hidden="true"></span>Bot connecting</span>'
                )
        else:
            status_html = (
                '<span class="bot-status offline" title="Discord bot not running in this process">'
                '<span class="dot" aria-hidden="true"></span>Bot offline</span>'
            )
    return (
        f'<header class="top"><div class="top-inner">'
        f'<a class="brand" href="/">{BRAND_MARK_SVG}<span>ChallengeTracker</span>'
        f'<span class="brand-tag">admin</span></a>'
        f"{nav_html}{status_html}"
        f"</div></header>"
    )


def _breadcrumbs_html(breadcrumbs: list[tuple[str, str]] | None) -> str:
    if not breadcrumbs:
        return ""
    parts = []
    for idx, (label, href) in enumerate(breadcrumbs):
        if idx:
            parts.append('<span class="sep" aria-hidden="true">/</span>')
        if href:
            parts.append(f'<a href="{_esc(href)}">{_esc(label)}</a>')
        else:
            parts.append(f'<span aria-current="page">{_esc(label)}</span>')
    return f'<nav class="breadcrumb" aria-label="Breadcrumb">{"".join(parts)}</nav>'


def _page(
    title: str,
    body: str,
    path: str = "/",
    *,
    subtitle: str = "",
    subtitle_html: str = "",
    title_badges: str = "",
    breadcrumbs: list[tuple[str, str]] | None = None,
    bot: object = None,
    show_nav: bool = True,
    status: int = 200,
) -> HTMLResponse:
    """Render an authenticated admin page.

    `title` and `subtitle` are always HTML-escaped. Use `title_badges` or
    `subtitle_html` only for pre-escaped structured HTML snippets.
    """
    safe_title = _esc(title)
    doc_title = safe_title or "Admin"
    sub_content = subtitle_html if subtitle_html else (_esc(subtitle) if subtitle else "")
    sub = f'<p class="page-sub">{sub_content}</p>' if sub_content else ""
    badges = f" {title_badges}" if title_badges else ""
    crumbs = _breadcrumbs_html(breadcrumbs)
    html_doc = f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<meta name="theme-color" content="#090b10"/>
<meta name="color-scheme" content="dark"/>
<link rel="icon" type="image/svg+xml" href="/favicon.svg"/>
<title>{doc_title} · ChallengeTracker</title>
{STYLE_TAG}
</head><body>
<a class="skip" href="#main">Skip to content</a>
{_nav(path, bot=bot, show_nav=show_nav)}
<main class="wrap" id="main">
{crumbs}
<div class="page-head">
  <div>
    <h1>{safe_title}{badges}</h1>
    {sub}
  </div>
</div>
{body}
</main>
{PAGE_JS_TAG}
</body></html>"""
    return HTMLResponse(html_doc, status_code=status)

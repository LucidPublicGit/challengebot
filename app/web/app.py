from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.catalog import get_challenge, list_challenges, special_points_note
from app.config import get_settings, merge_runtime
from app.db import db_session, get_all_settings, set_settings
from app.services import achievements as ach_svc
from app.services import attempts as att_svc
from app.services import progress_status as prog_svc
from app.services import scoring as scoring_svc
from app.tadoku.client import validate_api_base, validate_path_id
from app.web.assets import (
    ATTEMPT_FORM_JS_TAG,
    FAVICON_SVG,
    POLL_TIMER_JS_TAG,
    SETTINGS_FORM_JS_TAG,
    USER_FORM_JS_TAG,
    csp_script_src,
    csp_style_src,
    register_inline_script,
)
from app.web.ui import (
    NAV_ITEMS,
    _bool_check,
    _date_time_to_iso,
    _esc,
    _flash_html,
    _human_when,
    _iso_to_date_time,
    _page,
    _qs,
    _select_opts,
    _verify_seg,
    _when_cell,
    category_badge,
    field_wrap,
    filter_chip,
    pager_html,
    sort_header,
    status_badge,
    table_card,
    tier_badge,
    url_path,
    url_with,
    verify_badge,
)

logger = logging.getLogger(__name__)
security = HTTPBasic(auto_error=False)

TIERS = ("easy", "medium", "hard", "ota_master", "special")
GOAL_KINDS = (
    "volumes",
    "episodes",
    "minutes",
    "characters",
    "immersion_hours",
    "complete_work",
)
ATTEMPT_STATUSES = (
    "active",
    "scheduled",
    "completed",
    "expired",
    "abandoned",
    "void",
)
PAGE_SIZE_DEFAULT = 100
PAGE_SIZE_MAX = 500


def _attempt_when_cell(a: dict) -> str:
    st = (a.get("status") or "").lower()
    if st == "scheduled":
        return _when_cell(a.get("started_at"), label="Starts")
    if st == "active":
        return _when_cell(a.get("ends_at"), label="Ends")
    if st == "completed":
        return _when_cell(a.get("completed_at") or a.get("started_at"), label="Done")
    if st == "expired":
        return _when_cell(a.get("ends_at") or a.get("completed_at"), label="Ended")
    return _when_cell(a.get("completed_at") or a.get("started_at"))


def _auth(
    credentials: Optional[HTTPBasicCredentials] = Depends(security),
) -> None:
    settings = get_settings()
    password = settings.ui_password or ""
    if not password:
        raise HTTPException(503, "Admin access disabled. Configure UI_PASSWORD.")
    if credentials is None:
        raise HTTPException(
            status_code=401,
            detail="Auth required",
            headers={"WWW-Authenticate": "Basic"},
        )
    user_ok = secrets.compare_digest(
        credentials.username.encode(), (settings.ui_username or "admin").encode()
    )
    pass_ok = secrets.compare_digest(credentials.password.encode(), password.encode())
    if not (user_ok and pass_ok):
        raise HTTPException(
            status_code=401,
            detail="Bad credentials",
            headers={"WWW-Authenticate": "Basic"},
        )


def _backup_root() -> Path:
    return Path(get_settings().database_path).expanduser().resolve().parent


def _list_backup_dbs() -> list[Path]:
    root = _backup_root()
    if not root.is_dir():
        return []
    return sorted(
        (p for p in root.glob("*.db") if p.is_file() and not p.name.startswith(".")),
        key=lambda p: p.name.lower(),
    )


def _fmt_bytes(sz: int) -> str:
    if sz >= 1024 * 1024:
        return f"{sz / (1024 * 1024):.1f} MB"
    if sz >= 1024:
        return f"{sz / 1024:.0f} KB"
    return f"{sz} B"


def _resolve_backup_db(name: str) -> Path:
    """Live DB in data/ or scheduled slot under data/backups/."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.(db|json)", name or ""):
        raise HTTPException(400, "Invalid backup name")
    root = _backup_root()
    slots = (root / "backups").resolve()
    candidates = [(root / name).resolve(), (slots / name).resolve()]
    for path in candidates:
        try:
            path.relative_to(root)
        except ValueError:
            continue
        if path.is_file() and path.parent in (root, slots):
            return path
    raise HTTPException(404, "Backup not found")


def _content_cell(a: dict) -> str:
    c = att_svc.display_content(a)
    return _esc(c) if c else "—"


def _pretty_evidence(raw: str | None) -> str:
    if not raw:
        return ""
    text = str(raw)
    try:
        obj = json.loads(text)
        text = json.dumps(obj, indent=2, ensure_ascii=False)
    except (json.JSONDecodeError, TypeError):
        pass
    return text


def _tier_goal_fields(
    *,
    tier: str = "easy",
    goal_kind: str = "volumes",
    allows_concurrent: bool = False,
    id_prefix: str = "ch",
) -> str:
    return (
        field_wrap(
            f"{id_prefix}-tier",
            "Tier",
            f'<select id="{id_prefix}-tier" name="tier">{_select_opts(TIERS, tier)}</select>',
        )
        + field_wrap(
            f"{id_prefix}-goal-kind",
            "Goal kind",
            f'<select id="{id_prefix}-goal-kind" name="goal_kind">{_select_opts(GOAL_KINDS, goal_kind)}</select>',
        )
        + '<div class="span-2">'
        + _bool_check(
            "allows_concurrent",
            allows_concurrent,
            "Allows concurrent",
            "If on, can run beside other open challenges.",
            id_=f"{id_prefix}-concurrent",
        )
        + "</div>"
    )


def create_app(bot=None) -> FastAPI:
    app = FastAPI(title="ChallengeTracker Admin", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.bot = bot
    from app.web.security import AdminRequestGuard

    app.add_middleware(AdminRequestGuard, authenticate=_auth, security=security)

    @app.middleware("http")
    async def protect_admin(request: Request, call_next):
        def _apply_headers(resp):
            if request.url.path == "/favicon.svg":
                resp.headers["Cache-Control"] = "public, max-age=86400"
            else:
                resp.headers["Cache-Control"] = "no-store"
            resp.headers["X-Content-Type-Options"] = "nosniff"
            resp.headers["X-Frame-Options"] = "DENY"
            # Same-origin form POSTs need their Origin: browsers may send null under
            # no-referrer. Keep cross-origin referrers suppressed without breaking CSRF.
            resp.headers["Referrer-Policy"] = "same-origin"
            resp.headers["Content-Security-Policy"] = (
                f"default-src 'self'; img-src 'self' blob:; style-src {csp_style_src()}; "
                f"script-src {csp_script_src()}; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
            )
            return resp

        def _csrf_reject(detail: str):
            accept = request.headers.get("accept", "")
            if "text/html" in accept.lower():
                body = f'<div class="card empty"><p class="err" role="alert">{_esc(detail)}</p></div>'
                return _apply_headers(_page("Forbidden", body, request.url.path or "/", show_nav=False, status=403))
            return _apply_headers(PlainTextResponse(detail, status_code=403))

        # HTTP Basic is automatically sent by browsers, so all writes need CSRF protection.
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            source = request.headers.get("origin") or request.headers.get("referer", "")
            try:
                parsed = urlsplit(source)
            except ValueError:
                return _csrf_reject("Invalid request origin.")
            if (
                not source
                or parsed.scheme != request.url.scheme
                or parsed.netloc != request.url.netloc
                or request.headers.get("sec-fetch-site") == "cross-site"
            ):
                return _csrf_reject("Same-origin requests required.")
        response = await call_next(request)
        return _apply_headers(response)

    from app.web.announcements import register_announcements

    register_announcements(app, _auth)
    from app.web.achievements import register_achievements

    register_achievements(app, _auth)
    from app.web.lifecycle import register_lifecycle

    register_lifecycle(app, _auth)

    def _bot():
        return getattr(app.state, "bot", None)

    @app.get("/favicon.svg")
    def favicon():
        return Response(FAVICON_SVG, media_type="image/svg+xml")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        req_path = request.url.path or "/"
        if exc.status_code == 401:
            headers = dict(exc.headers or {})
            body = '<div class="card empty"><p class="err" role="alert">Authentication required.</p></div>'
            resp = _page("Unauthorized", body, req_path, show_nav=False, status=401)
            for k, v in headers.items():
                resp.headers[k] = v
            return resp
        if exc.status_code == 404:
            body = """
            <div class="card empty">
              <p>Page not found.</p>
              <div class="actions">
                <a class="btn" href="/">Attempts</a>
                <a class="btn secondary" href="/challenges">Challenges</a>
                <a class="btn secondary" href="/users">Users</a>
              </div>
            </div>
            """
            return _page("Not found", body, req_path, bot=_bot(), status=404)
        if exc.status_code >= 400:
            detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
            section_href = "/"
            for href, _lbl in NAV_ITEMS:
                if href != "/" and req_path.startswith(href):
                    section_href = href
                    break
            body = (
                f'<div class="card empty">'
                f'<p class="err" role="alert">{_esc(detail)}</p>'
                f'<div class="actions"><a class="btn secondary" href="{_esc(section_href)}">Back</a></div>'
                f"</div>"
            )
            return _page(f"Error {exc.status_code}", body, req_path, bot=_bot(), status=exc.status_code)
        raise exc

    # ------------------------------------------------------------------
    # Attempts
    # ------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def home(
        filter: str = "all",
        q: str = "",
        sort: str = "newest",
        page: int = 1,
        reposted: int = 0,
        polled: Optional[int] = None,
        poll_err: str = "",
        saved: str = "",
        _: None = Depends(_auth),
    ):
        filt = (filter or "all").strip().lower()
        allowed = ("all", "active", "completed", "voided", "expired", "abandoned")
        if filt not in allowed:
            filt = "all"
        sort_key = (sort or "newest").strip().lower()
        if sort_key not in ("newest", "deadline", "status", "user"):
            sort_key = "newest"
        status_map = {
            "all": None,
            "active": ["active", "scheduled"],
            "completed": ["completed"],
            "voided": ["void"],
            "expired": ["expired"],
            "abandoned": ["abandoned"],
        }
        statuses = status_map[filt]
        needle = (q or "").strip()
        try:
            page_n = max(1, int(page))
        except (TypeError, ValueError):
            page_n = 1
        limit = PAGE_SIZE_DEFAULT

        total_matched = att_svc.count_attempts(statuses=statuses, q=needle or None)
        pages = max(1, (total_matched + limit - 1) // limit) if total_matched else 1
        page_n = min(page_n, pages)
        offset = (page_n - 1) * limit
        rows = att_svc.list_attempts(
            statuses=statuses,
            q=needle or None,
            limit=limit,
            offset=offset,
            sort=sort_key,
        )
        counts = att_svc.attempt_status_counts()
        n_active = counts.get("active", 0) + counts.get("scheduled", 0)
        n_completed = counts.get("completed", 0)
        n_voided = counts.get("void", 0)
        n_expired = counts.get("expired", 0)
        n_abandoned = counts.get("abandoned", 0)
        n_total = counts.get("total", 0)

        ctx_qs = {
            "filter": None if filt == "all" else filt,
            "q": needle or None,
            "sort": None if sort_key == "newest" else sort_key,
            "page": page_n if page_n > 1 else None,
        }

        def tab(key: str, label: str, n: int) -> str:
            href = url_with("/", filter=None if key == "all" else key, q=needle or None, sort=None if sort_key == "newest" else sort_key)
            return filter_chip(href, label, filt == key, count=n)

        tr = []
        for a in rows:
            content = _content_cell(a)
            st = (a.get("status") or "").lower()
            aid = int(a["id"])
            att_href = url_with(f"/attempts/{aid}", **ctx_qs)
            user_href = f"/users/{url_path(a['discord_id'])}"
            chal_href = f"/challenges/{url_path(a['challenge_id'])}"
            chal = (
                '<input type="hidden" name="with_challenger" value="1"/>'
                if st in ("scheduled", "active")
                else ""
            )
            repost_btn = (
                f'<form method="post" action="/attempts/{aid}/repost">'
                f"{chal}"
                f'<input type="hidden" name="filter" value="{_esc(filt)}"/>'
                f'<input type="hidden" name="q" value="{_esc(needle)}"/>'
                f'<input type="hidden" name="page" value="{page_n}"/>'
                f'<button type="submit" title="Repost card to announce channels" '
                f'data-confirm="Repost attempt #{aid} card to Discord announce channels?">Repost</button>'
                f"</form>"
            )
            uname = _esc(a.get("display_name") or a["discord_id"])
            hot = ' class="row-hot"' if st in ("active", "scheduled") else ""
            prog_s = prog_svc.progress_display(a)
            tr.append(
                f"<tr{hot}>"
                f'<td class="mono"><a href="{_esc(att_href)}">#{aid}</a></td>'
                f'<td><a href="{_esc(user_href)}">{uname}</a>'
                f'<span class="sub mono">{_esc(a["discord_id"])}</span></td>'
                f'<td><a href="{_esc(chal_href)}">{tier_badge(a["tier"])} #{a["number"]}</a>'
                f'<span class="sub">{_esc(a["title"])}</span></td>'
                f'<td class="truncate" title="{_esc(att_svc.display_content(a))}">{content}</td>'
                f'<td class="mono">{_esc(prog_s)}</td>'
                f"<td>{status_badge(a['status'])}</td>"
                f'<td class="muted">{_attempt_when_cell(a)}</td>'
                f'<td><div class="row-actions">'
                f'<a class="btn tiny" href="{_esc(att_href)}">Edit</a>'
                f"{repost_btn}</div></td>"
                f"</tr>"
            )

        empty_msg = {
            "all": "No attempts yet",
            "active": "No active or scheduled attempts",
            "completed": "No completed attempts",
            "voided": "No voided attempts",
            "expired": "No expired attempts",
            "abandoned": "No abandoned attempts",
        }[filt]
        clear_search_href = url_with("/", filter=None if filt == "all" else filt, sort=None if sort_key == "newest" else sort_key)
        if needle and not rows:
            empty_body = (
                f'<div class="empty">No attempts match <b>{_esc(needle)}</b>.'
                f'<div class="actions"><a class="btn secondary" href="{_esc(clear_search_href)}">Clear search</a></div></div>'
            )
        elif not rows and filt == "all" and not needle:
            empty_body = (
                f'<div class="empty">{empty_msg}.'
                f'<div class="actions"><a class="btn secondary" href="/challenges">Manage challenges</a></div></div>'
            )
        else:
            empty_body = f'<div class="empty">{empty_msg}.</div>'

        flash_extra = ""
        if reposted:
            flash_extra += (
                f'<p class="msg" role="status">Reposted attempt <b>#{int(reposted)}</b> '
                "to announce channels.</p>"
            )
        if polled is not None:
            flash_extra += (
                f'<p class="msg" role="status">Forced Tadoku poll — posted '
                f"<b>{int(polled)}</b> status card(s).</p>"
            )
        if poll_err:
            flash_extra += f'<p class="err" role="alert">{_esc(poll_err)}</p>'
        flash = _flash_html(saved=saved, extra=flash_extra)

        overview = prog_svc.tadoku_poll_overview()
        next_iso = overview.get("next_eligible_at") or ""
        poll_on = overview.get("enabled", True)
        poll_m = float(overview.get("poll_minutes") or 2)
        poll_base = float(overview.get("poll_base_minutes") or poll_m)
        poll_m_s = f"{poll_m:g}"
        poll_base_s = f"{poll_base:g}"
        n_targets = int(overview.get("n_targets") or 0)
        tick_s = int(overview.get("tick_seconds") or 60)
        poll_attempts = overview.get("attempts") or []
        poll_rows = []
        for p in poll_attempts:
            prog = p.get("last_progress")
            goal = p.get("goal_amount")
            kind = p.get("goal_kind") or ""
            if prog is None:
                prog_s = "—"
            elif goal:
                prog_s = f"{prog:g} / {goal:g} {kind}".strip()
            else:
                prog_s = f"{prog:g}"
            last_s = _human_when(p.get("last_poll_at")) if p.get("last_poll_at") else "never"
            p_href = url_with(f"/attempts/{int(p['attempt_id'])}", **ctx_qs)
            poll_rows.append(
                "<tr>"
                f'<td class="mono"><a href="{_esc(p_href)}">#{int(p["attempt_id"])}</a></td>'
                f'<td>{_esc(p.get("name"))}<span class="sub">{_esc(p.get("title"))}</span></td>'
                f'<td class="mono">{_esc(prog_s)}</td>'
                f'<td class="muted">{_esc(last_s)}</td>'
                "</tr>"
            )
        poll_table = (
            '<div class="table-wrap"><table class="poll-mini"><thead><tr>'
            '<th scope="col">ID</th><th scope="col">Active Tadoku</th>'
            '<th scope="col">Last progress</th><th scope="col">Last poll</th>'
            "</tr></thead><tbody>"
            + (
                "".join(poll_rows)
                or '<tr><td colspan="4" class="muted">No active Tadoku attempts</td></tr>'
            )
            + "</tbody></table></div>"
        )
        cards_lbl = "on" if poll_on else "off"
        poll_open = " open" if poll_attempts else ""
        pager = pager_html(
            "/",
            page_n,
            pages,
            total_matched,
            query_params={
                "filter": None if filt == "all" else filt,
                "q": needle or None,
                "sort": None if sort_key == "newest" else sort_key,
            },
        )
        att_headers = [
            sort_header("ID", url_with("/", filter=None if filt == "all" else filt, q=needle or None), sort_key == "newest"),
            sort_header("User", url_with("/", filter=None if filt == "all" else filt, q=needle or None, sort="user"), sort_key == "user"),
            "Challenge",
            "Content",
            "Progress",
            sort_header("Status", url_with("/", filter=None if filt == "all" else filt, q=needle or None, sort="status"), sort_key == "status"),
            sort_header("When", url_with("/", filter=None if filt == "all" else filt, q=needle or None, sort="deadline"), sort_key == "deadline"),
            "Actions",
        ]

        # JS Date.parse is happier with Z than +00:00
        next_attr = (next_iso or "").replace("+00:00", "Z")
        body = f"""
        {flash}
        <div class="monitor-panel">
          <div class="poll-bar">
            <div class="poll-meta">
              <div class="poll-timer" id="poll-timer" data-next="{_esc(next_attr)}" data-tick="{tick_s}">—</div>
              <div class="muted">
                Tadoku poll · cadence <b>{_esc(poll_m_s)} min</b>
                ({_esc(poll_base_s)}×{max(n_targets, 1)} user{'s' if max(n_targets, 1) != 1 else ''}, cap 15)
                · tick <b>{tick_s}s</b>
                · Discord cards <b>{cards_lbl}</b>
                <span id="poll-next-abs" class="mono"></span>
              </div>
            </div>
            <div class="poll-controls">
              <button type="button" class="secondary" id="poll-refresh-btn" hidden>Refresh view</button>
              <form method="post" action="/poll/tadoku">
                <input type="hidden" name="filter" value="{_esc(filt)}"/>
                <input type="hidden" name="q" value="{_esc(needle)}"/>
                <input type="hidden" name="page" value="{page_n}"/>
                <button type="submit" title="Bypass poll cooldown and fetch Tadoku now"
                  data-confirm="Bypass poll cooldown and run Tadoku poll now? This may post status cards to Discord.">
                  Force Tadoku poll
                </button>
              </form>
            </div>
          </div>
        </div>
        <details class="block monitor"{poll_open}>
          <summary>
            Active Tadoku targets
            <span class="pill"><b>{len(poll_attempts)}</b> active</span>
          </summary>
          <div class="block-body">
            {poll_table}
          </div>
        </details>
        <form class="search-row" method="get" action="/">
          <input type="hidden" name="filter" value="{_esc(filt)}"/>
          <input type="hidden" name="sort" value="{_esc(sort_key)}"/>
          <div class="grow field">
            <label for="q">Search</label>
            <input type="search" name="q" id="q" value="{_esc(needle)}"
              placeholder="Name, Discord id, challenge, content…" spellcheck="false" autocomplete="off"/>
          </div>
          <div><button type="submit">Search</button></div>
          {f'<div><a class="btn secondary" href="{_esc(clear_search_href)}">Clear</a></div>' if needle else ''}
        </form>
        <div class="filters">
          {tab("all", "All", n_total)}
          {tab("active", "Active", n_active)}
          {tab("completed", "Completed", n_completed)}
          {tab("expired", "Expired", n_expired)}
          {tab("abandoned", "Abandoned", n_abandoned)}
          {tab("voided", "Voided", n_voided)}
        </div>
        <div class="kpi-strip">
          <span class="kpi">Showing <b>{len(rows)}</b></span>
          <span class="kpi">Matched <b>{total_matched}</b></span>
          <span class="pill">/ focuses search · Repost sends card to announce channels</span>
        </div>
        {table_card(
            [],
            "".join(tr),
            empty_body,
            raw_headers=att_headers,
        )}
        {pager}
        {POLL_TIMER_JS_TAG}
        """
        return _page("Attempts", body, "/", bot=_bot())

    @app.post("/poll/tadoku")
    async def force_tadoku_poll(
        filter: str = Form("all"),
        q: str = Form(""),
        page: int = Form(1),
        _: None = Depends(_auth),
    ):
        filt = (filter or "all").strip().lower()
        base_qs = {
            "filter": None if filt == "all" else filt,
            "q": (q or "").strip() or None,
            "page": page if page > 1 else None,
        }
        bot_inst = _bot()
        if bot_inst is None:
            return RedirectResponse(
                url_with("/", **base_qs, poll_err="Bot not running (no DISCORD_TOKEN)"),
                status_code=303,
            )
        if not getattr(bot_inst, "is_ready", lambda: False)():
            return RedirectResponse(
                url_with("/", **base_qs, poll_err="Bot not ready yet"),
                status_code=303,
            )
        try:
            posted = await bot_inst._run_status_updates(force=True)
        except Exception:  # noqa: BLE001
            logger.exception("forced Tadoku poll failed")
            return RedirectResponse(
                url_with("/", **base_qs, poll_err="Tadoku poll failed. Check server logs."),
                status_code=303,
            )
        return RedirectResponse(
            url_with("/", **base_qs, polled=int(posted)),
            status_code=303,
        )

    def render_attempt_edit(
        attempt_id: int,
        *,
        saved: str = "",
        err: str = "",
        draft: dict | None = None,
        filter: str = "all",
        q: str = "",
        page: int = 1,
        status: int = 200,
    ):
        a = att_svc.get_attempt(attempt_id)
        if not a:
            raise HTTPException(404)
        d = draft or {}
        sd, st = _iso_to_date_time(a.get("started_at"))
        ed, et = _iso_to_date_time(a.get("ends_at"))
        cd, ct = _iso_to_date_time(a.get("actual_completed_at"), seconds=True)
        if draft:
            sd = d.get("started_date", sd)
            st = d.get("started_time", st)
            ed = d.get("ends_date", ed)
            et = d.get("ends_time", et)
            cd = d.get("completed_date", cd)
            ct = d.get("completed_time", ct)
        from app.web.lifecycle import correction_fields

        name = a.get("display_name") or a["discord_id"]
        att_status = d.get("status") if "status" in d else (a.get("status") or "")
        ver_method = d.get("verify_method") if "verify_method" in d else (a.get("verify_method") or a.get("verify") or "tadoku")
        param_val = d.get("param") if "param" in d else (a.get("param") or "")
        # Keep raw `content` distinct from `param` so editing unrelated fields never spuriously mutates `content`.
        content_val = d.get("content") if "content" in d else (a.get("content") or "")
        content_ph = (
            f"Blank = displays declared focus ({a.get('param')})"
            if a.get("param") and not content_val
            else "Series / game / titles from logs…"
        )
        note_val = d.get("note") if "note" in d else (a.get("note") or "")
        evidence = _pretty_evidence(a.get("evidence_json"))
        back_href = url_with(
            "/",
            filter=None if (filter or "all") == "all" else filter,
            q=(q or "").strip() or None,
            page=page if page > 1 else None,
        )
        chal = (
            '<input type="hidden" name="with_challenger" value="1"/>'
            if (a.get("status") or "") in ("scheduled", "active")
            else ""
        )
        user_href = f"/users/{url_path(a['discord_id'])}"
        chal_href = f"/challenges/{url_path(a['challenge_id'])}"
        tier_lbl = str(a.get("tier") or "").replace("_", " ")
        subtitle_html = (
            f'<a href="{_esc(user_href)}">{_esc(name)}</a>'
            f' · <a href="{_esc(chal_href)}">'
            f'{_esc(tier_lbl)} #{_esc(a.get("number"))} {_esc(a.get("title"))}</a>'
            f' · <span class="mono">{_esc(a["challenge_id"])}</span>'
        )
        body = f"""
        {_flash_html(saved="Saved." if saved else "", err=err)}
        <div class="kpi-strip">
          <span class="kpi">Goal <b>{_esc(a.get('goal_amount'))} {_esc(a.get('goal_kind') or '')}</b></span>
          <span class="kpi">Progress <b>{_esc(prog_svc.progress_display(a))}</b></span>
          {verify_badge(a.get('verify') or 'tadoku')}
          {status_badge('linked', 'Tadoku linked') if a.get('tadoku_user_id') else status_badge('unlinked', 'Tadoku not linked')}
        </div>
        <div class="card">
          <form method="post" action="/attempts/{int(attempt_id)}" id="attempt-form"
            data-prev-status="{_esc(a.get('status') or '')}">
            <input type="hidden" name="filter" value="{_esc(filter)}"/>
            <input type="hidden" name="q" value="{_esc(q)}"/>
            <input type="hidden" name="page" value="{int(page)}"/>
            <div class="grid">
              {field_wrap(
                  "attempt-status", "Status",
                  f'<select name="status" id="attempt-status">{_select_opts(ATTEMPT_STATUSES, att_status)}</select>',
                  help_text="Corrections require a reviewed preview. Unknown actual completion dates remain unknown.",
              )}
              <div>
                {_verify_seg(ver_method, name="verify_method", legend="Verify method", id_prefix="att-verify")}
              </div>
              {field_wrap(
                  "attempt-param", "Param",
                  f'<input id="attempt-param" name="param" value="{_esc(param_val)}"/>',
                  hint="(declared focus)",
              )}
              {field_wrap(
                  "attempt-content", "Content",
                  f'<textarea id="attempt-content" name="content" placeholder="{_esc(content_ph)}">{_esc(content_val)}</textarea>',
                  hint="(completed with)",
                  span2=True,
              )}
              {field_wrap(
                  "attempt-note", "Note",
                  f'<textarea id="attempt-note" name="note">{_esc(note_val)}</textarea>',
                  span2=True,
              )}
              {field_wrap(
                  "attempt-started-date", "Start date (UTC)",
                  f'<input id="attempt-started-date" type="date" name="started_date" value="{_esc(sd)}"/>',
              )}
              {field_wrap(
                  "attempt-started-time", "Start time (UTC)",
                  f'<input id="attempt-started-time" type="time" name="started_time" value="{_esc(st)}" step="60"/>',
              )}
              {field_wrap(
                  "attempt-ends-date", "End date (UTC)",
                  f'<input id="attempt-ends-date" type="date" name="ends_date" value="{_esc(ed)}"/>',
              )}
              {field_wrap(
                  "attempt-ends-time", "End time (UTC)",
                  f'<input id="attempt-ends-time" type="time" name="ends_time" value="{_esc(et)}" step="60"/>',
              )}
              {field_wrap(
                  "completed-date", "Actual completion date (UTC)",
                  f'<input id="completed-date" type="date" name="completed_date" value="{_esc(cd)}"/>',
                  hint="(blank = unknown / unchanged)",
              )}
              {field_wrap(
                  "completed-time", "Completion time (UTC)",
                  f'<input id="completed-time" type="time" name="completed_time" value="{_esc(ct)}" step="1"/>',
              )}
              <div class="span-2">
                <p class="muted mb-0">
                  Starts <b>{_esc(_human_when(a.get('started_at')))}</b>
                  · Ends <b>{_esc(_human_when(a.get('ends_at')))}</b>
                  {(' · Completed <b>' + _esc(_human_when(a.get('completed_at'))) + '</b>') if a.get('completed_at') else ''}
                </p>
              </div>
              {correction_fields(a, draft=d)}
            </div>
            <div class="actions">
              <button type="submit">Preview correction</button>
              <a class="btn secondary" href="{_esc(back_href)}">Back</a>
            </div>
          </form>
          <div class="actions-split">
            <span class="muted">Manually send this attempt's status card to configured Discord announce channels.</span>
            <form method="post" action="/attempts/{int(attempt_id)}/repost">
              {chal}
              <input type="hidden" name="filter" value="{_esc(filter)}"/>
              <input type="hidden" name="q" value="{_esc(q)}"/>
              <input type="hidden" name="page" value="{int(page)}"/>
              <button type="submit" class="secondary"
                data-confirm="Repost attempt #{int(attempt_id)} card to Discord announce channels?">Repost to channels</button>
            </form>
          </div>
        </div>
        <details class="block">
          <summary>Evidence JSON</summary>
          <div class="block-body">
            <pre class="evidence mono">{_esc(evidence) if evidence else '—'}</pre>
          </div>
        </details>
        {ATTEMPT_FORM_JS_TAG}
        """
        return _page(
            f"Attempt #{int(attempt_id)}",
            body,
            "/",
            title_badges=status_badge(a.get("status")) + " " + tier_badge(a.get("tier")),
            subtitle_html=subtitle_html,
            breadcrumbs=[("Attempts", back_href), (f"Attempt #{int(attempt_id)}", "")],
            bot=_bot(),
            status=status,
        )

    app.state.render_attempt_edit = render_attempt_edit

    @app.get("/attempts/{attempt_id}", response_class=HTMLResponse)
    def attempt_edit(
        attempt_id: int,
        saved: str = "",
        filter: str = "all",
        q: str = "",
        page: int = 1,
        _: None = Depends(_auth),
    ):
        return render_attempt_edit(attempt_id, saved=saved, filter=filter, q=q, page=page)

    @app.post("/attempts/{attempt_id}/repost")
    async def attempt_repost(
        attempt_id: int,
        request: Request,
        with_challenger: str = Form(""),
        highlights_only: str = Form(""),
        filter: str = Form("all"),
        q: str = Form(""),
        page: int = Form(1),
        _: None = Depends(_auth),
    ):
        from app.services.rewards import repost_attempt_announce

        att = att_svc.get_attempt(attempt_id)
        if not att:
            raise HTTPException(404, "Attempt not found")
        bot_inst = getattr(request.app.state, "bot", None)
        if bot_inst is None:
            raise HTTPException(503, "Discord bot not running (DISCORD_TOKEN empty?).")
        if not bot_inst.is_ready():
            raise HTTPException(503, "Discord bot not ready yet — try again shortly.")
        force = str(with_challenger or "").strip() in ("1", "on", "true", "yes")
        ho = str(highlights_only or "").strip() in ("1", "on", "true", "yes")
        ok = await repost_attempt_announce(
            bot_inst,
            att,
            with_challenger=force or att.get("status") == "scheduled",
            highlights_only=ho,
        )
        if not ok:
            raise HTTPException(
                502,
                "Announce failed — check ANNOUNCE_CHANNEL_ID / bot permissions.",
            )
        filt = (filter or "all").strip().lower()
        return RedirectResponse(
            url_with(
                "/",
                reposted=attempt_id,
                filter=None if filt == "all" else filt,
                q=(q or "").strip() or None,
                page=page if int(page or 1) > 1 else None,
            ),
            status_code=303,
        )

    @app.post("/attempts/{attempt_id}")
    async def attempt_save(attempt_id: int, request: Request, _: None = Depends(_auth)):
        return await app.state.preview_attempt_correction(request, attempt_id)

    # ------------------------------------------------------------------
    # Challenges
    # ------------------------------------------------------------------
    def _challenge_form_fields(c: dict | None = None, *, id_prefix: str = "ch") -> str:
        c = c or {}
        concurrent = str(c.get("allows_concurrent") or "0").lower() in ("1", "true", "yes", "on")
        from app.web.lifecycle import catalog_fields

        is_edit = bool(c.get("_is_edit") if "_is_edit" in c else c.get("id"))
        pts_val = "" if c.get("points") in (None, "") else c.get("points")
        pts_help = (
            'Change or explicitly clear existing overrides using <a href="/lifecycle">Scoring &amp; history</a>.'
            if is_edit
            else ""
        )
        cat_val = c.get("category") or "ota"
        return f"""
            <div class="grid">
              {field_wrap(
                  f"{id_prefix}-id", "ID",
                  f'<input id="{id_prefix}-id" name="id" value="{_esc(c.get("id") or "")}" '
                  f'{"readonly" if is_edit else "required"} placeholder="easy-1" spellcheck="false" autocomplete="off"/>',
              )}
              {field_wrap(
                  f"{id_prefix}-year", "Year",
                  f'<input id="{id_prefix}-year" name="year" value="{_esc(c.get("year") or "2026")}" required/>',
              )}
              {field_wrap(
                  f"{id_prefix}-number", "Number",
                  f'<input id="{id_prefix}-number" name="number" value="{_esc(c.get("number") or "1")}" required/>',
              )}
              {field_wrap(
                  f"{id_prefix}-hours", "Daily / Special time limit (hours)",
                  f'<input id="{id_prefix}-hours" name="time_limit_hours" value="{_esc(c.get("time_limit_hours") or "24")}"/>',
              )}
              {field_wrap(
                  f"{id_prefix}-title", "Title",
                  f'<input id="{id_prefix}-title" name="title" value="{_esc(c.get("title") or "")}" required/>',
                  span2=True,
              )}
              {field_wrap(
                  f"{id_prefix}-param", "Param label",
                  f'<input id="{id_prefix}-param" name="param_label" value="{_esc(c.get("param_label") or "")}" placeholder="series / game / …"/>',
                  hint="(series / game / …)",
              )}
              {field_wrap(
                  f"{id_prefix}-media", "Media filter",
                  f'<input id="{id_prefix}-media" name="media_filter" value="{_esc(c.get("media_filter") or "any")}"/>',
              )}
              {field_wrap(
                  f"{id_prefix}-category", "Category",
                  f'<select id="{id_prefix}-category" name="category">'
                  f'<option value="ota"{" selected" if cat_val == "ota" else ""}>Ota</option>'
                  f'<option value="physical"{" selected" if cat_val == "physical" else ""}>Physical</option>'
                  f"</select>",
              )}
              {_tier_goal_fields(
                  tier=str(c.get("tier") or "easy"),
                  goal_kind=str(c.get("goal_kind") or "volumes"),
                  allows_concurrent=concurrent,
                  id_prefix=id_prefix,
              )}
              <div class="span-2">
                {_verify_seg(str(c.get("verify") or "tadoku"), name="verify", legend="Verification", id_prefix=f"{id_prefix}-verify")}
              </div>
              {field_wrap(
                  f"{id_prefix}-goal-amount", "Goal amount",
                  f'<input id="{id_prefix}-goal-amount" name="goal_amount" value="{_esc(c.get("goal_amount") or "1")}" required/>',
              )}
              {field_wrap(
                  f"{id_prefix}-points", "Absolute points override",
                  f'<input id="{id_prefix}-points" name="points" value="{_esc(pts_val)}"{" readonly" if is_edit else ""}/>',
                  hint="(blank = inherit base × duration multiplier)",
                  help_html=pts_help,
              )}
              {field_wrap(
                  f"{id_prefix}-desc", "Description",
                  f'<textarea id="{id_prefix}-desc" name="description">{_esc(c.get("description") or "")}</textarea>',
                  span2=True,
              )}
              {catalog_fields(c, id_prefix=id_prefix)}
            </div>
        """

    def render_challenges(
        *,
        year: str = "",
        tier: str = "",
        verify: str = "",
        duration: str = "",
        category: str = "",
        state: str = "active",
        q: str = "",
        sort: str = "default",
        saved: str = "",
        err: str = "",
        add_draft: dict | None = None,
        seed_draft: dict | None = None,
        open_add: bool = False,
        open_seed: bool = False,
        status: int = 200,
    ):
        items = list_challenges(include_retired=True)
        years = sorted({str(c.get("year")) for c in items if c.get("year") is not None}, reverse=True)
        yf = (year or "").strip()
        tf = (tier or "").strip().lower()
        vf = (verify or "").strip().lower()
        df = (duration or "").strip().lower()
        cf = (category or "").strip().lower()
        sf = state if state in ("active", "retired", "all") else "active"
        sort_key = (sort or "default").strip().lower()
        if sort_key not in ("default", "points", "attempts", "title"):
            sort_key = "default"
        needle = (q or "").strip()
        needle_l = needle.lower()

        filtered = []
        for c in items:
            if df and c.get("duration_group") != df:
                continue
            if sf != "all" and c.get("lifecycle_state", "active") != sf:
                continue
            if yf and str(c.get("year")) != yf:
                continue
            if tf and str(c.get("tier") or "").lower() != tf:
                continue
            if vf and str(c.get("verify") or "").lower() != vf:
                continue
            if cf and str(c.get("category") or "ota").lower() != cf:
                continue
            if needle_l:
                hay = f"{c['id']} {c['title']} {c.get('description') or ''} {c.get('media_filter') or ''} {c.get('tier') or ''}".lower()
                if needle_l not in hay:
                    continue
            filtered.append(c)

        base_filters = {
            "year": yf or None,
            "tier": tf or None,
            "verify": vf or None,
            "duration": df or None,
            "category": cf or None,
            "state": sf if sf != "active" else None,
            "q": needle or None,
            "sort": None if sort_key == "default" else sort_key,
        }

        def chip(kind: str, val: str, label: str) -> str:
            cur = {"year": yf, "tier": tf, "verify": vf, "duration": df, "category": cf, "state": sf}.get(kind, "")
            parts = {
                "year": yf, "tier": tf, "verify": vf, "duration": df,
                "category": cf, "state": sf, "q": needle,
                "sort": "" if sort_key == "default" else sort_key,
            }
            if cur == val and kind != "state":
                parts[kind] = ""
            else:
                parts[kind] = val
            href = url_with("/challenges", **{k: v or None for k, v in parts.items()})
            return filter_chip(href, label, cur == val)

        att_map = att_svc.challenge_attempt_summary_map()
        points_map: dict[str, int] = {}
        with db_session() as conn:
            for c in filtered:
                try:
                    points_map[c["id"]] = scoring_svc.reward_points(conn, c)
                except Exception:  # noqa: BLE001
                    points_map[c["id"]] = 0

        if sort_key == "points":
            filtered.sort(key=lambda c: (-points_map.get(c["id"], 0), c["id"]))
        elif sort_key == "attempts":
            filtered.sort(
                key=lambda c: (
                    -(att_map.get(c["id"], {}).get("active", 0)),
                    -(att_map.get(c["id"], {}).get("completed", 0)),
                    c["id"],
                )
            )
        elif sort_key == "title":
            filtered.sort(key=lambda c: (str(c.get("title") or "").lower(), c["id"]))

        ch_headers = [
            sort_header("ID", url_with("/challenges", **{**base_filters, "sort": None}), sort_key == "default"),
            "Tier / State",
            sort_header("Title", url_with("/challenges", **{**base_filters, "sort": "title"}), sort_key == "title"),
            "Goal",
            sort_header("Points", url_with("/challenges", **{**base_filters, "sort": "points"}), sort_key == "points"),
            sort_header("Attempts", url_with("/challenges", **{**base_filters, "sort": "attempts"}), sort_key == "attempts"),
            "Verify",
            "",
        ]

        rows = []
        for c in filtered:
            cid = c["id"]
            edit_href = url_with(f"/challenges/{url_path(cid)}", **base_filters)
            stats = att_map.get(cid) or {"active": 0, "completed": 0, "total": 0}
            pts = points_map.get(cid, 0)
            pts_sub = "override" if c.get("points") is not None else "formula"
            special_note = special_points_note(c)
            rows.append(
                f"<tr>"
                f'<td class="mono"><a href="{_esc(edit_href)}">{_esc(cid)}</a>'
                f'<span class="sub">{_esc(c["year"])} · {_esc(c.get("duration_group") or "daily")}</span></td>'
                f'<td>{tier_badge(c["tier"])} <span class="mono">#{c["number"]}</span>'
                f'<span class="sub">{category_badge(c.get("category"))} {status_badge(c.get("lifecycle_state") or "active")}'
                f'{(" · " + _esc(special_note)) if special_note else ""}</span></td>'
                f'<td><b>{_esc(c["title"])}</b>'
                f'<span class="sub">{_esc((c.get("description") or "")[:95])}</span></td>'
                f'<td>{_esc(c["goal_kind"])} <b>{_esc(c["goal_amount"])}</b>'
                f'<span class="sub">{_esc(c.get("media_filter") or "any")}</span></td>'
                f'<td class="mono"><b>{pts}</b> pts<span class="sub">{pts_sub}</span></td>'
                f'<td class="mono">{stats["active"]} act / {stats["completed"]} done</td>'
                f'<td>{verify_badge(c.get("verify"))}</td>'
                f'<td><div class="row-actions"><a class="btn tiny" href="{_esc(edit_href)}">Edit</a></div></td>'
                f"</tr>"
            )

        year_chips = "".join(chip("year", y, y) for y in years)
        tier_chips = "".join(chip("tier", t, t.replace("_", " ")) for t in TIERS)
        verify_chips = chip("verify", "tadoku", "Tadoku") + chip("verify", "honor", "Honor")
        cat_chips = chip("category", "ota", "Ota") + chip("category", "physical", "Physical")
        dur_chips = "".join(
            chip("duration", d, d.title())
            for d in ("daily", "weekly", "monthly", "yearly", "special")
            if any(c.get("duration_group") == d for c in items)
        )
        state_chips = "".join(chip("state", v, v.title()) for v in ("active", "retired", "all"))

        has_any_filter = bool(yf or tf or vf or df or cf or needle or sf != "active")
        empty = (
            '<div class="empty">No challenges match these filters.'
            '<div class="actions"><a class="btn secondary" href="/challenges">Clear filters</a></div></div>'
            if items and not filtered
            else (
                '<div class="empty">No challenges yet.'
                '<div class="actions"><span class="muted">Seed from YAML below, or add one.</span></div></div>'
                if not items
                else '<div class="empty">Empty.</div>'
            )
        )

        sd = seed_draft or {}
        seed_path_val = sd.get("path") if "path" in sd else get_settings().challenge_catalog
        clear_q_href = url_with("/challenges", **{k: v for k, v in base_filters.items() if k != "q"})
        body = f"""
        {_flash_html(saved="Saved." if saved else "", err=err)}
        <div class="filter-panel">
          <form class="search-row compact" method="get" action="/challenges">
            <input type="hidden" name="year" value="{_esc(yf)}"/>
            <input type="hidden" name="tier" value="{_esc(tf)}"/>
            <input type="hidden" name="verify" value="{_esc(vf)}"/>
            <input type="hidden" name="duration" value="{_esc(df)}"/>
            <input type="hidden" name="category" value="{_esc(cf)}"/>
            <input type="hidden" name="state" value="{_esc(sf)}"/>
            <input type="hidden" name="sort" value="{_esc(sort_key)}"/>
            <div class="grow field">
              <label for="q">Search</label>
              <input type="search" name="q" id="q" value="{_esc(needle)}"
                placeholder="ID, title, description, media filter…" spellcheck="false" autocomplete="off"/>
            </div>
            <div><button type="submit">Search</button></div>
            {f'<div><a class="btn secondary" href="{_esc(clear_q_href)}">Clear</a></div>' if needle else ''}
            {f'<div><a class="btn secondary" href="/challenges">Reset all</a></div>' if has_any_filter else ''}
          </form>
          <div class="filter-groups">
            <div class="filter-group"><span class="filter-lbl">Lifecycle</span>{state_chips}</div>
            <div class="filter-group"><span class="filter-lbl">Year</span>{year_chips or '<span class="muted">—</span>'}</div>
            <div class="filter-group"><span class="filter-lbl">Tier</span>{tier_chips}</div>
            <div class="filter-group"><span class="filter-lbl">Category</span>{cat_chips}</div>
            <div class="filter-group"><span class="filter-lbl">Verify</span>{verify_chips}</div>
            {f'<div class="filter-group"><span class="filter-lbl">Duration</span>{dur_chips}</div>' if dur_chips else ''}
          </div>
        </div>
        <div class="kpi-strip">
          <span class="kpi">Showing <b>{len(filtered)}</b></span>
          <span class="kpi">Total catalog <b>{len(items)}</b></span>
          <span class="pill">/ focuses search</span>
        </div>
        {table_card(
            [],
            "".join(rows),
            empty,
            raw_headers=ch_headers,
        )}
        <details class="block"{" open" if open_add else ""}>
          <summary>Add challenge</summary>
          <div class="block-body">
            <form method="post" action="/challenges/save">
              {_challenge_form_fields(add_draft, id_prefix="ch-add")}
              <div class="actions"><button type="submit">Preview definition and roster effects</button></div>
            </form>
          </div>
        </details>
        <details class="block"{" open" if open_seed else ""}>
          <summary>Merge catalog YAML</summary>
          <div class="block-body">
            <p class="muted mb-md">Preview before merging (upsert-only mode). Omitted entries and history remain unchanged. Override and lifecycle changes require their dedicated workflows. Use a source inside the <code>challenges/</code> directory, or paste YAML below.</p>
            <form method="post" action="/challenges/seed">
              <input type="hidden" name="replace" value="0"/>
              <div class="grid">
                {field_wrap(
                    "seed-path", "Catalog file path",
                    f'<input id="seed-path" name="path" value="{_esc(seed_path_val)}" spellcheck="false"/>',
                    help_text="Ignored if YAML is pasted below.",
                    span2=True,
                )}
                {field_wrap(
                    "seed-yaml", "Or paste catalog YAML",
                    f'<textarea id="seed-yaml" class="tall" name="catalog_yaml" rows="6" placeholder="year: 2026&#10;challenges: ...">{_esc(sd.get("catalog_yaml") or "")}</textarea>',
                    span2=True,
                )}
                {field_wrap(
                    "seed-reason", "Audit reason",
                    f'<textarea id="seed-reason" name="reason" required maxlength="2000">{_esc(sd.get("reason") or "")}</textarea>',
                    span2=True,
                )}
              </div>
              <div class="actions">
                <button type="submit">Preview catalog merge and roster effects</button>
              </div>
            </form>
          </div>
        </details>
        """
        return _page("Challenges", body, "/challenges", bot=_bot(), status=status)

    @app.get("/challenges", response_class=HTMLResponse)
    def challenges_page(
        year: str = "",
        tier: str = "",
        verify: str = "",
        duration: str = "",
        category: str = "",
        state: str = "active",
        q: str = "",
        sort: str = "default",
        saved: str = "",
        _: None = Depends(_auth),
    ):
        return render_challenges(
            year=year,
            tier=tier,
            verify=verify,
            duration=duration,
            category=category,
            state=state,
            q=q,
            sort=sort,
            saved=saved,
        )

    @app.post("/challenges/seed")
    def challenges_seed(
        path: str = Form(""),
        replace: str = Form("0"),
        catalog_yaml: str = Form(""),
        reason: str = Form(""),
        _: None = Depends(_auth),
    ):
        from app.services import catalog_import
        from app.web.lifecycle import _reason

        seed_draft = {"path": path, "catalog_yaml": catalog_yaml, "reason": reason}
        try:
            if replace != "0":
                raise HTTPException(
                    400,
                    "Replacement imports are disabled. Merge the catalog and retire editions explicitly.",
                )
            clean_reason = _reason({"reason": reason})
            content: str | bytes = catalog_yaml
            if not content.strip():
                root = Path(__file__).resolve().parents[2] / "challenges"
                try:
                    source = Path(path).resolve()
                    if not source.is_relative_to(root.resolve()) or source.suffix.lower() not in (".yaml", ".yml"):
                        raise ValueError(
                            "Catalog source must be a YAML file inside the challenges directory; paste external catalogs instead"
                        )
                    with source.open("rb") as stream:
                        content = stream.read(catalog_import.MAX_BYTES + 1)
                except (OSError, ValueError) as exc:
                    raise HTTPException(
                        400,
                        "Choose a readable YAML file inside the challenges directory, or paste YAML",
                    ) from exc
            try:
                data = catalog_import.parse_yaml(content)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            return app.state.preview_catalog_import(data, clean_reason)
        except HTTPException as exc:
            if exc.status_code == 400:
                return render_challenges(
                    err=str(exc.detail),
                    seed_draft=seed_draft,
                    open_seed=True,
                    status=400,
                )
            raise

    def render_challenge_one(
        cid: str,
        *,
        saved: str = "",
        err: str = "",
        draft: dict | None = None,
        lifecycle_err: str = "",
        lifecycle_draft: dict | None = None,
        year: str = "",
        tier: str = "",
        verify: str = "",
        duration: str = "",
        category: str = "",
        state: str = "",
        q: str = "",
        sort: str = "",
        status: int = 200,
    ):
        from app.web.lifecycle import challenge_panel

        c = get_challenge(cid)
        if not c:
            raise HTTPException(404)
        counts = att_svc.attempt_status_counts_for_challenge(cid)
        n_active = counts.get("active", 0) + counts.get("scheduled", 0)
        back_href = url_with(
            "/challenges",
            year=year or None,
            tier=tier or None,
            verify=verify or None,
            duration=duration or None,
            category=category or None,
            state=state if state and state != "active" else None,
            q=(q or "").strip() or None,
            sort=sort if sort and sort != "default" else None,
        )
        form_data = {**c, **(draft or {}), "_is_edit": True}
        with db_session() as conn:
            eff_pts = scoring_svc.reward_points(conn, c)
        subtitle_html = (
            f'<span class="mono">{_esc(c["id"])}</span> · year {_esc(c.get("year"))}'
            f' · #{_esc(c.get("number"))}'
            + (f" · {_esc(special_points_note(c))}" if special_points_note(c) else "")
        )
        badges = (
            tier_badge(c.get("tier"))
            + " "
            + verify_badge(c.get("verify") or "tadoku")
            + " "
            + category_badge(c.get("category"))
            + " "
            + status_badge(c.get("lifecycle_state") or "active")
        )
        attempts_href = url_with("/", q=cid)
        body = f"""
        {_flash_html(saved="Saved." if saved else "", err=err)}
        <div class="kpi-strip">
          <span class="kpi">Effective points <b>{eff_pts}</b></span>
          <span class="kpi">Attempts <b>{counts.get('total', 0)}</b></span>
          <span class="kpi">Active <b>{n_active}</b></span>
          <span class="kpi">Completed <b>{counts.get('completed', 0)}</b></span>
          <a class="btn tiny" href="{_esc(attempts_href)}">View attempts</a>
        </div>
        <div class="card">
          <h2>Definition</h2>
          <form method="post" action="/challenges/save">
            <input type="hidden" name="f_year" value="{_esc(year)}"/>
            <input type="hidden" name="f_tier" value="{_esc(tier)}"/>
            <input type="hidden" name="f_verify" value="{_esc(verify)}"/>
            <input type="hidden" name="f_duration" value="{_esc(duration)}"/>
            <input type="hidden" name="f_category" value="{_esc(category)}"/>
            <input type="hidden" name="f_state" value="{_esc(state)}"/>
            <input type="hidden" name="f_q" value="{_esc(q)}"/>
            <input type="hidden" name="f_sort" value="{_esc(sort)}"/>
            {_challenge_form_fields(form_data, id_prefix="ch-edit")}
            <div class="actions">
              <button type="submit">Preview definition and roster effects</button>
              <a class="btn secondary" href="{_esc(back_href)}">Back</a>
            </div>
          </form>
        </div>
        {challenge_panel(c, err=lifecycle_err, draft=lifecycle_draft)}
        """
        return _page(
            c["title"],
            body,
            "/challenges",
            title_badges=badges,
            subtitle_html=subtitle_html,
            breadcrumbs=[("Challenges", back_href), (c["title"], "")],
            bot=_bot(),
            status=status,
        )

    app.state.render_challenge_one = render_challenge_one

    @app.post("/challenges/save")
    def challenges_save(
        id: str = Form(...),
        year: int = Form(...),
        tier: str = Form(...),
        number: int = Form(...),
        title: str = Form(...),
        param_label: str = Form(""),
        verify: str = Form("tadoku"),
        time_limit_hours: float = Form(24),
        allows_concurrent: str = Form("false"),
        goal_kind: str = Form(...),
        goal_amount: float = Form(...),
        media_filter: str = Form("any"),
        description: str = Form(""),
        points: str = Form(""),
        category: str = Form("ota"),
        duration_group: str = Form("daily"),
        repeat_policy: str = Form("once_ever"),
        identity_id: str = Form(""),
        available_from: str = Form(""),
        available_until: str = Form(""),
        reason: str = Form(""),
        f_year: str = Form(""),
        f_tier: str = Form(""),
        f_verify: str = Form(""),
        f_duration: str = Form(""),
        f_category: str = Form(""),
        f_state: str = Form(""),
        f_q: str = Form(""),
        f_sort: str = Form(""),
        _: None = Depends(_auth),
    ):
        from app.web.lifecycle import DURATIONS, REPEATS, _instant, _number, _reason

        existing = get_challenge(id)
        draft = {
            "id": id,
            "year": year,
            "tier": tier,
            "number": number,
            "title": title,
            "param_label": param_label,
            "verify": verify,
            "time_limit_hours": time_limit_hours,
            "allows_concurrent": allows_concurrent,
            "goal_kind": goal_kind,
            "goal_amount": goal_amount,
            "media_filter": media_filter,
            "description": description,
            "points": points,
            "category": category,
            "duration_group": duration_group,
            "repeat_policy": repeat_policy,
            "identity_id": identity_id,
            "available_from": available_from,
            "available_until": available_until,
            "reason": reason,
            "_is_edit": bool(existing),
        }
        try:
            _reason({"reason": reason})
            if duration_group not in DURATIONS or repeat_policy not in REPEATS:
                raise HTTPException(400, "Invalid duration or repeat policy.")
            if duration_group == "daily" and not 0 < time_limit_hours <= 24:
                raise HTTPException(400, "Daily windows must be positive and at most 24 hours.")
            if (tier == "special") != (duration_group == "special"):
                raise HTTPException(400, "Special challenges must retain the Special duration group.")
            start = _instant(available_from, "availability start")
            end = _instant(available_until, "availability end")
            if start and end and start >= end:
                raise HTTPException(400, "Availability end must follow its start.")
            if existing and (str(existing.get("points") if existing.get("points") is not None else "") != points.strip()):
                raise HTTPException(400, "Use the scoring preview to change or clear an existing override.")
            if points.strip():
                _number(points, "Points override", integer=True)
            data = {
                "id": id,
                "year": year,
                "tier": tier,
                "number": number,
                "title": title,
                "param_label": param_label or None,
                "verify": verify,
                "time_limit_hours": time_limit_hours,
                "allows_concurrent": allows_concurrent,
                "goal_kind": goal_kind,
                "goal_amount": goal_amount,
                "media_filter": media_filter,
                "description": description,
                "points": points.strip() or None,
                "category": category,
                "duration_group": duration_group,
                "repeat_policy": repeat_policy,
                "identity_id": identity_id.strip() or None,
                "available_from": start,
                "available_until": end,
                "actor": f"web:{get_settings().ui_username or 'admin'}",
                "source": "web",
                "reason": reason.strip(),
            }
            edit_back = (
                url_with(
                    f"/challenges/{url_path(id)}",
                    year=f_year or None,
                    tier=f_tier or None,
                    verify=f_verify or None,
                    duration=f_duration or None,
                    category=f_category or None,
                    state=f_state if f_state and f_state != "active" else None,
                    q=(f_q or "").strip() or None,
                    sort=f_sort if f_sort and f_sort != "default" else None,
                )
                if existing
                else "/challenges"
            )
            return app.state.preview_catalog_definition(data, reason.strip(), back_url=edit_back)
        except HTTPException as exc:
            if exc.status_code == 400:
                if existing:
                    return render_challenge_one(
                        id,
                        err=str(exc.detail),
                        draft=draft,
                        year=f_year,
                        tier=f_tier,
                        verify=f_verify,
                        duration=f_duration,
                        category=f_category,
                        state=f_state,
                        q=f_q,
                        sort=f_sort,
                        status=400,
                    )
                return render_challenges(err=str(exc.detail), add_draft=draft, open_add=True, status=400)
            raise

    @app.get("/challenges/{cid}", response_class=HTMLResponse)
    def challenge_one(
        cid: str,
        saved: str = "",
        year: str = "",
        tier: str = "",
        verify: str = "",
        duration: str = "",
        category: str = "",
        state: str = "",
        q: str = "",
        sort: str = "",
        _: None = Depends(_auth),
    ):
        return render_challenge_one(
            cid,
            saved=saved,
            year=year,
            tier=tier,
            verify=verify,
            duration=duration,
            category=category,
            state=state,
            q=q,
            sort=sort,
        )

    @app.post("/challenges/{cid}/delete")
    def challenge_delete(cid: str, _: None = Depends(_auth)):
        raise HTTPException(
            409,
            "Hard deletion is disabled. Open the challenge and preview an audited retirement.",
        )

    # ------------------------------------------------------------------
    # Users
    # ------------------------------------------------------------------
    @app.get("/users", response_class=HTMLResponse)
    def users_page(
        filter: str = "all",
        q: str = "",
        sort: str = "recent",
        page: int = 1,
        saved: str = "",
        _: None = Depends(_auth),
    ):
        filt = (filter or "all").strip().lower()
        if filt not in ("all", "linked", "unlinked", "active"):
            filt = "all"
        sort_key = (sort or "recent").strip().lower()
        if sort_key not in ("recent", "active", "completed", "name"):
            sort_key = "recent"
        needle = (q or "").strip()
        try:
            page_n = max(1, int(page))
        except (TypeError, ValueError):
            page_n = 1
        limit = PAGE_SIZE_DEFAULT

        total_matched = att_svc.count_users(q=needle or None, filt=None if filt == "all" else filt)
        pages = max(1, (total_matched + limit - 1) // limit) if total_matched else 1
        page_n = min(page_n, pages)
        offset = (page_n - 1) * limit
        rows = att_svc.list_users(
            q=needle or None,
            filt=None if filt == "all" else filt,
            limit=limit,
            offset=offset,
            sort=sort_key,
        )
        fcounts = att_svc.user_filter_counts()
        ctx_qs = {
            "filter": None if filt == "all" else filt,
            "q": needle or None,
            "sort": None if sort_key == "recent" else sort_key,
            "page": page_n if page_n > 1 else None,
        }

        tr = []
        for u in rows:
            linked = bool(u.get("tadoku_user_id"))
            badge = status_badge("linked") if linked else status_badge("unlinked")
            active_n = int(u.get("active_n") or 0)
            comp_n = int(u.get("completed_n") or 0)
            hot = ' class="row-hot"' if active_n else ""
            u_href = url_with(f"/users/{url_path(u['discord_id'])}", **ctx_qs)
            tr.append(
                f"<tr{hot}>"
                f'<td><a href="{_esc(u_href)}"><b>{_esc(u.get("display_name") or "—")}</b></a></td>'
                f'<td class="mono">{_esc(u["discord_id"])}</td>'
                f'<td>{badge}<span class="sub mono">{_esc(u.get("tadoku_user_id") or "—")}</span></td>'
                f'<td>{_esc(u.get("tadoku_name") or "—")}</td>'
                f'<td class="mono">{active_n}</td>'
                f'<td class="mono">{comp_n}</td>'
                f'<td><div class="row-actions"><a class="btn tiny" href="{_esc(u_href)}">Edit</a></div></td>'
                f"</tr>"
            )

        clear_href = url_with("/users", filter=None if filt == "all" else filt, sort=None if sort_key == "recent" else sort_key)
        empty = (
            f'<div class="empty">No users match <b>{_esc(needle)}</b>.'
            f'<div class="actions"><a class="btn secondary" href="{_esc(clear_href)}">Clear search</a></div></div>'
            if needle
            else (
                '<div class="empty">No users match this filter.'
                '<div class="actions"><a class="btn secondary" href="/users">Show all users</a></div></div>'
                if filt != "all"
                else '<div class="empty">No users yet.<div class="muted">Users appear when they start a challenge or link Tadoku.</div></div>'
            )
        )
        chips = (
            filter_chip(url_with("/users", q=needle or None, sort=None if sort_key == "recent" else sort_key), "All", filt == "all", count=fcounts["total"])
            + filter_chip(url_with("/users", filter="linked", q=needle or None, sort=None if sort_key == "recent" else sort_key), "Linked", filt == "linked", count=fcounts["linked"])
            + filter_chip(url_with("/users", filter="unlinked", q=needle or None, sort=None if sort_key == "recent" else sort_key), "Unlinked", filt == "unlinked", count=fcounts["unlinked"])
            + filter_chip(url_with("/users", filter="active", q=needle or None, sort=None if sort_key == "recent" else sort_key), "Has active", filt == "active", count=fcounts["active"])
        )
        pager = pager_html(
            "/users",
            page_n,
            pages,
            total_matched,
            query_params={
                "filter": None if filt == "all" else filt,
                "q": needle or None,
                "sort": None if sort_key == "recent" else sort_key,
            },
            noun="users",
        )
        user_headers = [
            sort_header("Name", url_with("/users", filter=None if filt == "all" else filt, q=needle or None, sort="name"), sort_key == "name"),
            "Discord",
            "Tadoku",
            "Tadoku name",
            sort_header("Active", url_with("/users", filter=None if filt == "all" else filt, q=needle or None, sort="active"), sort_key == "active"),
            sort_header("Completed", url_with("/users", filter=None if filt == "all" else filt, q=needle or None, sort="completed"), sort_key == "completed"),
            "",
        ]
        body = f"""
        {_flash_html(saved="Saved." if saved else "")}
        <form class="search-row" method="get" action="/users">
          <input type="hidden" name="filter" value="{_esc(filt)}"/>
          <input type="hidden" name="sort" value="{_esc(sort_key)}"/>
          <div class="grow field">
            <label for="q">Search</label>
            <input type="search" name="q" id="q" value="{_esc(needle)}"
              placeholder="Name, Discord id, Tadoku…" spellcheck="false" autocomplete="off"/>
          </div>
          <div><button type="submit">Search</button></div>
          {f'<div><a class="btn secondary" href="{_esc(clear_href)}">Clear</a></div>' if needle else ''}
        </form>
        <div class="filters">{chips}</div>
        <div class="kpi-strip">
          <span class="kpi">Showing <b>{len(rows)}</b></span>
          <span class="kpi">Matched <b>{total_matched}</b></span>
          <span class="pill">/ focuses search</span>
        </div>
        {table_card(
            [],
            "".join(tr),
            empty,
            raw_headers=user_headers,
        )}
        {pager}
        """
        return _page("Users", body, "/users", bot=_bot())

    def render_user_edit(
        discord_id: str,
        *,
        saved: str = "",
        unlinked: str = "",
        err: str = "",
        draft: dict | None = None,
        filter: str = "all",
        q: str = "",
        page: int = 1,
        status: int = 200,
    ):
        u = att_svc.get_user(discord_id) or {
            "discord_id": discord_id,
            "display_name": "",
            "tadoku_user_id": "",
            "tadoku_name": "",
        }
        d = draft or {}
        recent = att_svc.list_attempts(discord_id=discord_id, limit=20)
        counts = att_svc.attempt_status_counts(discord_id=discord_id)
        n_active = counts.get("active", 0) + counts.get("scheduled", 0)
        linked = bool(u.get("tadoku_user_id"))
        display = u.get("display_name") or discord_id
        badges = (status_badge("active", f"{n_active} active") + " " if n_active else "") + (
            status_badge("linked") if linked else status_badge("unlinked", "not linked")
        )
        back_href = url_with(
            "/users",
            filter=None if (filter or "all") == "all" else filter,
            q=(q or "").strip() or None,
            page=page if page > 1 else None,
        )
        tr = []
        for a in recent:
            content = _content_cell(a)
            st = (a.get("status") or "").lower()
            hot = ' class="row-hot"' if st in ("active", "scheduled") else ""
            aid = int(a["id"])
            chal_href = f"/challenges/{url_path(a['challenge_id'])}"
            tr.append(
                f"<tr{hot}>"
                f'<td class="mono"><a href="/attempts/{aid}">#{aid}</a></td>'
                f'<td><a href="{_esc(chal_href)}">{tier_badge(a["tier"])} #{a["number"]}</a>'
                f'<span class="sub">{_esc(a["title"])}</span></td>'
                f"<td>{content}</td>"
                f"<td>{status_badge(a['status'])}</td>"
                f'<td class="muted">{_attempt_when_cell(a)}</td>'
                f'<td><div class="row-actions"><a class="btn tiny" href="/attempts/{aid}">Edit</a></div></td>'
                f"</tr>"
            )
        flash = _flash_html(
            saved="Tadoku unlinked." if unlinked else ("Saved." if saved else ""),
            err=err,
        )
        had_link = "1" if linked else "0"
        achievements = ach_svc.for_user(discord_id)
        achievement_rows = "".join(
            f'<tr><td><a href="/achievements/{url_path(item["id"])}">{_esc(item["title"])}</a></td>'
            f'<td>{_esc(_human_when(item["unlocked_at"])) if item["unlocked_at"] else "Date unavailable"}</td>'
            f'<td><a href="/attempts/{int(item["source_attempt_id"])}">Attempt #{int(item["source_attempt_id"])}</a></td></tr>'
            for item in achievements
            if item["earned"]
        )
        disp_val = d["display_name"] if "display_name" in d else (u.get("display_name") or "")
        tname_val = d["tadoku_name"] if "tadoku_name" in d else (u.get("tadoku_name") or "")
        tid_val = d["tadoku_user_id"] if "tadoku_user_id" in d else (u.get("tadoku_user_id") or "")
        all_att_href = url_with("/", q=discord_id)
        body = f"""
        {flash}
        <div class="kpi-strip">
          <span class="kpi">Attempts <b>{counts.get('total', 0)}</b></span>
          <span class="kpi">Active <b>{n_active}</b></span>
          <span class="kpi">Completed <b>{counts.get('completed', 0)}</b></span>
          <a class="btn tiny" href="{_esc(all_att_href)}">All attempts</a>
        </div>
        <div class="card">
          <h2>Profile &amp; Tadoku link</h2>
          <form method="post" action="/users/{url_path(discord_id)}" id="user-form" data-had-link="{had_link}">
            <input type="hidden" name="filter" value="{_esc(filter)}"/>
            <input type="hidden" name="q" value="{_esc(q)}"/>
            <input type="hidden" name="page" value="{int(page)}"/>
            <div class="grid">
              {field_wrap(
                  "user-discord-id", "Discord ID",
                  f'<input id="user-discord-id" value="{_esc(discord_id)}" readonly spellcheck="false" translate="no"/>',
              )}
              {field_wrap(
                  "user-display-name", "Display name",
                  f'<input id="user-display-name" name="display_name" value="{_esc(disp_val)}"/>',
              )}
              {field_wrap(
                  "user-tadoku-name", "Tadoku name",
                  f'<input id="user-tadoku-name" name="tadoku_name" value="{_esc(tname_val)}"/>',
              )}
              {field_wrap(
                  "tadoku_user_id", "Tadoku user ID",
                  f'<input name="tadoku_user_id" id="tadoku_user_id" value="{_esc(tid_val)}" spellcheck="false" autocomplete="off"/>',
                  help_text="Clear this field and save to unlink Tadoku.",
                  invalid=bool(err),
                  span2=True,
              )}
            </div>
            <div class="actions">
              <button type="submit">Save</button>
              <a class="btn secondary" href="{_esc(back_href)}">Back</a>
            </div>
          </form>
        </div>
        {table_card(
            ["Achievement", "Unlocked (UTC)", "Evidence"],
            achievement_rows,
            '<div class="empty">No achievements earned yet.</div>',
            title="Achievements",
        )}
        {table_card(
            ["ID", "Challenge", "Content", "Status", "When", ""],
            "".join(tr),
            '<div class="empty">No attempts yet.</div>',
            title="Recent attempts",
        )}
        {USER_FORM_JS_TAG}
        """
        return _page(
            display,
            body,
            "/users",
            title_badges=badges,
            subtitle_html=f'<span class="mono" translate="no">{_esc(discord_id)}</span>',
            breadcrumbs=[("Users", back_href), (display, "")],
            bot=_bot(),
            status=status,
        )

    @app.get("/users/{discord_id}", response_class=HTMLResponse)
    def user_edit(
        discord_id: str,
        saved: str = "",
        unlinked: str = "",
        filter: str = "all",
        q: str = "",
        page: int = 1,
        _: None = Depends(_auth),
    ):
        return render_user_edit(
            discord_id, saved=saved, unlinked=unlinked, filter=filter, q=q, page=page
        )

    @app.post("/users/{discord_id}")
    def user_save(
        discord_id: str,
        display_name: str = Form(""),
        tadoku_user_id: str = Form(""),
        tadoku_name: str = Form(""),
        filter: str = Form("all"),
        q: str = Form(""),
        page: int = Form(1),
        _: None = Depends(_auth),
    ):
        prev = att_svc.get_user(discord_id) or {}
        had = bool(prev.get("tadoku_user_id"))
        cleared = not (tadoku_user_id or "").strip()
        if tadoku_user_id.strip():
            try:
                clean_tid = validate_path_id(tadoku_user_id, "Tadoku user ID")
            except ValueError as exc:
                return render_user_edit(
                    discord_id,
                    err=str(exc),
                    draft={
                        "display_name": display_name,
                        "tadoku_user_id": tadoku_user_id,
                        "tadoku_name": tadoku_name,
                    },
                    filter=filter,
                    q=q,
                    page=page,
                    status=400,
                )
            att_svc.ensure_user(discord_id, display_name or None)
            att_svc.link_tadoku(discord_id, clean_tid, tadoku_name or None)
        else:
            att_svc.ensure_user(discord_id, display_name or None)
            with db_session() as conn:
                conn.execute(
                    "UPDATE users SET tadoku_user_id=NULL, tadoku_name=?, display_name=? "
                    "WHERE discord_id=?",
                    (tadoku_name or None, display_name or None, discord_id),
                )
        dest = url_with(
            f"/users/{url_path(discord_id)}",
            saved="1",
            unlinked="1" if (had and cleared) else None,
            filter=None if (filter or "all") == "all" else filter,
            q=(q or "").strip() or None,
            page=page if int(page or 1) > 1 else None,
        )
        return RedirectResponse(dest, status_code=303)

    # ------------------------------------------------------------------
    # Settings & Backups
    # ------------------------------------------------------------------
    def render_settings(
        *,
        saved: str = "",
        err: str = "",
        draft: dict | None = None,
        invalid_field: str = "",
        status: int = 200,
    ):
        from app.config import fracs_to_str
        from app.services import db_backup as bak_svc

        settings = get_settings()
        with db_session() as conn:
            dbmap = get_all_settings(conn)
        rt = merge_runtime(settings, dbmap)
        d = draft or {}

        def val(key: str, default: object) -> str:
            return str(d[key]) if key in d else str(default)

        def bval(key: str, default: bool) -> bool:
            if key in d:
                return str(d[key]).strip().lower() in ("1", "true", "yes", "on")
            return bool(default)

        roles_json = val(
            "reward_roles_json",
            dbmap.get("reward_roles_json") or json.dumps(settings.reward_roles_map(), indent=2),
        )
        hk = val("highlight_kinds", ",".join(rt.get("highlight_kinds") or ()))

        def section(title: str, inner: str, open_: bool = True) -> str:
            op = " open" if open_ else ""
            return (
                f'<details class="block"{op}><summary>{_esc(title)}</summary>'
                f'<div class="block-body">{inner}</div></details>'
            )

        core = f"""
            <div class="grid">
              {field_wrap(
                  "set-contest-id", "Tadoku contest ID",
                  f'<input id="set-contest-id" name="tadoku_contest_id" value="{_esc(val("tadoku_contest_id", rt["tadoku_contest_id"]))}" spellcheck="false" autocomplete="off"/>',
                  invalid=invalid_field == "tadoku_contest_id",
              )}
              {field_wrap(
                  "set-api-base", "Tadoku API base",
                  f'<input id="set-api-base" name="tadoku_api_base" value="{_esc(val("tadoku_api_base", rt["tadoku_api_base"]))}" spellcheck="false" autocomplete="off"/>',
                  invalid=invalid_field == "tadoku_api_base",
              )}
              {field_wrap(
                  "set-ann-ch", "Highlights channel",
                  f'<input id="set-ann-ch" name="announce_channel_id" value="{_esc(val("announce_channel_id", rt["announce_channel_id"]))}" spellcheck="false" autocomplete="off"/>',
              )}
              {field_wrap(
                  "set-log-ch", "Log channel",
                  f'<input id="set-log-ch" name="announce_secondary_channel_id" value="{_esc(val("announce_secondary_channel_id", rt.get("announce_secondary_channel_id") or ""))}" spellcheck="false" autocomplete="off"/>',
              )}
              {field_wrap(
                  "set-guild-id", "Guild ID",
                  f'<input id="set-guild-id" name="guild_id" value="{_esc(val("guild_id", rt["guild_id"]))}" spellcheck="false" autocomplete="off"/>',
              )}
              {field_wrap(
                  "set-admin-roles", "Admin role IDs",
                  f'<input id="set-admin-roles" name="admin_role_ids" value="{_esc(val("admin_role_ids", ",".join(rt["admin_role_ids"])))}" spellcheck="false" autocomplete="off"/>',
                  span2=True,
              )}
              <div class="span-2">
                {_bool_check("allow_reattempt", bval("allow_reattempt", rt["allow_reattempt"]), "Allow re-attempt")}
                {_bool_check("allow_honor_override", bval("allow_honor_override", rt.get("allow_honor_override", True)), "Allow honor override", "/challenge failoverride when Tadoku fails.")}
              </div>
              {field_wrap(
                  "set-ppv", "Pages / volume",
                  f'<input id="set-ppv" name="pages_per_volume" value="{_esc(val("pages_per_volume", rt["pages_per_volume"]))}"/>',
              )}
              {field_wrap(
                  "set-epm", "Minutes / episode",
                  f'<input id="set-epm" name="episode_minutes" value="{_esc(val("episode_minutes", rt["episode_minutes"]))}"/>',
              )}
              {field_wrap(
                  "set-roles-json", "Reward roles JSON",
                  f'<textarea id="set-roles-json" class="tall" name="reward_roles_json" spellcheck="false">{_esc(roles_json)}</textarea>',
                  invalid=invalid_field == "reward_roles_json",
                  span2=True,
              )}
            </div>
        """
        status_sec = f"""
            <div class="grid">
              <div class="span-2">
                {_bool_check("status_updates_enabled", bval("status_updates_enabled", rt.get("status_updates_enabled", True)), "Discord status cards (Tadoku poll always runs)")}
                {_bool_check("status_auto_complete", bval("status_auto_complete", rt.get("status_auto_complete", True)), "Auto-complete on goal")}
                {_bool_check("status_time_milestones", bval("status_time_milestones", rt.get("status_time_milestones", True)), "Time milestones")}
                {_bool_check("status_goal_milestones", bval("status_goal_milestones", rt.get("status_goal_milestones", True)), "Goal milestones")}
                {_bool_check("status_final_hour_public", bval("status_final_hour_public", rt.get("status_final_hour_public", True)), "Final stretch public card")}
                {_bool_check("status_final_hour_dm", bval("status_final_hour_dm", rt.get("status_final_hour_dm", True)), "Final stretch private DM/thread")}
              </div>
              {field_wrap(
                  "set-tfl", "Time fracs (long window) %",
                  f'<input id="set-tfl" name="status_time_fracs_long" value="{_esc(val("status_time_fracs_long", fracs_to_str(rt.get("status_time_fracs_long") or (0.25, 0.5, 0.75))))}" placeholder="25,50,75…"/>',
              )}
              {field_wrap(
                  "set-tfs", "Time fracs (short window) %",
                  f'<input id="set-tfs" name="status_time_fracs_short" value="{_esc(val("status_time_fracs_short", fracs_to_str(rt.get("status_time_fracs_short") or (0.5,))))}" placeholder="50…"/>',
              )}
              {field_wrap(
                  "set-gf", "Goal fracs %",
                  f'<input id="set-gf" name="status_goal_fracs" value="{_esc(val("status_goal_fracs", fracs_to_str(rt.get("status_goal_fracs") or (0.25, 0.5, 0.75))))}" placeholder="25,50,75…"/>',
              )}
              {field_wrap(
                  "set-lwd", "Long window days",
                  f'<input id="set-lwd" name="status_long_window_days" value="{_esc(val("status_long_window_days", rt.get("status_long_window_days", 7)))}"/>',
              )}
              {field_wrap(
                  "set-poll-m", "Poll minutes (1 active user)",
                  f'<input id="set-poll-m" name="status_poll_minutes" value="{_esc(val("status_poll_minutes", rt.get("status_poll_minutes", 2)))}"/>',
                  help_text="Scales × active Tadoku users (cap 15 min).",
              )}
              {field_wrap(
                  "set-min-int", "Min interval between posts (min)",
                  f'<input id="set-min-int" name="status_min_interval_minutes" value="{_esc(val("status_min_interval_minutes", rt.get("status_min_interval_minutes", 12)))}"/>',
              )}
              {field_wrap(
                  "set-fhm", "Final stretch minutes",
                  f'<input id="set-fhm" name="status_final_hour_minutes" value="{_esc(val("status_final_hour_minutes", rt.get("status_final_hour_minutes", 60)))}"/>',
              )}
            </div>
        """
        announce = f"""
            <p class="muted mb-sm">Failed confirm posts default <strong>off</strong> (mistaken /confirm).</p>
            <div class="grid">
              <div class="span-2">
                {_bool_check("announce_start", bval("announce_start", rt.get("announce_start", True)), "start")}
                {_bool_check("announce_scheduled", bval("announce_scheduled", rt.get("announce_scheduled", True)), "scheduled")}
                {_bool_check("announce_status", bval("announce_status", rt.get("announce_status", False)), "status")}
                {_bool_check("announce_complete", bval("announce_complete", rt.get("announce_complete", True)), "complete")}
                {_bool_check("announce_fail", bval("announce_fail", rt.get("announce_fail", False)), "fail (failed check)")}
                {_bool_check("announce_expired", bval("announce_expired", rt.get("announce_expired", True)), "expired")}
                {_bool_check("announce_abandon", bval("announce_abandon", rt.get("announce_abandon", True)), "abandon")}
                {_bool_check("announce_congrats", bval("announce_congrats", rt.get("announce_congrats", True)), "congrats media")}
                {_bool_check("announce_new_challenger", bval("announce_new_challenger", rt.get("announce_new_challenger", True)), "new-challenger banner")}
                {_bool_check("announce_shame", bval("announce_shame", rt.get("announce_shame", True)), "shame captions")}
              </div>
              {field_wrap(
                  "set-hk", "Highlight kinds (comma)",
                  f'<input id="set-hk" name="highlight_kinds" value="{_esc(hk)}" placeholder="start,complete,fail…" spellcheck="false"/>',
                  span2=True,
              )}
            </div>
        """
        digest = f"""
            <div class="grid">
              <div class="span-2">
                {_bool_check("monthly_digest_enabled", bval("monthly_digest_enabled", rt.get("monthly_digest_enabled", True)), "Enabled")}
              </div>
              {field_wrap(
                  "set-md-hr", "Hour (local 0–23)",
                  f'<input id="set-md-hr" name="monthly_digest_hour" value="{_esc(val("monthly_digest_hour", rt.get("monthly_digest_hour", 12)))}"/>',
              )}
              {field_wrap(
                  "set-md-tz", "Timezone (IANA or UTC±HH)",
                  f'<input id="set-md-tz" name="monthly_digest_tz" value="{_esc(val("monthly_digest_tz", rt.get("monthly_digest_tz") or ""))}" placeholder="America/New_York or UTC-5…" spellcheck="false"/>',
                  span2=True,
              )}
            </div>
        """

        bak = bak_svc.status()
        slot_rows = []
        for f in bak["files"]:
            kind = f["kind"].replace("_", " ")
            period = f.get("period") or "—"
            if f["exists"]:
                dl = f'<a class="btn tiny" href="/backup/{url_path(f["name"])}">Download</a>'
                size_cell = _esc(f["size_label"])
                if f["over_limit"]:
                    size_cell = f'<span class="inline-err">{size_cell} ⚠</span>'
            else:
                dl = '<span class="muted">—</span>'
                size_cell = "—"
            slot_rows.append(
                "<tr>"
                f"<td>{_esc(kind)}</td>"
                f'<td class="mono">{_esc(f["name"])}</td>'
                f'<td class="mono">{_esc(period)}</td>'
                f"<td>{size_cell}</td>"
                f"<td>{dl}</td>"
                "</tr>"
            )
        size_alert = ""
        if bak.get("any_over_limit") or bak["keys"].get("size_warn"):
            note = bak["keys"].get("size_warn") or (
                f"A backup exceeds the {bak['warn_label']} soft limit."
            )
            size_alert = f'<p class="err" role="alert">{_esc(note)}</p>'
        db_links = []
        for p in _list_backup_dbs():
            size_s = _fmt_bytes(p.stat().st_size)
            db_links.append(
                f'<a class="btn secondary" href="/backup/{url_path(p.name)}">'
                f'{_esc(p.name)} <span class="muted">({_esc(size_s)})</span></a>'
            )
        backup_body = (
            f'<p class="muted mb-sm">'
            f"Rolling slots (replace previous): challenges <b>daily / weekly / monthly</b>, "
            f"admin settings <b>weekly</b>. Soft size warn at <b>{_esc(bak['warn_label'])}</b>. "
            f'Dir <span class="mono">{_esc(bak["dir"])}</span>.'
            f"</p>{size_alert}"
            + table_card(
                ["Slot", "File", "Period", "Size", ""],
                "".join(slot_rows),
                '<div class="empty">No scheduled backup slots configured.</div>',
            )
            + '<p class="muted mb-sm">Live DB snapshot (on demand)</p>'
            + (
                f'<div class="actions mt-sm">{"".join(db_links)}</div>'
                if db_links
                else '<p class="muted">No live .db files found.</p>'
            )
            + '<form method="post" action="/backup/run" class="actions">'
            '<button type="submit" class="secondary">Run due backups now</button>'
            "</form>"
        )
        body = f"""
        {_flash_html(saved=("Settings saved." if saved in ("1", "true") else saved) if saved else "", err=err)}
        <form method="post" action="/settings" id="settings-form">
          {section("Core", core)}
          {section("Status / progress cards", status_sec)}
          {section("Announce cards", announce)}
          {section("Monthly digest", digest)}
          <div class="sticky-save">
            <button type="submit">Save settings</button>
            <span class="muted" id="settings-dirty" role="status" aria-live="polite" hidden>Unsaved changes</span>
          </div>
        </form>
        <div class="mt-md">
          {section("Server backup", backup_body, open_=True)}
        </div>
        {SETTINGS_FORM_JS_TAG}
        """
        return _page("Settings", body, "/settings", bot=_bot(), status=status)

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(saved: str = "", _: None = Depends(_auth)):
        return render_settings(saved=saved)

    @app.post("/settings")
    def settings_save(
        tadoku_contest_id: str = Form(""),
        tadoku_api_base: str = Form(""),
        announce_channel_id: str = Form(""),
        announce_secondary_channel_id: str = Form(""),
        guild_id: str = Form(""),
        admin_role_ids: str = Form(""),
        allow_reattempt: str = Form("false"),
        allow_honor_override: str = Form("false"),
        pages_per_volume: str = Form("180"),
        episode_minutes: str = Form("24"),
        reward_roles_json: str = Form("{}"),
        status_updates_enabled: str = Form("false"),
        status_auto_complete: str = Form("false"),
        status_time_milestones: str = Form("false"),
        status_goal_milestones: str = Form("false"),
        status_time_fracs_long: str = Form("25,50,75"),
        status_time_fracs_short: str = Form("50"),
        status_goal_fracs: str = Form("25,50,75"),
        status_long_window_days: str = Form("7"),
        status_poll_minutes: str = Form("2"),
        status_min_interval_minutes: str = Form("12"),
        status_final_hour_public: str = Form("false"),
        status_final_hour_dm: str = Form("false"),
        status_final_hour_minutes: str = Form("60"),
        announce_start: str = Form("false"),
        announce_scheduled: str = Form("false"),
        announce_status: str = Form("false"),
        announce_complete: str = Form("false"),
        announce_fail: str = Form("false"),
        announce_expired: str = Form("false"),
        announce_abandon: str = Form("false"),
        announce_congrats: str = Form("false"),
        announce_new_challenger: str = Form("false"),
        announce_shame: str = Form("false"),
        highlight_kinds: str = Form("start,complete,fail"),
        monthly_digest_enabled: str = Form("false"),
        monthly_digest_hour: str = Form("12"),
        monthly_digest_tz: str = Form(""),
        _: None = Depends(_auth),
    ):
        draft = {
            "tadoku_contest_id": tadoku_contest_id,
            "tadoku_api_base": tadoku_api_base,
            "announce_channel_id": announce_channel_id,
            "announce_secondary_channel_id": announce_secondary_channel_id,
            "guild_id": guild_id,
            "admin_role_ids": admin_role_ids,
            "allow_reattempt": allow_reattempt,
            "allow_honor_override": allow_honor_override,
            "pages_per_volume": pages_per_volume,
            "episode_minutes": episode_minutes,
            "reward_roles_json": reward_roles_json,
            "status_updates_enabled": status_updates_enabled,
            "status_auto_complete": status_auto_complete,
            "status_time_milestones": status_time_milestones,
            "status_goal_milestones": status_goal_milestones,
            "status_time_fracs_long": status_time_fracs_long,
            "status_time_fracs_short": status_time_fracs_short,
            "status_goal_fracs": status_goal_fracs,
            "status_long_window_days": status_long_window_days,
            "status_poll_minutes": status_poll_minutes,
            "status_min_interval_minutes": status_min_interval_minutes,
            "status_final_hour_public": status_final_hour_public,
            "status_final_hour_dm": status_final_hour_dm,
            "status_final_hour_minutes": status_final_hour_minutes,
            "announce_start": announce_start,
            "announce_scheduled": announce_scheduled,
            "announce_status": announce_status,
            "announce_complete": announce_complete,
            "announce_fail": announce_fail,
            "announce_expired": announce_expired,
            "announce_abandon": announce_abandon,
            "announce_congrats": announce_congrats,
            "announce_new_challenger": announce_new_challenger,
            "announce_shame": announce_shame,
            "highlight_kinds": highlight_kinds,
            "monthly_digest_enabled": monthly_digest_enabled,
            "monthly_digest_hour": monthly_digest_hour,
            "monthly_digest_tz": monthly_digest_tz,
        }

        def _req_float(
            raw: str,
            label: str,
            *,
            lo: float = 0.0,
            strict_lo: bool = True,
            hi: float | None = None,
        ) -> str:
            text = (raw or "").strip()
            try:
                val = float(text)
                if not math.isfinite(val):
                    raise ValueError
                if strict_lo and val <= lo:
                    raise ValueError
                if not strict_lo and val < lo:
                    raise ValueError
                if hi is not None and val >= hi:
                    raise ValueError
            except ValueError as exc:
                raise ValueError(f"Invalid {label}: enter a valid number.") from exc
            return text

        try:
            try:
                json.loads(reward_roles_json or "{}")
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid reward_roles_json: {exc}") from exc

            clean_api_base = tadoku_api_base.strip()
            if clean_api_base:
                clean_api_base = validate_api_base(clean_api_base)
            clean_contest_id = tadoku_contest_id.strip()
            if clean_contest_id:
                clean_contest_id = validate_path_id(clean_contest_id, "Tadoku contest ID")

            clean_pages_per_volume = _req_float(pages_per_volume, "pages_per_volume")
            clean_episode_minutes = _req_float(episode_minutes, "episode_minutes")
            clean_long_window_days = _req_float(status_long_window_days, "status_long_window_days")
            clean_poll_minutes = _req_float(status_poll_minutes, "status_poll_minutes")
            clean_min_interval = _req_float(status_min_interval_minutes, "status_min_interval_minutes", strict_lo=False)
            clean_final_hour_minutes = _req_float(status_final_hour_minutes, "status_final_hour_minutes", strict_lo=False)
            clean_digest_hour = _req_float(monthly_digest_hour, "monthly_digest_hour", lo=0.0, strict_lo=False, hi=24.0)
        except ValueError as exc:
            msg = str(exc)
            low = msg.lower()
            inv = (
                "reward_roles_json" if "reward_roles_json" in low
                else ("tadoku_api_base" if "api base" in low or "tadoku.app" in low or "https" in low
                      else ("tadoku_contest_id" if "contest" in low else ""))
            )
            return render_settings(err=msg, draft=draft, invalid_field=inv, status=400)

        def b(v: str) -> str:
            return "true" if str(v).strip().lower() in ("1", "true", "yes", "on") else "false"

        with db_session() as conn:
            set_settings(
                conn,
                {
                    "tadoku_contest_id": clean_contest_id,
                    "tadoku_api_base": clean_api_base,
                    "announce_channel_id": announce_channel_id.strip(),
                    "announce_secondary_channel_id": announce_secondary_channel_id.strip(),
                    "guild_id": guild_id.strip(),
                    "admin_role_ids": admin_role_ids.strip(),
                    "allow_reattempt": b(allow_reattempt),
                    "allow_honor_override": b(allow_honor_override),
                    "pages_per_volume": clean_pages_per_volume,
                    "episode_minutes": clean_episode_minutes,
                    "reward_roles_json": reward_roles_json.strip() or "{}",
                    "status_updates_enabled": b(status_updates_enabled),
                    "status_auto_complete": b(status_auto_complete),
                    "status_time_milestones": b(status_time_milestones),
                    "status_goal_milestones": b(status_goal_milestones),
                    "status_time_fracs_long": status_time_fracs_long.strip(),
                    "status_time_fracs_short": status_time_fracs_short.strip(),
                    "status_goal_fracs": status_goal_fracs.strip(),
                    "status_long_window_days": clean_long_window_days,
                    "status_poll_minutes": clean_poll_minutes,
                    "status_min_interval_minutes": clean_min_interval,
                    "status_final_hour_public": b(status_final_hour_public),
                    "status_final_hour_dm": b(status_final_hour_dm),
                    "status_final_hour_minutes": clean_final_hour_minutes,
                    "announce_start": b(announce_start),
                    "announce_scheduled": b(announce_scheduled),
                    "announce_status": b(announce_status),
                    "announce_complete": b(announce_complete),
                    "announce_fail": b(announce_fail),
                    "announce_expired": b(announce_expired),
                    "announce_abandon": b(announce_abandon),
                    "announce_congrats": b(announce_congrats),
                    "announce_new_challenger": b(announce_new_challenger),
                    "announce_shame": b(announce_shame),
                    "highlight_kinds": highlight_kinds.strip(),
                    "monthly_digest_enabled": b(monthly_digest_enabled),
                    "monthly_digest_hour": clean_digest_hour,
                    "monthly_digest_tz": monthly_digest_tz.strip(),
                },
            )
        return RedirectResponse("/settings?saved=1", status_code=303)

    @app.post("/backup/run")
    def backup_run_now(_: None = Depends(_auth)):
        from app.services.db_backup import run_due_backups

        result = run_due_backups()
        done = ",".join(result.get("done") or []) or "none"
        qs = _qs(saved=f"Backup run: {done}"[:80])
        return RedirectResponse(f"/settings?{qs}", status_code=303)

    @app.get("/backup/{name}")
    def backup_download(name: str, _: None = Depends(_auth)):
        src = _resolve_backup_db(name)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        # Scheduled slots are already snapshots — stream as-is.
        if src.parent.name == "backups" or src.suffix.lower() == ".json":
            media = (
                "application/json"
                if src.suffix.lower() == ".json"
                else "application/octet-stream"
            )
            return FileResponse(src, media_type=media, filename=src.name)
        fd, tmp = tempfile.mkstemp(prefix="ct-backup-", suffix=".db")
        os.close(fd)
        try:
            # Online-safe snapshot (includes WAL commits)
            src_conn = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)
            try:
                dst_conn = sqlite3.connect(tmp)
                try:
                    src_conn.backup(dst_conn)
                finally:
                    dst_conn.close()
            finally:
                src_conn.close()
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

        def _rm(p: str = tmp) -> None:
            try:
                os.unlink(p)
            except OSError:
                pass

        return FileResponse(
            tmp,
            media_type="application/octet-stream",
            filename=f"{src.stem}-{stamp}.db",
            background=BackgroundTask(_rm),
        )

    @app.get("/health")
    def health():
        bot_inst = _bot()
        ready = bool(bot_inst is not None and getattr(bot_inst, "is_ready", lambda: False)())
        return JSONResponse({"ok": ready, "discord": ready}, status_code=200 if ready else 503)

    return app


if __name__ == "__main__":
    assert _qs(filter="active", q="x") == "filter=active&q=x"
    assert _qs(filter="all") == "filter=all"
    assert "Saved" in _flash_html(saved="1")
    assert _pretty_evidence('{"a":1}').startswith("{")
    try:
        _resolve_backup_db("../etc/passwd.db")
        raise SystemExit("backup path escape")
    except HTTPException as e:
        assert e.status_code == 400
    print("web helpers ok")

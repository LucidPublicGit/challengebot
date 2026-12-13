"""Web UI/UX, accessibility, strict CSP, and workflow regression tests."""

from __future__ import annotations

import base64
import hashlib
import re
from html.parser import HTMLParser
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import db_session
from app.services import achievements as ach
from app.services import attempts
from app.web.app import create_app
from tests.helpers import cleanup_db, setup_tmp_db

_BLOCK_TAGS = {"div", "p", "ul", "ol", "table", "section", "fieldset", "form", "details"}


class _DomAudit(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids: list[str] = []
        self.label_fors: list[str | None] = []
        self.describedbys: list[str] = []
        self.inline_styles: list[str] = []
        self.inline_handlers: list[str] = []
        self.th_missing_scope: int = 0
        self.invalid_p_nesting: list[str] = []
        self._in_p = False
        self.has_header = False
        self.has_main = False
        self.has_nav_label = False

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if self._in_p and tag in _BLOCK_TAGS:
            self.invalid_p_nesting.append(f"<{tag}> inside <p>")
        if tag == "p":
            self._in_p = True
        if "id" in attr_map and attr_map["id"]:
            self.ids.append(attr_map["id"])
        if tag == "label":
            self.label_fors.append(attr_map.get("for"))
        if attr_map.get("aria-describedby"):
            self.describedbys.extend(attr_map["aria-describedby"].split())
        if tag == "th" and attr_map.get("scope") != "col":
            self.th_missing_scope += 1
        if "style" in attr_map:
            self.inline_styles.append(f"<{tag} style={attr_map['style']!r}>")
        for k in attr_map:
            if k.lower().startswith("on"):
                self.inline_handlers.append(f"<{tag} {k}=...>")
        if tag == "header":
            self.has_header = True
        if tag == "main":
            self.has_main = True
        if tag == "nav" and attr_map.get("aria-label") == "Primary":
            self.has_nav_label = True

    def handle_endtag(self, tag):
        if tag == "p":
            self._in_p = False


@pytest.fixture
def web_client():
    path = setup_tmp_db()
    settings = Settings(ui_password="ui-audit-password")
    try:
        with patch("app.web.app.get_settings", return_value=settings), patch(
            "app.web.lifecycle.get_settings", return_value=settings
        ):
            with TestClient(create_app(), headers={"Origin": "http://testserver"}) as http:
                http.auth = ("admin", "ui-audit-password")
                yield http
    finally:
        cleanup_db(path)


def _seed_attempt_with_param_only() -> int:
    attempts.ensure_user("u-ui", "UI Tester")
    with db_session() as conn:
        aid = conn.execute(
            "INSERT INTO attempts(discord_id,challenge_id,status,started_at,ends_at,param,content,verify_method) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                "u-ui",
                "easy-1",
                "active",
                "2026-02-01T10:00:00+00:00",
                "2026-02-02T10:00:00+00:00",
                "Yotsuba",
                None,
                "honor",
            ),
        ).lastrowid
    return int(aid)


def _assert_clean_page(response, *, expect_nav: bool = True):
    assert response.status_code in (200, 400, 403, 404), (response.status_code, response.text[:400])
    csp = response.headers.get("content-security-policy", "")
    assert "'unsafe-inline'" not in csp, f"CSP contains unsafe-inline: {csp}"
    for block_tag in ("script", "style"):
        for body in re.findall(rf"<{block_tag}>(.*?)</{block_tag}>", response.text, flags=re.S):
            digest = base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode("ascii")
            assert f"'sha256-{digest}'" in csp, f"Missing {block_tag} hash in CSP"

    parser = _DomAudit()
    parser.feed(response.text)
    assert not parser.inline_styles, f"Inline styles found: {parser.inline_styles}"
    assert not parser.inline_handlers, f"Inline handlers found: {parser.inline_handlers}"
    assert not parser.invalid_p_nesting, f"Invalid <p> nesting: {parser.invalid_p_nesting}"
    assert parser.th_missing_scope == 0, f"{parser.th_missing_scope} <th> missing scope='col'"
    assert parser.has_header and parser.has_main
    if expect_nav:
        assert parser.has_nav_label
    dups = {i for i in parser.ids if parser.ids.count(i) > 1}
    assert not dups, f"Duplicate IDs found: {dups}"
    id_set = set(parser.ids)
    for target in parser.label_fors:
        assert target and target in id_set, f"Unassociated or dangling <label for={target!r}>"
    for target in parser.describedbys:
        assert target in id_set, f"Dangling aria-describedby={target!r}"


def test_all_admin_pages_meet_strict_csp_and_dom_accessibility(web_client):
    aid = _seed_attempt_with_param_only()
    ach_id = ach.list_definitions(include_removed=True)[0]["id"]
    routes = [
        "/",
        "/?sort=deadline",
        f"/attempts/{aid}",
        f"/lifecycle/attempts/{aid}/history",
        "/challenges",
        "/challenges?sort=points",
        "/challenges/easy-1",
        "/lifecycle/challenges/easy-1/history",
        "/lifecycle",
        "/lifecycle/rosters",
        "/lifecycle/history",
        "/achievements",
        f"/achievements/{ach_id}",
        "/announcements",
        "/announcements/history",
        "/users",
        "/users?sort=completed",
        "/users/u-ui",
        "/settings",
    ]
    for route in routes:
        resp = web_client.get(route)
        assert resp.status_code == 200, f"{route} returned {resp.status_code}"
        _assert_clean_page(resp)

    fav = web_client.get("/favicon.svg")
    assert fav.status_code == 200 and fav.headers["content-type"].startswith("image/svg+xml")
    assert "max-age=86400" in fav.headers.get("cache-control", "")


def test_attempt_edit_does_not_spuriously_dirty_content_from_param(web_client):
    aid = _seed_attempt_with_param_only()
    page = web_client.get(f"/attempts/{aid}?filter=active&q=Yotsuba")
    assert page.status_code == 200
    assert 'href="/?filter=active&amp;q=Yotsuba"' in page.text
    assert re.search(r'<textarea[^>]*id="attempt-content"[^>]*></textarea>', page.text)
    preview = web_client.post(
        f"/attempts/{aid}",
        data={"content": "", "note": "Updated note", "reason": "Add admin note"},
    )
    assert preview.status_code == 200, preview.text
    _assert_clean_page(preview)
    assert ">note<" in preview.text
    assert ">content<" not in preview.text


def test_inline_validation_errors_and_expired_tokens_preserve_form_values(web_client):
    # Settings invalid JSON preserves operator input & flags aria-invalid
    r_set = web_client.post(
        "/settings",
        data={"reward_roles_json": "{bad-json", "tadoku_contest_id": "keep-this-id"},
    )
    assert r_set.status_code == 400
    assert "keep-this-id" in r_set.text and "{bad-json" in r_set.text
    assert 'aria-invalid="true"' in r_set.text
    _assert_clean_page(r_set)

    # User invalid Tadoku ID preserves operator display name & flags aria-invalid
    r_user = web_client.post(
        "/users/u-ui",
        data={"display_name": "Preserved Display", "tadoku_user_id": "../bad"},
    )
    assert r_user.status_code == 400
    assert "Preserved Display" in r_user.text and "../bad" in r_user.text
    assert 'aria-invalid="true"' in r_user.text
    _assert_clean_page(r_user)

    # Lifecycle scoring validation preserves reason
    r_lc = web_client.post(
        "/lifecycle/scoring/preview",
        data={"policy_target": "global", "application": "future", "date_field": "started_at", "reason": "Keep my reason"},
    )
    assert r_lc.status_code == 400
    assert "Keep my reason" in r_lc.text
    _assert_clean_page(r_lc)

    # Challenge lifecycle preview 400 preserves operator reason & action
    r_chlc = web_client.post(
        "/lifecycle/challenges/easy-1/preview",
        data={"action": "cancel_restore", "identity": "0", "effective_at": "2027-01-01T00:00", "reason": "Keep lifecycle reason"},
    )
    assert r_chlc.status_code == 400
    assert "Keep lifecycle reason" in r_chlc.text
    _assert_clean_page(r_chlc)

    # Expired token on Announcements returns 403 while preserving draft and issuing fresh token
    r_ann = web_client.post(
        "/announcements",
        data={"token": "expired-token", "title": "Draft Title", "message": "Draft Body", "confirmed": "yes"},
    )
    assert r_ann.status_code == 403
    assert "Draft Title" in r_ann.text and "Draft Body" in r_ann.text
    assert re.search(r'name="token" value="[^"]+"', r_ann.text)
    _assert_clean_page(r_ann)

    # Styled HTML CSRF rejection for browser clients
    r_csrf = web_client.post(
        "/backup/run",
        headers={"Origin": "https://evil.invalid", "Accept": "text/html"},
    )
    assert r_csrf.status_code == 403
    _assert_clean_page(r_csrf, expect_nav=False)

    # Future-only scoring preview succeeds when browser disables #lc-sec-dates (omitting date_field)
    r_future = web_client.post(
        "/lifecycle/scoring/preview",
        data={
            "policy_target": "global",
            "application": "future",
            "all_editions": "yes",
            "multiplier_monthly": "4",
            "reason": "Future policy without date_field",
        },
    )
    assert r_future.status_code == 200, r_future.text
    _assert_clean_page(r_future)


def test_attempts_filter_continuity_and_confirm_rails(web_client):
    aid = _seed_attempt_with_param_only()
    home = web_client.get("/?filter=active&q=Yotsuba")
    assert home.status_code == 200
    assert f'/attempts/{aid}?filter=active&amp;q=Yotsuba' in home.text
    assert 'data-confirm="Repost attempt #' in home.text
    assert 'data-confirm="Bypass poll cooldown' in home.text

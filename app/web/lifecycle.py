"""Authenticated lifecycle administration; writes go through domain services.

Preview receipts are bounded, process-local, and expire after 30 minutes. A
restart requires a fresh preview, while committed operation IDs live in the
backend. Apply requests never accept a replacement policy or correction body.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import math
import uuid
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request

from app import catalog
from app.config import get_settings
from app.db import db_session
from app.services import attempts
from app.web.assets import LIFECYCLE_FORM_JS_TAG
from app.web.ui import (
    TokenStore,
    _bool_check,
    _esc,
    _flash_html,
    _human_when,
    _page,
    field_wrap,
    status_badge,
    table_card,
    tier_badge,
    url_path,
    url_with,
)

DURATIONS = ("daily", "weekly", "monthly", "yearly", "special")
REPEATS = ("once_ever", "annual", "legacy")


def _service(name):
    # Lazy imports allow a disabled admin UI to start during a rolling upgrade.
    try:
        return importlib.import_module(f"app.services.{name}")
    except ModuleNotFoundError as exc:
        if exc.name != f"app.services.{name}":
            raise
        raise HTTPException(503, f"The {name} service is not installed.") from exc


def _call(fn, *args, **kwargs):
    try:
        result = fn(*args, **kwargs)
    except ValueError as exc:
        message = str(exc)
        raise HTTPException(409 if "stale" in message.lower() else 400, message) from exc
    if isinstance(result, dict) and result.get("ok") is False:
        message = str(result.get("error") or "Operation rejected.")
        raise HTTPException(409 if "stale" in message.lower() else 400, message)
    return result


def _json(value):
    return json.dumps(value, indent=2, ensure_ascii=False, default=str)


def _details(title, value, *, open=False):
    return (
        f'<details class="block"{" open" if open else ""}>'
        f"<summary>{_esc(title)}</summary>"
        f'<div class="block-body"><pre class="evidence mono">{_esc(_json(value))}</pre></div>'
        f"</details>"
    )


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _fmt_delta(val) -> str:
    try:
        n = int(val) if float(val).is_integer() else float(val)
    except (TypeError, ValueError):
        return _esc(val)
    if n > 0:
        return f'<span class="delta-pos">+{_esc(n)}</span>'
    if n < 0:
        return f'<span class="delta-neg">{_esc(n)}</span>'
    return '<span class="delta-zero">0</span>'


def _scoring_summary(preview):
    totals = preview.get("totals", {})
    rows = "".join(
        f"<tr><td class='mono'><a href='/users/{url_path(member)}'>{_esc(member)}</a></td>"
        f"<td class='mono'>{_esc(t['old_points'])}</td>"
        f"<td class='mono'>{_esc(t['new_points'])}</td>"
        f"<td>{_fmt_delta(t['delta'])}</td></tr>"
        for member, t in totals.items()
    )
    table = (
        '<div class="table-wrap mt-md"><table><thead><tr>'
        '<th scope="col">Member</th><th scope="col">Previous total</th>'
        '<th scope="col">New total</th><th scope="col">Delta</th>'
        f"</tr></thead><tbody>{rows}</tbody></table></div>"
        if rows
        else '<p class="muted mt-sm mb-0">No historical point totals change.</p>'
    )
    return (
        f'<div class="kpi-strip mt-md">'
        f'<span class="kpi">Award changes <b>{len(preview.get("changes", []))}</b></span>'
        f'<span class="kpi">Members affected <b>{len(totals)}</b></span>'
        f'<span class="kpi">Open attempts <b>{len(preview.get("open_attempts", []))}</b></span>'
        f"</div>"
        f'<p class="muted mb-sm">Excluded explicit overrides: {_esc(", ".join(preview.get("excluded_overrides", [])) or "None")}.</p>'
        f"{table}"
    )


def _roster_preview_summary(preview):
    impact = preview.get("impact") or {}
    delta = sum(p.get("points_delta", 0) for p in impact.values())
    rows = []
    for member, info in impact.items():
        before_b = "Earned" if info.get("before_earned") else "Not earned"
        after_b = "Earned" if info.get("after_earned") else "Not earned"
        missing = info.get("missing") or []
        miss_s = ", ".join(str(m) for m in missing) if missing else "None"
        rows.append(
            f"<tr><td class='mono'><a href='/users/{url_path(member)}'>{_esc(member)}</a></td>"
            f"<td>{_esc(before_b)} → <b>{_esc(after_b)}</b></td>"
            f"<td class='mono muted'>{_esc(miss_s)}</td>"
            f"<td>{_fmt_delta(info.get('points_delta', 0))}</td></tr>"
        )
    tbl = (
        '<div class="table-wrap mt-md"><table><thead><tr>'
        '<th scope="col">Member</th><th scope="col">Sweep badge</th>'
        '<th scope="col">Missing clears</th><th scope="col">Points delta</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        if rows
        else '<p class="muted mt-sm mb-0">No member sweep awards change.</p>'
    )
    return (
        f'<div class="kpi-strip mt-md">'
        f'<span class="kpi">Affected members <b>{len(impact)}</b></span>'
        f'<span class="kpi">Total point delta <b>{_fmt_delta(delta)}</b></span>'
        f"</div>"
        f'<p class="muted mb-sm">Review every member\'s before/after badge, requirements and missing clears below. Unrelated durations are excluded.</p>'
        f"{tbl}"
    )


def _catalog_roster_impact_summary(preview, lead_text: str, *, diff_html: str = ""):
    roster_impact = preview.get("roster_impact") or {}
    affected = sum(len(members) for members in roster_impact.values())
    rows = []
    for cohort, members in roster_impact.items():
        rows.append(
            f"<tr><td class='mono'>{_esc(cohort)}</td>"
            f"<td class='mono'>{len(members)}</td></tr>"
        )
    tbl = (
        '<div class="table-wrap mt-md"><table><thead><tr>'
        '<th scope="col">Affected roster cohort</th><th scope="col">Member projections</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        if rows
        else '<p class="muted mt-sm mb-0">No cohort roster projections change.</p>'
    )
    return (
        f'<div class="kpi-strip mt-md">'
        f'<span class="kpi">Cohort changes <b>{len(roster_impact)}</b></span>'
        f'<span class="kpi">Member projections <b>{affected}</b></span>'
        f"</div>"
        f'<p class="muted mb-sm">{_esc(lead_text)}</p>'
        f"{diff_html}{tbl}"
    )


def _catalog_definition_diff(data: dict) -> str:
    cid = str(data.get("id") or "")
    existing = catalog.get_challenge(cid) if cid else None
    fields_to_show = (
        "title", "year", "tier", "number", "category", "duration_group",
        "repeat_policy", "verify", "goal_kind", "goal_amount",
        "time_limit_hours", "media_filter", "points", "available_from", "available_until",
    )
    rows = []
    if existing:
        for f in fields_to_show:
            old_v = existing.get(f)
            new_v = data.get(f)
            if str(old_v if old_v is not None else "") != str(new_v if new_v is not None else ""):
                rows.append(
                    f"<tr><td class='mono'>{_esc(f)}</td>"
                    f"<td class='muted'>{_esc(old_v if old_v not in (None, '') else '—')}</td>"
                    f"<td><b>{_esc(new_v if new_v not in (None, '') else '—')}</b></td></tr>"
                )
        if not rows:
            return '<p class="muted mt-sm mb-sm">No core definition fields changed (prospective roster/metadata check only).</p>'
        return (
            '<div class="table-wrap mt-md"><table><thead><tr>'
            '<th scope="col">Field</th><th scope="col">Previous</th><th scope="col">Proposed</th>'
            f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        )
    for f in ("id", "title", "year", "tier", "number", "category", "duration_group", "repeat_policy", "verify", "goal_kind", "goal_amount"):
        rows.append(
            f"<tr><td class='mono'>{_esc(f)}</td><td><b>{_esc(data.get(f) if data.get(f) not in (None, '') else '—')}</b></td></tr>"
        )
    return (
        '<div class="table-wrap mt-md"><table><thead><tr>'
        '<th scope="col">New definition field</th><th scope="col">Value</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )


def _catalog_import_diff(preview: dict) -> str:
    entries = (preview.get("data") or {}).get("challenges") or []
    existing_ids = {c["id"] for c in catalog.list_challenges(include_retired=True)}
    rows = []
    for entry in entries[:60]:
        eid = str(entry.get("id") or "")
        badge = status_badge("updated", "Update") if eid in existing_ids else status_badge("new", "New")
        rows.append(
            f"<tr><td class='mono'>{_esc(eid)}</td>"
            f"<td>{badge}</td>"
            f"<td>{_esc(entry.get('title') or '—')}</td>"
            f"<td>{tier_badge(entry.get('tier'))}</td>"
            f"<td class='muted'>{_esc(entry.get('duration_group') or 'daily')}</td></tr>"
        )
    if not rows:
        return ""
    more = (
        f'<p class="muted mt-sm mb-0">Showing first 60 of {len(entries)} incoming definitions.</p>'
        if len(entries) > 60
        else ""
    )
    return (
        '<div class="table-wrap mt-md"><table><thead><tr>'
        '<th scope="col">ID</th><th scope="col">Change</th><th scope="col">Title</th>'
        '<th scope="col">Tier</th><th scope="col">Duration</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>{more}"
    )


def _challenge_lifecycle_summary(editions: list[dict], *, action: str, effective_at: str | None, note: str) -> str:
    rows = []
    eff_s = _human_when(effective_at) if effective_at else "Immediate"
    for ed in editions:
        rows.append(
            f"<tr><td class='mono'>{_esc(ed.get('id') or ed.get('edition_id') or '—')}</td>"
            f"<td>{_esc(ed.get('title') or '—')}</td>"
            f"<td>{status_badge(ed.get('lifecycle_state') or 'active')}</td>"
            f"<td><b>{_esc(action.replace('_', ' ').title())}</b></td>"
            f"<td class='muted'>{_esc(eff_s)}</td></tr>"
        )
    tbl = (
        '<div class="table-wrap mt-md"><table><thead><tr>'
        '<th scope="col">Edition</th><th scope="col">Title</th><th scope="col">Current state</th>'
        '<th scope="col">Proposed action</th><th scope="col">Effective (UTC)</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        if rows
        else ""
    )
    return f'<p class="muted mt-sm mb-sm">{_esc(note)}</p>{tbl}'


def _correction_preview_summary(preview, changes: dict):
    rows = []
    before_obj = preview.get("before") or preview.get("current") or {}
    for field, new_val in changes.items():
        old_val = before_obj.get(field) if isinstance(before_obj, dict) else None
        rows.append(
            f"<tr><td class='mono'>{_esc(field)}</td>"
            f"<td class='muted'>{_esc(old_val if old_val not in (None, '') else '—')}</td>"
            f"<td><b>{_esc(new_val if new_val not in (None, '') else '—')}</b></td></tr>"
        )
    tbl = (
        '<div class="table-wrap mt-md"><table><thead><tr>'
        '<th scope="col">Field</th><th scope="col">Previous</th><th scope="col">Proposed</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        if rows
        else ""
    )
    return (
        '<p class="muted mt-sm mb-sm">Dependency review: verification/eligibility → completion facts → '
        "points → badges/bonuses → profiles, leaderboard and achievement projections.</p>"
        f"{tbl}"
    )


def _revert_preview_summary(state: dict):
    orig = state.get("operation") or {}
    sources = state.get("affected_sources") or []
    rows = []
    for s in sources:
        rows.append(
            f"<tr><td class='mono'>{_esc(s.get('source_key'))}</td>"
            f"<td class='mono'>{_esc(s.get('discord_id'))}</td>"
            f"<td class='mono'>{_esc(s.get('current_points'))}</td>"
            f"<td>{_fmt_delta(-(s.get('delta') or 0))}</td>"
            f"<td class='mono'><b>{_esc(s.get('compensated_points'))}</b></td></tr>"
        )
    tbl = (
        '<div class="table-wrap mt-md"><table><thead><tr>'
        '<th scope="col">Source</th><th scope="col">Member</th><th scope="col">Current</th>'
        '<th scope="col">Compensating delta</th><th scope="col">After revert</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        if rows
        else '<p class="muted mt-sm mb-0">No point adjustments to compensate (policy/definition revert only).</p>'
    )
    return (
        f'<div class="kpi-strip mt-md">'
        f'<span class="kpi">Original op <b><code>{_esc(orig.get("operation_id"))}</code></b></span>'
        f'<span class="kpi">Type <b>{_esc(orig.get("operation_type"))}</b></span>'
        f'<span class="kpi">Affected sources <b>{len(sources)}</b></span>'
        f"</div>"
        '<p class="muted mb-sm">The service checks intervening source changes when compensating the original operation. '
        "A conflict must be reviewed again; current totals are never blindly overwritten.</p>"
        f"{tbl}"
    )


def _reason(form):
    value = str(form.get("reason") or "").strip()
    if not value or len(value) > 2000:
        raise HTTPException(400, "Enter an audit reason (1–2000 characters).")
    return value


def _instant(raw, label):
    if not str(raw or "").strip():
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(400, f"Enter a valid {label}.") from exc
    # datetime-local fields are explicitly labeled UTC in the UI.
    return dt.replace(tzinfo=timezone.utc).isoformat() if dt.tzinfo is None else dt.astimezone(timezone.utc).isoformat()


def _number(raw, label, *, integer=False):
    try:
        value = float(raw)
        if not math.isfinite(value) or value < 0 or (integer and value != int(value)):
            raise ValueError
    except (ValueError, TypeError, OverflowError) as exc:
        raise HTTPException(400, f"{label} must be a finite nonnegative {'integer' if integer else 'number'}.") from exc
    return int(value) if integer else value


def _options(values, selected):
    return "".join(
        f'<option value="{_esc(v)}"{" selected" if v == selected else ""}>'
        f'{_esc(v.replace("_", " ").title())}</option>'
        for v in values
    )


def catalog_fields(c, *, id_prefix: str = "ch"):
    duration = c.get("duration_group") or ("special" if c.get("tier") == "special" else "daily")
    repeat = c.get("repeat_policy") or ("legacy" if c.get("id") else "once_ever")
    return (
        field_wrap(
            f"{id_prefix}-duration",
            "Duration group",
            f'<select id="{id_prefix}-duration" name="duration_group">{_options(DURATIONS, duration)}</select>',
            help_text="Daily: configured hours (≤24). Weekly: 7 days from start. Monthly / Yearly: one personal calendar month / year. Special: legacy window.",
        )
        + field_wrap(
            f"{id_prefix}-repeat",
            "Repeat eligibility",
            f'<select id="{id_prefix}-repeat" name="repeat_policy">{_options(REPEATS, repeat)}</select>',
            help_text="Annual means once per published catalog-year edition; it does not republish a retired identity. Legacy preserves migrated exceptions.",
        )
        + field_wrap(
            f"{id_prefix}-identity",
            "Permanent identity",
            f'<input id="{id_prefix}-identity" name="identity_id" value="{_esc(c.get("identity_id") or "")}"{" readonly" if c.get("id") else ""}/>',
            help_text="For a new annual edition, explicitly use its existing permanent identity. Blank creates a new identity.",
        )
        + field_wrap(
            f"{id_prefix}-edition",
            "Edition",
            f'<input id="{id_prefix}-edition" value="{_esc(c.get("edition_id") or "Assigned on creation")}" readonly/>',
        )
        + field_wrap(
            f"{id_prefix}-avail-from",
            "Available from (UTC)",
            f'<input id="{id_prefix}-avail-from" name="available_from" value="{_esc(c.get("available_from") or "")}" placeholder="2026-10-15T00:00:00+00:00"/>',
        )
        + field_wrap(
            f"{id_prefix}-avail-until",
            "Available until, exclusive (UTC)",
            f'<input id="{id_prefix}-avail-until" name="available_until" value="{_esc(c.get("available_until") or "")}" placeholder="2027-01-01T00:00:00+00:00"/>',
        )
        + field_wrap(
            f"{id_prefix}-reason",
            "Reason for definition revision",
            f'<textarea id="{id_prefix}-reason" name="reason" maxlength="2000" required>{_esc(c.get("reason") or "")}</textarea>',
            help_html='Definition changes apply prospectively. Use <a href="/lifecycle">Scoring &amp; history</a> to preview scoring policies or historical adjustments. Existing attempts retain their accepted rules and deadlines.',
            span2=True,
        )
    )


def challenge_panel(c, *, err: str = "", draft: dict | None = None):
    cid = url_path(c["id"])
    state = c.get("lifecycle_state") or "active"
    d = draft or {}
    act = str(d.get("action") or "retire")
    ident = str(d.get("identity") or "0")
    eff = str(d.get("effective_at") or "")
    rsn = str(d.get("reason") or "")
    low_err = err.lower()
    return f"""
      <div class="card" id="challenge-lifecycle">
        <h2>Lifecycle</h2>
        {_flash_html(err=err)}
        <div class="stat-row">
          {status_badge(state)}
          <span class="pill">Duration <b>{_esc(c.get('duration_group') or 'daily')}</b></span>
          <span class="pill">Repeat <b>{_esc(c.get('repeat_policy') or 'legacy')}</b></span>
        </div>
        <p class="muted mb-md">Retirement blocks new starts. Open attempts retain their deadlines and may finish. Restoration does not renew an annual edition or change completion history.</p>
        <form method="post" action="/lifecycle/challenges/{cid}/preview">
          <div class="grid">
            {field_wrap(
                "lc-ch-action", "Action",
                f'<select id="lc-ch-action" name="action">'
                f'<option value="retire"{" selected" if act == "retire" else ""}>Retire</option>'
                f'<option value="restore"{" selected" if act == "restore" else ""}>Restore now / schedule restoration</option>'
                f'<option value="cancel_restore"{" selected" if act == "cancel_restore" else ""}>Cancel pending restoration</option>'
                f"</select>",
            )}
            {field_wrap(
                "lc-ch-scope", "Scope",
                f'<select id="lc-ch-scope" name="identity">'
                f'<option value="0"{" selected" if ident == "0" else ""}>This edition only</option>'
                f'<option value="1"{" selected" if ident == "1" else ""}>Permanent identity (all editions)</option>'
                f"</select>",
            )}
            {field_wrap(
                "lc-ch-effective", "Effective at (UTC)",
                f'<input id="lc-ch-effective" name="effective_at" type="datetime-local" step="1" value="{_esc(eff)}"/>',
                hint="(blank = now)",
                invalid="effective" in low_err or "time" in low_err,
            )}
            {field_wrap(
                "lc-ch-reason", "Reason",
                f'<textarea id="lc-ch-reason" name="reason" required maxlength="2000">{_esc(rsn)}</textarea>',
                invalid="reason" in low_err,
                span2=True,
            )}
          </div>
          <div class="actions">
            <button type="submit">Preview lifecycle change</button>
            <a class="btn secondary" href="/lifecycle/challenges/{cid}/history">Definition &amp; lifecycle history</a>
          </div>
        </form>
      </div>
    """


def correction_fields(a, *, draft: dict | None = None):
    d = draft or {}
    adv_open = any(
        d.get(k)
        for k in (
            "correction_tier",
            "correction_duration_group",
            "correction_category",
            "evidence_json",
            "recompute_deadline",
            "exception_reason",
        )
    )
    conf_val = d["confirmed_at"] if "confirmed_at" in d else (a.get("confirmed_at") or "")
    ver_val = d["verified_at"] if "verified_at" in d else (a.get("verified_at") or "")
    return f"""
      <div class="span-2">
        <details class="block nested"{" open" if adv_open else ""}>
          <summary>Advanced audited overrides &amp; timestamps</summary>
          <div class="block-body">
            <p class="muted mb-md">Original facts are retained in history. Confirmation and actual completion timestamps are stored separately.</p>
            <div class="grid">
              {field_wrap(
                  "corr-tier", "Corrected tier",
                  f'<select id="corr-tier" name="correction_tier"><option value="">Unchanged</option>{_options(("easy", "medium", "hard", "ota_master", "special"), str(d.get("correction_tier") or ""))}</select>',
                  hint="(blank = unchanged)",
              )}
              {field_wrap(
                  "corr-dur", "Corrected duration",
                  f'<select id="corr-dur" name="correction_duration_group"><option value="">Unchanged</option>{_options(DURATIONS, str(d.get("correction_duration_group") or ""))}</select>',
                  hint="(blank = unchanged)",
              )}
              {field_wrap(
                  "corr-cat", "Corrected category",
                  f'<select id="corr-cat" name="correction_category"><option value="">Unchanged</option>{_options(("ota", "physical"), str(d.get("correction_category") or ""))}</select>',
                  hint="(blank = unchanged)",
              )}
              {field_wrap(
                  "corr-confirmed", "Confirmation timestamp (UTC)",
                  f'<input id="corr-confirmed" name="confirmed_at" value="{_esc(conf_val)}" placeholder="ISO-8601 UTC"/>',
                  hint="(blank = unchanged)",
              )}
              {field_wrap(
                  "corr-verified", "Verification timestamp (UTC)",
                  f'<input id="corr-verified" name="verified_at" value="{_esc(ver_val)}" placeholder="ISO-8601 UTC"/>',
                  hint="(blank = unchanged)",
              )}
              <div class="span-2">
                {_bool_check(
                    "recompute_deadline",
                    d.get("recompute_deadline") == "yes",
                    "Recompute deadline from corrected start",
                    "Unchecked retains the effective deadline. An explicit deadline edit is shown in the preview.",
                    value="yes",
                    id_="corr-recompute",
                )}
              </div>
              {field_wrap(
                  "corr-evidence", "Evidence JSON replacement",
                  f'<textarea id="corr-evidence" name="evidence_json" rows="3" spellcheck="false">{_esc(d.get("evidence_json") or "")}</textarea>',
                  hint="(blank = unchanged; existing evidence remains in history)",
                  span2=True,
              )}
              {field_wrap(
                  "corr-exception", "Intentional date/eligibility exception reason",
                  f'<textarea id="corr-exception" name="exception_reason" maxlength="2000">{_esc(d.get("exception_reason") or "")}</textarea>',
                  hint="(only if needed)",
                  span2=True,
              )}
            </div>
          </div>
        </details>
      </div>
      {field_wrap(
          "corr-reason", "Correction reason",
          f'<textarea id="corr-reason" name="reason" required maxlength="2000">{_esc(d.get("reason") or "")}</textarea>',
          help_html='Preview verification, eligibility, points, badges and bonuses before applying. <a href="/lifecycle/attempts/' + str(int(a["id"])) + '/history">View original facts &amp; correction history</a>.',
          span2=True,
      )}
    """


def _history(table, field=None, value=None):
    # Names are internal constants, never identifiers from a request.
    with db_session() as conn:
        return [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM {table}" + (f" WHERE {field}=?" if field else "") + " ORDER BY rowid DESC LIMIT 200",
                (value,) if field else (),
            )
        ]


def _revert_state(operation_id):
    with db_session() as conn:
        row = conn.execute("SELECT * FROM admin_operations WHERE operation_id=?", (operation_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Scoring operation not found.")
        if row["operation_type"] not in ("scoring", "recalculation", "scoring_recalculation"):
            raise HTTPException(400, "Only scoring recalculation operations can be reverted here.")
        affected = [
            dict(r)
            for r in conn.execute(
                "SELECT p.*, a.discord_id, a.metadata_json, a.effective_points AS current_points, a.revision AS current_revision "
                "FROM point_adjustments p JOIN award_ledger a ON a.source_key=p.source_key "
                "WHERE p.operation_id=? ORDER BY p.source_key",
                (operation_id,),
            )
        ]
        # Policies and definitions can change even for a future-only operation
        # with no award adjustment. Include them in the web preview guard.
        policies = [dict(r) for r in conn.execute("SELECT * FROM scoring_policies ORDER BY id")]
        definitions = [dict(r) for r in conn.execute("SELECT * FROM challenge_defs ORDER BY id")]
        payload = json.loads(row["payload_json"])
        open_attempts = []
        for change in payload.get("open_attempts", []):
            current = conn.execute("SELECT * FROM attempts WHERE id=?", (change["attempt_id"],)).fetchone()
            open_attempts.append(dict(current) if current else None)
        for source in affected:
            source["compensated_points"] = source["current_points"] - source["delta"]
        return dict(
            operation=dict(row),
            affected_sources=affected,
            policies=policies,
            definitions=definitions,
            open_attempts=open_attempts,
        )


def _lifecycle_state(cid, identity):
    item = catalog.get_challenge(cid)
    if not item:
        raise HTTPException(404, "Challenge not found.")
    related = (
        [c for c in catalog.list_challenges(include_retired=True) if c.get("identity_id") == item.get("identity_id")]
        if identity
        else [item]
    )
    with db_session() as conn:
        parent = conn.execute("SELECT * FROM challenge_identities WHERE id=?", (item.get("identity_id"),)).fetchone()
        editions = [
            dict(r)
            for r in conn.execute("SELECT * FROM challenge_editions WHERE identity_id=? ORDER BY id", (item.get("identity_id"),))
        ]
    for edition in editions:
        edition.pop("updated_at", None)
    return dict(affected_editions=related, identity=dict(parent) if parent else None, editions=editions)


def register_lifecycle(app, auth):
    receipts_store = TokenStore(max_items=256, ttl_seconds=1800.0)

    def actor():
        return f"web:{get_settings().ui_username or 'admin'}"

    def bot_obj():
        return getattr(app.state, "bot", None)

    _CRUMB_ROOTS = {
        "/": ("Attempts", "/"),
        "/challenges": ("Challenges", "/challenges"),
        "/lifecycle": ("Scoring & history", "/lifecycle"),
    }

    def remember(kind, payload, reason, back, summary=None, *, nav_path: str = "/lifecycle"):
        crumb_root = _CRUMB_ROOTS.get(nav_path, ("Scoring & history", "/lifecycle"))
        receipt = dict(
            kind=kind,
            payload=payload,
            reason=reason,
            back=back,
            nav_path=nav_path,
            crumb_root=crumb_root,
            operation_id=f"web-{uuid.uuid4().hex}",
            actor=actor(),
        )
        token = receipts_store.issue(receipt)
        body = f"""
        <div class="card">
          <h2>Review before applying</h2>
          <div class="kpi-strip">
            <span class="kpi">Operation <b><code>{receipt['operation_id']}</code></b></span>
            <span class="kpi">Kind <b>{_esc(kind.replace('_', ' '))}</b></span>
          </div>
          <p class="mb-sm"><b>Reason:</b> {_esc(reason)}</p>
          <p class="muted mb-0">This preview expires in 30 minutes. Concurrent changes require a fresh preview. Applying again uses the same operation ID.</p>
          {summary or ''}
        </div>
        {_details('Affected sources, scope and changes (raw audit JSON)', payload, open=False)}
        <div class="card">
          <form method="post" action="/lifecycle/apply">
            <input type="hidden" name="token" value="{token}"/>
            {_bool_check("confirmed", False, "I reviewed the scope, changed facts and affected awards.", value="yes", required=True, id_="lc-apply-confirm")}
            <div class="actions">
              <button type="submit">Apply reviewed operation</button>
              <a class="btn secondary" href="{_esc(back)}">Cancel</a>
            </div>
          </form>
        </div>
        """
        return _page(
            "Preview operation",
            body,
            nav_path,
            breadcrumbs=[crumb_root, ("Preview operation", "")],
            bot=bot_obj(),
        )

    def preview_catalog_definition(data, reason, *, back_url: str = "/challenges"):
        preview = _call(_service("catalog_admin").preview_definition, data)
        summary = _catalog_roster_impact_summary(
            preview,
            "This publishes prospective roster versions only; existing earned awards are preserved. Inspect the definition changes and affected cohorts below.",
            diff_html=_catalog_definition_diff(data),
        )
        return remember("catalog", preview, reason, back_url, summary, nav_path="/challenges")

    app.state.preview_catalog_definition = preview_catalog_definition

    def preview_catalog_import(data, reason):
        preview = _call(_service("catalog_import").preview_import, data)
        n_defs = len(preview["data"]["challenges"])
        summary = _catalog_roster_impact_summary(
            preview,
            f"Merge {n_defs} definitions. Omitted definitions and histories remain untouched. Only final roster sets are published; no announcements are sent.",
            diff_html=_catalog_import_diff(preview),
        )
        return remember("catalog_import", preview, reason, "/challenges", summary, nav_path="/challenges")

    app.state.preview_catalog_import = preview_catalog_import

    def render_rosters(*, err: str = "", draft: dict | None = None, status: int = 200):
        d = draft or {}
        rows = _history("daily_rosters")
        superseded = {r["supersedes_roster_id"] for r in rows if r.get("supersedes_roster_id") is not None}
        sel_rid = str(d.get("roster_id") or "")
        options = "".join(
            f'<option value="{int(r["id"])}"{" selected" if str(r["id"]) == sel_rid else ""}>'
            f'{int(r["year"])} · {_esc(r["tier"])} · version {int(r["version"])} · roster #{int(r["id"])}</option>'
            for r in rows
            if r["id"] not in superseded
        )
        table_rows = []
        for r in rows:
            is_sup = r["id"] in superseded
            try:
                reqs = json.loads(r.get("requirements_json") or "[]")
            except (json.JSONDecodeError, TypeError):
                reqs = []
            st_badge = status_badge("retired", "Superseded") if is_sup else status_badge("active", "Current")
            table_rows.append(
                f"<tr>"
                f"<td class='mono'>#{int(r['id'])}</td>"
                f"<td class='mono'>{int(r['year'])}</td>"
                f"<td>{tier_badge(r.get('tier'))}</td>"
                f"<td class='mono'>v{int(r['version'])}</td>"
                f"<td>{st_badge}</td>"
                f"<td class='mono'>{len(reqs)}</td>"
                f"<td class='muted'>{_esc(_human_when(r.get('created_at')))}</td>"
                f"</tr>"
            )
        body = f"""
        {_flash_html(err=err)}
        <div class="card">
          <h2>Historical Daily roster repair</h2>
          <p class="muted mb-md">This is an explicit historical correction, not an ordinary prospective catalog edit.
            Original requirements and receipts remain in history. A replacement version is appended;
            affected progress, awards and signed bonuses are recomputed for all members in this year/tier.
            Weekly/Monthly/Yearly challenges cannot be added as Daily requirements. An empty roster never awards a sweep.</p>
          <form method="post" action="/lifecycle/rosters/preview">
            <div class="grid">
              {field_wrap(
                  "roster-id", "Roster to repair",
                  f'<select id="roster-id" name="roster_id" required>{options}</select>',
              )}
              {field_wrap(
                  "roster-reqs", "Replacement edition IDs",
                  f'<textarea id="roster-reqs" class="tall" name="requirements" rows="6">{_esc(d.get("requirements") or "")}</textarea>',
                  hint="(one per line or comma-separated; blank = empty roster)",
                  span2=True,
              )}
              {field_wrap(
                  "roster-reason", "Audit reason",
                  f'<textarea id="roster-reason" name="reason" required maxlength="2000">{_esc(d.get("reason") or "")}</textarea>',
                  span2=True,
              )}
              <div class="span-2">
                {_bool_check(
                    "historical_repair",
                    d.get("historical_repair") == "yes",
                    "Intentionally re-evaluate historical Daily awards, including possible revocation and bonus adjustments",
                    value="yes",
                    required=True,
                    id_="roster-confirm",
                )}
              </div>
            </div>
            <div class="actions">
              <button type="submit">Preview affected progress and awards</button>
              <a class="btn secondary" href="/lifecycle">Back to Scoring &amp; history</a>
            </div>
          </form>
        </div>
        {table_card(
            ["Roster", "Year", "Tier", "Version", "State", "Requirements", "Created (UTC)"],
            "".join(table_rows),
            '<div class="empty">No Daily rosters recorded yet.</div>',
            title="Versioned Daily rosters (latest 200)",
        )}
        {_details("Raw roster records JSON", rows, open=False)}
        """
        return _page(
            "Daily sweep rosters",
            body,
            "/lifecycle",
            breadcrumbs=[("Scoring & history", "/lifecycle"), ("Daily sweep rosters", "")],
            bot=bot_obj(),
            status=status,
        )

    @app.get("/lifecycle/rosters")
    def roster_page(_: None = Depends(auth)):
        return render_rosters()

    @app.post("/lifecycle/rosters/preview")
    async def roster_preview(request: Request, _: None = Depends(auth)):
        form = await request.form()
        draft = {k: str(form.get(k) or "") for k in ("roster_id", "requirements", "reason", "historical_repair")}
        try:
            reason = _reason(form)
            if form.get("historical_repair") != "yes":
                raise HTTPException(400, "Explicit historical repair acknowledgement required.")
            try:
                roster_id = int(str(form.get("roster_id") or ""))
            except ValueError as exc:
                raise HTTPException(400, "Select a valid roster ID.") from exc
            raw = str(form.get("requirements") or "")
            if len(raw) > 120000:
                raise HTTPException(400, "Roster requirements are too large.")
            requirements = [x.strip() for x in raw.replace(",", "\n").splitlines() if x.strip()]
            preview = _call(_service("rosters").preview_repair, roster_id, requirements)
        except HTTPException as exc:
            if exc.status_code == 400:
                return render_rosters(err=str(exc.detail), draft=draft, status=400)
            raise
        return remember("roster", preview, reason, "/lifecycle/rosters", _roster_preview_summary(preview))

    def render_lifecycle(
        *,
        err: str = "",
        revert_err: str = "",
        draft: dict | None = None,
        revert_op: str = "",
        revert_reason: str = "",
        status: int = 200,
    ):
        d = draft or {}
        items = catalog.list_challenges(include_retired=True)
        selected_editions = set(d.get("edition_ids") or ())
        selected_identities = set(d.get("identity_ids") or ())
        options = "".join(
            f'<option value="{_esc(c.get("edition_id") or c["id"])}"'
            f'{" selected" if (c.get("edition_id") or c["id"]) in selected_editions else ""}>'
            f'{_esc(c["year"])} · {_esc(c["id"])} · {_esc(c["title"])} ({_esc(c.get("lifecycle_state") or "active")})</option>'
            for c in items
        )
        identities = sorted({str(c.get("identity_id")) for c in items if c.get("identity_id")})
        identity_options = "".join(
            f'<option value="{_esc(identity)}"{" selected" if identity in selected_identities else ""}>'
            f"{_esc(identity)}</option>"
            for identity in identities
        )
        bases = "".join(
            field_wrap(
                f"lc-base-{tier}",
                f'{tier.replace("_", " ").title()} base',
                f'<input id="lc-base-{tier}" type="number" min="0" step="1" name="base_{tier}" '
                f'value="{_esc(d.get("base_" + tier) or "")}" placeholder="Unchanged"/>',
            )
            for tier in ("easy", "medium", "hard", "ota_master")
        )
        multipliers = "".join(
            field_wrap(
                f"lc-mult-{duration}",
                f"{duration.title()} multiplier",
                f'<input id="lc-mult-{duration}" type="number" min="0" step="1" name="multiplier_{duration}" '
                f'value="{_esc(d.get("multiplier_" + duration) or "")}" placeholder="Unchanged"/>',
            )
            for duration in DURATIONS[:-1]
        )
        pt = str(d.get("policy_target") or "global")
        app_mode = str(d.get("application") or "future")
        df = str(d.get("date_field") or "started_at")
        body = f"""
        {_flash_html(err=err or revert_err)}
        <div class="toolbar">
          <div class="toolbar-actions">
            <a class="btn secondary" href="/lifecycle/rosters">Daily sweep rosters</a>
            <a class="btn secondary" href="/lifecycle/history">Operation history</a>
            <a class="btn secondary" href="/challenges?state=retired">Past / retired challenges</a>
          </div>
        </div>
        <div class="card">
          <h2>Scoring policy</h2>
          <p class="muted mb-md">Daily points equal the difficulty base. Weekly / Monthly / Yearly use
            <code>ceil(multiplier × (base + 1) / 2)</code>, with default multipliers 2 / 3 / 4.
            Yearly awards are Easy 4, Medium 6, Hard 8, Ota-Master 10. Earlier linear policies remain in accepted history.
            Supply only values to change. Absolute overrides remain distinct from inherited points.
            Point changes preserve clear counts, completion dates and completion-based badges.</p>
          <form method="post" action="/lifecycle/scoring/preview">
            <fieldset class="form-section">
              <legend>1. Target &amp; application</legend>
              <div class="grid">
                {field_wrap(
                    "lc-policy-target", "Policy target",
                    f'<select id="lc-policy-target" name="policy_target">'
                    f'<option value="global"{" selected" if pt == "global" else ""}>Shared defaults — whole catalog</option>'
                    f'<option value="scoped"{" selected" if pt == "scoped" else ""}>Shared formula — selected scope</option>'
                    f'<option value="override"{" selected" if pt == "override" else ""}>Selected edition override</option>'
                    f"</select>",
                )}
                {field_wrap(
                    "lc-application", "Application",
                    f'<select id="lc-application" name="application">'
                    f'<option value="future"{" selected" if app_mode == "future" else ""}>Future attempts only</option>'
                    f'<option value="retroactive"{" selected" if app_mode == "retroactive" else ""}>Retroactive — selected scope</option>'
                    f"</select>",
                )}
                <div class="span-2" id="lc-all-editions-wrap">
                  {_bool_check(
                      "all_editions",
                      d.get("all_editions") == "yes",
                      "Shared defaults: explicitly select all catalog editions, including retired editions",
                      "Whole-catalog defaults require this confirmation and no edition, identity or year selections. For a scoped formula, leave it unchecked and select editions, identities or catalog years below.",
                      value="yes",
                      id_="lc-all-editions",
                  )}
                </div>
              </div>
            </fieldset>

            <fieldset class="form-section" id="lc-sec-formula">
              <legend>2. Shared formula values (Global or Scoped)</legend>
              <div class="grid-4">
                {bases}{multipliers}
              </div>
            </fieldset>

            <fieldset class="form-section" id="lc-sec-override">
              <legend>3. Edition override (Override target only)</legend>
              <div class="grid">
                {field_wrap(
                    "lc-points-override", "Absolute points override",
                    f'<input id="lc-points-override" type="number" name="points_override" min="0" step="1" value="{_esc(d.get("points_override") or "")}"/>',
                )}
                <div>
                  {_bool_check(
                      "clear_override",
                      d.get("clear_override") == "yes",
                      "Explicitly clear override and return to formula inheritance",
                      value="yes",
                      id_="lc-clear-override",
                  )}
                </div>
              </div>
            </fieldset>

            <fieldset class="form-section" id="lc-sec-scope">
              <legend>4. Catalog scope (Scoped or Override target)</legend>
              <div class="grid">
                {field_wrap(
                    "lc-edition-ids", "Edition scope",
                    f'<select id="lc-edition-ids" multiple name="edition_ids" size="8">{options}</select>',
                    hint="(required for absolute overrides; optional formula scope)",
                    help_text="Retired editions are included. Edition, identity and year selections intersect. Scoped formula changes preserve inheritance and apply to future attempts in that scope; retroactive application also recalculates selected historical awards. Date filters below restrict historical attempts only.",
                    span2=True,
                )}
                {field_wrap(
                    "lc-identity-ids", "Permanent identity scope",
                    f'<select id="lc-identity-ids" multiple name="identity_ids" size="4">{identity_options}</select>',
                    hint="(optional intersection with editions)",
                    span2=True,
                )}
                {field_wrap(
                    "lc-years", "Catalog years",
                    f'<input id="lc-years" name="years" value="{_esc(d.get("years") or "")}" placeholder="2025,2026"/>',
                    hint="(optional comma-separated intersection)",
                )}
              </div>
            </fieldset>

            <fieldset class="form-section" id="lc-sec-dates">
              <legend>5. Historical date &amp; attempt filters (Retroactive only)</legend>
              <div class="grid">
                {field_wrap(
                    "lc-date-field", "Date-filter semantics",
                    f'<select id="lc-date-field" name="date_field">'
                    f'<option value="started_at"{" selected" if df == "started_at" else ""}>Actual attempt start</option>'
                    f'<option value="completed_at"{" selected" if df == "completed_at" else ""}>Actual completion (unknown dates are excluded)</option>'
                    f"</select>",
                    span2=True,
                )}
                {field_wrap(
                    "lc-date-from", "Date from, inclusive (UTC)",
                    f'<input id="lc-date-from" type="datetime-local" step="1" name="date_from" value="{_esc(d.get("date_from") or "")}"/>',
                )}
                {field_wrap(
                    "lc-date-until", "Date until, exclusive (UTC)",
                    f'<input id="lc-date-until" type="datetime-local" step="1" name="date_until" value="{_esc(d.get("date_until") or "")}"/>',
                )}
                <div>
                  {_bool_check(
                      "include_open",
                      d.get("include_open") == "yes",
                      "Include existing open attempts",
                      "Default: open attempts retain their accepted award.",
                      value="yes",
                      id_="lc-include-open",
                  )}
                </div>
                <div>
                  {_bool_check(
                      "include_overrides",
                      d.get("include_overrides") == "yes",
                      "Include explicit overrides in shared policy recalculation",
                      value="yes",
                      id_="lc-include-overrides",
                  )}
                </div>
              </div>
            </fieldset>

            {field_wrap(
                "lc-reason", "Audit reason",
                f'<textarea id="lc-reason" name="reason" required maxlength="2000">{_esc(d.get("reason") or "")}</textarea>',
            )}
            <div class="actions">
              <button type="submit">Preview policy and awards</button>
            </div>
          </form>
        </div>

        <div class="card" id="revert-form">
          <h2>Revert a scoring operation</h2>
          <p class="muted mb-md">Creates a compensating audited operation from recorded affected sources; intervening changes are checked by the service. Tip: pick an operation directly from <a href="/lifecycle/history">Operation history</a>.</p>
          <form method="post" action="/lifecycle/revert/preview">
            <div class="grid">
              {field_wrap(
                  "lc-revert-op", "Original operation ID",
                  f'<input id="lc-revert-op" name="operation_id" value="{_esc(revert_op)}" required spellcheck="false"/>',
                  span2=True,
              )}
              {field_wrap(
                  "lc-revert-reason", "Reason for revert",
                  f'<textarea id="lc-revert-reason" name="reason" required maxlength="2000">{_esc(revert_reason)}</textarea>',
                  span2=True,
              )}
            </div>
            <div class="actions">
              <button type="submit" class="secondary">Review revert</button>
              <a class="btn secondary" href="/lifecycle/history">Browse operation history</a>
            </div>
          </form>
        </div>
        {LIFECYCLE_FORM_JS_TAG}
        """
        return _page(
            "Scoring & history",
            body,
            "/lifecycle",
            subtitle="Preview audited scoring policy updates, historical roster repairs, and compensating reverts.",
            bot=bot_obj(),
            status=status,
        )

    @app.get("/lifecycle")
    def lifecycle_page(revert_op: str = "", _: None = Depends(auth)):
        return render_lifecycle(revert_op=(revert_op or "").strip())

    @app.post("/lifecycle/scoring/preview")
    async def scoring_preview(request: Request, _: None = Depends(auth)):
        form = await request.form()
        editions = list(dict.fromkeys(str(x) for x in form.getlist("edition_ids") if str(x)))
        identities = list(dict.fromkeys(str(x) for x in form.getlist("identity_ids") if str(x)))
        draft = {
            k: str(form.get(k) or "")
            for k in (
                "policy_target",
                "application",
                "all_editions",
                "points_override",
                "clear_override",
                "years",
                "date_field",
                "date_from",
                "date_until",
                "include_open",
                "include_overrides",
                "reason",
                "base_easy",
                "base_medium",
                "base_hard",
                "base_ota_master",
                "multiplier_daily",
                "multiplier_weekly",
                "multiplier_monthly",
                "multiplier_yearly",
            )
        }
        draft["edition_ids"] = editions
        draft["identity_ids"] = identities
        try:
            reason = _reason(form)
            target, application = form.get("policy_target"), form.get("application")
            if target not in ("global", "scoped", "override") or application not in ("future", "retroactive"):
                raise HTTPException(400, "Choose a policy target and application scope.")
            known = {str(c.get("edition_id") or c["id"]) for c in catalog.list_challenges(include_retired=True)}
            if set(editions) - known:
                raise HTTPException(400, "Unknown edition in scope.")
            if target == "override" and not editions:
                raise HTTPException(400, "Select explicit editions for a historical change or override.")
            scope = {"retroactive": application == "retroactive"}
            if editions:
                scope["edition_ids"] = editions
            known_identities = {str(c.get("identity_id")) for c in catalog.list_challenges(include_retired=True)}
            if set(identities) - known_identities:
                raise HTTPException(400, "Unknown permanent identity in scope.")
            if identities:
                scope["identity_ids"] = identities
            if form.get("years"):
                try:
                    scope["years"] = sorted({int(y.strip()) for y in str(form["years"]).split(",")})
                    if any(y < 1 or y > 9999 for y in scope["years"]):
                        raise ValueError
                except ValueError as exc:
                    raise HTTPException(400, "Enter comma-separated catalog years.") from exc
            raw_date_field = form.get("date_field")
            if not raw_date_field and application == "future":
                raw_date_field = "started_at"
            if raw_date_field not in ("started_at", "completed_at"):
                raise HTTPException(400, "Choose attempt start or actual completion for the date filter.")
            scope["date_field"] = raw_date_field
            for key in ("date_from", "date_until"):
                value = _instant(form.get(key), key.replace("_", " "))
                if value:
                    scope[key] = value
            if scope.get("date_from") and scope.get("date_until") and scope["date_from"] >= scope["date_until"]:
                raise HTTPException(400, "The exclusive date limit must follow the start.")
            policy = {}
            if target == "override":
                if form.get("clear_override") == "yes":
                    if str(form.get("points_override") or "").strip():
                        raise HTTPException(400, "Choose either an absolute override or explicitly clear it.")
                    policy["points_override"] = None
                else:
                    policy["points_override"] = _number(form.get("points_override"), "Override", integer=True)
            else:
                for field, prefix, values in (
                    ("base_points", "base_", ("easy", "medium", "hard", "ota_master")),
                    ("multipliers", "multiplier_", DURATIONS[:-1]),
                ):
                    changes = {
                        key: _number(form[prefix + key], key, integer=True)
                        for key in values
                        if str(form.get(prefix + key) or "").strip()
                    }
                    if changes:
                        policy[field] = changes
                if not policy:
                    raise HTTPException(400, "Supply at least one shared policy value to change.")
                if str(form.get("points_override") or "").strip() or form.get("clear_override"):
                    raise HTTPException(400, "Choose the edition override target to change or clear an override.")
                if target == "global":
                    if editions or identities or scope.get("years"):
                        raise HTTPException(400, "Choose the scoped formula target to select editions, identities or years.")
                    if form.get("all_editions") != "yes":
                        raise HTTPException(400, "Explicitly select all editions for a shared default change.")
                elif form.get("all_editions") == "yes" or not (editions or identities or scope.get("years")):
                    raise HTTPException(400, "Select editions, identities or years for a scoped formula and leave all editions unchecked.")
            if application == "future" and form.get("include_open") == "yes":
                raise HTTPException(400, "To include existing open attempts, choose retroactive application and review its explicit scope.")
            preview = _call(
                _service("scoring").preview_recalculation,
                policy,
                scope,
                include_open=form.get("include_open") == "yes",
                include_overrides=form.get("include_overrides") == "yes",
            )
        except HTTPException as exc:
            if exc.status_code == 400:
                return render_lifecycle(err=str(exc.detail), draft=draft, status=400)
            raise
        return remember("scoring", preview, reason, "/lifecycle", _scoring_summary(preview))

    @app.post("/lifecycle/challenges/{cid}/preview")
    async def lifecycle_preview(cid: str, request: Request, _: None = Depends(auth)):
        form = await request.form()
        lc_draft = {k: str(form.get(k) or "") for k in ("action", "identity", "effective_at", "reason")}
        item = catalog.get_challenge(cid)
        if not item:
            raise HTTPException(404, "Challenge not found.")
        back_url = f"/challenges/{url_path(cid)}"
        try:
            reason = _reason(form)
            action = form.get("action")
            if action not in ("retire", "restore", "cancel_restore") or form.get("identity") not in ("0", "1"):
                raise HTTPException(400, "Choose retirement/restoration and edition/identity scope.")
            identity = form["identity"] == "1"
            effective = _instant(form.get("effective_at"), "effective time")
            if action == "cancel_restore":
                if effective:
                    raise HTTPException(400, "Cancellation is immediate; leave effective time blank.")
                state = _lifecycle_state(cid, identity)
                payload = dict(
                    challenge_id=cid,
                    action=action,
                    identity=identity,
                    effective_at=None,
                    affected_records=state,
                    version=_fingerprint(state),
                )
                summary = _challenge_lifecycle_summary(
                    state.get("affected_editions") or [item],
                    action=action,
                    effective_at=None,
                    note="Cancels any pending scheduled restoration immediately. Current retirement/active state and completion history remain intact.",
                )
                return remember("lifecycle", payload, reason, back_url, summary, nav_path="/challenges")
            preview = _call(
                _service("catalog_admin").preview_lifecycle,
                cid,
                action=action,
                identity=identity,
                effective_at=effective,
                reason=reason,
            )
        except HTTPException as exc:
            if exc.status_code == 400 and hasattr(app.state, "render_challenge_one"):
                return app.state.render_challenge_one(
                    cid,
                    lifecycle_err=str(exc.detail),
                    lifecycle_draft=lc_draft,
                    status=400,
                )
            raise
        affected_editions = (
            [c for c in catalog.list_challenges(include_retired=True) if c.get("identity_id") == item.get("identity_id")]
            if identity
            else [item]
        )
        summary = _challenge_lifecycle_summary(
            affected_editions,
            action=action,
            effective_at=effective,
            note="Review current progress/award effects and, for a future boundary, the explicitly labeled forecast based only on already-known clears. Existing attempt deadlines and earned roster receipts are preserved.",
        )
        return remember(
            "catalog_lifecycle",
            preview,
            reason,
            back_url,
            summary,
            nav_path="/challenges",
        )

    async def preview_attempt(request, attempt_id):
        from app.web.app import _date_time_to_iso, _iso_to_date_time

        form = await request.form()
        item = attempts.get_attempt(attempt_id)
        if not item:
            raise HTTPException(404, "Attempt not found.")
        filt = str(form.get("filter") or "all")
        q_val = str(form.get("q") or "")
        page_val = str(form.get("page") or "")
        back_url = url_with(
            f"/attempts/{int(attempt_id)}",
            filter=None if filt == "all" else filt,
            q=q_val or None,
            page=page_val if page_val and page_val != "1" else None,
        )
        try:
            reason = _reason(form)
            changes = {}
            for field in ("status", "verify_method", "param", "content", "note"):
                if field in form and str(form[field]) != str(item.get(field) or ""):
                    changes[field] = str(form[field])
            for field, prefix in (("started_at", "started"), ("ends_at", "ends"), ("actual_completed_at", "completed")):
                if prefix + "_date" not in form:
                    continue
                day, clock = str(form.get(prefix + "_date") or ""), str(form.get(prefix + "_time") or "")
                if (day, clock) == _iso_to_date_time(item.get(field), seconds=field == "actual_completed_at"):
                    continue  # Preserve unknown facts and original sub-minute precision.
                if not day:
                    raise HTTPException(400, "Use an explicit status correction to void a completion; dates cannot be silently erased.")
                value = _date_time_to_iso(day, clock)
                if not value:
                    raise HTTPException(400, f"Enter a valid {prefix} date and time.")
                changes[field] = value
            for field in ("confirmed_at", "verified_at"):
                if str(form.get(field) or "").strip() and str(form[field]) != str(item.get(field) or ""):
                    changes[field] = _instant(form[field], field)
            if str(form.get("evidence_json") or "").strip():
                try:
                    value = json.loads(str(form["evidence_json"]))
                    if not isinstance(value, (dict, list)):
                        raise ValueError
                except ValueError as exc:
                    raise HTTPException(400, "Evidence must be a JSON object or list.") from exc
                changes["evidence_json"] = json.dumps(value, ensure_ascii=False)
            for field in ("tier", "duration_group", "category"):
                if form.get("correction_" + field):
                    changes[field] = str(form["correction_" + field])
            if not changes:
                raise HTTPException(400, "No facts changed. Enter a correction to preview.")
            preview = _call(
                _service("lifecycle").preview_correction,
                attempt_id,
                changes,
                recompute_deadline=form.get("recompute_deadline") == "yes",
                exception_reason=str(form.get("exception_reason") or "").strip() or None,
            )
        except HTTPException as exc:
            if exc.status_code == 400 and hasattr(app.state, "render_attempt_edit"):
                draft = {k: str(form.get(k) or "") for k in form.keys()}
                return app.state.render_attempt_edit(
                    attempt_id,
                    err=str(exc.detail),
                    draft=draft,
                    filter=filt,
                    q=q_val,
                    page=int(page_val) if page_val.isdigit() else 1,
                    status=400,
                )
            raise
        return remember(
            "correction",
            preview,
            reason,
            back_url,
            _correction_preview_summary(preview, changes),
            nav_path="/",
        )

    app.state.preview_attempt_correction = preview_attempt

    @app.post("/lifecycle/apply")
    async def apply_preview(request: Request, _: None = Depends(auth)):
        form = await request.form()
        token = str(form.get("token") or "")
        with receipts_store.lock:
            receipt = receipts_store.get(token)
            if not receipt or receipt["actor"] != actor():
                raise HTTPException(403, "Preview expired or unavailable. Create a fresh preview.")
            if form.get("confirmed") != "yes":
                raise HTTPException(400, "Confirm the reviewed operation.")
            # Serialize repeated clicks, retaining the ID and result for idempotent retries.
            if "result" not in receipt:
                payload, kind = receipt["payload"], receipt["kind"]
                kwargs = dict(actor=receipt["actor"], reason=receipt["reason"], operation_id=receipt["operation_id"])
                if kind == "scoring":
                    result = _call(_service("scoring").apply_recalculation, payload, **kwargs)
                elif kind == "correction":
                    result = _call(_service("lifecycle").apply_correction, payload, **kwargs)
                elif kind == "roster":
                    result = _call(_service("rosters").apply_repair, payload, **kwargs)
                elif kind == "catalog":
                    result = _call(_service("catalog_admin").apply_definition, payload, **kwargs)
                elif kind == "catalog_import":
                    result = _call(_service("catalog_import").apply_import, payload, **kwargs)
                elif kind == "catalog_lifecycle":
                    result = _call(_service("catalog_admin").apply_lifecycle, payload, **kwargs)
                elif kind == "lifecycle":
                    if _fingerprint(_lifecycle_state(payload["challenge_id"], payload["identity"])) != payload["version"]:
                        raise HTTPException(409, "Stale lifecycle preview. Review the current editions again.")
                    fn = getattr(_service("lifecycle"), payload["action"] + "_challenge")
                    result = _call(
                        fn,
                        payload["challenge_id"],
                        identity=payload["identity"],
                        effective_at=payload["effective_at"],
                        **kwargs,
                    )
                elif kind == "revert":
                    if _fingerprint(_revert_state(payload["original_operation_id"])) != payload["version"]:
                        raise HTTPException(409, "Stale revert preview. Review intervening scoring changes again.")
                    result = _call(
                        _service("scoring").revert_operation,
                        payload["original_operation_id"],
                        actor=receipt["actor"],
                        reason=receipt["reason"],
                        revert_operation_id=receipt["operation_id"],
                    )
                else:
                    raise HTTPException(400, "Unsupported operation.")
                receipt["result"] = result
            body = (
                f'<div class="card">'
                f'<p class="msg" role="status">Operation applied successfully. Repeating this request is idempotent.</p>'
                f'<p class="mb-sm">Operation ID: <code>{receipt["operation_id"]}</code></p>'
                f'<p class="muted mb-0"><b>Reason:</b> {_esc(receipt["reason"])}</p>'
                f'<div class="actions">'
                f'<a class="btn" href="{_esc(receipt["back"])}">Back</a>'
                f'<a class="btn secondary" href="/lifecycle/history">Operation history</a>'
                f"</div></div>"
                + _details("Result JSON", receipt["result"], open=False)
            )
        nav_path = receipt.get("nav_path") or "/lifecycle"
        crumb_root = receipt.get("crumb_root") or ("Scoring & history", "/lifecycle")
        return _page(
            "Operation applied",
            body,
            nav_path,
            breadcrumbs=[crumb_root, ("Operation applied", "")],
            bot=bot_obj(),
        )

    @app.post("/lifecycle/revert/preview")
    async def revert_preview(request: Request, _: None = Depends(auth)):
        form = await request.form()
        original = str(form.get("operation_id") or "").strip()
        raw_reason = str(form.get("reason") or "")
        try:
            reason = _reason(form)
            if not original or len(original) > 200:
                raise HTTPException(400, "Enter a valid original operation ID.")
            state = _revert_state(original)
        except HTTPException as exc:
            if exc.status_code == 400:
                return render_lifecycle(
                    revert_err=str(exc.detail),
                    revert_op=original,
                    revert_reason=raw_reason,
                    status=400,
                )
            raise
        payload = dict(
            original_operation_id=original,
            version=_fingerprint(state),
            original_operation=state["operation"],
            affected_sources=state["affected_sources"],
        )
        return remember("revert", payload, reason, "/lifecycle", _revert_preview_summary(state))

    @app.get("/lifecycle/history")
    def operation_history(_: None = Depends(auth)):
        ops = _history("admin_operations")
        rows = []
        for op in ops:
            op_id = str(op.get("operation_id") or "")
            op_type = str(op.get("operation_type") or "")
            revertable = op_type in ("scoring", "recalculation", "scoring_recalculation")
            action_btn = (
                f'<a class="btn tiny" href="{_esc(url_with("/lifecycle", revert_op=op_id))}#revert-form">Revert…</a>'
                if revertable
                else '<span class="muted">—</span>'
            )
            rows.append(
                f"<tr>"
                f"<td class='muted'>{_esc(_human_when(op.get('created_at')))}</td>"
                f"<td class='mono'><code>{_esc(op_id)}</code></td>"
                f"<td><span class='badge'>{_esc(op_type)}</span></td>"
                f"<td class='mono'>{_esc(op.get('actor') or '—')}</td>"
                f"<td>{_esc(op.get('reason') or '—')}</td>"
                f"<td><div class='row-actions'>{action_btn}</div></td>"
                f"</tr>"
            )
        body = f"""
        <div class="toolbar">
          <div class="kpi-strip mb-0">
            <span class="kpi">Recorded operations <b>{len(ops)}</b></span>
          </div>
          <div class="toolbar-actions">
            <a class="btn secondary" href="/lifecycle">Back to Scoring &amp; history</a>
            <a class="btn secondary" href="/lifecycle/rosters">Daily sweep rosters</a>
          </div>
        </div>
        {table_card(
            ["When (UTC)", "Operation ID", "Type", "Actor", "Reason", "Action"],
            "".join(rows),
            '<div class="empty">No audited operations recorded yet.</div>',
        )}
        {_details("Raw operations JSON (latest 200)", ops, open=False)}
        """
        return _page(
            "Scoring operation history",
            body,
            "/lifecycle",
            subtitle="Most recent 200 audited operations. Original awards and signed adjustments remain in the ledger.",
            breadcrumbs=[("Scoring & history", "/lifecycle"), ("Operation history", "")],
            bot=bot_obj(),
        )

    @app.get("/lifecycle/challenges/{cid}/history")
    def challenge_history(cid: str, _: None = Depends(auth)):
        item = catalog.get_challenge(cid)
        if not item:
            raise HTTPException(404)
        revs = _history("definition_revisions", "challenge_id", cid)
        events = _history("lifecycle_events", "identity_id", item.get("identity_id"))
        rev_rows = "".join(
            f"<tr><td class='muted'>{_esc(_human_when(r.get('created_at')))}</td>"
            f"<td class='mono'>{_esc(r.get('id') or r.get('revision_id') or '—')}</td>"
            f"<td class='mono'>{_esc(r.get('actor') or '—')}</td>"
            f"<td>{_esc(r.get('reason') or '—')}</td></tr>"
            for r in revs
        )
        ev_rows = "".join(
            f"<tr><td class='muted'>{_esc(_human_when(e.get('created_at')))}</td>"
            f"<td>{status_badge(e.get('action') or e.get('new_state'))}</td>"
            f"<td class='mono'>{_esc(e.get('actor') or '—')}</td>"
            f"<td>{_esc(e.get('reason') or '—')}</td></tr>"
            for e in events
        )
        ch_href = f"/challenges/{url_path(cid)}"
        body = f"""
        <div class="toolbar">
          <div class="kpi-strip mb-0">
            <span class="kpi">State <b>{_esc(item.get('lifecycle_state') or 'active')}</b></span>
            <span class="kpi">Revisions <b>{len(revs)}</b></span>
            <span class="kpi">Lifecycle events <b>{len(events)}</b></span>
          </div>
          <div class="toolbar-actions">
            <a class="btn secondary" href="{_esc(ch_href)}">Back to challenge</a>
          </div>
        </div>
        {table_card(
            ["When (UTC)", "Revision", "Actor", "Reason"],
            rev_rows,
            '<div class="empty">No definition revisions recorded.</div>',
            title="Definition revisions",
        )}
        {table_card(
            ["When (UTC)", "Action", "Actor", "Reason"],
            ev_rows,
            '<div class="empty">No lifecycle events recorded.</div>',
            title="Lifecycle events",
        )}
        {_details("Current edition JSON", item, open=False)}
        {_details("Raw definition revisions JSON", revs, open=False)}
        {_details("Raw lifecycle events JSON", events, open=False)}
        """
        return _page(
            f"History · {item['title']}",
            body,
            "/challenges",
            subtitle_html=f'<span class="mono">{_esc(cid)}</span>',
            breadcrumbs=[("Challenges", "/challenges"), (item["title"], ch_href), ("History", "")],
            bot=bot_obj(),
        )

    @app.get("/lifecycle/attempts/{attempt_id}/history")
    def attempt_history(attempt_id: int, _: None = Depends(auth)):
        item = attempts.get_attempt(attempt_id)
        if not item:
            raise HTTPException(404)
        events = _history("attempt_events", "attempt_id", attempt_id)
        ev_rows = "".join(
            f"<tr><td class='muted'>{_esc(_human_when(e.get('created_at')))}</td>"
            f"<td><span class='badge'>{_esc(e.get('event_type') or e.get('kind') or 'event')}</span></td>"
            f"<td class='mono'>{_esc(e.get('actor') or '—')}</td>"
            f"<td>{_esc(e.get('reason') or e.get('note') or '—')}</td></tr>"
            for e in events
        )
        att_href = f"/attempts/{int(attempt_id)}"
        snap_rows = "".join(
            f"<tr><td class='mono'>{_esc(label)}</td>"
            f"<td class='muted'>{_esc(item.get(orig_key) or '—')}</td>"
            f"<td><b>{_esc(item.get(eff_key) or '—')}</b></td></tr>"
            for label, orig_key, eff_key in (
                ("Started (UTC)", "original_started_at", "started_at"),
                ("Deadline (UTC)", "original_ends_at", "ends_at"),
                ("Status", "status", "status"),
                ("Completed (UTC)", "actual_completed_at", "completed_at"),
            )
        )
        body = f"""
        <div class="toolbar">
          <div class="kpi-strip mb-0">
            <span class="kpi">Status <b>{_esc(item.get('status') or '—')}</b></span>
            <span class="kpi">Events <b>{len(events)}</b></span>
          </div>
          <div class="toolbar-actions">
            <a class="btn secondary" href="{_esc(att_href)}">Back to attempt #{int(attempt_id)}</a>
          </div>
        </div>
        {table_card(
            ["Fact", "Original / recorded", "Current effective"],
            snap_rows,
            "",
            title="Original vs effective facts",
        )}
        {table_card(
            ["When (UTC)", "Event", "Actor", "Reason"],
            ev_rows,
            '<div class="empty">No correction or status events recorded yet.</div>',
            title="Correction and status events",
        )}
        {_details("Full attempt record JSON", item, open=False)}
        {_details("Raw events JSON", events, open=False)}
        """
        return _page(
            f"Attempt #{int(attempt_id)} history",
            body,
            "/",
            breadcrumbs=[("Attempts", "/"), (f"Attempt #{int(attempt_id)}", att_href), ("History", "")],
            bot=bot_obj(),
        )

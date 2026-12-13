"""Achievement administration, using the shared authenticated admin UI."""

from __future__ import annotations

import asyncio
import json
import uuid
from io import BytesIO

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from PIL import Image, UnidentifiedImageError

from app.catalog import list_challenges
from app.services import achievements as ach
from app.web.assets import ACHIEVEMENT_RULE_JS_TAG
from app.web.ui import (
    TokenStore,
    _bool_check,
    _esc,
    _flash_html,
    _page,
    field_wrap,
    filter_chip,
    status_badge,
    table_card,
    url_path,
    url_with,
)

MAX_IMAGE_BYTES = 4 * 1024 * 1024


def _rule_summary(raw: str | None) -> str:
    try:
        obj = json.loads(raw or "{}")
    except (json.JSONDecodeError, TypeError):
        return "Invalid rule"
    if not isinstance(obj, dict):
        return "Custom rule"
    kind = str(obj.get("kind") or "")
    if kind == "clears":
        n = obj.get("count", 0)
        return f"{n} distinct clear{'s' if n != 1 else ''}"
    if kind == "formats":
        n = obj.get("count", 0)
        return f"{n} media format{'s' if n != 1 else ''}"
    if kind == "groups":
        groups = obj.get("groups") or []
        return f"{len(groups)} challenge group{'s' if len(groups) != 1 else ''}"
    return kind or "Custom rule"


def register_achievements(app, auth) -> None:
    tokens = TokenStore(max_items=256, ttl_seconds=1800.0)

    def token_field() -> str:
        return f'<input type="hidden" name="token" value="{tokens.issue()}"/>'

    def check_token(token: str) -> None:
        ok, _ = tokens.consume(token)
        if not ok:
            raise HTTPException(403, "This form has expired. Reload the page and try again.")

    def find(aid: str) -> dict:
        item = next(
            (item for item in ach.list_definitions(include_removed=True) if item["id"] == aid),
            None,
        )
        if item is None:
            raise HTTPException(404, "Achievement not found.")
        return item

    def fields(item: dict | None = None, *, id_prefix: str = "ach", invalid_field: str = "") -> str:
        item = item or {}
        images = ['<option value="">No image</option>']
        img_paths = []
        if ach.IMAGE_DIR.is_dir():
            img_paths.extend(ach.IMAGE_DIR.glob("*.png"))
        up_dir = ach.upload_dir()
        if up_dir.is_dir():
            img_paths.extend(up_dir.glob("*.png"))
        for path in sorted(img_paths):
            selected = " selected" if path.name == item.get("image_file") else ""
            images.append(f'<option value="{_esc(path.name)}"{selected}>{_esc(path.name)}</option>')
        raw_rule = item.get("rule_json")
        if raw_rule is None:
            rule = json.dumps({"kind": "clears", "count": 1}, indent=2)
        else:
            try:
                rule = json.dumps(json.loads(raw_rule), indent=2)
            except (json.JSONDecodeError, TypeError):
                rule = str(raw_rule)
        enabled_val = int(item.get("enabled", 1))
        pos_val = item.get("position", 0)
        rule_id = f"{id_prefix}-rule"
        rule_status_id = f"{id_prefix}-rule-status"
        rule_after = (
            '<div class="rule-presets">'
            f'<button type="button" class="btn tiny secondary" data-rule-preset="clears" data-rule-target="{_esc(rule_id)}">Preset: Distinct clears</button>'
            f'<button type="button" class="btn tiny secondary" data-rule-preset="formats" data-rule-target="{_esc(rule_id)}">Preset: Media formats</button>'
            f'<button type="button" class="btn tiny secondary" data-rule-preset="groups" data-rule-target="{_esc(rule_id)}">Preset: Challenge groups</button>'
            "</div>"
            f'<div id="{_esc(rule_status_id)}" class="rule-status" role="status" aria-live="polite"></div>'
        )
        return f"""
        {token_field()}
        <div class="grid">
          {field_wrap(
              f"{id_prefix}-title", "Title",
              f'<input id="{id_prefix}-title" name="title" maxlength="80" value="{_esc(item.get("title") or "")}" required spellcheck="true"/>',
              invalid=invalid_field == "title",
              span2=True,
          )}
          {field_wrap(
              f"{id_prefix}-description", "Requirement",
              f'<textarea id="{id_prefix}-description" name="description" maxlength="500" required spellcheck="true">{_esc(item.get("description") or "")}</textarea>',
              invalid=invalid_field == "description",
              span2=True,
          )}
          {field_wrap(
              f"{id_prefix}-position", "Catalog order",
              f'<input id="{id_prefix}-position" name="position" type="number" min="0" max="100000" value="{_esc(pos_val)}"/>',
              invalid=invalid_field == "position",
          )}
          {field_wrap(
              f"{id_prefix}-enabled", "Visibility",
              f'<select id="{id_prefix}-enabled" name="enabled">'
              f'<option value="1"{" selected" if enabled_val else ""}>Published</option>'
              f'<option value="0"{" selected" if not enabled_val else ""}>Removed from cards and lists</option>'
              f"</select>",
          )}
          {field_wrap(
              rule_id, "Unlock rule (JSON)",
              f'<textarea id="{_esc(rule_id)}" class="tall" name="rule_json" rows="7" required spellcheck="false" '
              f'data-rule-input="1" data-rule-status="{_esc(rule_status_id)}">{_esc(rule)}</textarea>',
              after_html=rule_after,
              help_text="Changing the rule recalculates eligibility and unlock dates. Titles and images do not affect eligibility.",
              invalid=invalid_field == "rule_json",
              span2=True,
          )}
          {field_wrap(
              f"{id_prefix}-image", "Existing image",
              f'<select id="{id_prefix}-image" name="image_file">{"".join(images)}</select>',
              invalid=invalid_field == "image_file",
          )}
          {field_wrap(
              f"{id_prefix}-upload", "Upload replacement image",
              f'<input id="{id_prefix}-upload" type="file" name="image" accept="image/png,image/jpeg,image/webp"/>',
              help_text="Up to 4 MB and 1024 × 1024 pixels. Saved as a PNG.",
              invalid=invalid_field == "image",
          )}
        </div>
        """

    def render_list(
        *,
        request: Request,
        state: str = "all",
        q: str = "",
        saved: str = "",
        err: str = "",
        add_draft: dict | None = None,
        invalid_field: str = "",
        open_add: bool = False,
        open_import: bool = False,
        status: int = 200,
    ):
        sf = state if state in ("all", "published", "removed") else "all"
        needle = (q or "").strip()
        needle_l = needle.lower()
        all_items = ach.list_definitions(include_removed=True)
        earned_map = ach.earned_counts()
        n_all = len(all_items)
        n_pub = sum(1 for item in all_items if item.get("enabled"))
        n_rem = n_all - n_pub

        filtered = []
        for item in all_items:
            if sf == "published" and not item.get("enabled"):
                continue
            if sf == "removed" and item.get("enabled"):
                continue
            if needle_l:
                hay = f"{item['id']} {item['title']} {item['description']} {item.get('rule_json') or ''}".lower()
                if needle_l not in hay:
                    continue
            filtered.append(item)

        back_qs = {
            "state": None if sf == "all" else sf,
            "q": needle or None,
        }
        rows = []
        for item in filtered:
            aid = item["id"]
            aid_url = url_path(aid)
            edit_href = url_with(f"/achievements/{aid_url}", **back_qs)
            thumb = (
                f'<img class="thumb-sm" src="/achievements/{aid_url}/image" width="34" height="34" '
                f'alt="{_esc(item["title"])} artwork"/>'
                if item.get("image_file")
                else '<span class="thumb-sm thumb-empty" aria-hidden="true">✦</span>'
            )
            vis = status_badge("published", "Published") if item["enabled"] else status_badge("removed", "Removed")
            earned_n = earned_map.get(aid, 0)
            rows.append(
                f"<tr>"
                f"<td><div class='ach-cell'>{thumb}<div>"
                f"<a href='{_esc(edit_href)}'><b>{_esc(item['title'])}</b></a>"
                f"<span class='sub mono'>{_esc(aid)}</span></div></div></td>"
                f"<td>{_esc(item['description'])}</td>"
                f"<td class='muted'>{_esc(_rule_summary(item.get('rule_json')))}</td>"
                f"<td class='mono'>{earned_n}</td>"
                f"<td>{vis}</td>"
                f"<td><div class='row-actions'><a class='btn tiny' href='{_esc(edit_href)}'>Edit</a></div></td>"
                f"</tr>"
            )

        challenges = "".join(
            f'<li><code>{_esc(c["id"])}</code> — {_esc(c["title"])}</li>'
            for c in list_challenges()
        )
        clear_href = url_with("/achievements", state=None if sf == "all" else sf)
        empty_html = (
            f'<div class="empty">No achievements match these filters.'
            f'<div class="actions"><a class="btn secondary" href="/achievements">Clear filters</a></div></div>'
            if all_items
            else '<div class="empty">No achievements defined yet.</div>'
        )
        chips = (
            filter_chip(url_with("/achievements", q=needle or None), "All", sf == "all", count=n_all)
            + filter_chip(url_with("/achievements", state="published", q=needle or None), "Published", sf == "published", count=n_pub)
            + filter_chip(url_with("/achievements", state="removed", q=needle or None), "Removed", sf == "removed", count=n_rem)
        )
        body = f"""
        {_flash_html(saved=saved, err=err)}
        <form class="search-row" method="get" action="/achievements">
          <input type="hidden" name="state" value="{_esc(sf)}"/>
          <div class="grow field">
            <label for="q">Search</label>
            <input type="search" name="q" id="q" value="{_esc(needle)}"
              placeholder="Title, ID, requirement, rule…" spellcheck="false" autocomplete="off"/>
          </div>
          <div><button type="submit">Search</button></div>
          {f'<div><a class="btn secondary" href="{_esc(clear_href)}">Clear</a></div>' if needle else ''}
        </form>
        <div class="filters">{chips}</div>
        <div class="kpi-strip">
          <span class="kpi">Showing <b>{len(filtered)}</b></span>
          <span class="kpi">Published <b>{n_pub}</b></span>
          <span class="kpi">Removed <b>{n_rem}</b></span>
          <span class="pill">/ focuses search</span>
        </div>
        {table_card(
            ["Achievement", "Requirement", "Rule", "Earned", "Visibility", ""],
            "".join(rows),
            empty_html,
        )}
        <details class="block"{" open" if open_add else ""}>
          <summary>Add an achievement</summary>
          <div class="block-body">
            <p class="muted mb-md">A permanent, generic ID is generated automatically.</p>
            <form method="post" action="/achievements" enctype="multipart/form-data">
              {fields(add_draft, id_prefix="ach-add", invalid_field=invalid_field)}
              <div class="actions"><button type="submit">Add achievement</button></div>
            </form>
          </div>
        </details>
        <details class="block">
          <summary>Challenge IDs for unlock rules</summary>
          <div class="block-body"><ul class="challenge-id-list">{challenges}</ul></div>
        </details>
        <details class="block"{" open" if open_import else ""}>
          <summary>Export / import achievement catalog</summary>
          <div class="block-body stack">
            <div><a class="btn secondary" href="/achievements/catalog/export.yaml">Download catalog YAML</a></div>
            <p class="muted mb-0">Exports include published and removed definitions, not member data or artwork.
              Import merges by permanent ID; omitted entries are unchanged. Rules are recalculated.
              Importing an enabled definition can restore a removed achievement.
              Back up the catalog first. Referenced PNGs must already exist on this server.</p>
            <form method="post" action="/achievements/catalog/import" enctype="multipart/form-data" class="stack">
              {token_field()}
              {field_wrap(
                  "ach-catalog", "YAML catalog (up to 512 KB)",
                  '<input id="ach-catalog" type="file" name="catalog" accept=".yaml,.yml" required/>',
              )}
              {_bool_check(
                  "confirmed", False,
                  "I understand this updates existing definitions and recalculates eligibility.",
                  value="yes", required=True, id_="ach-import-confirm",
              )}
              <div class="actions"><button type="submit">Import catalog</button></div>
            </form>
          </div>
        </details>
        {ACHIEVEMENT_RULE_JS_TAG}
        """
        return _page(
            "Achievements",
            body,
            "/achievements",
            subtitle="Manage achievement definitions, unlock rules, and artwork.",
            bot=getattr(request.app.state, "bot", None),
            status=status,
        )

    def render_edit(
        *,
        request: Request,
        aid: str,
        item: dict,
        draft: dict | None = None,
        invalid_field: str = "",
        saved: str = "",
        err: str = "",
        state: str = "all",
        q: str = "",
        status: int = 200,
    ):
        aid_url = url_path(aid)
        back_href = url_with(
            "/achievements",
            state=None if (state or "all") == "all" else state,
            q=(q or "").strip() or None,
        )
        earned_n = ach.earned_counts().get(aid, 0)
        image = (
            f'<img class="thumb-lg" src="/achievements/{aid_url}/image" width="84" height="84" '
            f'alt="{_esc(item["title"])} artwork"/>'
            if item.get("image_file")
            else ""
        )
        vis_badge = (
            status_badge("published", "Published")
            if item.get("enabled")
            else status_badge("removed", "Removed")
        )
        form_data = draft if draft is not None else item
        body = f"""
        {_flash_html(saved=saved, err=err)}
        <div class="kpi-strip">
          <span class="kpi">Earned by <b>{earned_n}</b> member{'s' if earned_n != 1 else ''}</span>
          <span class="kpi">Rule <b>{_esc(_rule_summary(item.get('rule_json')))}</b></span>
        </div>
        <div class="card">
          <div class="ach-header">
            {image}
            <div>
              <p class="mono mb-sm">ID: <code>{_esc(aid)}</code></p>
              <p class="muted mb-0">This ID never changes when you rename or replace the artwork.</p>
            </div>
          </div>
          <form method="post" action="/achievements/{aid_url}" enctype="multipart/form-data">
            <input type="hidden" name="state" value="{_esc(state)}"/>
            <input type="hidden" name="q" value="{_esc(q)}"/>
            {fields(form_data, id_prefix="ach-edit", invalid_field=invalid_field)}
            <div class="actions">
              <button type="submit">Save</button>
              <a class="btn secondary" href="{_esc(back_href)}">Back</a>
            </div>
          </form>
          <div class="actions-split">
            <span class="muted">Removing hides this achievement from cards and lists while retaining unlock history.</span>
            <form method="post" action="/achievements/{aid_url}/remove">
              {token_field()}
              <button class="danger" type="submit" data-confirm="Remove this achievement from cards and lists? Unlock history will be kept.">Remove achievement</button>
            </form>
          </div>
        </div>
        {ACHIEVEMENT_RULE_JS_TAG}
        """
        return _page(
            item["title"],
            body,
            "/achievements",
            title_badges=vis_badge,
            subtitle_html=f'<span class="mono">{_esc(aid)}</span>',
            breadcrumbs=[("Achievements", back_href), (item["title"], "")],
            bot=getattr(request.app.state, "bot", None),
            status=status,
        )

    @app.get("/achievements")
    def achievements_page(
        request: Request,
        state: str = "all",
        q: str = "",
        saved: str = "",
        _: None = Depends(auth),
    ):
        return render_list(request=request, state=state, q=q, saved=saved)

    @app.get("/achievements/catalog/export.yaml")
    def achievement_export(_: None = Depends(auth)):
        return Response(
            ach.export_catalog(),
            media_type="application/yaml",
            headers={"Content-Disposition": 'attachment; filename="achievements.yaml"'},
        )

    @app.post("/achievements/catalog/import")
    async def achievement_import(
        request: Request,
        token: str = Form(""),
        confirmed: str = Form(""),
        catalog: UploadFile = File(...),
        _: None = Depends(auth),
    ):
        check_token(token)
        if confirmed != "yes":
            return render_list(
                request=request,
                err="Confirm the catalog import before continuing.",
                open_import=True,
                status=400,
            )
        content = await catalog.read(ach.MAX_CATALOG_BYTES + 1)
        try:
            count = await asyncio.to_thread(ach.import_catalog, content)
        except ValueError as exc:
            return render_list(
                request=request,
                err=str(exc),
                open_import=True,
                status=400,
            )
        return RedirectResponse(
            url_with("/achievements", saved=f"Imported {count} definitions."),
            status_code=303,
        )

    @app.get("/achievements/{aid}")
    def achievement_edit(
        aid: str,
        request: Request,
        saved: str = "",
        state: str = "all",
        q: str = "",
        _: None = Depends(auth),
    ):
        item = find(aid)
        return render_edit(
            request=request,
            aid=aid,
            item=item,
            saved="Saved." if saved in ("1", "true") else saved,
            state=state,
            q=q,
        )

    async def save(aid, title, description, rule_json, image_file, enabled, position, image):
        uploaded = None
        try:
            if image and image.filename:
                data = await image.read(MAX_IMAGE_BYTES + 1)
                if len(data) > MAX_IMAGE_BYTES:
                    raise ValueError("The image must be 4 MB or smaller.")
                with Image.open(BytesIO(data)) as source:
                    if source.format not in ("PNG", "JPEG", "WEBP"):
                        raise ValueError("Upload a PNG, JPEG, or WebP image.")
                    if source.width > 1024 or source.height > 1024:
                        raise ValueError("The image must be 1024 × 1024 pixels or smaller.")
                    source.load()
                    source = source.convert("RGBA")
                    source.thumbnail((128, 128), Image.Resampling.NEAREST)
                    ach.upload_dir().mkdir(parents=True, exist_ok=True)
                    uploaded = ach.upload_dir() / f"upload-{uuid.uuid4().hex}.png"
                    source.save(uploaded)
                    image_file = uploaded.name
            return await asyncio.to_thread(
                ach.save_definition,
                dict(
                    id=aid,
                    title=title,
                    description=description,
                    rule_json=rule_json,
                    image_file=image_file,
                    enabled=enabled,
                    position=position,
                ),
            )
        except (ValueError, UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            if uploaded:
                uploaded.unlink(missing_ok=True)
            raise ValueError(str(exc)) from exc

    def _guess_invalid(msg: str) -> str:
        low = msg.lower()
        if "title" in low:
            return "title"
        if "description" in low or "requirement" in low:
            return "description"
        if "image" in low or "png" in low or "1024" in low or "4 mb" in low:
            return "image_file" if "exist" in low or "invalid image file" in low else "image"
        if "rule" in low or "json" in low or "count" in low or "group" in low or "clears" in low:
            return "rule_json"
        return ""

    @app.post("/achievements")
    async def achievement_add(
        request: Request,
        token: str = Form(""),
        title: str = Form(...),
        description: str = Form(...),
        rule_json: str = Form(...),
        image_file: str = Form(""),
        enabled: int = Form(1),
        position: int = Form(0),
        image: UploadFile | None = File(None),
        _: None = Depends(auth),
    ):
        draft = {
            "title": title,
            "description": description,
            "rule_json": rule_json,
            "image_file": image_file,
            "enabled": enabled,
            "position": position,
        }
        ok, _ = tokens.consume(token)
        if not ok:
            return render_list(
                request=request,
                err="This form expired or was already submitted. Review your draft below and submit again.",
                add_draft=draft,
                open_add=True,
                status=403,
            )
        try:
            aid = await save(None, title, description, rule_json, image_file, enabled, position, image)
        except ValueError as exc:
            return render_list(
                request=request,
                err=str(exc),
                add_draft=draft,
                invalid_field=_guess_invalid(str(exc)),
                open_add=True,
                status=400,
            )
        return RedirectResponse(f"/achievements/{url_path(aid)}?saved=1", status_code=303)

    @app.post("/achievements/{aid}")
    async def achievement_save(
        aid: str,
        request: Request,
        token: str = Form(""),
        title: str = Form(...),
        description: str = Form(...),
        rule_json: str = Form(...),
        image_file: str = Form(""),
        enabled: int = Form(1),
        position: int = Form(0),
        state: str = Form("all"),
        q: str = Form(""),
        image: UploadFile | None = File(None),
        _: None = Depends(auth),
    ):
        item = find(aid)
        draft = {
            **item,
            "title": title,
            "description": description,
            "rule_json": rule_json,
            "image_file": image_file,
            "enabled": enabled,
            "position": position,
        }
        ok, _ = tokens.consume(token)
        if not ok:
            return render_edit(
                request=request,
                aid=aid,
                item=item,
                draft=draft,
                err="This form expired or was already submitted. Review your edits below and save again.",
                state=state,
                q=q,
                status=403,
            )
        try:
            await save(aid, title, description, rule_json, image_file, enabled, position, image)
        except ValueError as exc:
            return render_edit(
                request=request,
                aid=aid,
                item=item,
                draft=draft,
                invalid_field=_guess_invalid(str(exc)),
                err=str(exc),
                state=state,
                q=q,
                status=400,
            )
        dest = url_with(
            f"/achievements/{url_path(aid)}",
            saved="1",
            state=None if (state or "all") == "all" else state,
            q=(q or "").strip() or None,
        )
        return RedirectResponse(dest, status_code=303)

    @app.post("/achievements/{aid}/remove")
    def achievement_remove(aid: str, token: str = Form(""), _: None = Depends(auth)):
        check_token(token)
        find(aid)
        ach.remove_definition(aid)
        return RedirectResponse(url_with("/achievements", saved="Achievement removed."), status_code=303)

    @app.get("/achievements/{aid}/image")
    def achievement_image(aid: str, _: None = Depends(auth)):
        path = ach.image_path(find(aid).get("image_file"))
        if not path or not path.is_file():
            raise HTTPException(404, "No artwork has been uploaded.")
        return FileResponse(path, media_type="image/png")

    @app.get("/api/achievements")
    def achievement_api(discord_id: str = "", _: None = Depends(auth)):
        items = ach.for_user(discord_id) if discord_id else ach.list_definitions(include_removed=True)
        return JSONResponse(items)

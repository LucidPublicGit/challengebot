"""Generic announcement composer; no catalog mutation or automatic posting."""

from __future__ import annotations

import logging
import sqlite3
from io import BytesIO

import discord
from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from PIL import Image, UnidentifiedImageError

from app.catalog import list_challenges
from app.catalog_announcements import IMAGE_DIR, announcement_text, text_chunks
from app.catalog_changes import change_draft, list_changes, mark_announced
from app.config import get_settings, merge_runtime
from app.db import db_session, get_all_settings
from app.services.rewards import resolve_announce_channel
from app.web.assets import register_inline_script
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
)

logger = logging.getLogger(__name__)
MAX_IMAGE_BYTES = 10 * 1024 * 1024
PHYSICAL_IMAGE = IMAGE_DIR / "physical-option-6.png"

_ANNOUNCEMENT_PREVIEW_JS_TAG = register_inline_script("""
(() => {
  const form = document.getElementById('announcement-form');
  if (!form) return;
  const title = document.getElementById('announcement-title');
  const message = document.getElementById('announcement-message');
  const image = document.getElementById('announcement-image');
  const upload = document.getElementById('announcement-upload');
  const preview = document.getElementById('preview-image');
  const previewTitle = document.getElementById('preview-title');
  const previewMsg = document.getElementById('preview-message');
  const counter = document.getElementById('announcement-counter');
  const uploadCue = document.getElementById('upload-field-cue');
  let objectURL = null;
  function refresh() {
    const t = title.value.trim();
    previewTitle.textContent = t || 'Untitled announcement';
    previewMsg.textContent = message.value || 'Start typing a message to preview it here.';
    if (counter) {
      const len = message.value.length;
      const posts = Math.max(1, Math.ceil(len / 1900));
      counter.textContent = len.toLocaleString() + ' / 12,000 chars · ~' + posts + (posts === 1 ? ' post' : ' posts');
    }
    const isUpload = image.value === 'upload';
    document.getElementById('upload-field').hidden = !isUpload;
    upload.disabled = !isUpload;
    upload.required = isUpload;
    if (uploadCue) uploadCue.textContent = isUpload ? 'Image upload input enabled.' : '';
    if (objectURL) { URL.revokeObjectURL(objectURL); objectURL = null; }
    let src = '';
    if (image.value === 'physical') src = '/announcements/physical-image';
    if (isUpload && upload.files.length) {
      objectURL = URL.createObjectURL(upload.files[0]); src = objectURL;
    }
    preview.hidden = !src;
    if (src) preview.src = src; else preview.removeAttribute('src');
  }
  form.addEventListener('input', refresh);
  form.addEventListener('change', refresh);
  refresh();
})();
""")


def register_announcements(app, auth) -> None:
    # Thread-safe one-use form tokens prevent CSRF and double-submit/reload duplicates.
    tokens = TokenStore(max_items=128, ttl_seconds=1800.0)

    def composer(
        *,
        title="",
        message="",
        image="none",
        channel_id="",
        error="",
        sent="",
        status=200,
        bot=None,
        change_ids=(),
        invalid_field="",
    ):
        token = tokens.issue(tuple(change_ids))
        with db_session() as conn:
            runtime = merge_runtime(get_settings(), get_all_settings(conn))
        options = ['<option value="">Configured announcement channel</option>']
        known = set()
        for guild in getattr(bot, "guilds", []) or []:
            for channel in guild.text_channels:
                value = str(channel.id)
                known.add(value)
                selected = " selected" if value == channel_id else ""
                options.append(
                    f'<option value="{value}"{selected}>'
                    f'{_esc(guild.name)} / #{_esc(channel.name)}</option>'
                )
        if channel_id and channel_id not in known:
            options.append(
                f'<option value="{_esc(channel_id)}" selected>{_esc(channel_id)}</option>'
            )
        images = "".join(
            f'<option value="{value}"{" selected" if image == value else ""}>{label}</option>'
            for value, label in (
                ("none", "No image"),
                ("physical", "体力チャレンジ — selected Physical banner"),
                ("upload", "Upload another image"),
            )
        )
        pending_count = len(list_changes(pending_only=True))
        tracking_notice = (
            f'<p class="msg" role="status" aria-live="polite">{len(change_ids)} tracked changes are included. '
            "They will be marked announced only after all posts succeed.</p>"
            if change_ids
            else ""
        )
        default_channel = _esc(runtime.get("announce_channel_id") or "not configured")
        body = f"""
        {_flash_html(saved=sent, err=error)}
        <div class="card">
          <div class="row row-center">
            <div>
              <h2>Start from a draft</h2>
              <p class="muted mb-sm">Use the approved image and current Physical challenge
                details, or draft from unannounced catalog changes, then edit anything before publishing.</p>
              <div class="toolbar-actions">
                <a class="btn" href="/announcements?preset=changes">Unannounced changes ({pending_count})</a>
                <a class="btn secondary" href="/announcements?preset=physical">Physical challenges draft</a>
                <a class="btn secondary" href="/announcements/history">Change history</a>
                <a class="btn secondary" href="/announcements">Blank announcement</a>
              </div>
            </div>
            <img class="draft-thumb" src="/announcements/physical-image" alt="Approved 体力チャレンジ banner"/>
          </div>
        </div>
        <div class="grid">
          <form id="announcement-form" class="card" method="post"
                action="/announcements" enctype="multipart/form-data">
            <h2>Compose</h2>
            {tracking_notice}
            <input type="hidden" name="token" value="{token}"/>
            {field_wrap(
                "announcement-title", "Title",
                f'<input id="announcement-title" name="title" value="{_esc(title)}" maxlength="256" required/>',
                invalid=invalid_field == "title",
            )}
            {field_wrap(
                "announcement-message", "Message",
                f'<textarea id="announcement-message" name="message" rows="14" maxlength="12000" required>{_esc(message)}</textarea>',
                help_html='<span id="announcement-counter"></span> · Discord Markdown is supported.',
                invalid=invalid_field == "message",
            )}
            {field_wrap(
                "announcement-image", "Image",
                f'<select id="announcement-image" name="image">{images}</select>',
                invalid=invalid_field == "image",
            )}
            <div id="upload-field" class="field">
              <label for="announcement-upload">Upload image</label>
              <input id="announcement-upload" type="file" name="upload" aria-describedby="announcement-upload-help"
                     accept="image/png,image/jpeg,image/webp,image/gif"{' aria-invalid="true"' if invalid_field == 'upload' else ''}/>
              <p class="field-help" id="announcement-upload-help">PNG, JPEG, WebP, or GIF. Maximum 10 MB or the server limit.</p>
            </div>
            <span id="upload-field-cue" class="sr-only" aria-live="polite"></span>
            {field_wrap(
                "announcement-channel", "Destination",
                f'<select id="announcement-channel" name="channel_id">{"".join(options)}</select>',
                help_html=f"Default channel ID: <code>{default_channel}</code>. No role or everyone pings. Publishing does not change the catalog.",
                invalid=invalid_field == "channel_id",
            )}
            <div class="mt-md">
              {_bool_check("confirmed", False, "I checked the preview and destination.", value="yes", required=True, id_="confirm-publish")}
            </div>
            <div class="actions">
              <button type="submit">Publish announcement</button>
            </div>
            <p class="field-help mt-sm">Nothing is sent until you publish. Form expires after 30 minutes. After an error, reselect any uploaded image before retrying.</p>
          </form>
          <section class="card" aria-labelledby="preview-heading">
            <h2 id="preview-heading">Preview — not published</h2>
            <h3 id="preview-title">{_esc(title) if title else "Untitled announcement"}</h3>
            <img id="preview-image" class="preview-img" alt="Announcement image preview" hidden/>
            <div id="preview-message" class="preview-body">{_esc(message)}</div>
            <p class="field-help mt-md">Preview shows raw Markdown. Discord formats it when sent;
              long messages are split into multiple posts.</p>
          </section>
        </div>
        {_ANNOUNCEMENT_PREVIEW_JS_TAG}
        """
        return _page(
            "Announcements",
            body,
            "/announcements",
            status=status,
            subtitle="Compose any announcement, preview it, then publish to Discord.",
            bot=bot,
        )

    @app.get("/announcements")
    def announcement_page(request: Request, preset: str = "", _: None = Depends(auth)):
        draft = {}
        if preset == "changes":
            message, ids = change_draft()
            physical_added = any(
                c["id"] in ids
                and c["change"] == "new"
                and c["after"].get("category") == "physical"
                for c in list_changes(pending_only=True)
            )
            draft = {
                "title": "Challenge catalog updates",
                "message": message,
                "image": "physical" if physical_added else "none",
                "change_ids": ids,
            }
        elif preset == "physical":
            items = list_challenges()
            year = max((c["year"] for c in items), default=2026)
            physical = [
                c for c in items if c["year"] == year and c.get("category") == "physical"
            ]
            draft = {
                "title": "New Physical challenges",
                "message": announcement_text(physical, "new"),
                "image": "physical",
            }
        return composer(bot=request.app.state.bot, **draft)

    @app.get("/announcements/history")
    def history(request: Request, _: None = Depends(auth)):
        events = list_changes(limit=100)
        pending_n = sum(1 for e in events if not e.get("announced_at"))
        rows = []
        for event in events:
            ch = event["after"] or event["before"]
            snapshots = _esc(
                "Before:\n"
                + (event["before_json"] or "Not captured / new entry")
                + "\n\nAfter:\n"
                + (event["after_json"] or "Removed")
            )
            chg_badge = status_badge(event["change"])
            ann_cell = (
                f"{status_badge('completed', 'Announced')}"
                f"<span class='sub'>{_esc(_human_when(event['announced_at']))}</span>"
                if event["announced_at"]
                else status_badge("pending", "Not announced")
            )
            note_html = f"<p class='muted mt-sm mb-0'>{_esc(event['note'])}</p>" if event.get("note") else ""
            rows.append(
                f"<tr>"
                f"<td class='muted'>{_esc(_human_when(event['created_at']))}</td>"
                f"<td>{chg_badge}</td>"
                f"<td><b>{_esc(ch['title'])}</b>"
                f"<span class='sub mono'>{_esc(event['challenge_id'])}</span>"
                f"<details class='block nested'><summary>Definition snapshots</summary>"
                f"<div class='block-body'><pre class='evidence mono'>{snapshots}</pre>{note_html}</div></details></td>"
                f"<td>{ann_cell}</td>"
                f"</tr>"
            )
        body = f"""
        <div class="toolbar">
          <div class="kpi-strip mb-0">
            <span class="kpi">Recorded <b>{len(events)}</b></span>
            <span class="kpi">Unannounced <b>{pending_n}</b></span>
          </div>
          <div class="toolbar-actions">
            <a class="btn" href="/announcements?preset=changes">Draft unannounced changes</a>
            <a class="btn secondary" href="/announcements">Back to composer</a>
          </div>
        </div>
        {table_card(
            ["Recorded (UTC)", "Change", "Challenge", "Announced (UTC)"],
            "".join(rows),
            '<div class="empty">No catalog changes recorded yet.</div>',
        )}
        """
        return _page(
            "Change history",
            body,
            "/announcements",
            subtitle="Latest 100 recorded catalog changes. Removed definitions remain here.",
            breadcrumbs=[("Announcements", "/announcements"), ("Change history", "")],
            bot=getattr(request.app.state, "bot", None),
        )

    @app.get("/announcements/physical-image")
    def physical_image(_: None = Depends(auth)):
        if not PHYSICAL_IMAGE.is_file():
            raise HTTPException(404, "Physical banner image not found.")
        return FileResponse(PHYSICAL_IMAGE, media_type="image/png")

    @app.post("/announcements")
    async def publish(
        request: Request,
        title: str = Form(""),
        message: str = Form(""),
        image: str = Form("none"),
        channel_id: str = Form(""),
        token: str = Form(""),
        confirmed: str = Form(""),
        upload: UploadFile | None = File(None),
        _: None = Depends(auth),
    ):
        ok, change_ids = tokens.consume(token)
        bot = request.app.state.bot
        title, message, channel_id = title.strip(), message.strip(), channel_id.strip()
        if not ok:
            return composer(
                title=title,
                message=message,
                image=image if image in ("none", "physical", "upload") else "none",
                channel_id=channel_id,
                error="Form expired or already submitted. Your draft is preserved below — review and publish again.",
                status=403,
                bot=bot,
            )
        posted = 0
        file = None
        try:
            if not title or len(title) > 256 or not message or len(message) > 12000:
                raise ValueError("Enter a title (1–256 characters) and message (1–12,000 characters).")
            if confirmed != "yes":
                raise ValueError("Check the preview and destination, then confirm publishing.")
            if change_ids and not set(change_ids).issubset(
                {c["id"] for c in list_changes(pending_only=True)}
            ):
                raise ValueError("Some changes were already announced. Reload the unannounced changes draft.")
            if image not in ("none", "physical", "upload"):
                raise ValueError("Choose no image, the Physical banner, or an upload.")
            if channel_id and not channel_id.isdigit():
                raise ValueError("Choose a valid Discord channel.")
            if bot is None or not bot.is_ready():
                raise ValueError("Discord bot is not ready. Wait or start the bot, then try again.")
            target = await resolve_announce_channel(bot, channel_id=channel_id or None)
            if target is None:
                raise ValueError("Announcement channel not found. Check the channel setting and bot access.")
            if image == "upload":
                if upload is None:
                    raise ValueError("Choose an image to upload.")
                data = await upload.read(MAX_IMAGE_BYTES + 1)
                if len(data) > min(MAX_IMAGE_BYTES, target.guild.filesize_limit):
                    raise ValueError("Image exceeds the upload limit. Choose a smaller image.")
                try:
                    with Image.open(BytesIO(data)) as picture:
                        extension = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp", "GIF": "gif"}.get(picture.format)
                        picture.verify()
                    if not extension:
                        raise ValueError("Use a PNG, JPEG, WebP, or GIF image.")
                except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
                    raise ValueError("Invalid image. Use a PNG, JPEG, WebP, or GIF.") from exc
                file = discord.File(BytesIO(data), filename=f"announcement.{extension}")
            elif image == "physical":
                if not PHYSICAL_IMAGE.is_file():
                    raise ValueError("Physical banner image is missing on the server.")
                if PHYSICAL_IMAGE.stat().st_size > target.guild.filesize_limit:
                    raise ValueError("Physical banner exceeds this server's upload limit.")
                file = discord.File(PHYSICAL_IMAGE)
            embed = discord.Embed(title=title, color=0xF5B041)
            kwargs = {"embed": embed, "allowed_mentions": discord.AllowedMentions.none()}
            if file:
                kwargs["file"] = file
                embed.set_image(url=f"attachment://{file.filename}")
            await target.send(**kwargs)
            posted += 1
            for chunk in text_chunks(message):
                await target.send(chunk, allowed_mentions=discord.AllowedMentions.none())
                posted += 1
            if change_ids:
                mark_announced(change_ids)
        except ValueError as exc:
            msg = str(exc)
            low = msg.lower()
            inv = (
                "title" if "title" in low and not title
                else ("message" if "message" in low and not message
                      else ("channel_id" if "channel" in low
                            else ("upload" if "upload" in low or "image" in low else "")))
            )
            return composer(
                title=title,
                message=message,
                image=image,
                channel_id=channel_id,
                error=msg,
                status=400,
                bot=bot,
                change_ids=change_ids,
                invalid_field=inv,
            )
        except (discord.HTTPException, OSError, sqlite3.Error):
            logger.exception("web announcement failed")
            return composer(
                title=title,
                message=message,
                image=image,
                channel_id=channel_id,
                bot=bot,
                change_ids=change_ids,
                error=(
                    f"Publishing failed after {posted} message(s). Check Discord before retrying "
                    "to avoid duplicates; check bot permissions and reselect any uploaded image."
                ),
                status=502,
            )
        finally:
            if file:
                file.close()
            if upload:
                await upload.close()
        return composer(
            sent=f"Published to #{target.name}.",
            bot=bot,
        )

"""Design system stylesheet, CSP hashes, brand icon, and progressive-enhancement JS."""

from __future__ import annotations

import base64
import hashlib

_SCRIPT_HASHES: set[str] = set()
_STYLE_HASHES: set[str] = set()


def _sha256_token(source: str) -> str:
    digest = base64.b64encode(hashlib.sha256(source.encode("utf-8")).digest()).decode("ascii")
    return f"'sha256-{digest}'"


def register_inline_script(source: str) -> str:
    """Register a static inline script for CSP hash allowlisting."""
    _SCRIPT_HASHES.add(_sha256_token(source))
    return f"<script>{source}</script>"


def register_inline_style(source: str) -> str:
    """Register a static inline stylesheet for CSP hash allowlisting."""
    _STYLE_HASHES.add(_sha256_token(source))
    return f"<style>{source}</style>"


def csp_script_src() -> str:
    return " ".join(sorted(_SCRIPT_HASHES)) or "'none'"


def csp_style_src() -> str:
    hashes = " ".join(sorted(_STYLE_HASHES))
    return f"'self' {hashes}".strip() if hashes else "'self'"


FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0%" stop-color="#8da8ff"/>'
    '<stop offset="100%" stop-color="#5b7cfa"/>'
    '</linearGradient></defs>'
    '<rect width="32" height="32" rx="8" fill="#121726"/>'
    '<rect x="1" y="1" width="30" height="30" rx="7" fill="none" stroke="#2c3652" stroke-width="1.5"/>'
    '<path d="M9 17.2l4.4 4.4L23 11.2" fill="none" stroke="url(#g)" stroke-width="3.2" '
    'stroke-linecap="round" stroke-linejoin="round"/>'
    '<circle cx="23" cy="22" r="2.3" fill="#3dd68c"/>'
    '</svg>'
)

BRAND_MARK_SVG = (
    '<svg class="brand-mark" width="22" height="22" viewBox="0 0 32 32" aria-hidden="true" focusable="false">'
    '<rect width="32" height="32" rx="8" fill="#182038"/>'
    '<rect x="1" y="1" width="30" height="30" rx="7" fill="none" stroke="#37456b" stroke-width="1.5"/>'
    '<path d="M9 17.2l4.4 4.4L23 11.2" fill="none" stroke="#8da8ff" stroke-width="3.2" '
    'stroke-linecap="round" stroke-linejoin="round"/>'
    '<circle cx="23" cy="22" r="2.3" fill="#3dd68c"/>'
    '</svg>'
)

CSS = """
:root {
  --bg: #090b10;
  --surface: #11151f;
  --surface-2: #171d2b;
  --surface-3: #1f2638;
  --input-bg: #0b0e16;
  --ink: #edf0f7;
  --ink-soft: #cfd6e6;
  --muted: #98a2b8;
  --line: #262f42;
  --line-strong: #35415c;
  --accent: #82a0ff;
  --accent-strong: #5b7cfa;
  --accent-soft: rgba(130, 160, 255, .14);
  --ok: #3dd68c;
  --ok-soft: rgba(61, 214, 140, .14);
  --bad: #f2777e;
  --bad-soft: rgba(242, 119, 126, .14);
  --warn: #ecc678;
  --warn-soft: rgba(236, 198, 120, .14);
  --purple: #c59cff;
  --purple-soft: rgba(197, 156, 255, .15);
  --cyan: #5fd4e8;
  --cyan-soft: rgba(95, 212, 232, .14);
  --radius: 10px;
  --radius-sm: 7px;
  --shadow: 0 1px 2px rgba(0, 0, 0, .35), 0 8px 24px rgba(0, 0, 0, .2);
  --font: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
html { color-scheme: dark; }
*, *::before, *::after { box-sizing: border-box; }
body {
  margin: 0;
  font: 14px/1.48 var(--font);
  background: radial-gradient(1200px 420px at 20% -10%, rgba(91, 124, 250, .09), transparent 65%), var(--bg);
  color: var(--ink);
  min-height: 100vh;
}
a { color: var(--accent); text-decoration: none; transition: color .14s ease; }
a:hover { color: #b4c8ff; }
code {
  font-family: var(--mono);
  font-size: .82em;
  background: var(--surface-2);
  border: 1px solid var(--line);
  border-radius: 5px;
  padding: .08rem .35rem;
  color: var(--ink-soft);
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}
.skip {
  position: absolute;
  left: -999px;
  top: 0;
  background: var(--accent);
  color: #090b10;
  padding: .45rem .75rem;
  border-radius: 6px;
  z-index: 60;
  font-weight: 700;
}
.skip:focus { left: .6rem; top: .6rem; }

/* Header & primary navigation */
.top {
  position: sticky;
  top: 0;
  z-index: 30;
  backdrop-filter: blur(12px);
  background: rgba(9, 11, 16, .88);
  border-bottom: 1px solid var(--line);
}
.top-inner {
  max-width: 1280px;
  margin: 0 auto;
  padding: .55rem 1.15rem;
  display: flex;
  align-items: center;
  gap: .85rem;
}
.brand {
  display: inline-flex;
  align-items: center;
  gap: .45rem;
  font-weight: 700;
  letter-spacing: -.01em;
  color: var(--ink);
  white-space: nowrap;
  flex: 0 0 auto;
}
.brand:hover { color: var(--ink); }
.brand-mark { display: block; flex: 0 0 auto; }
.brand-tag {
  color: var(--muted);
  font-weight: 600;
  font-size: .72rem;
  text-transform: uppercase;
  letter-spacing: .06em;
  padding: .1rem .38rem;
  border-radius: 999px;
  background: var(--surface-2);
  border: 1px solid var(--line);
}
.nav {
  display: flex;
  gap: .2rem;
  flex-wrap: wrap;
  flex: 1 1 auto;
  min-width: 0;
}
.nav a {
  color: var(--muted);
  padding: .36rem .72rem;
  border-radius: 999px;
  font-weight: 600;
  font-size: .85rem;
  white-space: nowrap;
  transition: background-color .14s ease, color .14s ease, box-shadow .14s ease;
}
.nav a:hover { background: var(--surface-2); color: var(--ink); }
.nav a.active {
  background: var(--accent-soft);
  color: var(--ink);
  box-shadow: inset 0 0 0 1px rgba(130, 160, 255, .36);
}
.bot-status {
  display: inline-flex;
  align-items: center;
  gap: .38rem;
  padding: .22rem .58rem;
  border-radius: 999px;
  font-size: .75rem;
  font-weight: 600;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--muted);
  white-space: nowrap;
  flex: 0 0 auto;
}
.bot-status .dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--muted);
  flex: 0 0 auto;
}
.bot-status.online {
  color: var(--ok);
  border-color: rgba(61, 214, 140, .3);
  background: rgba(61, 214, 140, .08);
}
.bot-status.online .dot {
  background: var(--ok);
  box-shadow: 0 0 0 3px rgba(61, 214, 140, .2);
}
.bot-status.offline {
  color: var(--warn);
  border-color: rgba(236, 198, 120, .3);
  background: rgba(236, 198, 120, .08);
}
.bot-status.offline .dot { background: var(--warn); }

/* Main layout & typography */
.wrap {
  max-width: 1280px;
  margin: 0 auto;
  padding: 1.15rem 1.15rem 2.25rem;
}
.breadcrumb {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: .35rem;
  margin: 0 0 .5rem;
  font-size: .8rem;
  color: var(--muted);
}
.breadcrumb a { color: var(--muted); font-weight: 600; }
.breadcrumb a:hover { color: var(--ink); }
.breadcrumb .sep { opacity: .55; }
.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: .75rem;
  flex-wrap: wrap;
  margin-bottom: .85rem;
}
h1 {
  font-size: 1.32rem;
  line-height: 1.25;
  margin: 0;
  font-weight: 750;
  letter-spacing: -.015em;
  text-wrap: balance;
}
h1 .badge { vertical-align: middle; margin-left: .35rem; }
.page-sub {
  margin: .3rem 0 0;
  color: var(--muted);
  font-size: .87rem;
}
.page-sub a { font-weight: 600; }
h2 {
  font-size: .74rem;
  margin: 0 0 .65rem;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: .06em;
  font-weight: 700;
}
h3 { font-size: .98rem; margin: 0 0 .45rem; font-weight: 700; }

/* Surfaces & cards */
.card {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  padding: .95rem 1.05rem;
  margin-bottom: .85rem;
  box-shadow: var(--shadow);
}
.card.flush { padding: 0; overflow: hidden; }
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: .5rem;
  flex-wrap: wrap;
  padding: .75rem 1rem .55rem;
  border-bottom: 1px solid var(--line);
  background: rgba(255, 255, 255, .012);
}
.card-head h2 { margin: 0; }
.table-wrap { width: 100%; overflow-x: auto; }
.monitor-panel {
  background: linear-gradient(180deg, rgba(130, 160, 255, .06), rgba(23, 29, 43, .95));
  border: 1px dashed var(--line-strong);
  border-radius: var(--radius);
  padding: .8rem 1rem;
  margin-bottom: .75rem;
}
details.block {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  padding: .7rem 1rem;
  margin-bottom: .85rem;
  box-shadow: var(--shadow);
}
details.block.monitor {
  background: var(--surface-2);
  border-style: dashed;
  border-color: var(--line-strong);
  box-shadow: none;
}
details.block > summary {
  cursor: pointer;
  font-weight: 700;
  color: var(--ink);
  list-style: none;
  display: flex;
  align-items: center;
  gap: .5rem;
  flex-wrap: wrap;
  border-radius: 5px;
}
details.block > summary::-webkit-details-marker { display: none; }
details.block > summary::before {
  content: '▸';
  color: var(--muted);
  font-size: .85rem;
  transition: transform .15s ease;
}
details.block[open] > summary::before { content: '▾'; color: var(--accent); }
details.block .block-body { margin-top: .75rem; }
details.block.nested {
  background: var(--input-bg);
  box-shadow: none;
  padding: .45rem .65rem;
  margin: .45rem 0 0;
}

/* Grids, stacks & form sections */
.row { display: flex; gap: .65rem; flex-wrap: wrap; align-items: end; }
.row.row-center { align-items: center; }
.row > * { flex: 1 1 11rem; }
.grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .75rem .95rem; }
.grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: .75rem .95rem; }
.grid-4 { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: .65rem .85rem; }
.span-2 { grid-column: 1 / -1; }
.stack > * + * { margin-top: .75rem; }
.field { display: flex; flex-direction: column; gap: .25rem; }
.field + .field { margin-top: .75rem; }
.grid .field + .field, .grid-3 .field + .field, .grid-4 .field + .field { margin-top: 0; }
.field-help { margin: .15rem 0 0; color: var(--muted); font-size: .78rem; line-height: 1.4; }
.form-section {
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  padding: .85rem .95rem;
  margin: 0 0 .85rem;
  background: rgba(255, 255, 255, .012);
}
.form-section legend {
  padding: 0 .45rem;
  font-size: .74rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: .06em;
  color: var(--ink-soft);
}
.form-section[hidden] { display: none; }
.mt-0 { margin-top: 0; }
.mt-sm { margin-top: .45rem; }
.mt-md { margin-top: .75rem; }
.mb-0 { margin-bottom: 0; }
.mb-sm { margin-bottom: .5rem; }
.mb-md { margin-bottom: .75rem; }
.inline-err { color: var(--bad); font-weight: 600; }
.delta-pos { color: var(--ok); font-weight: 700; font-variant-numeric: tabular-nums; }
.delta-neg { color: var(--bad); font-weight: 700; font-variant-numeric: tabular-nums; }
.delta-zero { color: var(--muted); font-variant-numeric: tabular-nums; }

/* Tables */
table { width: 100%; border-collapse: collapse; font-size: .86rem; }
th, td {
  text-align: left;
  padding: .52rem .65rem;
  border-bottom: 1px solid var(--line);
  vertical-align: top;
}
tbody tr:last-child td { border-bottom: 0; }
th {
  color: var(--muted);
  font-weight: 700;
  font-size: .7rem;
  text-transform: uppercase;
  letter-spacing: .05em;
  background: rgba(255, 255, 255, .018);
  white-space: nowrap;
}
tbody tr { transition: background-color .12s ease; }
tbody tr:hover td { background: rgba(255, 255, 255, .025); }
tr.row-hot td { background: rgba(130, 160, 255, .065); }
tr.row-hot:hover td { background: rgba(130, 160, 255, .1); }
td .sub { display: block; color: var(--muted); font-size: .76rem; margin-top: .14rem; }
td .row-actions { display: flex; flex-wrap: wrap; gap: .32rem; align-items: center; }
td .row-actions form { display: inline; margin: 0; }
.num { text-align: right; font-variant-numeric: tabular-nums; }

/* Form controls */
label {
  display: block;
  font-size: .73rem;
  color: var(--muted);
  font-weight: 700;
  margin: 0;
  text-transform: uppercase;
  letter-spacing: .04em;
}
label .hint {
  font-weight: 500;
  text-transform: none;
  letter-spacing: 0;
  color: var(--muted);
}
input, select, textarea {
  width: 100%;
  padding: .46rem .6rem;
  border-radius: var(--radius-sm);
  border: 1px solid var(--line);
  background: var(--input-bg);
  color: var(--ink);
  font: inherit;
  transition: border-color .14s ease, box-shadow .14s ease;
}
input:hover, select:hover, textarea:hover { border-color: var(--line-strong); }
input[type=checkbox], input[type=radio] { width: auto; accent-color: var(--accent-strong); margin-right: .4rem; }
input:focus-visible, select:focus-visible, textarea:focus-visible,
button:focus-visible, a:focus-visible, .btn:focus-visible,
details.block > summary:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
  border-color: var(--accent);
}
input:focus:not(:focus-visible), select:focus:not(:focus-visible), textarea:focus:not(:focus-visible) {
  outline: none;
  border-color: var(--accent);
}
[aria-invalid="true"] {
  border-color: var(--bad);
  box-shadow: 0 0 0 1px rgba(242, 119, 126, .35);
}
textarea { min-height: 3.6rem; resize: vertical; }
textarea.tall { min-height: 7.5rem; font-family: var(--mono); font-size: .82rem; }
input[readonly] { opacity: .72; cursor: default; }

/* Accessible segmented radio group */
fieldset.seg-group {
  border: 0;
  padding: 0;
  margin: 0;
  min-width: 0;
}
fieldset.seg-group > legend {
  font-size: .73rem;
  color: var(--muted);
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: .04em;
  padding: 0;
  margin: 0 0 .28rem;
}
.seg {
  display: inline-flex;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--input-bg);
}
.seg label {
  position: relative;
  margin: 0;
  padding: 0;
  cursor: pointer;
  color: var(--muted);
  text-transform: none;
  letter-spacing: 0;
  font-size: .84rem;
  font-weight: 600;
  border-right: 1px solid var(--line);
}
.seg label:last-child { border-right: 0; }
.seg input {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}
.seg label span {
  display: block;
  padding: .42rem .82rem;
  transition: background-color .14s ease, color .14s ease;
}
.seg label:hover span { color: var(--ink); background: rgba(255, 255, 255, .03); }
.seg input:checked + span {
  color: var(--ink);
  background: var(--accent-soft);
  box-shadow: inset 0 -2px 0 var(--accent);
}
.seg input:focus-visible + span {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

/* Checkboxes */
.check-row {
  display: flex;
  align-items: flex-start;
  gap: .55rem;
  padding: .35rem 0;
  min-height: 2rem;
}
.check-row input[type=checkbox] {
  width: 1.05rem;
  height: 1.05rem;
  accent-color: var(--accent-strong);
  flex: 0 0 auto;
  margin: .15rem 0 0;
}
.check-row label {
  margin: 0;
  text-transform: none;
  letter-spacing: 0;
  font-size: .87rem;
  font-weight: 600;
  color: var(--ink);
  cursor: pointer;
}
.check-row .desc {
  display: block;
  font-size: .77rem;
  font-weight: 400;
  color: var(--muted);
  margin-top: .12rem;
}

/* Buttons */
button, .btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: .35rem;
  margin: 0;
  padding: .45rem .82rem;
  border-radius: var(--radius-sm);
  border: 1px solid transparent;
  background: var(--accent);
  color: #090b10;
  font-weight: 700;
  cursor: pointer;
  font: inherit;
  font-size: .84rem;
  line-height: 1.25;
  text-decoration: none;
  touch-action: manipulation;
  transition: background-color .14s ease, border-color .14s ease, color .14s ease, transform .08s ease;
}
button:hover, .btn:hover { background: #9cb5ff; color: #090b10; text-decoration: none; }
button:active, .btn:active { transform: translateY(1px); }
button:disabled, .btn:disabled { opacity: .55; cursor: wait; transform: none; }
button.secondary, .btn.secondary {
  background: var(--surface-2);
  color: var(--ink);
  border-color: var(--line);
}
button.secondary:hover, .btn.secondary:hover {
  background: var(--surface-3);
  border-color: var(--line-strong);
  color: var(--ink);
}
button.danger, .btn.danger {
  background: rgba(242, 119, 126, .08);
  color: var(--bad);
  border-color: rgba(242, 119, 126, .42);
}
button.danger:hover, .btn.danger:hover {
  background: rgba(242, 119, 126, .18);
  border-color: var(--bad);
  color: #ff9ba0;
}
td .row-actions button, .btn.tiny, button.tiny {
  padding: .28rem .58rem;
  font-size: .76rem;
  font-weight: 700;
  background: var(--surface-2);
  color: var(--accent);
  border: 1px solid var(--line);
}
td .row-actions button:hover, .btn.tiny:hover, button.tiny:hover {
  background: var(--accent-soft);
  border-color: rgba(130, 160, 255, .48);
  color: var(--ink);
}
.pager-disabled {
  opacity: .42;
  cursor: not-allowed;
  user-select: none;
}
.pager-disabled:hover {
  background: var(--surface-2);
  border-color: var(--line);
  color: var(--ink);
  transform: none;
}

/* Badges (Status, Tier, Verify, Category, Lifecycle) */
.badge {
  display: inline-flex;
  align-items: center;
  gap: .25rem;
  font-size: .69rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: .04em;
  padding: .15rem .48rem;
  border-radius: 999px;
  background: var(--surface-2);
  border: 1px solid var(--line);
  color: var(--ink-soft);
  white-space: nowrap;
}
.badge.active, .badge.verify-tadoku {
  color: #8cc2ff;
  background: rgba(91, 124, 250, .16);
  border-color: rgba(91, 124, 250, .32);
}
.badge.completed, .badge.linked, .badge.published, .badge.new, .badge.tier-easy {
  color: var(--ok);
  background: var(--ok-soft);
  border-color: rgba(61, 214, 140, .3);
}
.badge.expired, .badge.void, .badge.abandoned, .badge.unlinked, .badge.retired, .badge.removed {
  color: var(--bad);
  background: var(--bad-soft);
  border-color: rgba(242, 119, 126, .3);
}
.badge.scheduled, .badge.updated, .badge.pending, .badge.tier-hard, .badge.tier-special {
  color: var(--warn);
  background: var(--warn-soft);
  border-color: rgba(236, 198, 120, .32);
}
.badge.tier-medium {
  color: var(--cyan);
  background: var(--cyan-soft);
  border-color: rgba(95, 212, 232, .3);
}
.badge.tier-ota_master, .badge.verify-honor {
  color: var(--purple);
  background: var(--purple-soft);
  border-color: rgba(197, 156, 255, .32);
}
.badge.cat-physical {
  color: #5eead4;
  background: rgba(94, 234, 212, .12);
  border-color: rgba(94, 234, 212, .28);
}
.badge.cat-ota {
  color: var(--ink-soft);
  background: var(--surface-2);
  border-color: var(--line);
}

/* Alerts, pills, KPIs, filter bars & toolbars */
.muted { color: var(--muted); font-size: .83rem; }
.msg {
  color: #9df0c4;
  margin: 0 0 .75rem;
  padding: .6rem .8rem;
  border-radius: var(--radius-sm);
  background: rgba(61, 214, 140, .11);
  border: 1px solid rgba(61, 214, 140, .3);
}
.err {
  color: #ffadb2;
  margin: 0 0 .75rem;
  padding: .6rem .8rem;
  border-radius: var(--radius-sm);
  background: rgba(242, 119, 126, .11);
  border: 1px solid rgba(242, 119, 126, .34);
}
.kpi-strip {
  display: flex;
  flex-wrap: wrap;
  gap: .55rem;
  margin-bottom: .8rem;
  align-items: center;
}
.kpi {
  display: inline-flex;
  align-items: baseline;
  gap: .4rem;
  padding: .34rem .72rem;
  border-radius: var(--radius-sm);
  background: var(--surface);
  border: 1px solid var(--line);
  font-size: .78rem;
  color: var(--muted);
}
.kpi b {
  color: var(--ink);
  font-size: .92rem;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}
.pill {
  display: inline-flex;
  align-items: center;
  gap: .3rem;
  padding: .18rem .52rem;
  border-radius: 999px;
  background: var(--surface-2);
  border: 1px solid var(--line);
  font-size: .75rem;
  color: var(--muted);
}
.pill b { color: var(--ink); font-weight: 600; font-variant-numeric: tabular-nums; }
.actions {
  display: flex;
  gap: .5rem;
  flex-wrap: wrap;
  align-items: center;
  margin-top: .8rem;
}
.actions-split {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: .75rem;
  flex-wrap: wrap;
  margin-top: .85rem;
  padding-top: .75rem;
  border-top: 1px solid var(--line);
}
.toolbar {
  display: flex;
  justify-content: space-between;
  gap: .75rem;
  flex-wrap: wrap;
  align-items: center;
  margin-bottom: .75rem;
}
.toolbar-actions {
  display: flex;
  gap: .5rem;
  flex-wrap: wrap;
  align-items: center;
  margin: 0;
}
.sort-link {
  color: inherit;
  display: inline-flex;
  align-items: center;
  gap: .25rem;
}
.sort-link:hover { color: var(--ink); }
.sort-link.active { color: var(--accent); }
.mono { font-family: var(--mono); font-size: .81rem; }
.truncate { max-width: 17rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.stat-row { display: flex; gap: .45rem; flex-wrap: wrap; margin-bottom: .75rem; align-items: center; }

.filter-panel {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  padding: .75rem .9rem;
  margin-bottom: .85rem;
  display: flex;
  flex-direction: column;
  gap: .55rem;
}
.filter-groups {
  display: flex;
  flex-wrap: wrap;
  gap: .55rem 1.15rem;
  align-items: center;
}
.filter-group {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: .32rem;
}
.filter-lbl {
  font-size: .7rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: .05em;
  color: var(--muted);
  margin-right: .15rem;
}
.filters {
  display: flex;
  gap: .35rem;
  flex-wrap: wrap;
  align-items: center;
  margin-bottom: .75rem;
}
.filters a, .filter-group a {
  display: inline-flex;
  align-items: center;
  gap: .32rem;
  padding: .3rem .65rem;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--surface-2);
  color: var(--muted);
  font-weight: 600;
  font-size: .8rem;
  transition: border-color .14s ease, color .14s ease, background-color .14s ease;
}
.filters a:hover, .filter-group a:hover {
  color: var(--ink);
  border-color: var(--line-strong);
  background: var(--surface-3);
}
.filters a.on, .filter-group a.on {
  background: var(--accent-soft);
  color: var(--ink);
  border-color: rgba(130, 160, 255, .52);
}
.filters a .n, .filter-group a .n { font-variant-numeric: tabular-nums; opacity: .88; }

.search-row {
  display: flex;
  gap: .55rem;
  flex-wrap: wrap;
  align-items: end;
  margin-bottom: .7rem;
}
.search-row .grow { flex: 1 1 16rem; }
.search-row input[type=search] { min-width: 12rem; }
.search-row.compact { margin-bottom: 0; }

/* Poll bar */
.poll-bar {
  display: flex;
  gap: .85rem;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
}
.poll-bar .poll-meta { display: flex; flex-direction: column; gap: .2rem; min-width: 14rem; flex: 1 1 16rem; }
.poll-controls { display: flex; gap: .5rem; flex-wrap: wrap; align-items: center; }
.poll-timer {
  font-variant-numeric: tabular-nums;
  font-weight: 700;
  font-size: .96rem;
  color: var(--ink);
}
.poll-timer.due { color: var(--ok); }
.poll-mini { width: 100%; font-size: .8rem; }
.poll-mini td, .poll-mini th { padding: .36rem .5rem; font-size: .78rem; }

/* Sticky save bar, evidence, media, preview, pager, empty */
.sticky-save {
  position: sticky;
  bottom: 0;
  z-index: 15;
  margin: 1rem 0 0;
  padding: .75rem 1rem;
  background: rgba(17, 21, 31, .94);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  backdrop-filter: blur(10px);
  display: flex;
  gap: .65rem;
  flex-wrap: wrap;
  align-items: center;
  box-shadow: var(--shadow);
}
pre.evidence {
  margin: 0;
  padding: .65rem .75rem;
  background: var(--input-bg);
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  overflow: auto;
  max-height: 20rem;
  font-size: .77rem;
  white-space: pre-wrap;
  word-break: break-word;
}
.empty { padding: 1.6rem 1rem; text-align: center; color: var(--muted); }
.empty .actions { justify-content: center; }
.pager {
  display: flex;
  gap: .55rem;
  flex-wrap: wrap;
  align-items: center;
  margin-top: .7rem;
}
.pager .muted { font-variant-numeric: tabular-nums; }
.thumb-sm {
  width: 34px;
  height: 34px;
  object-fit: contain;
  image-rendering: pixelated;
  border-radius: 6px;
  background: var(--input-bg);
  border: 1px solid var(--line);
  flex: 0 0 auto;
}
.thumb-empty {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--muted);
  font-size: .8rem;
}
.thumb-lg {
  width: 84px;
  height: 84px;
  object-fit: contain;
  image-rendering: pixelated;
  border-radius: 8px;
  background: var(--input-bg);
  border: 1px solid var(--line);
  flex: 0 0 auto;
}
.ach-cell { display: flex; align-items: center; gap: .6rem; }
.ach-header { display: flex; align-items: center; gap: .85rem; margin-bottom: .85rem; }
.draft-thumb { max-width: 112px; border-radius: 8px; border: 1px solid var(--line); flex: 0 0 auto; }
.preview-img { width: 100%; height: auto; border-radius: 8px; border: 1px solid var(--line); margin-top: .5rem; }
.preview-body { white-space: pre-wrap; overflow-wrap: anywhere; margin-top: .85rem; color: var(--ink-soft); line-height: 1.55; }
.rule-presets { display: flex; flex-wrap: wrap; gap: .35rem; margin-top: .35rem; }
.rule-status { margin-top: .35rem; font-size: .78rem; }
.rule-status.ok { color: var(--ok); }
.rule-status.bad { color: var(--bad); }
.challenge-id-list {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(15rem, 1fr));
  gap: .35rem .75rem;
  list-style: none;
  padding: 0;
  margin: 0;
  font-size: .82rem;
}

@media (max-width: 960px) {
  .grid-4 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 820px) {
  .grid, .grid-3, .grid-4 { grid-template-columns: 1fr; }
  .top-inner { padding: .48rem .75rem; gap: .55rem; flex-wrap: wrap; }
  .nav {
    order: 3;
    flex: 1 0 100%;
    flex-wrap: nowrap;
    overflow-x: auto;
    padding-bottom: .15rem;
    padding-right: 1.5rem;
    scrollbar-width: thin;
    -webkit-mask-image: linear-gradient(to right, #000 88%, transparent 100%);
    mask-image: linear-gradient(to right, #000 88%, transparent 100%);
  }
  .truncate { max-width: 11rem; }
  .bot-status { margin-left: auto; }
  .wrap { padding: .85rem .75rem 1.75rem; }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: .01ms !important;
    transition-duration: .01ms !important;
  }
}
"""

STYLE_TAG = register_inline_style(CSS)

PAGE_JS = """
(function(){
  document.addEventListener('click', function(e){
    var btn = e.target && e.target.closest ? e.target.closest('[data-confirm]') : null;
    if (!btn) return;
    if (!confirm(btn.getAttribute('data-confirm'))) {
      e.preventDefault();
      e.stopImmediatePropagation();
    }
  }, true);
  // Run submit disabling in bubble phase AFTER custom submit guards can preventDefault().
  document.addEventListener('submit', function(e){
    if (e.defaultPrevented) return;
    var form = e.target;
    if (!form || form.tagName !== 'FORM') return;
    var formConfirm = form.getAttribute('data-confirm');
    if (formConfirm && !confirm(formConfirm)) {
      e.preventDefault();
      return;
    }
    var btns = form.querySelectorAll('button[type=submit],button:not([type])');
    for (var i = 0; i < btns.length; i++) {
      if (!btns[i].disabled) {
        btns[i].dataset._lbl = btns[i].textContent;
        btns[i].disabled = true;
        if (!/…|\\.\\.\\./.test(btns[i].textContent)) {
          btns[i].textContent = btns[i].textContent.replace(/\\s*$/, '') + '…';
        }
      }
    }
  });
  document.addEventListener('keydown', function(e){
    if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
    var t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
    var s = document.getElementById('q') || document.querySelector('input[type=search]');
    if (!s) return;
    e.preventDefault();
    s.focus();
    if (s.select) s.select();
  });
  var firstInvalid = document.querySelector('[aria-invalid="true"]');
  if (firstInvalid && typeof firstInvalid.focus === 'function') {
    firstInvalid.focus({ preventScroll: false });
  }
})();
"""

PAGE_JS_TAG = register_inline_script(PAGE_JS)

POLL_TIMER_JS_TAG = register_inline_script("""
(function(){
  var el = document.getElementById('poll-timer');
  if (!el) return;
  var nextRaw = el.getAttribute('data-next') || '';
  var abs = document.getElementById('poll-next-abs');
  var refreshBtn = document.getElementById('poll-refresh-btn');
  var tickS = parseInt(el.getAttribute('data-tick') || '60', 10) || 60;
  var FLASH = ['reposted','polled','poll_err','saved'];
  try {
    var u = new URL(location.href);
    var dropped = false;
    FLASH.forEach(function(k){ if (u.searchParams.has(k)) { u.searchParams.delete(k); dropped = true; } });
    if (dropped) history.replaceState(null, '', u.pathname + (u.search || '') + u.hash);
  } catch (e) {}
  function parseIso(s){
    if (!s) return null;
    var t = Date.parse(s);
    return isNaN(t) ? null : t;
  }
  var nextMs = parseIso(nextRaw);
  function fmt(sec){
    sec = Math.max(0, Math.floor(sec));
    var m = Math.floor(sec / 60), s = sec % 60;
    if (m >= 60) {
      var h = Math.floor(m / 60); m = m % 60;
      return h + 'h ' + m + 'm ' + s + 's';
    }
    return m + 'm ' + (s < 10 ? '0' : '') + s + 's';
  }
  function tick(){
    if (!nextMs) {
      el.textContent = 'No Tadoku attempts to poll';
      el.classList.remove('due');
      if (abs) abs.textContent = '';
      return;
    }
    var left = (nextMs - Date.now()) / 1000;
    if (abs) abs.textContent = ' · ' + new Date(nextMs).toLocaleString();
    if (left <= 0) {
      el.textContent = 'Poll due — next tick ≤' + tickS + 's';
      el.classList.add('due');
      if (refreshBtn) refreshBtn.hidden = false;
    } else {
      el.textContent = 'Next poll in ' + fmt(left);
      el.classList.remove('due');
    }
  }
  if (refreshBtn) {
    refreshBtn.addEventListener('click', function(){ location.reload(); });
  }
  tick();
  setInterval(tick, 1000);
})();
""")

ATTEMPT_FORM_JS_TAG = register_inline_script("""
(function(){
  var form = document.getElementById('attempt-form');
  if (!form) return;
  form.addEventListener('submit', function(e){
    var sel = document.getElementById('attempt-status');
    if (!sel) return;
    var v = sel.value;
    if (v === 'void' || v === 'abandoned') {
      if (!confirm('Mark this attempt as ' + v + '?')) {
        e.preventDefault();
      }
    }
  });
})();
""")

USER_FORM_JS_TAG = register_inline_script("""
(function(){
  var form = document.getElementById('user-form');
  if (!form) return;
  form.addEventListener('submit', function(e){
    if (form.dataset.hadLink !== '1') return;
    var id = document.getElementById('tadoku_user_id');
    if (id && !String(id.value || '').trim()) {
      if (!confirm('Unlink Tadoku for this user?')) {
        e.preventDefault();
      }
    }
  });
})();
""")

SETTINGS_FORM_JS_TAG = register_inline_script("""
(function(){
  var form = document.getElementById('settings-form');
  if (!form) return;
  var dirty = false;
  var flag = document.getElementById('settings-dirty');
  function mark(){ dirty = true; if (flag) flag.hidden = false; }
  form.addEventListener('input', mark);
  form.addEventListener('change', mark);
  form.addEventListener('submit', function(){ dirty = false; });
  window.addEventListener('beforeunload', function(e){
    if (!dirty) return;
    e.preventDefault();
    e.returnValue = '';
  });
})();
""")

LIFECYCLE_FORM_JS_TAG = register_inline_script("""
(function(){
  var target = document.getElementById('lc-policy-target');
  var appSel = document.getElementById('lc-application');
  if (!target || !appSel) return;
  var secFormula = document.getElementById('lc-sec-formula');
  var secOverride = document.getElementById('lc-sec-override');
  var secScope = document.getElementById('lc-sec-scope');
  var secDates = document.getElementById('lc-sec-dates');
  var allRow = document.getElementById('lc-all-editions-wrap');
  var allCb = document.getElementById('lc-all-editions');
  function toggleSection(el, hide){
    if (!el) return;
    el.hidden = hide;
    if (el.tagName === 'FIELDSET') el.disabled = hide;
  }
  function sync(){
    var t = target.value;
    var a = appSel.value;
    toggleSection(secFormula, t === 'override');
    toggleSection(secOverride, t !== 'override');
    toggleSection(secScope, t === 'global');
    toggleSection(secDates, a !== 'retroactive');
    if (allRow) allRow.hidden = (t !== 'global');
    if (allCb) allCb.disabled = (t !== 'global');
  }
  target.addEventListener('change', sync);
  appSel.addEventListener('change', sync);
  sync();
})();
""")

ACHIEVEMENT_RULE_JS_TAG = register_inline_script("""
(function(){
  var areas = document.querySelectorAll('[data-rule-input]');
  if (!areas.length) return;
  var idRe = /^[A-Za-z0-9_-]{1,100}$/;
  var presets = {
    clears: '{\\n  "kind": "clears",\\n  "count": 5\\n}',
    formats: '{\\n  "kind": "formats",\\n  "count": 4\\n}',
    groups: '{\\n  "kind": "groups",\\n  "groups": [\\n    ["easy-1", "medium-1"],\\n    ["easy-2"]\\n  ]\\n}'
  };
  function validateArea(area){
    var statusId = area.getAttribute('data-rule-status');
    var status = statusId ? document.getElementById(statusId) : null;
    if (!status) return;
    try {
      var obj = JSON.parse(area.value);
      if (!obj || typeof obj !== 'object' || Array.isArray(obj)) {
        throw new Error('Rule must be a JSON object.');
      }
      var keys = Object.keys(obj);
      var k = obj.kind;
      if (k === 'clears' || k === 'formats') {
        if (keys.length !== 2 || keys.indexOf('count') === -1) {
          throw new Error('Use only "kind" and "count" for this rule.');
        }
        var max = k === 'formats' ? 5 : 100000;
        if (typeof obj.count !== 'number' || !Number.isInteger(obj.count) || obj.count < 1 || obj.count > max) {
          throw new Error('Count must be an integer between 1 and ' + max + '.');
        }
      } else if (k === 'groups') {
        if (keys.length !== 2 || keys.indexOf('groups') === -1) {
          throw new Error('Use only "kind" and "groups" for this rule.');
        }
        if (!Array.isArray(obj.groups) || obj.groups.length < 1 || obj.groups.length > 100) {
          throw new Error('Provide 1 to 100 groups of challenge IDs.');
        }
        for (var i = 0; i < obj.groups.length; i++) {
          var g = obj.groups[i];
          if (!Array.isArray(g) || g.length < 1 || g.length > 100) {
            throw new Error('Each group must contain 1 to 100 challenge IDs.');
          }
          for (var j = 0; j < g.length; j++) {
            if (typeof g[j] !== 'string' || !idRe.test(g[j])) {
              throw new Error('Invalid challenge ID in group: ' + String(g[j]));
            }
          }
        }
      } else {
        throw new Error('Kind must be "clears", "formats", or "groups".');
      }
      status.textContent = 'Valid ' + k + ' rule.';
      status.className = 'rule-status ok';
      area.removeAttribute('aria-invalid');
    } catch (err) {
      status.textContent = err.message;
      status.className = 'rule-status bad';
      area.setAttribute('aria-invalid', 'true');
    }
  }
  document.addEventListener('click', function(e){
    var btn = e.target && e.target.closest ? e.target.closest('[data-rule-preset]') : null;
    if (!btn) return;
    var key = btn.getAttribute('data-rule-preset');
    var targetId = btn.getAttribute('data-rule-target');
    var area = targetId ? document.getElementById(targetId) : areas[0];
    if (area && presets[key]) {
      area.value = presets[key];
      validateArea(area);
      area.focus();
    }
  });
  for (var i = 0; i < areas.length; i++) {
    (function(a){
      a.addEventListener('input', function(){ validateArea(a); });
      validateArea(a);
    })(areas[i]);
  }
})();
""")

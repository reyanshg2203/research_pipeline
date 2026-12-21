"""
storage.py — one storage API, two backends.

    local   -> JSON/CSV files on disk (for your own testing)
    sheets  -> Google Sheets (for deployment; survives restarts)

Backend selection, in priority order:
  1. st.secrets["storage"]["backend"]      (set this in Streamlit Cloud)
  2. env var SURVEY_STORAGE                (export SURVEY_STORAGE=sheets)
  3. "local"                               (default — safe for testing)

The Sheet must have these tabs (exact names):
    cal_drafts, cal_responses, drafts, progress, responses

Every function takes a `scope`: "cal" for the (internal) calibration app,
"cal_prolific" for the Prolific calibration app, "main" for the 90-problem app.
"cal" and "cal_prolific" share the same cal_drafts / cal_responses tabs (rows are
told apart by column A: an email for internal raters, a Prolific ID for Prolific
raters); "main" has its own tabs.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

# tab names per scope
TABS = {
    "cal": {"drafts": "cal_drafts", "responses": "cal_responses", "progress": "progress"},
    # Prolific raters write into the SAME cal_ tabs as the internal calibration.
    "cal_prolific": {"drafts": "cal_drafts", "responses": "cal_responses",
                     "progress": "progress"},
    # Round 2 (feedback calibration): separate tabs so round-1 data is untouched and
    # round-1 raters are not blocked by has_submitted. Create both tabs by hand with
    # the same header rows as cal_drafts / cal_responses.
    "cal_prolific_r2": {"drafts": "cal_r2_drafts", "responses": "cal_r2_responses",
                        "progress": "progress"},
    "main": {"drafts": "drafts", "responses": "responses", "progress": "progress"},
    # The 90-problem main study, run on Prolific in waves. Its own tabs so main-study
    # ratings never mix with the calibration cohorts. Create main_drafts /
    # main_responses by hand with the same header rows as cal_drafts / cal_responses.
    "main_prolific": {"drafts": "main_drafts", "responses": "main_responses",
                      "progress": "progress"},
}

# the shared consent-audit tab (one row per participant consent decision)
CONSENT_TAB = "consent_log"

# local directories per scope
LOCAL_DIR = {
    "cal": ROOT / "pipelines" / "calibration_responses",
    "cal_prolific": ROOT / "pipelines" / "calibration_prolific_responses",
    "cal_prolific_r2": ROOT / "pipelines" / "calibration_prolific_r2_responses",
    "main": ROOT / "pipelines" / "survey_responses",
    "main_prolific": ROOT / "pipelines" / "main_prolific_responses",
}


# ------------------------------------------------------------------ backend
def _backend() -> str:
    try:
        import streamlit as st
        b = st.secrets.get("storage", {}).get("backend")
        if b:
            return b
    except Exception:
        pass
    return os.environ.get("SURVEY_STORAGE", "local")


def _safe(email: str) -> str:
    return email.strip().lower().replace("@", "_at_").replace(".", "_")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------------ sheets
_sheet_cache: Any = None
_ws_cache: dict = {}  # worksheet title -> gspread Worksheet handle (persists across reruns)


def _sheet():
    """Open the spreadsheet once and reuse it."""
    global _sheet_cache
    if _sheet_cache is not None:
        return _sheet_cache
    import gspread
    import streamlit as st
    from google.oauth2.service_account import Credentials

    scopes = ["https://www.googleapis.com/auth/spreadsheets",
              "https://www.googleapis.com/auth/drive"]
    creds = Credentials.from_service_account_info(
        dict(st.secrets["gcp_service_account"]), scopes=scopes)
    client = gspread.authorize(creds)
    _sheet_cache = client.open_by_key(st.secrets["sheets"]["sheet_id"])
    return _sheet_cache


def _retry(fn, tries: int = 5, base: float = 0.8):
    """Run a Sheets call, backing off and retrying on 429 rate-limit errors."""
    import time
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # gspread raises APIError; match by message to stay lazy
            msg = str(e)
            if ("429" in msg or "Quota exceeded" in msg) and i < tries - 1:
                time.sleep(base * (2 ** i))
                continue
            raise


def _ws(name: str):
    """Return a cached worksheet handle. Avoids a metadata fetch on every call."""
    ws = _ws_cache.get(name)
    if ws is None:
        ws = _retry(lambda: _sheet().worksheet(name))
        _ws_cache[name] = ws
    return ws


def _tab(scope: str, kind: str):
    return _ws(TABS[scope][kind])


def _find_row(ws, email: str, extra_match: str | None = None) -> int | None:
    """Row index (1-based) whose col A == email (and col B == extra_match)."""
    for i, row in enumerate(_retry(ws.get_all_values), start=1):
        if i == 1 or not row:
            continue
        if row[0].strip().lower() == email.strip().lower():
            if extra_match is None or (len(row) > 1 and row[1] == extra_match):
                return i
    return None


# ------------------------------------------------------------------ API
def save_draft(scope: str, email: str, payload: dict) -> None:
    """payload: whatever the app needs to resume (ratings, round, index, name)."""
    payload = {**payload, "updated_at": _now()}
    if _backend() == "sheets":
        ws = _tab(scope, "drafts")
        blob = json.dumps(payload)
        row = _find_row(ws, email)
        if row:
            _retry(lambda: ws.update(f"A{row}:C{row}",
                                     [[email, payload["updated_at"], blob]]))
        else:
            _retry(lambda: ws.append_row([email, payload["updated_at"], blob]))
    else:
        d = LOCAL_DIR[scope] / "drafts"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{_safe(email)}.json").write_text(json.dumps(payload, indent=2),
                                                encoding="utf-8")


def load_draft(scope: str, email: str) -> dict | None:
    if not email:
        return None
    if _backend() == "sheets":
        ws = _tab(scope, "drafts")
        row = _find_row(ws, email)
        if not row:
            return None
        vals = _retry(lambda: ws.row_values(row))
        if len(vals) < 3:
            return None
        try:
            return json.loads(vals[2])
        except json.JSONDecodeError:
            return None
    p = LOCAL_DIR[scope] / "drafts" / f"{_safe(email)}.json"
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def delete_draft(scope: str, email: str) -> None:
    if _backend() == "sheets":
        ws = _tab(scope, "drafts")
        row = _find_row(ws, email)
        if row:
            _retry(lambda: ws.delete_rows(row))
        return
    p = LOCAL_DIR[scope] / "drafts" / f"{_safe(email)}.json"
    p.unlink(missing_ok=True)


def save_progress(scope: str, email: str, name: str, answered: int, total: int,
                  where: str) -> None:
    """`where` is a human string, e.g. 'Round 2, problem 7 of 30'."""
    pct = round(100 * answered / total, 1) if total else 0.0
    if _backend() == "sheets":
        ws = _tab(scope, "progress")
        row = _find_row(ws, email, extra_match=scope)
        vals = [email, scope, name, answered, total, pct, where, _now()]
        if row:
            _retry(lambda: ws.update(f"A{row}:H{row}", [vals]))
        else:
            _retry(lambda: ws.append_row(vals))
    else:
        d = LOCAL_DIR[scope] / "progress"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{_safe(email)}.json").write_text(json.dumps({
            "evaluator_email": email, "evaluator_name": name, "scope": scope,
            "answered": answered, "total": total, "percent": pct,
            "where": where, "last_active": _now(),
        }, indent=2), encoding="utf-8")


def submit_response(scope: str, email: str, name: str, ratings: dict,
                    dims: list[str], meta: dict[str, dict] | None = None,
                    meta_cols: list[str] | None = None) -> None:
    """
    One row per (rater, item) — the shape irr_report.py and your analysis want.

    `meta_cols` names extra researcher-facing columns (e.g. condition, seed) and
    `meta` supplies their values per item_id. They are appended AFTER
    submitted_at, so a tab written without them keeps a valid header. The rater
    never sees these values: they are looked up server-side at submit time from
    the manifest, not round-tripped through the browser.
    """
    ts = _now()
    meta = meta or {}
    meta_cols = meta_cols or []
    rows = [[email, name, item_id, *[scores.get(d, "") for d in dims], ts,
             *[meta.get(item_id, {}).get(c, "") for c in meta_cols]]
            for item_id, scores in sorted(ratings.items())]
    if _backend() == "sheets":
        ws = _tab(scope, "responses")
        _retry(lambda: ws.append_rows(rows))
        return
    import pandas as pd
    d = LOCAL_DIR[scope]
    d.mkdir(parents=True, exist_ok=True)
    csv = d / ("calibration_responses.csv" if scope == "cal" else "responses.csv")
    cols = ["evaluator_email", "evaluator_name", "item_id", *dims, "submitted_at",
            *meta_cols]
    df = pd.DataFrame(rows, columns=cols)
    if csv.is_file():
        df = pd.concat([pd.read_csv(csv), df], ignore_index=True)
    df.to_csv(csv, index=False)


def has_submitted(scope: str, email: str,
                  meta_match: tuple[str, str] | None = None) -> bool:
    """
    Has this person already submitted?

    With `meta_match=(column, value)` the question narrows to "already submitted
    FOR THIS value" - the main study passes ("set", "3"), because one rater works
    through several sets and must be blocked only from redoing a set they have
    finished. Without it, any row for this person counts, which is what the
    single-sitting calibration studies want.

    A tab that exists but lacks the named column is a misconfigured sheet, and
    guessing either way is worse than saying so: matching on the person alone
    would lock a rater out of every later set, and ignoring the column would let
    them submit the same set twice. So it raises, and the app turns that into a
    visible "not ready" screen before anyone starts rating.
    """
    key = email.strip().lower()
    if _backend() == "sheets":
        ws = _tab(scope, "responses")
        rows = _retry(ws.get_all_values)
        if not rows:
            return False
        idx = None
        if meta_match:
            header = [h.strip().lower() for h in rows[0]]
            col = meta_match[0].strip().lower()
            if col not in header:
                raise RuntimeError(
                    f"The {TABS[scope]['responses']!r} tab has no {meta_match[0]!r} "
                    f"column. Add it to the header row.")
            idx = header.index(col)
        for r in rows[1:]:
            if not r or r[0].strip().lower() != key:
                continue
            if idx is None:
                return True
            if len(r) > idx and str(r[idx]).strip() == str(meta_match[1]).strip():
                return True
        return False

    csv = LOCAL_DIR[scope] / ("calibration_responses.csv" if scope == "cal"
                              else "responses.csv")
    if not csv.is_file():
        return False
    import pandas as pd
    df = pd.read_csv(csv)
    hit = df["evaluator_email"].astype(str).str.strip().str.lower() == key
    if meta_match:
        col = meta_match[0]
        if col not in df.columns:
            raise RuntimeError(
                f"{csv.name} has no {col!r} column. Add it to the header row.")
        hit &= df[col].astype(str).str.strip() == str(meta_match[1]).strip()
    return bool(hit.any())


def log_consent(scope: str, pid: str, agreed: bool,
                study_id: str = "", session_id: str = "") -> None:
    """Append one immutable row recording a participant's consent decision.

    This is the auditable consent record you cite in the IRB package: it proves
    each participant was shown the consent screen and made an explicit choice
    before any rating data was collected. Rows are append-only (never updated),
    so a decision is never silently overwritten.
    """
    row = [pid, scope, "agreed" if agreed else "declined",
           study_id, session_id, _now()]
    if _backend() == "sheets":
        ws = _ws(CONSENT_TAB)
        _retry(lambda: ws.append_row(row))
    else:
        d = LOCAL_DIR[scope] / "consent"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{_safe(pid)}.json").write_text(json.dumps({
            "prolific_pid": pid, "scope": scope,
            "consent": "agreed" if agreed else "declined",
            "study_id": study_id, "session_id": session_id,
            "logged_at": _now(),
        }, indent=2), encoding="utf-8")


def backend_name() -> str:
    return _backend()
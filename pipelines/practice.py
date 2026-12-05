"""
practice.py — PRACTICE phase (with feedback) for app_calibration_prolific.py.

Shown after the intro screen and before the scored calibration problems. The rater
scores a practice problem with the same widgets and sidebar rubric as the scored
phase, then immediately sees reference scores vs. their own, with a short rationale
per dimension. Nothing is gated on correctness.

Isolation guarantees (by construction):
  * Practice rows go ONLY to the `cal_practice` tab (or <scope dir>/practice.csv
    on the local backend). This module never calls storage.save_draft /
    save_progress / submit_response / has_submitted, so cal_responses, cal_drafts,
    progress, consent_log and the completion logic are untouched.
  * storage.py and app_calibration.py are NOT modified; this module only reuses
    storage's private sheet helpers (_backend, _ws, _retry, _now, LOCAL_DIR).
  * Rubric wording is not duplicated: anchors shown in the feedback are looked up
    from ANCHORS (app_calibration.py) using the reference score.

cal_practice columns (create the tab and this header row by hand before deploying):
    rater_id | item_id | geometric_accuracy | lesson_alignment | linguistic_clarity
    | submitted_at | attempt
"""
from __future__ import annotations

import csv
import json
import logging
import os
from pathlib import Path

import streamlit as st

import storage
from app_calibration import RUBRIC, ANCHORS, CSS, sidebar

log = logging.getLogger(__name__)

PRACTICE_PATH = storage.ROOT / "pipelines" / "survey_data" / "practice_set.json"
PRACTICE_TAB = "cal_practice"
HEADER = ["rater_id", "item_id", *[f for f, _, _, _ in RUBRIC], "submitted_at", "attempt"]
DIM_FIELDS = [f for f, _, _, _ in RUBRIC]
# short keys used in practice_set.json  ->  rubric field names (order = RUBRIC order)
SHORT = {"GA": "geometric_accuracy", "LA": "lesson_alignment", "LC": "linguistic_clarity"}
FINAL_BUTTON_LABEL = "Start the scored problems →"  # app sets "Finish →" when practice-only
FLAG_GAP = 2  # mark a dimension when |rater - reference| >= this


class PracticeSetError(ValueError):
    pass


# ------------------------------------------------------------------ content
def _validate(raw_items: list) -> list[dict]:
    seen, out = set(), []
    for n, it in enumerate(raw_items, start=1):
        where = f"practice item #{n}"
        for k in ("id", "problem_text", "reference_scores", "feedback"):
            if k not in it:
                raise PracticeSetError(f"{where}: missing '{k}'")
        if it["id"] in seen:
            raise PracticeSetError(f"{where}: duplicate id {it['id']}")
        seen.add(it["id"])
        for k in ("reference_scores", "feedback"):
            if set(it[k]) != set(SHORT):
                raise PracticeSetError(f"{where}: '{k}' must have keys GA, LA, LC")
        for s, v in it["reference_scores"].items():
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 4:
                raise PracticeSetError(f"{where}: reference_scores.{s} must be int 0-4")
        for s, v in it["feedback"].items():
            if not isinstance(v, str) or not v.strip():
                raise PracticeSetError(f"{where}: feedback.{s} must be non-empty text")
        out.append(it)
    return out


def load_practice_items(path: Path | None = None) -> list[dict]:
    """Validated practice items. Placeholder items are dropped unless
    PRACTICE_ALLOW_PLACEHOLDER=1 (local dry runs), so a dummy problem can never
    reach real participants. Missing file -> []."""
    path = path or PRACTICE_PATH
    if not Path(path).is_file():
        return []
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    items = _validate(data.get("items", []))
    if os.environ.get("PRACTICE_ALLOW_PLACEHOLDER") != "1":
        items = [i for i in items if not i.get("placeholder")]
    return items


# ------------------------------------------------------------------ logging
def _key(x: str) -> str:
    return x.strip().lower()


def _pid_rows(scope: str, pid: str) -> list[list[str]]:
    """All cal_practice rows for this rater, oldest first."""
    if storage._backend() == "sheets":
        rows = storage._retry(storage._ws(PRACTICE_TAB).get_all_values)[1:]
    else:
        p = storage.LOCAL_DIR[scope] / "practice.csv"
        if not p.is_file():
            return []
        with p.open(newline="", encoding="utf-8") as f:
            rows = list(csv.reader(f))[1:]
    return [r for r in rows if len(r) > 1 and r[0] and _key(r[0]) == _key(pid)]


def load_practice_log(scope: str, pid: str) -> dict[str, int]:
    """item_id -> number of logged attempts for this rater (read from cal_practice)."""
    counts: dict[str, int] = {}
    for r in _pid_rows(scope, pid):
        counts[r[1]] = counts.get(r[1], 0) + 1
    return counts


def load_logged_scores(scope: str, pid: str, item_id: str) -> dict | None:
    """The rater's first logged scores for one item (field -> int), or None."""
    for r in _pid_rows(scope, pid):
        if r[1] == item_id and len(r) >= 2 + len(DIM_FIELDS):
            try:
                return {f: int(v) for f, v in zip(DIM_FIELDS, r[2:2 + len(DIM_FIELDS)])}
            except ValueError:
                return None
    return None


def log_attempt(scope: str, pid: str, item_id: str, scores: dict, attempt: int) -> None:
    """Append one row to cal_practice. Append-only; never touches any other tab."""
    row = [pid, item_id, *[scores.get(f, "") for f in DIM_FIELDS], storage._now(), attempt]
    if storage._backend() == "sheets":
        storage._retry(lambda: storage._ws(PRACTICE_TAB).append_row(row))
        return
    d = storage.LOCAL_DIR[scope]
    d.mkdir(parents=True, exist_ok=True)
    p = d / "practice.csv"
    new = not p.is_file()
    with p.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(HEADER)
        w.writerow(row)


# ------------------------------------------------------------------ resume / compare
def first_unfinished(items: list[dict], log_counts: dict[str, int]) -> int:
    """Index of the first practice item with no logged attempt (== len(items) if done)."""
    for i, it in enumerate(items):
        if log_counts.get(it["id"], 0) == 0:
            return i
    return len(items)


def compare(item: dict, scores: dict) -> list[dict]:
    """Per-dimension comparison rows: rater vs reference, gap, flag, anchor, feedback."""
    out = []
    for short, field in SHORT.items():
        ref = item["reference_scores"][short]
        mine = scores[field]
        out.append({
            "field": field,
            "label": next(l for f, l, _, _ in RUBRIC if f == field),
            "rater": mine, "reference": ref, "gap": abs(mine - ref),
            "flag": abs(mine - ref) >= FLAG_GAP,
            "anchor": ANCHORS[field][ref],   # single source of rubric wording
            "feedback": item["feedback"][short],
        })
    return out


def _figure_path(item: dict) -> Path | None:
    fig = item.get("figure")
    return (PRACTICE_PATH.parent / fig) if fig else None


# ------------------------------------------------------------------ UI
def start(scope: str, pid: str, items: list[dict]) -> int:
    """Initialise session state from cal_practice; returns first unfinished index."""
    try:
        counts = load_practice_log(scope, pid)
    except Exception:  # e.g. cal_practice tab missing: start from item 1, don't crash
        log.exception("cal_practice read failed (pid=%s); starting practice at item 1", pid)
        counts = {}
    st.session_state["practice_log"] = counts
    first = first_unfinished(items, counts)
    st.session_state["practice_idx"] = first
    st.session_state["practice_stage"] = "rate"
    st.session_state["practice_scores"] = {}
    # A refresh right after "Submit & see feedback" must not skip that item's
    # feedback: if some items are logged and practice is unfinished, reopen the
    # feedback screen of the last logged item (one extra click on "Next").
    if 0 < first < len(items):
        try:
            prev = load_logged_scores(scope, pid, items[first - 1]["id"])
        except Exception:
            log.exception("cal_practice read failed (pid=%s)", pid)
            prev = None
        if prev:
            st.session_state["practice_idx"] = first - 1
            st.session_state["practice_stage"] = "feedback"
            st.session_state["practice_scores"] = prev
    return first


def run_practice(scope: str, pid: str, context: str, items: list[dict]) -> bool:
    """Render the practice phase. Returns True once every item is finished."""
    if "practice_idx" not in st.session_state:
        start(scope, pid, items)
    total = len(items)
    idx = st.session_state["practice_idx"]
    counts = st.session_state["practice_log"]
    if idx >= total:
        return True

    item = items[idx]
    stage = st.session_state["practice_stage"]
    sidebar(context, len(counts), total)
    st.markdown(CSS, unsafe_allow_html=True)
    st.info("**Practice round.** These problems are for learning the rubric and are "
            "not part of your scored ratings. After each one you will see reference "
            "scores and short explanations.")
    st.progress(idx / total)
    st.markdown(f"<div class='counter'>Practice problem {idx+1} of {total}</div>",
                unsafe_allow_html=True)
    st.markdown(f"<div class='problem-card'>{item['problem_text']}</div>",
                unsafe_allow_html=True)
    fig = _figure_path(item)
    if fig is not None:
        if fig.is_file():
            st.image(str(fig))
        else:
            log.warning("practice figure missing: %s", fig)

    if stage == "rate":
        chosen = {}
        for field, label, weight, blurb in RUBRIC:
            st.markdown(f"<div class='dim-name'>{label} "
                        f"<span style='opacity:.5;font-weight:400'>· {weight}</span></div>",
                        unsafe_allow_html=True)
            st.markdown(f"<div class='dim-help'>{blurb}</div>", unsafe_allow_html=True)
            c = st.radio(label, options=[0, 1, 2, 3, 4], index=None,
                         key=f"practice__{item['id']}__{field}",
                         horizontal=True, label_visibility="collapsed")
            if c is not None:
                chosen[field] = c
            st.write("")
        _, _, right = st.columns([1, 2, 1])
        with right:
            go = st.button("Submit & see feedback", type="primary",
                           disabled=len(chosen) < len(RUBRIC), use_container_width=True)
        if go:
            if counts.get(item["id"], 0) == 0:   # guard against double-click
                try:
                    log_attempt(scope, pid, item["id"], chosen, counts.get(item["id"], 0) + 1)
                except Exception:  # never block a paid participant on a logging failure
                    log.exception("cal_practice write failed (pid=%s item=%s)", pid, item["id"])
                counts[item["id"]] = counts.get(item["id"], 0) + 1
            st.session_state["practice_scores"] = chosen
            st.session_state["practice_stage"] = "feedback"
            st.rerun()
        return False

    # ---- feedback stage
    scores = st.session_state["practice_scores"]
    st.markdown("### Your scores vs. reference scores")
    for row in compare(item, scores):
        flag = " ⚠️ **differs by 2 or more**" if row["flag"] else ""
        st.markdown(f"**{row['label']}** — you: **{row['rater']}** · "
                    f"reference: **{row['reference']}**{flag}")
        st.caption(f"Reference score {row['reference']}: {row['anchor']}")
        st.write(row["feedback"])
        st.write("")
    last = idx == total - 1
    _, _, right = st.columns([1, 2, 1])
    with right:
        nxt = st.button(FINAL_BUTTON_LABEL if last else "Next →",
                        type="primary", use_container_width=True)
    if nxt:
        st.session_state["practice_idx"] = idx + 1
        st.session_state["practice_stage"] = "rate"
        st.session_state["practice_scores"] = {}
        st.rerun()
    return False

"""
app_main_prolific.py: Prolific-facing app for the 90-problem main study.

Runs the main study in six independent sets of ~15 problems. ONE deployment
serves all six: the set is chosen by a `set` URL parameter, so each Prolific
study points at the same Streamlit URL with a different set number.

    https://<your-app>.streamlit.app/?set=3

Prolific appends its own parameters to that link, so the app actually receives

    ?set=3&PROLIFIC_PID=...&STUDY_ID=...&SESSION_ID=...

The sets are independent: separate manifests, separate recruitment, separate
completion codes. One set can be topped up with extra raters, or published
later, without touching the others.

The rubric, anchors, styling and sidebar are imported from app_calibration.py
so the main study and the calibration study CANNOT drift out of sync. Raters'
calibration scores are what links severity across sets, which only holds if
both cohorts saw an identical instrument.

Run locally:
    SURVEY_STORAGE=local streamlit run pipelines/app_main_prolific.py
    then open  http://localhost:8501/?set=1&PROLIFIC_PID=test01
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import streamlit as st

import storage
from app_calibration import RUBRIC, ANCHORS, CSS, sidebar

# The main study's own directions. app_calibration.DIRECTIONS_MD sends raters to
# a fixed list of concepts in the sidebar; here Lesson Alignment is judged
# against the specific IM lesson shown on each problem, so that bullet is wrong.
# Overridden rather than edited in place: the calibration app still uses the
# shared copy, and the two studies must not silently change each other.
DIRECTIONS_MD = """
**How to complete this task**

- Once you begin, open the **sidebar on the left**. It holds the full rubric and
  the 0–4 score definitions for all three dimensions. Keep it open and refer back
  to it for every problem.
- Score each problem on all three dimensions: **Geometric Accuracy**, **Lesson
  Alignment**, and **Linguistic Clarity**.
- **Lesson Alignment is about one specific lesson, named under each problem.**
  Every problem was written for a particular Illustrative Mathematics lesson.
  You will find its title, its goal, its objectives, and a button to open it
  right below the problem. Open it, see what that lesson is teaching, and rate
  how well the problem fits it. Not geometry in general, and not how you would
  have written the problem.
- **The lesson changes from one problem to the next.** Please check it every
  time, even when two problems look alike. A problem that fits its own lesson
  well can look badly aligned if you are still thinking of the last one.
"""

SCOPE = "main_prolific"
SURVEY_DATA = Path(__file__).resolve().parent / "survey_data"
N_SETS = 6

# ------------------------------------------------------------------ CONFIG
# One completion code per Prolific study. Prolific gives you the code (and a
# matching completion URL) in the study's "How to record completion" step,
# create one study per set and paste its code here before publishing that set.
# A set with no code configured refuses to start, rather than stranding a
# participant at the end with nothing to submit.
COMPLETION_CODES: dict[int, str] = {
    1: "",
    2: "",
    3: "",
    4: "",
    5: "",
    6: "",
}
COMPLETION_URL = "https://app.prolific.com/submissions/complete?cc={code}"


def completion_code(set_no: int) -> str:
    """
    The Prolific completion code for one set.

    Resolution order, matching how storage.py picks its backend:
      1. st.secrets["completion_codes"]["<n>"]   (set these in Streamlit Cloud)
      2. env var MAIN_COMPLETION_CODE_<n>
      3. the COMPLETION_CODES table above
    Secrets are the right place in production: a code can then be added for a
    newly published set without a redeploy.
    """
    try:
        code = st.secrets.get("completion_codes", {}).get(str(set_no))
        if code:
            return str(code).strip()
    except Exception:
        pass
    return (os.environ.get(f"MAIN_COMPLETION_CODE_{set_no}")
            or COMPLETION_CODES.get(set_no, "")).strip()

PAY_PER_SET = "$7.50"
MINUTES_PER_SET = "about 30 minutes"


# ------------------------------------------------------------------ data
# Styling for the lesson panel only. Kept out of app_calibration.CSS, which the
# calibration app also imports and which must stay identical across both.
EXTRA_CSS = """
<style>
.lesson-label { font-size: .80rem; font-weight: 600; letter-spacing: .01em;
                color: #3b5bdb; margin: .9rem 0 .15rem 0; }
.lesson-goal  { font-size: .92rem; font-style: italic; color: #444;
                margin: 0 0 .5rem 0; }
</style>
"""

def load_set(set_no: int) -> tuple[str, list[dict]]:
    """
    Load one set's problems.

    Returns (lesson_context, problems). `condition` and `seed` are stripped
    here and never reach the browser. The study is blind, and a rater who
    views source must not be able to tell which pipeline produced an item.

    The lesson IS sent: raters need the specific IM lesson to judge Lesson
    Alignment against. It says nothing about which pipeline made the item:
    every condition draws on the same ten lessons.
    """
    path = SURVEY_DATA / f"main_set{set_no}.json"
    if not path.is_file():
        return "", []
    data = json.loads(path.read_text(encoding="utf-8"))
    probs = [{"item_id": p["item_id"], "text": p["text"],
               "lesson_id": p.get("lesson_id", ""), "lesson": p.get("lesson", {})}
              for p in data["problems"]]
    return data.get("lesson_context", ""), probs


def load_set_meta(set_no: int) -> dict[str, dict]:
    """
    Researcher-facing keys per item_id: which pipeline produced it, which seed
    schema it came from, and which set it is in.

    Deliberately separate from load_set(): these values are looked up
    server-side when a rater submits and written straight to the responses tab.
    They never reach the browser, so the study stays blind while the sheet
    still says which pipeline each rating belongs to.
    """
    path = SURVEY_DATA / f"main_set{set_no}.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {p["item_id"]: {"condition": p.get("condition", ""),
                           "seed": p.get("seed", ""),
                           "set": str(set_no)}
            for p in data["problems"]}


META_COLS = ["condition", "seed", "set"]


def _params() -> dict:
    """`set` comes from our own link; Prolific appends PID / STUDY_ID / SESSION_ID."""
    qp = st.query_params
    raw_set = (qp.get("set") or "").strip()
    try:
        set_no = int(raw_set)
    except ValueError:
        set_no = 0
    return {
        "set": set_no if 1 <= set_no <= N_SETS else 0,
        "raw_set": raw_set,
        "pid": (qp.get("PROLIFIC_PID") or "").strip(),
        "study_id": (qp.get("STUDY_ID") or "").strip(),
        "session_id": (qp.get("SESSION_ID") or "").strip(),
    }


# --------------------------------------------------------------- persistence
# Rows carry the Prolific ID in both the email and name columns, matching the
# calibration app: irr_report.py identifies raters by evaluator_name. The set is
# recoverable from item_id (each problem belongs to exactly one set), so no extra
# column is needed to join ratings back to the item pool.
def save_draft(pid: str, ratings: dict, idx: int, total: int) -> None:
    storage.save_draft(SCOPE, pid, {"index": idx, "ratings": ratings})
    answered = sum(1 for v in ratings.values() if len(v) == len(RUBRIC))
    storage.save_progress(SCOPE, pid, "", answered, total, f"problem {idx + 1} of {total}")


def submit(pid: str, ratings: dict, set_no: int) -> None:
    storage.submit_response(SCOPE, pid, pid, ratings, [f for f, _, _, _ in RUBRIC],
                            meta=load_set_meta(set_no), meta_cols=META_COLS)
    storage.delete_draft(SCOPE, pid)


# ------------------------------------------------------------------ screens
def lesson_panel(item: dict) -> None:
    """
    The specific IM lesson this problem targets, with a link to the free
    Kendall Hunt edition.

    Lesson Alignment is rated against THIS lesson's objectives, not against the
    unit in general, so the rater has to be able to open it. The objectives are
    shown inline as well as linked: they are the text the problem was written
    against, and a rater who does not click still sees what they are judging.
    """
    L = item.get("lesson") or {}
    if not L:
        return
    st.markdown(f"<div class='lesson-label'>{L.get('label','')}</div>",
                unsafe_allow_html=True)
    goal = L.get("student_facing_goal", "")
    if goal:
        st.markdown(f"<div class='lesson-goal'>{goal}</div>", unsafe_allow_html=True)
    # A merged/renumbered lesson is explained OUTSIDE the expander. Otherwise the
    # rater sees a lesson title that does not match the goal line above it, with
    # the explanation hidden behind a click most people will not make.
    if L.get("note"):
        st.caption(L["note"])
    with st.expander("Lesson objectives: rate Lesson Alignment against these"):
        for g in L.get("learning_goals", []):
            st.markdown(f"- {g}")
    if L.get("url"):
        st.link_button("Open this lesson on Illustrative Mathematics ↗", L["url"],
                       use_container_width=True)


def completion_screen(set_no: int) -> None:
    code = completion_code(set_no)
    st.success("Your ratings have been submitted. Thank you.")
    st.markdown("### Return to Prolific to complete the study")
    st.write("Copy the completion code below, or click the button, to finish and "
             "receive payment on Prolific.")
    st.code(code, language=None)
    st.link_button("Complete on Prolific →", COMPLETION_URL.format(code=code),
                   type="primary")


def intro_screen(set_no: int, total: int) -> str | None:
    """Returns the PID to start with, or None if the rater has not begun."""
    st.title("Geometry Problem Rating")
    st.markdown(
        f"You will rate **{total} geometry practice problems** on three criteria, "
        f"using the written 0\u20134 scoring guide in the sidebar. Each problem names "
        f"the specific lesson it was written for, which you can open in a new tab. "
        f"Some problems are well written and some have flaws; score each one "
        f"exactly as it is written."
    )
    st.markdown(DIRECTIONS_MD)
    st.markdown(f"""
**Before you begin**

- **Complete all {total} problems in one sitting.** This takes {MINUTES_PER_SET},
  which includes opening the linked lesson for each problem. Please set aside
  that time before you start.
- **Score objectively.** Judge each problem strictly against the written 0\u20134
  definitions in the sidebar, based on what the problem actually says, not on how
  you would have written it or on personal taste. Use the full 0\u20134 scale where
  the definitions call for it.
- **Open the lesson before rating Lesson Alignment.** That score is about how
  well the problem fits the lesson linked under it. The lesson changes from
  problem to problem, so check it each time.
- **Payment.** You will receive **{PAY_PER_SET}** through Prolific for this task.
  When you submit your last rating you will be shown a completion code.
""")
    st.divider()

    pid = st.session_state.get("pid", "")
    if pid:
        st.caption(f"Participant ID detected: `{pid}`")
    else:
        st.warning("No Prolific ID was found in the link. If you arrived from "
                   "Prolific, please return and use the study link. For testing, "
                   "enter an ID below.")
        pid = st.text_input("Prolific ID").strip()

    return pid if st.button("Begin", type="primary", disabled=not pid) else None


# ------------------------------------------------------------------ main
def main() -> None:
    st.set_page_config(page_title="Geometry Problem Evaluation",
                       page_icon="📐", layout="centered")
    params = _params()

    # ---------- hard stops: a misconfigured link must never serve the wrong items ----------
    if not params["set"]:
        st.error("This study link is missing its problem set.")
        st.caption(f"Expected `?set=N` with N between 1 and {N_SETS}; "
                   f"got {params['raw_set']!r}. Please return to Prolific and "
                   f"use the link from the study page.")
        return

    set_no = params["set"]
    context, problems = load_set(set_no)
    total = len(problems)
    if total == 0:
        st.error(f"Problem set {set_no} could not be loaded.")
        st.caption(f"survey_data/main_set{set_no}.json is missing or empty.")
        return
    if not completion_code(set_no):
        st.error(f"Problem set {set_no} is not ready to run yet.")
        st.caption("No Prolific completion code is configured for this set.")
        return

    st.session_state.setdefault("step", "intro")
    st.session_state.setdefault("idx", 0)
    st.session_state.setdefault("ratings", {})
    if params["pid"]:
        st.session_state["pid"] = params["pid"]
        st.session_state.setdefault("study_id", params["study_id"])
        st.session_state.setdefault("session_id", params["session_id"])

    # ---------- terminal state ----------
    if st.session_state.step == "done":
        completion_screen(set_no)
        return

    # ---------- intro ----------
    if st.session_state.step == "intro":
        pid = intro_screen(set_no, total)
        if pid:
            st.session_state["pid"] = pid
            # Already finished THIS set? Recover the completion screen rather than
            # re-running it. Scoped to the set on purpose: one rater works through
            # several sets, and must only be blocked from redoing a set they have
            # already submitted. Whether a rater may take more than one set is a
            # recruitment decision, enforced by Prolific's audience settings.
            try:
                done_already = storage.has_submitted(SCOPE, pid, ("set", str(set_no)))
            except RuntimeError as e:
                st.error("This study is not set up correctly yet.")
                st.caption(str(e))
                return
            if done_already:
                st.session_state.step = "done"
                st.rerun()
            d = storage.load_draft(SCOPE, pid) or {}
            st.session_state.update(ratings=d.get("ratings", {}),
                                    idx=int(d.get("index", 0)),
                                    step="survey")
            st.rerun()
        return

    # ---------- survey ----------
    pid = st.session_state["pid"]
    ratings = st.session_state["ratings"]
    # Clamp: a stale or hand-edited draft index must not crash st.progress.
    idx = max(0, min(int(st.session_state["idx"]), total - 1))
    item = problems[idx]

    answered = sum(1 for v in ratings.values() if len(v) == len(RUBRIC))
    # context is passed empty on purpose: the sidebar renders it under a
    # "Lesson alignment concepts" heading, and in the main study the lesson is
    # per-problem, shown in lesson_panel() rather than once for the whole set.
    sidebar("", answered, total)

    st.markdown(CSS + EXTRA_CSS, unsafe_allow_html=True)
    st.progress(idx / total)
    st.markdown(f"<div class='counter'>Problem {idx+1} of {total}</div>",
                unsafe_allow_html=True)
    st.markdown(f"<div class='problem-card'>{item['text']}</div>",
                unsafe_allow_html=True)
    lesson_panel(item)

    current = ratings.get(item["item_id"], {})
    for field, label, weight, blurb in RUBRIC:
        st.markdown(f"<div class='dim-name'>{label} "
                    f"<span style='opacity:.5;font-weight:400'>· {weight}</span></div>",
                    unsafe_allow_html=True)
        st.markdown(f"<div class='dim-help'>{blurb}</div>", unsafe_allow_html=True)
        prev = current.get(field)
        choice = st.radio(label, options=[0, 1, 2, 3, 4],
                          index=prev if prev is not None else None,
                          key=f"{item['item_id']}__{field}",
                          horizontal=True, label_visibility="collapsed")
        if choice is not None:
            current[field] = choice
        st.write("")
    ratings[item["item_id"]] = current

    complete = all(len(ratings.get(p["item_id"], {})) == len(RUBRIC) for p in problems)
    left, mid, right = st.columns([1, 2, 1])
    with left:
        prev_click = st.button("← Previous", disabled=(idx == 0), use_container_width=True)
    with right:
        if idx < total - 1:
            next_click = st.button("Next →", type="primary", use_container_width=True)
            submit_click = False
        else:
            submit_click = st.button("Submit ratings", type="primary",
                                     disabled=not complete, use_container_width=True)
            next_click = False
    with mid:
        if idx == total - 1 and not complete:
            st.caption(f"Rate all {total} problems on all three dimensions to submit.")

    # Persist only when the rater moves between problems, not on every rerun,
    # otherwise each radio click writes to Sheets and blows the API quota.
    if prev_click:
        save_draft(pid, ratings, idx - 1, total)
        st.session_state.idx = idx - 1
        st.rerun()
    elif next_click:
        save_draft(pid, ratings, idx + 1, total)
        st.session_state.idx = idx + 1
        st.rerun()
    elif submit_click:
        submit(pid, ratings, set_no)
        st.session_state.step = "done"
        st.rerun()


if __name__ == "__main__":
    main()

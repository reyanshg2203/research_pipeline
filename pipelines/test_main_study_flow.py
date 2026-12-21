"""
Dry-run tests for the main-study Prolific app (app_main_prolific.py).

Covers the things that would cost real money or real data if they broke:
  * the six sets partition the item pool exactly once, with item 75 held out
  * condition / seed never reach the browser (the study is blind)
  * a link with a missing or out-of-range ?set= serves NO problems
  * a set with no completion code configured refuses to start
  * a full 15-problem session writes one response row per item and clears its draft
  * a part-finished session resumes where the rater left off

Run:  python3 -m pytest pipelines/test_main_study_flow.py -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import storage  # noqa: E402
import app_main_prolific as app  # noqa: E402

APP = str(Path(__file__).resolve().parent / "app_main_prolific.py")
SCOPE = app.SCOPE
SURVEY_DATA = Path(__file__).resolve().parent / "survey_data"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Local-file storage in a temp dir, so nothing touches Sheets or the repo."""
    monkeypatch.setenv("SURVEY_STORAGE", "local")
    monkeypatch.setitem(storage.LOCAL_DIR, SCOPE, tmp_path / "main_prolific_responses")
    return tmp_path


@pytest.fixture
def coded(monkeypatch):
    """
    Give every set a completion code, as a published study would have.

    Set via env, not by patching the module: AppTest re-executes the script as a
    fresh module, so a patch on the already-imported app object would be lost.
    """
    for i in range(1, app.N_SETS + 1):
        monkeypatch.setenv(f"MAIN_COMPLETION_CODE_{i}", f"TESTCODE{i}")


def _boot(set_no: int, pid: str) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=30)
    at.query_params["set"] = str(set_no)
    at.query_params["PROLIFIC_PID"] = pid
    at.run()
    return at


def _btn(at: AppTest, label: str):
    """The button whose label starts with `label`. Buttons here carry no key, so
    they must be located positionally, not via at.button(key=...)."""
    for b in at.button:
        if b.label.startswith(label):
            return b
    raise AssertionError(f"no button starting with {label!r}; "
                         f"found {[b.label for b in at.button]}")


def _begin(at: AppTest) -> AppTest:
    _btn(at, "Begin").click().run()
    return at


def _score(at: AppTest, scores: tuple[int, int, int]) -> None:
    for radio, val in zip(at.radio, scores):
        radio.set_value(val).run()


def _click(at: AppTest, label: str) -> AppTest:
    _btn(at, label).click().run()
    return at


# --------------------------------------------------------------- the partition
def test_six_sets_partition_the_pool_exactly_once():
    seen: list[str] = []
    for i in range(1, app.N_SETS + 1):
        data = json.loads((SURVEY_DATA / f"main_set{i}.json").read_text(encoding="utf-8"))
        seen += [p["item_id"] for p in data["problems"]]
    assert len(seen) == 89, f"expected 89 ratable items, got {len(seen)}"
    assert len(set(seen)) == 89, "an item appears in more than one set"
    expected = {f"main_{n:03d}" for n in range(1, 91)} - {"main_075"}
    assert set(seen) == expected, "sets do not cover items 1-90 (minus 75) exactly"


def test_every_set_is_condition_balanced():
    for i in range(1, app.N_SETS + 1):
        data = json.loads((SURVEY_DATA / f"main_set{i}.json").read_text(encoding="utf-8"))
        mix: dict[str, int] = {}
        for p in data["problems"]:
            mix[p["condition"]] = mix.get(p["condition"], 0) + 1
        assert set(mix) == {"C1", "C2", "C3"}, f"set {i} is missing a condition: {mix}"
        assert max(mix.values()) - min(mix.values()) <= 1, f"set {i} is unbalanced: {mix}"


ALLOWED_CLIENT_KEYS = {"item_id", "text", "lesson_id", "lesson"}


def test_loader_strips_researcher_keys():
    """
    condition and seed must not reach the browser — the study is blind.

    The lesson may: raters need it to judge Lesson Alignment, and it does not
    identify the pipeline, since all three conditions draw on the same lessons.
    """
    for i in range(1, app.N_SETS + 1):
        _, probs = app.load_set(i)
        assert probs, f"set {i} loaded empty"
        for p in probs:
            leaked = set(p) - ALLOWED_CLIENT_KEYS
            assert not leaked, f"set {i} leaks {leaked}"
            assert "condition" not in p and "seed" not in p, f"set {i} unblinded"


# --------------------------------------------------------------- hard stops
@pytest.mark.parametrize("bad", ["", "0", "7", "abc", "-1"])
def test_bad_set_param_serves_no_problems(env, coded, bad):
    at = AppTest.from_file(APP, default_timeout=30)
    at.query_params["set"] = bad
    at.query_params["PROLIFIC_PID"] = "t01"
    at.run()
    assert not at.exception
    assert at.error, f"set={bad!r} should be refused"
    assert not at.radio, f"set={bad!r} served rating controls anyway"


def test_set_without_completion_code_refuses_to_start(env, monkeypatch):
    for i in range(1, app.N_SETS + 1):
        monkeypatch.delenv(f"MAIN_COMPLETION_CODE_{i}", raising=False)
    at = _boot(1, "t02")
    assert not at.exception
    assert at.error
    assert not at.radio


# --------------------------------------------------------------- full session
def test_full_session_writes_one_row_per_item(env, coded):
    at = _begin(_boot(1, "t03"))
    _, probs = app.load_set(1)
    total = len(probs)
    for n in range(total):
        assert not at.exception
        _score(at, (4, 3, 2))
        at = _click(at, "Next" if n < total - 1 else "Submit ratings")
    assert not at.exception
    assert storage.has_submitted(SCOPE, "t03")
    assert storage.load_draft(SCOPE, "t03") in (None, {}), "draft survived submission"

    import pandas as pd
    df = pd.read_csv(storage.LOCAL_DIR[SCOPE] / "responses.csv")
    assert len(df) == total, f"expected {total} rows, got {len(df)}"
    assert set(df["item_id"]) == {p["item_id"] for p in probs}
    assert set(df["geometric_accuracy"]) == {4}
    assert set(df["lesson_alignment"]) == {3}
    assert set(df["linguistic_clarity"]) == {2}
    # researcher-facing provenance, written server-side at submit time
    assert set(df["condition"]) == {"C1", "C2", "C3"}
    assert set(df["set"]) == {1}
    meta = app.load_set_meta(1)
    for _, row in df.iterrows():
        assert row["condition"] == meta[row["item_id"]]["condition"]
        assert row["seed"] == meta[row["item_id"]]["seed"]


def test_resume_returns_to_the_unfinished_problem(env, coded):
    at = _begin(_boot(2, "t04"))
    for _ in range(3):
        _score(at, (4, 4, 4))
        at = _click(at, "Next")
    assert not at.exception
    # same participant comes back on the same link
    at2 = _begin(_boot(2, "t04"))
    assert not at2.exception
    assert "Problem 4 of" in " ".join(m.value for m in at2.markdown), \
        "did not resume at the first unanswered problem"


def test_one_rater_can_work_through_several_sets(env, coded):
    """
    The same 3-4 calibrated raters take every set, so finishing set 1 must not
    lock a rater out of set 2. Dedupe is per (rater, set), not per rater.
    """
    def _finish(set_no, pid):
        at = _begin(_boot(set_no, pid))
        _, probs = app.load_set(set_no)
        for n in range(len(probs)):
            _score(at, (3, 3, 3))
            at = _click(at, "Next" if n < len(probs) - 1 else "Submit ratings")
        assert not at.exception, f"set {set_no} raised for {pid}"
        return at

    _finish(1, "rater_a")
    assert storage.has_submitted(SCOPE, "rater_a", ("set", "1"))
    assert not storage.has_submitted(SCOPE, "rater_a", ("set", "2"))

    # same rater, next set: must be served the survey, not the completion screen
    at2 = _begin(_boot(2, "rater_a"))
    assert not at2.exception
    assert at2.radio, "a rater who finished set 1 was locked out of set 2"
    _finish(2, "rater_a")

    import pandas as pd
    df = pd.read_csv(storage.LOCAL_DIR[SCOPE] / "responses.csv")
    mine = df[df["evaluator_email"] == "rater_a"]
    assert set(mine["set"]) == {1, 2}
    assert len(mine) == len(app.load_set(1)[1]) + len(app.load_set(2)[1])


def test_rater_cannot_redo_a_set_they_finished(env, coded):
    """The other half: blocked from the set they already submitted."""
    at = _begin(_boot(3, "rater_b"))
    _, probs = app.load_set(3)
    for n in range(len(probs)):
        _score(at, (2, 2, 2))
        at = _click(at, "Next" if n < len(probs) - 1 else "Submit ratings")
    assert not at.exception
    again = _begin(_boot(3, "rater_b"))
    assert not again.exception
    assert not again.radio, "a rater was served a set they had already submitted"
    assert any("TESTCODE3" in c.value for c in again.code)


def test_missing_set_column_is_reported_not_guessed(env, coded, monkeypatch):
    """
    A responses tab without a `set` column is misconfigured. Guessing either way
    is worse than saying so, so the app shows a visible error instead.
    """
    import pandas as pd
    d = storage.LOCAL_DIR[SCOPE]
    d.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{"evaluator_email": "rater_c", "evaluator_name": "rater_c",
                   "item_id": "main_007", "geometric_accuracy": 4,
                   "lesson_alignment": 4, "linguistic_clarity": 4,
                   "submitted_at": "2026-01-01T00:00:00"}]).to_csv(
        d / "responses.csv", index=False)
    at = _begin(_boot(1, "rater_c"))
    assert not at.exception, "a misconfigured sheet crashed instead of reporting"
    assert at.error
    assert not at.radio


def test_finished_participant_sees_completion_code_not_the_survey(env, coded):
    at = _begin(_boot(3, "t05"))
    _, probs = app.load_set(3)
    for n in range(len(probs)):
        _score(at, (2, 2, 2))
        at = _click(at, "Next" if n < len(probs) - 1 else "Submit ratings")
    assert not at.exception
    at2 = _begin(_boot(3, "t05"))
    assert not at2.exception
    assert not at2.radio, "a finished participant was served the survey again"
    assert any("TESTCODE3" in c.value for c in at2.code)


def test_each_set_boots_and_serves_its_own_items(env, coded):
    for i in range(1, app.N_SETS + 1):
        at = _begin(_boot(i, f"boot{i}"))
        assert not at.exception, f"set {i} raised"
        assert len(at.radio) == len(app.RUBRIC), f"set {i} did not render the rubric"
        _, probs = app.load_set(i)
        assert probs[0]["text"][:40] in " ".join(m.value for m in at.markdown), \
            f"set {i} did not serve its own first problem"


# --------------------------------------------------------------- provenance
def test_condition_is_recorded_but_never_sent_to_the_browser(env, coded):
    """The sheet must say which pipeline each rating belongs to; the rater must not."""
    for i in range(1, app.N_SETS + 1):
        meta = app.load_set_meta(i)
        _, probs = app.load_set(i)
        assert set(meta) == {p["item_id"] for p in probs}, f"set {i} meta/item mismatch"
        assert all(m["condition"] in {"C1", "C2", "C3"} for m in meta.values())
        assert all(m["set"] == str(i) for m in meta.values())
        # the blind loader still leaks nothing
        assert all(not (set(p) - ALLOWED_CLIENT_KEYS) for p in probs)
        assert all("condition" not in p and "seed" not in p for p in probs)


def test_meta_columns_are_appended_after_submitted_at(env, coded):
    """Existing tabs keep a valid header: provenance goes on the end, not the middle."""
    at = _begin(_boot(6, "t07"))
    _, probs = app.load_set(6)
    for n in range(len(probs)):
        _score(at, (1, 1, 1))
        at = _click(at, "Next" if n < len(probs) - 1 else "Submit ratings")
    assert not at.exception
    import pandas as pd
    df = pd.read_csv(storage.LOCAL_DIR[SCOPE] / "responses.csv")
    assert list(df.columns) == ["evaluator_email", "evaluator_name", "item_id",
                               "geometric_accuracy", "lesson_alignment",
                               "linguistic_clarity", "submitted_at",
                               "condition", "seed", "set"]


# --------------------------------------------------------------- IM lessons
def test_every_problem_carries_a_resolvable_im_lesson():
    """
    Lesson Alignment is rated against a specific IM lesson, so every problem
    must name one and link somewhere real.
    """
    import json
    catalog = json.loads((SURVEY_DATA / "lessons_im.json").read_text(encoding="utf-8"))
    for i in range(1, app.N_SETS + 1):
        _, probs = app.load_set(i)
        for p in probs:
            L = p["lesson"]
            assert p["lesson_id"] in catalog, f"{p['item_id']} has an unknown lesson"
            assert L["url"].startswith("https://im.kendallhunt.com/HS/students/2/3/"), \
                f"{p['item_id']} links outside IM Geometry Unit 3: {L['url']}"
            assert L["learning_goals"], f"{p['item_id']} lesson has no objectives"
            assert L["label"], f"{p['item_id']} lesson has no label"


def test_lesson_id_matches_the_seed():
    """The lesson shown must be the one the problem was generated from."""
    import json
    for i in range(1, app.N_SETS + 1):
        data = json.loads((SURVEY_DATA / f"main_set{i}.json").read_text(encoding="utf-8"))
        for p in data["problems"]:
            assert p["lesson_id"] == p["seed"].rsplit("_", 1)[0], \
                f"{p['item_id']}: lesson {p['lesson_id']} != seed {p['seed']}"


def test_mapping_follows_current_im_numbering_not_file_numbers():
    """
    Guards the renumbering. The lesson files come from an edition whose Unit 3
    had a standalone converse-of-Pythagoras lesson at 15. IM dropped it, folded
    the converse into lesson 14's summary, and shifted 16 -> 15.

    So the link must follow where the content lives NOW, not the file number:
      * local lesson_16 -> IM 15, NOT IM 16 ("Bank Shot", a pool-table problem)
      * local lesson_15 -> IM 14, where the converse now lives
    Mapping by file number would send raters to the wrong lesson for 18 items.
    """
    import json
    cat = json.loads((SURVEY_DATA / "lessons_im.json").read_text(encoding="utf-8"))
    assert cat["lesson_16"]["im_lesson"] == 15
    assert cat["lesson_16"]["url"].endswith("/2/3/15/index.html")
    assert cat["lesson_15"]["im_lesson"] == 14
    assert cat["lesson_15"]["note"], "the merged lesson needs an explanation"
    # 09 is Angle-Angle, 10 is SAS/SSS - near-identical goal lines, distinct lessons
    assert cat["lesson_09"]["im_lesson"] == 9
    assert cat["lesson_10"]["im_lesson"] == 10


def test_every_lesson_links_to_a_real_lesson_page():
    """No link may fall back to the unit index: raters need the lesson itself."""
    import json, re
    cat = json.loads((SURVEY_DATA / "lessons_im.json").read_text(encoding="utf-8"))
    for lid, v in cat.items():
        assert re.fullmatch(r"https://im\.kendallhunt\.com/HS/students/2/3/\d+/index\.html",
                            v["url"]), f"{lid} does not link to a lesson page: {v['url']}"
        assert 1 <= v["im_lesson"] <= 16, f"{lid} has an out-of-range lesson"

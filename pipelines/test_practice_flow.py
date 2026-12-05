"""
Dry-run tests for the practice phase. No real Google Sheet is ever touched:
local-backend tests use a temp dir; the sheets-path test swaps in an in-memory fake.

Run (from repo root):   python -m pytest pipelines/test_practice_flow.py -q
Needs streamlit>=1.28 (for streamlit.testing) and pytest.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import storage  # noqa: E402
import practice  # noqa: E402
from app_calibration import RUBRIC, ANCHORS  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(Path(__file__).resolve().parent / "app_calibration_prolific.py")
SCOPE = "cal_prolific_r2"
F = [f for f, _, _, _ in RUBRIC]  # geometric_accuracy, lesson_alignment, linguistic_clarity


def _item(n, ref=(4, 3, 2)):
    return {"id": f"prac_{n:02d}", "problem_text": f"Mock practice problem {n}.",
            "figure": None,
            "reference_scores": dict(zip(("GA", "LA", "LC"), ref)),
            "feedback": {"GA": f"GA why {n}", "LA": f"LA why {n}", "LC": f"LC why {n}"}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """3 mock practice items + isolated local storage."""
    ps = tmp_path / "practice_set.json"
    ps.write_text(json.dumps({"items": [_item(1), _item(2), _item(3)]}))
    monkeypatch.setattr(practice, "PRACTICE_PATH", ps)
    monkeypatch.setattr(storage, "LOCAL_DIR",
                        {k: tmp_path / k for k in ("cal", "cal_prolific", "cal_prolific_r2", "main")})
    monkeypatch.setenv("SURVEY_STORAGE", "local")
    return tmp_path


# ------------------------------------------------------------------ pure logic
def test_validation_rejects_bad_items():
    bad = _item(1); bad["reference_scores"]["GA"] = 5
    with pytest.raises(practice.PracticeSetError):
        practice._validate([bad])
    with pytest.raises(practice.PracticeSetError):
        practice._validate([_item(1), _item(1)])          # duplicate id
    missing = _item(1); del missing["feedback"]["LC"]
    with pytest.raises(practice.PracticeSetError):
        practice._validate([missing])


def test_shipped_set_is_valid_with_five_real_items(monkeypatch):
    monkeypatch.setattr(practice, "PRACTICE_PATH", Path(practice.__file__).parent
                        / "survey_data" / "practice_set.json")
    monkeypatch.delenv("PRACTICE_ALLOW_PLACEHOLDER", raising=False)
    items = practice.load_practice_items()
    assert [i["id"] for i in items] == [f"prac_0{n}" for n in range(1, 6)]
    assert not any(i.get("placeholder") for i in items)


def test_compare_flags_gap_of_two_or_more_and_uses_shared_anchors():
    rows = practice.compare(_item(1, ref=(4, 3, 2)),
                            dict(zip(F, (2, 3, 4))))        # gaps 2, 0, 2
    assert [r["flag"] for r in rows] == [True, False, True]
    assert rows[0]["anchor"] == ANCHORS["geometric_accuracy"][4]
    assert [r["gap"] for r in rows] == [2, 0, 2]
    assert not practice.compare(_item(1, ref=(4, 3, 2)), dict(zip(F, (3, 2, 1))))[0]["flag"]


def test_local_log_and_resume_logic(env):
    items = practice.load_practice_items()
    assert practice.first_unfinished(items, practice.load_practice_log(SCOPE, "p1")) == 0
    practice.log_attempt(SCOPE, "p1", "prac_01", dict(zip(F, (1, 2, 3))), 1)
    practice.log_attempt(SCOPE, "P1 ", "prac_02", dict(zip(F, (0, 0, 0))), 1)  # case/space-insens.
    counts = practice.load_practice_log(SCOPE, "p1")
    assert counts == {"prac_01": 1, "prac_02": 1}
    assert practice.first_unfinished(items, counts) == 2
    assert practice.load_practice_log(SCOPE, "other") == {}
    # nothing but practice.csv was written; responses/has_submitted unaffected
    assert not storage.has_submitted(SCOPE, "p1")
    assert sorted(p.name for p in (env / SCOPE).iterdir()) == ["practice.csv"]


# ------------------------------------------------------------------ fake Sheets
class FakeWS:
    def __init__(self, name, log, rows=None):
        self.name, self.log, self.rows = name, log, rows or [["hdr"]]

    def get_all_values(self): return [list(r) for r in self.rows]
    def row_values(self, i): return list(self.rows[i - 1])
    def append_row(self, row): self.log.append((self.name, "append_row")); self.rows.append(list(row))
    def append_rows(self, rows): self.log.append((self.name, "append_rows")); self.rows += rows
    def update(self, *a, **k): self.log.append((self.name, "update"))
    def delete_rows(self, *a, **k): self.log.append((self.name, "delete_rows"))


@pytest.fixture
def fake_sheets(env, monkeypatch):
    writes, tabs = [], {}
    def ws(name):
        if name not in tabs:
            tabs[name] = FakeWS(name, writes, [HDR] if name == "cal_practice" else None)
        return tabs[name]
    HDR = practice.HEADER
    monkeypatch.setattr(storage, "_backend", lambda: "sheets")
    monkeypatch.setattr(storage, "_ws", ws)
    return writes, tabs


def test_sheets_path_writes_only_cal_practice(fake_sheets):
    writes, tabs = fake_sheets
    practice.log_attempt(SCOPE, "pidA", "prac_01", dict(zip(F, (4, 3, 2))), 1)
    assert writes == [("cal_practice", "append_row")]
    row = tabs["cal_practice"].rows[-1]
    assert row[:5] == ["pidA", "prac_01", 4, 3, 2] and row[6] == 1 and row[5]
    assert practice.load_practice_log(SCOPE, "pidA") == {"prac_01": 1}


# ------------------------------------------------------------------ end-to-end UI
def _btn(at, label):
    for b in at.button:
        if label in b.label:
            return b
    raise AssertionError(f"no button containing {label!r}; have {[b.label for b in at.button]}")


def _boot(pid="t01"):
    at = AppTest.from_file(APP, default_timeout=30)
    at.query_params["PROLIFIC_PID"] = pid
    at.run()
    _btn(at, "Begin").click().run()
    return at


def _score(at, n, vals):
    for f, v in zip(F, vals):
        at.radio(key=f"practice__prac_{n:02d}__{f}").set_value(v)
    at.run()
    _btn(at, "Submit & see feedback").click().run()


def test_full_walkthrough_local(env, monkeypatch):
    monkeypatch.setenv("PRACTICE_ONLY", "0")
    at = _boot()
    assert not at.exception
    assert any("Practice problem 1 of 3" in m.value for m in at.markdown)
    assert _btn(at, "Submit & see feedback").disabled            # needs all 3 scores
    _score(at, 1, (2, 3, 4))                                     # vs ref (4,3,2): GA, LC flagged
    txt = " ".join(m.value for m in at.markdown)
    assert txt.count("differs by 2 or more") == 2
    assert "GA why 1" in " ".join(m.value for m in at.markdown)
    _btn(at, "Next").click().run()
    assert any("Practice problem 2 of 3" in m.value for m in at.markdown)
    _score(at, 2, (4, 3, 2)); _btn(at, "Next").click().run()
    _score(at, 3, (4, 3, 2))
    _btn(at, "Start the scored problems").click().run()
    assert any("Problem 1 of 10" in m.value for m in at.markdown)   # scored phase reached
    # practice wrote only practice.csv; completion/has_submitted untouched
    assert sorted(p.name for p in (env / SCOPE).iterdir()) == ["practice.csv"]
    assert not storage.has_submitted(SCOPE, "t01")
    assert storage.load_draft(SCOPE, "t01") is None


def test_refresh_resumes_at_first_unfinished(env):
    at = _boot("t02")
    _score(at, 1, (4, 3, 2)); _btn(at, "Next").click().run()
    _score(at, 2, (1, 1, 1))                                     # submitted, then "refresh" on feedback
    at2 = _boot("t02")                                           # brand-new session
    # feedback for the item just submitted is shown again; it is never skipped
    assert any("Practice problem 2 of 3" in m.value for m in at2.markdown)
    assert any("Your scores vs. reference scores" in m.value for m in at2.markdown)
    assert practice.load_practice_log(SCOPE, "t02") == {"prac_01": 1, "prac_02": 1}


def test_all_practice_done_skips_to_scored_and_draft_skips_practice(env, monkeypatch):
    monkeypatch.setenv("PRACTICE_ONLY", "0")
    for n in (1, 2, 3):
        practice.log_attempt(SCOPE, "t03", f"prac_{n:02d}", dict(zip(F, (4, 3, 2))), 1)
    at = _boot("t03")
    assert any("Problem 1 of 10" in m.value for m in at.markdown)
    storage.save_draft(SCOPE, "t04", {"index": 3, "ratings": {"x": {"geometric_accuracy": 2}}})
    at = _boot("t04")                                            # in-flight rater: no practice
    assert any("Problem 4 of 10" in m.value for m in at.markdown)


def test_missing_set_skips_practice(env, monkeypatch):
    monkeypatch.setattr(practice, "PRACTICE_PATH", env / "nope.json")   # no file -> skipped
    at = _boot("t05")
    assert any("Problem 1 of 10" in m.value for m in at.markdown)


def test_practice_enabled_false_skips_practice(env):
    src = Path(APP).read_text().replace("PRACTICE_ENABLED = True", "PRACTICE_ENABLED = False")
    copy = env / "app_flag_off.py"
    copy.write_text(src)
    at = AppTest.from_file(str(copy), default_timeout=30)
    at.query_params["PROLIFIC_PID"] = "t08"
    at.run()
    _btn(at, "Begin").click().run()
    assert any("Problem 1 of 10" in m.value for m in at.markdown)
    assert not (env / SCOPE / "practice.csv").exists()


def test_ui_flow_against_fake_sheets_never_writes_other_tabs(fake_sheets, monkeypatch):
    monkeypatch.setenv("PRACTICE_ONLY", "0")
    writes, tabs = fake_sheets
    at = _boot("t06")
    for n in (1, 2, 3):
        _score(at, n, (4, 3, 2))
        _btn(at, "Start the scored problems" if n == 3 else "Next").click().run()
    assert not at.exception
    assert set(w[0] for w in writes) == {"cal_practice"}         # nothing else written
    assert len(tabs["cal_practice"].rows) == 1 + 3
    assert not storage.has_submitted(SCOPE, "t06")


def test_practice_log_failure_does_not_block_rater(env, monkeypatch):
    def boom(*a, **k): raise RuntimeError("sheet down")
    monkeypatch.setattr(practice, "log_attempt", boom)
    at = _boot("t07")
    _score(at, 1, (4, 3, 2))
    assert not at.exception
    assert any("Your scores vs. reference scores" in m.value for m in at.markdown)


def test_practice_only_goes_to_completion(env):
    at = _boot()
    for n in range(1, 4):
        _score(at, n, (4, 4, 4))
        _btn(at, "Next" if n < 3 else "Finish").click().run()
    assert not at.exception
    assert any("Return to Prolific" in m.value or "submitted" in m.value.lower() for m in at.markdown)


def test_score_logged_before_feedback_and_refresh_reopens_feedback(env):
    at = _boot("t07")
    # score is written when "Submit & see feedback" is clicked, before Next exists
    for f, v in zip(F, (4, 3, 2)):
        at.radio(key=f"practice__prac_01__{f}").set_value(v)
    at.run()
    assert not any(b.label.startswith(("Next", "Finish")) for b in at.button)   # no skipping ahead
    _btn(at, "Submit & see feedback").click().run()
    assert practice.load_logged_scores(SCOPE, "t07", "prac_01") == dict(zip(F, (4, 3, 2)))
    assert any("Your scores vs. reference scores" in m.value for m in at.markdown)
    # rater refreshes (new session) before pressing Next: feedback for prac_01 is shown again
    at2 = _boot("t07")
    assert any("Practice problem 1 of 3" in m.value for m in at2.markdown)
    assert any("Your scores vs. reference scores" in m.value for m in at2.markdown)
    _btn(at2, "Next").click().run()
    assert any("Practice problem 2 of 3" in m.value for m in at2.markdown)
    assert len(practice._pid_rows(SCOPE, "t07")) == 1               # no duplicate row

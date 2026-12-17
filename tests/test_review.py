import pytest

from pipeline.llm import FakeProvider, ProviderError, ProviderFatal
from pipeline.review import CONTEXT, MISSING, REVIEW_SCHEMA, REVIEW_SYSTEM, WINDOW, review_cues, review_user_prompt, usable_fixes


def mk(n, blank=()):
    return [{"a": i, "b": i, "tokens": [f"w{i}"], "en": f"english sentence {i}", "zh": "" if i in blank else f"中文{i}"}
            for i in range(n)]


def fix(*pairs):
    return {"fixes": [{"i": i, "zh": zh} for i, zh in pairs]}


def test_blank_and_incomplete_cues_are_repaired_and_nothing_else_moves():
    cues, stats = mk(5, blank=(2,)), {}
    prov = FakeProvider([fix((2, "補上的翻譯"), (4, "完整的中文"))])
    out = review_cues(cues, prov, stats)
    assert [c["zh"] for c in out] == ["中文0", "中文1", "補上的翻譯", "中文3", "完整的中文"]
    assert [{k: v for k, v in c.items() if k != "zh"} for c in out] == [{k: v for k, v in c.items() if k != "zh"} for c in cues]
    assert cues[2]["zh"] == ""  # the input is not mutated
    assert stats == {"review_fixes": 2, "review_failed": 0, "untranslated": 0}
    assert prov.calls[0][0] == REVIEW_SYSTEM and prov.calls[0][2] == REVIEW_SCHEMA


def test_prompt_shows_neighbours_as_read_only_and_names_the_blanks():
    cues = mk(3 * WINDOW, blank=(WINDOW + 1,))
    p = review_user_prompt(cues, WINDOW, 2 * WINDOW - 1)
    before, rest = p.split("檢查範圍", 1)
    inside, after = rest.split("後文", 1)
    assert f"#{WINDOW - CONTEXT} " in before and f"#{WINDOW - CONTEXT - 1} " not in p
    assert f"#{WINDOW + 1} english sentence {WINDOW + 1}\n→ {MISSING}" in inside
    assert f"#{2 * WINDOW} " in after and f"#{2 * WINDOW + CONTEXT} " not in p
    assert p.endswith(f"必須全部補上：#{WINDOW + 1}")
    assert "前文" not in review_user_prompt(mk(3), 0, 2) and "缺翻譯" not in review_user_prompt(mk(3), 0, 2)


def test_fixes_that_would_make_a_cue_worse_are_dropped():
    cues = mk(4)
    bad = fix((0, " "), (1, "中文1"), (2, "still english"), (3, "長" * 80), (9, "範圍外"), (True, "布林"), (0, MISSING), (0, "#0 編號"))
    bad["fixes"] += [7, {"i": 0}, {"i": 0, "zh": None}]
    assert usable_fixes(bad, cues, 0, 3) == {}
    for junk in (None, "x", {}, {"fixes": 3}):
        assert usable_fixes(junk, cues, 0, 3) == {}
    assert usable_fixes(fix((0, "Uber。")), [dict(cues[0], zh="")], 0, 0) == {0: "Uber。"}  # a blank may be a bare name


def test_cue_outside_the_window_is_never_changed():
    n = WINDOW + 5
    out = review_cues(mk(n), FakeProvider([fix((WINDOW, "別的視窗")), fix((0, "別的視窗"))]))
    assert [c["zh"] for c in out] == [c["zh"] for c in mk(n)]


def test_windows_with_blanks_left_get_one_more_round_then_are_counted():
    n, stats = WINDOW + 5, {}
    prov = FakeProvider([fix(), fix((WINDOW, "補一")), fix()])
    out = review_cues(mk(n, blank=(WINDOW, WINDOW + 1)), prov, stats)
    assert len(prov.calls) == 3  # window 0 is complete and is not sent again
    assert out[WINDOW]["zh"] == "補一" and f"#{WINDOW}、" not in prov.calls[2][1]
    assert stats["untranslated"] == 1 and stats["review_fixes"] == 1


def test_failed_check_keeps_the_translation(capsys):
    stats = {}
    assert review_cues(mk(3), FakeProvider([ProviderError("slow")]), stats) == mk(3)
    assert stats == {"review_fixes": 0, "review_failed": 1, "untranslated": 0}
    assert "translation check of cues 0..2 skipped" in capsys.readouterr().err


@pytest.mark.parametrize("workers", [1, 4])
def test_fatal_error_stops_the_build(workers):
    with pytest.raises(ProviderFatal):
        review_cues(mk(3), FakeProvider([ProviderFatal("bad key", 401)]), workers=workers)


def test_parallel_windows_give_the_same_result_as_serial():
    class Echo:
        def complete_json(self, system, user, schema=None):
            lo = int(user.split("檢查範圍 #")[1].split("..")[0])
            return fix((lo, f"改{lo}"))
    cues = mk(4 * WINDOW)
    assert review_cues(cues, Echo(), workers=4) == review_cues(cues, Echo(), workers=1)


class Cached:
    """Answers from a list, but repeats itself for a repeated prompt like the real providers' cache."""
    def __init__(self, answers):
        self.answers, self.cache = list(answers), {}

    def complete_json(self, system, user, schema=None):
        if user not in self.cache:
            self.cache[user] = self.answers.pop(0)
        return self.cache[user]

    def forget(self, system, user, schema=None):
        self.cache.pop(user, None)


def test_second_round_is_a_new_question_even_when_the_first_changed_nothing():
    out = review_cues(mk(5, blank=(2,)), Cached([fix(), fix((2, "補上"))]))
    assert out[2]["zh"] == "補上"


def test_an_answer_that_leaves_blanks_is_not_kept_for_the_next_build():
    prov = Cached([fix(), fix(), fix((2, "補上"))])
    assert review_cues(mk(5, blank=(2,)), prov)[2]["zh"] == ""
    assert review_cues(mk(5, blank=(2,)), prov)[2]["zh"] == "補上"

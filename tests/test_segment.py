import pytest

from pipeline.llm import FakeProvider, ProviderError
from pipeline.segment import (
    SEGMENT_SCHEMA,
    SEGMENT_SYSTEM,
    finalize_cues,
    make_cues,
    rule_cues,
    segment_user_prompt,
    validate_cues,
)


def mk(n, gaps_after=(), gap=1.5, start=0):
    words, t = [], 0.0
    for i in range(n):
        words.append({"t": t, "e": t + 0.2, "w": f"w{start + i}", "timed": True})
        t += gap if i in gaps_after else 0.2
    return words


def cue(a, b, tokens=None, zh="中"):
    return {"a": a, "b": b, "tokens": tokens if tokens is not None else [f"W{i}" for i in range(a, b + 1)], "zh": zh}


def test_cues_cover_chunk_and_tokens_align():
    words = mk(8)
    resp = {"cues": [cue(4, 7), cue(0, 3)]}
    out = validate_cues(resp, 0, 7)
    assert [(c["a"], c["b"]) for c in out] == [(0, 3), (4, 7)]
    assert out[0]["tokens"] == ["W0", "W1", "W2", "W3"]
    fin = finalize_cues(out, words)
    assert fin[1]["en"] == "W4 W5 W6 W7"
    assert fin[0]["zh"] == "中"


def test_token_count_mismatch_falls_back_to_raw():
    words = mk(6)
    prov = FakeProvider([{"cues": [cue(0, 2, tokens=["A", "B"], zh="壞"), cue(3, 5, zh="好")]}])
    out = make_cues(words, (0, 5), prov)
    assert out[0]["tokens"] == ["w0", "w1", "w2"] and out[0]["zh"] == "壞"
    assert out[1]["tokens"] == ["W3", "W4", "W5"] and out[1]["zh"] == "好"


def test_tokens_with_whitespace_fall_back_to_raw():
    words = mk(6)
    prov = FakeProvider([{"cues": [cue(0, 2, tokens=["A", "B C", "D"], zh="壞"),
                                   cue(3, 5, tokens=["X", " ", "Z"], zh="空"),
                                   ]}])
    out = make_cues(words, (0, 5), prov)
    assert out[0]["tokens"] == ["w0", "w1", "w2"] and out[0]["zh"] == "壞"
    assert out[1]["tokens"] == ["w3", "w4", "w5"] and out[1]["zh"] == "空"


def spans(cues):
    return [(c["a"], c["b"], c["zh"]) for c in cues]


def test_overlapping_cue_is_dropped_and_its_words_asked_again():
    prov = FakeProvider([{"cues": [cue(0, 5, zh="一"), cue(4, 11, zh="二")]}, {"cues": [cue(6, 11, zh="三")]}])
    assert spans(make_cues(mk(12), (0, 11), prov)) == [(0, 5, "一"), (6, 11, "三")]


def test_salvage_drops_a_cue_whose_tokens_are_shifted_by_a_word_or_two():
    words = mk(30)
    shifted = cue(10, 19, tokens=[f"w{i}" for i in range(8, 18)])  # half the words match, none in place
    prov = FakeProvider([{"cues": [cue(0, 9, zh="一"), shifted]}, {"cues": [cue(10, 29, zh="二")]}])
    out = make_cues(words, (0, 29), prov)
    assert spans(out) == [(0, 9, "一"), (10, 29, "二")] and "10..29" in prov.calls[1][1]


def test_one_failed_retry_does_not_give_up_the_other_gaps():
    words = mk(40)
    prov = FakeProvider([{"cues": [cue(0, 9), cue(20, 29)]}, ProviderError("slow"), {"cues": [cue(30, 39, zh="補")]}])
    out = make_cues(words, (0, 39), prov)
    assert (30, 39, "補") in spans(out) and [c["zh"] for c in out if 10 <= c["a"] < 20] == [""]
    assert len(prov.calls) == 3


def test_many_gaps_are_asked_as_one_range():
    words = mk(60)
    prov = FakeProvider([{"cues": [cue(a, a) for a in range(0, 60, 4)]}, {"cues": [cue(1, 59, zh="整段")]}])
    assert spans(make_cues(words, (0, 59), prov)) == [(0, 0, "中"), (1, 59, "整段")] and len(prov.calls) == 2


def test_answer_that_stops_early_keeps_its_cues_and_asks_only_for_the_rest():
    words, stats = mk(30), {}
    prov = FakeProvider([{"cues": [cue(0, 9, zh="一")]}, {"cues": [cue(10, 19, zh="二")]}, {"cues": [cue(20, 29, zh="三")]}])
    out = make_cues(words, (0, 29), prov, stats)
    assert spans(out) == [(0, 9, "一"), (10, 19, "二"), (20, 29, "三")] and stats == {}
    users = [u for _, u, _ in prov.calls]
    assert "10..29" in users[1] and "9: w9" not in users[1].splitlines() and "20..29" in users[2]
    finalize_cues(out, words)


def test_skipped_word_joins_its_neighbour_without_another_call():
    words = mk(12)
    prov = FakeProvider([{"cues": [cue(0, 4), cue(6, 10)]}])  # 5 in the middle and 11 at the end are missing
    out = make_cues(words, (0, 11), prov)
    assert [(c["a"], c["b"]) for c in out] == [(0, 4), (5, 11)] and len(prov.calls) == 1
    assert out[1]["tokens"] == ["w5", "W6", "W7", "W8", "W9", "W10", "w11"]


def test_unusable_answer_is_asked_again_under_a_different_prompt_each_time():
    good = {"cues": [cue(0, 5, zh="好")]}
    prov = FakeProvider([{"cues": []}, {"cues": []}, good])
    assert spans(make_cues(mk(6), (0, 5), prov)) == [(0, 5, "好")]
    assert len({u for _, u, _ in prov.calls}) == 3  # the bad answers are cached by prompt


def test_retries_exhausted_leave_blank_rule_cues_only_for_the_missing_part(capsys):
    words, stats = mk(30), {}
    out = make_cues(words, (0, 29), FakeProvider([{"cues": [cue(0, 9, zh="一")]}, {"cues": []}, {"cues": []}]), stats)
    assert out[0]["zh"] == "一" and out[1:] == rule_cues(words, 10, 29)
    assert stats == {}  # not a dead chunk: part of it is translated
    assert "words 10..29 fell back to rule cues" in capsys.readouterr().err


def test_provider_error_on_the_retry_keeps_the_first_answer():
    words = mk(30)
    out = make_cues(words, (0, 29), FakeProvider([{"cues": [cue(0, 9, zh="一")]}, ProviderError("slow")]))
    assert out[0]["zh"] == "一" and out[1:] == rule_cues(words, 10, 29)


def test_salvage_refuses_cues_whose_tokens_belong_to_other_words():
    words, stats = mk(30), {}
    slipped = {"cues": [cue(0, 9, tokens=[f"w{i}" for i in range(15, 25)])]}
    out = make_cues(words, (0, 29), FakeProvider([slipped] * 3), stats)
    assert out == rule_cues(words, 0, 29) and stats == {"fallback_chunks": 1}


def test_salvage_survives_malformed_cues():
    bad = [5, {"a": "x", "b": 2}, {"a": 3, "b": 1, "tokens": [], "zh": ""}, {"a": 0, "b": 2, "tokens": [1], "zh": "x"}, cue(40, 50)]
    prov = FakeProvider([{"cues": bad}, "junk", {"cues": [cue(0, 5, zh="好")]}])
    assert spans(make_cues(mk(6), (0, 5), prov)) == [(0, 5, "好")]


def test_out_of_range_index_rejects_batch():
    assert validate_cues({"cues": [cue(0, 2), cue(3, 6)]}, 0, 5) is None
    assert validate_cues({"cues": [cue(-1, 2), cue(3, 5)]}, 0, 5) is None
    assert validate_cues({"cues": [cue(0, 2)]}, 0, 5) is None  # does not reach b
    assert validate_cues({"cues": [cue(1, 5)]}, 0, 5) is None  # does not start at a
    assert validate_cues({"cues": [cue(0, 1), cue(3, 5)]}, 0, 5) is None  # gap


def test_bad_types_reject_batch():
    good = cue(0, 5)
    assert validate_cues({}, 0, 5) is None
    assert validate_cues({"cues": []}, 0, 5) is None
    assert validate_cues({"cues": "x"}, 0, 5) is None
    assert validate_cues({"cues": [dict(good, a="0")]}, 0, 5) is None
    assert validate_cues({"cues": [dict(good, a=True)]}, 0, 5) is None
    assert validate_cues({"cues": [dict(good, tokens="abc")]}, 0, 5) is None
    assert validate_cues({"cues": [dict(good, tokens=[1] * 6)]}, 0, 5) is None
    assert validate_cues({"cues": [dict(good, zh=3)]}, 0, 5) is None
    assert validate_cues({"cues": [5]}, 0, 5) is None
    assert validate_cues({"cues": [cue(3, 2)]}, 0, 5) is None
    assert validate_cues({"cues": [good]}, 0, 5) is not None


def test_provider_error_uses_rule_cues_with_empty_zh(capsys):
    words = mk(5)
    out = make_cues(words, (0, 4), FakeProvider([ProviderError("x")]))
    assert out == [{"a": 0, "b": 4, "tokens": ["w0", "w1", "w2", "w3", "w4"], "zh": ""}]
    assert "x" in capsys.readouterr().err


def test_rule_cues_split_on_gap_or_14_words():
    words = mk(6, gaps_after=(1,))
    out = rule_cues(words, 0, 5)
    assert [(c["a"], c["b"]) for c in out] == [(0, 1), (2, 5)]
    long = mk(30, gap=0.2)
    out = rule_cues(long, 0, 29)
    assert [(c["a"], c["b"]) for c in out] == [(0, 13), (14, 27), (28, 29)]
    assert rule_cues(long, 5, 9)[0]["tokens"] == ["w5", "w6", "w7", "w8", "w9"]


def test_user_prompt_uses_global_indices_and_make_cues_passes_schema():
    words = mk(10)
    p = segment_user_prompt(words, 4, 7)
    assert "4..7" in p and "4 個" in p
    lines = p.splitlines()
    assert "4: w4" in lines and "7: w7" in lines and "3: w3" not in lines
    prov = FakeProvider([{"cues": [cue(4, 7)]}])
    make_cues(words, (4, 7), prov)
    system, user, schema = prov.calls[0]
    assert system == SEGMENT_SYSTEM and user == p and schema == SEGMENT_SCHEMA


def test_finalize_requires_full_contiguous_coverage():
    words = mk(6)
    c = [cue(0, 2), cue(3, 5)]
    assert finalize_cues(list(reversed(c)), words)[0]["a"] == 0
    with pytest.raises(ValueError):
        finalize_cues([cue(0, 2), cue(4, 5)], words)
    with pytest.raises(ValueError):
        finalize_cues([cue(0, 2)], words)


def test_segment_system_mentions_global_indices():
    assert "全域索引" in SEGMENT_SYSTEM
    assert "Hoffa" not in SEGMENT_SYSTEM


def test_fatal_provider_error_propagates_through_make_cues():
    from pipeline.llm import ProviderFatal
    with pytest.raises(ProviderFatal):
        make_cues(mk(20), (0, 19), FakeProvider([ProviderFatal("API key 無效或沒有權限", 401)]))

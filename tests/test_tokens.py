import pytest

from usage_forecast import tokens

PRICES = {"claude-fable-5-1": {"input": 10, "output": 50, "cache_read": 0.25}}


def test_cost_uses_cache_multipliers_and_1m_suffix():
    m = tokens.Msg(0, "claude-fable-5-1[1m]", input=1_000_000, output=0, cache_read=1_000_000,
                   cache_write_5m=1_000_000, cache_write_1h=1_000_000)
    # 10 + 0.25 + 12.5 (1.25x) + 20 (2x)
    assert tokens.msg_cost(m, PRICES) == pytest.approx(42.75)


def test_unknown_model_is_reported_not_priced():
    msgs = {"a": tokens.Msg(5, "claude-new-9", output=10)}
    t = tokens.summarize(msgs, 0, 10, PRICES)
    assert t.output == 10 and t.cost == 0 and t.unpriced_models == {"claude-new-9"}


def test_summarize_window_and_model_filter():
    msgs = {"a": tokens.Msg(5, "claude-fable-5-1", output=1_000_000),
            "b": tokens.Msg(50, "claude-fable-5-1", output=1_000_000),
            "c": tokens.Msg(6, "claude-opus-5-5", output=1)}
    t = tokens.summarize(msgs, 0, 10, PRICES, model_contains="fable")
    assert t.messages == 1 and t.cost == pytest.approx(50.0)


def test_scan_collects_session_titles_preferring_the_users_name(tmp_path):
    import json
    d = tmp_path / "-home-u-work-proj"
    d.mkdir()
    usage = {"type": "assistant", "timestamp": "2026-11-11T11:00:00Z",
             "message": {"id": "m1", "model": "claude-fable-5-2", "usage": {"input_tokens": 5}}}
    lines = [{"type": "ai-title", "aiTitle": "自動の名前", "sessionId": "s1"},
             {"type": "custom-title", "customTitle": "付けた名前", "sessionId": "s1"},
             {"type": "ai-title", "aiTitle": "後の自動の名前", "sessionId": "s1"},
             {"type": "ai-title", "aiTitle": "別", "sessionId": "s2"}, usage]
    (d / "s1.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines))
    titles = {}
    msgs = tokens.scan(str(tmp_path), titles=titles)
    assert titles == {"s1": "付けた名前", "s2": "別"}
    assert list(msgs) == ["m1"] and msgs["m1"].session == "s1"

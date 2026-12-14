import pytest
from usage_forecast import hourly, tokens
from usage_forecast.config import Config
from usage_forecast.timeutil import fmt_jst, parse_jst

H = 3600
PRICES = {"claude-opus-5-5": {"input": 4, "output": 20, "cache_read": 0.2, "cache_write_5m": 5.0}}
T0 = parse_jst("2026/11/11 20:00:00")


PRICES["claude-fable-5-2"] = {"input": 8, "output": 40, "cache_read": 0.2, "cache_write_5m": 10.0}


def msg(ts, cw=1_000_000, session="s1", project="-home-u-work-proj", model="claude-opus-5-5", agent=""):
    m = tokens.Msg(ts, model, cache_write_5m=cw)
    m.session, m.project, m.agent = session, project, agent
    return m


def test_hourly_rows_buckets_and_top_session():
    msgs = {"a": msg(T0 + 60), "b": msg(T0 + 120, cw=3_000_000, session="s2abcdefgh"),
            "c": msg(T0 + 2 * H + 5), "d": msg(T0 + 9 * H)}
    rows = hourly.hourly_rows(msgs, PRICES, "pc1", T0, T0 + 2 * H)
    assert [r[0][11:16] for r in rows] == ["20:00", "22:00"]  # idle hour 21 and the later hour are left out
    assert rows[0][1:4] == ["pc1", 20.0, 4.0]
    assert rows[0][6:] == ["proj s2abcdef", 15.0, 0.0, 0.0, ""]


def test_hourly_rows_name_the_sessions_that_used_the_model():
    fable = "claude-fable-5-2"
    msgs = {"a": msg(T0 + 60, session="aaaaaaaa-1", model=fable),
            "b": msg(T0 + 120, cw=2_000_000, session="bbbbbbbb-2", model=fable, agent="agent-x"),
            "c": msg(T0 + 180, session="cccccccc-3")}
    rows = hourly.hourly_rows(msgs, PRICES, "pc1", T0, T0, model_label="Fable", titles={"aaaaaaaa-1": "設定の見直し"})
    assert rows[0][2] == 35.0 and rows[0][8:10] == [30.0, 3.0]
    assert rows[0][10] == "proj bbbbbbbb $20.00 サブのみ / 設定の見直し (proj aaaaaaaa) $10.00"


def test_hourly_rows_cap_the_session_list(monkeypatch):
    monkeypatch.setattr(hourly, "MAX_LISTED", 2)
    msgs = {str(i): msg(T0 + i, session="s%d" % i, model="claude-fable-5-2", cw=(i + 1) * 1000) for i in range(4)}
    rows = hourly.hourly_rows(msgs, PRICES, "pc1", T0, T0, model_label="Fable")
    assert rows[0][10].startswith("proj s3 ") and rows[0][10].endswith(" / 他2件")


def test_pivot_fills_idle_hours_and_orders_machines():
    rows = [[fmt_jst(T0), "pc1", 5], [fmt_jst(T0), "pc2", 30], [fmt_jst(T0 + 2 * H), "pc1", 7],
            [fmt_jst(T0 - 40 * 86400), "old", 99]]
    header, hourly_, daily = hourly.build_pivot(rows, T0 + 3 * H + 10, hours=4, days=2)
    assert header == ["時刻", "pc2", "pc1"]
    assert [r[1:] for r in hourly_] == [[0, 0], [30, 5], [0, 0], [0, 7]]  # 19:00 .. 22:00
    assert hourly_[-1][0].endswith("22:00:00")
    assert daily[-1][1:] == [30, 12] and len(daily) == 2


def test_pivot_merges_small_machines(monkeypatch):
    monkeypatch.setattr(hourly, "MAX_MACHINES", 3)
    rows = [[fmt_jst(T0), "pc%d" % i, i] for i in range(1, 6)]
    header, _, daily = hourly.build_pivot(rows, T0 + H + 10, hours=2, days=1)
    assert header == ["時刻", "pc5", "pc4", "その他"]
    assert daily[0][1:] == [5, 4, 6]


class FakeClient:
    def __init__(self):
        self.rows, self.chart, self.filled = [], None, None

    def fill_hourly_extra(self, machine, rows):
        self.filled = (machine, rows)

    def append_hourly(self, rows):
        self.rows += rows

    def read_hourly(self):
        return [list(r) for r in self.rows]

    def write_machine_chart(self, header, hourly_, daily):
        self.chart = (header, hourly_, daily)


def test_update_is_incremental(tmp_path, monkeypatch):
    msgs = {"a": msg(T0 + 60), "b": msg(T0 + H + 60)}
    monkeypatch.setattr(hourly.tokens, "scan", lambda d, since_ts, titles=None: msgs)
    cfg = Config(var_dir=str(tmp_path), machine_name="pc1", token_prices=PRICES)
    c = FakeClient()
    hourly.update(cfg, c, now=T0 + H + 400)          # only 20:00 is over and settled
    assert [r[0][11:16] for r in c.rows] == ["20:00"]
    c.chart = None
    hourly.update(cfg, c, now=T0 + H + 1000)         # nothing new: no rows, no chart rewrite
    assert len(c.rows) == 1 and c.chart is None
    hourly.update(cfg, c, now=T0 + 2 * H + 400)      # 21:00 now settled
    assert [r[0][11:16] for r in c.rows] == ["20:00", "21:00"]
    assert c.chart[0] == ["時刻", "pc1"]


def test_failed_chart_rebuild_is_retried(tmp_path, monkeypatch):
    msgs = {"a": msg(T0 + 60)}
    monkeypatch.setattr(hourly.tokens, "scan", lambda d, since_ts, titles=None: msgs)
    cfg = Config(var_dir=str(tmp_path), machine_name="pc1", token_prices=PRICES)
    c = FakeClient()

    def quota(*a):
        raise RuntimeError("429")
    c.read_hourly = quota
    with pytest.raises(RuntimeError):
        hourly.update(cfg, c, now=T0 + H + 400)      # rows appended, chart rebuild fails
    assert len(c.rows) == 1 and c.chart is None
    del c.read_hourly
    hourly.update(cfg, c, now=T0 + H + 1000)         # no new rows, but the chart is rebuilt now
    assert len(c.rows) == 1 and c.chart[0] == ["時刻", "pc1"]
    c.chart = None
    hourly.update(cfg, c, now=T0 + H + 1500)         # done: no further rewrites
    assert c.chart is None


def test_rows_written_before_the_model_columns_are_filled_in_once(tmp_path, monkeypatch):
    msgs = {"a": msg(T0 + 60, model="claude-fable-5-2"), "b": msg(T0 + H + 60)}
    seen = []

    def scan(d, since_ts, titles=None):
        seen.append(since_ts)
        titles["s1"] = "名前"
        return msgs
    monkeypatch.setattr(hourly.tokens, "scan", scan)
    cfg = Config(var_dir=str(tmp_path), machine_name="pc1", token_prices=PRICES)
    hourly._save_state(str(tmp_path / "hourly-state.json"), {"last_hour": T0})   # 20:00 written by the old code
    c = FakeClient()
    hourly.update(cfg, c, now=T0 + 2 * H + 400)
    assert seen[0] < T0                                   # scanned back over the old rows
    assert [r[0][11:16] for r in c.rows] == ["21:00"]     # only the new hour is appended
    machine, old = c.filled
    assert machine == "pc1" and [r[0][11:16] for r in old] == ["20:00"]
    assert old[0][8] == 10.0 and old[0][10] == "名前 (proj s1) $10.00"
    c.filled = None
    hourly.update(cfg, c, now=T0 + 3 * H + 400)
    assert c.filled is None and seen[-1] == T0 + 2 * H

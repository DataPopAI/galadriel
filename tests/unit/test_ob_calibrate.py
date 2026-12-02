from tools.ob_calibrate import (
    MS,
    NS,
    absorption,
    choose_ofi_window,
    derive,
    pct,
    refill_latencies,
    runs,
    spearman,
    sweep_levels,
)


def test_pct_nearest_rank() -> None:
    xs = [float(i) for i in range(1, 101)]
    assert pct(xs, 5) == 5.0
    assert pct(xs, 50) == 50.0
    assert pct(xs, 100) == 100.0
    assert pct([], 50) is None


def test_runs_skip_none() -> None:
    assert runs([1, 1, None, 2, 2, 2, 1]) == [2, 3, 1]


def test_spearman_sign() -> None:
    a = [float(i) for i in range(20)]
    assert spearman(a, a) == 1.0
    assert spearman(a, [-x for x in a]) == -1.0


def test_refill_latency() -> None:
    series = {("BID", 100): [(0, 100), (1 * MS, 40), (31 * MS, 85), (40 * MS, 90)]}
    assert refill_latencies(series, 0.8) == [30.0]
    # no refill inside 5 s: nothing measured
    late = {("ASK", 1): [(0, 100), (MS, 10), (6 * NS, 100)]}
    assert refill_latencies(late, 0.8) == []


def test_sweep_levels_window() -> None:
    ev = [(0, "ASK", 1), (50 * MS, "ASK", 2), (400 * MS, "ASK", 1), (0, "BID", 1)]
    lv = sweep_levels(ev, 100 * MS)
    assert max(lv) == 3


def test_ofi_window_prefers_predictive() -> None:
    ofi: list[tuple[int, float]] = []
    mids: list[tuple[int, float]] = []
    mid = 100.0
    for s in range(0, 2000):
        v = 1.0 if (s // 10) % 2 == 0 else -1.0
        ofi.append((s * NS, v))
        mids.append((s * NS, mid))
        mid += 0.05 * (1 if ((s - 10) // 10) % 2 == 0 else -1)
    w, scores = choose_ofi_window(ofi, mids)
    assert w in scores
    assert scores[w] is not None


def test_absorption_holds() -> None:
    vol = dict.fromkeys(range(400), 1.0)
    vol[350] = 50.0
    px = dict.fromkeys(range(400), 100.0)
    rs, holds = absorption(vol, px, 5.0)
    assert max(rs) == 50.0
    assert holds
    assert max(holds) >= 49


def test_derive_thin_sample_is_null() -> None:
    c: dict[str, object] = {
        "coverage_min_pts": [],
        "skew_tbt_ms": [],
        "skew_data_ms": [],
        "prints_per_flow_window": [],
        "classified_lots_per_flow_window": [],
        "ofi": [],
        "mids": [],
        "magnet_scores": [],
        "magnet_leaders": {"buy": [], "sell": []},
        "refill_ms": [10.0] * 5,
        "tbt_gap_ms": [],
        "consumed": [],
        "sec_vol": {},
        "sec_px": {},
    }
    out = derive(c, {"FLOW_WINDOW_SEC": 60, "BUCKET": 5.0})
    assert out["MIN_COVERAGE_PTS"]["value"] is None
    assert out["ICE_REFILL_MS"]["value"] is None  # fewer than 30 events
    assert out["CVD_SLOPE_SEC"]["value"] == 60.0
    assert out["OFI_WINDOW_SEC"]["value"] == 10.0

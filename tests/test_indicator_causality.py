from __future__ import annotations

import math
from typing import Callable, Mapping, Sequence, Union

import numpy as np
import pandas as pd
import pytest

from src.indicators.bbwp import calculate_bbw, calculate_bbwp
from src.indicators.fisher import fisher_transform
from src.indicators.market_momentum import _compute_momentum_series
from src.indicators.pmarp import calculate_pmarp
from src.indicators.rvol import calculate_rvol_series

ArrayOutput = Union[np.ndarray, pd.Series, Mapping[str, Union[np.ndarray, pd.Series]]]


def _normalize_output(output: ArrayOutput) -> dict[str, np.ndarray]:
    if isinstance(output, Mapping):
        return {
            str(key): np.asarray(val, dtype=np.float64)
            for key, val in output.items()
        }
    return {"output": np.asarray(output, dtype=np.float64)}


def _max_causal_diff(full_prefix: np.ndarray, cut_out: np.ndarray) -> float:
    """Strict element-wise causal diff treating NaN/Inf mismatches as infinite error."""
    a = np.asarray(full_prefix, dtype=np.float64)
    b = np.asarray(cut_out, dtype=np.float64)
    if a.shape != b.shape:
        raise ValueError(f"Shape mismatch: {a.shape} vs {b.shape}")

    a_nan = np.isnan(a)
    b_nan = np.isnan(b)
    both_nan = a_nan & b_nan
    if np.any(a_nan ^ b_nan):
        return math.inf

    a_inf = np.isinf(a)
    b_inf = np.isinf(b)
    any_inf = a_inf | b_inf
    if np.any(any_inf):
        same_signed_inf = a_inf & b_inf & (np.sign(a) == np.sign(b))
        if np.any(any_inf & ~same_signed_inf):
            return math.inf

    finite_mask = ~(both_nan | any_inf)
    if not np.any(finite_mask):
        return 0.0
    return float(np.max(np.abs(a[finite_mask] - b[finite_mask])))


def _assert_causal_prefix(
    run_fn: Callable[[int], ArrayOutput],
    n_total: int,
    cut_lengths: Sequence[int],
    *,
    perturb_fn: Callable[[int], ArrayOutput] | None = None,
    tol: float = 1e-12,
) -> None:
    """Assert determinism, prefix-truncation invariance, non-empty finite values, and suffix perturbation invariance."""
    full_1 = _normalize_output(run_fn(n_total))
    full_2 = _normalize_output(run_fn(n_total))

    assert set(full_1.keys()) == set(full_2.keys()), "Non-deterministic output keys"
    for key, arr1 in full_1.items():
        arr2 = full_2[key]
        assert arr1.shape == (n_total,), f"Expected full length {n_total} for {key}, got {arr1.shape}"
        assert arr2.shape == (n_total,), f"Expected full length {n_total} for {key}, got {arr2.shape}"
        det_diff = _max_causal_diff(arr1, arr2)
        assert det_diff <= tol, f"Non-deterministic output for {key}: diff={det_diff}"

    for k in cut_lengths:
        cut = _normalize_output(run_fn(k))
        assert set(cut.keys()) == set(full_1.keys()), f"Key mismatch at cut={k}"
        for key, cut_arr in cut.items():
            assert cut_arr.shape == (k,), f"Expected length {k} for {key}, got {cut_arr.shape}"
            finite_count = int(np.isfinite(cut_arr).sum())
            assert finite_count > 0, f"All-NaN/non-finite output for {key} at cut={k}"
            diff = _max_causal_diff(full_1[key][:k], cut_arr)
            assert diff <= tol, f"Prefix truncation drift for {key} at cut={k}: diff={diff}"

        if perturb_fn is not None:
            pert = _normalize_output(perturb_fn(k))
            assert set(pert.keys()) == set(full_1.keys()), f"Perturbed key mismatch at cut={k}"
            for key, pert_arr in pert.items():
                assert pert_arr.shape == (n_total,), (
                    f"Expected length {n_total} for perturbed {key}, got {pert_arr.shape}"
                )
                p_diff = _max_causal_diff(full_1[key][:k], pert_arr[:k])
                assert p_diff <= tol, (
                    f"Future perturbation leaked into prefix for {key} at cut={k}: diff={p_diff}"
                )


def _make_synthetic_ohlcv(n: int = 600, seed: int = 42) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    log_rets = rng.normal(loc=0.0004, scale=0.018, size=n)
    close = 100.0 * np.exp(np.cumsum(log_rets))
    spread = rng.uniform(0.002, 0.025, size=n)
    high = close * (1.0 + spread)
    low = close * (1.0 - spread * rng.uniform(0.3, 0.9, size=n))
    volume = rng.lognormal(mean=14.0, sigma=0.6, size=n)
    dates = pd.date_range("2020-01-01", periods=n, freq="B").strftime("%Y-%m-%d")
    return pd.DataFrame(
        {
            "date": dates,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }
    )


def _perturb_suffix(arr: np.ndarray, k: int) -> np.ndarray:
    out = arr.copy()
    out[k:] = (out[k:] * 5.0)[::-1]
    return out


class TestIndicatorCausality:
    def test_pmarp_causality_and_warmup_boundary(self) -> None:
        df = _make_synthetic_ohlcv(600)
        close = df["close"].to_numpy()

        def run_fn(k: int) -> np.ndarray:
            return calculate_pmarp(pd.Series(close[:k])).to_numpy()

        def perturb_fn(k: int) -> np.ndarray:
            return calculate_pmarp(pd.Series(_perturb_suffix(close, k))).to_numpy()

        _assert_causal_prefix(
            run_fn,
            n_total=600,
            cut_lengths=[150, 151, 300, 599],
            perturb_fn=perturb_fn,
        )

        # Boundary: < 150 returns all-NaN
        short = calculate_pmarp(pd.Series(close[:149])).to_numpy()
        assert len(short) == 149
        assert np.all(np.isnan(short))

    def test_bbw_causality(self) -> None:
        df = _make_synthetic_ohlcv(600)
        close = df["close"].to_numpy()

        def run_fn(k: int) -> np.ndarray:
            return calculate_bbw(pd.Series(close[:k])).to_numpy()

        def perturb_fn(k: int) -> np.ndarray:
            return calculate_bbw(pd.Series(_perturb_suffix(close, k))).to_numpy()

        _assert_causal_prefix(
            run_fn,
            n_total=600,
            cut_lengths=[13, 14, 300, 599],
            perturb_fn=perturb_fn,
        )

        # Boundary: < 13 (default bb_period=13) returns all-NaN
        short = calculate_bbw(pd.Series(close[:12])).to_numpy()
        assert len(short) == 12
        assert np.all(np.isnan(short))

    def test_bbwp_causality_and_warmup_boundary(self) -> None:
        df = _make_synthetic_ohlcv(600)
        close = df["close"].to_numpy()

        def run_fn(k: int) -> np.ndarray:
            return calculate_bbwp(pd.Series(close[:k])).to_numpy()

        def perturb_fn(k: int) -> np.ndarray:
            return calculate_bbwp(pd.Series(_perturb_suffix(close, k))).to_numpy()

        _assert_causal_prefix(
            run_fn,
            n_total=600,
            cut_lengths=[265, 266, 300, 599],
            perturb_fn=perturb_fn,
        )

        # Boundary: < 265 returns all-NaN
        short = calculate_bbwp(pd.Series(close[:264])).to_numpy()
        assert len(short) == 264
        assert np.all(np.isnan(short))

    def test_rvol_series_causality(self) -> None:
        df = _make_synthetic_ohlcv(600)
        vol = df["volume"].to_numpy()

        def run_fn(k: int) -> np.ndarray:
            return calculate_rvol_series(pd.Series(vol[:k])).to_numpy()

        def perturb_fn(k: int) -> np.ndarray:
            return calculate_rvol_series(pd.Series(_perturb_suffix(vol, k))).to_numpy()

        _assert_causal_prefix(
            run_fn,
            n_total=600,
            cut_lengths=[121, 122, 300, 599],
            perturb_fn=perturb_fn,
        )

        # Boundary: <= 120 (default lookback=120) returns all-NaN
        short = calculate_rvol_series(pd.Series(vol[:120])).to_numpy()
        assert len(short) == 120
        assert np.all(np.isnan(short))

    def test_fisher_transform_causality_and_min_length_error(self) -> None:
        df = _make_synthetic_ohlcv(600)
        high = df["high"].to_numpy()
        low = df["low"].to_numpy()

        def run_fn(k: int) -> dict[str, np.ndarray]:
            out = fisher_transform(high[:k], low[:k])
            return {
                "value": out["value"],
                "fisher": out["fisher"],
                "trigger": out["trigger"],
            }

        def perturb_fn(k: int) -> dict[str, np.ndarray]:
            # Scale & reverse both high and low in lockstep to preserve high >= low > 0
            p_high = _perturb_suffix(high, k)
            p_low = _perturb_suffix(low, k)
            assert np.all(p_high >= p_low) and np.all(p_low > 0.0)
            out = fisher_transform(p_high, p_low)
            return {
                "value": out["value"],
                "fisher": out["fisher"],
                "trigger": out["trigger"],
            }

        _assert_causal_prefix(
            run_fn,
            n_total=600,
            cut_lengths=[9, 10, 300, 599],
            perturb_fn=perturb_fn,
        )

        # Boundary: < 9 raises ValueError
        with pytest.raises(ValueError):
            fisher_transform(high[:8], low[:8])

    def test_market_momentum_series_causality_and_min_days_none(self) -> None:
        df = _make_synthetic_ohlcv(600)
        cols = ("log_return", "daily_momentum", "momentum_21d", "zscore")

        def _extract(res: pd.DataFrame | None) -> dict[str, np.ndarray]:
            assert res is not None
            return {c: res[c].to_numpy() for c in cols}

        def run_fn(k: int) -> dict[str, np.ndarray]:
            sub = df.iloc[:k][["date", "close", "volume"]].copy()
            return _extract(_compute_momentum_series(sub))

        def perturb_fn(k: int) -> dict[str, np.ndarray]:
            sub = df[["date", "close", "volume"]].copy()
            sub["close"] = _perturb_suffix(sub["close"].to_numpy(), k)
            sub["volume"] = _perturb_suffix(sub["volume"].to_numpy(), k)
            return _extract(_compute_momentum_series(sub))

        cut_lengths = [172, 173, 300, 599]
        _assert_causal_prefix(
            run_fn,
            n_total=600,
            cut_lengths=cut_lengths,
            perturb_fn=perturb_fn,
        )

        # Explicitly verify zscore itself has positive finite count at every cut
        for k in cut_lengths:
            out_k = run_fn(k)
            assert int(np.isfinite(out_k["zscore"]).sum()) > 0

        # Boundary: < 172 returns None
        assert _compute_momentum_series(df.iloc[:171][["date", "close", "volume"]]) is None


class TestCausalityHelperNegativeMetaTests:
    def test_centered_moving_average_leak_caught(self) -> None:
        df = _make_synthetic_ohlcv(200)
        close = df["close"].to_numpy()

        def leaky_centered_ma(k: int) -> np.ndarray:
            return (
                pd.Series(close[:k])
                .rolling(window=11, center=True, min_periods=1)
                .mean()
                .to_numpy()
            )

        with pytest.raises(AssertionError):
            _assert_causal_prefix(leaky_centered_ma, n_total=200, cut_lengths=[50, 120])

    def test_full_sample_zscore_leak_caught(self) -> None:
        df = _make_synthetic_ohlcv(200)
        close = df["close"].to_numpy()

        def leaky_full_zscore(k: int) -> np.ndarray:
            arr = close[:k]
            return (arr - float(arr.mean())) / float(arr.std(ddof=0))

        with pytest.raises(AssertionError):
            _assert_causal_prefix(leaky_full_zscore, n_total=200, cut_lengths=[50, 120])

    def test_nan_to_finite_drift_caught(self) -> None:
        df = _make_synthetic_ohlcv(200)
        close = df["close"].to_numpy()

        def nan_drift_signal(k: int) -> np.ndarray:
            out = close[:k].copy()
            # Full run backfills warmup index 0..4 with finite values, cut run leaves NaN
            if k < 200:
                out[:5] = np.nan
            return out

        assert _max_causal_diff(np.array([1.0, np.nan]), np.array([np.nan, np.nan])) == math.inf
        assert _max_causal_diff(np.array([math.inf, -math.inf]), np.array([math.inf, -math.inf])) == 0.0
        assert _max_causal_diff(np.array([math.inf]), np.array([-math.inf])) == math.inf
        assert _max_causal_diff(np.array([math.inf]), np.array([1.0])) == math.inf
        with pytest.raises(AssertionError):
            _assert_causal_prefix(nan_drift_signal, n_total=200, cut_lengths=[50, 120])

        # All-NaN cut must also be rejected (prevents all-NaN false green)
        with pytest.raises(AssertionError):
            _assert_causal_prefix(lambda k: np.full(k, np.nan), n_total=200, cut_lengths=[50])

    def test_nondeterministic_signal_caught(self) -> None:
        counter = {"calls": 0}

        def random_signal(k: int) -> np.ndarray:
            counter["calls"] += 1
            rng = np.random.default_rng(1000 + counter["calls"])
            return rng.standard_normal(k)

        with pytest.raises(AssertionError):
            _assert_causal_prefix(random_signal, n_total=200, cut_lengths=[50, 120])

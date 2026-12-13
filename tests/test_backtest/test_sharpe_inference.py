from __future__ import annotations

import math

import numpy as np
import pytest
from scipy import stats

from backtest.pipeline.primitives.evaluation import newey_west_tstat
from backtest.sharpe_inference import (
    SharpeInferenceResult,
    bartlett_autocorr_factor,
    central_moments,
    deflated_sharpe_ratio,
    expected_maximum_sharpe,
    minimum_track_record_length,
    probabilistic_sharpe_ratio,
    sharpe_inference,
    sharpe_ratio,
    sharpe_variance_factor,
)

EULER_MASCHERONI = 0.5772156649015329


def _make_series_with_exact_stats(
    n: int,
    target_sr: float,
    *,
    seed: int = 123,
) -> np.ndarray:
    """Create a symmetric-ish finite series with exact sample Sharpe = target_sr."""
    rng = np.random.default_rng(seed)
    half = rng.standard_normal(n // 2)
    base = np.concatenate([half, -half])
    if n % 2 == 1:
        base = np.append(base, 0.0)
    # Zero mean, exact unit ddof=1 std
    base = base - base.mean()
    base = base / base.std(ddof=1)
    return base + target_sr


def _make_normal_like_exact_moments(n: int, target_sr: float) -> np.ndarray:
    """Construct a deterministic 1D array with exact skew=0, kurtosis=3, sample SR=target_sr."""
    # Symmetric 3-point distribution with exact kurtosis=3:
    # Weights 4/6 at 0, 1/6 at +sqrt(3), 1/6 at -sqrt(3):
    # E[X]=0, E[X^2]=(2/6)*3=1, E[X^3]=0, E[X^4]=(2/6)*9=3.
    assert n % 6 == 0
    k = n // 6
    a = math.sqrt(3.0)
    base = np.concatenate([np.zeros(4 * k), np.full(k, a), np.full(k, -a)])
    std_ddof1 = float(base.std(ddof=1))
    return base + target_sr * std_ddof1


class TestClosedFormReferences:
    def test_sharpe_variance_factor_closed_form(self) -> None:
        sr, skew, kurt = 0.15, -0.4, 5.2
        expected = 1.0 - skew * sr + ((kurt - 1.0) / 4.0) * sr * sr
        assert sharpe_variance_factor(sr, skew, kurt) == pytest.approx(expected, rel=0.0, abs=1e-12)

    def test_probabilistic_sharpe_ratio_closed_form(self) -> None:
        sr, n, skew, kurt, bench, ac = 0.12, 252.0, -0.35, 4.5, 0.02, 1.4
        factor = 1.0 - skew * sr + ((kurt - 1.0) / 4.0) * sr * sr
        z = (sr - bench) * math.sqrt(n - 1.0) / math.sqrt(ac * factor)
        expected = float(stats.norm.cdf(z))
        actual = probabilistic_sharpe_ratio(sr, n, skew, kurt, bench, autocorr_factor=ac)
        assert actual == pytest.approx(expected, rel=0.0, abs=1e-12)

    def test_expected_maximum_sharpe_euler_mascheroni_exact(self) -> None:
        sr_std = 0.08
        n_trials = 25
        z1 = float(stats.norm.ppf(1.0 - 1.0 / n_trials))
        z2 = float(stats.norm.ppf(1.0 - math.exp(-1.0) / n_trials))
        expected = sr_std * ((1.0 - EULER_MASCHERONI) * z1 + EULER_MASCHERONI * z2)
        actual = expected_maximum_sharpe(sr_std, n_trials)
        assert actual == pytest.approx(expected, rel=0.0, abs=1e-12)
        # Edge cases: single trial or zero dispersion
        assert expected_maximum_sharpe(0.2, 1) == 0.0
        assert expected_maximum_sharpe(0.0, 50) == 0.0

    def test_deflated_sharpe_ratio_closed_form(self) -> None:
        sr, n, skew, kurt, n_trials = 0.14, 300.0, -0.2, 3.8, 15
        sr_benchmark = 0.01
        ac_psi, ac_null = 1.25, 1.10
        eff_sr_std = math.sqrt(ac_null / (n - 1.0))
        z1 = float(stats.norm.ppf(1.0 - 1.0 / n_trials))
        z2 = float(stats.norm.ppf(1.0 - math.exp(-1.0) / n_trials))
        expected_sr0 = sr_benchmark + eff_sr_std * (
            (1.0 - EULER_MASCHERONI) * z1 + EULER_MASCHERONI * z2
        )
        factor = 1.0 - skew * sr + ((kurt - 1.0) / 4.0) * sr * sr
        z = (sr - expected_sr0) * math.sqrt(n - 1.0) / math.sqrt(ac_psi * factor)
        expected_dsr = float(stats.norm.cdf(z))

        dsr, sr0 = deflated_sharpe_ratio(
            sr,
            n,
            skew,
            kurt,
            n_trials,
            sr_benchmark=sr_benchmark,
            autocorr_factor=ac_psi,
            autocorr_factor_null=ac_null,
        )
        assert sr0 == pytest.approx(expected_sr0, rel=0.0, abs=1e-12)
        assert dsr == pytest.approx(expected_dsr, rel=0.0, abs=1e-12)

    def test_minimum_track_record_length_closed_form_and_inversion(self) -> None:
        sr, skew, kurt, bench, alpha, ac = 0.11, -0.5, 4.2, 0.02, 0.95, 1.3
        factor = sharpe_variance_factor(sr, skew, kurt)
        z_alpha = float(stats.norm.ppf(alpha))
        expected = 1.0 + ac * factor * (z_alpha**2) / ((sr - bench) ** 2)
        mintrl = minimum_track_record_length(sr, skew, kurt, bench, alpha, autocorr_factor=ac)
        assert mintrl == pytest.approx(expected, rel=0.0, abs=1e-12)

        psr_at_mintrl = probabilistic_sharpe_ratio(
            sr, mintrl, skew, kurt, bench, autocorr_factor=ac
        )
        assert psr_at_mintrl == pytest.approx(alpha, rel=0.0, abs=1e-10)

    def test_central_moments_matches_scipy_biased(self) -> None:
        rng = np.random.default_rng(7)
        arr = rng.exponential(scale=1.5, size=200) - 1.0
        mean, skew, kurt, n = central_moments(arr)
        assert n == 200
        assert mean == pytest.approx(float(np.mean(arr)), rel=0.0, abs=1e-12)
        assert skew == pytest.approx(float(stats.skew(arr, bias=True)), rel=0.0, abs=1e-12)
        assert kurt == pytest.approx(
            float(stats.kurtosis(arr, fisher=False, bias=True)), rel=0.0, abs=1e-12
        )


class TestDynamicMinTRLDSRInversion:
    def test_dynamic_mintrl_dsr_exact_reference_case(self) -> None:
        # Exact moments: n=252, sr=0.1, skew=0, kurtosis=3, n_trials=20, alpha=0.95, lag=0
        returns = _make_normal_like_exact_moments(252, target_sr=0.1)
        res = sharpe_inference(returns, n_trials=20, alpha=0.95, autocorr_lag=0)
        assert isinstance(res, SharpeInferenceResult)
        assert res.n == 252
        assert res.sr == pytest.approx(0.1, rel=0.0, abs=1e-12)
        assert res.skew == pytest.approx(0.0, rel=0.0, abs=1e-12)
        assert res.kurtosis == pytest.approx(3.0, rel=0.0, abs=1e-12)
        assert math.isfinite(res.mintrl_dsr)
        assert res.mintrl_dsr == pytest.approx(1261.015, rel=0.0, abs=1e-2)

        # Plugging n=mintrl_dsr back into deflated_sharpe_ratio(sr_std=None) yields DSR == alpha
        dsr_check, _ = deflated_sharpe_ratio(
            res.sr,
            res.mintrl_dsr,
            res.skew,
            res.kurtosis,
            n_trials=20,
            sr_std=None,
            sr_benchmark=res.sr_benchmark,
            autocorr_factor=res.autocorr_factor_psi,
            autocorr_factor_null=res.autocorr_factor_null,
        )
        assert dsr_check == pytest.approx(0.95, rel=0.0, abs=1e-10)

    def test_dynamic_mintrl_dsr_with_autocorr_lag(self) -> None:
        rng = np.random.default_rng(99)
        eps = rng.standard_normal(400)
        # Positive AR(1) with drift
        r = np.empty_like(eps)
        r[0] = eps[0]
        for i in range(1, len(eps)):
            r[i] = 0.45 * r[i - 1] + eps[i]
        r = r * 0.01 + 0.0018

        res = sharpe_inference(
            r,
            sr_benchmark=0.01,
            n_trials=15,
            sr_std=None,
            alpha=0.90,
            autocorr_lag=5,
        )
        assert math.isfinite(res.mintrl_dsr)
        assert res.mintrl_dsr > res.mintrl
        dsr_check, _ = deflated_sharpe_ratio(
            res.sr,
            res.mintrl_dsr,
            res.skew,
            res.kurtosis,
            n_trials=15,
            sr_std=None,
            sr_benchmark=0.01,
            autocorr_factor=res.autocorr_factor_psi,
            autocorr_factor_null=res.autocorr_factor_null,
        )
        assert dsr_check == pytest.approx(0.90, rel=0.0, abs=1e-10)

    def test_fixed_sr_std_mintrl_dsr_inversion(self) -> None:
        returns = _make_series_with_exact_stats(300, target_sr=0.25, seed=11)
        res = sharpe_inference(
            returns,
            sr_benchmark=0.02,
            n_trials=10,
            sr_std=0.05,
            alpha=0.95,
            autocorr_lag=0,
        )
        assert math.isfinite(res.mintrl_dsr)
        dsr_check, _ = deflated_sharpe_ratio(
            res.sr,
            res.mintrl_dsr,
            res.skew,
            res.kurtosis,
            n_trials=10,
            sr_std=0.05,
            sr_benchmark=0.02,
            autocorr_factor=res.autocorr_factor_psi,
            autocorr_factor_null=res.autocorr_factor_null,
        )
        assert dsr_check == pytest.approx(0.95, rel=0.0, abs=1e-10)

    def test_fixed_sr_std_unreachable_when_sr_below_sr0(self) -> None:
        returns = _make_series_with_exact_stats(200, target_sr=0.08, seed=13)
        res = sharpe_inference(returns, n_trials=20, sr_std=0.1, alpha=0.95)
        assert res.sr <= res.sr0
        assert res.mintrl_dsr == math.inf


class TestExcessReturnAndMonotonicity:
    def test_risk_free_and_benchmark_returns_equivalence(self) -> None:
        rng = np.random.default_rng(42)
        r = rng.normal(0.001, 0.015, size=120)
        rf = 0.0002
        b = np.full_like(r, rf)

        sr_rf = sharpe_ratio(r, risk_free=rf)
        sr_bench = sharpe_ratio(r, benchmark_returns=b)
        assert sr_rf == pytest.approx(sr_bench, rel=0.0, abs=1e-12)

        res_rf = sharpe_inference(r, risk_free=rf, n_trials=5)
        res_bench = sharpe_inference(r, benchmark_returns=b, n_trials=5)
        assert res_rf.sr == pytest.approx(res_bench.sr, rel=0.0, abs=1e-12)
        assert res_rf.psr == pytest.approx(res_bench.psr, rel=0.0, abs=1e-12)
        assert res_rf.dsr == pytest.approx(res_bench.dsr, rel=0.0, abs=1e-12)

    def test_time_varying_benchmark_returns_matches_manual_excess(self) -> None:
        rng = np.random.default_rng(101)
        r = rng.normal(0.002, 0.015, size=150)
        b = rng.normal(0.0005, 0.010, size=150)
        excess = r - b
        manual_sr = float(np.mean(excess) / np.std(excess, ddof=1))
        const_b0_sr = float(np.mean(r - b[0]) / np.std(r - b[0], ddof=1))
        assert not math.isclose(manual_sr, const_b0_sr, rel_tol=1e-2, abs_tol=1e-2)

        assert sharpe_ratio(r, benchmark_returns=b) == pytest.approx(manual_sr, rel=0.0, abs=1e-12)
        res_bench = sharpe_inference(r, benchmark_returns=b, n_trials=7, autocorr_lag=3)
        res_excess = sharpe_inference(excess, n_trials=7, autocorr_lag=3)
        assert res_bench.sr == pytest.approx(manual_sr, rel=0.0, abs=1e-12)
        assert res_bench.psr == pytest.approx(res_excess.psr, rel=0.0, abs=1e-12)
        assert res_bench.dsr == pytest.approx(res_excess.dsr, rel=0.0, abs=1e-12)
        assert res_bench.autocorr_factor_psi == pytest.approx(
            res_excess.autocorr_factor_psi, rel=0.0, abs=1e-12
        )

    def test_risk_free_and_benchmark_returns_mutually_exclusive(self) -> None:
        r = np.array([0.01, 0.02, -0.01, 0.03])
        b = np.array([0.001, 0.001, 0.001, 0.001])
        with pytest.raises(ValueError):
            sharpe_ratio(r, risk_free=0.001, benchmark_returns=b)
        with pytest.raises(ValueError):
            sharpe_inference(r, risk_free=0.001, benchmark_returns=b)

    def test_benchmark_returns_length_mismatch_rejected(self) -> None:
        r = np.array([0.01, 0.02, -0.01, 0.03])
        with pytest.raises(ValueError):
            sharpe_ratio(r, benchmark_returns=np.array([0.001]))
        with pytest.raises(ValueError):
            sharpe_ratio(r, benchmark_returns=np.array([0.001, 0.002]))
        with pytest.raises(ValueError):
            sharpe_inference(r, benchmark_returns=np.array([0.001, 0.002, 0.003]))

    def test_multiple_testing_monotonicity_and_single_trial_identity(self) -> None:
        returns = _make_series_with_exact_stats(250, target_sr=0.18, seed=21)
        res1 = sharpe_inference(returns, sr_benchmark=0.03, n_trials=1, alpha=0.95)
        res10 = sharpe_inference(returns, sr_benchmark=0.03, n_trials=10, alpha=0.95)
        res100 = sharpe_inference(returns, sr_benchmark=0.03, n_trials=100, alpha=0.95)

        assert res1.sr0 == pytest.approx(0.03, rel=0.0, abs=1e-12)
        assert res1.dsr == pytest.approx(res1.psr, rel=0.0, abs=1e-12)
        assert res1.mintrl_dsr == pytest.approx(res1.mintrl, rel=0.0, abs=1e-12)

        assert res1.sr0 < res10.sr0 < res100.sr0
        assert res1.dsr > res10.dsr > res100.dsr
        assert res1.mintrl_dsr < res10.mintrl_dsr < res100.mintrl_dsr
        for res in (res1, res10, res100):
            assert 0.0 <= res.dsr <= res.psr <= 1.0
            assert res.sr_annualized == pytest.approx(res.sr * math.sqrt(252.0), rel=0.0, abs=1e-12)


class TestHACAutocorrelation:
    def test_bartlett_kernel_matches_newey_west_tstat(self) -> None:
        rng = np.random.default_rng(314)
        eps = rng.standard_normal(200)
        series = np.empty_like(eps)
        series[0] = eps[0]
        for i in range(1, len(eps)):
            series[i] = 0.5 * series[i - 1] + eps[i]
        series = series + 0.5

        lag = 6
        ac_factor = bartlett_autocorr_factor(series, lag)
        nw_t, _ = newey_west_tstat(series, lag)
        gamma0 = float(np.mean((series - series.mean()) ** 2))
        naive_t = float(series.mean()) / math.sqrt(gamma0 / len(series))
        expected_factor = (naive_t / nw_t) ** 2
        assert ac_factor == pytest.approx(expected_factor, rel=0.0, abs=1e-12)
        assert bartlett_autocorr_factor(series, 0) == 1.0

    def test_positive_ar1_reduces_psr_dsr_and_increases_mintrl(self) -> None:
        rng = np.random.default_rng(77)
        eps = rng.standard_normal(500)
        r = np.empty_like(eps)
        r[0] = eps[0]
        for i in range(1, len(eps)):
            r[i] = 0.65 * r[i - 1] + eps[i]
        r = r * 0.01 + 0.002

        res0 = sharpe_inference(r, n_trials=5, autocorr_lag=0)
        res_hac = sharpe_inference(r, n_trials=5, autocorr_lag=10)

        assert res_hac.autocorr_factor_psi > 1.0
        assert res_hac.autocorr_factor_null > 1.0
        assert res_hac.n_eff < res0.n
        assert res_hac.psr < res0.psr
        assert res_hac.dsr < res0.dsr
        assert res_hac.mintrl > res0.mintrl
        assert res_hac.mintrl_dsr > res0.mintrl_dsr

    def test_negative_ar1_keeps_n_eff_above_n_without_capping(self) -> None:
        rng = np.random.default_rng(88)
        eps = rng.standard_normal(500)
        r = np.empty_like(eps)
        r[0] = eps[0]
        for i in range(1, len(eps)):
            r[i] = -0.6 * r[i - 1] + eps[i]
        r = r * 0.01 + 0.002

        res = sharpe_inference(r, n_trials=5, autocorr_lag=4)
        assert res.autocorr_factor_psi < 1.0
        assert res.n_eff > res.n
        assert res.n_eff == pytest.approx(
            1.0 + (res.n - 1.0) / res.autocorr_factor_psi, rel=0.0, abs=1e-12
        )

    def test_regime_volatility_produces_distinct_psi_and_null_factors(self) -> None:
        rng = np.random.default_rng(55)
        # Uncorrelated returns with persistent volatility clustering (low-vol / high-vol blocks)
        blocks = []
        for idx in range(10):
            sigma = 0.005 if idx % 2 == 0 else 0.03
            blocks.append(rng.normal(0.002, sigma, size=50))
        r = np.concatenate(blocks)

        res = sharpe_inference(r, n_trials=5, autocorr_lag=10)
        assert not math.isclose(
            res.autocorr_factor_psi, res.autocorr_factor_null, rel_tol=1e-3, abs_tol=1e-3
        )

    def test_hac_influence_function_exact_sign_and_values(self) -> None:
        rng = np.random.default_rng(2026)
        # Skewed autocorrelated returns with positive drift so psi sign (- vs +) clearly diverges
        base = rng.exponential(scale=1.0, size=240) - 1.0
        r = np.empty_like(base)
        r[0] = base[0]
        for i in range(1, len(base)):
            r[i] = 0.4 * r[i - 1] + base[i]
        r = r * 0.01 + 0.005
        lag = 4

        mu = float(np.mean(r))
        sr_ref = mu / float(np.std(r, ddof=1))
        sigma0 = float(np.sqrt(np.mean((r - mu) ** 2)))
        u = (r - mu) / sigma0
        psi_minus = u - 0.5 * sr_ref * (u**2 - 1.0)
        psi_plus = u + 0.5 * sr_ref * (u**2 - 1.0)

        def _raw_bartlett(x: np.ndarray, m: int) -> float:
            c = x - float(np.mean(x))
            g0 = float(np.dot(c, c) / len(c))
            lrv = g0 + sum(
                2.0 * (1.0 - k / (m + 1.0)) * float(np.dot(c[k:], c[:-k]) / len(c))
                for k in range(1, m + 1)
            )
            return lrv / g0

        exp_a_null = _raw_bartlett(u, lag)
        exp_a_psi = _raw_bartlett(psi_minus, lag)
        wrong_a_psi = _raw_bartlett(psi_plus, lag)
        assert not math.isclose(exp_a_psi, wrong_a_psi, rel_tol=1e-2, abs_tol=1e-2)

        res = sharpe_inference(r, autocorr_lag=lag)
        assert res.autocorr_factor_null == pytest.approx(exp_a_null, rel=0.0, abs=1e-12)
        assert res.autocorr_factor_psi == pytest.approx(exp_a_psi, rel=0.0, abs=1e-12)


class TestFailClosedValidation:
    @pytest.mark.parametrize(
        "bad_arr",
        [
            [],
            [0.01],
            [[0.01, 0.02], [0.03, 0.04]],
            [0.01, float("nan"), 0.02, 0.03],
            [0.01, float("inf"), 0.02, 0.03],
            [0.01, float("-inf"), 0.02, 0.03],
            np.array([True, False, True, False]),
            [True, False, True, False],
            [0.0, 0.0, 0.0, 0.0],
            np.full(252, 0.0001),
        ],
    )
    def test_invalid_arrays_rejected_across_array_functions(self, bad_arr) -> None:
        with pytest.raises(ValueError):
            sharpe_ratio(bad_arr)
        with pytest.raises(ValueError):
            central_moments(bad_arr)
        with pytest.raises(ValueError):
            bartlett_autocorr_factor(bad_arr, 0)
        with pytest.raises(ValueError):
            sharpe_inference(bad_arr)

    def test_n_less_than_3_rejected_for_moments_and_inference(self) -> None:
        two_pts = np.array([0.01, 0.03])
        assert math.isfinite(sharpe_ratio(two_pts))
        with pytest.raises(ValueError):
            central_moments(two_pts)
        with pytest.raises(ValueError):
            sharpe_inference(two_pts)

    @pytest.mark.parametrize("bad_bool", [True, False, np.bool_(True)])
    def test_bool_scalars_rejected(self, bad_bool) -> None:
        r = np.array([0.01, 0.02, -0.01, 0.03, 0.015])
        with pytest.raises(ValueError):
            sharpe_ratio(r, risk_free=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            bartlett_autocorr_factor(r, bad_bool)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            sharpe_variance_factor(bad_bool, 0.0, 3.0)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            probabilistic_sharpe_ratio(0.1, bad_bool, 0.0, 3.0)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            expected_maximum_sharpe(0.1, bad_bool)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            expected_maximum_sharpe(bad_bool, 5)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            deflated_sharpe_ratio(0.1, 100, 0.0, 3.0, bad_bool)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            minimum_track_record_length(0.1, 0.0, 3.0, alpha=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            sharpe_inference(r, n_trials=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            sharpe_inference(r, autocorr_lag=bad_bool)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            sharpe_inference(r, periods_per_year=bad_bool)  # type: ignore[arg-type]

    @pytest.mark.parametrize("bad_alpha", [0.05, 0.5, 1.0, -0.1, 1.2, float("nan"), float("inf")])
    def test_invalid_alpha_rejected(self, bad_alpha: float) -> None:
        r = np.array([0.01, 0.02, -0.01, 0.03, 0.015])
        with pytest.raises(ValueError):
            minimum_track_record_length(0.1, 0.0, 3.0, alpha=bad_alpha)
        with pytest.raises(ValueError):
            sharpe_inference(r, alpha=bad_alpha)

    def test_invalid_scalar_domains_rejected(self) -> None:
        r = np.array([0.01, 0.02, -0.01, 0.03, 0.015])
        with pytest.raises(ValueError):
            expected_maximum_sharpe(0.1, 0)
        with pytest.raises(ValueError):
            expected_maximum_sharpe(-0.01, 5)
        with pytest.raises(ValueError):
            probabilistic_sharpe_ratio(0.1, 1.0, 0.0, 3.0)
        with pytest.raises(ValueError):
            probabilistic_sharpe_ratio(0.1, 50.0, 0.0, 3.0, autocorr_factor=0.0)
        with pytest.raises(ValueError):
            deflated_sharpe_ratio(0.1, 50.0, 0.0, 3.0, 5, autocorr_factor_null=-1.0)
        with pytest.raises(ValueError):
            sharpe_inference(r, n_trials=0)
        with pytest.raises(ValueError):
            sharpe_inference(r, sr_std=-0.1)
        with pytest.raises(ValueError):
            sharpe_inference(r, periods_per_year=0.0)
        with pytest.raises(ValueError):
            bartlett_autocorr_factor(r, -1)
        with pytest.raises(ValueError):
            bartlett_autocorr_factor(r, len(r))
        with pytest.raises(ValueError):
            sharpe_inference(r, autocorr_lag=-1)
        with pytest.raises(ValueError):
            sharpe_inference(r, autocorr_lag=len(r))

    def test_non_positive_variance_factor_fails_closed(self) -> None:
        # Extreme skew makes 1 - skew * sr + ((kurt - 1)/4)*sr^2 <= 0
        sr, skew, kurt = 2.0, 5.0, 1.5
        assert sharpe_variance_factor(sr, skew, kurt) <= 0.0
        with pytest.raises(ValueError):
            probabilistic_sharpe_ratio(sr, 100.0, skew, kurt)
        with pytest.raises(ValueError):
            deflated_sharpe_ratio(sr, 100.0, skew, kurt, n_trials=5)
        # Even when sr <= sr_benchmark, invalid factor must fail closed
        with pytest.raises(ValueError):
            minimum_track_record_length(sr, skew, kurt, sr_benchmark=sr + 1.0)

    def test_sr_at_or_below_benchmark_gives_inf_mintrl(self) -> None:
        assert minimum_track_record_length(0.0, 0.0, 3.0, sr_benchmark=0.0) == math.inf
        assert minimum_track_record_length(-0.1, 0.0, 3.0, sr_benchmark=0.0) == math.inf

        r = _make_series_with_exact_stats(120, target_sr=-0.05, seed=5)
        res = sharpe_inference(r, sr_benchmark=0.0, n_trials=10)
        assert res.mintrl == math.inf
        assert res.mintrl_dsr == math.inf

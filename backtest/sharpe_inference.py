"""Single-period arithmetic Sharpe ratio statistical inference (PSR / DSR / MinTRL).

Conventions
-----------
- **Sharpe definition**: Single-period arithmetic excess Sharpe
  ``mean(excess) / std(excess, ddof=1)``, intentionally independent of the
  geometric ``cagr / annual_vol`` metric in ``backtest/metrics.py``.
- **Periodicity**: ``risk_free``, ``sr_benchmark``, and ``sr_std`` are all
  supplied in single-period units. ``sr_annualized = sr * sqrt(periods_per_year)``
  is computed for display only and never fed back into inference formulas.
- **Higher moments**: Skewness (``gamma_3``) and raw kurtosis (``gamma_4``,
  normal = ``3.0``) use biased central moments (divisor ``n``), matching
  ``scipy.stats.skew(..., bias=True)`` and
  ``scipy.stats.kurtosis(..., fisher=False, bias=True)``.
- **Autocorrelation adjustment**: Optional Bartlett HAC correction on the
  Ledoit-Wolf influence function ``psi = u - 0.5 * sr * (u^2 - 1)`` for the
  Sharpe estimator variance and on ``u`` for the null-Sharpe dispersion.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import numbers
from typing import Any

import numpy as np
from scipy import stats

EULER_MASCHERONI: float = 0.5772156649015329


@dataclass(frozen=True)
class SharpeInferenceResult:
    """Result bundle for single-period arithmetic Sharpe statistical inference."""

    n: int
    n_eff: float
    autocorr_lag: int
    autocorr_factor_psi: float
    autocorr_factor_null: float
    sr: float
    sr_annualized: float
    skew: float
    kurtosis: float
    sr_benchmark: float
    sr0: float
    psr: float
    dsr: float
    mintrl: float
    mintrl_dsr: float
    n_trials: int
    alpha: float
    periods_per_year: float


def _validate_finite_float(value: Any, name: str) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Real):
        raise ValueError(f"{name} must be a finite real number, got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return out


def _validate_int(value: Any, name: str) -> int:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Integral):
        raise ValueError(f"{name} must be a non-bool integer, got {value!r}")
    return int(value)


def _validate_1d_numeric(values: Any, name: str, *, min_len: int = 1) -> np.ndarray:
    if isinstance(values, (list, tuple)) and any(
        isinstance(item, (bool, np.bool_)) for item in values
    ):
        raise ValueError(f"{name} must not contain boolean values")
    raw = np.asarray(values)
    if raw.ndim != 1:
        raise ValueError(f"{name} must be a 1D array, got shape {raw.shape}")
    if raw.size < min_len:
        raise ValueError(f"{name} must have length >= {min_len}, got {raw.size}")
    if raw.dtype.kind == "b":
        raise ValueError(f"{name} must not have boolean dtype")
    if raw.dtype.kind not in ("i", "u", "f"):
        raise ValueError(f"{name} must have numeric dtype, got {raw.dtype}")
    arr = raw.astype(np.float64, copy=False)
    if not np.all(np.isfinite(arr)):
        raise ValueError(f"{name} must contain only finite values")
    return arr


def _compute_excess_returns(
    returns: Any,
    *,
    risk_free: float = 0.0,
    benchmark_returns: Any = None,
    min_len: int = 2,
) -> np.ndarray:
    r = _validate_1d_numeric(returns, "returns", min_len=min_len)
    rf = _validate_finite_float(risk_free, "risk_free")
    if benchmark_returns is not None:
        if rf != 0.0:
            raise ValueError(
                "risk_free must be 0.0 when benchmark_returns is provided"
            )
        b = _validate_1d_numeric(
            benchmark_returns, "benchmark_returns", min_len=min_len
        )
        if b.shape != r.shape:
            raise ValueError(
                f"benchmark_returns length ({b.size}) must equal returns length ({r.size})"
            )
        excess = r - b
    else:
        excess = r - rf

    if not np.all(np.isfinite(excess)):
        raise ValueError("excess returns contain non-finite values")
    return excess


def sharpe_ratio(
    returns: Any,
    *,
    risk_free: float = 0.0,
    benchmark_returns: Any = None,
) -> float:
    """Compute single-period arithmetic excess Sharpe ratio ``mean / std(ddof=1)``."""
    excess = _compute_excess_returns(
        returns,
        risk_free=risk_free,
        benchmark_returns=benchmark_returns,
        min_len=2,
    )
    if float(np.ptp(excess)) == 0.0:
        raise ValueError("excess returns are constant (zero dispersion)")
    std = float(excess.std(ddof=1))
    if not math.isfinite(std) or std <= 0.0:
        raise ValueError("excess returns standard deviation must be positive and finite")
    sr = float(excess.mean() / std)
    if not math.isfinite(sr):
        raise ValueError("computed Sharpe ratio is not finite")
    return sr


def central_moments(values: Any) -> tuple[float, float, float, int]:
    """Compute ``(mean, skew, raw_kurtosis, n)`` using biased central moments (divisor ``n``)."""
    arr = _validate_1d_numeric(values, "values", min_len=3)
    if float(np.ptp(arr)) == 0.0:
        raise ValueError("values are constant (zero variance)")
    n = int(arr.size)
    mean = float(arr.mean())
    centered = arr - mean
    m2 = float(np.mean(centered**2))
    if not math.isfinite(m2) or m2 <= 0.0:
        raise ValueError("second central moment must be positive and finite")
    skew = float(np.mean(centered**3) / (m2**1.5))
    kurtosis = float(np.mean(centered**4) / (m2**2))
    if not (math.isfinite(skew) and math.isfinite(kurtosis)):
        raise ValueError("computed skewness or kurtosis is not finite")
    return mean, skew, kurtosis, n


def bartlett_autocorr_factor(values: Any, lag: int) -> float:
    """Compute Bartlett HAC variance inflation factor ``LRV / gamma_0``.

    Allows negative autocorrelation to yield factors ``< 1.0`` without capping.
    """
    arr = _validate_1d_numeric(values, "values", min_len=2)
    lag_i = _validate_int(lag, "lag")
    n = int(arr.size)
    if lag_i < 0 or lag_i >= n:
        raise ValueError(f"lag must satisfy 0 <= lag < n ({n}), got {lag_i}")
    if float(np.ptp(arr)) == 0.0:
        raise ValueError("values are constant (zero variance)")
    if lag_i == 0:
        return 1.0

    centered = arr - float(arr.mean())
    gamma0 = float(np.dot(centered, centered) / n)
    if not math.isfinite(gamma0) or gamma0 <= 0.0:
        raise ValueError("variance gamma0 must be positive and finite")

    lrv = gamma0
    for k in range(1, lag_i + 1):
        gamma_k = float(np.dot(centered[k:], centered[:-k]) / n)
        weight = 1.0 - k / (lag_i + 1.0)
        lrv += 2.0 * weight * gamma_k

    if not math.isfinite(lrv) or lrv <= 0.0:
        raise ValueError("long-run variance must be positive and finite")
    factor = float(lrv / gamma0)
    if not math.isfinite(factor) or factor <= 0.0:
        raise ValueError("autocorrelation factor must be positive and finite")
    return factor


def sharpe_variance_factor(sr: float, skew: float, kurtosis: float) -> float:
    """Compute Mertens / Bailey-Lopez de Prado Sharpe variance scaling factor."""
    sr_f = _validate_finite_float(sr, "sr")
    skew_f = _validate_finite_float(skew, "skew")
    kurt_f = _validate_finite_float(kurtosis, "kurtosis")
    return float(1.0 - skew_f * sr_f + ((kurt_f - 1.0) / 4.0) * sr_f * sr_f)


def probabilistic_sharpe_ratio(
    sr: float,
    n: float,
    skew: float,
    kurtosis: float,
    sr_benchmark: float = 0.0,
    *,
    autocorr_factor: float = 1.0,
) -> float:
    """Compute Probabilistic Sharpe Ratio (PSR) against single-period ``sr_benchmark``."""
    sr_f = _validate_finite_float(sr, "sr")
    n_f = _validate_finite_float(n, "n")
    skew_f = _validate_finite_float(skew, "skew")
    kurt_f = _validate_finite_float(kurtosis, "kurtosis")
    bench_f = _validate_finite_float(sr_benchmark, "sr_benchmark")
    ac_f = _validate_finite_float(autocorr_factor, "autocorr_factor")

    if n_f <= 1.0:
        raise ValueError(f"n must be > 1, got {n_f}")
    if ac_f <= 0.0:
        raise ValueError(f"autocorr_factor must be > 0, got {ac_f}")

    factor = sharpe_variance_factor(sr_f, skew_f, kurt_f)
    if not math.isfinite(factor) or factor <= 0.0:
        raise ValueError(f"sharpe_variance_factor must be positive and finite, got {factor}")

    denom = math.sqrt(ac_f * factor)
    if not math.isfinite(denom) or denom <= 0.0:
        raise ValueError("PSR denominator must be positive and finite")

    z = (sr_f - bench_f) * math.sqrt(n_f - 1.0) / denom
    return float(stats.norm.cdf(z))


def expected_maximum_sharpe(sr_std: float, n_trials: int) -> float:
    """Compute Bailey-Lopez de Prado expected maximum Sharpe across ``n_trials``."""
    std_f = _validate_finite_float(sr_std, "sr_std")
    trials_i = _validate_int(n_trials, "n_trials")

    if std_f < 0.0:
        raise ValueError(f"sr_std must be >= 0, got {std_f}")
    if trials_i < 1:
        raise ValueError(f"n_trials must be >= 1, got {trials_i}")
    if trials_i == 1 or std_f == 0.0:
        return 0.0

    z1 = float(stats.norm.ppf(1.0 - 1.0 / trials_i))
    z2 = float(stats.norm.ppf(1.0 - math.exp(-1.0) / trials_i))
    return float(std_f * ((1.0 - EULER_MASCHERONI) * z1 + EULER_MASCHERONI * z2))


def deflated_sharpe_ratio(
    sr: float,
    n: float,
    skew: float,
    kurtosis: float,
    n_trials: int,
    *,
    sr_std: float | None = None,
    sr_benchmark: float = 0.0,
    autocorr_factor: float = 1.0,
    autocorr_factor_null: float | None = None,
) -> tuple[float, float]:
    """Compute Deflated Sharpe Ratio ``(dsr, sr0)``.

    When ``sr_std`` is ``None``, ``eff_sr_std = sqrt(eff_null_factor / (n - 1))``
    is used as the null-Sharpe standard error approximation, which differs from
    an empirical cross-trial standard deviation across tested strategies.
    """
    sr_f = _validate_finite_float(sr, "sr")
    n_f = _validate_finite_float(n, "n")
    skew_f = _validate_finite_float(skew, "skew")
    kurt_f = _validate_finite_float(kurtosis, "kurtosis")
    trials_i = _validate_int(n_trials, "n_trials")
    bench_f = _validate_finite_float(sr_benchmark, "sr_benchmark")
    ac_f = _validate_finite_float(autocorr_factor, "autocorr_factor")

    if n_f <= 1.0:
        raise ValueError(f"n must be > 1, got {n_f}")
    if trials_i < 1:
        raise ValueError(f"n_trials must be >= 1, got {trials_i}")
    if ac_f <= 0.0:
        raise ValueError(f"autocorr_factor must be > 0, got {ac_f}")

    if autocorr_factor_null is None:
        eff_null_factor = ac_f
    else:
        eff_null_factor = _validate_finite_float(
            autocorr_factor_null, "autocorr_factor_null"
        )
        if eff_null_factor <= 0.0:
            raise ValueError(
                f"autocorr_factor_null must be > 0, got {eff_null_factor}"
            )

    if sr_std is None:
        eff_sr_std = math.sqrt(eff_null_factor / (n_f - 1.0))
    else:
        eff_sr_std = _validate_finite_float(sr_std, "sr_std")
        if eff_sr_std < 0.0:
            raise ValueError(f"sr_std must be >= 0, got {eff_sr_std}")

    sr0 = float(bench_f + expected_maximum_sharpe(eff_sr_std, trials_i))
    dsr = probabilistic_sharpe_ratio(
        sr_f,
        n_f,
        skew_f,
        kurt_f,
        sr_benchmark=sr0,
        autocorr_factor=ac_f,
    )
    return dsr, sr0


def minimum_track_record_length(
    sr: float,
    skew: float,
    kurtosis: float,
    sr_benchmark: float = 0.0,
    alpha: float = 0.95,
    *,
    autocorr_factor: float = 1.0,
) -> float:
    """Compute Minimum Track Record Length (MinTRL) in periods for confidence ``alpha``."""
    sr_f = _validate_finite_float(sr, "sr")
    skew_f = _validate_finite_float(skew, "skew")
    kurt_f = _validate_finite_float(kurtosis, "kurtosis")
    bench_f = _validate_finite_float(sr_benchmark, "sr_benchmark")
    alpha_f = _validate_finite_float(alpha, "alpha")
    ac_f = _validate_finite_float(autocorr_factor, "autocorr_factor")

    if not (0.5 < alpha_f < 1.0):
        raise ValueError(f"alpha must satisfy 0.5 < alpha < 1.0, got {alpha_f}")
    if ac_f <= 0.0:
        raise ValueError(f"autocorr_factor must be > 0, got {ac_f}")

    factor = sharpe_variance_factor(sr_f, skew_f, kurt_f)
    if not math.isfinite(factor) or factor <= 0.0:
        raise ValueError(f"sharpe_variance_factor must be positive and finite, got {factor}")

    if sr_f <= bench_f:
        return math.inf

    z_alpha = float(stats.norm.ppf(alpha_f))
    return float(1.0 + ac_f * factor * (z_alpha * z_alpha) / ((sr_f - bench_f) ** 2))


def sharpe_inference(
    returns: Any,
    *,
    risk_free: float = 0.0,
    benchmark_returns: Any = None,
    sr_benchmark: float = 0.0,
    n_trials: int = 1,
    sr_std: float | None = None,
    alpha: float = 0.95,
    periods_per_year: float = 252.0,
    autocorr_lag: int = 0,
) -> SharpeInferenceResult:
    """Run full single-period arithmetic Sharpe inference (PSR, DSR, MinTRL, HAC)."""
    bench_f = _validate_finite_float(sr_benchmark, "sr_benchmark")
    trials_i = _validate_int(n_trials, "n_trials")
    alpha_f = _validate_finite_float(alpha, "alpha")
    ppy_f = _validate_finite_float(periods_per_year, "periods_per_year")
    lag_i = _validate_int(autocorr_lag, "autocorr_lag")

    if trials_i < 1:
        raise ValueError(f"n_trials must be >= 1, got {trials_i}")
    if not (0.5 < alpha_f < 1.0):
        raise ValueError(f"alpha must satisfy 0.5 < alpha < 1.0, got {alpha_f}")
    if ppy_f <= 0.0:
        raise ValueError(f"periods_per_year must be > 0, got {ppy_f}")
    if sr_std is not None:
        sr_std_f: float | None = _validate_finite_float(sr_std, "sr_std")
        if sr_std_f < 0.0:
            raise ValueError(f"sr_std must be >= 0, got {sr_std_f}")
    else:
        sr_std_f = None

    excess = _compute_excess_returns(
        returns,
        risk_free=risk_free,
        benchmark_returns=benchmark_returns,
        min_len=3,
    )
    n = int(excess.size)
    if lag_i < 0 or lag_i >= n:
        raise ValueError(f"autocorr_lag must satisfy 0 <= autocorr_lag < n ({n}), got {lag_i}")

    sr = sharpe_ratio(excess)
    mean, skew, kurtosis, n_mom = central_moments(excess)
    assert n_mom == n

    factor = sharpe_variance_factor(sr, skew, kurtosis)
    if not math.isfinite(factor) or factor <= 0.0:
        raise ValueError(f"sharpe_variance_factor must be positive and finite, got {factor}")

    if lag_i == 0:
        a_psi = 1.0
        a_null = 1.0
    else:
        centered = excess - mean
        sigma0 = math.sqrt(float(np.mean(centered**2)))
        u = centered / sigma0
        psi = u - 0.5 * sr * (u * u - 1.0)
        a_psi = bartlett_autocorr_factor(psi, lag_i)
        a_null = bartlett_autocorr_factor(u, lag_i)

    n_eff = float(1.0 + (n - 1.0) / a_psi)
    sr_annualized = float(sr * math.sqrt(ppy_f))
    psr = probabilistic_sharpe_ratio(
        sr,
        float(n),
        skew,
        kurtosis,
        sr_benchmark=bench_f,
        autocorr_factor=a_psi,
    )
    dsr, sr0 = deflated_sharpe_ratio(
        sr,
        float(n),
        skew,
        kurtosis,
        trials_i,
        sr_std=sr_std_f,
        sr_benchmark=bench_f,
        autocorr_factor=a_psi,
        autocorr_factor_null=a_null,
    )
    mintrl = minimum_track_record_length(
        sr,
        skew,
        kurtosis,
        sr_benchmark=bench_f,
        alpha=alpha_f,
        autocorr_factor=a_psi,
    )
    if sr_std_f is not None:
        mintrl_dsr = minimum_track_record_length(
            sr,
            skew,
            kurtosis,
            sr_benchmark=sr0,
            alpha=alpha_f,
            autocorr_factor=a_psi,
        )
    elif sr <= bench_f:
        mintrl_dsr = math.inf
    else:
        k_max = expected_maximum_sharpe(1.0, trials_i)
        z_alpha = float(stats.norm.ppf(alpha_f))
        mintrl_dsr = float(
            1.0
            + (
                (k_max * math.sqrt(a_null) + z_alpha * math.sqrt(factor * a_psi))
                / (sr - bench_f)
            )
            ** 2
        )

    return SharpeInferenceResult(
        n=n,
        n_eff=n_eff,
        autocorr_lag=lag_i,
        autocorr_factor_psi=a_psi,
        autocorr_factor_null=a_null,
        sr=sr,
        sr_annualized=sr_annualized,
        skew=skew,
        kurtosis=kurtosis,
        sr_benchmark=bench_f,
        sr0=sr0,
        psr=psr,
        dsr=dsr,
        mintrl=mintrl,
        mintrl_dsr=mintrl_dsr,
        n_trials=trials_i,
        alpha=alpha_f,
        periods_per_year=ppy_f,
    )

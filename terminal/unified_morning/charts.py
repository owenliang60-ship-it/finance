"""Pure SVG chart renderers and Black-Scholes payoff engine for unified morning Module 3 (D2 + D4).

Strictly self-contained:
- Zero external network links and zero SVG namespace attributes.
- Never imports ``renderer.py`` (provides shared ``_esc`` helper instead to prevent circular imports).
- All SVG numeric coordinates pass ``math.isfinite`` validation; missing points break paths cleanly.
"""

from __future__ import annotations

import html
import math
from typing import Any, Mapping, Sequence

from terminal.options.iv_solver import bs_price


def _esc(val: Any) -> str:
    """Escape text for HTML/SVG attribute and body interpolation."""
    if val is None:
        return ""
    return html.escape(str(val), quote=True)


def _finite_float(val: Any) -> float | None:
    """Convert numeric value to finite float, rejecting booleans and non-finite values."""
    if val is None or isinstance(val, bool):
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _fmt_price(v: float) -> str:
    """Compact price formatter adapted to BTC-scale and equity-scale numbers."""
    av = abs(v)
    if av >= 10000.0:
        return f"{v:,.0f}"
    if av >= 1000.0:
        return f"{v:,.1f}"
    if av >= 10.0:
        return f"{v:.1f}"
    return f"{v:.2f}"


def _fmt_dollar_compact(v: float) -> str:
    """Format signed dollar PnL compactly for Y-axis ticks."""
    if abs(v) < 0.005:
        return "$0"
    sign = "+" if v > 0 else "-"
    av = abs(v)
    if av >= 10000.0:
        return f"{sign}${av / 1000.0:.0f}k"
    if av >= 1000.0:
        return f"{sign}${av / 1000.0:.1f}k"
    return f"{sign}${av:.0f}"


def extract_symbol_tech_levels(
    symbol: str,
    benchmarks: Sequence[Mapping[str, Any]],
) -> list[tuple[str, float]]:
    """Extract positive finite technical key levels (ST, Cow Upper/Lower, 50W SMA) for one symbol."""
    sym_u = str(symbol or "").strip().upper()
    if not sym_u:
        return []
    match: Mapping[str, Any] | None = None
    for item in benchmarks or ():
        if not isinstance(item, Mapping):
            continue
        if str(item.get("symbol") or "").strip().upper() == sym_u and item.get("status") == "ok":
            match = item
            break
    if match is None:
        return []

    summary = match.get("summary") if isinstance(match.get("summary"), Mapping) else {}
    cs = match.get("chart_series") if isinstance(match.get("chart_series"), Mapping) else {}

    w50_raw = summary.get("w_sma50")
    if _finite_float(w50_raw) is None:
        w50_raw = cs.get("w_sma50")

    candidates = [
        ("ST", summary.get("st_val")),
        ("奶牛上", summary.get("cow_upper")),
        ("奶牛下", summary.get("cow_lower")),
        ("50W", w50_raw),
    ]
    out: list[tuple[str, float]] = []
    for label, raw in candidates:
        v = _finite_float(raw)
        if v is not None and v > 0.0:
            out.append((label, round(v, 2)))
    return out


def _place_labels_1d(
    items: list[dict[str, Any]],
    *,
    lo: float,
    hi: float,
    min_gap: float,
) -> list[dict[str, Any]]:
    """1D greedy collision avoidance for right-axis price pills, preserving top-to-bottom order."""
    if not items:
        return []
    ordered = sorted(items, key=lambda d: d["raw_y"])
    ys = [max(lo, min(hi, float(d["raw_y"]))) for d in ordered]
    # Forward push down
    for i in range(1, len(ys)):
        if ys[i] - ys[i - 1] < min_gap:
            ys[i] = ys[i - 1] + min_gap
    # Clamp bottom and backward push up
    if ys[-1] > hi:
        ys[-1] = hi
        for i in range(len(ys) - 2, -1, -1):
            if ys[i + 1] - ys[i] < min_gap:
                ys[i] = ys[i + 1] - min_gap
    # Final clamp top if overcrowded
    for i in range(len(ys)):
        ys[i] = max(lo, min(hi, ys[i]))
    for item, py in zip(ordered, ys):
        item["placed_y"] = py
    return ordered


def render_d2_trend_svg(
    benchmark: Mapping[str, Any],
    *,
    chart_id: str,
) -> tuple[str, dict | None]:
    """Render compact 8-layer vector D2 trend chart SVG + interactive JS data dict."""
    cs = benchmark.get("chart_series") if isinstance(benchmark, Mapping) else None
    if not isinstance(cs, Mapping):
        return ("", None)

    dates_in = cs.get("dates") or []
    o_in = cs.get("o") or []
    h_in = cs.get("h") or []
    l_in = cs.get("l") or []
    c_in = cs.get("c") or []
    n = min(len(dates_in), len(o_in), len(h_in), len(l_in), len(c_in))
    if n < 2:
        return ("", None)

    o = [_finite_float(o_in[i]) for i in range(n)]
    h = [_finite_float(h_in[i]) for i in range(n)]
    l = [_finite_float(l_in[i]) for i in range(n)]
    c = [_finite_float(c_in[i]) for i in range(n)]
    valid_ohlc = sum(
        1 for i in range(n) if o[i] is not None and h[i] is not None and l[i] is not None and c[i] is not None
    )
    if valid_ohlc < 2:
        return ("", None)

    def _opt_arr(key: str) -> list[float | None]:
        src = cs.get(key) or []
        return [_finite_float(src[i]) if i < len(src) else None for i in range(n)]

    st = _opt_arr("st")
    st_dir_src = cs.get("st_dir") or []
    st_dir: list[int | None] = []
    for i in range(n):
        v = _finite_float(st_dir_src[i]) if i < len(st_dir_src) else None
        st_dir.append(int(v) if v is not None else None)
    cow_u = _opt_arr("cow_u")
    cow_l = _opt_arr("cow_l")
    ema20 = _opt_arr("ema20")
    rvol = _opt_arr("rvol")
    dates = [str(dates_in[i]) for i in range(n)]

    summary = benchmark.get("summary") if isinstance(benchmark.get("summary"), Mapping) else {}
    w_sma50 = _finite_float(cs.get("w_sma50"))
    if w_sma50 is None:
        w_sma50 = _finite_float(summary.get("w_sma50"))

    # Y-axis range from visible OHLC + active overlays
    y_samples: list[float] = []
    for seq in (h, l, st, cow_u, cow_l, ema20):
        for v in seq:
            if v is not None:
                y_samples.append(v)
    if not y_samples:
        return ("", None)
    raw_lo = min(y_samples)
    raw_hi = max(y_samples)
    if raw_hi <= raw_lo:
        bump = max(abs(raw_lo) * 0.01, 1.0)
        raw_lo -= bump
        raw_hi += bump
    raw_span = raw_hi - raw_lo

    w_in_range = False
    if w_sma50 is not None and (raw_lo - 0.15 * raw_span) <= w_sma50 <= (raw_hi + 0.15 * raw_span):
        w_in_range = True
        raw_lo = min(raw_lo, w_sma50)
        raw_hi = max(raw_hi, w_sma50)

    pad = (raw_hi - raw_lo) * 0.06
    y_min = raw_lo - pad
    y_max = raw_hi + pad
    y_span = y_max - y_min

    # Geometry constants
    plot_x0, plot_x1 = 10.0, 392.0
    plot_y0, plot_y1 = 10.0, 194.0
    px0, px1 = plot_x0 + 4.0, plot_x1 - 4.0
    plot_h = plot_y1 - plot_y0

    def x_of(idx: int) -> float:
        return px0 + (idx / float(n - 1)) * (px1 - px0)

    def y_of(val: float) -> float:
        return plot_y1 - ((val - y_min) / y_span) * plot_h

    parts: list[str] = [
        '<svg class="d2-svg" viewBox="0 0 460 215" preserveAspectRatio="xMidYMid meet" role="img">',
        '<rect x="0" y="0" width="460" height="215" fill="#FFFFFF"/>',
    ]

    # Layer 1: 3 horizontal dashed grid lines (right-axis gray ticks omitted so colored pills never collide)
    for frac in (0.25, 0.50, 0.75):
        gy = plot_y0 + frac * plot_h
        parts.append(
            f'<line x1="{plot_x0:.1f}" y1="{gy:.1f}" x2="{plot_x1:.1f}" y2="{gy:.1f}" '
            f'stroke="#EAECEF" stroke-width="1" stroke-dasharray="3,3"/>'
        )
    parts.append(
        f'<line x1="{plot_x0:.1f}" y1="{plot_y1:.1f}" x2="{plot_x1:.1f}" y2="{plot_y1:.1f}" '
        f'stroke="#E2E8F0" stroke-width="1"/>'
    )

    # Layer 2: Cow channel translucent band (contiguous segments where both cow_u and cow_l are finite)
    seg_start: int | None = None
    cow_segments: list[tuple[int, int]] = []
    for i in range(n):
        if cow_u[i] is not None and cow_l[i] is not None:
            if seg_start is None:
                seg_start = i
        else:
            if seg_start is not None:
                cow_segments.append((seg_start, i - 1))
                seg_start = None
    if seg_start is not None:
        cow_segments.append((seg_start, n - 1))

    for a, b in cow_segments:
        if b - a < 1:
            continue
        top_pts = [f"{x_of(i):.1f},{y_of(cow_u[i]):.1f}" for i in range(a, b + 1)]  # type: ignore[arg-type]
        bot_pts = [f"{x_of(i):.1f},{y_of(cow_l[i]):.1f}" for i in range(a, b + 1)]  # type: ignore[arg-type]
        poly_d = "M" + "L".join(top_pts) + "L" + "L".join(reversed(bot_pts)) + "Z"
        parts.append(f'<path d="{poly_d}" fill="#3B82F6" fill-opacity="0.09" stroke="none"/>')
        edge_d = "M" + "L".join(top_pts) + "M" + "L".join(bot_pts)
        parts.append(
            f'<path d="{edge_d}" fill="none" stroke="#60A5FA" stroke-width="1" stroke-dasharray="3,2"/>'
        )

    # Layer 3: 50W SMA (in-range purple dashed line OR out-of-range compact edge badge)
    last_valid_c = next((c[i] for i in range(n - 1, -1, -1) if c[i] is not None), None)
    if w_sma50 is not None:
        if w_in_range:
            wy = y_of(w_sma50)
            parts.append(
                f'<line x1="{plot_x0:.1f}" y1="{wy:.1f}" x2="{plot_x1:.1f}" y2="{wy:.1f}" '
                f'stroke="#7C3AED" stroke-width="1.2" stroke-dasharray="5,3"/>'
            )
        else:
            above = w_sma50 > y_max
            arrow = "↑" if above else "↓"
            diff_str = ""
            if last_valid_c is not None and last_valid_c > 0:
                pct = (w_sma50 / last_valid_c - 1.0) * 100.0
                diff_str = f" ({pct:+.1f}%)"
            badge_txt = f"{arrow} 50W SMA {_fmt_price(w_sma50)}{diff_str}"
            by = plot_y0 + 3.0 if above else plot_y1 - 21.0
            bw = min(230.0, max(128.0, len(badge_txt) * 6.3 + 14.0))
            parts.append(
                f'<rect x="{plot_x0 + 4:.1f}" y="{by:.1f}" width="{bw:.1f}" height="16" rx="4" '
                f'fill="#F5F3FF" fill-opacity="0.92" stroke="#C4B5FD" stroke-width="0.9"/>'
            )
            parts.append(
                f'<text x="{plot_x0 + 10:.1f}" y="{by + 11.5:.1f}" font-size="10" font-weight="600" '
                f'fill="#6D28D9">{_esc(badge_txt)}</text>'
            )

    # Layer 4: EMA20 thin amber polyline (broken at None gaps)
    ema_cmds: list[str] = []
    in_seg = False
    for i in range(n):
        ev = ema20[i]
        if ev is not None:
            cmd = "L" if in_seg else "M"
            ema_cmds.append(f"{cmd}{x_of(i):.1f},{y_of(ev):.1f}")
            in_seg = True
        else:
            in_seg = False
    if ema_cmds:
        parts.append(f'<path d="{" ".join(ema_cmds)}" fill="none" stroke="#D97706" stroke-width="1.15"/>')

    # Layer 5: Supertrend segmented by st_dir (-1 bull green, 1 bear red)
    i = 0
    while i < n:
        if st[i] is None or st_dir[i] is None:
            i += 1
            continue
        cur_dir = st_dir[i]
        seg_pts: list[tuple[float, float]] = []
        while i < n and st[i] is not None and st_dir[i] == cur_dir:
            seg_pts.append((x_of(i), y_of(st[i])))  # type: ignore[arg-type]
            i += 1
        color = "#15803D" if cur_dir == -1 else "#DC2626"
        if len(seg_pts) >= 2:
            d_str = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in seg_pts)
            parts.append(f'<path d="{d_str}" fill="none" stroke="{color}" stroke-width="1.6"/>')
        elif len(seg_pts) == 1:
            sx, sy = seg_pts[0]
            parts.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="1.4" fill="{color}"/>')

    # Layer 6: Candlesticks merged into 4 batched <path> elements
    bar_step = (px1 - px0) / float(max(n - 1, 1))
    body_w = min(3.2, bar_step * 0.65)
    half_w = body_w * 0.5
    up_wicks: list[str] = []
    up_bodies: list[str] = []
    dn_wicks: list[str] = []
    dn_bodies: list[str] = []

    for i in range(n):
        oi, hi, li, ci = o[i], h[i], l[i], c[i]
        if oi is None or hi is None or li is None or ci is None:
            continue
        cx = x_of(i)
        yh = y_of(hi)
        yl = y_of(li)
        yo = y_of(oi)
        yc = y_of(ci)
        top_b = min(yo, yc)
        bot_b = max(yo, yc)
        if bot_b - top_b < 0.8:
            mid = 0.5 * (top_b + bot_b)
            top_b = mid - 0.4
            bot_b = mid + 0.4
        wick_cmd = f"M{cx:.1f},{yh:.1f} L{cx:.1f},{yl:.1f}"
        body_cmd = (
            f"M{cx - half_w:.1f},{top_b:.1f} H{cx + half_w:.1f} "
            f"V{bot_b:.1f} H{cx - half_w:.1f} Z"
        )
        if ci >= oi:
            up_wicks.append(wick_cmd)
            up_bodies.append(body_cmd)
        else:
            dn_wicks.append(wick_cmd)
            dn_bodies.append(body_cmd)

    if up_wicks:
        parts.append(f'<path d="{" ".join(up_wicks)}" fill="none" stroke="#15803D" stroke-width="1"/>')
        parts.append(f'<path d="{" ".join(up_bodies)}" fill="#15803D" stroke="none"/>')
    if dn_wicks:
        parts.append(f'<path d="{" ".join(dn_wicks)}" fill="none" stroke="#DC2626" stroke-width="1"/>')
        parts.append(f'<path d="{" ".join(dn_bodies)}" fill="#DC2626" stroke="none"/>')

    # Layer 7: Sparse event markers
    compact_events: list[dict[str, Any]] = []
    raw_events = cs.get("events") or []
    for ev in raw_events:
        if not isinstance(ev, Mapping):
            continue
        idx_raw = ev.get("idx")
        if isinstance(idx_raw, bool) or not isinstance(idx_raw, int):
            continue
        if idx_raw < 0 or idx_raw >= n:
            continue
        kind = str(ev.get("kind") or "")
        ex_x = x_of(idx_raw)
        low_v = l[idx_raw]
        high_v = h[idx_raw]
        is_first = bool(ev.get("is_first_30d"))

        if kind == "st_flip_long" and low_v is not None:
            ey = min(plot_y1 - 8.0, y_of(low_v) + 6.0)
            parts.append(
                f'<polygon points="{ex_x:.1f},{ey - 3.5:.1f} {ex_x - 3.2:.1f},{ey + 2.5:.1f} '
                f'{ex_x + 3.2:.1f},{ey + 2.5:.1f}" fill="#15803D"/>'
            )
            compact_events.append({"i": idx_raw, "k": kind})
        elif kind == "st_flip_short" and high_v is not None:
            ey = max(plot_y0 + 8.0, y_of(high_v) - 6.0)
            parts.append(
                f'<polygon points="{ex_x:.1f},{ey + 3.5:.1f} {ex_x - 3.2:.1f},{ey - 2.5:.1f} '
                f'{ex_x + 3.2:.1f},{ey - 2.5:.1f}" fill="#DC2626"/>'
            )
            compact_events.append({"i": idx_raw, "k": kind})
        elif kind == "cow_flip_long" and low_v is not None:
            ey = min(plot_y1 - 8.0, y_of(low_v) + 7.0)
            parts.append(
                f'<circle cx="{ex_x:.1f}" cy="{ey:.1f}" r="3.0" fill="#FFFFFF" stroke="#2563EB" stroke-width="1.4"/>'
            )
            compact_events.append({"i": idx_raw, "k": kind})
        elif kind == "cow_flip_short" and high_v is not None:
            ey = max(plot_y0 + 8.0, y_of(high_v) - 7.0)
            parts.append(
                f'<circle cx="{ex_x:.1f}" cy="{ey:.1f}" r="3.0" fill="#FFFFFF" stroke="#2563EB" stroke-width="1.4"/>'
            )
            compact_events.append({"i": idx_raw, "k": kind})
        elif kind == "red_diamond" and low_v is not None:
            ey = min(plot_y1 - 7.0, y_of(low_v) + 9.0)
            r = 4.4 if is_first else 3.0
            stroke_attr = ' stroke="#FFFFFF" stroke-width="1.1"' if is_first else ""
            parts.append(
                f'<polygon points="{ex_x:.1f},{ey - r:.1f} {ex_x + r:.1f},{ey:.1f} '
                f'{ex_x:.1f},{ey + r:.1f} {ex_x - r:.1f},{ey:.1f}" fill="#BE123C"{stroke_attr}/>'
            )
            compact_events.append({"i": idx_raw, "k": kind, "f": is_first})
        elif kind in ("spike_up", "spike_down"):
            col = "#0D9488" if kind == "spike_up" else "#EA580C"
            parts.append(
                f'<line x1="{ex_x:.1f}" y1="186.0" x2="{ex_x:.1f}" y2="193.0" stroke="{col}" stroke-width="2.2"/>'
            )
            compact_events.append({"i": idx_raw, "k": kind})

    # Layer 8: Right-axis collision-free key price labels (up to 4)
    axis_items: list[dict[str, Any]] = []
    if last_valid_c is not None:
        axis_items.append({
            "raw_y": y_of(last_valid_c),
            "text": _fmt_price(last_valid_c),
            "bg": "#0F172A",
            "fg": "#FFFFFF",
        })
    last_st_idx = next((i for i in range(n - 1, -1, -1) if st[i] is not None), None)
    if last_st_idx is not None and st[last_st_idx] is not None:
        st_col = "#15803D" if st_dir[last_st_idx] == -1 else "#DC2626"
        axis_items.append({
            "raw_y": y_of(st[last_st_idx]),  # type: ignore[arg-type]
            "text": _fmt_price(st[last_st_idx]),  # type: ignore[arg-type]
            "bg": st_col,
            "fg": "#FFFFFF",
        })
    last_cow_idx = next((i for i in range(n - 1, -1, -1) if cow_u[i] is not None and cow_l[i] is not None), None)
    if last_cow_idx is not None and last_valid_c is not None:
        cu_v = cow_u[last_cow_idx]
        cl_v = cow_l[last_cow_idx]
        assert cu_v is not None and cl_v is not None
        near_cow = cu_v if abs(cu_v - last_valid_c) <= abs(cl_v - last_valid_c) else cl_v
        axis_items.append({
            "raw_y": y_of(near_cow),
            "text": _fmt_price(near_cow),
            "bg": "#2563EB",
            "fg": "#FFFFFF",
        })
    if w_sma50 is not None and w_in_range:
        axis_items.append({
            "raw_y": y_of(w_sma50),
            "text": _fmt_price(w_sma50),
            "bg": "#7C3AED",
            "fg": "#FFFFFF",
        })

    placed = _place_labels_1d(axis_items, lo=plot_y0 + 6.0, hi=plot_y1 - 6.0, min_gap=13.0)
    for item in placed:
        ry = item["raw_y"]
        py = item["placed_y"]
        parts.append(
            f'<line x1="{plot_x1:.1f}" y1="{ry:.1f}" x2="396.0" y2="{py:.1f}" '
            f'stroke="{item["bg"]}" stroke-width="0.9" stroke-opacity="0.7"/>'
        )
        parts.append(
            f'<rect x="396" y="{py - 6.5:.1f}" width="61" height="13" rx="3" fill="{item["bg"]}"/>'
        )
        parts.append(
            f'<text x="426.5" y="{py + 3.5:.1f}" text-anchor="middle" font-size="10" font-weight="600" '
            f'fill="{item["fg"]}">{_esc(item["text"])}</text>'
        )

    # Bottom date ticks (4-5 MM-DD ticks)
    tick_count = min(5, n)
    tick_indices = sorted({int(round(k * (n - 1) / float(max(tick_count - 1, 1)))) for k in range(tick_count)})
    for ti in tick_indices:
        tx = x_of(ti)
        d_lbl = dates[ti][5:10] if len(dates[ti]) >= 10 else dates[ti]
        anchor = "start" if ti == tick_indices[0] else ("end" if ti == tick_indices[-1] else "middle")
        parts.append(
            f'<text x="{tx:.1f}" y="208" text-anchor="{anchor}" font-size="10" fill="#64748B">{_esc(d_lbl)}</text>'
        )

    # Interactive crosshair + hit layer
    parts.append(
        f'<line class="ch-v" x1="0" y1="{plot_y0:.1f}" x2="0" y2="{plot_y1:.1f}" '
        f'stroke="#64748B" stroke-width="1" stroke-dasharray="2,2" style="display:none"/>'
    )
    parts.append(
        '<circle class="ch-dot" cx="0" cy="0" r="3.2" fill="#0F172A" '
        'stroke="#FFFFFF" stroke-width="1.2" style="display:none"/>'
    )
    parts.append(
        f'<rect class="chart-hit" data-kind="d2" data-cid="{_esc(chart_id)}" '
        f'x="{plot_x0:.1f}" y="{plot_y0:.1f}" width="{plot_x1 - plot_x0:.1f}" height="{plot_h:.1f}" '
        f'fill="transparent"/>'
    )
    parts.append("</svg>")

    js_series = {
        "x0": round(px0, 2),
        "x1": round(px1, 2),
        "y0": plot_y0,
        "y1": plot_y1,
        "y_min": round(y_min, 4),
        "y_max": round(y_max, 4),
        "d": dates,
        "o": o,
        "h": h,
        "l": l,
        "c": c,
        "st": st,
        "cu": cow_u,
        "cl": cow_l,
        "e20": ema20,
        "rv": rvol,
        "ev": compact_events,
    }
    return ("".join(parts), js_series)


def compute_strategy_payoff(
    legs: Sequence[Mapping[str, Any]] | None,
    *,
    spot: Any,
    iv_30d_pct: Any,
    r: float = 0.045,
    iv_status: str | None = None,
) -> dict[str, Any] | None:
    """Compute theoretical BS payoff curve, dual-basis net debit, global extrema & breakevens.

    Strictly fail-closed: returns ``None`` whenever ``iv_status != "FRESH"`` or any input/leg is invalid.
    """
    if iv_status != "FRESH":
        return None
    spot_f = _finite_float(spot)
    iv_pct = _finite_float(iv_30d_pct)
    r_f = _finite_float(r)
    if spot_f is None or spot_f <= 0.0:
        return None
    if iv_pct is None or iv_pct <= 0.0 or iv_pct > 500.0:
        return None
    if r_f is None:
        return None
    if not isinstance(legs, (list, tuple)) or len(legs) == 0:
        return None

    norm_legs: list[dict[str, Any]] = []
    opt_legs: list[dict[str, Any]] = []
    stock_legs: list[dict[str, Any]] = []

    for raw in legs:
        if not isinstance(raw, Mapping):
            return None
        kind = str(raw.get("kind") or "").strip().lower()
        side = str(raw.get("side") or "").strip().lower()
        if kind not in ("call", "put", "stock"):
            return None
        if side not in ("long", "short"):
            return None
        sign = 1.0 if side == "long" else -1.0

        qty_raw = raw.get("qty")
        if qty_raw is None:
            qty = 100.0 if kind == "stock" else 1.0
        else:
            qty = _finite_float(qty_raw)
            if qty is None or qty <= 0.0:
                return None

        if kind in ("call", "put"):
            strike = _finite_float(raw.get("strike"))
            dte = _finite_float(raw.get("dte"))
            if strike is None or strike <= 0.0:
                return None
            if dte is None or dte <= 0.0 or dte > 1825.0:
                return None
            leg_obj = {
                "kind": kind,
                "side": side,
                "sign": sign,
                "strike": strike,
                "dte": dte,
                "qty": qty,
            }
            opt_legs.append(leg_obj)
            norm_legs.append(leg_obj)
        else:
            strike_raw = raw.get("strike")
            if strike_raw is None:
                strike = spot_f
            else:
                strike = _finite_float(strike_raw)
                if strike is None or strike <= 0.0:
                    return None
            leg_obj = {
                "kind": "stock",
                "side": side,
                "sign": sign,
                "strike": strike,
                "dte": None,
                "qty": qty,
            }
            stock_legs.append(leg_obj)
            norm_legs.append(leg_obj)

    if not opt_legs:
        return None

    sigma = iv_pct / 100.0
    eval_dte = min(leg["dte"] for leg in opt_legs)
    distinct_dtes = {round(leg["dte"], 6) for leg in opt_legs}
    is_multi_expiry = len(distinct_dtes) > 1
    has_stock_leg = bool(stock_legs)

    option_net_debit = 0.0
    for leg in opt_legs:
        entry_p = bs_price(spot_f, leg["strike"], leg["dte"] / 365.0, r_f, sigma, leg["kind"])
        if not math.isfinite(entry_p):
            return None
        leg["entry_p"] = entry_p
        option_net_debit += leg["sign"] * entry_p * 100.0 * leg["qty"]

    stock_net_debit = 0.0
    for leg in stock_legs:
        leg["entry_p"] = leg["strike"]
        stock_net_debit += leg["sign"] * leg["entry_p"] * leg["qty"]

    net_debit = option_net_debit + stock_net_debit

    def _eval_pnl(s_val: float) -> float:
        total = 0.0
        for leg in stock_legs:
            total += leg["sign"] * (s_val - leg["entry_p"]) * leg["qty"]
        for leg in opt_legs:
            rem_t = max(0.0, (leg["dte"] - eval_dte) / 365.0)
            if s_val <= 0.0:
                # Analytical S -> 0+ limit (never call bs_price(0, ...) which calls math.log(0))
                val = 0.0 if leg["kind"] == "call" else leg["strike"] * math.exp(-r_f * rem_t)
            else:
                val = bs_price(s_val, leg["strike"], rem_t, r_f, sigma, leg["kind"])
            total += leg["sign"] * (val - leg["entry_p"]) * 100.0 * leg["qty"]
        return total

    # Chart grid [S_lo, S_hi]
    sigma_move = spot_f * sigma * math.sqrt(max(eval_dte, 7.0) / 365.0)
    option_strikes = sorted({leg["strike"] for leg in opt_legs})
    anchors = [spot_f] + option_strikes
    s_lo = max(0.01, min(min(anchors) * 0.88, spot_f - 1.5 * sigma_move))
    s_hi = max(max(anchors) * 1.12, spot_f + 1.5 * sigma_move)
    if s_hi <= s_lo:
        s_hi = s_lo + max(spot_f * 0.1, 1.0)

    n_grid = 81
    raw_prices = [s_lo + (s_hi - s_lo) * (i / float(n_grid - 1)) for i in range(n_grid)]
    raw_prices.append(spot_f)
    raw_prices.extend(option_strikes)
    raw_prices.sort()
    prices: list[float] = []
    for p in raw_prices:
        if not prices or abs(p - prices[-1]) > 1e-6:
            prices.append(p)
    pnls = [_eval_pnl(p) for p in prices]

    def _bisect_zero(a: float, b: float, fa: float, fb: float) -> float:
        lo_x, hi_x = a, b
        f_lo = fa
        for _ in range(25):
            mid = 0.5 * (lo_x + hi_x)
            fm = _eval_pnl(mid)
            if abs(fm) <= 1e-9:
                return mid
            if (f_lo < 0.0 and fm < 0.0) or (f_lo > 0.0 and fm > 0.0):
                lo_x = mid
                f_lo = fm
            else:
                hi_x = mid
        return 0.5 * (lo_x + hi_x)

    def _find_roots_on_grid(grid_pts: list[float]) -> list[float]:
        roots: list[float] = []
        vals = [_eval_pnl(x) for x in grid_pts]
        for idx in range(len(grid_pts)):
            if abs(vals[idx]) <= 1e-6:
                roots.append(grid_pts[idx])
        for idx in range(len(grid_pts) - 1):
            a, b = grid_pts[idx], grid_pts[idx + 1]
            fa, fb = vals[idx], vals[idx + 1]
            if (fa < -1e-6 and fb > 1e-6) or (fa > 1e-6 and fb < -1e-6):
                roots.append(_bisect_zero(a, b, fa, fb))
        roots.sort()
        dedup: list[float] = []
        for rt in roots:
            r2 = round(rt, 2)
            if not dedup or abs(r2 - dedup[-1]) > 0.02:
                dedup.append(r2)
        return dedup

    net_upside_slope = (
        sum(leg["sign"] * 100.0 * leg["qty"] for leg in opt_legs if leg["kind"] == "call")
        + sum(leg["sign"] * leg["qty"] for leg in stock_legs)
    )
    max_k = max(option_strikes)

    max_profit_unbounded = False
    max_loss_unbounded = False
    extrema_scope = "theoretical"
    breakevens: list[float] = []

    if not is_multi_expiry:
        # Piecewise linear global analysis on [0, +inf)
        max_profit_unbounded = net_upside_slope > 1e-6
        max_loss_unbounded = net_upside_slope < -1e-6
        cand_pts = [0.0] + option_strikes
        if abs(net_upside_slope) <= 1e-6:
            cand_pts.append(max(max_k * 2.0 + spot_f, s_hi * 1.5))
        cand_pnls = [_eval_pnl(p) for p in cand_pts]
        max_profit = None if max_profit_unbounded else round(max(cand_pnls), 2)
        max_loss = None if max_loss_unbounded else round(min(cand_pnls), 2)

        far_right = max(s_hi, max_k * 3.0 + spot_f)
        knots = [0.0] + option_strikes + [far_right]
        breakevens = _find_roots_on_grid(knots)
        # Check open right ray beyond far_right if linear slope crosses zero further out
        if abs(net_upside_slope) > 1e-6:
            f_end = _eval_pnl(far_right)
            if f_end * net_upside_slope < -1e-6:
                ray_root = round(far_right - f_end / net_upside_slope, 2)
                if ray_root > far_right and (not breakevens or abs(ray_root - breakevens[-1]) > 0.02):
                    breakevens.append(ray_root)
    else:
        # Check standard 2-leg same-kind equal-qty Calendar or Diagonal (no stock leg)
        is_std_cal_diag = (
            not has_stock_leg
            and len(opt_legs) == 2
            and opt_legs[0]["kind"] == opt_legs[1]["kind"]
            and opt_legs[0]["side"] != opt_legs[1]["side"]
            and abs(opt_legs[0]["qty"] - opt_legs[1]["qty"]) <= 1e-9
        )
        if is_std_cal_diag:
            near_leg = opt_legs[0] if opt_legs[0]["dte"] <= opt_legs[1]["dte"] else opt_legs[1]
            far_leg = opt_legs[1] if near_leg is opt_legs[0] else opt_legs[0]
            rem_t = max(0.0, (far_leg["dte"] - eval_dte) / 365.0)
            q = far_leg["qty"]
            if far_leg["kind"] == "call":
                asymp_diff = near_leg["strike"] - far_leg["strike"] * math.exp(-r_f * rem_t)
                pnl_inf = far_leg["sign"] * asymp_diff * 100.0 * q - option_net_debit
            else:
                pnl_inf = -option_net_debit

            search_hi = max(s_hi * 1.5, max_k * 2.5 + spot_f)
            search_pts = [0.0, spot_f, near_leg["strike"], far_leg["strike"]]
            # Broad grid + dense refinement around near strike kink
            for idx in range(1, 161):
                search_pts.append(search_hi * (idx / 160.0))
            k_near = near_leg["strike"]
            lo_ref = max(0.01, k_near * 0.80)
            hi_ref = k_near * 1.20
            for idx in range(61):
                search_pts.append(lo_ref + (hi_ref - lo_ref) * (idx / 60.0))
            search_pts = sorted(set(search_pts))
            search_pnls = [_eval_pnl(p) for p in search_pts]
            search_pnls.append(pnl_inf)

            extrema_scope = "theoretical"
            max_profit = round(max(search_pnls), 2)
            max_loss = round(min(search_pnls), 2)
            breakevens = _find_roots_on_grid(search_pts)
        else:
            extrema_scope = "chart_range"
            max_profit_unbounded = False
            max_loss_unbounded = False
            max_profit = round(max(pnls), 2)
            max_loss = round(min(pnls), 2)
            breakevens = _find_roots_on_grid(prices)

    breakevens_in_chart = breakevens if extrema_scope == "chart_range" else [b for b in breakevens if s_lo <= b <= s_hi]
    eval_dte_out: int | float = int(round(eval_dte)) if abs(eval_dte - round(eval_dte)) < 1e-6 else round(eval_dte, 1)

    return {
        "spot": round(spot_f, 2),
        "iv_30d_pct": round(iv_pct, 1),
        "r": r_f,
        "eval_dte": eval_dte_out,
        "is_multi_expiry": is_multi_expiry,
        "has_stock_leg": has_stock_leg,
        "option_net_debit": round(option_net_debit, 2),
        "net_debit": round(net_debit, 2),
        "extrema_scope": extrema_scope,
        "max_profit": max_profit,
        "max_loss": max_loss,
        "max_profit_unbounded": max_profit_unbounded,
        "max_loss_unbounded": max_loss_unbounded,
        "breakevens": breakevens,
        "breakevens_in_chart": breakevens_in_chart,
        "s_lo": round(s_lo, 2),
        "s_hi": round(s_hi, 2),
        "prices": [round(p, 2) for p in prices],
        "pnls": [round(v, 2) for v in pnls],
        "legs": [
            {
                "kind": leg["kind"],
                "side": leg["side"],
                "strike": round(leg["strike"], 2),
                "dte": leg["dte"],
                "qty": leg["qty"],
            }
            for leg in norm_legs
        ],
    }


def render_d4_payoff_svg(
    payoff: Mapping[str, Any],
    *,
    chart_id: str,
    tech_levels: Sequence[tuple[str, float]] = (),
) -> tuple[str, dict[str, Any]]:
    """Render D4 Black-Scholes theoretical payoff SVG + interactive JS data dict."""
    prices = [float(p) for p in payoff["prices"]]
    pnls = [float(v) for v in payoff["pnls"]]
    s_lo = float(payoff["s_lo"])
    s_hi = float(payoff["s_hi"])
    spot = float(payoff["spot"])
    eval_dte = payoff["eval_dte"]
    is_multi = bool(payoff.get("is_multi_expiry"))
    breakevens_in_chart = [float(b) for b in (payoff.get("breakevens_in_chart") or [])]

    # Single-expiry payoffs are piecewise linear: reduce to exact key nodes (zero precision loss)
    if not is_multi and len(prices) >= 2:
        raw_knots = [s_lo, s_hi, spot, *breakevens_in_chart]
        for lg in payoff.get("legs") or ():
            if isinstance(lg, Mapping) and lg.get("strike") is not None:
                raw_knots.append(float(lg["strike"]))
        knots = sorted(p for p in raw_knots if s_lo - 1e-6 <= p <= s_hi + 1e-6)
        dedup_s: list[float] = []
        for kp in knots:
            kc = max(s_lo, min(s_hi, kp))
            if not dedup_s or abs(kc - dedup_s[-1]) > 1e-4:
                dedup_s.append(kc)

        def _interp(x: float) -> float:
            if x <= prices[0]:
                return pnls[0]
            if x >= prices[-1]:
                return pnls[-1]
            lo, hi = 0, len(prices) - 1
            while hi - lo > 1:
                mid = (lo + hi) >> 1
                if prices[mid] <= x:
                    lo = mid
                else:
                    hi = mid
            span = prices[hi] - prices[lo]
            return pnls[lo] + ((x - prices[lo]) / span if span > 0 else 0.0) * (pnls[hi] - pnls[lo])

        prices = dedup_s
        pnls = [_interp(x) for x in dedup_s]

    plot_x0, plot_x1 = 48.0, 424.0
    plot_y0, plot_y1 = 26.0, 166.0
    plot_w = plot_x1 - plot_x0
    plot_h = plot_y1 - plot_y0

    raw_lo = min(min(pnls), 0.0)
    raw_hi = max(max(pnls), 0.0)
    if raw_hi <= raw_lo:
        raw_lo -= 100.0
        raw_hi += 100.0
    pad = (raw_hi - raw_lo) * 0.12
    y_min = raw_lo - pad
    y_max = raw_hi + pad
    y_span = y_max - y_min
    s_span = max(s_hi - s_lo, 1e-6)

    def x_of(s_val: float) -> float:
        return plot_x0 + ((s_val - s_lo) / s_span) * plot_w

    def y_of(v: float) -> float:
        return plot_y1 - ((v - y_min) / y_span) * plot_h

    y_zero = y_of(0.0)

    # Insert exact interpolated zero crossings so profit/loss fills never bleed across y_zero
    aug_s: list[float] = []
    aug_p: list[float] = []
    for i in range(len(prices)):
        aug_s.append(prices[i])
        aug_p.append(pnls[i])
        if i + 1 < len(prices):
            p0, p1 = pnls[i], pnls[i + 1]
            if (p0 < 0.0 and p1 > 0.0) or (p0 > 0.0 and p1 < 0.0):
                t = (0.0 - p0) / (p1 - p0)
                aug_s.append(prices[i] + t * (prices[i + 1] - prices[i]))
                aug_p.append(0.0)

    parts: list[str] = [
        '<svg class="d4-svg" viewBox="0 0 440 195" preserveAspectRatio="xMidYMid meet" role="img">',
        '<rect x="0" y="0" width="440" height="195" fill="#FFFFFF"/>',
    ]

    # Profit fill (above zero) & Loss fill (below zero)
    prof_pts = [f"{x_of(aug_s[0]):.1f},{y_zero:.1f}"]
    prof_pts.extend(f"{x_of(s):.1f},{y_of(max(p, 0.0)):.1f}" for s, p in zip(aug_s, aug_p))
    prof_pts.append(f"{x_of(aug_s[-1]):.1f},{y_zero:.1f}")
    parts.append(
        f'<polygon points="{" ".join(prof_pts)}" fill="#16A34A" fill-opacity="0.14" stroke="none"/>'
    )

    loss_pts = [f"{x_of(aug_s[0]):.1f},{y_zero:.1f}"]
    loss_pts.extend(f"{x_of(s):.1f},{y_of(min(p, 0.0)):.1f}" for s, p in zip(aug_s, aug_p))
    loss_pts.append(f"{x_of(aug_s[-1]):.1f},{y_zero:.1f}")
    parts.append(
        f'<polygon points="{" ".join(loss_pts)}" fill="#DC2626" fill-opacity="0.14" stroke="none"/>'
    )

    # Zero horizontal dashed line + plot border
    parts.append(
        f'<line x1="{plot_x0:.1f}" y1="{y_zero:.1f}" x2="{plot_x1:.1f}" y2="{y_zero:.1f}" '
        f'stroke="#94A3B8" stroke-width="1" stroke-dasharray="4,3"/>'
    )
    parts.append(
        f'<line x1="{plot_x0:.1f}" y1="{plot_y1:.1f}" x2="{plot_x1:.1f}" y2="{plot_y1:.1f}" '
        f'stroke="#E2E8F0" stroke-width="1"/>'
    )
    parts.append(
        f'<line x1="{plot_x0:.1f}" y1="{plot_y0:.1f}" x2="{plot_x0:.1f}" y2="{plot_y1:.1f}" '
        f'stroke="#E2E8F0" stroke-width="1"/>'
    )

    # Vertical markers with unified top-track greedy collision avoidance (min_gap=52px)
    markers: list[dict[str, Any]] = []
    if s_lo <= spot <= s_hi:
        markers.append({
            "priority": 1,
            "kind": "spot",
            "x": x_of(spot),
            "val": spot,
            "label": f"现价 {_fmt_price(spot)}",
            "color": "#1D4ED8",
            "dashed": False,
        })
    for be in breakevens_in_chart:
        markers.append({
            "priority": 2,
            "kind": "be",
            "x": x_of(be),
            "val": be,
            "label": f"BE {_fmt_price(be)}",
            "color": "#475569",
            "dashed": True,
        })
    for lbl, lvl in tech_levels or ():
        v = _finite_float(lvl)
        if v is not None and s_lo <= v <= s_hi:
            markers.append({
                "priority": 3,
                "kind": "tech",
                "raw_label": str(lbl),
                "x": x_of(v),
                "val": v,
                "label": f"{lbl} {_fmt_price(v)}",
                "color": "#94A3B8",
                "dashed": True,
            })

    x_spot = x_of(spot)
    markers.sort(key=lambda m: (m["priority"], abs(m["x"] - x_spot)))

    placed_top_xs: list[float] = []
    overflow_tech: list[dict[str, Any]] = []

    for m in markers:
        mx = m["x"]
        # Always draw the vertical reference line
        dash = ' stroke-dasharray="3,3"' if m["dashed"] else ""
        sw = "1.3" if m["kind"] == "spot" else "1.0"
        parts.append(
            f'<line x1="{mx:.1f}" y1="{plot_y0:.1f}" x2="{mx:.1f}" y2="{plot_y1:.1f}" '
            f'stroke="{m["color"]}" stroke-width="{sw}"{dash}/>'
        )
        if m["kind"] == "be":
            parts.append(
                f'<circle cx="{mx:.1f}" cy="{y_zero:.1f}" r="3.2" fill="#FFFFFF" '
                f'stroke="#334155" stroke-width="1.4"/>'
            )

        # Greedy top-track text placement (min_gap = 52px)
        lx = max(plot_x0 + 26.0, min(plot_x1 - 26.0, mx))
        fits = all(abs(lx - px) >= 52.0 for px in placed_top_xs)
        if fits:
            placed_top_xs.append(lx)
            fw = "700" if m["kind"] == "spot" else "600"
            parts.append(
                f'<text x="{lx:.1f}" y="15.5" text-anchor="middle" font-size="9.5" '
                f'font-weight="{fw}" fill="{m["color"]}">{_esc(m["label"])}</text>'
            )
        elif m["kind"] == "tech":
            overflow_tech.append({"label": m["raw_label"], "price": round(m["val"], 2)})

    # Main payoff polyline
    line_d = "M" + " L".join(f"{x_of(s):.1f},{y_of(p):.1f}" for s, p in zip(prices, pnls))
    parts.append(f'<path d="{line_d}" fill="none" stroke="#0F172A" stroke-width="1.9"/>')

    # Evaluation-scope micro badge clamped strictly inside plot right edge (x <= plot_x1=424)
    scope_txt = f"{eval_dte}D 近月BS残值" if is_multi else f"{eval_dte}D 到期理论"
    bw = min(130.0, max(78.0, len(scope_txt) * 8.6 + 12.0))
    bx = plot_x1 - bw - 4.0
    by = plot_y0 + 4.0
    parts.append(
        f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="15" rx="3" '
        f'fill="#FFFFFF" fill-opacity="0.90" stroke="#E2E8F0" stroke-width="0.8"/>'
    )
    parts.append(
        f'<text x="{plot_x1 - 9.0:.1f}" y="{by + 10.5:.1f}" text-anchor="end" '
        f'font-size="9.5" fill="#475569">{_esc(scope_txt)}</text>'
    )

    # Left Y-axis ticks (max, 0, min)
    y_ticks: list[tuple[float, str]] = [
        (y_of(raw_hi), _fmt_dollar_compact(raw_hi)),
        (y_zero, "$0"),
        (y_of(raw_lo), _fmt_dollar_compact(raw_lo)),
    ]
    used_ty: list[float] = []
    for ty, t_lbl in y_ticks:
        if any(abs(ty - u) < 12.0 for u in used_ty):
            continue
        used_ty.append(ty)
        parts.append(
            f'<text x="{plot_x0 - 5:.1f}" y="{ty + 3.2:.1f}" text-anchor="end" '
            f'font-size="9.5" fill="#64748B">{_esc(t_lbl)}</text>'
        )

    # Bottom X-axis ticks (5 evenly spaced prices)
    for k in range(5):
        sv = s_lo + (s_hi - s_lo) * (k / 4.0)
        tx = x_of(sv)
        anchor = "start" if k == 0 else ("end" if k == 4 else "middle")
        parts.append(
            f'<text x="{tx:.1f}" y="183" text-anchor="{anchor}" '
            f'font-size="9.5" fill="#64748B">{_esc(_fmt_price(sv))}</text>'
        )

    # Interactive crosshair + hit layer
    parts.append(
        f'<line class="ch-v" x1="0" y1="{plot_y0:.1f}" x2="0" y2="{plot_y1:.1f}" '
        f'stroke="#1D4ED8" stroke-width="1" stroke-dasharray="2,2" style="display:none"/>'
    )
    parts.append(
        '<circle class="ch-dot" cx="0" cy="0" r="3.4" fill="#0F172A" '
        'stroke="#FFFFFF" stroke-width="1.3" style="display:none"/>'
    )
    parts.append(
        f'<rect class="chart-hit" data-kind="d4" data-cid="{_esc(chart_id)}" '
        f'x="{plot_x0:.1f}" y="{plot_y0:.1f}" width="{plot_w:.1f}" height="{plot_h:.1f}" '
        f'fill="transparent"/>'
    )
    parts.append("</svg>")

    js_payoff: dict[str, Any] = {
        "x0": plot_x0,
        "x1": plot_x1,
        "y0": plot_y0,
        "y1": plot_y1,
        "s_lo": round(s_lo, 2),
        "s_hi": round(s_hi, 2),
        "y_min": round(y_min, 2),
        "y_max": round(y_max, 2),
        "spot": round(spot, 2),
        "prices": [round(p, 2) for p in prices],
        "pnls": [round(v, 2) for v in pnls],
        "tech_legend": overflow_tech,
    }
    return ("".join(parts), js_payoff)

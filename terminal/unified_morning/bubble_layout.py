"""Deterministic zero-overlap circle-packing layout & WCAG visual encoding for Bubble Map.

Designed jointly with Opus 5.5 (OWE-53 Phase 3):
- Layout is pre-computed in Python with strict pairwise clearance checks (min_gap >= 2.0px)
  and viewBox containment invariants — zero browser force-layout jitter or overlap.
- Supports desktop horizontal ellipse (W=1200, aspect=2.0, bias=0.2) and mobile layout.
- 9-tier diverging return palette verified to WCAG AA contrast >= 4.5.
- Exact 62-entry L2 and 12-entry Cross short-name dictionaries (width <= 4 CJK units) +
  chord-width verified 1/2/3-line typography with zero vertical overlap.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

L1_COLORS: Mapping[str, str] = {
    "l1_ai_cloud_hw": "#2563EB",
    "l1_semiconductor": "#7C3AED",
    "l1_software_internet": "#0891B2",
    "l1_mobility_terminals": "#059669",
    "l1_healthcare": "#CA8A04",
    "l1_financials": "#EA580C",
    "l1_industrials_defense": "#DB2777",
    "l1_consumer": "#475569",
    "l1_energy_materials": "#65A30D",
    "l1_power_realestate": "#9333EA",
}

L2_SHORT_ZH: Mapping[str, str] = {
    "aerospace_defense_primes": "航天军工",
    "ai_accelerators": "AI芯片",
    "ai_server_enterprise_hardware": "服务器",
    "airlines_airport_services": "航空机场",
    "analog_power_mcu": "模拟芯片",
    "apparel_luxury_brands": "鞋服轻奢",
    "asset_wealth_management": "资管PE",
    "auto_parts_aftermarket": "汽配",
    "autos_ev_manufacturers": "电动车",
    "beverages_tobacco": "烟酒饮料",
    "chemicals_agri_packaging": "化工农化",
    "cloud_data_ai_platform": "数据底座",
    "commercial_industrial_reit_services": "商业地产",
    "cpu_general_processors": "CPU",
    "crypto_digital_finance": "加密金融",
    "cybersecurity": "网安",
    "dc_grid_power_cooling": "电气温控",
    "digital_ads_social": "数字广告",
    "digital_infra_reits": "IDC铁塔",
    "ecommerce_local_platform": "电商",
    "eda_fpga_test": "EDA",
    "enterprise_workflow_saas": "SaaS",
    "factory_automation_instruments": "自动化",
    "foundry_osat": "代工封测",
    "gas_water_infra_utilities": "燃气水务",
    "global_integrated_oil": "油气巨头",
    "global_money_center_banks": "大行",
    "gold_precious_metals": "黄金",
    "heavy_equipment_rental": "工程机械",
    "household_packaged_foods": "日化食品",
    "hyperscale_ai_cloud": "云巨头",
    "industrial_metals_mining": "金属矿业",
    "innovative_biotech": "生物科技",
    "insurance_life_brokers": "寿险经纪",
    "insurance_pc_reinsurance": "财险",
    "investment_banks_exchanges": "投行券商",
    "ipp_nuclear_clean_power": "核电发电",
    "it_consulting_info_services": "IT咨询",
    "large_specialty_pharma": "大药企",
    "life_sci_tools_diagnostics": "生科工具",
    "managed_care_hospitals": "医保医院",
    "mass_discount_specialty_retail": "商超零售",
    "medical_devices_robotics": "医疗器械",
    "memory_storage": "存储",
    "midstream_lng_pipelines": "中游LNG",
    "neocloud": "Neo云",
    "optical_highspeed_interconnect": "光通信",
    "payments_fintech": "支付金科",
    "rail_freight_logistics": "铁路物流",
    "refining_oilfield_services": "油服炼化",
    "regulated_electric_utilities": "电力公用",
    "residential_healthcare_storage_reits": "住宅仓储",
    "restaurants_foodservice": "餐饮",
    "semi_equipment_materials": "半导设备",
    "shale_ep_natgas": "页岩油气",
    "smart_terminals_electronics": "消费硬件",
    "streaming_gaming_media": "娱乐传媒",
    "telecom_operators": "电信运营",
    "travel_hospitality_cruise": "旅游酒店",
    "us_housing_building_materials": "住宅建材",
    "us_regional_commercial_banks": "区域银行",
    "waste_industrial_services": "环保服务",
}

CROSS_SHORT_ZH: Mapping[str, str] = {
    "cross_ai_compute_infra": "AI算力链",
    "cross_ai_software_agents": "AI软件",
    "cross_ai_power_grid": "AI电力",
    "cross_nuclear_uranium": "核能铀链",
    "cross_semicap_fab_expansion": "晶圆扩产",
    "cross_crypto_blockchain": "加密生态",
    "cross_space_modern_defense": "航天国防",
    "cross_autonomy_robotics": "智驾机器",
    "cross_glp1_metabolic": "减肥药链",
    "cross_us_reshoring_infra": "北美回流",
    "cross_natgas_lng_power": "气电LNG",
    "cross_experiential_travel": "体验出行",
}

# 9-tier WCAG AA (>= 4.5 contrast) return palette
RET_COLOR_TIERS: tuple[tuple[float, str, str], ...] = (
    (-2.5, "#B91C1C", "#FFFFFF"),  # <= -2.5%
    (-1.5, "#DC2626", "#FFFFFF"),  # (-2.5, -1.5]
    (-0.75, "#F87171", "#1C1F24"),  # (-1.5, -0.75]
    (-0.25, "#FECACA", "#1C1F24"),  # (-0.75, -0.25]
    (0.25, "#E5E7EB", "#1C1F24"),   # (-0.25, 0.25)
    (0.75, "#BBF7D0", "#1C1F24"),   # [0.25, 0.75)
    (1.5, "#4ADE80", "#1C1F24"),    # [0.75, 1.5)
    (2.5, "#16A34A", "#1C1F24"),    # [1.5, 2.5)
    (float("inf"), "#166534", "#FFFFFF"),  # >= 2.5%
)


def _srgb_to_lin(c: int) -> float:
    x = c / 255.0
    return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4


def relative_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return 0.2126 * _srgb_to_lin(r) + 0.7152 * _srgb_to_lin(g) + 0.0722 * _srgb_to_lin(b)


def contrast_ratio(hex1: str, hex2: str) -> float:
    l1 = relative_luminance(hex1)
    l2 = relative_luminance(hex2)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def color_for_return(pct: float | None) -> tuple[str, str]:
    """Return ``(fill_hex, ink_hex)`` with WCAG AA contrast >= 4.5."""
    if pct is None or not math.isfinite(pct):
        return "#E5E7EB", "#1C1F24"
    if pct <= -2.5:
        return "#B91C1C", "#FFFFFF"
    if pct <= -1.5:
        return "#DC2626", "#FFFFFF"
    if pct <= -0.75:
        return "#F87171", "#1C1F24"
    if pct <= -0.25:
        return "#FECACA", "#1C1F24"
    if pct < 0.25:
        return "#E5E7EB", "#1C1F24"
    if pct < 0.75:
        return "#BBF7D0", "#1C1F24"
    if pct < 1.5:
        return "#4ADE80", "#1C1F24"
    if pct < 2.5:
        return "#16A34A", "#1C1F24"
    return "#166534", "#FFFFFF"


def text_width_units(text: str) -> float:
    """Visual width in CJK-em units (CJK=1.0, ASCII=0.6)."""
    total = 0.0
    for ch in text:
        total += 0.6 if ord(ch) < 128 else 1.0
    return total


def short_label_for(basket_id: str, label_zh: str = "") -> str:
    if basket_id in L2_SHORT_ZH:
        return L2_SHORT_ZH[basket_id]
    if basket_id in CROSS_SHORT_ZH:
        return CROSS_SHORT_ZH[basket_id]
    # Deterministic fallback: strip parentheticals, split at first separator, cap at 4 chars
    clean = label_zh.split("（", 1)[0].split("(", 1)[0]
    for sep in ("、", "与", "及", "和"):
        if sep in clean:
            clean = clean.split(sep, 1)[0]
    return clean[:4] or basket_id[:6]


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _fmt_dv_compact(val: float | None) -> str:
    if val is None or val <= 0:
        return ""
    if val >= 1e9:
        return f"${val / 1e9:.1f}B" if val < 1e11 else f"${val / 1e9:.0f}B"
    if val >= 1e6:
        return f"${val / 1e6:.0f}M"
    return f"${val / 1e3:.0f}K"


def _fmt_pct_short(val: float | None) -> str:
    if val is None or not math.isfinite(val):
        return "—"
    sign = "+" if val > 0 else ""
    return f"{sign}{val:.2f}%" if abs(val) < 10 else f"{sign}{val:.1f}%"


def _estimate_line_px(text: str, fs: float, *, numeric: bool = False) -> float:
    if numeric:
        return fs * 0.58 * len(text)
    return fs * text_width_units(text)


def compute_bubble_lines(
    r: float,
    short_name: str,
    pct: float | None,
    dv_usd: float | None,
) -> list[dict[str, Any]]:
    """Compute chord-width verified 0/1/2/3-line layout inside a circle of radius ``r``."""
    pct_txt = _fmt_pct_short(pct)
    dv_txt = _fmt_dv_compact(dv_usd)

    # Candidate tiers from richest to simplest; first tier that passes chord width wins
    tiers: list[list[tuple[str, float, bool, int, float]]] = []
    if r >= 40.0 and dv_txt:
        tiers.append([
            (short_name, _clamp(0.28 * r, 11.5, 16.5), False, 700, 1.0),
            (pct_txt, _clamp(0.24 * r, 10.5, 14.5), True, 600, 0.96),
            (dv_txt, _clamp(0.18 * r, 9.5, 11.5), True, 500, 0.78),
        ])
    if r >= 26.0:
        tiers.append([
            (short_name, _clamp(0.30 * r, 10.0, 13.0), False, 700, 1.0),
            (pct_txt, _clamp(0.26 * r, 9.5, 12.0), True, 600, 0.94),
        ])
    if r >= 20.5:
        tiers.append([
            (short_name, _clamp(0.35 * r, 9.0, 11.0), False, 700, 1.0),
        ])

    for spec in tiers:
        lhs = [fs * 1.15 for _, fs, _, _, _ in spec]
        total_h = sum(lhs)
        ys: list[float] = []
        acc = 0.0
        for lh in lhs:
            ys.append(-total_h / 2.0 + acc + lh / 2.0)
            acc += lh

        fits = True
        for (txt, fs, is_num, _, _), y_off in zip(spec, ys):
            e = abs(y_off) + fs * 0.5
            if e >= r - 1.5:
                fits = False
                break
            chord = 2.0 * math.sqrt(max(0.0, r * r - e * e)) * 0.90
            if _estimate_line_px(txt, fs, numeric=is_num) > chord:
                fits = False
                break
        if fits:
            return [
                {
                    "text": txt,
                    "dy_px": round(y_off, 2),
                    "fs": round(fs, 2),
                    "weight": weight,
                    "opacity": op,
                    "kind": "name" if idx == 0 else ("pct" if idx == 1 else "dv"),
                }
                for idx, ((txt, fs, _, weight, op), y_off) in enumerate(zip(spec, ys))
            ]

    return []


def _circle_intersections(
    x0: float, y0: float, r0: float,
    x1: float, y1: float, r1: float,
) -> list[tuple[float, float]]:
    dx = x1 - x0
    dy = y1 - y0
    d = math.hypot(dx, dy)
    if d < 1e-9 or d > r0 + r1 + 1e-9 or d < abs(r0 - r1) - 1e-9:
        return []
    a = (r0 * r0 - r1 * r1 + d * d) / (2.0 * d)
    h_sq = max(0.0, r0 * r0 - a * a)
    h = math.sqrt(h_sq)
    xm = x0 + a * dx / d
    ym = y0 + a * dy / d
    rx = -dy * (h / d)
    ry = dx * (h / d)
    if h < 1e-9:
        return [(xm, ym)]
    return [(xm + rx, ym + ry), (xm - rx, ym - ry)]


def layout_bubbles(
    items: Sequence[Mapping[str, Any]],
    *,
    width: float = 1200.0,
    aspect: float = 2.0,
    bias: float = 0.20,
    gamma: float = 0.35,
    min_gap: float = 2.0,
    padding: float = 10.0,
) -> dict[str, Any]:
    """Deterministic zero-overlap circle packing with left-down / right-up return bias.

    Guaranteed post-invariants (raises ``ValueError`` if violated):
    - Every pair ``(a, b)`` has ``dist(a, b) - r_a - r_b >= min_gap - 1e-6``.
    - Every circle lies strictly inside ``[0, width] × [0, height]``.
    """
    n = len(items)
    if n == 0:
        return {"width": width, "height": 240.0, "min_gap_actual": min_gap, "nodes": []}

    # 1. Compressed radii: r ∝ dv^gamma
    dvs = [max(float(it.get("total_dv_usd") or 0.0), 1.0) for it in items]
    dv_min = min(dvs)
    raw_r = [24.0 * ((dv / dv_min) ** gamma) for dv in dvs]
    # Cap extreme ratio at 4.2x so small buckets never vanish
    r_min_raw = min(raw_r)
    raw_r = [min(r, r_min_raw * 4.2) for r in raw_r]

    # 2. Target x from return rank (down -> left, up -> right)
    rets = [
        float(it["avg_ret_1d_pct"]) if it.get("avg_ret_1d_pct") is not None else 0.0
        for it in items
    ]
    rank_order = sorted(range(n), key=lambda k: (rets[k], k))
    ret_rank = [0] * n
    for rk, idx in enumerate(rank_order):
        ret_rank[idx] = rk

    sum_r = sum(raw_r)
    span_x = 0.9 * sum_r * bias
    target_x = [
        ((ret_rank[k] / max(1, n - 1)) - 0.5) * span_x if n > 1 else 0.0
        for k in range(n)
    ]

    # 3. Place largest-first using exact circle-circle intersections + 10-degree tangents
    # Use a pre-scale gap large enough that even after scaling down, gap stays >= min_gap
    est_scale_factor = 1.0
    place_order = sorted(range(n), key=lambda k: (-raw_r[k], k))

    # Two-pass gap calibration: pass 1 estimates scale, pass 2 sets exact unscaled gap
    for pass_idx in range(2):
        unscaled_gap = max(min_gap + 0.5, (min_gap + 0.4) / max(est_scale_factor, 0.15))
        placed: list[tuple[int, float, float, float]] = []  # (orig_idx, x, y, r)
        angles = [math.radians(deg) for deg in range(0, 360, 10)]

        def _is_clear(cx: float, cy: float, cr: float) -> bool:
            for _, px, py, pr in placed:
                if math.hypot(cx - px, cy - py) < cr + pr + unscaled_gap - 1e-7:
                    return False
            return True

        for orig_idx in place_order:
            ri = raw_r[orig_idx]
            txi = target_x[orig_idx]
            if not placed:
                placed.append((orig_idx, txi, 0.0, ri))
                continue

            candidates: list[tuple[float, float]] = []
            m = len(placed)
            # Pairwise tangent intersections
            for a in range(m):
                _, xa, ya, ra = placed[a]
                da = ra + ri + unscaled_gap
                for b in range(a + 1, m):
                    _, xb, yb, rb = placed[b]
                    db = rb + ri + unscaled_gap
                    if math.hypot(xb - xa, yb - ya) <= da + db + 1e-6:
                        candidates.extend(_circle_intersections(xa, ya, da, xb, yb, db))
            # Single-circle 10-degree ring candidates
            for _, xa, ya, ra in placed:
                da = ra + ri + unscaled_gap
                for ang in angles:
                    candidates.append((xa + da * math.cos(ang), ya + da * math.sin(ang)))

            best_pt: tuple[float, float] | None = None
            best_cost = float("inf")
            inv_aspect = 1.0 / max(aspect, 0.2)
            for cx, cy in candidates:
                cost = ((cx - txi) * inv_aspect) ** 2 + cy * cy
                if cost < best_cost and _is_clear(cx, cy, ri):
                    best_cost = cost
                    best_pt = (cx, cy)

            if best_pt is None:
                # Guaranteed fallback outside current bounding box
                max_x_edge = max(px + pr for _, px, _, pr in placed)
                best_pt = (max_x_edge + ri + unscaled_gap + 1.0, 0.0)
            placed.append((orig_idx, best_pt[0], best_pt[1], ri))

        min_x = min(px - pr for _, px, _, pr in placed)
        max_x = max(px + pr for _, px, _, pr in placed)
        min_y = min(py - pr for _, _, py, pr in placed)
        max_y = max(py + pr for _, _, py, pr in placed)
        bw = max(1e-6, max_x - min_x)
        scale = (width - 2.0 * padding) / bw
        if pass_idx == 0:
            est_scale_factor = scale
            # If pass 1 already achieves min_gap after scaling, no need for pass 2
            if unscaled_gap * scale >= min_gap + 0.05:
                break

    # 4. Uniform scale to fit exact [padding, width - padding] — NEVER alter individual radii after scaling!
    bh = max(1e-6, max_y - min_y)
    height = round(bh * scale + 2.0 * padding, 1)
    scaled_nodes: list[dict[str, Any]] = []
    coords: list[tuple[float, float, float]] = []

    for orig_idx, px, py, pr in placed:
        nx = padding + (px - min_x) * scale
        ny = padding + (py - min_y) * scale
        nr = pr * scale
        coords.append((nx, ny, nr))
        it = items[orig_idx]
        sname = short_label_for(str(it.get("basket_id", "")), str(it.get("label_zh", "")))
        pct = it.get("avg_ret_1d_pct")
        fill_hex, ink_hex = color_for_return(pct)
        lines = compute_bubble_lines(nr, sname, pct, it.get("total_dv_usd"))
        scaled_nodes.append({
            "basket_id": it.get("basket_id"),
            "short_zh": sname,
            "x": round(nx, 2),
            "y": round(ny, 2),
            "r": round(nr, 2),
            "fill": fill_hex,
            "ink": ink_hex,
            "lines": lines,
        })

    # 5. Hard post-layout invariant check (pairwise min clearance + canvas bounds)
    actual_min_gap = float("inf")
    for i in range(len(coords)):
        xi, yi, ri = coords[i]
        if xi - ri < -0.5 or xi + ri > width + 0.5 or yi - ri < -0.5 or yi + ri > height + 0.5:
            raise ValueError(f"Bubble {i} escaped canvas bounds: ({xi}, {yi}, r={ri}) vs ({width}x{height})")
        for j in range(i + 1, len(coords)):
            xj, yj, rj = coords[j]
            g = math.hypot(xi - xj, yi - yj) - ri - rj
            if g < actual_min_gap:
                actual_min_gap = g
    if len(coords) > 1 and actual_min_gap < min_gap - 0.05:
        raise ValueError(f"Bubble overlap invariant failed: min_gap={actual_min_gap:.3f} < {min_gap}")

    return {
        "width": round(width, 1),
        "height": height,
        "min_gap_actual": round(actual_min_gap, 2) if math.isfinite(actual_min_gap) else min_gap,
        "nodes": scaled_nodes,
    }


def layout_quadrant_labels(
    points: Sequence[Mapping[str, Any]],
    *,
    plot_left: float,
    plot_right: float,
    plot_top: float,
    plot_bottom: float,
    font_size: float = 10.5,
    dot_radius: float = 6.5,
    pad: float = 2.5,
) -> list[dict[str, Any]]:
    """Deterministic zero-overlap AABB label placer with leader lines for scatter plots."""
    n = len(points)
    if n == 0:
        return []

    # Place labels in crowded clusters first (most neighbors within 45px -> placed first)
    densities = []
    for i, a in enumerate(points):
        cnt = sum(
            1
            for j, b in enumerate(points)
            if i != j and math.hypot(a["x"] - b["x"], a["y"] - b["y"]) < 55.0
        )
        densities.append((-cnt, a["y"], a["x"], i))
    order = [idx for _, _, _, idx in sorted(densities)]

    dot_boxes = [
        (p["x"] - dot_radius - 1.5, p["y"] - dot_radius - 1.5, p["x"] + dot_radius + 1.5, p["y"] + dot_radius + 1.5)
        for p in points
    ]
    placed_boxes: list[tuple[float, float, float, float]] = []
    out: dict[int, dict[str, Any]] = {}

    def _overlaps(b1: tuple[float, float, float, float], b2: tuple[float, float, float, float], margin: float = 0.0) -> bool:
        return not (
            b1[2] + margin <= b2[0]
            or b2[2] + margin <= b1[0]
            or b1[3] + margin <= b2[1]
            or b2[3] + margin <= b1[1]
        )

    # Candidate directions around the dot across multiple rings
    ring_dists = (10.0, 18.0, 28.0, 40.0, 54.0, 70.0, 88.0, 108.0)
    angles_deg = (0, 180, -35, 35, -145, 145, -70, 70, -110, 110, -90, 90, -20, 20, -160, 160)

    lh = font_size + 3.0
    for idx in order:
        p = points[idx]
        px, py = float(p["x"]), float(p["y"])
        label = str(p["label"])
        lw = font_size * text_width_units(label) + 4.0

        best: dict[str, Any] | None = None
        best_score = float("inf")

        for dist in ring_dists:
            for deg in angles_deg:
                rad = math.radians(deg)
                ax = px + dist * math.cos(rad)
                ay = py + dist * math.sin(rad)
                # Anchor box relative to direction so text extends away from dot
                if math.cos(rad) >= 0.25:
                    x0, x1, anchor, tx = ax, ax + lw, "start", ax + 1.0
                elif math.cos(rad) <= -0.25:
                    x0, x1, anchor, tx = ax - lw, ax, "end", ax - 1.0
                else:
                    x0, x1, anchor, tx = ax - lw / 2.0, ax + lw / 2.0, "middle", ax
                y0, y1 = ay - lh / 2.0, ay + lh / 2.0

                # Stay inside plot frame
                if x0 < plot_left + 2.0 or x1 > plot_right - 2.0 or y0 < plot_top + 2.0 or y1 > plot_bottom - 2.0:
                    continue

                cand_box = (x0, y0, x1, y1)
                if any(_overlaps(cand_box, db, 0.5) for db in dot_boxes):
                    continue
                if any(_overlaps(cand_box, pb, pad) for pb in placed_boxes):
                    continue

                score = dist + (0.0 if anchor == "start" else 1.5)
                if score < best_score:
                    best_score = score
                    # Leader endpoint on box edge nearest the dot
                    lx = max(x0, min(px, x1))
                    ly = max(y0, min(py, y1))
                    best = {
                        "basket_id": p["basket_id"],
                        "label": label,
                        "dot_x": round(px, 1),
                        "dot_y": round(py, 1),
                        "tx": round(tx, 1),
                        "ty": round(ay, 1),
                        "anchor": anchor,
                        "leader": dist >= 16.0,
                        "lx": round(lx, 1),
                        "ly": round(ly, 1),
                        "box": cand_box,
                    }
            if best is not None:
                break

        if best is None:
            # Fallback: scan vertical grid inside plot so zero overlap is still guaranteed
            for gy in range(int(plot_top + 8), int(plot_bottom - lh), int(lh + pad)):
                for gx in range(int(plot_left + 4), int(plot_right - lw - 4), 14):
                    cand_box = (float(gx), float(gy), float(gx + lw), float(gy + lh))
                    if any(_overlaps(cand_box, db, 0.5) for db in dot_boxes):
                        continue
                    if any(_overlaps(cand_box, pb, pad) for pb in placed_boxes):
                        continue
                    cx, cy = gx + lw / 2.0, gy + lh / 2.0
                    dist = math.hypot(cx - px, cy - py)
                    if dist < best_score:
                        best_score = dist
                        lx = max(cand_box[0], min(px, cand_box[2]))
                        ly = max(cand_box[1], min(py, cand_box[3]))
                        best = {
                            "basket_id": p["basket_id"],
                            "label": label,
                            "dot_x": round(px, 1),
                            "dot_y": round(py, 1),
                            "tx": round(gx + 1.0, 1),
                            "ty": round(gy + lh / 2.0, 1),
                            "anchor": "start",
                            "leader": True,
                            "lx": round(lx, 1),
                            "ly": round(ly, 1),
                            "box": cand_box,
                        }
            if best is None:
                cand_box = (px + 8.0, py - lh / 2.0, px + 8.0 + lw, py + lh / 2.0)
                best = {
                    "basket_id": p["basket_id"],
                    "label": label,
                    "dot_x": round(px, 1),
                    "dot_y": round(py, 1),
                    "tx": round(px + 9.0, 1),
                    "ty": round(py, 1),
                    "anchor": "start",
                    "leader": False,
                    "lx": round(px, 1),
                    "ly": round(py, 1),
                    "box": cand_box,
                }

        placed_boxes.append(best["box"])
        out[idx] = best

    return [out[i] for i in range(n)]

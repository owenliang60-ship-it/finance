"""Read-only input guards; unknowns never become fabricated dates or EPS values.

Split checks inspect the *stored* (possibly restated) series. Their evidence is
retrospective, not a claim that a historical investor knew future split metadata.
"""
from __future__ import annotations

import math
import statistics
from datetime import date

SAME_QUARTER_DAYS = 20
RETRACTED_ANNOUNCE_GAP_DAYS = 45
MISASSIGNED_STATEMENT_MAX_LAG_DAYS = 120


def _date(value):
    try:
        return date.fromisoformat(value[:10]) if isinstance(value, str) else None
    except ValueError:
        return None


def _earliest_earnings_day(fiscal: date, earnings_rows: list[dict]) -> date | None:
    days = []
    for r in earnings_rows:
        f, a, eps = _date(r.get('fiscal_date')), _date(r.get('announce_date')), r.get('eps_actual')
        if (f and a and a > f and abs((f - fiscal).days) <= SAME_QUARTER_DAYS
                and isinstance(eps, (int, float)) and not isinstance(eps, bool) and math.isfinite(eps)):
            days.append(a)
    return min(days) if days else None


def statement_availability(row: dict, *, earnings_rows: list[dict] | None = None) -> dict:
    """Validated public date, optionally floored at the earliest reported EPS.

    This is a conservative historical lower bound using the stored evidence,
    not proof that every filing legally follows a separate earnings release.
    With two valid dates the earlier wins: a later acceptance is an amendment
    and must not hide a quarter already public. The stored values may be the
    amended ones; approximate replay already reads the latest values for every
    quarter, so this dates the quarter, not the version. Only when both dates are
    placeholders does the same quarter's results release stand in (tagged
    `statement_date_from_earnings`); that needs `earnings_rows`, which only the
    historical path passes (Boss 2026-09-30: FMP placeholders hid ~4,267
    member quarters from replay).
    """
    fiscal = _date(row.get('date'))
    rejected, valid = [], []
    if fiscal:
        for key in ('accepted_date', 'filing_date'):
            day = _date(row.get(key))
            if day and day > fiscal:
                valid.append((day, key))
            elif row.get(key) and not valid:
                rejected.append(key + '_invalid_or_placeholder')
        floor = _earliest_earnings_day(fiscal, earnings_rows or [])
        if valid:
            day, key = min(valid)
            available = max(day, floor) if floor else day
            if available > day:
                rejected.append('statement_date_before_earnings')
            return {'public_available_at': available.isoformat(), 'source': key,
                    'reported_public_date': day.isoformat(),
                    'earnings_floor': floor.isoformat() if floor else None,
                    'issues': rejected}
        if floor:
            return {'public_available_at': floor.isoformat(), 'source': 'earnings_announcement',
                    'reported_public_date': None, 'earnings_floor': floor.isoformat(),
                    'issues': rejected + ['statement_date_from_earnings']}
    return {'public_available_at': None, 'source': None,
            'issues': rejected + ['statement_availability_unknown']}


def statement_known_on(row: dict, *, observed_at: str | None = None,
                       earnings_rows: list[dict] | None = None) -> str | None:
    # An observed archive is independent evidence: do not delay it to a
    # possibly later stored earnings event. The floor is historical-only.
    public = statement_availability(row, earnings_rows=earnings_rows if observed_at is None else None)['public_available_at']
    if observed_at is None:
        return public
    observed, fiscal = _date(observed_at), _date(row.get('date'))
    if observed is None:
        raise ValueError('invalid snapshot observation date')
    if fiscal is None or fiscal >= observed:
        return None
    # A verified archive proves known-by, never the original publication time.
    return min(public, observed.isoformat()) if public else observed.isoformat()


def resolve_eps_quarters(rows: list[dict], as_of: str) -> dict:
    bound = _date(as_of)
    if bound is None:
        raise ValueError('invalid as_of')
    mapped = [r for r in rows if r.get('eps_actual') is not None
              and _date(r.get('announce_date')) is not None
              and _date(r['announce_date']) <= bound and _date(r.get('fiscal_date')) is not None]
    mapped.sort(key=lambda r: (r['fiscal_date'][:10], r['announce_date']), reverse=True)
    groups = []
    for row in mapped:
        # Compare with the first (newest) fiscal date, never chain neighbours.
        if groups and (_date(groups[-1][0]['fiscal_date']) - _date(row['fiscal_date'])).days <= SAME_QUARTER_DAYS:
            groups[-1].append(row)
        else:
            groups.append([row])
    quarters, issues, duplicates = [], [], []
    for group in groups:
        fiscal = group[0]['fiscal_date'][:10]
        reasons = []
        values = [r['eps_actual'] for r in group]
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                   for v in values):
            reasons.append('eps_invalid_actual')
        elif not all(math.isclose(v, values[0], rel_tol=1e-9, abs_tol=1e-12) for v in values):
            reasons.append('eps_conflicting_quarter')
        if any(_date(r['fiscal_date']) >= _date(r['announce_date']) for r in group):
            reasons.append('eps_invalid_announcement_time')
        sources = [{k: r.get(k) for k in ('fiscal_date', 'announce_date', 'eps_actual', 'match_method')}
                   for r in group]
        for reason in reasons:
            issues.append({'reason': reason, 'fiscal_date': fiscal, 'sources': sources})
        if len(group) > 1:
            duplicates.append(fiscal)
        quarters.append({'fiscal_date': fiscal, 'eps_actual': None if reasons else values[0],
                         'announce_date': min(r['announce_date'] for r in group),
                         'issues': reasons, 'sources': sources})
    return {'quarters': quarters, 'issues': issues, 'dup_fiscal': sorted(duplicates)}


def clean_earnings_rows(rows: list[dict], statement_dates: list[str], *, as_of: str) -> tuple[list[dict], list[dict]]:
    """Deterministic pre-resolution cleaning for same-quarter vendor EPS conflicts.

    1) Filter to rows announced on or before `as_of` so later releases never leak into earlier replays.
    2) Build refresh-batch announce-date intervals from ALL visible rows (including eps_actual=None).
       A row whose announce_date falls inside a strictly newer batch's interval was retracted by vendor.
    3) C1: Inside a conflicting fiscal-quarter group, merge retracted rows within 45d of an alive row
       (keeping the alive row's values and the earliest announce_date).
    4) C2: Inside a remaining conflicting group, reassign rows announced > 45d after the earliest row
       to the latest unoccupied statement date strictly before announce_date (within 120d).
    Never mutates caller-owned dicts.
    """
    bound = _date(as_of)
    if bound is None:
        raise ValueError('invalid as_of')
    visible = [dict(r) for r in rows
               if _date(r.get('announce_date')) is not None and _date(r['announce_date']) <= bound]

    # Batch coverage intervals over ALL visible rows (including eps_actual is None)
    batch_spans: dict[str, list[date]] = {}
    for row in visible:
        ts = row.get('last_updated')
        ann = _date(row.get('announce_date'))
        if isinstance(ts, str) and ts and ann is not None:
            span = batch_spans.get(ts)
            if span is None:
                batch_spans[ts] = [ann, ann]
            else:
                if ann < span[0]:
                    span[0] = ann
                if ann > span[1]:
                    span[1] = ann

    def _is_retracted(row: dict) -> bool:
        ts = row.get('last_updated')
        ann = _date(row.get('announce_date'))
        if not (isinstance(ts, str) and ts and ann is not None):
            return False
        covering = [t for t, (lo, hi) in batch_spans.items() if lo <= ann <= hi]
        return bool(covering and max(covering) > ts)

    eligible_idx = [i for i, r in enumerate(visible)
                    if r.get('match_method') != 'none'
                    and r.get('eps_actual') is not None
                    and _date(r.get('fiscal_date')) is not None]
    eligible_idx.sort(key=lambda i: (visible[i]['fiscal_date'][:10], visible[i]['announce_date']), reverse=True)
    groups: list[list[int]] = []
    for idx in eligible_idx:
        if groups and (_date(visible[groups[-1][0]]['fiscal_date']) - _date(visible[idx]['fiscal_date'])).days <= SAME_QUARTER_DAYS:
            groups[-1].append(idx)
        else:
            groups.append([idx])

    def _is_conflicting(indices: list[int]) -> bool:
        if len(indices) < 2:
            return False
        vals = [visible[i]['eps_actual'] for i in indices]
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in vals):
            return False
        return not all(math.isclose(v, vals[0], rel_tol=1e-9, abs_tol=1e-12) for v in vals)

    dropped: set[int] = set()
    events: list[dict] = []

    # C1: merge retracted old-batch rows within 45 days of a surviving row in the same fiscal group
    for group in groups:
        if not _is_conflicting(group):
            continue
        alive = [i for i in group if not _is_retracted(visible[i])]
        retracted = [i for i in group if _is_retracted(visible[i])]
        if not alive or not retracted:
            continue
        for ri in retracted:
            r_ann = _date(visible[ri]['announce_date'])
            near = [(abs((_date(visible[ai]['announce_date']) - r_ann).days), ai)
                    for ai in alive
                    if abs((_date(visible[ai]['announce_date']) - r_ann).days) <= RETRACTED_ANNOUNCE_GAP_DAYS]
            if not near:
                continue
            _, target = min(near)
            dropped.add(ri)
            prev_ann = visible[target]['announce_date']
            if visible[ri]['announce_date'] < prev_ann:
                visible[target]['announce_date'] = visible[ri]['announce_date']
            events.append({
                'rule': 'C1',
                'fiscal_date': visible[target]['fiscal_date'][:10],
                'dropped_announce_date': visible[ri]['announce_date'][:10],
                'kept_announce_date': visible[target]['announce_date'][:10],
                'dropped_eps': visible[ri]['eps_actual'],
                'kept_eps': visible[target]['eps_actual'],
            })

    # C2: reassign later rows (> 45d apart) to an unoccupied statement quarter-end strictly before announce_date
    occupied = [_date(visible[i]['fiscal_date']) for i in eligible_idx if i not in dropped]
    stmt_dates = sorted({d for s in statement_dates for d in [_date(s)] if d is not None and d <= bound})
    for group in groups:
        remaining = [i for i in group if i not in dropped]
        if not _is_conflicting(remaining):
            continue
        remaining.sort(key=lambda i: visible[i]['announce_date'])
        base_ann = _date(visible[remaining[0]]['announce_date'])
        for idx in remaining[1:]:
            ann = _date(visible[idx]['announce_date'])
            if (ann - base_ann).days <= RETRACTED_ANNOUNCE_GAP_DAYS:
                continue
            candidates = [sd for sd in stmt_dates if 0 < (ann - sd).days <= MISASSIGNED_STATEMENT_MAX_LAG_DAYS]
            if not candidates:
                continue
            target_sd = candidates[-1]
            if any(abs((target_sd - occ).days) <= SAME_QUARTER_DAYS for occ in occupied):
                continue
            old_fiscal = visible[idx]['fiscal_date'][:10]
            visible[idx]['fiscal_date'] = target_sd.isoformat()
            occupied.append(target_sd)
            events.append({
                'rule': 'C2',
                'announce_date': visible[idx]['announce_date'][:10],
                'old_fiscal_date': old_fiscal,
                'new_fiscal_date': target_sd.isoformat(),
                'eps_actual': visible[idx]['eps_actual'],
            })

    cleaned = [row for idx, row in enumerate(visible) if idx not in dropped]
    return cleaned, events


def split_ratio_eligible(num, den) -> bool:
    """Integer legs, and either both small (3:2, 10:1) or one leg 1 (25:1, 1:50).

    Spin-off adjustment factors such as 903/500 or 239/100 never qualify.
    Shared with the M4 price rescale so both layers accept the same records.
    """
    return (all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                and v >= 1 and v == int(v) for v in (num, den)) and num != den
            and (max(num, den) <= 20 or min(num, den) == 1))


def split_basis_audit(quarters: list[dict], income_rows: list[dict], splits: list[dict]) -> dict:
    """Find a local unit-scale discontinuity corroborated by a known split.

    Three immediately adjacent comparable quarters on each side must form
    stable street/GAAP ratios. GAAP is a unit-scale cross-check, never a
    replacement for street EPS. This heuristic reports suspects, not repairs.
    """
    pairs = []
    for q in sorted(quarters, key=lambda q: q['fiscal_date']):
        eps = q.get('eps_actual')
        matches = [r for r in income_rows if _date(r.get('date')) and
                   abs((_date(r['date']) - _date(q['fiscal_date'])).days) <= SAME_QUARTER_DAYS]
        if len(matches) != 1:
            continue
        gaap = matches[0].get('eps_diluted')
        if not all(isinstance(v, (int, float)) and math.isfinite(v) and abs(v) > 1e-9
                   for v in (eps, gaap)) or eps * gaap <= 0:
            continue
        pairs.append({'fiscal_date': q['fiscal_date'], 'ratio': eps / gaap,
                      'street_eps': eps, 'gaap_eps_diluted': gaap, 'announce_date': q.get('announce_date')})
    events, ignored_events = [], []
    for s in splits:
        num, den = s.get('numerator'), s.get('denominator')
        if _date(s.get('date')) and split_ratio_eligible(num, den):
            events.append(dict(s, ratio=num / den))
        else:
            ignored_events.append({'date': s.get('date'), 'numerator': num, 'denominator': den,
                                   'reason': 'not_small_integer_split_ratio'})
    base = {'issues': [], 'paired_quarters': len(pairs), 'total_quarters': len(quarters),
            'eligible_split_events': len(events), 'ignored_split_events': ignored_events,
            'basis': 'retrospective_stored_series_diagnostic'}
    if not events:
        return dict(base, status='no_eligible_split_events' if splits else 'split_metadata_unknown')
    if len(pairs) < 6:
        return dict(base, status='insufficient_basis_pairs')
    windows = 0
    for i in range(3, len(pairs) - 2):
        block = pairs[i-3:i+3]
        # Do not bridge a missing/conflicting EPS quarter to create evidence.
        if any(not 60 <= (_date(b['fiscal_date']) - _date(a['fiscal_date'])).days <= 120
               for a, b in zip(block, block[1:])):
            continue
        left, right = block[:3], block[3:]
        lm = statistics.median(r['ratio'] for r in left)
        rm = statistics.median(r['ratio'] for r in right)
        windows += 1
        if max([abs(r['ratio'] / lm - 1) for r in left] +
               [abs(r['ratio'] / rm - 1) for r in right]) > .35:
            continue
        # A split match must describe a real, separated change, not a flat
        # ratio inside a broad tolerance around a small (e.g. 5:4) split.
        if not (min(r['ratio'] for r in left) > max(r['ratio'] for r in right) or
                max(r['ratio'] for r in left) < min(r['ratio'] for r in right)):
            continue
        change = math.log(lm / rm)
        for event in events:
            # Old splits before the stored series cannot explain a new boundary.
            if event['date'][:10] < pairs[0]['fiscal_date']:
                continue
            # P2-6: a split before the last left-side quarter was released cannot have left that
            # quarter on the old unit (rows without an announce date skip this check)
            left_ann = left[-1].get('announce_date')
            if left_ann and event['date'][:10] <= left_ann[:10]:
                continue
            ratio = event['ratio']
            event_change = math.log(ratio)
            tolerance = min(math.log(1.25), abs(event_change) * .25)
            if min(abs(change - event_change), abs(change + event_change)) <= tolerance:
                base['issues'].append({'reason': 'eps_split_basis_suspect',
                    'boundary_fiscal': right[0]['fiscal_date'],
                    'fiscal_before': left[-1]['fiscal_date'], 'split_date': event['date'],
                    'split_ratio': ratio, 'left_median_ratio': lm, 'right_median_ratio': rm,
                    'evidence': block})
    return dict(base, status='suspect' if base['issues'] else
                'no_suspect_detected' if windows else 'no_comparable_windows')


def _finite_nonzero(*values) -> bool:
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and abs(v) > 1e-9
               for v in values)


def split_unrestated_audit(quarters: list[dict], income_rows: list[dict], splits: list[dict]) -> dict:
    """Pre-split quarters the vendor never restated, proven by GAAP *and* the vendor estimate (P0-2).

    `quarters` are fiscal-sorted and already rescaled by the boundary detector. The baseline is
    the median street/GAAP ratio of quarters released after the split (or the last paired quarter
    when none is). A seed is a quarter released on or before the split whose street/GAAP ratio and
    actual/estimate both sit at the split ratio, in the same direction; one-sided evidence (a GAAP
    one-off, a stale estimate) never seeds. From a seed the run spreads over neighbouring pre-split
    releases until a quarter's GAAP ratio agrees with the baseline. Retrospective, like split_basis_audit.
    Returns {'flagged': {fiscal_date: evidence_end_fiscal}, 'issues': [...]}.
    """
    ratio: list = []
    for q in quarters:
        fiscal, eps = _date(q.get('fiscal_date')), q.get('eps_actual')
        matches = [r for r in income_rows if fiscal and _date(r.get('date'))
                   and abs((_date(r['date']) - fiscal).days) <= SAME_QUARTER_DAYS]
        gaap = matches[0].get('eps_diluted') if len(matches) == 1 else None
        ratio.append(eps / gaap if _finite_nonzero(eps, gaap) and eps * gaap > 0 else None)
    announced = [(q.get('announce_date') or '')[:10] for q in quarters]
    flagged: dict = {}
    issues: list = []
    for s in splits:
        num, den, s_day = s.get('numerator'), s.get('denominator'), (s.get('date') or '')[:10]
        if not (_date(s_day) and split_ratio_eligible(num, den)):
            continue
        r = num / den
        log_r = math.log(r)
        tol = min(math.log(1.25), 0.25 * abs(log_r))
        post = [i for i, x in enumerate(ratio) if x is not None and announced[i] > s_day]
        if post:
            baseline = statistics.median(ratio[i] for i in post)
            evidence_end = max(quarters[i]['fiscal_date'] for i in post)
        else:
            paired = [i for i, x in enumerate(ratio) if x is not None]
            if not paired:
                continue
            baseline, evidence_end = ratio[paired[-1]], quarters[paired[-1]]['fiscal_date']
        pre = lambda k: 0 <= k < len(quarters) and announced[k] and announced[k] <= s_day
        for i, q in enumerate(quarters):
            act, est = q.get('eps_actual'), q.get('eps_estimated')
            if not (pre(i) and ratio[i] is not None and _finite_nonzero(act, est) and act * est > 0):
                continue
            d_gaap, d_est = math.log(ratio[i] / baseline), math.log(act / est)
            pos = abs(d_gaap - log_r) <= tol and abs(d_est - log_r) <= tol
            neg = abs(d_gaap + log_r) <= tol and abs(d_est + log_r) <= tol
            if neg and not pos:
                # P2-4: actual smaller than GAAP+est by r can mean GAAP+est stayed unadjusted while
                # actual is already right (RDY 2021-12-29, GSAT 2017-03-29); require a matching jump
                # against an adjacent quarter's actual to confirm double-adjustment
                neighbors = [quarters[k].get('eps_actual') for k in (i - 1, i + 1) if 0 <= k < len(quarters)]
                neg = any(_finite_nonzero(n) and act * n > 0 and abs(math.log(act / n) + log_r) <= tol
                          for n in neighbors)
            if not (pos or neg):
                continue
            run = [i]
            for step in (1, -1):
                k = i + step
                while pre(k) and not (ratio[k] is not None and abs(math.log(ratio[k] / baseline)) <= tol):
                    run.append(k)
                    k += step
            for k in sorted(run):
                fiscal = quarters[k]['fiscal_date']
                if any(x['fiscal_date'] == fiscal and x['split_date'] == s_day for x in issues):
                    continue
                flagged[fiscal] = max(flagged.get(fiscal, evidence_end), evidence_end)
                issues.append({'reason': 'eps_split_unrestated', 'fiscal_date': fiscal,
                               'seed_fiscal': q['fiscal_date'], 'split_date': s_day, 'split_ratio': r,
                               'baseline_ratio': baseline, 'evidence_end': evidence_end})
    return {'flagged': flagged, 'issues': issues}

"""
全链数据健康检查 — 新鲜度 + 完整性 + 一致性

整合 data_validator.py 的能力，新增池完整性、覆盖率、一致性等检查维度。
输出统一的 PASS/WARN/FAIL 报告。

用法:
    python -m src.data.data_health          # 直接运行
    python scripts/update_data.py --check   # 通过 update_data.py
"""
import json
import logging
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

import sys
sys.path.insert(0, str(__file__).rsplit("/src", 1)[0])
from config.settings import (
    DATA_DIR, POOL_DIR, FUNDAMENTAL_DIR, MARKET_DB_PATH,
    POOL_SIZE_RANGE, EXTENDED_COVERAGE_ENFORCE,
)
from src.data.universe_resolver import current_base_universe

logger = logging.getLogger(__name__)

UNIVERSE_FILE = POOL_DIR / "universe.json"
COMPANY_DB = DATA_DIR / "company.db"
MARKET_DB = MARKET_DB_PATH

# market.db 的 8 个数据表 (来自 market_store._SCHEMA)
MARKET_DB_EXPECTED_TABLES = {
    "daily_price",
    "income_quarterly",
    "balance_sheet_quarterly",
    "cash_flow_quarterly",
    "metrics_quarterly",
    "ratios_annual",
    "iv_daily",
    "options_snapshots",
}

# "三表" = 三大财务报表的季度表，_check_extended_coverage 的覆盖率口径
EXTENDED_COVERAGE_TABLES = (
    "income_quarterly",
    "balance_sheet_quarterly",
    "cash_flow_quarterly",
)

# 主题篮子五表（theme_basket_store._SCHEMA；本模块只读，不导入写入模块）
THEME_TABLES = (
    "theme_baskets",
    "stock_themes",
    "stock_cross_themes",
    "stock_theme_history",
    "theme_sync_commits",
)
THEME_SYNC_STALE_DAYS = 14


@dataclass
class CheckResult:
    name: str
    status: str  # "PASS", "WARN", "FAIL", "UNKNOWN"
    detail: str

    def __str__(self):
        icon = {"PASS": "OK", "WARN": "!!", "FAIL": "XX", "UNKNOWN": "??"}.get(self.status, "??")
        return f"[{icon}] {self.name}: {self.detail}"


@dataclass
class HealthReport:
    level: str = "PASS"  # overall: "PASS", "WARN", "FAIL"
    checks: List[CheckResult] = field(default_factory=list)

    def add(self, result: CheckResult):
        self.checks.append(result)
        # Escalate overall level (UNKNOWN fails-closed to WARN, never silent PASS)
        if result.status == "FAIL":
            self.level = "FAIL"
        elif result.status in ("WARN", "UNKNOWN") and self.level != "FAIL":
            self.level = "WARN"

    def summary(self) -> str:
        icon = {"PASS": "PASS", "WARN": "WARN", "FAIL": "FAIL"}[self.level]
        lines = [f"=== 数据健康检查: {icon} ==="]
        for c in self.checks:
            lines.append(f"  {c}")
        return "\n".join(lines)


def _load_universe_symbols() -> List[str]:
    """加载股票池 symbols，不依赖 pool_manager 避免循环导入。"""
    if not UNIVERSE_FILE.exists():
        return []
    try:
        with open(UNIVERSE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [s.get("symbol") for s in data if s.get("symbol")]
    except (json.JSONDecodeError, IOError):
        return []


def _business_days_ago(n: int) -> datetime:
    """返回 n 个交易日前的日期 (简易版: 跳过周末)。"""
    dt = datetime.now()
    count = 0
    while count < n:
        dt -= timedelta(days=1)
        if dt.weekday() < 5:  # Mon-Fri
            count += 1
    return dt


def _check_pool_integrity() -> CheckResult:
    """检查池完整性: universe.json 中股票数量 vs settings.POOL_SIZE_RANGE。

    临时闸门（Stop G 阶段 2 删除，届时由 Extended 覆盖率检查取代 Core 分母语义）。
    """
    symbols = _load_universe_symbols()
    count = len(symbols)
    low, high = POOL_SIZE_RANGE

    if count == 0:
        return CheckResult("池完整性", "FAIL", "股票池为空")
    elif count < low:
        return CheckResult("池完整性", "FAIL", f"股票池仅 {count} 只 (<{low})")
    elif count > high:
        return CheckResult("池完整性", "FAIL", f"股票池 {count} 只 (>{high}, 异常)")
    else:
        return CheckResult("池完整性", "PASS", f"股票池 {count} 只")



def _check_fundamental_coverage(symbols: List[str]) -> CheckResult:
    """检查基本面覆盖率: JSON 条目数 vs 池数量。"""
    if not symbols:
        return CheckResult("基本面覆盖率", "FAIL", "无股票池数据")

    if not FUNDAMENTAL_DIR.exists():
        return CheckResult("基本面覆盖率", "FAIL", "基本面目录不存在")

    # 以 profiles.json 为准
    profiles_file = FUNDAMENTAL_DIR / "profiles.json"
    if not profiles_file.exists():
        return CheckResult("基本面覆盖率", "FAIL", "profiles.json 不存在")

    try:
        with open(profiles_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        profile_symbols = {k for k in data if k != "_meta"}
    except (json.JSONDecodeError, IOError):
        return CheckResult("基本面覆盖率", "FAIL", "profiles.json 读取失败")

    covered = sum(1 for s in symbols if s in profile_symbols)
    ratio = covered / len(symbols)

    if ratio >= 0.95:
        return CheckResult("基本面覆盖率", "PASS", f"{covered}/{len(symbols)} ({ratio:.0%})")
    elif ratio >= 0.80:
        return CheckResult("基本面覆盖率", "WARN", f"{covered}/{len(symbols)} ({ratio:.0%})")
    else:
        return CheckResult("基本面覆盖率", "FAIL", f"{covered}/{len(symbols)} ({ratio:.0%})")



def _check_fundamental_freshness() -> CheckResult:
    """检查基本面新鲜度: _meta.updated_at。"""
    profiles_file = FUNDAMENTAL_DIR / "profiles.json"
    if not profiles_file.exists():
        return CheckResult("基本面新鲜度", "FAIL", "profiles.json 不存在")

    try:
        with open(profiles_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        meta = data.get("_meta", {})
        updated_at = meta.get("updated_at")
    except (json.JSONDecodeError, IOError):
        return CheckResult("基本面新鲜度", "FAIL", "profiles.json 读取失败")

    if not updated_at:
        return CheckResult("基本面新鲜度", "WARN", "无 _meta.updated_at 时间戳")

    try:
        update_time = datetime.strptime(updated_at, "%Y-%m-%d %H:%M:%S")
        age_days = (datetime.now() - update_time).days
    except ValueError:
        return CheckResult("基本面新鲜度", "WARN", f"无法解析时间: {updated_at}")

    if age_days <= 14:
        return CheckResult("基本面新鲜度", "PASS", f"更新于 {updated_at} ({age_days} 天前)")
    elif age_days <= 30:
        return CheckResult("基本面新鲜度", "WARN", f"更新于 {updated_at} ({age_days} 天前)")
    else:
        return CheckResult("基本面新鲜度", "FAIL", f"更新于 {updated_at} ({age_days} 天前)")


def _check_pool_freshness() -> CheckResult:
    """检查池新鲜度: universe.json 的 mtime。"""
    if not UNIVERSE_FILE.exists():
        return CheckResult("池新鲜度", "FAIL", "universe.json 不存在")

    mtime = datetime.fromtimestamp(UNIVERSE_FILE.stat().st_mtime)
    age_days = (datetime.now() - mtime).days

    if age_days <= 10:
        return CheckResult("池新鲜度", "PASS",
                           f"更新于 {mtime.strftime('%Y-%m-%d')} ({age_days} 天前)")
    elif age_days <= 20:
        return CheckResult("池新鲜度", "WARN",
                           f"更新于 {mtime.strftime('%Y-%m-%d')} ({age_days} 天前)")
    else:
        return CheckResult("池新鲜度", "FAIL",
                           f"更新于 {mtime.strftime('%Y-%m-%d')} ({age_days} 天前)")


def _check_company_db() -> CheckResult:
    """检查 company.db 存在 + 可读 + 表结构完整。"""
    if not COMPANY_DB.exists():
        return CheckResult("company.db", "FAIL", "数据库文件不存在")

    try:
        conn = sqlite3.connect(str(COMPANY_DB))
        cursor = conn.cursor()

        # 检查关键表是否存在
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {row[0] for row in cursor.fetchall()}
        conn.close()

        expected = {"companies"}  # 至少有 companies 表
        missing = expected - tables
        if missing:
            return CheckResult("company.db", "FAIL", f"缺少表: {missing}")

        return CheckResult("company.db", "PASS", f"正常, {len(tables)} 个表")

    except sqlite3.DatabaseError as e:
        return CheckResult("company.db", "FAIL", f"数据库损坏: {e}")



def _check_market_db() -> CheckResult:
    """检查 market.db 存在 + 8 个数据表齐全。"""
    if not MARKET_DB.exists():
        return CheckResult("market.db", "FAIL", "数据库文件不存在")

    try:
        conn = sqlite3.connect(str(MARKET_DB))
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {row[0] for row in cursor.fetchall()}
        conn.close()

        missing = MARKET_DB_EXPECTED_TABLES - tables
        if missing:
            return CheckResult("market.db", "FAIL",
                               f"缺少 {len(missing)} 个表: {sorted(missing)}")

        return CheckResult("market.db", "PASS",
                           f"正常, {len(tables)} 个表")

    except sqlite3.DatabaseError as e:
        return CheckResult("market.db", "FAIL", f"数据库损坏: {e}")


def _check_mdb_price_coverage(symbols: List[str]) -> CheckResult:
    """检查 market.db daily_price 覆盖率 vs 股票池。"""
    if not symbols:
        return CheckResult("mdb价格覆盖率", "FAIL", "无股票池数据")

    if not MARKET_DB.exists():
        return CheckResult("mdb价格覆盖率", "FAIL", "market.db 不存在")

    try:
        conn = sqlite3.connect(str(MARKET_DB))
        cursor = conn.cursor()
        cursor.execute("SELECT DISTINCT symbol FROM daily_price")
        db_symbols = {row[0] for row in cursor.fetchall()}
        conn.close()
    except sqlite3.DatabaseError as e:
        return CheckResult("mdb价格覆盖率", "FAIL", f"查询失败: {e}")

    covered = sum(1 for s in symbols if s in db_symbols)
    ratio = covered / len(symbols)

    if ratio >= 0.95:
        return CheckResult("mdb价格覆盖率", "PASS",
                           f"{covered}/{len(symbols)} ({ratio:.0%})")
    elif ratio >= 0.80:
        missing = [s for s in symbols if s not in db_symbols][:10]
        return CheckResult("mdb价格覆盖率", "WARN",
                           f"{covered}/{len(symbols)} ({ratio:.0%}), 缺失: {missing}")
    else:
        return CheckResult("mdb价格覆盖率", "FAIL",
                           f"{covered}/{len(symbols)} ({ratio:.0%})")


def _check_mdb_price_freshness() -> CheckResult:
    """检查 market.db daily_price 新鲜度: 最新日期距今交易日。"""
    if not MARKET_DB.exists():
        return CheckResult("mdb价格新鲜度", "FAIL", "market.db 不存在")

    try:
        conn = sqlite3.connect(str(MARKET_DB))
        cursor = conn.cursor()
        cursor.execute("SELECT MAX(date) FROM daily_price")
        row = cursor.fetchone()
        conn.close()
    except sqlite3.DatabaseError as e:
        return CheckResult("mdb价格新鲜度", "FAIL", f"查询失败: {e}")

    if not row or not row[0]:
        return CheckResult("mdb价格新鲜度", "FAIL", "daily_price 无数据")

    date_str = row[0]
    try:
        latest_date = datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        return CheckResult("mdb价格新鲜度", "WARN", f"无法解析日期: {date_str}")

    now = datetime.now()
    calendar_days = (now - latest_date).days
    weeks = calendar_days // 7
    trading_days = calendar_days - (weeks * 2)

    if trading_days <= 3:
        return CheckResult("mdb价格新鲜度", "PASS",
                           f"最新: {date_str}, ~{trading_days} 交易日前")
    elif trading_days <= 7:
        return CheckResult("mdb价格新鲜度", "WARN",
                           f"最新: {date_str}, ~{trading_days} 交易日前")
    else:
        return CheckResult("mdb价格新鲜度", "FAIL",
                           f"最新: {date_str}, ~{trading_days} 交易日前")


def _check_mdb_fundamental_coverage(symbols: List[str]) -> CheckResult:
    """检查 market.db income_quarterly 覆盖率 vs 股票池。"""
    if not symbols:
        return CheckResult("mdb基本面覆盖率", "FAIL", "无股票池数据")

    if not MARKET_DB.exists():
        return CheckResult("mdb基本面覆盖率", "FAIL", "market.db 不存在")

    try:
        conn = sqlite3.connect(str(MARKET_DB))
        cursor = conn.cursor()
        cursor.execute("SELECT DISTINCT symbol FROM income_quarterly")
        db_symbols = {row[0] for row in cursor.fetchall()}
        conn.close()
    except sqlite3.DatabaseError as e:
        return CheckResult("mdb基本面覆盖率", "FAIL", f"查询失败: {e}")

    covered = sum(1 for s in symbols if s in db_symbols)
    ratio = covered / len(symbols)

    if ratio >= 0.95:
        return CheckResult("mdb基本面覆盖率", "PASS",
                           f"{covered}/{len(symbols)} ({ratio:.0%})")
    elif ratio >= 0.80:
        return CheckResult("mdb基本面覆盖率", "WARN",
                           f"{covered}/{len(symbols)} ({ratio:.0%})")
    else:
        return CheckResult("mdb基本面覆盖率", "FAIL",
                           f"{covered}/{len(symbols)} ({ratio:.0%})")


def _check_mdb_iv_coverage(symbols: List[str]) -> CheckResult:
    """检查 market.db iv_daily 覆盖率 vs 股票池。"""
    if not symbols:
        return CheckResult("mdb IV覆盖率", "FAIL", "无股票池数据")

    if not MARKET_DB.exists():
        return CheckResult("mdb IV覆盖率", "FAIL", "market.db 不存在")

    try:
        conn = sqlite3.connect(str(MARKET_DB))
        cursor = conn.cursor()
        cursor.execute("SELECT DISTINCT symbol FROM iv_daily")
        db_symbols = {row[0] for row in cursor.fetchall()}
        conn.close()
    except sqlite3.DatabaseError as e:
        return CheckResult("mdb IV覆盖率", "FAIL", f"查询失败: {e}")

    covered = sum(1 for s in symbols if s in db_symbols)
    ratio = covered / len(symbols)

    if ratio >= 0.50:
        return CheckResult("mdb IV覆盖率", "PASS",
                           f"{covered}/{len(symbols)} ({ratio:.0%})")
    elif ratio >= 0.30:
        return CheckResult("mdb IV覆盖率", "WARN",
                           f"{covered}/{len(symbols)} ({ratio:.0%})")
    else:
        return CheckResult("mdb IV覆盖率", "FAIL",
                           f"{covered}/{len(symbols)} ({ratio:.0%})")


def _check_mdb_iv_freshness() -> CheckResult:
    """检查 market.db iv_daily 新鲜度: 最新日期距今交易日。"""
    if not MARKET_DB.exists():
        return CheckResult("mdb IV新鲜度", "FAIL", "market.db 不存在")

    try:
        conn = sqlite3.connect(str(MARKET_DB))
        cursor = conn.cursor()
        cursor.execute("SELECT MAX(date) FROM iv_daily")
        row = cursor.fetchone()
        conn.close()
    except sqlite3.DatabaseError as e:
        return CheckResult("mdb IV新鲜度", "FAIL", f"查询失败: {e}")

    if not row or not row[0]:
        return CheckResult("mdb IV新鲜度", "FAIL", "iv_daily 无数据")

    date_str = row[0]
    try:
        latest_date = datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        return CheckResult("mdb IV新鲜度", "WARN", f"无法解析日期: {date_str}")

    now = datetime.now()
    calendar_days = (now - latest_date).days
    weeks = calendar_days // 7
    trading_days = calendar_days - (weeks * 2)

    if trading_days <= 3:
        return CheckResult("mdb IV新鲜度", "PASS",
                           f"最新: {date_str}, ~{trading_days} 交易日前")
    elif trading_days <= 7:
        return CheckResult("mdb IV新鲜度", "WARN",
                           f"最新: {date_str}, ~{trading_days} 交易日前")
    else:
        return CheckResult("mdb IV新鲜度", "FAIL",
                           f"最新: {date_str}, ~{trading_days} 交易日前")


def _check_extended_coverage() -> CheckResult:
    """检查 Extended Primary Universe 三表覆盖率 (R3-P1-1)。

    分母 = current_base_universe()（当前 active Extended membership ∩ SM eligible，
    不含历史/退市身份），与 Core 分母（universe.json 股票池）是两条独立的检查线，
    Core 分母的检查全部保留（Stop G 阶段 2 才删）。

    SM/membership 尚未 bootstrap 时 current_base_universe() fail-loud 抛
    RuntimeError（消息含 "bootstrap"）——此处捕获转 WARN，绝不向上抛异常，
    因为健康检查必须能在部署后、bootstrap 运行前跑通。

    settings.EXTENDED_COVERAGE_ENFORCE=False（初始值）时低于阈值只 WARN，不 FAIL，
    防止生产回填完成前触发验收 gate 的假失败；Stop F 后翻 True 恢复 FAIL 熔断。
    """
    try:
        symbols = current_base_universe()
    except RuntimeError as e:
        return CheckResult("扩展覆盖率", "WARN", str(e))

    if not symbols:
        return CheckResult("扩展覆盖率", "WARN",
                           "current_base_universe 返回空集 — 需先运行 bootstrap")

    under_threshold_status = "FAIL" if EXTENDED_COVERAGE_ENFORCE else "WARN"

    if not MARKET_DB.exists():
        return CheckResult("扩展覆盖率", under_threshold_status, "market.db 不存在")

    try:
        conn = sqlite3.connect(str(MARKET_DB))
        cursor = conn.cursor()
        covered = set(symbols)
        for table in EXTENDED_COVERAGE_TABLES:
            cursor.execute(f"SELECT DISTINCT symbol FROM {table}")
            covered &= {row[0] for row in cursor.fetchall()}
        conn.close()
    except sqlite3.DatabaseError as e:
        return CheckResult("扩展覆盖率", under_threshold_status, f"查询失败: {e}")

    total = len(symbols)
    ratio = len(covered) / total
    detail = f"{len(covered)}/{total} ({ratio:.0%}, 三表齐全)"

    if ratio >= 0.95:
        return CheckResult("扩展覆盖率", "PASS", detail)
    elif ratio >= 0.80:
        return CheckResult("扩展覆盖率", "WARN", detail)
    else:
        return CheckResult("扩展覆盖率", under_threshold_status, detail)


def _check_theme_baskets() -> CheckResult:
    """检查主题篮子五表：表齐全、同步心跳 ≤14 天、主池全部已分类、篮子成员数达标。

    只读短连接（mode=ro），不调用 current_base_universe() / get_store()。
    结果只有 PASS / WARN：本地未拉取主题表、数据库损坏等都转 WARN，绝不抛异常。
    """
    name = "主题篮子"
    if not MARKET_DB.exists():
        return CheckResult(name, "WARN", "market.db 不存在")
    uri = Path(MARKET_DB).resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            return _theme_baskets_result(conn)
    except (sqlite3.DatabaseError, OSError) as e:
        return CheckResult(name, "WARN", f"查询失败: {e}")


def _theme_baskets_result(conn: sqlite3.Connection) -> CheckResult:
    name = "主题篮子"
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    missing = [t for t in THEME_TABLES if t not in tables]
    if missing:
        return CheckResult(name, "WARN", f"主题表未建: {missing}")
    n_baskets = conn.execute("SELECT COUNT(*) FROM theme_baskets").fetchone()[0]
    n_stocks = conn.execute("SELECT COUNT(*) FROM stock_themes").fetchone()[0]
    if n_baskets == 0 or n_stocks == 0:
        return CheckResult(name, "WARN", f"主题表为空 (篮子 {n_baskets}, 股票 {n_stocks})")

    problems = []
    last = conn.execute("SELECT MAX(applied_at) FROM theme_sync_commits").fetchone()[0]
    sync_note = "无同步心跳"
    if not last:
        problems.append(sync_note)
    else:
        try:
            applied = datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            age_days = (datetime.now(timezone.utc) - applied).days
            sync_note = f"最近同步 {last} ({age_days} 天前)"
            if age_days > THEME_SYNC_STALE_DAYS:
                problems.append(f"同步心跳超 {THEME_SYNC_STALE_DAYS} 天: {sync_note}")
        except (TypeError, ValueError):
            problems.append(f"无法解析同步心跳时间: {last!r}")

    if "extended_membership" not in tables or "security_master" not in tables:
        problems.append("主池表未就绪 (extended_membership/security_master)")
    else:
        gap = [row[0] for row in conn.execute(
            """SELECT DISTINCT m.symbol FROM extended_membership m
               JOIN security_master s ON s.symbol = m.symbol
               WHERE m.effective_to IS NULL AND s.eligible = 1
                 AND NOT EXISTS (SELECT 1 FROM stock_themes t WHERE t.symbol = m.symbol)
               ORDER BY m.symbol""")]
        if gap:
            problems.append(f"主池 {len(gap)} 只未分类: {gap[:10]}")

        # 成员数采用统一活跃口径（在活跃主池内，或曾入主池且当前 eligible=1 且近 10 日市值 ≥ $10B）
        from terminal.theme_baskets import active_us_member_sql

        max_hmc = None
        if "historical_market_cap" in tables:
            row = conn.execute("SELECT MAX(date) FROM historical_market_cap").fetchone()
            max_hmc = row[0] if row and row[0] else None
        active = active_us_member_sql("s", has_hmc=bool(max_hmc), max_hmc_date=max_hmc)
        under = [f"{basket_id} {n}/{minimum}" for basket_id, minimum, n in conn.execute(
            f"""SELECT b.basket_id, b.min_active_members,
                      CASE b.tier
                        WHEN 'l1' THEN (SELECT COUNT(*) FROM stock_themes s
                                        WHERE s.l1_id = b.basket_id AND {active})
                        WHEN 'l2' THEN (SELECT COUNT(*) FROM stock_themes s
                                        WHERE s.l2_id = b.basket_id AND {active})
                        ELSE (SELECT COUNT(*) FROM stock_cross_themes x
                              JOIN stock_themes s ON s.symbol = x.symbol
                              WHERE x.theme_id = b.basket_id AND {active})
                      END
               FROM theme_baskets b
               WHERE b.is_active = 1 AND b.tier IN ('l1', 'l2', 'cross')
               ORDER BY b.sort_order, b.basket_id""") if n < minimum]
        if under:
            problems.append(f"{len(under)} 个篮子成员不足: {under[:10]}")

    if problems:
        return CheckResult(name, "WARN", "; ".join(problems))
    return CheckResult(name, "PASS", f"{n_baskets} 个篮子, {n_stocks} 只已分类, {sync_note}")


def health_check(verbose: bool = False) -> HealthReport:
    """
    一站式数据健康检查。

    Returns:
        HealthReport with level (PASS/WARN/FAIL) and list of CheckResult
    """
    report = HealthReport()
    symbols = _load_universe_symbols()

    report.add(_check_pool_integrity())
    report.add(_check_fundamental_coverage(symbols))
    report.add(_check_fundamental_freshness())
    report.add(_check_pool_freshness())
    report.add(_check_company_db())

    # market.db 检查
    report.add(_check_market_db())
    report.add(_check_mdb_price_coverage(symbols))
    report.add(_check_mdb_price_freshness())
    report.add(_check_mdb_fundamental_coverage(symbols))
    report.add(_check_mdb_iv_coverage(symbols))
    report.add(_check_mdb_iv_freshness())
    report.add(_check_extended_coverage())
    report.add(_check_theme_baskets())

    if verbose:
        print(report.summary())

    return report


if __name__ == "__main__":
    r = health_check(verbose=True)
    sys.exit(0 if r.level != "FAIL" else 1)

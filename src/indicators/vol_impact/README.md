# Vol + RVOL 量价冲击融合指标（v1.0）

Vol Impact 把成交额相对量能（`RV`）、波动率标准化振幅（`Amp`）、实体占比（`BER`）与平方根量价冲击（`I_gross` / `I_net`）合并到一套零前视因果计算引擎中，用 4 类互斥量价画像描述单根 K 线的量价结构。

- Python 实现：`src/indicators/vol_impact/__init__.py`（仅依赖 `math` + `numpy`，零 I/O，零 pandas，兼容 Python 3.10）
- TradingView 实现：同目录 `vol_impact_v1.pine`（Pine v6，主图底部叠加 `overlay=true, scale=scale.none`）
- 双端一致性：测试用独立纯 `math` 标量参考逐根翻译 `.pine`，与 Python 输出逐根对拍（浮点容差 `1e-12`，整数/布尔逐位相等）；TradingView 官方 Pine v6 引擎实跑 `BTCUSDT` / `META` 闭合 K 线双端误差为 0。

## 1. 核心公式与零前视因果顺序

```
OHLCV ──> 波动率尺子 σ（25 根半衰期 EWMA，equity=Yang-Zhang / crypto=Garman-Klass）
           │  当根基线 σ_base = σ[t−1]（零前视）
           │
           ├──> 成交额 dv = close × volume；滚动窗口中位数 dv_base = median(dv_buf)
           ├──> 相对量能 RV = dv / dv_base
           ├──> 振幅 amp_sigma = (ln H − ln L) / σ_base
           ├──> 实体 body_sigma = min(amp_sigma, |ln C − ln O| / σ_base)
           ├──> 实体率 BER = body_sigma / amp_sigma（amp_sigma == 0 时为 0）
           ├──> 隔夜跳空 gap_sigma = |ln O − ln C[t−1]| / σ_base（仅 equity；crypto 恒 0）
           ├──> 毛冲击 I_gross = amp_sigma / sqrt(max(RV, 0.25))
           ├──> 净冲击 I_net = I_gross × BER
           └──> 净冲击分位 inet_pct = 100 × (n_lt + 0.5 × n_eq) / len(inet_buf)
                 （比较容差 CMP_EPS = 1e-12，与 Python 及纯标量参考逐根严格对齐；判定全部完成后才推入 dv_buf / inet_buf）
```

### 1.1 三层门控（状态机保护）

1. **预热门控 (`warm`)**：要求 `len(dv_buf) == lookback` 且 `sigma_base` 有限且 `> STD_EPS (1e-9)`。预热期内仅 `sigma`、`sigma_base`、`dv`、`is_up` 有定义，其余浮点为 `NaN`，受控布尔全 `False`，`profile = 0`。
2. **流动性/停牌门控 (`live`)**：要求 `dv_base > STD_EPS`。若历史窗口超半数为零成交导致中位数退化，当根 `warm = True`、`live = False`，`rv / i_gross / i_net / inet_pct` 为 `NaN`，分类全关；队列仍照常滚动，复牌后自动恢复。
3. **当根成交门控 (`has_trade`)**：要求 `rv > VOL_FLOOR (1e-12)`。单根停牌或零量时，`rv` 与 `overnight_gap` 照常记录，`i_gross / i_net / inet_pct` 为 `NaN`，不写入 `inet_buf`，不污染历史分位。

### 1.2 四类互斥量价画像（仅 `warm & live & has_trade` 时判定）

设 `body_drive = amp_wide × ber_high`（默认 `1.8 × 0.60 = 1.08σ`），`high_vol = (rv >= rv_high)`，`has_swing = (amp_sigma >= amp_wide) or (body_sigma >= body_drive)`：

| 编号 | 布尔字段 | 条件 | 客观含义 | Pine 标签与配色 |
|------|----------|------|----------|-----------------|
| `1` | `profile_1` | `high_vol` 且 `has_swing` 且 `ber >= ber_high` 且 `i_net >= 0.70` | 放量宽幅且高实体高净冲击（一致推动） | `①一致`（阳 `#059669` / 阴 `#dc2626`） |
| `2` | `profile_2` | `high_vol` 且 `has_swing` 且 `not profile_1` | 放量宽幅但实体率或净冲击不足（宽幅分歧） | `②分歧`（琥珀橙 `#d97706`） |
| `3` | `profile_3` | `high_vol` 且 `not has_swing` 且 (`body_sigma <= 0.50` 或 `overnight_gap`) | 放量窄幅停滞或隔夜大跳空换手（`gap_turnover = profile_3 & overnight_gap`） | `③跳空` `#2563eb` / `③窄幅` `#7c3aed` |
| `4` | `profile_4` | `not high_vol` 且 `body_sigma >= body_drive` 且 `ber >= ber_high` | 非高量下走出强实体高实体率推进（非高量轻推） | `④轻推`（阳 `#0284c7` / 阴 `#be185d`） |
| `0` | — | 其余情形（含常规放量） | `profile == 0 & high_vol` 仍保留高饱和绿/红柱与圆点；低量常态使用 75% 透明浅色 | 无文字标签 |

## 2. 参数与返回契约

### 2.1 参数对照

| Python 参数 | Pine 输入 | 默认值 | 校验 / 说明 |
|-------------|-----------|--------|-------------|
| `market` | `volMode`（Auto 按 `syminfo.type`） | 必填 | `"equity"`（Yang-Zhang，含隔夜跳空）或 `"crypto"`（Garman-Klass，24h 无跳空） |
| `lookback` | `lookback` | `120` | 整数 `>= 20`，成交额中位数与 `i_net` 分位窗口 |
| `half_life` | `halfLife` | `25.0` | 有限实数 `> 0`，且 EWMA `alpha > 0` |
| `rv_high` | `rvHigh` | `1.8` | 有限实数 `> 1.0`，放量倍数门槛 |
| `amp_wide` | `ampWide` | `1.8` | 有限实数 `> 0.50`，宽幅振幅门槛（σ） |
| `ber_high` | `berHigh` | `0.60` | 有限实数 `(0, 1]`，且须满足 `amp_wide × ber_high > 0.50` |

所有非法输入（非一维、长度不等、空序列、价格非有限或 `<= 0`、`high < low`、成交量非有限或 `< 0`、`bool` 充当数值、越界参数）均抛 `ValueError`；允许 `open`/`close` 微幅越出 `[low, high]`（`body_sigma` 自动钳位至 `amp_sigma`，保证 `ber <= 1.0`）。

### 2.2 返回字典（共 23 键，等长 1D 数组）

- `np.float64` (12)：`sigma`, `sigma_base`, `dv`, `dv_base`, `rv`, `amp_sigma`, `ber`, `body_sigma`, `gap_sigma`, `i_gross`, `i_net`, `inet_pct`
- `np.int64` (1)：`profile`（取值 `0..4`）
- `np.bool_` (10)：`warm`, `live`, `is_up`, `high_vol`, `overnight_gap`, `gap_turnover`, `profile_1`, `profile_2`, `profile_3`, `profile_4`

## 3. TradingView 安装、防压扁机制与警报

1. 打开 TradingView Pine Editor，粘贴 `vol_impact_v1.pine` 全部内容并添加到主图。
2. **阈值线防压扁机制**：底部量柱高度天花板 `ceilBase` 仅取 `max(volume, volMa)`，不纳入 `threshVol`；当 `threshVol > ceilBase × 1.35` 时折线自动断开（`plot.style_linebr`），原始 `threshVol` 与全部无量纲序列仍在状态栏与数据窗口完整可见。
3. **警报设置**：内置 5 条 `alertcondition` 均已带 `barstate.isconfirmed` 收盘门控（对应①一致、②分歧、③窄幅、③跳空、④轻推）。在 TradingView 创建警报时，请将 `Trigger` 从默认的 `Once only` 改为 `Once Per Bar Close`，确保每根确认收盘后仅触发一次并与 Python 口径一致。
4. 面板仅在 `barstate.islast` 绘制，TradingView 可能提示黄色 `Caution`，不影响历史计算与警报。

## 4. Python 调用示例

```python
from src.indicators import compute_vol_impact

out = compute_vol_impact(opens, highs, lows, closes, volumes, market="equity")
last = -1
if out["live"][last]:
    print(
        f"profile={out['profile'][last]} rv={out['rv'][last]:.2f}x "
        f"amp={out['amp_sigma'][last]:.2f}s ber={out['ber'][last]:.2f} "
        f"i_net={out['i_net'][last]:.2f} pct={out['inet_pct'][last]:.1f}"
    )
```

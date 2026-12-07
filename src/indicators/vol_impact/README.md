# Vol + RVOL 量价冲击融合指标（v1.1）

v1.1 完整保留原版 `Vol + RVOL 放量融合版`（`OWE-22`）的全部参数、红绿放量配色、放量阈值线与柱顶标准差数字（如 `6.1σ`），并叠加**零前视两年「单位波动耗资分位 `Pxx`」**（美股默认 `504` 根交易日 / 加密默认 `730` 根自然日，可手调），在放量柱顶**上下双行居中**输出（上行 `6.1σ`，下行 `Pxx`）。

- **方向定义（直观易记）**：
  - **分位数越高（如 `P90 ~ P99`）= 推动 1 单位净涨跌幅烧掉的美元极多 = 越「分歧」**（多空激烈互砍、挂单墙极厚，砸大钱也推不动净涨跌）；
  - **分位数越低（如 `P01 ~ P15`）= 推动 1 单位净涨跌幅花的美元极少 = 越「一致」**（对手盘真空，一点钱就拉飞或砸穿）。
- Python 实现：`src/indicators/vol_impact/__init__.py`（仅依赖 `math` + `numpy`，零 I/O，零 pandas，兼容 Python 3.10）
- TradingView 实现：同目录 `vol_impact_v1.pine`（Pine v6，主图底部 22% 叠加 `overlay=true, scale=scale.none`）

## 1. 核心计算逻辑与三个回看窗口（全部只取截至上一根收盘 K 线）

1. **RVOL 标准差异动检测（原版 `rvol_len = 50` 根不变）**：
   - 取前 50 根成交量均值 `vol_mean` 与总体标准差 `vol_std`；
   - `rvol = volume / vol_mean`，`z_score = (volume - vol_mean) / vol_std`；
   - 默认按 `标准差 (均值 + 2.0σ)` 判定放量异动 `is_spike`。
2. **去市值/股价膨胀的相对成交额与相对净涨跌（零前视基准）**：
   - **相对成交额倍数 `rv_dv`**：`今日美元成交额 dv ÷ 过去 120 根美元成交额中位数 dv_base`；
   - **相对净涨跌倍数 `rel_move`**：`(|收盘 - 开盘| / 开盘) ÷ 近期日常波动率 sigma_base`（`sigma_base` 为半衰期 25 根 EWMA：美股 Yang-Zhang / 加密 Garman-Klass，取上一根收盘值）。
3. **单位波动耗资比与两年历史分位（`pct_lookback`：美股自动 `504` 根 / 加密自动 `730` 根）**：
   - **`impact_cost = rv_dv / max(rel_move, 0.05)`**（即：推动 1 倍日常净涨跌，花了平时几倍的美元成交额；`0.05` 托底防止十字星 `Close == Open` 除以 0，同时让巨量十字星排进 `P99` 强分歧，而低量十字星不会挤占高分位）；
   - **两年分位 `impact_pct`**：将当根 `impact_cost` 放入过去最多 `pct_lookback` 根有效 K 线中排百分位（满 20 根起算）。

## 2. 返回字典契约（共 19 键）

- `np.float64` (15)：`vol_mean`, `vol_std`, `rvol`, `z_score`, `thresh_vol`, `sigma`, `sigma_base`, `dv`, `dv_base`, `rv_dv`, `amp_sigma`, `rel_move`, `ber`, `impact_cost`, `impact_pct`
- `np.bool_` (4)：`warm`, `live`, `is_up`, `is_spike`

## 3. Python 调用示例

```python
from src.indicators import compute_vol_impact

out = compute_vol_impact(opens, highs, lows, closes, volumes, market="equity")
print(out["z_score"][-1], out["impact_pct"][-1])
```

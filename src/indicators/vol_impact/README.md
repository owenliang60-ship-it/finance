# 冲击耗资分位（分歧 ↔ 一致）独立副图指标（v1.2）

与主图底部的 `Vol + RVOL` 完全解耦，独占一个 `0 ~ 100` 副图（`overlay=false`），以 **`50` 为中轴双向画柱**，专门衡量当根 K 线**推动 1 单位净涨跌幅需要烧掉平时几倍的美元成交额**在过去两年中的极端位置。

- **一眼读图规则（以 `50` 为中轴）**：
  - **柱子向上冲破 `85`（`P85 ~ P100`，琥珀橙）= 强「分歧」**：烧掉极多美元却推不动收盘净涨跌（多空激烈互砍、挂单墙吸收）；
  - **柱子向下探破 `15`（`P0 ~ P15`，阳绿/阴红）= 强「一致」**：只花很少美元就推出大涨跌（对手盘真空、单边顺畅推进）；
  - **缩量自动淡化（默认开启）**：当根成交额低于过去 120 根日常中位数（`rv_dv < 1.0x`）的冷清 K 线自动半透明淡化，只让真金白银活跃 K 线的极端分歧与一致高亮跳出来。

## 1. 核心公式与回看周期（全部严格零前视，只取截至上一根收盘）

1. **相对日常成交额倍数 `rv_dv`**（120 根窗口）：
   `rv_dv = 今日美元成交额 dv ÷ 过去 120 根美元成交额中位数 dv_base`
2. **相对日常波动的净涨跌倍数 `rel_move`**（25 根半衰期 EWMA 波动率 `sigma_base`）：
   `rel_move = (|收盘 - 开盘| / 开盘) ÷ sigma_base`（美股用 Yang-Zhang，加密用 Garman-Klass 24h）
3. **单位波动耗资比与两年分位 `impact_pct`**（美股自动 `504` 根 / 加密自动 `730` 根，可手调）：
   `impact_cost = rv_dv ÷ max(rel_move, 0.05)` → 放入过去最多两年有效 K 线中排 `0 ~ 100` 百分位（满 20 根起算）。

## 2. Python 返回字典契约（共 16 键）

- `np.float64` (10)：`sigma`, `sigma_base`, `dv`, `dv_base`, `rv_dv`, `amp_sigma`, `rel_move`, `ber`, `impact_cost`, `impact_pct`
- `np.bool_` (6)：`warm`, `live`, `is_up`, `is_active`, `high_disagreement`, `high_consensus`

```python
from src.indicators import compute_vol_impact

out = compute_vol_impact(opens, highs, lows, closes, volumes, market="equity")
print(out["impact_pct"][-1], out["high_disagreement"][-1], out["high_consensus"][-1])
```

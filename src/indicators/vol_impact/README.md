# Vol + RVOL 量价冲击融合指标（v1.1）

v1.1 完整保留原版 `Vol + RVOL 放量融合版`（`OWE-22`）的全部参数、红绿放量配色、放量阈值线与柱顶标准差数字（如 `6.1σ`），取消离散五类标签，直接叠加**零前视两年净冲击历史分位数 `Pxx`**（美股默认 `504` 根交易日 / 加密默认 `730` 根自然日，可手调），在放量柱顶采用**上下双行窄排**输出（上行 `6.1σ`，下行 `P99`；分位越高代表越一致推动，分位越低代表越分歧换手）。

- Python 实现：`src/indicators/vol_impact/__init__.py`（仅依赖 `math` + `numpy`，零 I/O，零 pandas，兼容 Python 3.10）
- TradingView 实现：同目录 `vol_impact_v1.pine`（Pine v6，主图底部 22% 叠加 `overlay=true, scale=scale.none`）
- 双端一致性：独立纯 `math` 标量参考与 TradingView 官方 Pine v6 引擎实跑闭合 K 线双端误差为 `0`。

## 1. 核心计算逻辑与三个回看窗口（全部只取截至上一根收盘 K 线）

1. **RVOL 标准差异动检测（原版 `rvol_len = 50` 根不变）**：
   - 取前 50 根成交量均值 `vol_mean` 与总体标准差 `vol_std`；
   - `rvol = volume / vol_mean`，`z_score = (volume - vol_mean) / vol_std`；
   - 默认按 `标准差 (均值 + 2.0σ)` 判定放量异动 `is_spike`（可切换 `RVOL 倍数` 口径）。
2. **波动率标准化振幅与净实体（半衰期 `half_life = 25.0` 根 EWMA）**：
   - `equity` 用 Yang-Zhang（含隔夜跳空方差），`crypto` 用 Garman-Klass 24h；当根基准取 `sigma_base = sigma[t-1]`；
   - `amp_sigma = (ln H - ln L) / sigma_base`，`body_sigma = min(amp_sigma, |ln C - ln O| / sigma_base)`，`ber = body_sigma / amp_sigma`。
3. **平方根净冲击与两年历史分位（成交额中位数 `dv_lookback = 120` 根 + 分位池 `pct_lookback` 两年）**：
   - `rv_dv = dv / median(过去 120 根 dv)`，`rv_eff = max(rv_dv, 0.25)`；
   - `i_gross = amp_sigma / sqrt(rv_eff)`，`i_net = i_gross * ber = body_sigma / sqrt(rv_eff)`；
   - **两年分位 `inet_pct`**：将当根 `i_net` 放入过去最多 `pct_lookback` 根（`equity` 自动 `504` 根 / `crypto` 自动 `730` 根，满 20 根有效 K 线起算）中排百分位（`P90+` 为极端一致推动，`P15-` 为极端分歧拉锯）。

## 2. 参数与返回字典契约

| Python 参数 | Pine 输入 | 默认值 | 说明 |
|---|---|---|---|
| `market` | `volMode`（Auto 按 `syminfo.type`） | 必填 | `"equity"` 或 `"crypto"` |
| `rvol_len` | `rvolLen` | `50` | 整数 `>= 5`，原版成交量均值/标准差窗口 |
| `rvol_mode` | `mode` | `"std"` | `"std"`（均值 + Nσ）或 `"multiple"`（Vol / 均量） |
| `thresh_val` | `threshVal` | `2.0` | 实数 `> 0`，放量触发阈值（σ 或倍数） |
| `dv_lookback` | `dvLookback` | `120` | 整数 `>= 20`，成交额中位数窗口 |
| `pct_lookback` | `autoPctLen` / `pctLookbackInput` | `None`（自动 `504`/`730`） | `None` 按市场自动取两年（美股 `504` / 加密 `730`），或传整数 `>= 20` |
| `half_life` | `halfLife` | `25.0` | 实数 `> 0`，波动率尺子半衰期 |

返回字典共 **20 键**（等长 1D `ndarray`）：
- `np.float64` (16)：`vol_mean`, `vol_std`, `rvol`, `z_score`, `thresh_vol`, `sigma`, `sigma_base`, `dv`, `dv_base`, `rv_dv`, `amp_sigma`, `body_sigma`, `ber`, `i_gross`, `i_net`, `inet_pct`
- `np.bool_` (4)：`warm`, `live`, `is_up`, `is_spike`

## 3. Python 调用示例

```python
from src.indicators import compute_vol_impact

out = compute_vol_impact(opens, highs, lows, closes, volumes, market="equity")
print(out["z_score"][-1], out["inet_pct"][-1])
```

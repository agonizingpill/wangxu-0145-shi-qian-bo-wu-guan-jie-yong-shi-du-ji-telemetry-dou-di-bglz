# 业务操作路径

临江博物馆把便携湿度记录器借给展陈班组。值班员按出借区间和校对版本读取展柜特征，并据确认读数或保守兜底决定人工复核。

| 接续来源 | 操作 | 可核验结果 |
|---|---|---|
| 上游登记 | `display-cabinet` | `{"baseline": 51, "conservancy": "strict"}` |
| 上游登记 | `humidity-logger` | `{"format": "basis_points", "calibration": "RH-M-09/v2"}` |
| cabinets、loggers | `logger-loan` | `{"loan_state": "current", "first_at": 1796864400, "last_at": 1796950800}` |
| loans | `rh-contract` | `{"source_protocol": 2, "value_origin": "basis_points"}` |
| schemas、cabinets | `rh-roster` | `{"conservative_rh": 55, "route": "live_checked"}` |

先执行 `python3 -m app demo`。示例会在临时数据库内重放当前结果、传入脏输入、撤回源记录、重新读取下游结果。`fixtures/desk.json` 可作为真实输入格式示例。


`record-humidity-sample` 提交样本标识 `sample`、`roster`、`logger`、`cabinet`、`unit`、`value` 和带时区的 `observed_at`。协议 1/2/3 分别使用 `pct`、`bp`、`ppm`。读到 `fallback` 时查看 `reason` 并现场复核展柜。

## 两柜合订交接车

两台展柜共用一台湿度记录器、申请时段重叠时，先由 `book-cabinet-handover` 合订一趟交接车，再登记读数，否则重叠时刻的样本会按 `loan_mismatch` 退回两边。

- 早车（`trip: "early"`）赶上接手柜开封测湿，晚车（`trip: "late"`）等交出柜测完封盖；两趟车都在整秒后 800 毫秒到柜，`handover_at` 以纪元毫秒存储。
- 交柜前的读数归交出柜（giver），认领区间为 `[first_at, handover_at)`；交柜当刻起归接手柜（receiver），认领区间为 `[handover_at, last_at)`。交柜前 200 毫秒的读数不会错记到接手柜。
- 两张借单分别调用 `inspect-cabinet-handover` 都查到同一趟车；重复合订（含断线重试、交换提交顺序）返回既有车次，不另派车。
- 样本时刻升级到毫秒精度，`observed_at` 支持亚秒（如 `2026-12-10T10:00:00.600+08:00`），且必须带时区；不带时区仍按 `invalid_sample_time` 拒绝。

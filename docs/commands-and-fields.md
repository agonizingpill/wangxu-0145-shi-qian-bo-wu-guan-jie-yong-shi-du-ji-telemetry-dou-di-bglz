# 请求字段和参照关系

- `display-cabinet` 读取 room, material, floor_rh, ceil_rh, isolated，关联 无外部记录。示例请求 `{"ref": "cabinet-jade", "room": "临江一厅", "material": "漆木", "floor_rh": 45, "ceil_rh": 57, "isolated": true}`。
- `humidity-logger` 读取 serial, protocol, scale_bp, offset_bp，关联 无外部记录。示例请求 `{"ref": "logger-09", "serial": "RH-M-09", "protocol": 2, "scale_bp": 10000, "offset_bp": 50}`。
- `logger-loan` 读取 caretaker, start, stop, active，关联 cabinets, loggers。示例请求 `{"ref": "loan-jade", "caretaker": "临江藏品组", "start": "2026-12-10T09:00:00+08:00", "stop": "2026-12-11T09:00:00+08:00", "active": true, "cabinets": "cabinet-jade", "loggers": "logger-09"}`。
- `rh-contract` 读取 request_version, expiry_minutes, quorum，关联 loans。示例请求 `{"ref": "contract-jade", "request_version": 2, "expiry_minutes": 30, "quorum": 2, "loans": "loan-jade"}`。
- `rh-roster` 读取 reviewer, alternate_rh, max_disagreement_bp，关联 schemas, cabinets。示例请求 `{"ref": "preservation-jade", "reviewer": "古材组", "alternate_rh": 55, "max_disagreement_bp": 450, "schemas": "contract-jade", "cabinets": "cabinet-jade"}`。
- `book-cabinet-handover` 读取 ref, first_loan, second_loan, trip（`early` 或 `late`），关联两张共用同一台湿度计、申请时段重叠且指向不同展柜的有效借单。示例请求 `{"ref": "trip-jade-silk", "first_loan": "loan-jade", "second_loan": "loan-silk", "trip": "early"}`。交柜角色按借单起始时刻确定（先开口者为 giver），与提交顺序无关；交柜时刻取重叠窗内最早（早车）或最晚（晚车）的整秒后 800 毫秒槽位，结果字段含 `handover_at`（纪元毫秒）、`giver_loan`、`receiver_loan`、`overlap_start`、`overlap_end`。
- `inspect-cabinet-handover` 读取 loan，按任意一张借单认领其所属交接车，返回同一行及该单的 `claimed_role`（giver/receiver）。
- `list-cabinet-handover` 读取 after, limit，按 ref 游标分页列出交接车。

# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
目前可重放的写动作为 `submit-scout-ticket`：同一键重试返回原票，不重复记工时。
审计接口只返回动作、时间和输入摘要。

## 施工线株数与探路单

`check-tree-work-buffer` 的 `tree_count`（与 `match_count`）是沿途触及的**不同树号**
株数：同一树号出现在原图与抄图上、或在多个线段上擦到，都只算一株；同一坐标的不同
树号各算一株。`match_ids` 仍列出全部支撑用的施工圈记录行。把坐标、半径与路线等比例
放大后株数不变。空间包围盒索引只做预筛，精确距离仍以正式读模型为准。

探路单相关动作：

| 动作 | 作用 |
| --- | --- |
| `register-scout-network` | 登记单向路网、边的测线对齐与工时（按 network 幂等，改内容报 409） |
| `register-scout-regimes` | 登记每种水情下各路口牌色与封闭路段 |
| `describe-scout-network` | 回读路网与水情 |
| `open-scout-order` | 综合全部水情求确定性策略，返回人数/工时前沿与选定走法 |
| `read-scout-order` | 回读订单、策略、已交路票与图纸更正 |
| `submit-scout-ticket` | 班组走完一段交一张路票（可重放，见上） |
| `read-scout-ticket` | 凭单号回读当时路段、牌色与承诺的全程最慢工时 |
| `correct-scout-order` | 迟到图纸更正：已走路段按票占人，余路按新一代号重算并重订策略 |

`open-scout-order` 的 `frontier` 给出从零人起、每个手上限内能兑现的最少最慢工时
（无人可走时为 `null`）。传入 `people_limit` 与 `hours_limit` 时，能兼顾则按实际走法
开单；顾不过来时由服务按“先少加人、再少超时”选最省走法，并在 `selected` 写明
`extra_people` 与 `overtime_hours`。

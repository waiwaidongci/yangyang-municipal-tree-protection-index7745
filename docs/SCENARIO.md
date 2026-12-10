# 市政行道树根系保护多边形和施工通告的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`check-tree-perimeter-coverage` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-tree-protection-drawings` | `accepted`、`rejected` |
| 2 | `source-rejections` | `rejected` |
| 3 | `publish-tree-protection-index` | `generation`、`applied` |
| 4 | `check-tree-work-buffer` | `outcome`、`scope`、`generation` |
| 5 | `check-tree-perimeter-coverage` | `status`、`violations`、`generation` |
| 6 | `record-tree-work-query` | `outcome` |
| 7 | `open-repair-case` | `created` |
| 8 | `resolve-repair-case` | HTTP 409 |
| 9 | `stage-tree-protection-drawings` | `accepted`、`rejected` |
| 10 | `preview-source-correction` | `cleared_locations` |
| 11 | `publish-tree-protection-index` | `generation`、`applied` |
| 12 | `check-tree-perimeter-coverage` | `status`、`violations`、`generation` |
| 13 | `check-tree-work-buffer` | `outcome`、`scope`、`generation` |
| 14 | `replay-reading-trace` | `changed`、`outcome` |
| 15 | `resolve-repair-case` | `status`、`report` |
| 16 | `review-reading-trace` | `review_sequence` |

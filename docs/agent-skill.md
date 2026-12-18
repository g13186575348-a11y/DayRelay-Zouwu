# DayRelay·驺吾 — 快桥 agent CLI

现行操作层（不改配置）：`agent-client.sh ping|windows|shot|ps|click|type|uia|batch|term`
`winssh-fast.sh <cmd>|scp-get|scp-put`、`elems.sh list|click|find|idle`。

新增 Python 层 `dayrelay.py`（v2.0.0，百版推进 100 轮）：
- `python3 dayrelay.py --help` 帮助
- `python3 dayrelay.py status --json` 本地只读状态（监听/主连接/keepalive 日志/令牌权限，不 ping jy、不触发重建）
- `python3 dayrelay.py doctor` 人读诊断
- `python3 dayrelay.py catalog` 100 轮能力目录
- `python3 dayrelay.py batch-validate <file.json>` batch 校验+估时+摘要哈希

护栏（代码内建）：探活超时下限 25s、粘贴前键鼠空闲 ≥30s、微信 type 走 clipboard
且须先核聊天抬头、令牌不入日志（redact）、隧道重建让 keepalive 独占不抢、
batch 不埋令牌样式串、破坏性 ps 模式扫描。
测试：`python3 -m unittest test_dayrelay`（100 测）。

# DayRelay · 驺吾

跨机器桌面控制桥：目标 Windows 机器上常驻一个仅监听回环地址的代理，控制端经 SSH 隧道转发访问，一条请求完成截图、点击、打字、UI 自动化查询或批量操作。

## 核心功能
- 常驻代理（PowerShell，`agent/ChaiAgent.ps1`）：只绑 `127.0.0.1`，每请求校验本地令牌文件中的令牌
- 控制端客户端（bash，`client/agent-client.sh`）：复用常驻 SSH 主连接，单请求多步 batch 在目标机一次跑完
- 保活与隧道自愈（`client/keepalive.sh`）、快速 SSH/SCP 封装（`client/winssh-fast.sh`）
- Python 诊断层（`client/dayrelay.py`，v2.0.0）：探活分类、重试、批量校验、安全护栏、CLI（`--help` / `status --json` / `doctor`），附单元测试

## 安全说明
这是远程控制工具，只应部署在自己拥有并授权的机器上。代理不监听外网；令牌存放在目标机本地 `token.txt` 与控制端 `~/.ssh/` 下，均不入库。客户端脚本中的 `user@your-host` 为占位符，部署时替换为自己的 SSH 目标。

## 状态
进行中，已在作者自己的多台机器间日常使用。

## 构建/部署
无编译步骤：目标机以计划任务在交互会话启动 `ChaiAgent.ps1` 并生成随机 `token.txt`；控制端配置 SSH 公钥登录与令牌文件后运行 `client/agent-client.sh ping` 验证。

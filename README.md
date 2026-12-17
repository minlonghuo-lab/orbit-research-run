# Orbit Research Run

一个给 Codex 等 Agent 用的小 Skill：在你授权的 Linux 服务器上运行项目代码，让 Orbit「服务器 → 我的运行」自动找到本次任务、日志和产物。

把 [`orbit-research-run`](./orbit-research-run) 整个目录交给 Agent 读取，或放进该 Agent 的 Skills 目录。使用时可以说：

> 用 orbit-research-run 在我指定的服务器上运行这次参数扫描，让我能在 Orbit 看进度。

不需要 MCP，也不会自动获得服务器权限。只说“查看进度”不会启动、停止或重跑程序。目录格式见[运行协议](./orbit-research-run/references/run-directory.md)。

# Orbit 运行目录协议 v1

```text
~/Orbit-Runs/<project>/<run_id>/
  run.json
  status.json
  logs/run.log
  artifacts/
  summary.md       # 可选：结束后简述结果和产物入口
```

`project` 和 `run_id` 必须分别等于目录名；建议 ID 用 UTC 时间、任务短名、随机后缀，例如 `20260101T120000Z-sweep-a3f2`。目录和日志/产物路径不跟随符号链接，不用绝对路径、`..` 或临时共享目录代替。每次重跑可额外记录 `parent_run_id`。记录代码提交和脱敏参数可帮助复现，但不是发现条件。

## run.json：本轮固定说明

```json
{
  "schema_version": 1,
  "project": "parameter-sweep",
  "run_id": "20260101T120000Z-sweep-a3f2",
  "name": "参数扫描",
  "purpose": "比较少量参数组合的输出",
  "kind": "sweep",
  "created_at": "2026-01-01T12:00:00Z",
  "log_path": "logs/run.log",
  "artifact_dir": "artifacts"
}
```

## status.json：由运行器更新

```json
{
  "schema_version": 1,
  "run_id": "20260101T120000Z-sweep-a3f2",
  "state": "queued",
  "updated_at": "2026-01-01T12:00:00Z",
  "started_at": null,
  "finished_at": null,
  "exit_code": null
}
```

- 带时区的 ISO 8601；在同目录写临时文件后原子替换。状态可为 `queued`、`starting`、`running`、`succeeded`、`failed`、`cancelled`、`unknown`。最终状态需要真实退出证据和结束时间；程序消失、监控断开、日志不动都不能代替它。
- 自管 Linux 进程：写 `pid`、`uid`、`boot_id` 与 `start_ticks`。后者取 `/proc/<pid>/stat` 第 22 字段，解析时先略过括号中的进程名称。普通休眠不等于停止。调度器作业 ID 单独记录，不冒充 PID；未满足 Orbit 进程核验条件可能显示「待确认」。
- 可选 `progress`，如 `{"current":12,"total":30,"unit":"个文件"}`。总量未知用 `null`；进度和日志更新时间是两回事。保持 JSON 小于 16 KiB。
- `logs/run.log` 保存人读的输出，结果放 `artifacts/`。训练曲线、参数表、图片或模型都可放这里。不要让多次运行共用可覆盖的产物路径。

## 可选：允许 Orbit 停止或重新运行

优先在用户授权的个人 Linux 主机上用 [`scripts/run.py`](../scripts/run.py)（Python 3.8+，无依赖），在独立 tmux 会话里执行。命令和参数必须明确，程序需将输出写到 `$ORBIT_ARTIFACT_DIR`，不要默认覆盖项目里的旧结果。示例：

```sh
python3 scripts/run.py --project parameter-sweep --name '参数扫描' --kind sweep \
  --cwd /path/to/project -- /usr/bin/python3 -u sweep.py
```

启动器默认登记 `controls.stop = "stop-file-v1"`：现有 Orbit 监控连接核实同一运行后可创建空的 `STOP`；启动器收到请求会向它自己启动的进程组发送 SIGTERM，不强杀，也不关闭其他 tmux 会话。程序若忽略 SIGTERM，就不能假装已停。应用通过退出记录验证最终结果。自己编写启动器时，没有实现相同的协作式停止行为就别声明该能力。

如用户明确要求能从 Orbit 重新运行，可在以上命令的 `--` **前**加 `--recipe-id sweep-v1`。启动器会建立私有配方 `~/.config/orbit-run/recipes/sweep-v1.json`（0600），记录项目、绝对工作目录和出于明确目的的参数列表。运行说明只引用其 ID 和精确内容的 SHA-256，不保存命令正文。已经结束的运行才能重新启动；Orbit 展示工作目录和参数供用户确认，另起运行目录。同名配方不能改写；参数变更时使用新 ID。重新运行不等于从检查点续跑，也不会还原源码、输入数据或环境。

可选结构化进度：程序向 `$ORBIT_RUN_DIR/progress.json` 原子写入 `{"current":12,"total":30,"unit":"个文件"}`；上述初始启动器会把它并入状态记录。程序没上报时，Orbit 只展示可确认的状态与日志。使用集群调度器时，继续用调度器的停止和重新提交机制；不要用此个人主机启动器绕过调度。

# AI Agent Prompt Template for `sandgate`

Copy and paste the block below into your AI session (Gemini, Claude, Codex, etc.), replacing `<YOUR_HOME>` with your host home directory (e.g. `/Users/alice` or `/home/alice`).

---

```markdown
你可以通过宿主机上的文件队列服务 `sandgate` 在我的本机执行 Shell 命令（如 `ssh`、`kubectl` 等）。

### 交互协议
1. **目录路径**：
   - 请求队列：`<YOUR_HOME>/sandgate/queue/`
   - 结果目录：`<YOUR_HOME>/sandgate/results/`
   - 审计日志（只读参考）：`<YOUR_HOME>/sandgate/audit/`

2. **提交命令**：
   - 为每次请求生成唯一 `<id>`（如 `20261212-160000-01`）。
   - 先写入 `<YOUR_HOME>/sandgate/queue/<id>.json.tmp`，写完后原子重命名为 `<YOUR_HOME>/sandgate/queue/<id>.json`（若工具不支持重命名，可直接一次性写入 `<id>.json`）。
   - 请求 JSON 格式：
     ```json
     {
       "cmd": "要执行的 shell 命令",
       "cwd": "<YOUR_HOME>",
       "timeout": 120
     }
     ```
     - `cmd`：必填，在宿主机 login shell 下执行。
     - `cwd`：可选，默认 `<YOUR_HOME>`。
     - `timeout`：可选，默认 `120` 秒，上限 `600` 秒。

3. **读取结果**：
   - 轮询等待 `<YOUR_HOME>/sandgate/results/<id>.json` 生成（守护进程每 0.2 秒轮询一次，执行完会自动删除队列文件）。
   - 返回字段：`status`（`ok` / `error` / `timeout` / `blocked`）、`exit_code`、`stdout`、`stderr`、`truncated`、`stdout_bytes`、`stderr_bytes`、`duration_ms`。
   - `stdout` 与 `stderr` 单项超过 64 KB 会截断（`truncated: true`）；如需大输出请过滤、分页或重定向后分段读取。

4. **安全与约束**：
   - 所有命令均会写入审计日志；`rm -rf /`、`rm -fr /`、`mkfs`、`dd if=` 会被拦截并返回 `blocked`。
   - 只读排查可直接执行；涉及修改状态或破坏性操作前，请先向我确认。
```

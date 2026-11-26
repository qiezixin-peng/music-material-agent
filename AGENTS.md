# 音乐物料 Agent 操作契约

本项目服务于 Agent，不依赖某个聊天窗口。优先连接共享 MCP：`http://127.0.0.1:8766/mcp`；不支持 HTTP MCP 时再启动 stdio 服务。

## 搜索规则

- 不允许只用表格中的完整歌名精确搜索一次。先调用 `expand_search_queries`，覆盖括号内外名称、歌手组合、标点和版本词变体。
- 平台原始歌名、歌手、专辑名必须原样保存在 `*_raw` 字段；跨平台名称不得相互覆盖。
- `musicdl` 是第一层可下载候选来源。后端报错、登录失效、限流、解析失败或非穷尽空结果都不是“平台没有这首歌”。
- 汽水优先复用本机已登录桌面客户端，由无界面 `soda-agent-helper` 通过标准输入接收内存态 Cookie，并直接调用客户端签名组件；不要启动 Web UI，不要把扫码作为常规前置步骤，也不要把 Cookie 值复制到提示词、日志或 MCP 参数。
- 只有状态为 `NOT_FOUND_EXHAUSTIVE` 才能向用户表述为已穷尽未找到；其他空结果必须报告具体技术状态。
- Scrapling 用于已知页面的元数据补充和网页证据留存。它不能单独证明全平台不存在目标。
- Gandalf 以后只作为候选 ID/跨平台关系锚点。它记录的名称不得覆盖任何平台自己的名称，且其不可用时主流程必须继续。
- 表格或已有证据包含平台 ID/SID 时，先执行官方 ID 回查。Gandalf 自动锚定只允许在低置信度结果时触发，且锚点 ID 未经官方接口重新解析不得成为候选。

## 五 Agent 分工

1. 创建任务后，每个采集 Agent 用自己的稳定 `agent_id` 领取一个平台分区。
2. 定期续租；逐行写入显式终态和证据。不要把未知、错误或跳过写成未找到。
3. 只有全部源行都有终态时才能冻结平台分区。冻结后原始快照不可修改。
4. 五个平台冻结后创建 `ring_full` 或 `all_to_all_full` 复核计划。
5. 复核者不得复核自己的采集分区；必须检查每一行，不得抽样。
6. 修正以 verdict/patch 追加保存，不覆盖原采集结果。覆盖率必须达到 100% 才能冻结复核。

优先使用高层工具，避免每行手工拼接状态：采集 Agent 循环调用 `collect_platform_batch`，复核 Agent 循环调用 `review_platform_batch`，物料阶段调用 `collect_materials_batch`。所有平台与复核均完成后才调用 `finalize_job`；如果严格收口拒绝生成结果，应先补齐返回的缺失层，不得绕过覆盖率门槛。

## 痕迹与安全

- 正式结果写入 `D:\三喜\歌曲物料下载\Agent任务\<job_id>`。
- 可重建的网页、搜索、日志和中间下载只写入 `D:\三喜\临时文件` 下的任务独立目录。
- 不把密码、Cookie、Authorization、签名参数或短期音频 URL 写入数据库、日志、MCP 参数或交付表格。
- 下载完成后必须用文件签名、大小及 ffprobe 验证；HTML 错误页不能算音频成功。
- 音频下载统一调用 `collect_materials_batch(include_audio=true)` 或 `download_verified_candidate`；不得手工记录短期 URL，也不得启动旧 `go-music-dl web`。汽水走 helper，其余平台走进程内 `musicdl` headless 下载器。

<!-- AEG:START -->
## AI Engineering Guard (`aeg`) — Built-in Quality & Handoff Protocol

### 1. On Starting Work (Relay / Handoff Pickup)
- Read `.engineering-guard/modules.yaml`, `.engineering-guard/tests.yaml` (and `HANDOFF.md` / `.env.example` if present) to understand module boundaries, dependencies, public APIs, and required env vars.
- Verify the current baseline state before major edits if needed (`aeg check --format agent-summary` or `node "D:/三喜/Agent工具/ai-engineering-guard/bin/aeg.js" check --format agent-summary`).

### 2. During Development (Keep Project Map Synced & Prevent Spaghetti Debt)
- Whenever you add or restructure modules, cross-module imports, public interfaces, tests, or environment variables, update `.engineering-guard/modules.yaml` (`paths`, `depends_on`, `public_api_paths`, `contracts`), `.engineering-guard/tests.yaml` (`covers`, `environment_allowlist`), and `.env.example` / `HANDOFF.md` (if used) so the next agent or merge step has accurate metadata.
- Do NOT pile hacks onto oversized files or bypass module boundaries; prefer clean declarative/framework patterns over ad-hoc patches.
- NEVER edit `.engineering-guard/*.yaml` to delete existing suites, lower risk overrides, or weaken gates.

### 3. Before Finishing / Handing Off (Mandatory Gate & Architecture Reflection)
- Always run `node "D:/三喜/Agent工具/ai-engineering-guard/bin/aeg.js" check --format agent-summary` (or `aeg.cmd check --format agent-summary` on Windows) and resolve failures before concluding:
- For PR/delivery checks: `--mode deep --policy delivery --format agent-summary`.
- If `architecture_hints` appear in the summary (or when asked to review architecture via `aeg audit --format json`), actively evaluate whether a cleaner modular/declarative/framework approach exists, refactor if appropriate, and re-verify with `aeg check`.
- `0` (`passed` + `continue`): safe to finish; include a brief handoff note (what changed, any new env vars, next TODOs).
- `0` (`passed` + `require_approval`): tests passed, but L4/policy change requires human approval — stop and ask.
- `1` / `2` (`failed`): inspect failures via `aeg inspect failure --format json` and `aeg inspect log <id> --lines 80`, then fix.
- `3` (`CONFIG_ERROR`): fix `.engineering-guard/*.yaml` (`aeg config validate`).
- `5` (`incomplete`): do NOT treat as passed; resolve unknowns, missing coverage, or blocked platforms.
<!-- AEG:END -->

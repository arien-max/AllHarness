# AllHarness Worktree 智能引擎 v2 规范

> 统一决策 · 零 Token 确定性合并 · 早期冲突雷达 · 快照防丢与配额回收

## 1. 统一隔离决策表（`worktree_policy.decide_isolation`）

所有入口（MCP 远程写、Autonomy DAG 扇出、Harness/Chat 会话、Agent Mesh）收敛到同一决策函数，输出四种动作：

| 模式 | 含义 | 典型触发条件 |
|---|---|---|
| `readonly` | 只读共享视图，不建 worktree | `purpose="readonly"` |
| `direct` | 直接在主工作区或既有隔离目录操作 | 单文件低风险修改、同目录并发 `< dirConcurrencyThreshold`（默认 3）、无重叠、或 `cwd` 已处于 `.codex/worktrees/` / `.claude/worktrees/` 等外部隔离区（防二次嵌套） |
| `worktree` | 分配独立物理 Git worktree | **同文件写冲突（第 2 个立即触发）**、**同目录并发 ≥ `dirConcurrencyThreshold`（默认第 3 个起自动隔离）**、并发 scope 重叠（+40）、核心文件（+30）、热点竞争（+30）、宽/目录 scope（+20）、结构性删除/移动（+20）、历史冲突高热路径 `score >= 2.0`（+15）、大载荷 >64KB（+10）、`gateway_mode="always"` 或显式 `requested="worktree"` |
| `serialize` | 退回排队串行执行（避免并发必冲突） | `purpose="claim"` / `"fanout"` 且命中 `hotspots` 竞争（如 `pyproject.toml`、`package.json`），或显式 `shared` 但存在并发重叠 |

### 1.1 任务板认领 4 档渐进分流（`purpose="claim"` + `allharness claim`）

1. **同目录不同文件 `< 3` 并发**：`direct`（主仓直改，共享构建缓存最快）。
2. **同目录并发 `>= 3`（可配 `dirConcurrencyThreshold`）**：第 3 个及以后 `allharness claim` 自动分叉独立 Worktree（`autoIsolateOnClaim=true`，可通过 `--no-auto-worktree` 或 `ALLHARNESS_AUTO_WORKTREE=0` 关闭），收工自动预检并零 Token 合入。
3. **同文件并发写（第 2 个起）**：立即触发 `worktree` 隔离（不可绕过 `exclusive` 独占锁）。
4. **热点单文件（`hotspots`）**：直接 `serialize` 建议 `allharness lock` 串行，避免开多棵树后必然的 N 路文本冲突。

### 1.2 精准重叠与聚簇降噪（`conflict_engine`）

- 消除相邻独立子目录误报（如 `experiments/expA/SPEC.md` 与 `experiments/expB` 不再误判为 `dir (experiments)`）。
- 物理隔离感知：处于不同 Worktree 的任务不再触发主仓阻塞告警，降级为可折叠的 `merge_watch`（合入关注）。
- 聚簇聚合：看板与 `allharness list` 按路径聚簇展示（`主仓 N/3 并发` + 一键分叉），取代 $C(n,2)$ 两两刷屏。

## 2. 全生命周期闭环

1. **Spawn（秒级创建与预热池）**：`ensure_worktree` 支持 `--no-checkout` 预热池（`poolSize > 0`）+ `sparse-checkout` 按 scope 检出，池耗尽时后台守护线程自动补货；`agent_mesh` 采用 `t<taskId>-<agent>` 命名防止同名 agent 跨任务碰撞。
2. **Radar（后台冲突雷达与越界守卫）**：`auto_heal` 按 `radarIntervalSec` 定期用临时 index 对活跃 worktree 做内存 `git merge-tree --write-tree --name-only`，预测与主干的未来冲突及落后提交数，并检测主仓脏文件是否落入任务 scope（疑似越界写主仓），指纹变化时向任务通道发一次中文预警，同时写入 7 天半衰期 `ConflictMemory`。
3. **Speculative Verify（合入前隔离预检）**：`integrate_worktree` 在非 `merge` 模式下先建临时 `_verify-*` sparse worktree 试合补丁并执行策略 `integrateVerify`（如 `py_compile`、JSON 校验），失败直接拦截且主工作区零污染。
4. **Zero-Token Deterministic Integrate（零 Token 合并）**：
   - 常规 3 档：精确二进制补丁 → `merge-tree` 3-way 合并 / 临时 index `apply --3way` → `--recount --ignore-whitespace`。
   - 若仍冲突：剥离命中 `unionFiles`（纯追加式 `difflib` 零 Token 三方合并，如 `CHANGELOG.md`）与 `regenerate`（派生索引由确定性脚本在主仓重跑生成，如 `tools/meta.py sync`）的文件后再次试合，成功即免拉起大模型解冲突。
5. **Snapshot & GC（零丢失快照与自动回收）**：
   - `remove_worktree(force=True, snapshot=True)` 清理前若存在未提交改动或超前提交，先用临时 index 生成不可变 Git 引用 `refs/allharness/snapshots/<label>-<ts>`，支持 `POST /_board/api/worktrees/restore` 随时恢复。
   - `maintenance_tick` 执行三项回收：`maxKeep` 配额淘汰最久未改动的孤儿 worktree（先快照后删）、`gc_managed_branches` 清理已合入主干且超龄的受管分支（`board/`、`mcp/`、`mas/`，先打 `refs/allharness/archive/<branch>` 归档引用；绝不触碰未合入或 `codex/`、`claude/` 外部分支）、`prune_snapshots` 保留最近 `snapshotKeep` 条快照。

## 3. 声明式策略配置（`.allharness/policy.json`）

```json
{
  "worktree": {
    "maxKeep": 15,
    "snapshotKeep": 30,
    "poolSize": 1,
    "branchGcMinAgeSec": 3600,
    "managedBranchPrefixes": ["board/", "mcp/", "mas/"],
    "hotspots": ["pyproject.toml", "package.json", "Cargo.toml"],
    "unionFiles": ["**/CHANGELOG.md"],
    "regenerate": [{"glob": "docs/META-TREE.md", "cmd": ["python", "tools/meta.py", "sync"], "timeoutSec": 180}],
    "integrateVerify": [{"glob": "**/*.py", "cmd": ["python", "-m", "py_compile", "{files}"], "timeoutSec": 60}],
    "radarIntervalSec": 300,
    "autoSync": "notify",
    "dirConcurrencyThreshold": 3,
    "autoIsolateOnClaim": true
  }
}
```

## 4. 运维 API 与 MCP 工具

- `GET /_board/api/worktrees/advise` / MCP `worktree_advise`：返回给定任务/路径/用途的隔离建议、风险分值与原因（支持多项目与 `cwd` 自隔离识别）。
- `GET /_board/api/worktrees/radar` / `POST /_board/api/worktrees/radar/scan` / MCP `worktree_radar`：返回主干冲突、**跨 Worktree 交叉冲突（`peerConflicts`）**、越界写主仓警告与高频冲突热路径。
- `POST /_board/api/worktrees/sync` / MCP `worktree_sync`：仅在干净工作区执行预测无冲突的安全同步（`rebase` / `ff-only` / `merge`），领先提交同步前自动打不可变快照。
- `GET /_board/api/worktrees/health` / MCP `worktree_health`：全仓 Worktree 健康度评分、幽灵/僵尸/锁定诊断与分级自愈计划。
- `GET /_board/api/worktrees/snapshots` / `POST /_board/api/worktrees/restore` / MCP `worktree_snapshots` & `worktree_restore`：列出并恢复不可变快照引用。
- `POST /_board/api/worktrees/gc`：手动触发保留裁剪、已合并受管分支 GC、快照/归档裁剪与 5 引擎联合活跃保护下的孤儿回收（支持 `dryRun`）。
- 原子自动认领与收工闭环：`POST /_board/api/claim` 支持 `autoWorktree=true` 在单次锁保护下完成决策与分叉；`POST /_board/api/close` 支持 `autoIntegrate=true`、干净目录自动回收与遗弃快照兜底。

## 5. 与顶级工具对比与诚实边界

| 维度 | Codex App | Worktrunk / Vibe Kanban / Claude Squad | GitHub Merge Queue | AllHarness Worktree v3 |
|---|---|---|---|---|
| 隔离决策 | 线程手动选 Local/Worktree | 固定每任务建 worktree | PR 队列 | **统一可解释评分引擎**（`<3` 直改 / `>=3` 自动 worktree / 同文件即隔离 / hotspots 串行 / 原子认领锁） |
| 预热与按需检出 | 依赖 `.codex/setup.sh` | reflinks / 全量检出 | CI runner | 预热池（支持 sparse 与全量）+ NTFS junction/symlink 共享缓存 |
| 冲突发现 | 合入/切换时发现 | 手动或合并时 | 队列检查 | **精准聚簇告警 + 主干/交叉双向冲突雷达 + 越界写主仓守卫** |
| 合入前验证 | 本地运行测试 | 手动或外部 hook | CI 队列 | **临时 sparse worktree 隔离试合预检**（`integrateVerify`） |
| 零 Token 合并 | 无 | 无 | 无 | `unionFiles` 纯追加合并 + `regenerate` 确定性重算 |
| 快照与回收 | 归档快照 + 保留上限 15 | 手动 / 基础清理 | 远端分支 | **Git 不可变快照 + maxKeep 淘汰 + 已合并受管分支归档 GC + 5 引擎活跃保护** |

**当前已知边界（诚实说明）**：
- 非容器/VM 沙箱，不提供 OS 级内核隔离（依赖文件系统权限与 scope 守卫）。
- `autoSync="rebase"` 仅对**干净工作区且无预测冲突、无活跃监听端口**的 Worktree 生效；脏工作区或存在冲突时仅预警不强行改写。
- 冲突雷达基于文本级 `git merge-tree`，尚未接入 AST 符号级语义冲突分析。

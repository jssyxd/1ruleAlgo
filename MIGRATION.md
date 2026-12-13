# 1barAlgo 迁移说明

迁移日期：2026-12-11
源机器：192.168.1.98 (ubuntu, hostname `da`)
目标位置：SMB `//192.168.1.6/iflow/1barAlgo`（本机通过 gvfs 挂载在 `/run/user/1000/gvfs/smb-share:server=192.168.1.6,share=iflow/1barAlgo`）

源机器上的原文件已删除，不留备份。所有内容可从本目录恢复。

## 本目录的文档

| 文件 | 内容 |
| --- | --- |
| `MIGRATION.md` | 本文件：迁移说明、目录结构、会话裁剪、凭据处理、路径改法 |
| `VERIFICATION.md` | 对研发过程中 35 条回测汇报数字的独立复核报告（31 条复现、4 条需改口径） |
| `POSITIVE_MATRIX.md` | 哪些组合矩阵回测出正收益，含样本内外拆分 |
| `DESIGN.md` | 策略设计建议：标的、交易日分割、入场出场、防前视检验、优化空间 |
| `verification/` | 两份复核 agent 报告、35 条断言清单、39 份原始证据日志、IS/OOS 拆分脚本与逐格结果 |
| `verification/design/` | 设计建议的测量脚本与原始输出（出场分解、止损成本、块稳定性、止损距离扫描、标的筛选、前视检验） |

## 目录结构

| 路径 | 内容 | 原路径 |
| --- | --- | --- |
| `research/alphakiln-1ruleAlgo/` | One Rule One Bar 策略的规格、审计、Nautilus 回测、OKX 仿真、操作员与结果 | `~/桌面/alphakiln-1ruleAlgo/` |
| `research/numerai-1ruleAlgo/` | 同一策略的 Numerai 版回测引擎 `onerule/`，冻结输入 `strategy/one_rule_one_bar.json`，实验记录 `experiment.md`，含 `example-scripts/numerai/v6.0/` 训练数据（4.4 GB） | `~/桌面/numerai-1ruleAlgo/` |
| `data/datalake/` | 完整数据湖（1.1 GB，6886 文件）：30m 主数据 `03_governed_lake/v2_parquet_lake`、原始 `crypto_perp/30m`、`perp_proxy/30m`、`us_etf/30m`、`us_index_cfd/30m`、`calibration/`、`nautilus_databank`、`scripts/` | `~/桌面/datalake/` |
| `agent-sessions/omp/` | omp 的会话记录、blobs、terminal-sessions、日志、history/agent/transcripts/models 四个 sqlite 库、browser-profiles | `~/.omp/` |
| `agent-sessions/pi/` | pi 的会话、talk.db、tasks/todos/loops、browser-profile | `~/.pi/` |
| `agent-sessions/opencode/` | opencode 的 storage、opencode.db、日志、state | `~/.local/share/opencode/`、`~/.local/state/opencode/` |
| `agent-sessions/claude/` | Claude Code 的 transcripts、orchestrate、skills | `~/.claude/` |
| `agent-sessions/herdr/` | herdr 的 session-snapshots 与 session.json | `~/.config/herdr/` |
| `agent-sessions/loopx/` | loopx 的 skills 与运行状态 | `~/.local/share/loopx/` |
| `agent-sessions/other-tools/` | cursor / gemini / zcode / kiro / agents 的 skills，omo codegraph 项目索引 | `~/.cursor/`、`~/.gemini/`、`~/.zcode/`、`~/.kiro/`、`~/.agents/`、`~/.omo/codegraph/projects/` |

## 会话裁剪

迁移时把整个 agent session store 搬了过来（1.2 GB，44 个 omp 项目目录）。按"只保留 1barAlgo 相关"的要求做了裁剪：

**保留的 omp 会话目录**（3 个，对应两个研究仓库 + 分享目录本身）

- `-桌面-alphakiln-1ruleAlgo`（113.9 MB，2 个会话）
- `-桌面-numerai-1ruleAlgo`（36.4 MB，2 个会话）
- `--run-user-1000-gvfs-smb-share-server=192.168.1.6,share=iflow-1barAlgo--`（2.8 MB，本次迁移会话）

**保留的 pi 会话目录**：`--home-da-桌面-alphakiln-1ruleAlgo--`

**删除的内容**

- omp 其余 41 个项目会话目录（CSMOM-MAR、americaStocks 及其 worktree 叶子、backtest、backtestTools、numerai、提示词库等），约 640 MB
- pi 其余 23 个项目会话目录
- herdr 的 23 个 session-snapshots（全部是 americaStocks 会话）
- claude 的 8 个 transcripts（内容是 agent harness 冒烟测试，与策略研究无关）
- opencode 的 `opencode.db`（27 个会话全属其他项目）与 12 个日志
- omo codegraph 项目索引
- omp 顶层 blobs 中未被保留会话引用的 384 个文件（引用格式为 `blob:sha256:<hash>`，保留会话共引用 68 个 blob，计 136 个文件含 .png 副本）
- omp logs / terminal-sessions 与 opencode storage 中只提到其他项目的文件

**sqlite 库按行裁剪**（不是整库删除）

- `omp/history.db`：349 条 prompt 历史 → 29 条（保留能对应到保留会话的 26 条，加上 3 条明确指向本策略的：Breakout Trading Academy 帖子解读、AlphaKiln 工作流重建、one-rule-one-bar 策略理解）。`session_titles` 70 → 5，`session_recaps` 82 → 20（按 cwd 过滤），`composer_prediction_offers` 79 → 0
- `omp/agent.db`：`cache` 177 → 7 行（其余是其他会话的 sticky api key 绑定），`auth_credentials` 保留 provider/类型元数据但密钥值已抹除
- `pi/talk.db`：唯一一行是 CSMOM-MAR 的 agent 记录，已删除

**凭据处理**

迁移的库里含有真实凭据：3 个 LLM provider 的 API key、GitHub PAT（多个）、Kaggle token。分享盘是网络可写的，所以：

- `agent.db` 的 `auth_credentials.data` 中密钥值改为 `[REDACTED]`，provider 与类型保留
- `history.db` 与保留会话 jsonl 中的 GitHub/Kaggle token 字符串替换为 `[REDACTED_SECRET]`
- 两个库用"只建需要的表 + 只插需要的行"的方式重建（不是 DELETE），否则被删的行仍留在 sqlite 空闲页里，密钥照样能被 strings 读出来

迁移后全盘复扫：只剩 3 个 Chrome TTS 语音 ID 误报（`sk-sk-x-multi-seanet-*`），无真实凭据。

这些凭据在源机器上已经用过且已上传到分享盘，**应当轮换**（GitHub PAT、Kaggle token、3 个 provider key）。

`~/桌面/datalake.zip`（1.0 GB 的 datalake 快照）没有单独迁移：它是 datalake 目录的子集（6597 文件全部包含在目录的 6886 个文件里），目录版本已完整迁移，故该 zip 直接删除。

## 迁移后的路径改法

代码里原本写死了源机器路径，已经改成相对本目录的路径，环境变量 `ONE_BAR_LAKE_ROOT` 可覆盖：

| 文件 | 旧值 | 新值 |
| --- | --- | --- |
| `research/alphakiln-1ruleAlgo/nautilus/series.py` | `"/home/da/桌面/datalake/03_governed_lake/v2_parquet_lake"` | `Path(__file__).parents[3]/"data/datalake"` 下的 `03_governed_lake/v2_parquet_lake` |
| `research/alphakiln-1ruleAlgo/nautilus/okx_path.py` | 同上 | 同上 |
| `research/alphakiln-1ruleAlgo/nautilus/calibration.py` | `Path("/home/da/桌面/datalake")` | 同上 |
| `research/numerai-1ruleAlgo/macro_ablation.py`、`macro_hold.py`、`macro_stress.py` | `Path("/home/da/桌面/datalake")` | `Path(__file__).parents[2]/"data/datalake"` |
| `research/alphakiln-1ruleAlgo/README.md`、`AGENTS.md`、`docs/REFACTOR_PLAN.md`、`.claude/agents/repo-architect.md`、`research/numerai-1ruleAlgo/MACRO_MICRO_AUDIT.md` | 说明里的旧绝对路径 | 相对路径 |

`nautilus/series.py` 在新位置解析出的值已实测指向真实目录：

```
LAKE_ROOT <share>/1barAlgo/data/datalake/03_governed_lake/v2_parquet_lake  exists True
```

两个项目都是 git 仓库（`.git` 一并迁移），origin 分别为 `github.com/jssyxd/1ruleAlgo.git` 与 `github.com/jssyxd/CSMOM-MA-by-numerai.git`，历史完整。路径修改是未提交的工作区改动，在新机器上 review 后再提交。

## 源机器清理

源机器 192.168.1.98 上以下内容已删除，不留备份：

- `~/桌面/alphakiln-1ruleAlgo/`、`~/桌面/numerai-1ruleAlgo/`、`~/桌面/datalake/`、`~/桌面/datalake.zip`
- `~/.omp/agent/{sessions,blobs,terminal-sessions}`、`~/.omp/logs/`、`~/.omp/browser-profiles/`
- `~/.omp/agent/{history,agent,transcripts,models}.db*`
- `~/.pi/agent/sessions/`、`~/.pi/agent/talk.db*`、`~/.pi/{tasks,todos,loops}`、`~/.pi/browser-profile/`
- `~/.claude/{transcripts,orchestrate}/`
- `~/.config/herdr/session-snapshots/`、`~/.config/herdr/session.json`
- `~/.local/share/opencode/{storage,log}`、`~/.local/share/opencode/opencode.db*`、`~/.local/state/opencode/`
- `~/.local/share/loopx/`、`~/.omo/codegraph/projects/`

迁移时正在运行的 `omp` 进程仍持有部分 session 文件的打开句柄，这些内容已从 `/proc/<pid>/fd` 取回并存入 `agent-sessions/omp/sessions/`。这些进程结束后残留的句柄会自行释放。

## 校验

每一棵树都用 `rsync -a --dry-run -c`（逐文件 SHA-1 比对）跟源做过校验，差异数均为 0：

- `research/alphakiln-1ruleAlgo` → 0 处差异
- `research/numerai-1ruleAlgo` → 0 处差异
- `data/datalake` → 0 处差异
- `agent-sessions/omp/blobs`、`omp/terminal-sessions`、`omp/logs`、`pi/sessions`、`claude/transcripts`、`herdr/session-snapshots`、`loopx` → 0 处差异
- `agent-sessions/omp/sessions` → 1 处差异，是迁移期间正在写入的当前会话文件，迁移完成时已重新同步

## SMB 注意事项

目标盘是 SMB，不支持改权限、不支持符号链接。文件内容完整，但权限位统一为 `rwx------`、符号链接无法创建。跨机器使用时注意：

- 需要可执行位的脚本要用 `bash script.sh` 或 `python3 script.py` 调用，不要 `./script.sh`
- 源码里如果有 symlink 依赖（例如 `vendor/alphakiln`），需要重新 clone 或改成普通目录

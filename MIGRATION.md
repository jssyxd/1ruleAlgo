# 1barAlgo 工作区说明

迁移日期：2026-12-11；目录清理与 GitHub 同步：2026-12-13
源机器：192.168.1.98 (ubuntu, hostname `da`)
目标位置：SMB `//192.168.1.6/iflow/1barAlgo`（本机通过 gvfs 挂载在 `/run/user/1000/gvfs/smb-share:server=192.168.1.6,share=iflow/1barAlgo`）

源机器上已迁移的文件已删除，不留备份。全部内容可从本目录或 GitHub 恢复。

## 本目录的文档

| 文件 | 内容 |
| --- | --- |
| `DESIGN.md` | 策略设计建议：标的、交易日分割、入场出场、防前视检验、优化空间 |
| `SIZING.md` | 手数定仓方案：四条规则对照、块口径、成本、机制归因、分档边际与逐笔 CSV |
| `VERIFICATION.md` | 对研发过程中 35 条回测汇报数字的独立复核报告（31 条复现、4 条需改口径） |
| `POSITIVE_MATRIX.md` | 哪些组合矩阵回测出正收益，含样本内外拆分 |
| `MIGRATION.md` | 本文件：目录结构、凭据处理、路径改法、清理记录 |
| `verification/` | 两份复核 agent 报告、35 条断言清单、39 份原始证据日志、复核脚本、IS/OOS 拆分脚本与逐格结果 |
| `verification/design/` | 设计建议的测量脚本与原始输出（出场分解、止损成本、块稳定性、止损距离扫描、标的筛选、前视检验、定仓方案） |

## 目录结构

| 路径 | 内容 | 原路径 |
| --- | --- | --- |
| `research/numerai-1ruleAlgo/` | 回测引擎 `onerule/`（含向量化宏观层 `onerule/macro.py`）、冻结输入 `strategy/`、测试 `tests/`、运行器 `run_backtest.py`、报告生成器 `verification/design/scripts/final_report.py` | `~/桌面/numerai-1ruleAlgo/` |
| `research/alphakiln-1ruleAlgo/` | 同一规则的独立实现：pandas 审计 `audit/`、NautilusTrader 回测 `nautilus/`、向量化实现与逐笔一致性证明 `macro/`、规格 `strategy/`、静态检查 `tools/` | `~/桌面/alphakiln-1ruleAlgo/` |
| `data/datalake/` | 完整数据湖（1.1 GB，6886 文件）：30m 主数据 `03_governed_lake/v2_parquet_lake`、原始 `crypto_perp/30m`、`perp_proxy/30m`、`us_etf/30m`、`us_index_cfd/30m`、`calibration/`、`nautilus_databank`、`scripts/` | `~/桌面/datalake/` |
| `data/numerai-v6.0/` | Numerai 训练数据（4.4 GB），仅作数据留存，不入库 | `~/桌面/numerai-1ruleAlgo/example-scripts/numerai/v6.0/` |
| `agent-sessions/` | 迁移过来的 agent 会话记录，按"只保留 1barAlgo 相关"裁剪过 | `~/.omp/`、`~/.pi/`、`~/.claude/`、`~/.config/herdr/` 等 |
| `verification/` | 复核脚本与原始证据（见上表） | 本次复核时新建 |

### 仓库结构

GitHub 仓库 `jssyxd/1ruleAlgo` 的根目录即本工作区根目录：

```
DESIGN.md  SIZING.md  VERIFICATION.md  POSITIVE_MATRIX.md  MIGRATION.md
research/numerai-1ruleAlgo/     回测引擎
research/alphakiln-1ruleAlgo/   独立实现与交叉验证
verification/                   复核脚本、原始证据与断言清单
data/  agent-sessions/          本地数据与会话（.gitignore，不入库）
```

`data/` 与 `agent-sessions/` 只存在于分享盘，不进 Git。仓库里是代码、冻结输入、测量脚本、原始输出与证据日志。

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
| `research/numerai-1ruleAlgo/macro_ablation.py`、`macro_hold.py`、`macro_stress.py` | `Path("/home/da/桌面/datalake")` | `Path(__file__).parents[2]/"data/datalake"` |

`nautilus/series.py` 在新位置解析出的值已实测指向真实目录：

```
LAKE_ROOT <share>/1barAlgo/data/datalake/03_governed_lake/v2_parquet_lake  exists True
```

## 2026-12-13 清理记录

按"只保留最终确定继续发展继续开发的策略文件"的要求，删除了与本策略无关的研究分支内容。删除前已把完整工作区提交进 GitHub 归档提交 `072d33c`，任何被删文件都能从该提交取回。

**删除的内容**

| 类别 | 内容 | 恢复方式 |
| --- | --- | --- |
| OKX / 加密交易所方向 | `nautilus/okx_*.py`（9 个）、`nautilus/okx_data/`、`nautilus/symbol_sweep.py`、`nautilus/venue_specs.py`、`nautilus/lookahead_check.py`、`macro/ablation.py`、`macro/factor_bridge.py`、`operator/`、`vendor/alphakiln/`、`results/{okx,operator,ablation,calibration,lookahead,symbols}/`、`docs/`、`.audit/`（`对话.html` 已于 2026-12-15 从归档取回，见 `对话2.html`） | `git show 072d33c:research/alphakiln-1ruleAlgo/...` |
| Numerai 竞赛方向 | `example-scripts/`（含 v6.0 数据，数据另存 `data/numerai-v6.0/`）、`numerai-cli/`、`numerai-tools/` | 上游 GitHub（`numerai/example-scripts`、`numerai/numerai-cli`、`numerai/numerai-tools`） |
| 已被正式文档取代的过程记录 | `experiment.md`、`product_backtest.md`、`MACRO_MICRO_AUDIT.md` | `git show 072d33c:research/numerai-1ruleAlgo/...` |
| 缓存与中间产物 | `__pycache__/`、`.pytest_cache/`、`audit/cache/`、`engine/results/` | 重跑对应脚本即可重建 |
| 会话与日志 | `.pi/`、`agent-sessions` 中已裁剪部分、`operator_run.log`、`audit_nautilus_run.log`、`1ruleAlgoDeploy.md` | 部分在 `072d33c`，部分本就不在库 |

**保留的内容**

- 两套实现（`onerule/` 引擎与 `research/alphakiln-1ruleAlgo/` 的独立审计）、冻结输入、测试、策略规格
- 测量脚本与原始输出：`verification/design/{scripts,output,outputs}/`、`verification/posmatrix/`
- 复核脚本与证据：`verification/claims/`、`verification/evidence-numerai/`、`verification/evidence-alphakiln/`
- 三个可复跑的结果目录：`results/nautilus/`、`results/nautilus_next_bar_close/`、`results/nautilus_slip1/`（后者已按修正后的权益网格重新生成）
- `audit/results/`：pandas 审计的原始产物

**凭据**

分享盘上保留了两个凭据文件，都**不入库**，用完应轮换：

- 根目录 `VPS and Trading API.txt`：VPS 登录信息
- `research/alphakiln-1ruleAlgo/githubToken.md`：GitHub PAT

`research/numerai-1ruleAlgo/env-numerai.md`（Numerai API key）与 `env-hft.md`（cryptohftdata key）同样保留在引擎目录、不入库。

## 源机器清理

源机器 192.168.1.98 上以下内容已删除，不留备份：

- `~/桌面/alphakiln-1ruleAlgo/`、`~/桌面/numerai-1ruleAlgo/`、`~/桌面/datalake/`、`~/桌面/datalake.zip`、`~/桌面/numerai/`（vendored 上游克隆与 v6.0 数据的旧副本）
- `~/.omp/agent/{sessions,blobs,terminal-sessions}`、`~/.omp/logs/`、`~/.omp/browser-profiles/`
- `~/.omp/agent/{history,agent,transcripts,models}.db*`
- `~/.pi/agent/sessions/`、`~/.pi/agent/talk.db*`、`~/.pi/{tasks,todos,loops}`、`~/.pi/browser-profile/`
- `~/.claude/{transcripts,orchestrate}/`
- `~/.config/herdr/session-snapshots/`、`~/.config/herdr/session.json`
- `~/.local/share/opencode/{storage,log}`、`~/.local/share/opencode/opencode.db*`、`~/.local/share/loopx/`、`~/.omo/codegraph/projects/`
- `/tmp/verify_numerai/`、`/tmp/verify_alphakiln/`、`/tmp/posmatrix/`（复核脚本与证据日志已先复制进 `verification/`）

迁移时正在运行的 `omp` 进程仍持有部分 session 文件的打开句柄，这些内容已从 `/proc/<pid>/fd` 取回并存入 `agent-sessions/omp/sessions/`。这些进程结束后残留的句柄会自行释放。

`~/桌面/CSMOM-MAR/` 未迁移也未删除：它是另一条独立研究线（加密动量 + 其自身的 Git 远端），不在本工作区范围内。

## 校验

迁移时每一棵树都用 `rsync -a --dry-run -c`（逐文件 SHA-1 比对）跟源做过校验，差异数均为 0：

- `research/alphakiln-1ruleAlgo` → 0 处差异
- `research/numerai-1ruleAlgo` → 0 处差异
- `data/datalake` → 0 处差异
- `agent-sessions/omp/blobs`、`omp/terminal-sessions`、`omp/logs`、`pi/sessions`、`claude/transcripts`、`herdr/session-snapshots`、`loopx` → 0 处差异
- `agent-sessions/omp/sessions` → 1 处差异，是迁移期间正在写入的当前会话文件，迁移完成时已重新同步

## SMB 注意事项

目标盘是 SMB，不支持改权限、不支持符号链接。文件内容完整，但权限位统一为 `rwx------`、符号链接无法创建。跨机器使用时注意：

- 需要可执行位的脚本要用 `bash script.sh` 或 `python3 script.py` 调用，不要 `./script.sh`
- 在分享盘上直接 `git init` 会失败（chmod 不支持）。工作区根目录的 `.git` 是从本机克隆好的仓库**复制**过去的，并设了 `core.fileMode=false`、`core.symlinks=false`，所以 `git status` / `git log` 在分享盘上直接可用
- 复制过来的 `.git` 里 `origin` 指向 `https://github.com/jssyxd/1ruleAlgo.git`。分享盘上的提交要推送时，用 `git push` 即可；凭据用 `git-credential` 或 `GIT_ASKPASS` 提供，不要把 token 写进远端 URL

### 分享盘上的仓库状态（2026-12-15）

```
main  a732929  Add 对话.html back and a supplementary re-check of its backtest numbers
      ad39963  fix(claims): make every claim script run from the repo alone
      3589cac  fix(claims): make the two claim scripts run from the repo alone
      d7e9aef  docs: record the share's repo state and point the re-run at the evidence dir
      c4d83f8  fix(gitignore): drop the quotes around the VPS credential pattern
      aa193dd  chore(cleanup): keep only the NQ one-bar strategy and its verification trail
      072d33c  chore(repo): restructure into workspace layout   ← 归档提交，被删内容都在这里
      58cbab7  chore(audit): record the sizing cross-check ...   ← 原 alphakiln 仓库的 HEAD
```

分支只有 `main`。2026-12-15 把 GitHub 仓库删除后同名重建，清掉了 10 条已关闭的 PR 记录（GitHub 不支持删 PR，只能连同仓库重建）；重建后首个提交是 `a732929`，随后 `9e03d60` 更新本文件，227 个文件与分享盘逐文件一致。

`对话.html`（2026-12-04 的审计记录）已从归档提交取回放到 `research/alphakiln-1ruleAlgo/对话.html`；`对话2.html` 记录 2026-12-15 的复核轮次，后续补充接在它后面。两者的复核脚本在 `verification/design/scripts/dialogue_rereun.py`，输出 `verification/design/output/dialogue_rereun.json`。

原 `alphakiln-1ruleAlgo` 子仓库的历史没有丢：它的 25 个提交都在根仓库历史里（`072d33c` 用 `git mv` 把子仓库并进来），所以分享盘上那个 17 MB 的嵌套 `.git` 已删除。

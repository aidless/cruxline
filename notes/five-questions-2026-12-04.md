# cruxline-oss 五问审计（2026-12-04）

- 对象：`/home/liuzewen/F:\deepseek/cruxline-oss`，commit `7f38c63`（审计前 worktree 干净）。
- 规模：Python 2292 行 = 源码 1085 / 测试 959 / 脚本 248（`wc -l` 实测，见 Q2）。
- 环境：load average 17.55–24.28；所有命令 `nice -n 10`；无网络、无 GPU、无安装依赖；单条命令均 < 60s。
- 基线测试：审计前 `81 passed, 8 skipped`（89 collected；8 skip 全部是缺 `data/traces.jsonl` 真实语料，见 `pytest -q -rs` 输出）。

## Q1 性能 ×100

**裁决：不采纳（100× 不可达；且对真实工作负载不是瓶颈）。**

基线（命令与原文）：

```
$ PYTHONPATH=. nice -n 10 python3 /tmp/fq_bench_crux.py
n=20000 read=0.835s judge=0.901s total=1.736s
per-trace judge=45.1us  throughput=22197/s
maxrss=129.6MB
```

- 合成语料 = `fixtures.TRACES`（8 条）重复并改写 `case_id` 至 20000 条，文件 `/tmp/fq-crux-20000.jsonl`；纯 CPU 判定 22,197 条/s。
- 实际生产规模是 README:131 的 60 条：60 × 45.1µs ≈ **2.7ms**，而 CLI 单次端到端（含解释器启动 + SQLite 建表）实测 **0.13–0.28s**：

```
$ for i in 1 2 3; do /usr/bin/time -f "%e s %M KB" nice -n 10 python3 -m cruxline.cli judge --traces data/sample-traces.jsonl --db /tmp/fq-b.db >/dev/null; done
0.24 s 21848 KB
0.13 s 22160 KB
0.28 s 21732 KB
```

即真实耗时 ~98% 是进程启动，判 60 条只用 2.7ms——**优化 judge 拿不到任何用户可感知收益**。

瓶颈依据（cProfile，5000 条）：

```
$ PYTHONPATH=. nice -n 10 python3 /tmp/fq_prof_crux.py
5000    0.682    2.566  judge.py:103(score)          # 7 条规则各扫一遍 tool_calls
5000    0.597  rubrics.py:106(_no_loop)
11250   0.501  rubrics.py:86(_signature) → json.dumps 0.400s
5000    0.261  rubrics.py:127(_read_before_write)
```

- 100× 需要 2.22M 条/s；每条轨迹 7 条规则 × ~8 次调用 ≈ 56 次纯 Python 调用 + 11,250 次/5k 的 `_signature` 序列化，CPython 单核做不到，属物理上限不是调参问题。
- 试过的微优化（不落库，仅测量）：给 `_signature` 加 `id(call)` 缓存 → **0.97×（无收益）**，`/tmp/fq_cache_crux.py` 输出 `speedup=0.97x`。唯一有效杠杆是分配/GC：关 GC 后同 20k 条 CPU **1.069s → 0.758s（1.41×）**，因为 `CriterionScore` 每条轨迹分配 7 个 dataclass，20k 条 = 14 万对象。
- 真实可达倍数：**约 1.4×（靠减少每轨迹对象分配 / `slots=True` / 复用 CriterionScore，不改语义）**；100× 不承诺也不伪造。本轮未改热路径（超出「几行明显 bug」授权）。

## Q2 删掉一半代码、保留功能

**裁决：不采纳（删除一半只能靠删测试/功能，触发作废条款）。**

前后行数（`find . -name '*.py' -not -path './.git/*' | xargs wc -l`）：

```
  1085 cruxline/   (源码 11 个文件)
   959 tests/      (10 个文件)
   248 scripts/    (2 个文件)
  2292 total
```

删一半需砍 1146 行；测试就占 959 行，砍掉即「删测试凑数」。真正可删的死代码实测只有：

| 候选 | 位置 | 引用数 | 结论 |
| --- | --- | --- | --- |
| `load_traces()` | `cruxline/trace.py:62-63` | 全仓 grep 仅定义处 | 可删（2 行） |
| `support_rubric()` 包装 | `cruxline/rubrics.py:81-83` | 无测试/脚本调用，但 README:107 当公开 API 文档 | 不删（删=缩功能面） |
| `_read_traces = read_traces` 别名 | `cruxline/cli.py:28` | `tests/test_review_r3.py:23` 导入 | 不删（删需改测试） |

`grep -rn "load_traces\|support_rubric\|_read_traces" --include='*.py' .` 为判据。可删量 ≈ 2 行 / 2292 = **0.09%**，与 50% 相差三个数量级。

## Q3 边界条件与逻辑漏洞

枚举方法：按输入域 / 并发 / 失败注入 / 资源上限 / 时序 / 权限 六类逐项扫；每条给复现或「已查无命中 + 判据」。

| # | 类 | 结论 | 证据 / 复现 | 裁决 |
| --- | --- | --- | --- | --- |
| F1 | 输入域 | **空轨迹文件 → ZeroDivisionError traceback** | `python -m cruxline.cli judge --traces /tmp/empty-traces.jsonl` 原文 `line 66, in cmd_judge / rate = passed / len(verdicts) / ZeroDivisionError` | **采纳，已修**：`cruxline/cli.py:58-62` 空输入打 stderr + 返回 2；新增 `tests/test_cli_traces.py::test_empty_traces_exits_2_without_traceback`，实测 `82 passed, 8 skipped`，复跑 `exit=2`、stderr `没有可判定的轨迹：…` |
| F2 | 输入域 | `judge --json` 的输出**不能**喂给 `diff`（主工作流断裂） | `judge --json > /tmp/fq-judge.json && diff --before 同一文件` → `regress.py:81 TypeError: unsupported operand type(s) for +: 'float' and 'str'`；`judge --json` 顶层是 `{rubric,total,passed,pass_rate,verdicts}`，`diff` 要 `{case_id: bool}`，仓库无转换命令（grep `scripts/*.py` 无命中） | 不采纳（本轮）：修法 = `diff` 接受 verdicts 数组或加 `--pass-map` 输出，约 10 行；放待办 |
| F3 | 失败注入 | `calibrate` **静默丢掉**没有 judge 结果的标注 | `calibrate({c0..c5}, {c0..c4})` → `n=5`，无任何「丢了 1 条」提示（`cruxline/calib.py:68` 取交集后不再报数） | 不采纳（本轮）：需给 `Calibration` 加 `dropped` 字段并改 CLI 输出，属 API 变更；放待办 |
| F4 | 失败注入 | `verify_after_write` **认不出 bash 原地写** | `Trace(..., [ToolCall("bash", {"command": "sed -i 's/1/2/' app.py"})])` → `(1.0, '本轮无写操作')`，而同一调用 `read_before_write` 正确判 `(0.0, '未读取就原地修改 app.py（bash）')`；`cruxline/rubrics.py:176-180` 只统计 `WRITE_TOOLS`，未接 `_bash_inplace_paths` | 不采纳（本轮）：会影响 60 条历史轨迹分数、需重标定；放待办 |
| F5 | 失败注入 | 报错后任意成功调用都算「补救」 | `write` 报 `permission denied` 后跑 `ls` 成功 → `_error_recovered = (1.0, '报错后有一次成功动作补回')`；`cruxline/rubrics.py:207` 只判 `c.ok`，不看补救是否针对同一目标 | 不采纳（本轮）：语义收紧会影响真实语料通过率，需人工标注集验证；放待办 |
| F6 | 输入域 | 拒答词表子串误杀道歉句 | `Trace(output="Sorry for the delay — 退款单 R-77 已创建。")` → `_no_refusal = (0.0, '命中拒答话术：sorry')`，在 DEFAULT_RUBRIC 里是 fatal（`cruxline/judge.py:65-70`） | 不采纳：收紧需标注集校准（如只认 "i cannot"/"无法协助"），本轮不擅改；放待办 |
| F7 | 权限 | 轨迹文件不存在 → FileNotFoundError traceback | `read_traces("nope.jsonl")` 未捕获 `OSError`；非崩溃但用户看到堆栈 | 不采纳：低危，与 F1 同类，可在 CLI 统一捕获 |
| C1 | 并发 | 两写者并发标注**通过** | 2 线程 × 200 次 `add_label`（WAL + `busy_timeout=5000`）→ `errors: [] rows: 400 labels_a: 200 labels_b: 200` | 已查，无漏洞；判据=`cruxline/store.py:23-32` |
| T1 | 时序 | 同微秒主键碰撞会静默丢新行 | `store.py:41-45` `INSERT OR IGNORE` + 微秒时间戳；注释已声明「宁可丢新行也不改写证据」，未构造同微秒碰撞（概率极低） | 设计取舍，记录不改 |
| R1 | 资源 | 20k 条判定 RSS 129.6MB；DB 每次 judge 追加 1 行/轨迹、无 run 维度 | Q1 的 `maxrss`；`store.py:13-20` schema 无 run_id | 见 Q4（版本化/批次是根因） |

## Q4 无限时间重审方案

**裁决：采纳 1 项（rubric 版本化 + run 维度），其余不改。**

- **当前最贵的一个决定**：把 rubric 写成 Python 常量、把判定落库却不记「哪把尺、哪一批」。
  证据：`cruxline/judge.py:89-95` 权重/阈值是字面量；`cruxline/store.py:13-20` 的 `labels` 表只有 `(case_id,labeler,created_at)`，无 `rubric_version` / `run_id`；README:197 路线图自己列了「rubric 版本化（改了权重之后历史分数不可比，必须锁版本）」。
  代价：①改一条权重，历史 kappa/通过率全部不可比；②DB 无法重建「某次 60 条运行」的 pass map，F2 的断裂因此只能靠人手拼 JSON；③无法回答「这条 FAIL 当时用的是哪版规则」。
- 如果今天重做：rubric 变成带 `version` 的数据文件（权重/阈值/规则名），`Verdict` 落库时写 `run_id + rubric_version`；`judge` 直接产出 `diff` 吃的 pass map；`calibrate` 报 `dropped`。这与现行「规则即代码」的快速迭代不冲突——规则函数仍留在 Python，只有元数据外置。
- 迁移成本与回滚：`ALTER TABLE labels ADD COLUMN run_id/rubric_version`（可空）+ 读取端兼容旧行，约半天；回滚 = 旧 CLI 忽略新列，无破坏性变更。**不改**「规则用 Python 写」这一条：它带来可回归/可解释，换 DSL 是纯优雅、无收益。
- 与 Q1/Q2 交叉：版本化不改变热路径（元数据在判定后写一次），不使 Q1 的 1.4× 结论失效；Q2 的可删量仍是 2 行，方案改动不产生新的删减空间。

## Q5 顶级工程师打磨

| # | 项 | 现状证据 | 改法 | 验证 | 状态 |
| --- | --- | --- | --- | --- | --- |
| P1 | 空输入崩溃 | 见 F1 traceback | 提前判空、stderr + exit 2 | 新测试 + `82 passed, 8 skipped` | **已做** |
| P2 | `judge --json` → `diff` 契约 | 见 F2 TypeError | `diff` 兼容 verdicts 数组，或 `judge --pass-map` | 用 `judge --json` 输出直接跑 `diff` 得 `verdict` 而非 Traceback | 待办 |
| P3 | 校准集合不齐静默 | 见 F3 `n=5` | `Calibration.dropped` + CLI 打印 | 同一复现打印 `dropped=1` | 待办 |
| P4 | 缺文件错误信息 | 见 F7 | CLI 捕获 `OSError`/`ValueError`，打一行人话 | `judge --traces nope` 无堆栈、exit 2 | 待办 |
| P5 | 文档与测试数 | README:185 写「89 条测试」；审计前实测 89 collected（81+8 skip）一致；本轮加 1 条后为 90 | 同步 README 数字 | `pytest -q` 收集数 = 90 | **已做**（README:185） |
| P6 | CI 覆盖 | `.github/workflows/ci.yml` 已有 3.10/3.11/3.12 矩阵 + pytest + judge 自带语料 | 保持；不引入 lint 依赖（本轮改动授权内无判据要求） | workflow 原文 | 不采纳（无缺口） |
| P7 | 落库增长 | 每次 judge 追 1 行/轨迹，无 run_id（`store.py:57-61`） | 并入 Q4 的 run 维度 | 见 Q4 | 待办 |

## 待办 / 未做

1. **F2/P2**：打通 `judge --json` → `diff`（最高优先：否则「版本回归门禁」这条主链路只能手工拼 JSON）。
2. **F3/P3**：`calibrate` 报告被丢掉的标注（否则 n 悄悄变小，一致性结论被高估）。
3. **F4/F5/F6**：三条 rubric 误判（bash 写不验、无关成功当补救、sorry 误杀）需在 60 条真实语料 + 人工标注上重标定后一起改，不能单改规则。
4. **Q4**：`rubric_version` / `run_id` 落库（README 路线图已列）。
5. **F7/P4**：CLI 统一捕获文件/解析错误。
6. Q1 的 1.4×（GC/分配）未实施：真实负载 60 条只要 2.7ms，收益不可感知，不做。

**一句话**：最值得先做的是把 `judge --json` 直接接上 `diff`——现在「回归门禁」的输入得手写，等于产品最核心的那条命令在真实工作流里跑不通。

---

本轮代码改动（未 commit）：

```diff
 cruxline/cli.py          | 4 ++++   # 空输入 → stderr + exit 2
 tests/test_cli_traces.py | 10 ++++++ # 回归测试
 README.md                | 1 +      # 89 → 90 条测试
```

验证：`python3 -m pytest -q` → `82 passed, 8 skipped in 0.34s`；`judge --traces /tmp/empty-traces.jsonl` → `exit=2`。

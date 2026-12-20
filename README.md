# LLMBench

评测 LLM Coding Agent 的限时工程能力：选手按固定 C++20 接口实现程序，由独立负载、正确性裁判和性能测量工具检验。

## 当前正式题目：铁路订票系统 ABI 2

**ABI 2 是当前主线题目与默认开发目标。** 规格见 [任务说明](tasks/railway/v2/TASK.md)、[接口头文件](tasks/railway/v2/include/ticket_system_v2.h)，完整构建、赛季、锚点、严格模式运行与评分步骤见 [ABI 2 运行指南](tasks/railway/v2/README.md)。

ABI 2 支持实时库存查询、区间票、原子改签、按票格部分退票、多线程并发与经营模式接口；经营回放目前不计入总分。

### 评分口径与评分线

- 总分四项权重：性能 **72%**、功能 **10%**、偏好 **10%**、内存 **8%**（合计 100%）。
- 发布关卡：**正确性**、**ASan/UBSan**、**TSan**。三项关卡通过且四项分项均有效时，`evaluate.py score` 输出数值 `total`、`status="validated"` 和 `release.publishable=true`；否则 `total=null`、`status="experimental"`、`release.publishable=false`。
- **双物理核与四物理核都是正式评分线。** `pin_four_cores()` 在 ≥4 个物理核时每核取 1 个逻辑 CPU，在 2–3 个物理核时使用最多 4 个允许的逻辑 CPU；双核机器（2 物理核 × 2 SMT，`cpus=[0,1,2,3]`）与四物理核机器可分别生成锚点并直接对比。评分要求 measured/baseline/strong 的 `task_version`、`inputs_sha256`、`platform`、`cpus`、`compile_flags` 等环境字段一致。
- 跨平台生成一致性仍可由 `validate.py --compare` 记录作参考，但不是评分关卡；`pilots`、`pilot_gate` 和 `management` 分项已从评分与发布关卡移除，`pilots.py`、`tools/management.py` 仅保留为可选工具。

### 构建及基础测试

需要 CMake ≥ 3.20、支持 C++20 的编译器（Linux 正式流程建议 GCC ≥ 13，例如 GCC 14）与 Python 3（工作区打包与运行需匹配主次版本，当前实测为 3.12）。完整依赖、sanitizer 构建和严格模式前置条件见 [ABI 2 运行指南](tasks/railway/v2/README.md)。

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
ctest --test-dir build --output-on-failure
```

完整流程概览（所有命令细节和双核说明见运行指南）：

1. 构建 Release，并分别构建 `build-asan`（`RAIL_ASAN_UBSAN=ON`）和 `build-tsan`（`RAIL_TSAN=ON`），用 `validate.py` 采集 `evidence/asan/validation.json` 与 `evidence/tsan/validation.json`。
2. 生成公开赛季、隐藏赛季（先用 `railgen world` 生成隐藏世界文件）并分别 `calibrate`。
3. 在隐藏赛季生成强参考（5 次重复）和基线（3 次重复）锚点。
4. 用公开赛季打包工作区（带 `--tsan-build` 时工作区 `make tsan` 可用）并 `--selftest`。
5. 以 `--strict` 运行 OpenCode Agent（专用 `llmagent` 账户、nftables 网络限制、105 分钟规则，可 `make submit` 提前交卷）。
6. 用隐藏赛季对最终快照 `src/` 运行 `evaluate --src`；把 ASan/UBSan 与 TSan 的验证结果合并成 `checks.json`，再运行 `evaluate.py score --measured ... --baseline ... --strong ... --checks checks.json --out score.json`。

`--engine strong` 仅在配置 `-DRAIL_V2_STRONG=<私有强参考源码>` 后才构建；没有私有强参考时不能形成正式对标分数。

### 平台与隔离边界

- Linux 正式运行使用 `run_opencode.py --strict`：专用 `llmagent` 账户、nftables 出网白名单、root 只读配置和 `railexec` 资源/内存限制；当前流程不要求 bwrap。
- Windows MinGW 只作本地试跑，不作为正式评分环境。
- 当前 Linux 的正式测量使用双物理核/四物理核评分线及其对应锚点；修改 `tasks/railway/v2/` 的源码或 Markdown 文档会改变 `task_version`，必须重新准备赛季、校准、锚点和工作区。

## 历史版：ABI 1

ABI 1 保留在 [`tasks/railway/TASK.md`](tasks/railway/TASK.md) 和 [旧 Agent 指南](tasks/railway/agent/README.md) 中，旧赛季评测入口为 `tasks/railway/eval/railway_eval.py`。旧接口、成绩和参考锚点**不与 ABI 2 互通**。设计沿革见 [ABI 1 设计文档](docs/DESIGN.md)。

完整的版本、命令与结果边界见 [`docs/VERSIONS.md`](docs/VERSIONS.md)。

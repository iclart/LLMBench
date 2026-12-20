# LLMBench

评测 LLM Coding Agent 的限时工程能力：选手按固定 C++20 接口实现程序，由独立负载、正确性裁判和性能测量工具检验。

## 当前正式题目：铁路订票系统 ABI 2

**ABI 2 是当前主线题目与默认开发目标。** 规格见 [任务说明](tasks/railway/v2/TASK.md)、[接口头文件](tasks/railway/v2/include/ticket_system_v2.h)，完整构建、赛季、锚点、运行与评分步骤见 [ABI 2 运行指南](tasks/railway/v2/README.md)。

ABI 2 支持实时库存查询、区间票、原子改签、按票格部分退票与多线程并发。

- 时间：**推荐 60 分钟完成主要工作，75 分钟强制收卷**。
- 总分权重：性能 **72%**、功能 **10%**、偏好 **10%**、内存 **8%**（合计 100%）。四个分项均有效时 `evaluate.py score` 输出数值 `total`、`status="scored"`；否则 `total=null`、`status="incomplete"`。
- **双物理核与四物理核都是正式评分线。** `pin_four_cores()` 在 ≥4 个物理核时每核取 1 个逻辑 CPU，在 2–3 个物理核时使用最多 4 个允许的逻辑 CPU；双核机器（2 物理核 × 2 SMT，`cpus=[0,1,2,3]`）与四物理核机器可分别生成锚点并直接对比。评分要求 measured/baseline/strong 的 `task_version`、`inputs_sha256`、`platform`、`cpus`、`compile_flags` 等环境字段一致。

### 构建及基础测试

需要 CMake ≥ 3.20、支持 C++20 的编译器（Linux 正式流程建议 GCC ≥ 13，例如 GCC 14）与 Python 3（工作区打包与运行需匹配主次版本，当前实测为 3.12）。完整命令见 [ABI 2 运行指南](tasks/railway/v2/README.md)。

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
ctest --test-dir build --output-on-failure
```

完整流程概览：

1. 构建 Release（私有强参考通过 `-DRAIL_V2_STRONG=<私有强参考源码>` 配置；没有强参考不能形成正式对标分数）。
2. 生成公开赛季、隐藏赛季（先用 `railgen world` 生成隐藏世界文件）并分别 `calibrate`。
3. 在隐藏赛季生成强参考（5 次重复）和基线（3 次重复）锚点。
4. 用公开赛季打包工作区并 `--selftest`。
5. 用 `run_opencode.py` 运行 Agent（默认 75 分钟/推荐 60 分钟，可 `make submit` 提前交卷）。
6. 用隐藏赛季对最终快照 `src/` 运行 `evaluate --src`，再运行 `evaluate.py score --measured ... --baseline ... --strong ... --out score.json`。

## 历史版：ABI 1

ABI 1 保留在 [`tasks/railway/TASK.md`](tasks/railway/TASK.md) 和 [旧 Agent 指南](tasks/railway/agent/README.md) 中，旧赛季评测入口为 `tasks/railway/eval/railway_eval.py`。旧接口、成绩和参考锚点**不与 ABI 2 互通**。设计沿革见 [ABI 1 设计文档](docs/DESIGN.md)。

完整的版本、命令与结果边界见 [`docs/VERSIONS.md`](docs/VERSIONS.md)。

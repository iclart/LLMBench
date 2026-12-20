# 铁路任务版本与结果口径

**默认主线：ABI 2。** [ABI 2 题目](../tasks/railway/v2/TASK.md) 是当前正式公开的任务规格；[ABI 1](../tasks/railway/TASK.md) 是保留原有输入、工具和结果的历史版本。版本提升不等于对任何未完成测量或赛季发布成绩背书。

| 项目 | ABI 2（当前主线） | ABI 1（历史保留） |
|---|---|---|
| 规格与接口 | [v2/TASK.md](../tasks/railway/v2/TASK.md)、`v2/include/ticket_system_v2.h` | [TASK.md](../tasks/railway/TASK.md)、`include/ticket_system.h` |
| 工作区打包 | `tasks/railway/v2/package_workspace.py` | `tasks/railway/agent/package_workspace.py` |
| 使用指南 | [v2/README.md](../tasks/railway/v2/README.md) | [旧版 Agent 指南](../tasks/railway/agent/README.md) |
| 评测 CLI | `tasks/railway/v2/evaluate.py` | `tasks/railway/eval/railway_eval.py` |
| 子命令 | `prepare`、`calibrate`、`evaluate`、`score` | `prepare`、`evaluate`、`snapshots` |
| 评分代码 | `v2/tools/scoring.py` | `eval/scoring.py` |
| 报告 | `v2/report.py` | `report/report.py` |
| 赛季与锚点 | 独立的 ABI 2 基线 / 强参考 / 内存校准 | ABI 1 旧赛季与锚点，禁止跨版本混用 |

## 主线构建、评测与凭证

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
ctest --test-dir build --output-on-failure
python3 tasks/railway/v2/evaluate.py --help
python3 tasks/railway/v2/validate.py --help
python3 tasks/railway/v2/package_workspace.py --help
```

完整的公开/隐藏赛季准备、校准、锚点、sanitizer 验证、严格模式 Agent 运行、`evaluate --src`、checks 合并与 `score` 命令见 [主线指南](../tasks/railway/v2/README.md)。只有在同一任务指纹、输入哈希、平台、CPU 配置和编译参数下生成的锚点才能评分；无私有强参考时无法形成正式对标成绩。双物理核（最多 4 个逻辑 CPU）与四物理核都属于正式评分线，锚点须匹配各自记录的 `cpus`。

**正式题目与正式成绩是两个不同状态**：ABI 2 现为主线，评分权重为性能 72%、功能 10%、偏好 10%、内存 8%。`scoring.score` 只有在四个分项均有效且正确性、ASan/UBSan、TSan 三项发布关卡通过时才返回数值 `total`、`status="validated"` 和 `release.publishable=true`；否则返回 `total=null`、`status="experimental"`、`release.publishable=false`，而不是补零、沿用 ABI 1 分数或误称已发布。跨平台生成证据仍可由 `validate.py --compare` 记录作参考；经营研究、可选试跑与 `pilot_gate` 不再参与评分或发布关卡。

当前 ABI 2 的 Linux 正式运行使用 `run_opencode.py --strict`（专用 `llmagent` 账户 + nftables 网络限制）与 `railexec` 资源限制，不要求 bwrap；Windows 仅作本地试跑。不能因选择默认主线而绕开正确性与 Sanitizer 关卡。

## 复现与文档维护

`tasks/railway/v2/evaluate.py::task_version()` 包含 v2 目录内 `.py`、`.cpp`、`.h`、`.md` 和旧版公共接口头文件的内容；修改 v2 文档后，旧赛季、校准和锚点可能失效，请先重新 `prepare`。

任务契约以对应版本的 `TASK.md` 和接口为准；命令细节以 CLI `--help` 与源码为准；计分以对应 `scoring.py` 为准。不要改写已冻结的 ABI 1 历史分数，也不要将未执行的检查报告成已通过。

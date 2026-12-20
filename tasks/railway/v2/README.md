# 铁路订票系统 ABI 2 · 当前正式主线

ABI 2 是当前正式任务：实时余票查询、区间票、原子改签、按票格部分退票与多线程并发。ABI 1 的 `eval/railway_eval.py`、工作区、赛季和锚点独立保留，不可与 ABI 2 混用；版本边界见 [`../../../docs/VERSIONS.md`](../../../docs/VERSIONS.md)。私有强参考通过 `RAIL_V2_STRONG` 指定，禁止复制进公开包。

## 环境与构建

Linux 正式评测环境需要：

- CMake ≥ 3.20、支持 C++20 的 GCC（≥ 13；本仓库实测 GCC 14.2，命令名可为 `gcc14-g++`）；
- Python 3（用于 `evaluate.py` 编排与工作区脚本；负载生成器、裁判和压测器均为 C++，当前实测 3.12）。

若发行版将 GCC 14 装成 `gcc14-g++`，可让 `g++`/`CXX` 指向它，并在 CMake 中显式指定编译器与 Python：

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_CXX_COMPILER=/usr/bin/gcc14-g++ \
  -DPython3_EXECUTABLE=/usr/bin/python3.12 \
  -DRAIL_V2_STRONG="$PWD/private/railway/v2/strong.cpp"
cmake --build build -j4
ctest --test-dir build --output-on-failure -j4
```

Windows 使用 MinGW POSIX、C++20、`-O2 -DNDEBUG`，仅作本地试跑。

### 核心配置与双核评分线

`tasks/railway/eval/compare_reference.py::pin_four_cores()` 是 runner、calibration 和 evaluation 共用的核心选择逻辑：

- 可用不同物理核 **≥ 4**：每个物理核取 1 个逻辑 CPU，取前 4 个；
- 可用不同物理核为 **2 或 3**：使用最多 4 个允许的逻辑 CPU（例如 2 物理核 × 2 SMT = 4 个逻辑 CPU）；
- 少于 2 个物理核：报错，不运行计时。

**双物理核机器与四物理核机器都属于正式评分线**。实际选中的 CPU 列表记录在 `calibration.json` 和 `result.json` 的 `cpus` 字段中；`evaluate.py score` 要求 measured、baseline、strong 的 `cpus` 及其他环境字段完全一致，因此不同 CPU 配置的锚点不能交叉评分，但同一配置下的结果可以直接对比。

## 赛季、校准与锚点

以下 `<build>` 均指 `build/tasks/railway`，输出目录必须为尚未存在的新目录。任务指纹由 `evaluate.py::task_version()` 对 `tasks/railway/v2/` 下 `.py`、`.cpp`、`.h`、`.md` 及 `tasks/railway/include/ticket_system.h` 计算；修改 v2 源码或文档后必须重新生成赛季、校准、锚点和带新指纹的工作区。

### 公开赛季

```sh
E="python3 tasks/railway/v2/evaluate.py"
B=build/tasks/railway
$E prepare --season artifacts/public --build $B --public --seed 20261018 --count 100000
$E calibrate --season artifacts/public --build $B \
  --out artifacts/calibration-public --repeats 3
```

### 隐藏赛季

隐藏世界配置是私有配置，**不能直接传给 `prepare --world`**；要先用 `railgen` 生成世界文件，再准备赛季：

```sh
./build/tasks/railway/railgen world \
  private/railway/hidden/world.cfg 20261021 artifacts/hidden.world
$E prepare --season artifacts/hidden --build $B \
  --world artifacts/hidden.world --seed 20261021 --count 100000
$E calibrate --season artifacts/hidden --build $B \
  --out artifacts/calibration-hidden --repeats 3
```

`prepare` 调用构建产物中的 C++ 生成器 `railv2_gen` 生成三个负载（`daily`、`spring`、`refund_wave`），把世界与负载冻结到赛季目录，并写出带文件哈希的 `season.json`；公开世界由 C++ `railgen` 生成，隐藏世界用 `railgen world` 预先生成。`calibrate` 用空实现测量压测器自身内存，写入 `calibration.json`。

### 锚点（公开或隐藏赛季）

正式对标的隐藏赛季使用以下重复次数：

```sh
# 强参考锚点（5 次重复）
$E evaluate --season artifacts/hidden --build $B \
  --engine strong --calibration artifacts/calibration-hidden/calibration.json \
  --out artifacts/strong --repeats 5 --jobs 4 --timeout 600

# 基线锚点（3 次重复）
$E evaluate --season artifacts/hidden --build $B \
  --engine baseline --calibration artifacts/calibration-hidden/calibration.json \
  --out artifacts/baseline --repeats 3 --jobs 4 --timeout 3600
```

公开赛季需要对比时用同样命令把 `--season`/`--calibration` 换成公开路径并换成全新 `--out`。测量阶段按安静机器要求顺序执行；所有重复测完后，`evaluate` 再用 `--jobs` 并行运行 C++ 裁判 `railv2_judge`。原始 JSONL 日志在 `result.json` 生成后可归档或清理。

锚点必须与待评分结果具有相同的 `abi_version`、`task_version`、`inputs_sha256`、`platform`、`cpus`、`compile_flags`；`evaluate.py score` 不兼容会直接报 `incompatible anchor`。没有私有强参考（未配置 `RAIL_V2_STRONG`）时无法形成正式对标分数。

## 工作区打包

打包只接受公开赛季，白名单复制头文件、空实现、负载、压测器静态库、C++ 裁判二进制和工作区脚本：

```sh
python3 tasks/railway/v2/package_workspace.py \
  --season artifacts/public --build $B \
  --out artifacts/workspace --selftest
```

工作区内的 `make check`、`make bench`、`make score`、`make time`、`make submit` 可用。`make score` 只输出未认证的本地自测值，不生成正式总分；正式总分由独立 `evaluate.py score` 计算。工作区直接调用随包的 C++ 裁判 `bin/railv2_judge`，不依赖 Python 字节码。

## 运行 Agent

运行器按你的用户身份启动 OpenCode，使用独立 HOME 和 OpenCode 权限配置（禁止网页抓取/搜索、向人提问以及工作区外文件访问）。准备仅自己可读的临时 provider 配置（例如 `chmod 600`，不要把密钥打印到日志或聊天），然后运行：

```sh
python3 tasks/railway/agent/run_opencode.py \
  --workspace artifacts/workspace \
  --out artifacts/runs/run-1 \
  --opencode /path/to/opencode \
  --model "<provider>/<model>#max" \
  --minutes 75 --recommended 60 \
  --hostname 0.0.0.0 --port 4096 \
  --opencode-config /path/to/opencode-config.json
```

省略 `--minutes`/`--recommended` 时默认就是 **75 分钟强制收卷、60 分钟推荐用时**。Web UI 监听 `--hostname`（默认 `0.0.0.0`），密码保存在 `<out>/web.txt`（权限 600）；每 30 分钟保存一次 `src/` 快照，第 60 分钟发送推荐用时提醒，第 75 分钟强制收卷。Agent 可随时 `make submit` 提前交卷，最终快照位于 `<out>/snapshots/<...>_final/src`。`run.json` 记录 `tool_version`、`model`、`variant`、`minutes`、`task_version`、`public_seed`、`cpus`、token 用量和结束原因。

## 最终评测与评分

对最终快照源码运行隐藏赛季完整评测：

```sh
$E evaluate \
  --season artifacts/hidden --build $B \
  --src artifacts/runs/run-1/snapshots/<final>/src \
  --calibration artifacts/calibration-hidden/calibration.json \
  --out artifacts/eval-run-1 \
  --repeats 5 --jobs 4 --timeout 600
```

评测输出 `result.json`、`.jsonl` 日志和每组的判定 JSON。然后直接评分：

```sh
$E score \
  --measured artifacts/eval-run-1/result.json \
  --baseline artifacts/baseline/result.json \
  --strong artifacts/strong/result.json \
  --out artifacts/eval-run-1/score.json
```

评分结果包含 `performance`、`functional`、`preference`、`memory`、`total` 和逐组测量分项。总分权重为：

- 性能 **72%**（吞吐占 70%，查询/订票/改签/退票的 p99 各占 30% 部分并等权平均）；
- 功能 **10%**；
- 偏好 **10%**；
- 内存 **8%**。

四个分项均有效时输出数值 `total` 和 `status="scored"`；任一分项缺失时 `total=null`、`status="incomplete"`，并在 `missing_components` 列出缺失项。每接口至少 10000 个样本才形成性能成绩；单场景 t1 满足率低于强参考 85% 时该场景性能记 -100、偏好与内存记 0；内存扣除 calibration 测得的压测器开销后与强参考比较。

## 裁判说明

正式评测和工作区均使用 C++20 裁判 `railv2_judge`。它按实际返回座位更新独立顺序模型：少于八次调用的重叠历史穷举全部合法线性化顺序；大历史使用保守库存包络、订单守恒与静默阶段精确检查，结果中的 `unresolved_calls` 保留未证明线性化的调用数。不把保守审计通过写成完整线性化证明。`tasks/railway/v2/tools/` 下的 Python `model.py`、`judge.py`、`audit.py` 仅保留作测试对照 Oracle，不参与正式评测或工作区打包。

`evaluate.py evaluate` 用 `--jobs` 并发运行 native C++ 裁判，`--judge-timeout` 控制单次裁判超时；测量结束后会恢复全部可用 CPU 再进行离线判定，时间测量阶段的核心约束不受影响。所有 v2 源码或文档变动都会改变 `task_version`，必须重新冻结赛季、校准、锚点和相应工作区。

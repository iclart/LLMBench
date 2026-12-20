# 铁路订票系统 ABI 2 · 当前正式主线

ABI 2 是当前正式任务：实时余票查询、区间票、原子改签、按票格部分退票、多线程并发与经营模式回放。ABI 1 的 `eval/railway_eval.py`、工作区、赛季和锚点独立保留，不可与 ABI 2 混用；版本边界见 [`../../../docs/VERSIONS.md`](../../../docs/VERSIONS.md)。私有强参考通过 `RAIL_V2_STRONG` 指定，禁止复制进公开包。

## 环境与构建

Linux 正式评测环境需要：

- CMake ≥ 3.20、支持 C++20 的 GCC（≥ 13；本仓库实测 GCC 14.2，命令名可为 `gcc14-g++`）；
- Python 3 与工作区相同的 `major.minor` 版本（当前实测为 3.12）；
- `git`、`nftables`（严格模式网络限制）；
- sanitizer 运行库：ASan/UBSan 的 `libasan8`、`libubsan`，TSan 的 `libtsan2`（包名随发行版变化）。

若发行版将 GCC 14 装成 `gcc14-g++`，可让 `g++`/`CXX` 指向它，并在 CMake 中显式指定编译器与 Python：

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_CXX_COMPILER=/usr/bin/gcc14-g++ \
  -DPython3_EXECUTABLE=/usr/bin/python3.12 \
  -DRAIL_V2_STRONG="$PWD/private/railway/v2/strong.cpp"
cmake --build build -j4
ctest --test-dir build --output-on-failure -j4
```

Windows 使用 MinGW POSIX、C++20、`-O2 -DNDEBUG`，仅作本地试跑；Windows 压测器使用 QPC 纳秒时间戳，并通过 `GetLogicalProcessorInformationEx` 选择物理核。Windows 工作线程完成后等待进程退出，主线程确认调用结束、关闭日志后调用 `ExitProcess`；Linux 正常 join。该措施不改变接口语义，也不替代 Linux 的 TSan 证据。

### 核心配置与双核评分线

`tasks/railway/eval/compare_reference.py::pin_four_cores()` 是 runner、calibration 和 evaluation 共用的核心选择逻辑：

- 可用不同物理核 **≥ 4**：每个物理核取 1 个逻辑 CPU，取前 4 个；
- 可用不同物理核为 **2 或 3**：使用最多 4 个允许的逻辑 CPU（例如 2 物理核 × 2 SMT = 4 个逻辑 CPU）；
- 少于 2 个物理核：报错，不运行计时。

**双物理核机器与四物理核机器都属于正式评分线**。实际选中的 CPU 列表记录在 `calibration.json` 和 `result.json` 的 `cpus` 字段中；`evaluate.py score` 要求 measured、baseline、strong 的 `cpus` 及其他环境字段完全一致，因此不同 CPU 配置的锚点不能交叉评分，但同一配置下的结果可以直接对比。

### Sanitizer 构建与验证证据

ASan/UBSan 与 TSan 必须分别使用独立构建目录：

```sh
cmake -S . -B build-asan -DCMAKE_BUILD_TYPE=Release \
  -DRAIL_ASAN_UBSAN=ON \
  -DCMAKE_CXX_COMPILER=/usr/bin/gcc14-g++ \
  -DPython3_EXECUTABLE=/usr/bin/python3.12 \
  -DRAIL_V2_STRONG="$PWD/private/railway/v2/strong.cpp"
cmake --build build-asan -j4
python3 tasks/railway/v2/validate.py \
  --build build-asan/tasks/railway --out evidence/asan

cmake -S . -B build-tsan -DCMAKE_BUILD_TYPE=Release \
  -DRAIL_TSAN=ON \
  -DCMAKE_CXX_COMPILER=/usr/bin/gcc14-g++ \
  -DPython3_EXECUTABLE=/usr/bin/python3.12 \
  -DRAIL_V2_STRONG="$PWD/private/railway/v2/strong.cpp"
cmake --build build-tsan -j4
python3 tasks/railway/v2/validate.py \
  --build build-tsan/tasks/railway --out evidence/tsan
```

`validate.py` 在隔离的串行 `ctest -j1` 中运行真实测试并记录 `generator_hashes`、`tests_passed`、`asan_ubsan`、`tsan`、`cross_platform_generator`，输出 `validation.json`。每个 `--out` 目录必须是新目录。sanitizer 构建会自动关闭 v1 评测器对子进程的 `RLIMIT_AS` 上限（sanitizer 需要大地址空间影子内存），TSan 测试小负载保持 20000 意图以覆盖订票变异体。`--compare <other/validation.json>` 可额外核对另一平台的生成器哈希，但跨平台一致性仅作为参考记录，**不是评分关卡**。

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

`prepare` 把世界、三个负载（`daily`、`spring`、`refund_wave`）冻结到赛季目录，并写出带文件哈希的 `season.json`；`calibrate` 用空实现测量压测器自身内存，写入 `calibration.json`。

### 锚点（公开或隐藏赛季）

正式对标的隐藏赛季使用以下重复次数（实测基线在双核机器上耗时较长）：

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

公开赛季需要对比时用同样命令把 `--season`/`--calibration` 换成公开路径并换成全新 `--out`。测量阶段按安静机器要求顺序执行；所有重复测完后，`evaluate` 再用 `--jobs` 并行运行默认的 Python 裁判。原始 JSONL 日志在 `result.json` 生成后可归档或清理，以节省磁盘。

锚点必须与待评分结果具有相同的 `abi_version`、`task_version`、`inputs_sha256`、`platform`、`cpus`、`compile_flags`；`evaluate.py score` 不兼容会直接报 `incompatible anchor`。没有私有强参考（未配置 `RAIL_V2_STRONG`）时无法形成正式对标分数。

## 工作区打包

打包只接受公开赛季，白名单复制头文件、空实现、负载、压测器静态库、裁判字节码和工作区脚本。提供 `--tsan-build` 后会把 TSan 静态库放入 `lib/tsan/`，使工作区 `make tsan` 可用：

```sh
python3 tasks/railway/v2/package_workspace.py \
  --season artifacts/public --build $B \
  --tsan-build build-tsan/tasks/railway \
  --out artifacts/workspace --selftest
```

工作区内的 `make check`、`make bench`、`make score`、`make time`、`make submit` 可用；`make tsan` 需要打包时带 `--tsan-build`。`make score` 只输出未认证的本地自测值，不生成正式总分；正式总分由独立 `evaluate.py score` 计算。工作区的 Python 主次版本必须与 `python` 命令解析到的版本一致，否则 `bin/workspace.py` 会拒绝启动。

## Agent 正式运行（`--strict`）

正式评分线使用 `--strict`，不要用默认 trial 模式生成正式成绩。Linux 上建议按以下顺序准备：

```sh
# 1. 安装 nftables；创建专用账户；把 opencode 放到 llmagent 可执行的位置
dnf install -y nftables                    # 或发行版对应命令
useradd -m -s /bin/bash llmagent
install -m 755 /path/to/opencode /usr/local/bin/opencode

# 2. 运行目录每一级都要可被 llmagent 进入（例如 /srv/llmbench）
mkdir -p /srv/llmbench/runs
chmod 755 /srv /srv/llmbench /srv/llmbench/runs

# 3. 准备仅 root 可读的临时 provider 配置（含 provider 块，不要打印密钥）
chmod 600 /root/llmbench/opencode-config.json
```

开启网络限制并运行（提供商 API 域名按实际配置替换；`models.dev` 用于模型目录）：

```sh
bash tasks/railway/agent/vm_netguard.sh enable \
  llmagent <provider-api-host> models.dev

python3 tasks/railway/agent/run_opencode.py \
  --workspace artifacts/workspace \
  --out /srv/llmbench/runs/run-1 \
  --opencode /usr/local/bin/opencode \
  --model "<provider>/<model>#max" \
  --minutes 105 --recommended 90 \
  --hostname 0.0.0.0 --port 4096 \
  --opencode-config /root/llmbench/opencode-config.json \
  --strict
rc=$?
bash tasks/railway/agent/vm_netguard.sh disable
exit $rc
```

运行器会把工作区和隔离 HOME 复制/授权给 `llmagent`，把配置设为 root 只读，检查 nftables 表存在，并禁止网页抓取/搜索、提问和工作区外文件访问。Web UI 监听 `--hostname`（默认 `0.0.0.0`），密码保存在 `<out>/web.txt`（权限 600），不要写入报告或聊天。运行器每 30 分钟保存 `src/` 快照，第 90 分钟发送推荐用时提醒，第 105 分钟强制收卷；Agent 可随时 `make submit` 提前交卷，最终快照位于 `<out>/snapshots/<...>_final/src`。`run.json` 会记录 `mode: "strict"`、`tool_version`、`model`、`variant`、`minutes`、`task_version`、`public_seed`、`cpus`、token 用量和结束原因。结束时禁用网络限制；若异常退出也要确保执行 `vm_netguard.sh disable`。

默认不带 `--strict` 的 trial 模式只适合本地调试，不生成正式评分证据。

## 最终评测与评分

对最终快照源码运行隐藏赛季完整评测：

```sh
$E evaluate \
  --season artifacts/hidden --build $B \
  --src /srv/llmbench/runs/run-1/snapshots/<final>/src \
  --calibration artifacts/calibration-hidden/calibration.json \
  --out artifacts/eval-run-1 \
  --repeats 5 --jobs 4 --timeout 600
```

评测输出 `result.json`、`.jsonl` 日志和每组的判定 JSON。合并两份 sanitizer 验证证据生成 `--checks` 文件：

```sh
python3 - <<'PY'
import json
from pathlib import Path
asan = json.loads(Path("evidence/asan/validation.json").read_text())
tsan = json.loads(Path("evidence/tsan/validation.json").read_text())
Path("evidence/checks.json").write_text(json.dumps({
    "asan_ubsan": asan["asan_ubsan"],
    "tsan": tsan["tsan"],
}, indent=2))
PY

$E score \
  --measured artifacts/eval-run-1/result.json \
  --baseline artifacts/baseline/result.json \
  --strong artifacts/strong/result.json \
  --checks evidence/checks.json \
  --out artifacts/eval-run-1/score.json
```

评分结果包含 `performance`、`functional`、`preference`、`memory`、`total`、`release` 和逐组测量分项。总分权重为：

- 性能 **72%**（吞吐占 70%，查询/订票/改签/退票的 p99 各占 30% 部分并等权平均）；
- 功能 **10%**；
- 偏好 **10%**；
- 内存 **8%**。

发布关卡为正确性（`correctness_passed`）、ASan/UBSan（`checks.asan_ubsan=true`）和 TSan（`checks.tsan=true`）三项。四项分项均有效且三项关卡通过时，结果 `status="validated"`、`total` 为数值且 `release.publishable=true`；否则 `total=null`、`status="experimental"`、`release.publishable=false`，并在 `release.missing` 列出缺失关卡。每接口至少 10000 个样本才形成性能成绩；单场景 t1 满足率低于强参考 85% 时该场景性能记 -100、偏好与内存记 0；内存扣除 calibration 测得的压测器开销后与强参考比较。

**当前不再作为评分或发布关卡的项目**：

- `pilots` / `pilot_gate`：已移除；`pilots.py` 仅保留为可选试跑脚本；
- `cross_platform_generator`：`validate.py` 仍可记录，供参考，但不是发布关卡；
- `management` 经营分项：已移除；`tools/management.py` 仅保留为可选研究工具，`--management` 不再是 `evaluate.py score` 参数，经营回放不计入总分。

## 裁判说明

`tools/model.py` 是按实际返回座位更新的独立顺序模型。少于八次调用的重叠历史穷举全部合法线性化顺序；大历史使用保守库存包络、订单守恒与静默阶段精确检查，结果中的 `unresolved_calls` 保留未证明线性化的调用数。不把保守审计通过写成完整线性化证明。

仓库提供独立 C++20 裁判 `railv2_judge`，但 `evaluate.py evaluate` 默认仍使用 Python 裁判；使用 `--judge native` 可显式启用 native 裁判。`--jobs` 控制离线裁判并发，`--judge-cpus` 可控制是否在裁判阶段恢复全部 CPU（`all`/`measured`），native 裁判另有 `--judge-timeout`。时间测量阶段的核心约束不受裁判并发影响。`railv2_tools` 只在单线程日志上与 native 裁判做自动化对照，隐藏负载上的完整差分验证尚未完成，不能据此断言两个裁判完全等价；不要在没有差分证据时把默认裁判切换为 native。所有 v2 源码或文档变动都会改变 `task_version`，必须重新冻结赛季、校准、锚点和相应工作区。

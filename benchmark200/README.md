# 生成与验收 200 条 MC-VLN 路线

在仓库根目录运行以下命令。输出目录放在源码树外，计划、静态样例、实机试跑和正式批次分别保存。

## 查看计划与静态样例

```sh
python -B -m benchmark200 plan --output ../plan
python -B -m benchmark200 sample --output ../sample --task E01-01 --seed 95800
```

正式计划含 24 类任务，简单 64 条、中等 68 条、困难 68 条，四种村庄风格各 50 条。其中 80 条组合多种能力，44 条要求原路返回，两组有重叠。每条路线配一份英文指令。`sample` 只生成地图、路线和指令并进行静态验收，不运行游戏，不计入正式结果。

## 实机试跑、生成与复验

将 `/path/to/runtime` 替换为仓库外包含 `qa_runtime/` 的可信目录绝对路径。实机录制需单独提供适配器及配套资源，包括 `measured.py`、`local_engine.py`、协议文件 `protocol/wire.json` 和 `phase-classes/PhaseReader.class`。将环境变量 `MCVLN_JAVA8` 设为 Java 8 可执行文件的绝对路径，`MCVLN_MCPREC` 设为适配器匹配的 `mcprec-6.13.jar` 的绝对路径。

```sh
python -B -m benchmark200 run --output ../smoke --runtime-root /path/to/runtime --smoke
python -B -m benchmark200 run --output ../batch --runtime-root /path/to/runtime
python -B -m benchmark200 audit --output ../batch --runtime-root /path/to/runtime
```

第一条命令试跑 E01-01（taiga，种子 95800）和 H09-06（种子 96095），两条均不计入正式批次。第二条按固定计划生成并录制参考轨迹。第三条读取同一批次的原始证据，复验所有已通过样例并重新汇总，不启动游戏。保留地图、录制目录和旁边的证据文件，以便复验。

仓库已包含[动态障碍复验脚本](verify_measured.py)。它核对每帧两次记分板读数、碰撞计数、机制状态和客户端与服务端的通行轨迹。复验会比对录制时记录的引擎与采样器摘要。引擎参考摘要固定在代码中，采样器参考摘要从可信环境的 `qa_runtime/phase-classes/PhaseReader.class` 计算。请使用录制时匹配的可信版本，保留原始证据目录。

## 统计口径

- **首条候选自动验收通过率**等于首条候选通过数除以首条候选可判定数（通过加明确拒绝）。首条候选指每个任务首次产出的完整候选。未生成候选、证据不足等情况单列，后续通过也不改写首次结果。
- **补采通过数**统计首条候选未通过或无法判定后，由后续候选通过验收的任务。配额完成率按最终通过数除以计划数计算。补齐 200 条不代表首次通过率为 100%。
- `attempts.csv` 记录逐次尝试，`accepted.jsonl` 索引通过样例，`summary.json` 按难度和任务汇总。仅对完整匹配标准计划且已补齐的批次，使用复验后的 `paper_results.md` 论文段落。论文中同时报告分子、可判定分母、缺失与不可判定数、补采数。该指标反映自动规则下的一致性和可执行性，不能据此推断人工语义准确率或模型导航成功率。

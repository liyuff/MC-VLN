# MC-VLN 数据集

正式数据集位于仓库根目录的 `dataset/`，与代码目录 `dataset_tools/` 并列。同一世界只保存一份，路线引用世界，多次执行同一条路线时各自保存一份采集。训练时从 `index.jsonl` 读取样本。每行用 `episode_id` 标识样本，以 `world_id`、`route_id`、`instruction_id` 和 `capture_id` 关联各文件。没有独立的 episode 目录或打包导出选项。

```text
dataset/
├── index.jsonl
├── worlds/world_000001/
│   ├── manifest.json
│   ├── voxels.npz
│   └── save/
│       ├── level.dat
│       └── region/
├── routes/route_000001/
│   ├── route.json
│   └── instruction.json
├── captures/capture_000001/
│   ├── capture.json
│   ├── alignment.json
│   ├── validation.json
│   ├── states.jsonl
│   ├── actions.jsonl
│   └── frames/000000.png
└── splits/
    ├── train.json
    ├── val_seen.json
    ├── val_unseen.json
    └── test.json
```

`dataset/.staging/maps/<地图名>/` 保存采集前的地图、候选路线和指令。暂存文件不会自动写入训练索引。

### 地标复核

体素模式生成的 `instruction.json` 在每句的 `landmark_mentions` 中保存预测可见的路线下标闭区间。采集时用 `states.jsonl` 的实际位置、偏航角、俯仰角，以及采集分辨率和视场角重新投影。每次录制独立保存 `alignment.json` 的 `landmark_visibility`。其中 `visible_frame_spans` 为帧号半开区间，转向参照严格截止于到达转向点之前。`best_frame` 提供抽查帧号与可见采样点的像素包围框 `[x0, y0, x1, y1)`，该框只覆盖采样点。

`validation.json` 的 `landmark_quality` 汇总达到可见比例的地标数、连续可见行程达标数和转向前可见数。可见行程不足的事件列在 `review_event_ids` 中，留待抽查。复验会重新计算并比对这些记录。结果表示参考执行者视点下的几何证据，不能证明模型看到了这些帧或认出了建筑。旧指令、仅语义模式均不要求这些字段。

新录制的序数指令还会在 `landmark_visibility[].counted_buildings` 中按顺序列出每栋建筑。例如“第四座风车”会有 4 条记录，每条只统计从计数起点和前视距离允许的位置到抵达该栋之前的帧。`checked_frame_span` 和 `visible_frame_spans` 用左闭右开区间，`visible_frames` 是达标帧数，`longest_distance` 是最长一段连续可见的水平行程（格）。`occlusion` 只统计进入视野且在检查距离内的射线，分别给出有采样点、至少一条射线受阻、全部射线受阻的帧数。转开镜头不会算作全部受阻。

`landmark_quality` 的 `counted_buildings`、`counted_visible` 和 `counted_sustained` 按各次计数汇总，原有 `mentions` 仍按指令里的地标提及计数。`ordinal_review` 给出需要抽查的事件、序号和原因，区分无可见帧（`no_visible_frames`）和连续行程不足（`brief_view`）。两种情况都保留样本。

编号在每个数据集内从 1 开始分配。原始世界、路线和指令编号在 `capture.json` 的 `source` 中。请按索引关联，避免根据编号相同推断关系。数据集整体移动后仍可读取。

## 首次采集

在仓库根目录运行。源地图目录应包含存档、地图清单和体素。源世界 ID 取目录名。旧数据集多出的二维地图会被忽略，新建或合并数据集时不再写入。实时采集还需要已生成的路线与指令，以及已配置好的 MineStudio 环境。默认写入仓库根目录的 `dataset/`，允许已有 `.staging/`。省略 `--route-id` 会采集该地图的全部路线。

```bash
MINESTUDIO_GPU_RENDER=1 xvfb-run -a python -m capture --map-dir dataset/.staging/maps/map_42 --route-id route_000006 --variant-id 0
python -m dataset_tools verify
```

每条路线保存一份英文指令，`--variant-id` 默认选 0。指令模块的 `--granularity anchor`（默认）按相邻特征点分句，`natural` 根据上下文组织英文并合并符合条件的直行段。仍可校验旧版 `decision` 录像。一个标注区间可以包含多个短句或只对应半句，字幕按 `path_span` 对齐。帧和动作区间左闭右开，转向期间保持当前句，开始下一段前进时切换。实际动作数比帧数少 1。不同粒度和新旧模板版本可在同一世界分别采集，分配独立的路线与指令编号，同一去程始终留在同一数据划分。

## 障碍与通过记录

世界清单的 `road_network.obstacles` 记录障碍占位。每个世界先核对体素和存档，再复用建筑占地、道路与障碍信息验收路线。`route.json` 中的 `path_world` 是用于特征点和句子对齐的道路中心线。仅与世界清单及行进方向核对通过的 `obstacles[].path_index` 可以引用占用的中心格。复现实走轨迹请读取采集的 `states.jsonl`。

绕行标签 `side` 为 `left`、`right` 或 `either`，`reference_side` 是专家实际应走的一侧。跳跃的两项均为 `null`。左右相对于当前行进方向。带障碍的指令用 `obstacle_hint` 标记是否明示。相同中心线的不同绕行标签和提示开关可分别入库，划分数据时仍在同一集合。

验收时重放控制器，核对实际跳跃动作、腾空过墙与落地、绕行方向和返程通道。逐次结果写入 `validation.json` 的 `obstacle_passages`。参见[混合障碍采集示例](../capture/README.md#障碍路线)。

## 增量采集与旧批次导入

已有正式数据时，默认拒绝覆盖。继续采集可显式加 `--append`。重复执行同一路线时，沿用原有世界、路线、指令编号和数据划分，每次采集都分配独立编号。新路线默认加入 `train`，若会导致跨集合泄漏则拒绝追加。

```bash
MINESTUDIO_GPU_RENDER=1 xvfb-run -a python -m capture --map-dir dataset/.staging/maps/map_42 --route-id route_000007 --append
```

旧版采集批次可通过 `build` 导入。以下示例假设 `dataset/.staging/maps/map_42/capture/index.json` 存在且其中的采集已完成。首次导入时省略 `--append`。

```bash
python -m dataset_tools build --map-dir dataset/.staging/maps/map_42 --append
python -m dataset_tools verify
```

可重复指定 `--map-dir` 来合并多个旧批次。采集保存在其他位置时，按顺序为每个地图指定一个 `--capture-dir`。同一世界的同一路线有多次采集时，参考路线和英文指令必须一致。Python 调用 `build_dataset` 时用 `append=True` 追加。

采集、导入、合并都可用 `--output-dir` 指定其他数据集。显式输出路径相对当前工作目录解析。

## 合并新批次

如果已用 `--output-dir` 分别保存多批采集，可以用 `merge` 合并。以下示例将两个独立批次写入尚无正式数据的仓库根目录 `dataset/`。目标已有数据时请用 `--output-dir` 指定新目录。`merge` 不支持 `--append`。合并时统一分配编号，复用相同世界和参考路线，保留每份采集、原始编号和已有数据划分。如果合并会引起路线或世界跨集合泄漏，命令会报错，原批次保持不变。

```bash
python -m dataset_tools merge dataset/.staging/batches/run_01 dataset/.staging/batches/run_02
python -m dataset_tools verify
```

## 读取和验收

验收会根据地图路网逐段核对锚点、编号、步长和行进方向，按路线复算序数建筑的计数依据，并检查指令中的地标、序数和方位。版本化提示按实际选择的指令难度导出。

新采集在 `capture.json` 标注 `reference_version=2`。`load_sample` 对照 `validation.json` 的 `sha256` 检查地图清单、`voxels.npz`、`save/` 下全部文件的相对路径与内容、路线、指令、采集元数据和对齐记录。完整验收还会核对状态、动作和帧。原始文件的空白和换行变化也会改变校验值。

第 1 版的校验值未覆盖体素和存档，读取时额外运行 `verify-map`。没有版本号的数据会重新验收该样本和世界。旧采集保持原样，按原有地标记录复验。若出现不一致，请恢复对应文件或从已核对的来源重新导出。

```python
from dataset_tools import load_sample

sample = load_sample("dataset", "episode_000001")
print(sample["instruction"]["text"])
print(sample["route"]["path_world"][0])
print(sample["capture_dir"] / "frames" / "000000.png")
print(sample["alignment"]["sentences"][0]["frame_span"])
```

`states.jsonl` 中的 `image_path` 相对于当前采集目录。验收会检查世界存档、体素、清单、参考路径、指令区间、帧和动作、索引引用及数据划分。新批次默认先把全部样本编号放入 `train.json`，其余三个列表为空。正式划分后重新运行 `verify`。每个样本只分配一次，同一路线的多次采集留在同一集合。`val_seen` 使用训练世界中的其他路线，`val_unseen` 和 `test` 使用相互独立且训练时未见过的世界。

## 预览和应用划分

建议在各批采集和合并完成后再划分。先预览计划，确认四组样本数、无法单独留出已见验证路线的世界 `no_val_seen` 和划分摘要 `assignment_sha256`。下面的示例各留一张独立底图给未见验证集和测试集，至少需要三张不同底图。

```bash
python -m dataset_tools split dataset --test-worlds 1 --val-unseen-worlds 1 --seed 42 --overlap 0.8
python -m dataset_tools split dataset --test-worlds 1 --val-unseen-worlds 1 --seed 42 --overlap 0.8 --apply
python -m dataset_tools verify dataset --overlap 0.8 --audit
```

两项底图数需显式指定，允许为 0。以道路中心线、宽度和建筑占地识别同一底图，忽略世界编号、道路方向、种子和障碍状态。缺少几何信息的旧数据只能按世界编号区分。同一底图的不同存档一起划入训练世界、未见验证集或测试集。普通验收也会核对这项隔离条件。

训练世界内按去程的相邻网格步分组，反向走同一路段也计入重合。共用步数除以较短去程的步数，达到阈值的路线放进同一组，共用路线串联的组也会合并。同路线的多次录制、不同措辞和往返版本留在一起。每张符合条件的训练底图优先选一组较小的路线放入 `val_seen`，对应的每个世界都要有其他路线留在 `train`。不满足时保留训练数据并列入 `no_val_seen`。指定 `--no-val-seen` 可省略这一步。复验时加上相同的 `--overlap`，检查训练集和已见验证集之间的道路重合。

只有显式加 `--apply` 且划分确有变化时才替换 `splits/`，原目录保存在输出的 `previous_splits` 路径。索引、世界、路线和录制文件保持原样。回退时先确认索引自划分以来没有新增或更改，保留当前 `splits/` 副本，恢复原目录后再运行 `verify`。

## 按录制参数复核

`verify --audit` 按实际分辨率、实际垂直视场角、指令规划视场角和地标特征版本汇总录制数、帧、动作、可见性及计数建筑。可见性只统计有证据的录制，覆盖范围见 `assessed`。同一条路线录制多次时每次单独统计。`distinct_outbound_paths` 按世界编号和去程网格序列去重。

验收对每帧 PNG 的原始字节计算摘要，完整解码同一份字节并按帧号汇总。较长录像最多用 4 个线程解码，超高清帧会减少并发数。新旧版本采用相同的帧摘要顺序。

`review` 列出需要复核的样本和事件，例如录制与规划视场角不符、缺少视场角或体素复核、旧版序数缺少逐栋记录、地标可见行程不足。复核标记不会删除或移动样本。生成正式训练集前，请按事件检查对应的帧和指令。

旧的体素录制沿用生成时的规则验证。若指令提到双塔、双瀑布等成对地标，`--audit` 还会用第 2 版特征检查重算相应片段，结果单列在 `legacy_pair_rechecks`。两部分未能同时持续可见时会标记 `paired_feature_not_sustained`。原报告、原有可见性计数和帧保持不变。生成器已标明文字重复的样本会带有 `duplicate_wording`。

# MC-VLN

在 Minecraft Java 版 1.16.5 中生成导航地图、路线和英文指令，采集第一人称轨迹并评测视觉导航模型。所有主模块都放在仓库根目录。运行下列命令前，请先进入仓库根目录。

| 模块 | 用途 |
| --- | --- |
| [world_generation](world_generation/README.md) | 选取建筑和装饰，生成并检查地图 |
| [route_generation](route_generation/README.md) | 构建路网，搜索和筛选路线 |
| [instruction](instruction/README.md) | 计算地标可见性，生成和复验英文指令 |
| [difficulty](difficulty/README.md) | 按路线、指令、环境、障碍和记忆难度联合生成 |
| [benchmark200](benchmark200/README.md) | 按 24 类任务生成 200 条路线，实机验收、补采并统计首条候选通过率 |
| [capture](capture/README.md) | 采集第一人称画面、位姿和动作 |
| [dataset_tools](dataset_tools/README.md) | 构建、合并和校验数据集，生成数据单独存放在 `dataset/` |
| [api_eval](api_eval/README.md) | 运行视觉模型导航评测 |
| [dev_ui](dev_ui/README.md) | 在浏览器中生成地图与指令、检查路线、配置采集与评测、查看任务和回放 |
| [common](common/) | 共享相机参数、通行规则、机关、障碍标注和批次路径 |

在 [world_generation/templates/](world_generation/templates/) 中保留 301 份经典结构。默认按 [recognizable.json](world_generation/recognizable.json) 中的模板 ID 和英文名称采样，关闭建筑序数。需要“右侧第四座风车”等计数任务时加 `--ordinal-mode on`。

可单独启用 `--landmark-set expanded`（雪地、沙漠各增加 6 个候选地标）和 `--wording-set expanded`（扩展英文表达）。新地图的道路和桥面等高，`--block-layout irregular` 或 `ring` 可以改变街区布局。桥梁、Y 形岔路和指定去程必经路段的用法见[组合生成示例](difficulty/README.md#可选地标街区与路网)。不加这些参数时继续使用经典模板、原版英文、规则街区和平地。

## MC-VLN Studio 本地工作台

在 Windows 文件资源管理器中双击 [start_ui.cmd](start_ui.cmd)，或在仓库根目录运行 `python -B -m dev_ui --open-browser`。默认打开[本机工作台](http://127.0.0.1:8765/)。

在「路线生成」选地图和难度，点击「生成路线」。进入「路线检查」可切换第一人称模拟和路线图，点击英文句子定位路段。另有「实机采集」「模型评测」「实验分析」三个页面。常用设置直接可见，详细约束可以展开，完整命令、任务记录和日志保留在「命令工作台」。初次使用、依赖和历史回放见[工作台指南](dev_ui/README.md)。

## 生成与评测设置

- 风格参数、采样关键词、适用环境和配额统一使用主分支的风格合并逻辑。保留原始模板 ID 和 `source_style`，用于回查模板来源。
- 起步后首次转弯如果正对丁字路口，需先直行至少 6 格。该限制不适用于所有转弯。
- API 评测默认使用 `--eval-mode daily`，按与目标的距离变化判断是否提前结束。正式评测可用 `--eval-mode benchmark` 关闭这项早停。
- 新生成的英文指令默认使用 v4 语言模板。单程路线以建筑入口为终点时，指令要求停在入口正前方。转弯点可以在建筑之前、之后或与它并排。建筑序数已经包含左右方向时，转弯短语只写一次方向。复验旧文件时按文件记录的模板版本还原句子，支持 v3 和房屋版 v4 使用的 v2 语言模板。
## 同时生成地图、路线和分档指令

在项目根目录运行，使用新的空目录。`--difficulty` 接受 `easy`、`medium`、`hard`，默认 `medium`。路线、指令、环境、障碍和记忆可分别覆盖。下面先预览“短路线、难指令、记忆回程”的设置，再生成一批中等难度样例。

```bash
python -m difficulty --difficulty easy --instruction-difficulty hard --memory-difficulty hard --plan-only
python -m difficulty --difficulty medium --seed 620100 --route-seed 42 --instruction-seed 42 --num-routes 3 --map-dir dataset/.staging/profiles/medium
```

详见[难度参数、验收与复用地图](difficulty/README.md)。已有路线可单独使用[最近道路指令](instruction/README.md)，例如在指令命令中加入 `--instruction-difficulty medium`。原有分步入口省略难度参数时沿用原来的生成规则。

## 生成一张平原地图和 10 条英文指令

在项目根目录运行。离线生成使用 Python 3.10 以上版本、NumPy 1.26.4 和 nbtlib 2.0.4。完整的游戏采集环境另见 `requirements.txt`。

```bash
python -m world_generation generate --seed 42 --style plains
python -m route_generation --map-dir dataset/.staging/maps/map_42 --num-routes 10 --seed 42
python -m instruction --map-dir dataset/.staging/maps/map_42 --seed 42
python -m instruction --map-dir dataset/.staging/maps/map_42 --verify-only
```

也可使用 `python generate_filtered.py --seed 42 --style plains`。这个快捷入口调用同一个地图生成器。生成器会保护已有地图。复用种子时请用 `--output-dir` 选择空目录，并把后续命令中的 `--map-dir` 改成对应路径。

地图中的 `manifest.json` 记录建筑、道路、入口和障碍物。路线模块直接读取这份清单，指令模块用 `voxels.npz` 检查地标的可见性。若有路线未通过地标要求，生成器可能另存补采批次。请使用终端最后输出的配套路线和指令，避免把不同批次拼在一起。

## 草原和平原

| 生成风格 | 可接受的参数 | 已选模板数 |
| --- | --- | ---: |
| 平原 | `plains` 或 `savanna` | 144 |
| 沙漠 | `desert` | 47 |
| 雪地 | `snowy` | 39 |
| 针叶林 | `taiga` | 68 |
| 通用地标 | 由配额或地标主题选择 | 3 |

平原池包含原平原 98 个、草原 46 个，其中共 79 个叫 `the house`。默认每张地图只选一种建筑风格。种子和其余配置相同时，两个平原参数产生相同的布局。清单把生成风格记入 `style`，把原始风格记入 `source_style`。风格配额中两个名称的数量相加。这里合并的是建筑采样分组，世界仍使用超平坦地形。

## 生成“第几个相同建筑”

在根目录运行。以下命令生成两条路线，每条都包含“第四座风车”，并从磁盘复验最后的英文指令。

```bash
python -m difficulty --difficulty easy --style plains --seed 42 --ordinal-mode on --ordinal-template windmill --ordinal-count 4 --num-routes 2 --map-dir dataset/.staging/wind4
```

| 设置 | 场景模板池 | 指令约束 |
| --- | --- | --- |
| `--ordinal-mode off`，默认 | 全部 301 个模板 | 不使用建筑序数，保留其他地标、道路和方向描述 |
| `--ordinal-mode on` | 排除 176 个普通房屋模板，剩余 125 个 | 每条路线的每个指令版本都需要至少一个通过可见性检查的同模板建筑序数 |

模板池仍按风格、主题、配额和装饰物用途筛选。只加开关时，根据种子选择目标，在同侧尽量安排四座，指令从第二座起按实际经过数量描述。可选的 `--ordinal-template` 接受审核英文名称或完整模板 ID。一个名称有多种造型时先按种子定下一个 ID。`--ordinal-count N` 要求最终说出第 N 个，N 至少为 2。条件冲突或路线不合格时会报告原因，保留原约束。

从起点或最近一次转向开始，左、右分别计数。直穿路口继续计数，转弯或掉头重新开始。前面必须有恰好 N−1 个不同实例，和目标的模板、配色及名称一致。顺序不清、同侧混入其他同名模板，或任何一座在经过前未连续可见，都不能使用该提示。最终文本可提示转弯或直行经过，例如 “Make a right turn when you are alongside the fourth windmill on your right.”

分步生成时把同样的选项交给 `python -m world_generation generate`。路线和指令阶段读取地图的设置。切换模式、模板或指定序号需要换地图目录。仅修改路线或语言种子可用 `--reuse-world`。同一种子及完整配置可复现。体素可见性是几何估计，不能保证人眼或模型能认出建筑。

## 复用同一张地图

[WorldContext](common/world_context.py) 在一次任务中复用场景、建筑范围、入口、道路及锚点、路口、障碍和可见性索引。图与通行设置匹配，体素索引同时区分相机和可见性参数。改动地图后重新加载。转弯、左右侧、序数和最终英文随路线计算。

```python
from common.world_context import WorldContext
from route_generation import RouteConfig, generate_routes
from instruction import InstructionConfig, generate_instructions, verify_instructions

world = WorldContext.load("dataset/.staging/maps/map_42")
routes = generate_routes(RouteConfig.from_world(world, num_routes=2, seed=42), world=world)
config = InstructionConfig(world.map_dir, routes_path=routes.routes_path, seed=42)
batch = generate_instructions(config, world=world)
world.release_visibility()
verify_instructions(InstructionConfig(**batch.config))
```

### 旧地图中的房屋序数

没有 `ordinal_mode` 的旧清单继续按其原有 `ordinal_house`、`counted_house_ids` 和 `counted_house_indices` 规则复验。以下为旧数据示例。

完整压缩包的 `examples/plains/routes/batch_000002/instructions/instructions.json` 中，`route_000009` 在第 177 步转向后，依次在左侧遇到第 186 步的 `bldg_007`、第 199 步的 `bldg_020` 和第 213 步的 `bldg_006`。实际生成的转弯指令如下。

> Make a left turn when you are alongside the third house on your left.

可在根目录运行 `python -m instruction --map-dir examples/plains --verify-only` 复验这批示例。示例只含生成地图、路线和英文指令，没有游戏录像。

另一个示例 `examples/mixed` 包含 5 条同时经过斜向道路和障碍物的路线。可用 `python -m instruction --map-dir examples/mixed --verify-only` 复验。该示例使用种子 43，仅在生成这组示例时将 `RouteConfig.max_sampling_attempts` 从 1000 调到 4000。程序默认值、路线长度、地标要求和起步限制都保持不变。

## 调整模板

需要指定更小的候选集合时，复制 `world_generation/recognizable.json` 并按模板 ID 同步调整 `keep`、`names` 和 `attributes`，然后运行 `python -m world_generation generate --template-selection <清单路径>`。审核字段及兼容方式见[模板库说明](world_generation/README.md)。

`--all-templates` 跳过命名清单，使用当前库中可用的结构和原名。内置经典库有 301 份，显式启用扩展地标后共 313 份。自备库可用 `--library` 指定，需要自定义名称时另传与之匹配的清单。废弃建筑可用 `--theme frontier_abandoned`。

## 检查代码

在仓库根目录运行主模块测试，再在世界生成目录运行地图测试。

```bash
python -B -m unittest discover -s . -t . -v
cd world_generation
python -B -m unittest discover -s generation/tests -t . -v
```

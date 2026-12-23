# MC-VLN

在 Minecraft Java 版 1.16.5 中生成导航地图、路线和英文指令，采集第一人称轨迹并评测视觉导航模型。所有主模块都放在仓库根目录。运行下列命令前，请先进入仓库根目录。

| 模块 | 用途 |
| --- | --- |
| [world_generation](world_generation/README.md) | 选取建筑和装饰，生成并检查地图 |
| [route_generation](route_generation/README.md) | 构建路网，搜索和筛选路线 |
| [instruction](instruction/README.md) | 计算地标可见性，生成和复验英文指令 |
| [difficulty](difficulty/README.md) | 按路线、指令、环境、障碍和记忆难度联合生成 |
| [capture](capture/README.md) | 采集第一人称画面、位姿和动作 |
| [dataset_tools](dataset_tools/README.md) | 构建、合并和校验数据集，生成数据单独存放在 `dataset/` |
| [api_eval](api_eval/README.md) | 运行视觉模型导航评测 |
| [common](common/) | 共享相机参数、通行规则、机关、障碍标注和批次路径 |

在 [world_generation/templates/](world_generation/templates/) 中保留 301 份已审核的结构。生成器按 [recognizable.json](world_generation/recognizable.json) 中的模板 ID 和英文名称采样。176 份模板统一使用 `the house`，沿途以左右方位和序号区分。

## 生成与评测设置

- 风格参数、采样关键词、适用环境和配额统一使用主分支的风格合并逻辑。保留原始模板 ID 和 `source_style`，用于回查模板来源。
- 起步后首次转弯如果正对丁字路口，需先直行至少 6 格。该限制不适用于所有转弯。
- API 评测默认使用 `--eval-mode daily`，按与目标的距离变化判断是否提前结束。正式评测可用 `--eval-mode benchmark` 关闭这项早停。
- 新生成的英文指令使用 v3 语言模板。转弯点可以在建筑之前、之后或与它并排。房屋序数已经包含左右方向时，转弯短语只写一次方向。复验旧文件时按文件记录的模板版本还原句子，支持房屋版 v4 使用的 v2 语言模板。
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

## 房屋怎样计数

路线从起点或最近一次转向开始，按行进方向分别统计左侧和右侧的房屋。直穿路口继续计数，拐弯或掉头后重新计数。门前支路的连接点优先于建筑中心投影。两栋的沿路范围重叠而顺序不确定时，放弃该侧从此处开始的序号。联排住宅、风车、灯塔等保留独立名称。

地图只保存基本名称与 `ordinal_house` 标记。事件中保存 `counted_house_ids`、`counted_house_indices` 和计数起点。体素模式还保存 `counted_visible_spans`。例如要用右侧第二栋房屋提示转弯，第一栋和第二栋都必须在分别经过之前满足连续可见条件。只读复验会重新生成事件和指令。体素判断不能替代游戏里的第一人称回放。

完整压缩包的 `examples/plains/routes/batch_000002/instructions/instructions.json` 中，`route_000009` 在第 177 步转向后，依次在左侧遇到第 186 步的 `bldg_007`、第 199 步的 `bldg_020` 和第 213 步的 `bldg_006`。实际生成的转弯指令如下。

> Make a left turn when you are alongside the third house on your left.

可在根目录运行 `python -m instruction --map-dir examples/plains --verify-only` 复验这批示例。示例只含生成地图、路线和英文指令，没有游戏录像。

另一个示例 `examples/mixed` 包含 5 条同时经过斜向道路和障碍物的路线。可用 `python -m instruction --map-dir examples/mixed --verify-only` 复验。该示例使用种子 43，仅在生成这组示例时将 `RouteConfig.max_sampling_attempts` 从 1000 调到 4000。程序默认值、路线长度、地标要求和起步限制都保持不变。

## 调整模板

需要指定更小的候选集合时，复制 `world_generation/recognizable.json` 并同步调整 `keep` 和 `names`，然后运行 `python -m world_generation generate --template-selection <清单路径>`。使用 `the house` 的建筑会参与序数计数。

`--all-templates` 跳过命名清单，使用当前库中可用的结构和原名。内置库的范围仍为 301 份。自备库可用 `--library` 指定，需要自定义名称时另传与之匹配的清单。废弃建筑可用 `--theme frontier_abandoned`。

## 检查代码

在仓库根目录运行主模块测试，再在世界生成目录运行地图测试。

```bash
python -B -m unittest discover -s . -t . -v
cd world_generation
python -B -m unittest discover -s generation/tests -t . -v
```

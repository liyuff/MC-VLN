# MC-VLN 模板库与世界生成

这个项目用 Minecraft Java 版 1.16.5 的原生结构生成导航实验地图。项目自带 554 个模板，包括 296 个原版结构和 258 个自定义结构。原始索引含 542 个候选和 12 个道路组件。两个并排双屋模板已停用。生成器默认读取同目录的 `recognizable.json`，使用已选的 301 个模板及其导航名称。

平原与草原共用 `plains` 模板池，旧参数 `--style savanna` 仍然有效。另有沙漠、雪地和针叶林三种生成风格。具体用法见[根目录说明](../../README.md)。

## 快速生成一张地图

依赖由主项目根目录的 `requirements.txt` 统一管理。离线生成使用 `nbtlib==2.0.4` 和 `numpy>=1.24,<2`。安装主项目依赖后，从仓库根目录进入 `mcvln/world_generation/` 运行以下命令。省略 `--output-dir` 时，地图写入仓库根目录下的 `dataset/.staging/maps/map_<seed>/`。

每次生成新世界时，直接运行下面的命令。输出会显示种子、各风格的主体建筑数量和地图目录。

```shell
python -m generation generate
```

每张新地图只使用一种建筑风格。未指定风格和配额时，生成器按种子从平原（`plains`）、沙漠（`desert`）、雪地（`snowy`）和针叶林（`taiga`）四类中等概率选一类，再抽取模板。指定 `--style plains` 可固定为平原。

平原共用原平原和热带草原的模板池。原始索引中这两组有 177 和 74 条记录，合并后共 251 条，其中 160 条为主体建筑模板。默认审核清单中平原 98 条、草原 46 条，合计 144 条。两组建筑可以在同一张单风格地图上出现，没有固定配比。配额、废弃建筑和自动装饰也使用合并分类。新地图统一写入 `plains`，原始模板 ID、结构路径和模板库文件保持不变，旧地图仍可读取。

旧参数 `--style savanna` 会按 `plains` 处理。配额中的 `savanna` 同样映射为 `plains`，同时指定两个键时数量相加。由于候选集合已改变，旧种子重新生成的建筑和布局可能变化。复现实验时请保留原地图和生成器版本。

新地图的主路和支路默认铺平滑石头（`minecraft:smooth_stone`）。复现旧地图时，用 `--road-block minecraft:stone_bricks` 铺石砖，或用 `--road-block minecraft:grass_path` 铺土路。已有地图保留原路面。

使用 `--quota` 时只在能同时满足配额的风格中选择。手动固定的风格和配额冲突时会报错。显式要求的无风格特殊结构仍可使用。普通（默认 `single_style`）、废弃建筑（`frontier_abandoned`）、地标（`landmark_expedition`）和自动模式（`auto`）都遵守单风格限制。旧的 `mixed_style` 地图仍可校验。生成新图时请删除旧配置中的 `"theme": "mixed_style"`，或改为 `"theme": "single_style"`。

### 室外地表和自然装饰

新图默认按实际建筑风格选择地表。覆盖率按扣除建筑及其外侧 2 格、路面及其外侧 3 格、主路交叉点周围 8 格后的可用空地计算，数量取整。调大 `--border-margin` 只扩展地面，不会改变原区域或给额外留白添加装饰。

| `--environment` | 地面 | 装饰 | 覆盖率 |
| --- | --- | --- | ---: |
| `snowy` | 雪块 | 1 至 3 层薄雪 | 20% |
| `taiga` | 灰化土 | 蕨、红蘑菇和棕蘑菇 | 16% |
| `plains` | 草方块 | 草丛和野花 | 16% |
| `desert` | 沙子 | 枯灌木和仙人掌 | 5% |
| `savanna` | 砂土 | 草丛 | 9% |

`--environment auto` 为默认值。可单独固定地表，例如 `--style plains --environment savanna`。旧参数 `--style savanna` 仍是平原建筑池的别名。复现无自然装饰的旧草地方块地面时使用 `--environment legacy`。已有地图可直接校验，不会被改写。

自然装饰使用独立随机序列，只占地面上方一格，不计入建筑或街景地标。清单 `world.natural_decor` 和生成回执记录环境、覆盖率、可用格数、总数与方块状态统计。校验时按种子重建位置，逐格核对体素和游戏存档。

### 用 JSON 配置生成

可以直接使用 [平原斜路示例](examples/plains_diagonal.json)。在 `mcvln/world_generation/` 下运行以下命令。

```shell
python -m generation generate --spec examples/plains_diagonal.json
python -m generation verify-map --map-dir ../../dataset/.staging/maps/map_100
```

JSON 字段使用下划线。命令行的同名参数优先，例如加 `--seed 101` 可另存到 `map_101`。省略 `style` 时自动选一种风格。省略 `seed` 时随机生成种子。已有非空目录默认不会被覆盖。

在 `plaza_grid` 中将 `road_geometry` 设为 `diagonal` 可加入 45° 连接道路。`max_diagonal_roads`（命令行 `--max-diagonal-roads`）是每张地图的斜路上限，范围 1～12，默认 12。设为 6 可沿用旧上限。实际数量受可用空间和避让条件限制。只需正交道路时用 `orthogonal`（默认）。每条路线经过几段斜路由 `route_generation` 单独控制。

生成新地图时，[入口清单](frontage.py)中的 58 个模板统一使用地图路面。建筑记录中的 `approach_inset` 表示支路伸入占地的长度，按模板分别为 2～6 格。路线和评分使用支路的新端点。

其中 38 个宽入口继续铺设 2 格宽的支路。另 20 个村庄模板以地面主门为准，支路在建筑外宽 2 格，进入占地后收窄到 1 格，直达门外相邻的方块。最后 2～3 格沿用地图路面，避开围栏、花草和火把。支路的 `cells_xz` 记录实际铺路范围，`bbox_xz` 是外包矩形。双门建筑保留两扇门，只把接路的主门作为导航入口。副门短路、制革厂和针叶林武器铺的横向草径恢复为当地地表。庭院学校、两种沙漠小屋 7、雪原渔夫小屋和热带草原神庙保留原样。

只替换清单中位置和方块状态都匹配的路面。三联粮仓仍向内铺 4 格，保留干草堆和屋檐。石磨坊和砖烟囱将第二列铺在净空充足的一侧。联排住宅未接入路网的门前短路恢复为当地地表，不增加岔路。院内铺装、建筑主体和装饰保留。

原始模板和旧地图不变。重新生成地图后请配套生成路线和指令，经过这些入口的路线长度可能变化。

### 固定种子复现

以下使用固定种子 42 演示当前版本的复现流程。指定风格、配额和路网参数时，复现时也应保留这些参数。

```shell
python -m generation generate --seed 42
python -m generation verify-map --map-dir ../../dataset/.staging/maps/map_42
```

这会生成一张有 60 栋主体建筑的广场街区地图。校验命令从磁盘重新读取地图，检查世界存档、体素数组和语义清单是否一致。固定种子、模板库、审核清单和生成参数可以复现同一布局。

同一地图种子默认对应同一目录。目录已有内容时，生成器默认拒绝覆盖。若要保留种子 100 的两种布局，可分别指定新目录，后续把对应目录传给 `--map-dir`。

```shell
python -m generation generate --seed 100 --topology plaza_grid --output-dir ../../dataset/.staging/maps/map_100_grid
python -m generation generate --seed 100 --topology multi_cluster --output-dir ../../dataset/.staging/maps/map_100_clusters
```

只想换一批路线时，可直接对原地图重复运行路线生成命令。地图生成的 `--overwrite` 会替换整个地图目录，原有路线和指令也会随之移除。

| 在仓库根目录的 `dataset/.staging/maps/map_42/` 中 | 内容与用途 |
| --- | --- |
| `world/` | Minecraft 世界存档，包含 `level.dat` 和 `region/*.mca`。将这个目录交给游戏或模拟器加载。 |
| `voxels.npz` | 方块网格、原点和调色板。网格按 `(X, Y, Z)` 排列，用于世界一致性验收和地标可见性判断。 |
| `manifest.json` | 出生点、世界边界、建筑位置与朝向、入口坐标和路网。`route_generation` 从清单读取世界边界、建筑占地、入口、道路拓扑和障碍物。 |

### 生成有固定障碍的地图

默认的 `--obstacle-mode none` 保留原地图布局和清单格式。选择其他模式后，生成器在三格宽主路的直线路段中点放置障碍。障碍随世界保存，同一世界里的所有路线共享这些方块。绕行方向和是否在指令里提示障碍由后续模块决定。

```shell
python -m generation generate --seed 42 --obstacle-mode mixed --output-dir ../../dataset/.staging/maps/map_42_mixed
python -m generation verify-map --map-dir ../../dataset/.staging/maps/map_42_mixed --json-stdout
```

| 参数 | 默认值 | 含义 |
| --- | --- | --- |
| `--obstacle-mode` | `none` | `bypass` 占路中央一格，左右各留一格通行。`jump` 沿道路横向铺满三格，高一格。`mixed` 交替放置两类障碍。 |
| `--obstacle-density` | `1.0` | 对满足间距的候选点，按此比例选取并向上取整，范围为 (0, 1]。混合模式至少选两处，其余有障碍模式至少选一处。 |
| `--obstacle-min-spacing` | `20` | 障碍中心之间的最小直线距离，至少 15 格。 |
| `--obstacle-min-anchor-distance` | `11` | 障碍中心到任一道路节点的最小直线距离，至少 9 格。 |

每段路至多一处障碍，沿路前后各留七格净空。优先选择内部主路，场地不足会尝试外环。候选点仍不足时会报错，可增加建筑数或适当调低间距。实际数量由道路布局决定，可从生成清单中查看。

生成器按世界种子分别打乱两类模板的顺序，每类用完六款再重新洗牌。模板选择与障碍选点相互独立。

| 绕行模板 | 跳跃模板 |
| --- | --- |
| 橡木柱 `oak_post` | 橡木矮墙 `oak_barrier` |
| 南瓜稻草人 `scarecrow` | 红白路障 `road_barrier` |
| 花盆书架 `flower_bookshelf` | 干草捆 `hay_bales` |
| 铁砧台 `anvil_stand` | 苔石矮墙 `mossy_wall` |
| 木柱箭靶 `target_post` | 横排原木 `log_row` |
| 积雪冰柱 `ice_pillar` | 红砖熔炉 `brick_kiln` |

有障碍时，`manifest.json` 的 `road_network.obstacles` 记录每处障碍的 ID、路段、轴向、中心坐标、动作类型和模板 ID（`template_id`）。`blocks` 中的坐标与 `block_states` 中的方块状态按下标一一对应。`material` 仅记录首个方块的基础 ID。旧地图缺少模板 ID 和逐格状态时，仍按原有橡木柱或橡木矮墙读取。

`verify-map` 检查这些记录与真实体素和世界存档是否一致。建筑占地外的地面必须有支撑，脚部与头部的占位必须有障碍记录，侧门连接经过的空地也遵守该规则。

## 从地图生成长路线

| 模块 | 输入 | 默认输出（采集前均相对地图目录） |
| --- | --- | --- |
| `world_generation` | 模板库、生成参数 | `world/`、`voxels.npz`、`manifest.json` |
| `route_generation` | `manifest.json` | 每次新建 `routes/batch_000001/` 等编号目录，保存 `routes.json` 和 `generation_report.json` |
| `instruction` | `manifest.json`、体素模式使用的 `voxels.npz`、选中批次的 `routes.json` | 同一批次下的 `instructions/instructions.json`（英文导航指令） |
| `capture` | 地图清单、体素、`world/`、路线和指令 | [数据集](../dataset/README.md)的 `dataset/index.jsonl`、共享世界、参考路线与采集结果 |

上面的示例地图位于仓库的 `dataset/.staging/maps/map_42/`。从**仓库根目录**运行以下命令，直接从清单采样长路线。

```shell
python -m mcvln.route_generation --map-dir dataset/.staging/maps/map_42 --num-routes 10 --seed 42
```

指令和采集模块默认使用编号最大的已完成路线批次。坐标约定、批次选择和采样参数见[路线生成 README](../route_generation/README.md)。

## 模板库与世界生成怎样配合

```text
Minecraft 1.16.5 JAR
    ↓ mc_template build
mc_template/library/       可重复使用的模板库
    ↓ generation generate
../../dataset/.staging/maps/map_42/    本次生成的地图
```

| 目录 | 职责 |
| --- | --- |
| `mc_template/` | 提取结构 NBT，分析材料和入口，构建、筛选和校验模板库。模板相关测试在 `mc_template/tests/`。 |
| `mc_template/library/` | `structures/` 保存原始 NBT，`templates.json` 是完整索引，`worldgen_templates.json` 是候选索引，`metadata.json` 记录来源和统计。 |
| `generation/` | 从模板库挑选建筑、旋转并布局、铺设道路、导出和校验地图。地图相关测试在 `generation/tests/`。 |
| `utils/` | 两个模块共用的 NBT 解码、方块常量、默认路径和命令行辅助代码。 |

### 重建或更换模板库

以下模板命令均在 `mcvln/world_generation/` 目录运行。检查内置模板库是否完整，可以单独运行：

```shell
python -m mc_template verify
```

内置扩展库合并了 MC_Template 的自定义结构和原版库的全部 296 个生成候选。同步时请保留其中 85 个废弃建筑、13 个废弃传送门、8 个沉船和 6 个营地组件，确保 `structures/` 与三份 JSON 索引一同更新，再运行上面的校验。地图清单中 `source_building_ref` 记录模板原名，`building_ref` 与 `name_en` 使用审核后的英文名称。仅用 JAR 构建只会得到原版库，请使用单独的输出目录以保留内置扩展库。

如果要从自己的 Minecraft 1.16.5 JAR 重建模板库，可把 JAR 放到 `mc_template/assets/minecraft.jar`，或将下一条命令的 `--jar` 改为实际路径。以下示例把模板导出到新目录，并让地图生成器读取这份库。

```shell
python -m mc_template build --jar mc_template/assets/minecraft.jar --output ../../dataset/.staging/custom_library
python -m mc_template verify --output ../../dataset/.staging/custom_library
python -m generation generate --library ../../dataset/.staging/custom_library --output-dir ../../dataset/.staging/maps/custom_demo --seed 42
```

修改候选筛选规则后，可用 `python -m mc_template filter --output ../../dataset/.staging/custom_library` 从已有模板库重建候选索引。省略模板命令的 `--output` 或地图命令的 `--library` 时，两边都使用 `mc_template/library/`。

### 调整地图

内置库的常规配额优先选择普通模板。可以在对照实验中通过 `--all-templates --quota '{"shipwreck":1,"windmill":1}'` 同时指定沉船和风车。选择 `--theme frontier_abandoned` 时，地图至少包含一栋废弃建筑。如果指定风格缺少废弃模板，或配额占满所有位置且与主题冲突，生成器会说明原因并停止。使用 `auto` 时会避开无法保证废弃建筑的组合。

原版建筑及装饰属于乡村（`rural`），`mcvln:` 建筑及街景属于城市（`urban`）。所有道路拓扑都支持混合布局。默认的 `--district-layout auto` 根据种子随机选择下列六种布局之一，同一种子可复现相同选择。也可以直接指定布局，例如 `--district-layout rural_north`。

| 分区方式 | 可选布局 |
| --- | --- |
| 东西 | `rural_west` 乡村在西，`rural_east` 乡村在东 |
| 南北 | `rural_north` 乡村在北，`rural_south` 乡村在南 |
| 中心与外围 | `rural_center` 乡村居中，`urban_center` 城市居中。以原点为中心，按 `max(abs(x), abs(z))` 划分方形区域 |

两区之间至少留出 7 格无建筑的空间，主干道保持连通。混合地图的中央广场为公共路口，原版村庄中心放在乡村区。只有一类主体建筑时，自动装饰也只从该区选取，显式配额仍优先。`manifest.json` 用每个实例的 `district` 标记所属区域，仅在混合地图中用 `world.district_layout` 记录实际布局。缺少该字段的旧地图仍可校验。

默认的 `--topology plaza_grid` 在中心广场四周布置街区，用方形外环连接四边。按主体建筑数 1–10、11–25、26–45、46–60 分别生成 1×1、2×2、3×3、4×4 街区。道路间距由模板占地估算，地块不足时同时扩大两个方向并重新排布。随机种子决定内部街道偏移、建筑选择和朝向。

新世界按建筑和道具的实际占地、主路和支路的完整宽度分别计算 X、Z 范围。`--border-margin` 默认及最小值为 4 格。四边向外对齐到 16 格区块，因此默认每侧实际留白为 4～19 格。存档和体素使用同一范围。可用 `--border-margin 16` 复现旧版留白。更换留白不移动建筑和道路，网格原点可能变化，请使用同一地图生成配套路线。

选定街道与地块后，生成器按主入口的室外方向（`outdoor_facing`）旋转建筑，使其朝向接入支路。门方块的方向（`door_facing`）可能指向室内。对 29 个原有街道连接点横向偏离主门 1 格的村庄模板，生成器在旋转前把连接点横向对齐主门，保留原有纵深和高度。支路中心线因此正对主门，台阶和其他门保持原样。带前廊或转角台阶的建筑可由外侧通道接路。没有可用入口标记时，雪屋（`minecraft:igloo/top`）取模板北侧中央的洞口，两种瞭望塔沿用南侧中央的开口。这里的南北都指旋转前的模板方向。

沿街主体建筑的退距固定为 5 格，从主路中心线量到建筑占地的临街边缘。主路宽 3 格时，支路通常在主路外露出 3 格。道具退距仍为 2～3 格，广场中心和跨广场支路沿用各自的布局规则。装饰物（`worldgen_tier=prop`）只作独立地标，保留名称、位置和朝向。新图中它们的 `entrances` 为空列表，`primary_entrance_id` 为 `null`，不铺设支路，也不切分主路。用旧图重新生成指令时，路口判定会忽略装饰物的连接线。

主体建筑占地之间默认至少留 4 格，道具与其他物体之间仍留 2 格。可用 `--building-gap 5` 恢复 5 格楼间距。此参数不改变建筑距主路的退距。新地图在 `manifest.json` 的 `spec.building_gap` 中记录该值，旧地图缺少此字段时按 4 格核验。

`plaza_grid` 仅在广场中心实际放置建筑时生成中心环路。中心空置时，两条主路在原点交叉，建筑支路接到主路上。`plaza_grid` 的街区外环不受影响。

新图支持 `plaza_grid`（默认网格）和 `multi_cluster`（多聚落）。使用 `--topology auto` 时，主体建筑少于 6 栋就选网格，6 栋及以上按种子在两种布局中等概率选择。要生成 45° 斜路，请使用 `plaza_grid`。布局以 `manifest.json` 中的 `topology` 字段为准。

旧版的 `plaza_hub` 和 `crossroads` 存档仍可校验。新图不再接受这两个参数，旧版 `auto` 的种子重新生成时可能得到不同的布局。普通十字路口及其导航指令仍然保留。

用 `--building-count` 设置主体建筑数，范围为 1 到 60，装饰物单独计数。要让脚本读取生成结果，可添加 `--json-stdout` 获取包含各产物路径的 JSON 回执。完整参数见 `python -m generation generate --help`。

## 运行测试

```shell
python -m unittest discover -v
```

测试覆盖模板导出与校验、候选模板旋转、布局、存档与体素一致性，以及两个包的独立入口。完整原版 JAR 的解析测试会在 `mc_template/assets/minecraft.jar` 存在时运行。

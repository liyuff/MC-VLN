# MC-VLN Instruction

新地图继承 `manifest.json` 中的 `spec.ordinal_mode`，默认关闭。可传 `--ordinal-mode on` 或 `off` 检查与地图是否一致。开启时必须使用体素校验，`semantic` 和缺少体素的地图不能生成序数任务。生成命令见[根目录说明](../README.md)。

`house_ordinals.py` 根据实际行进方向、建筑占地和临街入口计算左右两侧的顺序。每条直行段的每侧只保留最后一个合格序数，前面没有被说出的建筑也必须通过逐座可见性检查。最近道路提示不会覆盖该提示。选中的 `PASS_BUILDING` 事件在 `metadata` 中保存以下证据。

- `building_ordinal`、`ordinal_side`、`ordinal_template_id`、`ordinal_name` 记录序号、方位、同一模板和名词。
- `count_from_index`、`counted_building_ids`、`counted_building_indices` 给出计数起点，以及所有被计入的实例和经过位置。最后一项是本次目标。
- `counted_visible_spans` 按同一顺序记录逐座可见区间。复验重新读取地图和路线，重新计算可见性和文本。
- 旧地图没有开关时可复验原来的房屋序号。使用旧图新建普通批次时，联合生成自动关闭建筑序号，分步生成指令可以显式传入 `--ordinal-mode off`。

每条路线生成完整英文导航指令 `text`，`sentences` 记录每段提示覆盖的路线与事件区间。

## 选择英文表达

默认 `--wording-set classic` 沿用原有英文。选用 `expanded` 时，同一条路线的版本按以下顺序循环。要一次得到三种表达，请设置 `--num-variants 3`。

| variant_id | wording_style | 已选定左侧棕榈树、到达之前右转时的示例 |
|---|---|---|
| 0 | `concise` 简洁 | Turn right just before you reach the palm trees on your left. |
| 1 | `natural` 自然 | Just before you reach the palm trees on your left, turn right. |
| 2 | `grounded` 地标与空间关系 | Look for the palm trees on your left and turn right just before you reach them. |

```bash
python -m instruction --map-dir dataset/.staging/maps/map_42 --wording-set expanded --num-variants 3 --seed 42 --output-dir instructions_expanded
python -m instruction --map-dir dataset/.staging/maps/map_42 --output-dir instructions_expanded --verify-only
```

- `--granularity` 决定怎样划分提示区间，`--wording-set` 决定怎么说。同一路线的简洁版和详细版沿用相同的地标、方向、动作和可见性要求。自然版可以连接两个相邻转向，字幕仍按原来的区间切换。
- 地标版只使用已选定的线索。序数从当前直行段起点按同侧同模板计数。询问离地标最近的道路时不直接说左右，只有已排除直行道路时才会提示忽略它。
- 单调变化的真实高度可以触发上坡或下坡提示。只有从干道进入带标记的双臂 45° 分叉时才报 Y 形路口，反向合流不报。
- 过桥提示只在去程出现一次。路线必须沿标注路段从一岸走到另一岸，经过路边的步行桥、从桥上出发或只走一段都不算。合并直行和路口提示按实际经过的顺序描述桥、已选地标与路口。连续数支路时两岸合计，例如 `Keep going straight past the next two side roads on your left, crossing the bridge after the first one.` 地图生成器会将障碍物和门安排在其他路段。自定义路线若把独立障碍动作与过桥放进同一提示，优先保留障碍动作。
- `--return-to-start` 始终保留一个完整的返程提示，要求沿原路返回并在起点停下。仅当全程坡向明确时才提示返程坡向，不列出中间动作。
- 扩展版的 `config.wording_set` 和各版本的 `wording_style` 随文件保存。复验按保存的设置重放，缺少 `wording_set` 的历史文件按 `classic` 处理。自定义道路名中的复合动作、门口衔接、部分停车连句和长计数直行仍可沿用原句。极短路线的可用表达不足时检查 `duplicate_of`。

## 难度批次的指令版本

使用 `python -m difficulty` 生成的完整批次保留原始路线、指令与报告。再次生成指令时，默认写到该批次的 `instruction_versions/version_000001/`，按次递增。原始指令仍是默认采集和复验的对象。显式指定独立 `--output-dir` 时以指定目录为准。普通路线批次沿用已有行为。

以下示例在一张新地图上用同一条往返路线对比 Hard 和 Easy 指令。每次以生成回执中的实际文件路径为准。

```sh
python -m difficulty --map-dir demo_versions --style desert --seed 72 --difficulty hard --ordinal-mode on --num-variants 2
python -m instruction --map-dir demo_versions --routes-path routes/batch_000001/routes.json --return-to-start --difficulty easy --seed 123 --json-stdout
python -m instruction --map-dir demo_versions --routes-path routes/batch_000001/routes.json --return-to-start --output-dir routes/batch_000001/instruction_versions/version_000001 --verify-only
python -m capture --map-dir demo_versions --routes-path routes/batch_000001/routes.json --return-to-start --instructions-path routes/batch_000001/instruction_versions/version_000001/return_to_start.json --output-dir dataset/version_capture
```

新文件的 `config` 记录生效参数，`revision` 记录来源批次、实际五个难度标签、各条指令统计和校验摘要。默认不指定指令难度时，独立版本记为 `custom`。若切换单程和往返，记忆难度也记为 `custom`。原路线约束仍然生效，不满足时会终止改写。采集前会核对来源数据和标签，导出使用选定版本的难度。

## 在路口选离指定建筑最近的路

在项目根目录运行。使用已有的地图和路线批次，地图目录需要有 `voxels.npz`。

```bash
python -m instruction --map-dir dataset/.staging/maps/map_42 --instruction-difficulty medium --seed 42 --num-variants 2
python -m instruction --map-dir dataset/.staging/maps/map_42 --verify-only
```

省略难度参数时沿用原有指令。`--instruction-difficulty`（简写 `--difficulty`）只调节本模块的选路措辞和最低次数。例句 “Choose the road nearest to the bakery.” 要求比较各候选路与面包店的距离。句子中不直接给出转向，参考出口保留在事件里。

| 档位 | 每个合格路口的抽取概率 | 每条去程至少出现 |
| --- | --- | --- |
| easy | 0% | 0 次 |
| medium | 30% | 1 次 |
| hard | 70% | 2 次 |

先抽取再补足最低次数。用 `--road-relation-probability` 和 `--min-road-relation-decisions` 覆盖预设。同一条路线的多种英文表述共用选路位置。验收不足时，支持补采的批次会另存新的配套路线和指令。做同路对照前应核对实际使用的路线。

选路时先排除来路。从主路进入路口时，还要排除沿当前主路直行的出口。转入另一条主路仍然可以参与比较。从支路进入时只排除来路。参考路线的出口必须在候选中，且至少有两个候选方向。

- 主路直行、右侧只有一条支路时，按实际路线提示直行或右转，不使用“最近的路”。
- 十字路口有直行主路和左右两条路时，只比较左右两条路。需要转弯时可提示 “Turn onto the road closest to the bakery.”，由模型判断转向。

计算距离时去掉路口公共区域，仅比较到下一个决策点为止的路面。目标建筑要在到达路口前连续可见、名称可区分。需要序号的普通住宅保留原有计数提示。参考路面到建筑轮廓的最小距离默认不超过 12 格，且至少比次近道路近 3 格。相同距离始终排除。可用 `--road-max-landmark-distance` 和 `--road-min-distance-gap` 调节。

每个选路事件中的 `metadata.road_relation` 记录目标建筑、各候选出口距离和距离差。排除直行主路时，`excluded_straight_segment_id` 记录被排除的路段。指定指令难度的新批次保存 `config.road_choice_version = 2`。复验没有此字段的历史批次时，按旧规则重放。

### 转入终点或折返点的入口小路

从主路转入直达目标的 `spur` 时，普通转向提示使用 “short path”。只有路线、支路和入口接近点一致，且目标在转弯前持续可见、附近没有同名干扰时，才在转向句中点名目标。例如 “Turn right onto the short path leading to the palm trees and stop there.” 转向和停靠仍保留两个时间段。往返任务到小路尽头后按原指令掉头。

普通主路路口、直行、序数地标、按地标选路和门前停靠要求沿用原规则。新批次使用 `config.spur_turn_version = 2`，复验缺少此字段的批次时仍使用旧措辞。

### 门口与道路之间的转向

新批次使用 `config.connector_turn_version = 2`。一条路网边可能先从门口通向主路，转弯后才到路口。例如从 (4, 7) 向西走 4 格，再向北走 7 格到十字路口，第一句为 “Walk to the road and turn right onto it.”，覆盖 `[0, 4]`。第二句才说明如何通过十字路口，覆盖 `[4, 11]`。

`anchor` 和 `natural` 都保留这个边界。它只增加一个口述区间，不增加岔路、道路编号或选路计数。往返任务仍然只提示一次原路返回。转出道路时，只有转弯前能唯一指认目标建筑才点名。转向不清、目标无法确认、起点或终点与实心方块相交时，难度生成器按原预算尝试其他路线，原因见 `ambiguous_entrance_connector`、`unidentified_entrance_turn`、`blocked_entrance_start` 和 `blocked_entrance_goal`。

复验缺少版本字段的历史指令时沿用旧规则。计划重新录制时，先用新版生成指令并验证。若旧起点或终点存在碰撞，请在同一地图上重新采样路线。

## 指令粒度和地标

单独生成指令时，默认 `--granularity anchor` 按相邻特征点分段。第二种模式 `--granularity natural` 用本地规则组织英文，不调用语言模型。联合生成时，指令难度 Easy、Medium 默认使用 `anchor`，Hard 默认使用 `natural`。可显式切换，两种模式使用相同的导航事件、选路约束和提示开关。

- `natural` 要求完整的 `edge_distances`。通常合并 2～3 个连续直行区间。更长的连续同侧支路或十字路口仅在每个路口都可核实、没有其他提示时归纳为一个计数。转向、弯道、障碍、交互、选路、到达和折返保留各自的边界。
- 两侧相继出现不同实例的同名商店时，可用 “Go straight past the shop with a green-and-white awning on your left, then past another on your right.” 隐藏的跳跃仍保留在事件和时间对齐中。开启提示时明确说出跳跃。
- 只有路网确认前方没有直行出口、左右均有路时才会说 “When the road ends in a T, turn left.” 长地标或带障碍的转弯可先说 “Look for the gas station with a blue canopy on your left.” 再说 “Turn right just before you reach it.” 需要原有的转弯关系和转弯前可见性证据。
- `sentences` 是对齐区间。一个区间内可以有两个短句，两个相邻区间也可以连成一句。采集时使用 `path_span` 和 `event_span`，不要按英文句号重新切分。

旧命令或 Python 配置传入 `decision` 时，新生成的文件统一标为 `natural`。`--verify-only` 和历史采集仍识别已保存的 `decision` 标签，按旧规则复验。地标角色 `decision` 仍表示转向时需要的地标。

在仓库根目录运行。比较同一批次时用不同的输出目录，避免后一份文件覆盖前一份。

```bash
python -m instruction --map-dir dataset/.staging/maps/map_42 --seed 42 --granularity anchor --output-dir comparisons/anchor
python -m instruction --map-dir dataset/.staging/maps/map_42 --seed 42 --granularity natural --output-dir comparisons/natural
python -m instruction --map-dir dataset/.staging/maps/map_42 --output-dir comparisons/natural --verify-only
```

采集该对照版本时用 `--instructions-path comparisons/natural/instructions.json`。通常省略 `--output-dir` 即可沿用默认批次路径。两种粒度均可叠加障碍提示和原路返回，Python 入口为 `InstructionConfig(..., granularity="natural")`。复验使用保存的粒度。兼容此前按锚点分句、未记录粒度的 v1 文件。

例如直行经过右侧农场和左侧农场，默认可生成 “Walk straight past the farm on your right. Continue straight past the farm on your left.”。选择 natural 时可合为 “Continue straight past the farm on your right, then past the one on your left.”。两种表述使用相同的路线坐标和事件。

生成时自动核对路线、事件及全部语言版本。完整路线批次的地标验收未达标时，自动补采失败路线。其他错误会终止整批写入，保留原文件。

## 地标筛选和视线检查

带 `landmark_requirements` 的路线默认要求去程至少 2 处地标决策，其中至少 1 处靠建筑区分同向转弯路口。指令生成重新计算每个语言版本的 `landmark_counts`，不直接采用路线预估。只有实际说出所选地标的转向句才算地标决策。对建筑选路，还需确认去掉建筑后只剩转向动作。内置的 “Turn left by the church.” 在前方另有左转路口、教堂只对应当前路口时符合条件。明确写出路口序号、距离或无法确认的自定义措辞不计入建筑选路。这里检查路网与指令能否区分转向位置，不能据此推断模型实际使用了哪条线索。

体素模式还要求转向前有足够长的连续可见区间。仅语义模式只能核对路网、建筑位置和指令措辞。未记录下限的历史路线沿用原规则。

### 同一画面里的成对地标

新批次的 `config.feature_version=2`。含双门楼、双石塔、双冷却塔或双瀑布模板的体素地图，会把 `feature_version=2` 写入 `landmark_planning`，供录制核验使用。除整栋建筑通过可见性检查外，左右两个部分也要在同一观察中达到可见比例。按三者中的最低比例判断，继续使用原有的连续可见距离。双瀑布只检查高于地面的两股水流，公用水池不计入。建筑旋转后，按旋转后的长轴确定两部分。

门楼互相遮挡时，可以改用明确的路口形状。若缺少该地标后选路决策数或终点可见性不达标，继续按原预算重采。旧指令与旧实录缺少版本字段时，仍按整栋建筑重放。用于新数据时，应重新生成指令并检查录制画面。

### 指令验收后的自动补采

在命令行和 `generate_instructions` 中，若建筑终点或折返点无法可靠描述，或任一语言版本未满足地标转向或依赖建筑的路口数量，程序就会按原路线参数重新采样这一条。补采保留原编号，避开整批已有的路径，沿用本次指令种子、粒度、往返、障碍提示和可见性设置。新路线的所有语言版本都要通过。每个失败编号最多尝试原 `max_sampling_attempts` 次（默认 1000），包括未找到路径和预筛未通过的次数。不会降低门槛。

- 普通批次没有补采时，指令仍写入原定目录。发生补采时，程序在地图的 `routes/` 下另建编号批次，配套保存路线、报告和本次指令，写完后才标为完整。原批次和旧指令保持不变。单程和往返文件只生成本次请求的那一份。另行指定的独立导出目录也会收到一份指令。
- 使用新批次的 `routes.json` 采集和复验。CLI 会打印配套路径，JSON 回执新增 `resampled=true` 和 `routes_path`。Python 调用方可用 `InstructionConfig(**result.config)` 复验，原配置仍指向原批次。报告中的 `instruction_resampling` 记录来源、被替换的编号、新旧种子、拒绝原因与尝试次数。
- 自动补采需要同一地图的完整 `routes.json` 和同目录的 `generation_report.json`。旧报告缺少采样配置时，对未记录参数使用当前默认值，只有原路线和报告字段能逐一复现才允许补采，并标记 `legacy_defaults_replayed`。旧批次使用过未记录的自定义约束时，建议按原参数重新生成路线。
- 超出尝试上限、输入损坏、采样参数与地图或路线不匹配时，保留原批次并报错。手写路线、外部共享锚点、`generate_from_data` 和 `--verify-only` 不自动改换路线。

对带锚点的路线，先检查附近所有同名建筑，包括参考路线没有经过的建筑。如果左右方位能唯一地区分两者，可以保留方位限定。仍有歧义时改用其他地标或道路形状。每段最多选择一处沿途地标，优先选择锚点处的地标，再考虑连续可见范围和方位。候选的筛选结果保存在事件的 `metadata.landmark.status` 中。

默认 `--landmark-mode auto` 在地图包含建筑且有 `voxels.npz` 时使用体素检查。指定 `voxel` 要求提供有效体素。使用 `semantic` 只查空间关系和同名冲突，未检查视线时 `expected_visible_span` 为 `null`。复验使用生成时实际采用的模式与相机参数，兼容未保存这些参数的旧版 v1、v2 文件。

| 参数 | 默认值 | 含义 |
| --- | --- | --- |
| `--landmark-max-distance` | 24 | 同名检查半径和视线距离上限，单位为格 |
| `--visibility-lookahead` | 16 | 沿来路向前回溯的最大水平距离，单位为格 |
| `--visibility-sample-step` | 1 | 视线采样间距，单位为格 |
| `--min-visible-ratio` | 0.25 | 朝向相机的建筑表面采样点中，处于视野内且无遮挡的最低比例 |
| `--min-visible-distance` | 3 | 连续达到可见比例的最短水平行程，单位为格 |
| `--visibility-width`、`--visibility-height` | 640、360 | 采集画面的像素宽高 |
| `--visibility-pitch`、`--visibility-vertical-fov` | 0、100 | 俯仰角和垂直视场角，单位为度，正俯仰角朝下 |

例如采集使用 `--initial-pitch 11` 时，生成指令可传 `--visibility-pitch 11`。Python 调用可用 `InstructionConfig(map_dir, landmark_mode="voxel", visibility={"pitch": 11, "min_visible_distance": 4})`。

每句的 `landmark_mentions` 按事件顺序保存建筑 ID、事件 ID、用途、局部唯一性和预测可见路径下标闭区间。转向参照 `decision` 只使用上次转向后到本次转向前的视线。沿途确认 `confirmation` 可在转弯后出现。终点或折返点 `destination` 可在进入短支路前出现。建筑目标名称过于笼统、有歧义、过远或未通过当前模式的可见性检查时，该路线不合格，按原条件补采，不用剩余格数代替地标。普通路口终点沿用原规则。

体素检查以参考路径朝向、站立视点和建筑实体表面估计遮挡。对 `plains_central_clock_train_station` 的带钟指称，还要求构成时针与分针的四个灰色混凝土方块均在视野内且无遮挡。此规则只适用于这个模板，其他建筑仍按表面采样点判断。跳跃、绕行、细小方块和相机运动可能带来误差。采集完成后再用实际位姿复核，详见数据集说明。

## 原路返回任务

普通单程任务保持不变。需要考查模型能否记住去程时，给原命令加 `--return-to-start`。

```bash
python -m instruction --map-dir dataset/.staging/maps/map_42 --seed 42 --return-to-start
```

对应的 Python 参数是 `InstructionConfig(..., return_to_start=True)`。结果单独写入所选批次的 `instructions/return_to_start.json`，保留普通的 `instructions/instructions.json` 和原始单程参考路线。此模式使用路线生成器提供的锚点和区间长度。

去程使用选定的粒度。最后一段引导到折返点，取消原先的停步要求。整个返程只给模型一句英文提示。下例使用默认的 `classic`。

> Turn around and retrace your steps to the starting point, then stop.

例如去程 441 步、31 个区间，往返共 882 步、32 句。记录的 `task` 为 `return_to_start`，`turnaround_index` 是折返点的路径下标，`turnaround_anchor_id` 为原目标。折返点对应 WAYPOINT 事件，最后一句对应 RETURN_TO_START，覆盖闭区间 [441, 882]。评测时向模型提供所选版本的 `text` 和观测，参考坐标、事件及对齐信息仅用于采集或评测。

## 障碍提示

世界生成时固定障碍的位置和样式，路线生成时记录绕行方向和跳跃位置。开启提示后，指令模块根据 `template_id` 选择障碍的英文名称。旧地图没有该字段时沿用木柱和矮木墙的称呼。

```bash
python -m instruction --map-dir dataset/.staging/maps/map_42 --seed 42 --obstacle-hint mixed --hint-probability 0.5
```

`off` 沿用普通导航文本。`on` 提示沿途的全部障碍。`mixed` 根据 `seed`、`world_id` 和 `route_id` 按路线抽样，同一条路线的所有语言版本共享开关。概率 0.5 表示每条路线有一半机会开启，小批次中实际数量会波动。经过障碍的路线记录及其每个语言版本都保存布尔值 `obstacle_hint`。

提示合入相邻特征点之间的原句，按行进顺序描述地标、障碍和路口动作。例如从花盆书架左侧经过，随后在下一个路口右转。

> Pass to the left of the bookshelf with a flower pot, then turn right at the next intersection.

道路深坑和岩浆沟已加入常规跳跃模板。使用 `medium` 或 `hard` 障碍难度生成新地图时，两者都有机会被抽中。需要专门测试时仍可指定 `--obstacle-mode pit`、`lava` 或 `gaps`。

两种障碍沿行进方向均为 1 格，和其他障碍共用 `--obstacle-hint`。开启提示时会引导玩家在坑沿起跳或跳过岩浆沟，无需冲刺。旧地图中的 3 格岩浆沟仍保留冲刺跳提示。关闭提示后，正文仍保留沿路地标和导航动作，内部的 `JUMP` 事件仍用于采集、评分和复验。

例如，开启提示时的一句是 “Jump across the lava trench, then turn left at the next crossroads.”，关闭提示时为 “Turn left at the next crossroads.”。以下命令假设已生成含陷阱的地图和路线。对照时使用相同的路线文件和指令种子，分别保存两种结果。

```bash
python -m instruction --map-dir dataset/.staging/maps/map_42 --routes-path routes/batch_000001/routes.json --seed 42 --obstacle-hint on --output-dir comparisons/gaps_on
python -m instruction --map-dir dataset/.staging/maps/map_42 --routes-path routes/batch_000001/routes.json --seed 42 --obstacle-hint off --output-dir comparisons/gaps_off
```

左右以接近障碍时的行进方向为准。路线指定 `either` 时只提示绕过障碍，不透露参考路线选择的侧别。遇到 `jump` 类障碍则提示跳过。开启 `--return-to-start` 后，去程最后一段仍可提示障碍，折返点不停步。返程执行参考沿同一侧原路返回，左右随朝向反转，英文只保留原有的一句返程指令。

## 1. 放置位置与运行环境

模块位于 `instruction/`，体素可见性计算需要 NumPy。以下命令从仓库根目录运行。
先使用[路线生成模块](../route_generation/README.md)生成完整长路线，再将同一个地图目录传给指令模块。

| 文件 | 职责 |
| --- | --- |
| `__init__.py` | 对外导出配置、数据类型和生成接口。 |
| `__main__.py` | 提供 `python -m instruction` 命令行入口。 |
| `config.py` | 配置输入输出路径、随机种子、版本数和组合概率。 |
| `events.py` | 关联道路、锚点和建筑，从完整路线提取导航事件。 |
| `route_context.py` | 为单条候选路线保存只读几何信息和路口数据，供难度筛选和事件提取复用。 |
| `relations.py` | 按实际出口判断路形，根据行进方向和建筑占地确定左右。 |
| `landmarks.py`、`visibility.py` | 选择地标、剔除歧义并计算几何可见区间。 |
| `planner.py`、`intervals.py` | 选择可合并的直行区间，保留原始事件和路线下标。 |
| `templates.json` | 保存固定模板 ID、英文句式、适用条件和槽位绑定。 |
| `language.py` | 匹配相邻事件，选择模板并记录文本与事件的对应关系。 |
| `obstacles.py` | 按路线选择提示开关，把绕行或跳跃动作并入原句并核对方向。 |
| `generator.py` | 读取输入、组织批量生成、汇总结果并保存。 |
| `validation.py`、`verify.py` | 生成时逐条检查一致性，并支持只读复验已保存的文件。 |
| `README.md` | 说明接口、数据格式和调用方式。 |

## 2. 默认输入与输出

`map_dir` 是地图目录。默认选择 `map_dir/routes/` 下带 `.complete` 标记且编号最大的批次，跳过采样不足的批次。假设第一批是当前选中的批次。

| 路径 | 用途 |
| --- | --- |
| `map_dir/manifest.json` | 建筑、入口、道路节点和道路段信息。 |
| `map_dir/routes/batch_000001/routes.json` | 已生成的完整长路线。 |
| 包内 `templates.json` | 默认英文模板库。 |
| `map_dir/routes/batch_000001/instructions/instructions.json` | 该批次的单程指令。 |

没有已完成批次时，沿用旧地图的 `map_dir/routes/routes.json` 和 `map_dir/instructions/`。同一批次若需保留多份单程指令，可用不同的 `--output-dir` 或 `result.save(path)` 另存。

若路线保存在自定义目录，例如 `map_dir/easy/routes.json`，可传 `--routes-path easy/routes.json --output-dir easy/instructions`，采集时传 `--routes-path easy/routes.json --instructions-path easy/instructions/instructions.json`。自定义目录不参与默认批次选择。

下一步将同一地图目录传给[采集模块](../capture/README.md)。采集时用 `--variant-id` 选择每条路线的一份英文指令，默认选 0。采集结果写入仓库根目录的 `dataset/`。

## 3. 快速开始

### 命令行

```shell
python -m instruction --map-dir dataset/.staging/maps/map_42 --seed 42 --num-variants 3
```

从终端回执查看实际输出位置。需要指定历史批次时，给上面的命令加 `--routes-path routes/batch_000001/routes.json`，指令默认保存到该批次的 `instructions/`。采集时也传入相同的 `--routes-path`。
添加 `--json-stdout` 可获得 JSON 回执，字段为 `num_routes`、`num_instructions`、实际 `seed`、绝对 `output_path` 和 `validation`。成功时 `validation` 为 `passed`。

| 参数 | 默认值或含义 |
| --- | --- |
| `--map-dir` | 必填，地图目录。 |
| `--manifest-path` | 默认 `manifest.json`。 |
| `--routes-path` | 默认取编号最大的已完成批次中的 `routes.json`。 |
| `--templates-path` | 默认包内 `templates.json`。 |
| `--output-dir` | 默认写入所选批次下的 `instructions/`。 |
| `--seed` | 省略时生成并记录一个实际基础种子；`0` 是有效种子。 |
| `--num-variants` | 默认 `1`，每条路线生成的版本数，至少为 `1`。 |
| `--combine-probability` | 仅无锚点区间的旧数据使用，默认 `0.5`，范围 `[0, 1]`。 |
| `--obstacle-hint` | `off`（默认）、`on` 或 `mixed`，对应 Python 参数 `obstacle_hint`。 |
| `--hint-probability` | `mixed` 模式下启用提示的路线抽样概率，默认 `0.5`，范围 `[0, 1]`，对应 Python 参数 `hint_probability`。 |
| `--json-stdout` | 使用 JSON 输出成功回执。 |
| `--granularity` | `anchor`（默认）或 `natural`。 |
| `--verify-only` | 只读复核已保存的指令。使用文件内记录的种子、粒度、变体数和组合概率。 |

路径约定：`map_dir` 相对构造配置时的工作目录解析；其他显式相对路径均相对 `map_dir` 解析。
默认模板始终取自包目录。所有生效路径在 `InstructionConfig` 中保存为绝对路径。
CLI 成功退出码为 `0`，运行错误为 `1`，参数错误为 `2`；失败信息写入 stderr。

### 复核已有指令

从项目根目录运行以下命令。第一条检查最新完整批次的单程指令，第二条检查指定批次的往返指令。仅在已生成对应文件时使用。

```bash
python -m instruction --map-dir dataset/.staging/maps/map_42 --verify-only
python -m instruction --map-dir dataset/.staging/maps/map_42 \
    --routes-path routes/batch_000001/routes.json --return-to-start --verify-only
```

生成时检查同一世界内路线编号是否重复、路线步数、锚点与地图位置、事件顺序和坐标、路口转向、每个版本的事件引用、句子区间、全文和终点。往返任务还检查折返点及唯一的返程提示。道路转向按路口中心线判断，路宽范围内为走到侧门而移动一格可以与路口动作不同。

只读复验用本次指定的地图、路线和模板在内存中重建指令，与已保存的事件、文本及区间逐项比较。Python 可调用 `verify_instructions(config)`。文件内旧的绝对路径不会用于读取数据。自定义模板或目录需要传入与生成时对应的 `--templates-path` 和 `--output-dir`。人工改写、模板变化或生成规则变化均可能导致复验不一致。复验失败返回非零退出码，原文件保持不变。

体素和同名检查无法证明画面中的建筑能被正确识别，实际通行性与视觉辨识度仍需抽查画面或回放。

### Python 自动生成并保存

```python
from instruction import InstructionConfig, generate_instructions

config = InstructionConfig.from_map_dir(
    "dataset/.staging/maps/map_42",
    seed=42,
    num_variants=3,
)
result = generate_instructions(config)
print(result.num_routes, result.num_instructions, result.output_path)
for item in result.instructions[:3]:
    print(item["instruction_id"], item["text"])
```

`generate_instructions(config, *, anchors=None)` 读取配置指定的输入，完成整批生成后自动保存。

### 从内存数据生成

```python
import json
from instruction import InstructionConfig, generate_from_data

config = InstructionConfig("dataset/.staging/maps/map_42", seed=42)
manifest = json.loads(config.manifest_path.read_text(encoding="utf-8"))
routes = json.loads(config.routes_path.read_text(encoding="utf-8"))
result = generate_from_data(manifest, routes, config)
print(result.num_instructions)
result.save()
```

`generate_from_data(manifest, routes, config, *, anchors=None, templates=None, legacy=False, cache_ratios=True)` 只生成结果，不创建输出目录或自动保存。
体素模式在一次调用内缓存同一建筑与相机位姿的可见比例，最多保存 8192 条。设置 `cache_ratios=False` 可逐次重算，独立复验始终按此方式执行。此选项不写入指令文件。
省略 `templates` 时读取配置中的模板文件；已有模板字典可通过该参数直接传入。
显式调用 `result.save()` 才写入默认文件；`result.save("exports/copy.json")` 按调用时的工作目录另存，不改变默认路径。

### 重复分析同一条候选路线

对同一条路线比较不同地标距离时，可以复用坐标和路口信息。每次 `extract_events` 都返回一组新的事件，后续地标标注只影响这一组。

```python
from instruction import RouteContext, build_scene_context, extract_events

scene = build_scene_context(manifest)
route = routes["routes"][0]
context = RouteContext.build(scene, route)
near = extract_events(route, scene, route_context=context, pass_distance=6)
far = extract_events(route, scene, route_context=context, pass_distance=12)
```

复用时应传入同一场景、路线和共享锚点，保持 `heading_window`、`straight_angle` 和 `legacy` 一致。更改路径、锚点、路段或起终点后需重建上下文。路线编号可能在补采时重复，不能用它查找旧的上下文。

## 4. 输入数据约定

### 路线的三种外层形式

| 形式 | 内容 |
| --- | --- |
| 路线列表或迭代器 | 逐项提供完整路线字典；内存迭代器只遍历一次。 |
| 单条路线字典 | 直接提供包含 `route_id`、`path_world` 的路线。 |
| 封装字典 | `routes` 保存路线集合，可同时提供 `world_id` 和共享 `anchors`。 |

每条路线至少提供 `route_id` 和有序 `path_world`；坐标为 `[x, y, z]`，平面几何使用 XZ。
实际导航语义还需要目标与 manifest 的关联。没有可表达目标的路线不会被自动改造成另一种任务。

| 路线字段 | 用途 |
| --- | --- |
| `world_id` | 路线所属世界；缺失时采用下面的回退规则。 |
| `start_anchor_id`、`goal_anchor_id` | 起终点关联。 |
| `anchor_ids` | 路线依次经过的锚点，包括走直线的入户岔口。 |
| `road_segment_ids` | 按行进顺序提供经过的道路段。 |
| `edge_distances` | 路线模块输出的逐段移动步数，与道路段一一对应。累加后得到每段在 `path_world` 上的起止下标。 |
| `anchors`、`anchor_visits` | 路线内锚点记录，可含 `route_index`。 |
| `segment_visits` | 可选的道路区间：`road_segment_id`、`start_index`、`end_index`，下标包含两端。 |
| `start_anchor`、`goal_anchor` | 可选的显式起终点记录。 |
| `num_steps` | 如提供，原样保存到对应输出路线记录。 |

`world_id` 依次取路线字段、封装字段、`config.map_dir.name`，不从 manifest 猜测。
路线 ID 保留上游身份并转为字符串，不重新编号；整条路线会透传给事件提取函数。

### 世界语义与锚点

`manifest.buildings` 使用 `instance_id`；建筑称呼优先取 `building_ref`、`instruction_name`、`name_en`。
`building_ref` 是完整名词短语，例如 `the stone house`。缺少名称时，优先使用清单中已知的 `subcategory`，例如农田为 `the farm`，装饰物为 `the roadside decoration`。其他建筑使用 `the building`。
入口记录使用 `entrance_id` 或 `id`，接近位置使用 `approach_world_pos`。
建筑轮廓读取世界生成清单的 `footprint_xz`，也兼容 `bbox_xz`。建筑参考点可由 `landmark_world_pos`、`center_world_pos` 或 `center` 显式指定。沿街接近点（`role=street_connection`）使用“到达目标”的表达，门口模板用于实际入口。

`manifest.road_network.nodes` 使用 `node_id` 或 `id`、`kind/type`、`world_pos/position`。
道路段使用 `segment_id`、`from_node`、`to_node`，可提供 `centerline` 和完整道路称呼 `road_ref`。

共享锚点可作为显式 `anchors` 参数或封装字典的 `anchors` 提供；显式参数只要不是 `None` 就优先选用，两者不自动拼接。
共享表可为映射、列表或迭代器；迭代器一次物化后供所有路线复用。
字段包括 `anchor_id`、`source_id`、`anchor_type`、`world_pos`，建筑入口还可提供 `building_id`、`entrance_id`。
在选定共享表之后，路线内 `anchors`、`anchor_visits`、`start_anchor/goal_anchor` 依次补充或覆盖同名锚点字段。
路线专属的 `route_index` 应放在路线记录内。

## 5. 导航事件与模板

事件提取针对完整长路线执行一次，同一路线的多个语言版本共用这些事件。

| 事件类型 | 含义 |
| --- | --- |
| `FOLLOW` | 沿道路前进，`metadata.position` 为 `start` 或 `continue`。 |
| `JUNCTION` | 记录节点方向及 `slots.junction_kind`，含 `bend`、`crossroads`、`t_junction` 等。 |
| `CONNECTOR_TURN` | 门口接路转向。`slots.connector` 为 `join` 或 `leave`，`slots.direction` 为 `left` 或 `right`。 |
| `PASS_BUILDING` | 行进中经过建筑；起终点建筑不生成 PASS，每栋建筑最多一次。 |
| `BYPASS`、`JUMP` | 去程绕行或跳跃，提示关闭时仍保留对齐事件。 |
| `ARRIVE` | 到达终点，目标类别记录在 `metadata.goal_kind`。 |

道路自然弯曲、网格阶梯移动不逐格转换成路口转弯。真实路口即使直行也保留事件。
点事件按路线下标排序，同下标先列路口和障碍，再列按建筑 ID 排列的 PASS，最后列 ARRIVE。
FOLLOW 填充点事件之间的区间。建筑“经过”使用前后关系和邻近范围，不仅依据距离。

路网信息充分时，合并重合出口后判断路形。两条垂直道路组成自然弯道，直行经过三岔口时可用 `slots.side_road` 描述支路所在侧。

模板库 v4 在单程路线的建筑入口处使用 `ARRIVE_IN_FRONT`，例如 “Stop right in front of the entrance to the brick building.” 有门位置记录的支路和已铺到建筑入口的支路也按入口处理。虚拟朝向、普通道路连接点和独立地标的铺装不作为入口依据。终点坐标保持不变。往返任务到达折返点后原路返回，只在起点停止。自定义模板可通过 `edge_templates.ARRIVE_IN_FRONT` 提供自己的句式，`{goal_ref}` 已包含入口和建筑名称。未提供该组时沿用原有到达模板。

从 v3 开始，模板库用转弯前的行进方向判断地标位置。把地标占地的四角投影到来路方向，转弯点在占地前时用 “just before you reach”，在占地后时用 “just after you pass”，与占地并排时用 “when you are alongside”。地标在更早的路径点就已通过时，沿用 “Go past …, then …”。仅凭入口或中心点不判定前后。整块占地都在来路同一侧时才能补充该侧，例如 “Turn right just before you reach the striped sun umbrella on your left.”

扩展地标的非序数转弯提示使用 `landmark_body_xz`。这个范围只覆盖地面以上的模型，入口前的空地可能更长。例如经过右手雪人几格才到丁字路口，指令会说 “Pass the snowman on your right. At the next T-junction, turn left.” 序数计数、沿街入口和缺少该字段的历史地图仍按原有规则处理。

沿来路方向与主体的间隔超过 6 格时，英文仅用 “before” 或 “after”，省去 “just”。若沿同一条直路走下去还有符合相同转向和前后关系的岔口，包括通往入口的支路，该候选记为 `ambiguous_turn`，改选其他地标或使用路口提示。路线仍须满足原有的地标决策数和难度要求。

从其他街道转入一排扩展地标时，计数仍从转角开始。可见性校验从转角后的第一个路径点开始，以免把旋转尚未完成时的正前方视角算入连续可见距离。直接在这条街上起步时可使用起始画面。正式录制仍需用 `python -m dataset_tools verify 采集目录 --audit` 按真实相机位置核对计数全程。

这些关系保存在相关 `PASS_BUILDING` 事件的 `slots.turn_relation` 和 `slots.turn_side`。转弯句保留原有地标名称和事件编号，`TURN_BY` 通过 `{turn_locator}` 引用完整位置短语。`anchor` 和 `natural` 共用此规则。复验按文件中的模板版本还原原句。带序数的房屋指称已包含侧向信息，例如 “Make a left turn when you are alongside the third house on your left.”。复验 v2 文件时仍用旧版的 “by the third house on your left” 表述。

模板库 v2 在 `edge_templates` 中增加弯道、支路、地标直行、地标转向及到达表述。原有 13 组事件模板保留如下。

| 模板组 | 数量 |
| --- | ---: |
| `FOLLOW_START` / `FOLLOW_CONTINUE` | 4 / 4 |
| `JUNCTION_TURN` / `JUNCTION_STRAIGHT` | 6 / 6 |
| `PASS_BUILDING` / `ARRIVE_ENTRANCE` | 6 / 6 |
| `FOLLOW_JUNCTION_TURN` / `FOLLOW_JUNCTION_STRAIGHT` | 4 / 2 |
| `FOLLOW_ARRIVE` | 4 |
| `ARRIVE_BUILDING` / `ARRIVE_NAMED_TARGET` | 6 / 6 |
| `FOLLOW_ARRIVE_BUILDING` / `FOLLOW_ARRIVE_NAMED_TARGET` | 4 / 4 |

组条件与模板条件共同决定候选，槽位绑定明确从当前事件窗口的哪一个事件读取。
`road_ref`、`junction_ref`、`building_ref`、`goal_ref` 均为完整名词短语，`direction` 仅在转向模板中填写 left/right。
以 Continue 或 Keep following 开头的组合模板限定在 `position=continue`；入口表达仅匹配 `building_entrance`。

## 6. 分段与模板选择

按 `edge_distances` 的累积步数和 `CONNECTOR_TURN` 的位置切分口述区间。`metadata.edge_index` 对应区间序号，查原始路网边时应使用 `path_span` 和累计步数。默认 `anchor` 为每段生成一句，`natural` 检查可合并的连续区间，再根据地标、路形和上下文组织措辞。缺少步数时，anchor 可根据有序 `anchor_ids` 及锚点的 `route_index` 或位置定位区间。相邻区间共享边界坐标，边界上的路口和建筑事件只归入到达该点的区间。

每个区间保留全部原始事件并标记从 0 开始的 `metadata.edge_index`。每个区间最多选取一个有具体称呼的沿途地标，优先使用靠近区间终点的地标，例如 “Turn left just before you reach the farm on your right.”。地标和障碍按路径下标排序。合并后的 `STRAIGHT_RUN` 可以覆盖多个地标，`event_ids`、`event_span` 和 `path_span` 覆盖全部原始区间，`char_span` 以最终文本为准。

基础种子、`world_id`、`route_id`、`variant_id` 共同派生局部随机状态，`variant_id` 从 `0` 开始。
在相同输入、模板与实现下，可重放同一版本；其他路线的生成顺序和全局 random 状态不影响该路线结果。
省略种子时，配置对象生成一次实际种子并记录在输出中。

每条 instruction 内，按模板组及当前候选 ID 集合维护独立洗牌队列；队列取完后再洗牌。
新批次 `config.variant_version=2` 在完成障碍提示、往返和自然合句后，按同一路线逐份检查最终文本，比较时忽略大小写、空格和标点差异。已有的独特措辞保留，重复的版本使用独立的确定性随机序列，最多再选 12 次。替换必须保留原地标、动作、事件、方向、序数和每句路径区间。成功换句时记录 `wording_attempt`。有效措辞不足时，保留路线与请求的份数，用 `duplicate_of` 指向先前的 `variant_id`，统计独特指令时请排除这些重复项。

带地标的斜路入口将参照条件放到句首，转向和道路名称连在一起。例如 “When you are alongside the brick water tower on your right, turn slightly left onto the diagonal road.” 自定义模板可以提供 `DIAGONAL_ENTER_BY`，使用 `{locator}` 和 `{direction}`。未提供该组时使用 `DIAGONAL_ENTER`。缺少版本字段的历史批次保留原先措辞和重复情况。

对于锚点路线，随机种子和版本只影响措辞。没有 `edge_distances` 和可用的有序锚点序列时，沿用旧版相邻事件组合逻辑。

## 7. 输出结构与对应关系

`GenerationResult` 提供 `config` 快照、`template_version`、`language`、`routes`、`output_path`，
以及 `num_routes`、`num_instructions`、按路线和版本顺序展开的 `instructions` 属性。
`to_dict()` 返回独立、可写入 JSON 的完整记录：

| 字段路径 | 内容 |
| --- | --- |
| `schema_version` | 当前为 `1`。 |
| `template_version`、`language`、`config` | 模板版本、语言及生效配置。 |
| `num_routes`、`num_instructions` | 路线数和所有语言版本总数。 |
| `routes[]` | `world_id`、`route_id`，以及原输入存在时的起终点 ID、`num_steps`。 |
| `routes[].events[]` | 该路线的一份完整事件记录。 |
| `routes[].granularity`、`routes[].instructions[].granularity` | 该路线和对应语言版本的指令粒度，旧文件缺省为 `anchor`。 |
| `routes[].instructions[]` | 多个语言版本，各含 `instruction_id`、种子、版本编号、文本和句子记录。 |
| `routes[].instructions[].sentences[]` | 模板 ID、组 ID、事件 ID、绑定槽位及文本/事件/路线区间。 |

`instruction_id` 为分别 URL 转义后的 `world_id/route_id/v000`，标识批次内的路线语言版本。
种子不进入该 ID；更换种子或模板后同一 ID 可以对应不同文本。
事件 ID 在路线内编号，使用时应同时保留世界 ID 和路线 ID。

| 区间字段 | 下标约定 |
| --- | --- |
| `route_index` | 原 `path_world` 的下标，从 `0` 开始。 |
| `path_span` | 闭区间 `[start, end]`，包含两端的路线点。 |
| `event_span` | 半开区间 `[start, end)`，定位本路线的事件数组。 |
| `char_span` | 半开区间 `[start, end)`，可直接对 instruction 文本切片。 |

字符下标使用 Python 字符索引，不是 UTF-8 字节位置或模型 token 位置。

## 8. 目标覆盖与失败行为

| `goal_kind` | 所需指称及表达 |
| --- | --- |
| `building_entrance` | `building_ref`，停在建筑入口外。 |
| `building` | `building_ref`，到达建筑，不额外声称进入或抵达入口。 |
| `road_endpoint` / `junction` / `road_node` | `goal_ref`，到达命名目标。道路端点和路口有默认称呼。 |
| `position` 或缺少所需指称 | 当前模板不支持，不自动伪造目标名称。 |

语言层找不到适用模板时抛出 `TemplateMatchError`；这是语言表达范围，不会触发场景核验。
批量生成对事件提取或语言生成异常抛出 `InstructionGenerationError`，保留 `world_id`、`route_id` 和链式原始异常。
整批生成完成后才保存，不跳过失败路线后写出部分结果。

保存先完成 JSON 序列化，再在目标目录写临时文件并以 `os.replace` 替换目标。
生成或序列化失败时，已有结果文件保持不变；显式另存不会修改默认输出位置。

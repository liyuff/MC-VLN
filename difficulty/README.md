# MC-VLN 五维难度

## 可选地标、街区与地形

在项目根目录运行。下面两次生成分别要求每条去程在 Y 形路口选择分支、穿过水渠上的桥。地图目录应分别使用新路径。

```sh
python -m difficulty --map-dir demo/snow_fork --seed 95304 --style snowy --difficulty easy --route-difficulty medium --terrain rolling --block-layout irregular --junction-mode y --bridge-mode stream --require-feature fork --num-routes 4 --num-variants 3 --granularity natural --wording-set expanded --landmark-set expanded
python -m difficulty --map-dir demo/desert_bridge --seed 95307 --style desert --difficulty easy --route-difficulty medium --terrain gentle --block-layout irregular --junction-mode y --bridge-mode stream --require-feature bridge --num-routes 4 --num-variants 3 --granularity natural --wording-set expanded --landmark-set expanded
```

各选项可以独立启用。去掉新参数即可回到原有默认配置。可先加 `--plan-only` 核对参数。

| 参数 | 默认值 | 可选行为 |
| --- | --- | --- |
| `--landmark-set` | `classic` | `expanded` 增加雪地与沙漠各 6 个候选。每张图按种子采样，不能保证某个地标一定出现 |
| `--wording-set` | `classic` | `expanded` 增加英文句式和沿路提示。配合 `--num-variants 3`、`--granularity natural` 查看三版表达 |
| `--terrain` | `flat` | `gentle` 缓坡或 `rolling` 起伏，路面按半格变化 |
| `--block-layout` | `regular` | `irregular` 使用不等长街段和错开的交叉口，`ring` 使用多层环路和连接街 |
| `--junction-mode` | `standard` | `y` 在主街加入对称的两个斜向分支，反方向经过为合流 |
| `--bridge-mode` | `off` | `stream` 保留一段道路作为跨水渠石桥 |
| `--topology` | `plaza_grid` | `multi_cluster` 使用多中心布局，要求经典街区、标准路口、Easy 或 Medium 路线 |
| `--require-feature` | 省略 | 三选一。`slope` 要求去程在桥段之外有高度变化，`fork` 要求从主干进入 Y 形分支，`bridge` 要求过桥 |

地图中有特定设施时，普通路线仍可绕开它。`--require-feature` 需同时开启对应模式。`fork` 需要 Medium 或 Hard 的路线难度，Easy 环境可以单独搭配 `--route-difficulty medium`。`generation_report.json` 的 `difficulty.routes[].features` 记录去程最低和最高站立高度、扣除桥段后的累计升降、选择分支次数和是否过桥。默认平面规则街区沿用旧报告格式。

指定大体量地标的精确序数、交互或必经条件会减少可选路线。数量不足时检查报告里的拒绝原因，或使用 `--reserve-seeds` 逐张尝试备用地图。复用旧世界时保持地图参数不变。英文句式可另选，复验时读取该批指令记录的设置。扩展地标与采样说明见[地图生成](../world_generation/README.md)，英文与可见性规则见[指令模块](../instruction/README.md)。

## 同模板建筑序数

`--ordinal-mode off` 是默认值，经典库保留 301 个候选模板。启用 `--ordinal-mode on` 时排除 176 个普通房屋模板，先选择能重复计数的建筑，再布置同模板、同配色、同朝向的一排实例。配额和风格仍然生效。重复目标有优先权，环境难度里的模板复用比例仍是目标值，实际比例见 `generation_report.json`。

```sh
python -m difficulty --difficulty easy --style plains --ordinal-mode on --ordinal-template windmill --ordinal-count 4 --seed 42 --num-routes 2 --map-dir dataset/.staging/wind4
```

可以只加 `--ordinal-mode on` 让程序按种子选建筑。省略 `--ordinal-count` 时允许从第二个起计数。指定后，每个最终指令版本都必须包含该序号。查看 `difficulty.routes[].instruction.ordinals` 能找到序号、方位、模板和路径下标。缺少有效视野或路线不足时，报告保留拒绝原因，不生成合格批次标记。复用世界须保持模式、模板、指定序号及其他地图参数一致。

## 可选的动态障碍

在项目根目录用下面的命令生成平原地图。同一批五条路线分别生成带提示和不带提示的指令。

```sh
python -m difficulty --difficulty easy --style plains --seed 620102 --route-seed 42 --instruction-seed 42 --num-routes 5 --dynamic-types all --obstacle-hint on --map-dir demo_dynamic
python -m difficulty --difficulty easy --style plains --seed 620102 --route-seed 42 --instruction-seed 42 --num-routes 5 --dynamic-types all --obstacle-hint off --map-dir demo_dynamic --reuse-world
```

省略 `--dynamic-types` 时保留原来的行为。指定 `all` 或用逗号分隔的子集（例如 `rising_gate,minecart`），每种在世界里布置一处。位置和起始相位取决于世界种子。动态障碍与静态障碍共用 `--obstacle-hint on|off|mixed`，与需要手动触发的交互门独立。

启用后每条去程至少经过一处。用 `--min-dynamic-obstacles 0` 可保留未经过动态障碍的候选路线。要求的数量或组合不可实现时会报错，不会自动减少。生成报告和路线中的 `dynamic_obstacles` 给出通行顺序，返回路线按相反方向标注。

实机使用 Java 1.16.5。导航网格保留静态路面，存档内的数据包在玩家靠近时布置设施和移动部件。专家采集需要能够返回真实计分板相位的后端，见 [采集说明](../capture/README.md)。内置 MineStudio 暂不提供相位。

在项目根目录运行，沿用世界生成依赖。此入口默认 Medium。路线、指令、环境、障碍、记忆各有三档，可组合成 243 种配置。分档描述生成约束，尚未用模型成功率校准。原有分步命令仍沿用各自的默认值。

## 先看参数

```bash
python -m difficulty --difficulty easy --instruction-difficulty hard --memory-difficulty hard --plan-only
```

## 生成短路线，练习按建筑选路和记忆回程

```bash
python -m difficulty --difficulty easy --instruction-difficulty hard --memory-difficulty hard --seed 620100 --route-seed 73 --instruction-seed 42 --num-routes 2 --num-variants 2 --map-dir dataset/.staging/profiles/easy
```

这里会新建无障碍世界，筛出符合条件的两条路线，各写两份英文指令。使用新的空目录。复现实例时保留目录末级名称 `easy`，随机措辞会使用世界名和路线编号。省略种子会记录本次随机世界种子，路线和指令种子默认跟随该值。

## 独立控制

`--difficulty` 同时给五项设初值。下表的开关可分别覆盖，全部接受 `easy`、`medium`、`hard`。

| 开关 | Easy | Medium | Hard |
|---|---|---|---|
| `--route-difficulty` | 去程 60–100 步，1–3 转，无斜路 | 110–180 步，2–5 转，0–1 斜段 | 200–300 步，至少 4 转，1–2 斜段 |
| `--instruction-difficulty` | 0% 按建筑选路，按锚点分句 | 30%，至少 1 次选路、1 次地标转弯，按锚点分句 | 70%，至少 2 次选路，其中至少 1 次转弯，默认使用 `natural` |
| `--environment-difficulty` | 36 栋，最小间距 4 格，目标重复 0%，沿途复杂路口占比至多一半 | 50 栋，最小间距 4 格，目标重复 15%，至少 1 处可选路口 | 60 栋，最小间距 4 格，目标重复 30%，至少 1 处四岔及以上路口 |
| `--obstacle-difficulty` | 不放障碍 | 去程 1–2 个，有提示，允许两侧绕行 | 2–4 个，跳跃和绕行都要出现，参考侧随机，默认不提示 |
| `--memory-difficulty` | 单程，无最低决策密度 | 单程，存在一段 64 格内至少 2 次选路 | 至少 3 次选路集中在 64 格内，终点只给一句原路返回指令 |

- 去程按中心线计步。斜段的进入和退出各计一次 45° 转弯。另检查实际水平距离不超上限。障碍绕行的小幅修正不计转弯。
- 记忆难度看去程里最密集的一段。只要有一段沿路线走不超过 64 格，经过至少两个需要选路的路口，就满足 Medium 的条件。例如第 20 格和第 50 格各有一个岔路口，相隔 30 格，即使其他路段没有岔路也合格。刚好相隔 64 格也算。经过岔路时选择直行算一次，只有唯一出口的弯道不算。这里衡量的是路口密集程度，模型实际记忆能力还需另行评测。
- 三档主体建筑占地之间至少留 4 格，实际可以更宽。道具的间隔仍按世界生成器原有规则处理。
- [按建筑选最近的路](../instruction/README.md#在路口选离指定建筑最近的路)时排除来路。从主路进入还要排除当前主路的直行方向，左右转入其他主路仍可参与。剩余至少两个候选且包含参考出口时才可选用此提示。该规则只影响指令选路，不改变记忆难度的路口计数。
- 选路概率只作用于可见、可区分、距离合格的候选路口。使用建筑轮廓和各条候选道路路面的最短距离，计入道路宽度和实际端点。最优距离最多 12 格，比第二近至少近 3 格。先按概率抽取，再补至最低次数。用 `--road-relation-probability`、`--min-road-relation-decisions`、`--min-road-relation-turns` 覆盖。最低转弯次数不能高于最低选路次数。可用 `--granularity anchor` 或 `--granularity natural` 独立切换[指令模式](../instruction/README.md)。旧命令里的 `decision` 会生成 `natural` 指令。
- 环境的目标重复率表示同模板建筑的额外实例占比。新模板优先选用不同的审核后名称。受整数取整和可用模板数量影响，实际重复率可能更高。报告分别记录模板与名称重复数。每张地图只用一种风格，`--style` 可选 `plains`、`desert`、`snowy`、`taiga`。
- 单独运行 `python -m instruction` 时，`--instruction-difficulty` 只控制[按建筑选路](../instruction/README.md)的概率与最低次数。若希望同时筛选地标转弯、路线长度和记忆等条件，请使用本页的生成入口。
- 障碍开启后可选 `--bypass-side left|right|random|either` 和 `--obstacle-hint on|off|mixed`。未提示时侧别控制参考演示，模型允许从可行的另一侧绕行。指定左右侧时至少有一个绕行障碍。

## 在同一世界分别生成拉杆和压力板路线

默认不生成交互门。单独传 `--interaction-mode on` 会启用木门、门边按钮和远程机关。也可以只用 `--interaction-types` 指定类型。显式传 `--interaction-mode off` 会忽略其他交互选项。

下面的第一条命令新建世界。每道铁门随机配一个拉杆或压力板，选定后随世界固定。第一批要求路线经过拉杆门，第二批复用同一世界，要求路线经过压力板门。

```bash
python -m difficulty --difficulty easy --seed 620100 --route-seed 73 --instruction-seed 42 --interaction-mode on --interaction-types pressure_plate,lever --required-interactions lever --interaction-hint explicit --map-dir dataset/.staging/remote5
python -m difficulty --difficulty easy --seed 620100 --route-seed 73 --instruction-seed 42 --interaction-mode on --interaction-types pressure_plate,lever --required-interactions pressure_plate --interaction-hint explicit --map-dir dataset/.staging/remote5 --reuse-world
```

- 默认情况下，机关沿主路位于门前 2 到 5 格，横向固定在距道路中心线 2 格的路沿。`--max-trigger-distance` 只调整纵向上限，可设为不小于 2 的整数。例如 `--max-trigger-distance 2` 固定为门前 2 格，`--max-trigger-distance 8` 则允许 2 到 8 格。实际位置受路段长度和可用空间限制。修改上限后需换新地图目录。
- `--min-interactions` 和 `--max-interactions` 默认每条去程经过 1 到 2 道门。`--required-interactions` 用于筛选已有路线候选。换种子后，某种机关可能没有生成。
- `--interaction-hint explicit` 说明要找哪种机关和如何操作，英文指令不透露远程机关位置。`partial` 只提通过门，`off` 省略开门提示，`mixed` 按路线随机选择其中一档。只改提示时可以复用原世界。

## 深坑和岩浆沟的提示对照

常规 `medium` 和 `hard` 障碍难度在新地图上交替放置绕行和跳跃障碍。绕行仍有 6 种模板，跳跃从原来的 6 种扩展到 8 种，包含道路深坑和岩浆沟。无需额外开关就有机会遇到它们，具体取决于世界种子、路旁可用空间和路线。默认提示设置沿用上表。

需要专门测试时，指定 `--obstacle-mode pit` 只生成深坑，`lava` 只生成岩浆沟，`gaps` 要求去程同时经过这两种障碍。这三个模式都会替换当前档位的默认障碍组合。

下面的两次生成使用同一张地图和相同的种子。新地图中的深坑和岩浆沟沿行进方向均为 1 格。第一批的英文指令提示在坑边起跳、跳过岩浆沟，第二批省略这些提示。旧地图中的 3 格岩浆沟仍提示冲刺跳。两批都保留世界中的障碍、路线标注和实际跨越检查。对照时可核对两批的 `path_world`、`obstacles` 和 `events`。

```bash
python -m difficulty --difficulty medium --seed 620100 --route-seed 42 --instruction-seed 42 --num-routes 1 --obstacle-mode gaps --obstacle-hint on --map-dir dataset/.staging/pair01
python -m difficulty --difficulty medium --seed 620100 --route-seed 42 --instruction-seed 42 --num-routes 1 --obstacle-mode gaps --obstacle-hint off --map-dir dataset/.staging/pair01 --reuse-world
```

## 输出与复用

默认 `--route-diversity prefer` 允许在途中经过完整的计数路段再选择终点。凑齐一批多条路线后，用每条路线剩余的尝试次数寻找重合更少的走法。第一条保持原样，同目标不同序数且共享完整尾段的对照也会保留。其余路线优先分开起终点、转弯和计数后的路段。找不到更合适的替代时沿用原路线，难度、序数和可见性要求不变。

用 `--route-diversity off` 复现原抽样流程。复现实验时请保持代码版本、世界标识、种子和其他参数一致。该开关独立于 `--ordinal-mode`，不会改变地图模板池或训练集划分。`generation_report.json` 中 `diversity` 记录替换前后的同向重合、双向共用路段、起终点数量与额外尝试，详见[路线生成](../route_generation/README.md)。

同一批使用一个 [WorldContext](../common/world_context.py)，按需建立场景、入口、路网、锚点、障碍物、路口、建筑范围和可见性索引。路口度数和整图统计按地图复用。启用序数和 `prefer` 时，先用当前体素和相机参数检查所有可走的连续直线段。若任一方向、任一侧都没有足够多栋同模板建筑持续可见，报告会记录一次地图级原因 `ordinal_visibility_unavailable` 并停止该图采样。预检通过后，每条候选仍须按实际的计数起点、可见区间和顺序验收。其他模式在第一条候选路线通过前置筛选后才加载体素。

相同相机参数下，同一建筑、位置、朝向和俯仰角的可见比例最多缓存 8192 条。每个路网索引另缓存最多 8192 个网格通行结果。两类缓存均在超出上限时淘汰最久未使用的记录。连续可见距离、建筑序数和路线验收仍逐条计算。

路径难度、环境筛选和指令生成共享当前候选的只读 [RouteContext](../instruction/route_context.py)。同一条路线只分析一次坐标、锚点、路段和路口。每次渲染独立生成导航事件，补采沿用原 `route_id` 时也会为新路径重新分析。

批次结束后释放缓存。最终复验从磁盘重新读取输入、建立索引并逐次计算可见比例。下一批即使使用 `--reuse-world` 也会重新建立索引。

`--map-dir` 下的 `difficulty_world.json` 记录世界参数和文件校验值。用相同世界参数加 `--reuse-world` 复用，增加一个路线批次。改变道路几何、障碍布置、建筑配置等需换新目录。

新建世界使用第 2 版校验记录，覆盖清单、体素、`world/level.dat`、`world/region/*.mca` 和启用的动态数据包。缺失、更改或增加区域文件时，在创建路线批次前停止。旧记录没有区域文件摘要，复用时会核对原有摘要并完整运行 `verify-map`，不自动更新旧记录。如果存档被改过，请恢复对应原件或在新目录重建。

以下命令复用前面的地图，选择单程路线。复用地图不会锁定轨迹，比较同一条路线的不同指令时需核对 `path_world`。

```bash
python -m difficulty --difficulty easy --reuse-world --map-dir dataset/.staging/profiles/easy --route-seed 42 --instruction-seed 42
```

每批位于 `routes/batch_XXXXXX/`。查看 `generation_report.json` 中的 `difficulty.plan`、`difficulty.environment` 和 `difficulty.routes`。去程路径存放在 `routes.json`，指令位于 `instructions/instructions.json` 或 `instructions/return_to_start.json`。往返仅在执行时展开。默认每条最多尝试 3000 次，可调 `--max-sampling-attempts`。若采样不足，保留拒绝原因，整批不发布。只有完成且回读一致的批次有 `.complete`。

已完成批次的报告保存原始指令摘要。单独用 `python -m instruction` 改写时，默认在原批次的 `instruction_versions/` 中另存。[版本选择和采集方法](../instruction/README.md#难度批次的指令版本)。

## 可选的备用世界种子

默认只生成指定世界。需要固定地图时，先用 `--reuse-world` 单独更换 `--route-seed`。允许同种风格的其他地图补位时，可以指定一组不重复的备用种子和一个空目录。

```bash
python -m difficulty --difficulty easy --style snowy --seed 91604 --reserve-seeds 91624 91644 --ordinal-mode on --granularity natural --num-routes 5 --num-variants 2 --map-dir dataset/.staging/snow_set --json-stdout
```

仅在合格路线不足时依次换世界，第一批完整通过后停止。难度、地图风格和各项要求保持不变。显式设置的路线和指令种子沿用原值，未指定时随世界种子变化。配置、文件和校验错误直接报错。`--reserve-seeds` 不能和 `--reuse-world` 同时使用。

每次尝试放在单独的 `map_种子` 子目录，`selection.json` 记录候选种子、实际尝试、拒绝报告位置及选中的目录。全部不足时返回失败，`selected` 为 `null`。只采集回执中 `map_dir` 指向的完整批次，保留未选中的报告用于统计失败率。

## 接采集

生成阶段只产出世界、路线和指令。已配置真实采集后端时，以上述首次生成的批次为例，使用下面的命令。单程去掉 `--return-to-start`。更换批次时显式指定路线文件。

```bash
python -m capture --map-dir dataset/.staging/profiles/easy --routes-path routes/batch_000001/routes.json --return-to-start --variant-id 0 --output-dir dataset/profile_capture
```

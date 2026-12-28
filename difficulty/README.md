# MC-VLN 五维难度

## 同模板建筑序数

`--ordinal-mode off` 是默认值，场景保留 301 个候选模板。启用 `--ordinal-mode on` 时排除 176 个普通房屋模板，先选择能重复计数的建筑，再布置同模板、同配色、同朝向的一排实例。配额和风格仍然生效。重复目标有优先权，环境难度里的模板复用比例仍是目标值，实际比例见 `generation_report.json`。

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

## 深坑和岩浆沟的提示对照

常规 `medium` 和 `hard` 障碍难度在新地图上交替放置绕行和跳跃障碍。绕行仍有 6 种模板，跳跃从原来的 6 种扩展到 8 种，包含道路深坑和岩浆沟。无需额外开关就有机会遇到它们，具体取决于世界种子、路旁可用空间和路线。默认提示设置沿用上表。

需要专门测试时，指定 `--obstacle-mode pit` 只生成深坑，`lava` 只生成岩浆沟，`gaps` 要求去程同时经过这两种障碍。这三个模式都会替换当前档位的默认障碍组合。

下面的两次生成使用同一张地图和相同的种子。新地图中的深坑和岩浆沟沿行进方向均为 1 格。第一批的英文指令提示在坑边起跳、跳过岩浆沟，第二批省略这些提示。旧地图中的 3 格岩浆沟仍提示冲刺跳。两批都保留世界中的障碍、路线标注和实际跨越检查。对照时可核对两批的 `path_world`、`obstacles` 和 `events`。

```bash
python -m difficulty --difficulty medium --seed 620100 --route-seed 42 --instruction-seed 42 --num-routes 1 --obstacle-mode gaps --obstacle-hint on --map-dir dataset/.staging/pair01
python -m difficulty --difficulty medium --seed 620100 --route-seed 42 --instruction-seed 42 --num-routes 1 --obstacle-mode gaps --obstacle-hint off --map-dir dataset/.staging/pair01 --reuse-world
```

## 输出与复用

同一批生成多条路线时默认 `--route-diversity prefer`。程序先按原约束凑齐整批，再用每条路线剩余的尝试次数寻找重合更少的走法。第一条保持原样，同目标不同序数且共享完整尾段的对照也会保留。其余路线优先分开起终点、转弯和计数后的路段。找不到更合适的替代时沿用原路线，难度、序数和可见性要求不变。单条路线不额外搜索。

用 `--route-diversity off` 复现原抽样流程。复现实验时请保持代码版本、世界标识、种子和其他参数一致。该开关独立于 `--ordinal-mode`，不会改变地图模板池或训练集划分。`generation_report.json` 中 `diversity` 记录搜索前后的同向重合、起终点数量与额外尝试，详见[路线生成](../route_generation/README.md)。

同一批使用一个 [WorldContext](../common/world_context.py)，按需建立场景、入口、路网、锚点、障碍物、路口、建筑范围和可见性索引。路口度数和整图统计按地图复用。第一条候选路线通过前置筛选后，程序才读取英文模板和体素，建立可见性索引。相同相机参数下，同一建筑、位置、朝向和俯仰角的可见比例最多缓存 8192 条，超出时先淘汰最久未使用的记录。连续可见距离、建筑序数和路线验收仍逐条计算。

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

## 接采集

生成阶段只产出世界、路线和指令。已配置真实采集后端时，以上述首次生成的批次为例，使用下面的命令。单程去掉 `--return-to-start`。更换批次时显式指定路线文件。

```bash
python -m capture --map-dir dataset/.staging/profiles/easy --routes-path routes/batch_000001/routes.json --return-to-start --variant-id 0 --output-dir dataset/profile_capture
```

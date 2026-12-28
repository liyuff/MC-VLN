# MC-VLN 视觉模型评测

给定一条导航指令和当前第一人称画面，模型选择一个动作。Minecraft 执行动作后返回新画面，循环到模型停止、达到决策上限或触发日常模式的距离早停。命令行每次评测一条路线。

支持能接收图像的 OpenAI 兼容 Chat Completions 接口。HTTP 客户端仅依赖 Python 标准库。其他协议可通过下文的 Python 函数接入，沿用相同的动作校验与计分规则。

## 1. 离线检查

在项目根目录运行，使用 Python 3.10 或更高版本。离线单测无需数据集、游戏、密钥或网络。已有 Pillow 时可跳过安装。

```bash
python -m pip install "Pillow>=9.1"
python -B -m unittest discover -s api_eval -t . -v
```

实际样本来自本机的 [MC-VLN 数据集](../dataset_tools/README.md)。仓库不附带采集数据。把下方 `episode_000001` 替换成 `dataset/index.jsonl` 中已有的 `episode_id`。每次使用全新的输出目录，放在数据集以外。示例中的 `api_runs/` 已在仓库根目录的 Git 忽略列表内。

```bash
python -B -m api_eval --dataset dataset --episode episode_000001 --mock --replay --out api_runs/replay-01
```

回放只读采集的首帧，返回模拟动作，不执行游戏步。打开 `api_runs/replay-01/summary.json`，应看到 `ending="replay"`、`calls=1`、`sim_steps=0` 和 `scored=false`。

## 2. 运行闭环

每次评测在启动游戏、回放或发出第一条请求前，先检查所选样本引用的 `dataset/worlds/<世界编号>/`。程序核对清单、体素和导出的 `save/`，运行 `verify-map` 解码存档。校验失败时停止本局。单次命令自动执行检查，直连和标准输入输出协议使用同一入口。

### 选择实时画面分辨率

默认使用 **480p（854×480）**。运行 `python -m api_eval` 或 `python -m api_eval.server` 时，用 `--resolution` 为整局选择一档。参数只控制实时画面的像素尺寸。视场角、光影、材质、动作和评分仍沿用原设置。

| 参数 | 送给模型的画面 | 渲染尺寸 |
| --- | --- | --- |
| `--resolution 360p` | 640×360 | 640×360 |
| `--resolution 480p`（默认） | 854×480 | 856×480，左右各裁 1 列 |
| `--resolution 720p` | 1280×720 | 1280×720 |
| `--resolution 1080p` | 1920×1080 | 1920×1080 |

例如，用 720p 运行不调用模型的实时试验，输出到新目录。

```bash
python -B -m api_eval --episode episode_000001 --resolution 720p --mock --max-calls 3 --out api_runs/mock-720p
```

程序按所选档位直接渲染，不放大低分辨率录屏。发送前会核对图片尺寸。成功运行后，`summary.json` 的 `resolution` 和 `frame_size` 分别记录档位和实际宽高。更高分辨率可能增加渲染、传输和图像 token 开销。

离线 `--replay` 保留录制帧原尺寸，摘要中档位为 `recorded`，请省略 `--resolution`。此参数不会修改数据集采集配置。

### 运行实时评测

实时运行需要可用的 [MineStudio 渲染环境](../capture/README.md) 和样本对应的世界存档。请在已配置渲染环境的机器上执行。使用无显示器的 Linux 环境时，可在以下命令前加 `xvfb-run -a`。

先试一次离线控制。去掉 `--replay` 后会启动游戏。下方模拟动作依次为前进 5 步、右转 90°、停止，预期共执行 14 个游戏步。

```bash
python -B -m api_eval --episode episode_000001 --mock --max-calls 3 --out api_runs/mock-01
```

### 配置视觉模型

| 设置 | 用途 |
| --- | --- |
| `MCVLN_API_URL` | 完整的接口地址，以 `/chat/completions` 结尾。使用 HTTPS，回环地址也可以使用 HTTP。地址不可含用户名、密码、查询参数或片段 |
| `MCVLN_API_KEY` | Bearer 密钥。仅在访问本机回环服务时可省略。用当前进程的环境变量提供，程序不自动读取配置文件 |
| `--model` | 服务提供的视觉模型标识，例如 `your-vision-model` |
| `--max-calls` | 每条路线的最大决策次数，默认 1。遇到 `stop` 立即结束 |
| `--eval-mode` | 默认 `daily` 开启距离早停。正式评测用 `benchmark` 关闭距离早停。两种模式均保留 `--max-calls` 上限 |
| `--timeout` | 单次 HTTP 连接及读写的超时秒数，默认 90，可设为大于 0、至多 600 |
| `--memory` | 直连模式的单局记忆，选 `none`、`visual` 或 `semantic`。默认 `none` |
| `--route-width-blocks` | RAR 使用的道路总宽，默认 `auto`，也可用正数，例如 `2.5` |

下面的 Bash 示例使用占位地址和模型名。替换为自己的配置，按提示输入密钥。请勿把密钥写进代码、命令参数或 Git。模型服务会收到该样本的图像和指令，真实调用可能产生费用。

```bash
export MCVLN_API_URL='https://example.invalid/v1/chat/completions'
read -rsp 'API key: ' MCVLN_API_KEY
echo
export MCVLN_API_KEY
python -B -m api_eval --episode episode_000001 --model your-vision-model --max-calls 1 --out api_runs/probe-01
```

先确认 `decisions.jsonl` 有一条符合要求的动作，再在同一终端运行多步评测。这里以 32 次为例，按任务自行调整。以下命令用于日常实验。

```bash
python -B -m api_eval --episode episode_000001 --model your-vision-model --max-calls 32 --out api_runs/eval-01
unset MCVLN_API_KEY
```

### 日常实验与正式评测

正式评测时，配置好环境变量后改用以下命令。直连和标准输入输出接口都支持 `--eval-mode`。

```bash
python -B -m api_eval --episode episode_000001 --model your-vision-model --max-calls 32 --eval-mode benchmark --out api_runs/benchmark-01
```

日常模式 `daily` 使用本程到目标的历史最短三维距离 `mn`。从初始位置起，每个游戏步都更新 `mn`，包括单个动作中途经过的位置。往返路线去程以折返点为目标，首次进入折返半径时切换为起点，并重置最短距离和检查窗口。

每个非停止动作完成后，如果还有决策预算，评测端在发送下一次请求前检查一次。最近连续 3 次检查必须同时满足以下两项才会早停。

1. 每次距离都严格大于 `mn + 20` 格。等于阈值会打断连续计数，刷新最短距离也会清空窗口。
2. 第 3 次距离大于或等于第 1 次距离减 1 格。若这段时间净靠近目标超过 1 格，则允许继续纠错，下一次用最近 3 次检查重新判断。

从 `mn_stop.rule_version=2` 起，每一程还跟踪参考路线的有序进度。实际位置在新参考点的 1.5 格范围内，且该点位于实际水平行程允许的前向窗口内时，清空连续计数。向前查找最多 20 步。转身、停留和重走已经计入的路段不会累积新进度。到达折返点后重新记录返程进度。

`rule_version=3` 修正了两个会误停的情形。有新增进度且结束时仍在参考路线附近的动作不计入连续停滞次数。例如到达路口后短距离对齐再转弯，此时只检查后两个动作。若动作中途经过参考点、结束时已偏离路线，仍会检查本次距离。遇到绕行障碍时，仅在计算进度的参考线上逐渐加入最多半格的横向偏移，对准实际方块中心，让左右两条通行道都能获得进度。过障方向和是否通过仍由独立的过障检查判定。

为了识别不足一格的短动作，评测端把位置投影到相邻参考线段。每前进至少 0.1 个参考步，就更新已到达的最远进度。多次短移动可以累积，后退、重走和原地跳跃不能重复获得进度。报告中的 `reference_step` 是匹配到的整数参考点，`credited_step` 是已记录的连续进度。

进度检查只用于 `daily`。模型收不到参考路线、目标坐标和进度。`benchmark` 关闭距离早停。比较旧实验时同时核对 `eval_mode` 和 `mn_stop.rule_version`。

例如 `mn = 4` 且没有新增路线进度时，距离依次为 25、27、28 格会触发早停。若依次为 32、30、28 格，模型正在靠近目标，会继续执行。

### 输入与输出格式

每次发送一张当前 JPEG、完整导航指令和最近 12 个已执行动作。指令与历史编码在文本部分，图像通过 `image_url` 的 JPEG data URL 传递。参考路径、目标坐标、实际位姿和专家动作保留在评测端。

直连客户端支持以下三种模式。启用记忆时，图片按时间排列并标注决策序号，最后一张为当前画面。

| 模式 | 额外输入 | 输出约定 |
| --- | --- | --- |
| `none` | 无 | 动作和步数 |
| `visual` | 上一次至前三次决策的画面，最多三张 | 动作和步数 |
| `semantic` | 上一帧、此前最近两张关键帧和上次生成的进度摘要 | 动作、步数和新的 `memory` 字符串 |

关键帧选自首帧、转向动作之前的帧以及每第 8 次决策的画面。摘要由导航模型在同一次回复中更新，记录已见地标、进度和下一目标。每步都需返回一行非空可打印文本，最多 256 字符，包括停止动作。客户端只在完整校验后更新记忆，摘要不写到轨迹文件。每局从第 1 步开始，遇到停止或新一局清空历史，不从旧断点恢复。每个并行任务使用独立的 `ChatClient` 实例。

下面的示例要求服务支持单次最多四张图片。视觉输入会增加 token 消耗。单帧基线、短期画面和关键帧加摘要的实验应分别输出，保持路线、步长、调用上限和计分参数相同。离线脚本动作 `--mock` 不使用记忆。

```bash
python -B -m api_eval --episode episode_000001 --model your-vision-model --max-calls 128 --memory visual --out api_runs/visual-01
python -B -m api_eval --episode episode_000001 --model your-vision-model --max-calls 128 --memory semantic --out api_runs/semantic-01
```

模型应在 `choices[0].message.content` 中返回一个 JSON 字符串。`semantic` 模式例如 `{"action":"forward","ticks":5,"memory":"Passed the tower. Look for the next gate."}`。其余两种模式使用下面的格式。

```json
{"action":"forward","ticks":5}
```

| action | ticks | 含义 |
| --- | --- | --- |
| `forward` | 1–25 | 向前移动指定的游戏步数 |
| `jump_forward` | 1–25 | 持续前进，只在第一个游戏步按下跳跃键 |
| `left` 或 `right` | 1–9 | 每个游戏步转向 10° |
| `stop` | 0 | 在当前位置结束 |

无效动作、HTTP 错误、超时将结束本次运行。客户端不自动重试或跟随重定向。请求超时后请先核对服务端用量。

## 3. 读结果

| 文件 | 内容 |
| --- | --- |
| `summary.json` | 决策数、游戏步数、终止原因、终点距离、累计用量、是否计分以及成功标志 |
| `decisions.jsonl` | 每次模型决策的动作、步数、耗时、用量与对应帧 |
| `trajectory.jsonl` | 初始位置和逐游戏步的实际位置、朝向与控制量。实际跳跃键状态记为 `jump`，首帧为 `null` |
| `step_*.jpg`、`final.jpg` | 每次决策前的画面与最后一帧 |

新摘要用 `sr_version=2` 标记成功率口径。普通导航任务中，模型主动输出 `stop` 且停止时距终点的三维距离不超过 2.5 格即成功。即使途中进入过终点范围，最终停在范围外或耗尽预算而未停止仍计为失败。往返任务还须先进入折返点 0.75 格范围，再返回起点并满足停止条件。独立开门交互任务仍要求通过规定的交互检查，结果见 `interaction_passages`。

模拟、回放、单次试通和运行错误不计分，`success` 为 `null`。服务未报告的 token 数以 0 填充。输出含样本数据，请保留在本地。

在 `summary.json` 中查看 `eval_mode` 和 `mn_stop`。后者记录是否开启、当前程历史最短距离、距离余量、窗口大小和是否触发。距离早停时 `ending="mn_early_stop"`，真实多步任务计为失败，`calls` 和用量只包含已实际请求的决策。若最后一步耗尽预算且模型没有主动停止，仍记为 `ending="budget"`。早停会截短轨迹，比较终点误差和路线忠诚度时应按评测模式分组。

评测端仍按实际位置和跳跃动作记录 `obstacle_passages`，用于检查是否起跳、越过并落地，绕行方向是否符合指令，返程是否经过原来的一侧。这些记录只用于诊断，未通过跳跃或绕行检查也可以成功。偏离参考路线的程度由原有 RAR 反映，RAR 不设成功门槛。OSR 的计算保持不变。旧摘要可能把通过障碍作为成功条件，跨版本比较时请先核对判分口径。采集和数据集验收沿用原规则。

`success` 对应上面的 SR v2。`obstacle_success` 表示所有普通障碍是否通过，无此类障碍时为 `null`。`strict_success` 要求任务成功且所有普通障碍通过。没有普通障碍时，该项与 `success` 一致。三项在不计分的回合都没有有效分数。另请核对 `fov`、`planned_fov`、`camera_matches_plan`、`granularity` 和往返的 `turnaround_radius`，避免混用不同设置。

### 路线忠诚度 RAR

具备道路编号的计分样本在 `summary.json` 中记录 `route_width_blocks`、`rar_version` 和 `rar`。直连命令还记录 `memory_mode`。

默认的 `auto` 按当前参考路段的实际方块边界计算。`bbox_xz` 的最小值和最大值都是已铺设的方块下标，因此 X、Z 两轴的路面范围均为闭区间 `[min, max + 1]`。例如，Z 轴上铺了 −1、0、1 三列方块，路面覆盖 [−1, 2]。没有 `bbox_xz` 时沿用中心线和路宽。指定总宽为 3 格时，按到有限中心线的水平距离不超过 1.5 格计算，路段两端是圆弧。

`rar_version=3` 在 v2 方块边界的基础上，将经地图和锚点共同确认的门口接路段纳入当前这次道路访问。`auto` 在铺装外按总宽 1 格计算门口通道。固定路宽时，接路段沿同一垂直接近方向延伸至道路中心，使用指定的总宽。计分只用已存的参考几何，其他道路和同一路段的其他访问不因此扩宽。

v2 修正了 `auto` 的方块边界。没有版本字段的旧摘要按 `[min − 0.5, max + 0.5]` 计算。跨版本比较时，请用保存的实际轨迹、路线和地图清单按同一版本及路宽重算。

每个游戏步在 XZ 平面的位移按边界裁剪，只有位于当前路段的部分计入 `inside`。原地转动不增加总里程 `total`。每程的 `rar` 为 `inside / total`，展示为百分数时乘以 100。单程只读 `rar.outbound`。往返按首次抵达折返点的实际帧切开，`rar.return` 按逆序路段计算。没有开始返程时该项为 `null`，没有移动的阶段其比值为 `null`。汇总时单列无数据的数量。

短距离早停也可能得到很高的 RAR，请同时查看成功率、终点距离和行程。改变 RAR 路宽不会改变停止半径、动作或任务成败。

## 4. 其他模型协议

可使用 Python 回调替换 HTTP 客户端。下面的离线示例在第一帧返回模拟停止动作。在项目根目录运行，需已准备对应样本。

```python
from api_eval import server

def decide(observation):
    return {
        "id": observation["id"], "step": observation["step"],
        "model": observation["model"], "mock": True,
        "action": "stop", "ticks": 0, "elapsed_ms": 0, "usage": {},
    }

args = server.parse_args([
    "--episode", "episode_000001", "--model", "demo", "--mock", "--replay",
    "--out", "api_runs/adapter-01",
])
print(server.evaluate(args, decide))
```

同一进程连续评测多个样本时，可以先检查本批全部选中世界，再启动第一局。下例沿用上面的离线回调和数据集。每局应使用独立输出目录，若使用有记忆的模型适配器，请为每局重新创建适配器。

```python
from dataset_tools import WorldPreflight

jobs = [server.parse_args([
    "--episode", episode, "--model", "demo", "--mock", "--replay",
    "--out", f"api_runs/batch-01/{episode}",
]) for episode in ("episode_000001", "episode_000002")]
batch = WorldPreflight.prepare(jobs[0].dataset, [job.episode for job in jobs])
for job in jobs:
    print(server.evaluate(job, decide, preflight=batch))
```

同一 `WorldPreflight` 内每个世界只完整解码一次。每局仍重新检查磁盘文件的内容摘要，批内文件有改动会停止。新批次或独立进程会重新检查，预检结果不会写入数据集。

回调接收 `id`、`step`、`model`、`instruction`、`history` 和 `jpeg`（纯 Base64）。前三项原样返回，`mock` 必须与运行模式一致。接入真实服务时移除 `--mock` 与 `--replay`，设置 `mock=False` 和决策上限，填写耗时及服务提供的 `prompt_tokens`、`completion_tokens`。

需要独立控制进程时，可运行 `python -m api_eval.server` 并传入相同的样本、模型、预算和输出参数。每轮从标准输出读取以 `MCVLN ` 开头的一行观察 JSON，将上述回复作为单行 JSON 写入标准输入并刷新。结束标志为 `MCVLN_RESULT ` 和摘要 JSON。每条回复连同换行不得超过 16 KiB。

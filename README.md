> # ⚠️ 本仓库已停止更新（2026-12-10）
>
> 本产品已品牌升级为 **Ailike Video Clip**，开发维护全部迁移到新仓库：
>
> ## 👉 https://github.com/fire0928/Ailike-video-clip
>
> - 新仓库包含全部最新功能（多模型提示词方言、45 秒长镜头、特惠中转通道等）
> - 本仓库不再接受更新，请前往新仓库 clone / 提 issue / 看文档
> - skill 的技术调用名 `agnes-clip` 保持不变，已有用户升级时直接指向新仓库即可

---

# Agnes Clip · 一句话到成片（旧版存档）

Codex 用户可用 `$agnes-clip` 启动，并按 [Codex 内置 GPT Image 首帧流程](references/codex_frames.md) 逐镜生成和导入首帧。

把「一句话创意」变成一条**有场景、有对白、会说话**的竖屏短剧。

视频走云端算力，不占本地显卡。**全程不需要你手动切流程**，但每一步都留了验收门 —— 出问题能立刻定位到是哪一环。

> 当前版本 **v2.2.2**。Codex 使用内置 GPT Image 生成首帧，支持按镜导入和断点续跑。

---

## 三步装完就能用

### 第 1 步：装 skill

**方式 A（推荐，能自动更新）**：直接 clone 仓库

```bash
git clone https://github.com/fire0928/agnes-clip-skill.git ~/.workbuddy/skills/agnes-clip
```

克隆下来就已经是 git 仓库了，以后作者更新，你 `git pull` 一下就同步。

**方式 B（拿到 zip）**：解压到下面任意一个位置：

| 位置 | 作用范围 |
|---|---|
| `~/.workbuddy/skills/` | 这台电脑的所有项目都能用（推荐） |
| `<项目>/.workbuddy/skills/` | 只有这个项目能用，可分享给同事 |

Windows 实际路径就是 `C:\Users\<你的用户名>\.workbuddy\skills\`。

装完**重启一下 WorkBuddy**。

### 第 1.5 步：接上自动更新（**一条命令，之后就不用管了**）

不管你是 clone 装的还是解压 zip 装的，都可以跑这一条：

```bash
python ~/.workbuddy/skills/agnes-clip/tools/git_sync.py link
```

它会把当前目录接成一个 git 仓库并连到作者的公开仓库。接完之后：

| 你的需求 | 怎么做 |
|---|---|
| 手动看一眼有没有新版 | `python tools/git_sync.py check` |
| 手动更新 | `python tools/git_sync.py pull` |
| **每天自动更新** | 见下面「挂成定时任务」 |

> ⚠️ 接上之后，本地改过的 skill 文件会被 `pull` 覆盖（改之前会先自动暂存，不会真丢）。
> 想自己改代码就别接，或者改完先 `git stash` 存着。

#### 挂成定时任务（每天自动更新）

**Windows**：

```powershell
$skill = "$env:USERPROFILE\.workbuddy\skills\agnes-clip"
$py = "C:\Users\<你的用户名>\.workbuddy\binaries\python\envs\default\Scripts\python.exe"
# 每天 9:30 跑一次（--quiet 表示没更新就不出声）
$action = New-ScheduledTaskAction -Execute $py -Argument "`"$skill\tools\git_sync.py`" pull --quiet" -WorkingDirectory $skill
$trigger = New-ScheduledTaskTrigger -Daily -At 9:30am
Register-ScheduledTask -TaskName "agnes-clip 自动更新" -Action $action -Trigger $trigger
```

**Linux / Mac**（加到 crontab，每天 9:30）：

```cron
30 9 * * * cd ~/.workbuddy/skills/agnes-clip && python3 tools/git_sync.py pull --quiet
```

### 第 2 步：填密钥

在对话框里直接说：

> 用 agnes-clip skill 帮我配置一下

或者手动跑（Python 3.13）：

```bash
python ~/.workbuddy/skills/agnes-clip-平哥分享版/scripts/ac.py setup
```

它会逐项问你：Agnes 端点、Agnes key、视频模型、推理模型、生图模型……**直接回车就是保留原值**，所以可以只填你缺的那几项。

密钥最终存在 `~/.workbuddy/agnes-clip.json`（这个文件不要外传）。

### 第 3 步：开工

```
/做一条片子 一只不肯死的猫在雨里等了主人三年
```

或者直接说「用 agnes-clip 做一个催泪短剧，主题是 XXX」——AI 会加载这个 skill 走完全流程。

---

## 快捷指令（斜杠命令）

装完 skill 后，**建议先跑一次 `/装快捷指令`**，它会把下面这些命令复制到 WorkBuddy 的命令目录，之后在对话框输入 `/` 就能看到：

| 命令 | 干什么 | 什么时候用 |
|---|---|---|
| `/做一条片子` | 从创意一路做到成片 | 开工 |
| `/片子状态` | 看项目进度到哪一步 | 不知道下一步该干啥时 |
| `/出角色卡` | 生成角色设定卡（正脸 + 多格稿 + 角度图） | 角色定妆，要给人过目造型时 |
| `/重切角度图` | 从设定卡重切正/侧/背角度图 | 换卡后想重新裁 |
| `/世界观` | 世界观工作台：网页里看/改剧本、分镜、角色、道具、场景，多集可切 | 想一眼看全所有设定时 |
| `/配置` | 打开配置界面（7 个 TAB） | 要改密钥、换模型、换出图通道 |
| `/出图通道` | 给单个项目选出一条图通道 | 每个新片子开工前 |
| `/配乐台` | 试听配乐、逐镜调音量 | 精修阶段 |
| `/装快捷指令` | 一次性装好上面这些命令 | 刚装完 skill 时 |

> 以后 skill 升级了，重跑一次 `/装快捷指令` 就能更新：**同名覆盖、不同名新增**，不会残留旧命令。

> 复制完需要**重启 WorkBuddy** 才会出现在 `/` 列表里。

---

## 🔥 流程控制台（推荐入口）

```bash
python scripts/ac.py studio "<系列目录>"        # 例如 .../maoge-series
```

浏览器自动打开 `http://127.0.0.1:8770/`。

**一个页面看全，并且随时能改需求**：

| 标签页 | 内容 |
|---|---|
| 总览 | 阶段进度条 + 情绪曲线图 + 一键跑 |
| **需求分析** | 工单**可直接编辑保存**；保存后 story 及之后的阶段自动作废 |
| **情绪/逻辑分析** | logline四要素 / 情绪曲线 / 母题 / 因果链 / 问答闭环 / 短剧节奏指标 |
| 分镜表 | 每镜动作、台词、强度、「因为…所以…」 |
| **角色图** | **真实定妆图**（正脸 + 设定卡 + 三视图） |
| 道具/场景 | 真实道具参考图 + 场景板 |
| **首帧图** | **真实首帧图**，一镜一张 |
| 视频片段 | 可直接播放 |
| 执行日志 | 每步在干什么、跑了多久 |

### 分阶段跑

```bash
python scripts/ac.py flow ep05 --list          # 看有哪些阶段
python scripts/ac.py flow ep05                 # 一路跑到逻辑自检
python scripts/ac.py flow ep05 --stage brief   # 只跑需求分析
python scripts/ac.py flow ep05 --from story    # 需求改了，从编剧接着跑
```

十个阶段：
`init 建项目 → brief 需求分析 → story 编剧 → shots 拆分镜 → check 逻辑自检
→ cast 角色定妆 → props 道具场景 → frame 首帧 → video 视频 → assemble 合成`

### 剧本分析报告

```bash
python scripts/ac.py analyze ep05
```
→ `report/analysis.md` + `report/analysis.json`

---

## 世界观工作台

一个网页，把一个项目的所有设定摊开看和改：

```bash
python scripts/ac.py worldview "<项目目录>"
```

浏览器自动打开 `http://127.0.0.1:8777/`。

**左边**是剧集列表和栏目导航，**右边**是内容：

| 栏目 | 能看 | 能改 |
|---|---|---|
| 世界观 | `世界观.md` 全文 | ✅ |
| 剧本 | 梗概、类型、`story.md` | ✅ |
| 分镜 | 每镜台词/角色/动作/微表情/场景/两级提示词 | 只读 |
| 角色 | 定妆图、中英描述、音色、服装锁定、是否共享库 | ✅ 描述/音色/服装锁定能改 |
| 道具 / 场景 | 参考图、陈设、机位表 | ✅ 道具描述能改；场景只读 |

顶栏实时显示：多少镜、已出片几个、已出首帧几个、多少角色道具场景。

**多集**在左栏列着，点一下就切过去 —— 同系列的每一集都能这么看。
系列共用的设定写在系列根目录的 `世界观.md`，页面里有单独的栏目。

改完点右上角「保存」直接写回磁盘。**改了分镜不会自动重出片**，
要重跑哪几镜自己定：`ac.py video --only Sxx --wait`。

---

## 配置界面怎么用

`/配置` 会在本机起一个网页（默认 `http://127.0.0.1:8765/`），自动打开浏览器。

**注意**：这是一个后台常驻进程，**启动它的那个终端窗口不能关**，关了页面就断。

页面分 7 个 TAB：

| TAB | 管什么 |
|---|---|
| **总览** | 6 条通道的模型 / 端点 / Key 一张表看完 |
| **生图** | 切 Agnes / GPT Image / 自定义 OpenAI 兼容通道 |
| **推理编剧** | 写剧本用的模型和端点 |
| **生视频** | 视频模型、并发数、时长 |
| **配音** | 音色映射、语速 |
| **配乐** | 通道二选一（ComfyUI / 火山引擎）+ 各自参数、默认时长、默认提示词 |
| **系统** | 其它杂项 |

改完点「保存配置」写进全局配置，立刻生效。

### 出图通道：全局 vs 项目

**全局**（配置页「生图」TAB）影响所有没单独指定的项目。
**项目级**（`/出图通道`）只影响这一个项目，写在该项目的 `project.json` 里。

推荐做法：**每个项目开工前用 `/出图通道` 选一次**，这样同一个 skill 能同时跑 Agnes 和 GPT Image 两条线，不用反复改全局。

### 第三方中转网关报 403？

**已经处理好了，不用管。** 这类中转会用 Cloudflare 检查浏览器签名，Python 默认发过去会被拦（报 `403 error code 1010`）。

本 skill 发请求时**自动带完整浏览器头**（User-Agent、Accept、Accept-Language、Sec-CH-UA、Origin、Referer 全部按目标域名拼），所以直接用就行。

如果你自己改了 `scripts/ac.py` 里的 `BROWSER_HEADERS` 又开始报 403，把那几行恢复回去就行。

---

## 配乐：两条通道，按有没有显卡选

配乐是本 skill 里唯一「必须有算力」的一环。现在有两条路，出口都是 `audio/bgm.mp3`，后面的逐镜调音量、配乐台、合成都一模一样。

| 通道 | 走什么 | 什么时候用 | 成本 |
|---|---|---|---|
| **ComfyUI**（默认） | 本地/远程 ComfyUI + MiniMax Music3，一条片子一次出完 | 有显卡、卡空着 | 0（自己的电） |
| **火山引擎** | AI 音乐生成（豆包音乐模型）OpenAPI | 没卡、卡在排队、赶时间 | **0.002 元/秒**，100 秒约两毛 |

### 切到火山只要三步

1. 去火山控制台右上角「密钥管理」新建一对 **AccessKey / SecretKey**（建议用子账号），顺便在「AI 音乐生成」控制台把**按时长后付费**开关打开。
2. 打开 `/配置` → 「配乐」TAB → 通道选 **火山引擎** → 填 AK/SK → 点**测试连接**（显示「签名通过」就对了）。
3. 照常 `music` 或 `auto --music`。

只想试一次、不改全局：

```bash
python scripts/ac.py music <项目目录> --provider volc --duration 104 --caption "felt piano, low strings, 58bpm, minor"
```

### 三件必须先知道的事

- **纯音乐单次最多 60 秒**。片子更长时脚本会自动切段（每段留 2 秒交叉淡化重叠）再拼回一条，最后统一做响度归一化。代价是段与段之间能听出"换段"——**能用 ComfyUI 一次出整条，就别分段**。
- **两个计费入口不互通**：`GenBGMForTime`（按时长后付费）和 `GenBGM`（套餐包）。本 skill 默认走前者。走错会报 `200028 没有可用资源包`。
- **描述用中文写具体**。v5.0 不再支持"曲风/情绪/乐器"这类打勾选项，全靠一段文字；写"温暖治愈"这种通用词容易撞版权校验（`50000001`），写清乐器、节奏、场景、情绪反而稳。

报错对照表、签名细节、接口字段都在 [`providers/volc_music.md`](providers/volc_music.md)。

---

## 完整工作流（15 步）

| # | 阶段 | 命令 | 产出 | 验收门 |
|---|---|---|---|---|
| 0 | 立项 | `init` | `project.json` | `status` 不报错 |
| 1 | 剧本骨架 | `story`（建议手改） | `script/story.md` | 有高低点、母题回环、做过删一镜测试 |
| 2 | 镜头表 | 手写 `shots.json` | 全片字段表 | 每镜有动作、有布景、双人镜有人数 |
| 3 | 角色 | `char-gen` / `char-add` | `assets/characters/` | **亲眼看定妆图**，脸不能撞；设定卡每一格都得是同一个人 |
| 4 | 道具 | `prop-gen` | `assets/props/` | 只建近景看得清的 |
| 5 | 场景板 | `scene-gen` | `assets/scenes/` | 同场景各机位墙和家具一致 |
| 6 | 首帧 | `frame` | `frames/S*.jpg` | 人数对、无多余人、左右站位对 |
| 7 | 视频 | `video --wait` | `clips/S*.mp4` | 段数 = 镜数 |
| 8 | 质检 | 抽帧 + 音轨转写 | `qa/` | 台词真念了、没穿帮、没跳轴 |
| 9 | 配乐 | `music` → `music-ui` | `audio/bgm.mp3` | loudnorm 归一化、时长够；火山通道 >60s 自动分段 |
| 10 | 音效 | 真素材 | `audio/sfx/` | 落点卡转折处，峰值 ≈ −16dB |
| 11 | 转场 | 写 `shot.x` | 合成时生效 | 硬切统一 0.1s |
| 12 | 字幕 | 写 `shot.subs` | `out/_subs_shots.ass` | 每句一排、≤14 字 |
| 13 | 合成 | `assemble --subs --voice` | `out/final.mp4` | 总时长没被截断 |
| 14 | 验收 | `audit` | `AUDIT.md` | 响度 −16~−17 LUFS |
| 15 | 交付 | 复制成 `out/<片名>.mp4` | 成片 | 清掉临时文件 |

**人工介入只有五处**：剧本定稿、场景板验收、首帧验收、质检、精修。其余都能批量跑。

---

## 常用命令速查

```bash
AC="python ~/.workbuddy/skills/agnes-clip-平哥分享版/scripts/ac.py"

$AC setup                              # 首次配置密钥
$AC config-ui                          # 打开配置界面
$AC pick-image <项目目录> --channel gpt-image   # 换出图通道
$AC init <项目目录> --title "片名"      # 立项
$AC worldview <项目目录>                # 世界观工作台（定人设/场景基调）
$AC flow <项目目录> --idea "..."        # 流程引擎：创意 → 9 个显式阶段
$AC studio <项目目录>                   # 流程控制台（网页版，全流程可视化）
$AC analyze <项目目录>                 # 剧本分析报告（情绪曲线/logline/母题回环）
$AC check <项目目录>                   # 剧本自检（逻辑/节奏/结构硬伤/镜头覆盖）
$AC char-gen <项目目录> --name 小林 --desc "..."   # 角色定妆（正脸 + 设定卡）
$AC char-gen <项目目录> --name 小林 --card-style turnaround   # 换设定卡版式
$AC char-gen <项目目录> --name 小林 --no-card         # 只出正脸
$AC char-gen <项目目录> --name 小林 --channel gpt-image # 指定通道（两段必须同通道）
$AC views <项目目录>                          # 从设定卡重切角度参考图
$AC prop-gen <项目目录> --name 药盒 --desc "..."   # 道具图
$AC scene-gen <项目目录>                # 场景板
$AC scene-crop <项目目录>              # 裁板：只留墙面/灯笼，去掉凳子、桌沿、门口街景
$AC frame <项目目录> --dry-run          # 先看提示词
$AC frame <项目目录>                    # 出首帧
$AC chain <项目目录> --apply            # 一键配首尾帧接力（消灭分镜跳跃）
$AC chain <项目目录> --mode prev-ref --apply   # 多图接力：尾帧+角色脸+场景板重新出首帧
$AC retime <项目目录> --apply           # 按台词字数重算每镜时长（治「先静5秒才开口」）
$AC video <项目目录> --wait             # 出视频
$AC video <项目目录> --only S07 --wait  # 单镜重跑
$AC voice <项目目录>                    # 配音（豆包 TTS，默认按镜头时长自动适配）
$AC voice <项目目录> --no-fit          # 关掉时长适配
$AC music <项目目录>                    # 配乐（走配置里的通道）
$AC music <项目目录> --provider volc --duration 104   # 临时改走火山引擎
$AC music-ui --dir <项目目录>            # 配乐台
$AC assemble <项目目录> --subs --voice  # 合成
$AC assemble-image <项目目录>           # 静图+推拉+配音字幕（image_text 档，成本几十分之一）
$AC audit <项目目录>                    # 审计报告
$AC status <项目目录>                   # 进度
$AC fetch <项目目录>                    # 续查已提交的视频任务并下载
$AC recall <项目目录>                  # 把别集的片段剪成本集的「回忆」镜头，零额度
$AC cast list|init|push                 # 多集共享角色库
$AC episode-new <新集目录>               # 同系列新一集，角色不换脸
```

---

## 项目目录长什么样

```
projects/我的片子/
├── project.json          项目配置（含 image_channel 出图通道）
├── script/
│   ├── story.md          人读剧本
│   └── shots.json        机器读镜头表（驱动全部后续步骤）
├── assets/
│   ├── characters/<名>/face_ref.jpg   角色正脸（首帧锁脸锚点，必须用它）
│   ├── characters/<名>/char_card.jpg  多格设定稿（大头+三视图+表情+细节，给人看）
│   ├── characters/<名>/views/{front,side,back}.jpg  从设定卡裁的角度图，首帧按机位自动取
│   ├── props/*.jpg                    道具图
│   └── scenes/<场景>__<机位>.jpg      场景板
├── frames/S01.jpg ...    逐镜首帧
├── clips/S01.mp4 ...     逐镜视频
├── audio/                bgm.mp3 + sfx/*.wav
├── out/                  成片 + 字幕
└── AUDIT.md              验收报告
```

---

## 环境要求

- **Python 3.13**（`3.14.3` 那个环境已损坏，务必用 3.13）
- **ffmpeg**（合成、响度归一化、转场都要它）
- **ffprobe**（质检抽帧要它）
- 依赖：`requests`、`Pillow`、`imageio-ffmpeg`、`edge-tts`

装依赖：

```bash
python -m pip install requests Pillow imageio-ffmpeg edge-tts
```

ffmpeg 没装的话，脚本会自动用 `imageio-ffmpeg` 自带的那个；但系统里装了 ffmpeg 更好（能单独做响度处理）。

---

## 常见问题

**Q：配置页面打不开 / 点了没反应**
A：三个原因，按顺序查——
1. 端口被占：换个端口启动 `config-ui --port 8899`
2. 浏览器没自动弹：手动访问命令行里打印的那个地址
3. 页面白屏或按钮点不动：按 F12 看控制台有没有 JS 报错

**Q：出图报 403**
A：如果是第三方中转网关，**本 skill 已经自动带完整浏览器头**，正常不会遇到。真报 403 就检查是不是改过 `scripts/ac.py` 里的 `BROWSER_HEADERS`。
另外 `gpt-image-2` 这个模型在中转上可能没有可用账号（报 503 "No available compatible accounts"），换成 `gpt-image-2.5-flare` 或 `gpt-image-2.5-sunburst`。

**Q：视频任务提交失败 / 一直 pending**
A：Agnes 账号有频率限制（**30 秒一次、最多 3 路并发**）。用 `fetch` 命令续查已提交的任务：
```bash
$AC fetch <项目目录>
```

**Q：合成后没声音 / 片子被截断**
A：转场 xfade 的 `duration` 不能短于一帧。24fps 下 `0.04s` 会让整条音轨静默截断。**硬切统一用 `0.1s`**。

**Q：成片太小声**
A：目标响度是 **−16 ~ −17 LUFS**。检查：
```bash
ffmpeg -i out/final.mp4 -af ebur128=peak=true -f null -
ffmpeg -i audio/bgm.mp3 -af loudnorm=I=-23:TP=-2:LRA=7 fixed.mp3
```

**Q：火山配乐报 `200028`**
A：不是代码问题，是账号侧。两个原因：① 控制台没打开「按时长后付费」；② 调错了入口——本 skill 默认 `GenBGMForTime`（后付费），如果你买的是套餐包要改成 `GenBGM`，两个入口额度不互通。

**Q：火山配乐报 `50000001`**
A：版权/相似度校验没过。把提示词写具体（乐器 + 节奏 + 情绪 + 场景，用中文），或在配置里打开 `rewrite`（`EnableInputRewrite`）。提示词只写"温暖治愈的钢琴"这种通用描述，命中率最高。

**Q：火山配乐超过 60 秒怎么出的**
A：脚本按公式算出段数（102.6 秒 → 2 段 × 52.3 秒），逐段生成后交叉淡化 2 秒拼回一条。**段与段之间会有"换段"感**，这是接口 60 秒上限带来的，不是 bug；能一次出整条就别分段。

**Q：字幕和台词对不上**
A：用 `shot.subs` 逐句写（相对时间 `t`/`d`），比 VAD 自动字幕准得多。合成时加 `--subs`。

**Q：同一系列第 2 集人物换脸了**
A：不要重新 `char-gen`。用共享角色库：
```bash
$AC cast init        # 首次建立共享库
$AC cast push <集目录>   # 把本集角色推进共享库
$AC episode-new <新集目录>  # 新建集，自动复用
```

---

## 目录结构

```
agnes-clip-平哥分享版/
├── SKILL.md                主规则与硬约束（AI 读这个）
├── README.md               本文件，给人看
├── commands/               斜杠快捷指令（8 个）
│   ├── 做一条片子.md  /片子状态.md  /出图通道.md  /配置.md
│   ├── 配乐台.md      /装快捷指令.md /世界观.md
├── references/             22 份手册，按用途分四类
│   │
│   │ ── 主流程 ──
│   ├── full_pipeline.md        15 阶段完整作业手册
│   ├── pipeline.md             管线参数说明
│   ├── shot_schema.md          镜头表字段定义
│   ├── screenplay.md           剧本写法
│   ├── story_design.md         故事结构设计
│   ├── screenwriting_playbook.md 编剧固定流程（六行工单→三张表→逐镜四空→结构自查）
│   │
│   │ ── 短剧工艺 ──
│   ├── short_drama_craft.md    短剧节奏工艺（五节点秒级结构 / 1-3-10-16 / 去 AI 味）
│   ├── ending_modes.md         结尾动作高潮模式库（10 个）
│   ├── conflict_extortion.md   讹人冲突的化解套路（五步化解 + 台词模板）
│   ├── food_show.md            美食号完整套路（22 镜骨架 + 六个招牌动作）
│   ├── heat_ladder.md          温度梯度与火候曲线（防穿帮）
│   │
│   │ ── 画面与人物 ──
│   ├── prompt_template.md      提示词模板（含三大穿帮坑修法）
│   ├── face_lock.md            锁脸机制（禁尾帧接力）
│   ├── micro_expression.md     微表情过程化
│   ├── two_shot_faces.md       双人同框：脸被"平均"、手变成人手
│   ├── group_scene.md          群戏镜（3-6 人同框）
│   ├── human_and_props.md      人类角色混居 + 道具参考图
│   ├── scenic_beauty.md        唯美山水词库（安全词 vs 危险词）
│   │
│   │ ── 质检与排错 ──
│   ├── logic_check.md          剧本逻辑自检 + 出片后复查清单
│   ├── troubleshooting.md      常见故障与解法（人脸/画面/镜头/动作/流程五类）
│   ├── camera_setups.md        三机位法、180° 轴线、越轴症状
│   ├── camera_language.md      镜头语言库（短剧流运镜规则 + 场景板与机位）
│   └── shot_coverage.md        对话覆盖与镜头调度（景别配比、竖屏铁律、体检清单）
├── providers/
│   ├── agnes.md            Agnes 平台说明
│   └── volc_music.md       火山引擎音乐生成（签名 / 接口 / 错误码）
├── scripts/
│   ├── ac.py               主程序（33 个子命令都在这）
│   ├── analysis.py         剧本分析报告（情绪曲线 / logline / 母题回环，给人看）
│   ├── flow.py             流程引擎（创意→成片 9 个显式阶段）
│   ├── studio.py           流程控制台后端（串起引擎 + 图片 + 分析 + 日志）
│   ├── studio.html         流程控制台页面
│   ├── sfx.py              音效合成库（20 种）
│   ├── region_lock.py      地域锁定（防日式町屋默认先验）
│   ├── staging.py          空间锁工具（谁在哪侧 + 桌上摆什么），给项目生成器 import
│   ├── wv_core.py          世界观核心
│   ├── wv_server.py        世界观服务
│   ├── web_guard.py        本地服务的跨站请求防护（CSRF / DNS rebinding）
│   ├── worldview_ui.html   世界观工作台页面
│   └── music_ui.html       配乐台页面
├── tools/                  打包与同步脚本（不参与运行）
│   ├── package_skill.py    一键打包分发 zip
│   ├── publish.py          一键发布到 GitHub
│   ├── git_sync.py         拉取 / 推送 / 查看远端版本
│   ├── version_rule.py     版本号规则唯一真源（三位各 0-9，满 9 自动进位）
│   ├── create_repo.py      建 GitHub 仓库
│   └── sync_commands.py    同步斜杠指令到本机
└── assets/                 skill 头像
```

## 版本记录

### v2.2.2（2026-12-04） · Codex 内置 GPT Image 首帧

- Codex 复用原有的分镜提示词和参考图顺序，通过内置 GPT Image 逐镜生成首帧。
- 新增首帧计划导出和 JPEG 导入，支持单镜重做、覆盖保护和断点续跑。
- 视频可直接使用已准备好的首帧。首帧试跑只读取素材。

### v2.2.1（2026-11-17）—— 长镜头节奏阈值 + 真人剧硬门槛 + 档级配置修复

- **节奏体检加「长镜头模式」**：`check_pacing` 新增 `long_shot=True`，走 `PACING_LONG`
  阈值（全片语速下限 1.6 字/秒、单镜最多 90 字、纯动作镜上限 30 秒、十秒静默改判
  「连续两镜无台词」），解决 Seedance 2.5 一镜 26–30 秒时「密度逼满 vs 空等」的逻辑死结。
  `pacing_mode=long_shot` 由项目配置打开（`do_logic_check` 自动读）。
- **单镜时长按通道自适应**：`_clamp_seconds(v, cap)` 在 Ark 档放 30s、Agnes 档仍 12s；
  `_cfg_is_ark` 按端点/模型名判定，提交日志同步显示「Ark」或「Agnes」。
- **档级配置修复**：`video_tier_list` 之前把档里写的 `ratio/resolution/generate_audio/
  watermark/concurrency/api_version` 全丢了，档级配置形同虚设；现在原样保留。
  Ark 档允许不写 key，回落全局 `video.ark` 块凭据（项目文件不落密钥）。
- **首帧声画契约可关**：`shot.frame_no_voice=true` 时首帧提示词跳过口型句（静态图不需要
  lip-sync，避免模型把「the spoken line」渲染成画面乱码字幕，ep22 S27 实测）。
- **真人手部特写**：`no_faces` 镜头表在 `character_type=human` 项目改走「human hands」版，
  其余项目（含拟人动物老项目）行为不变。
- **429 冷却对齐 5 分钟窗口**：调度器限流冷却 180s → 310s，`wait_cd` 上限同步 310s
  （免费档日额度耗尽是「每 5 分钟 1 次」，等 180s 会反复撞同一堵墙）。
- **字幕烧制失败不再吞报错**：`do_assemble` 的 `SystemExit` 现在打印 ffmpeg 原始错误
  （前 900 字），不再只 warn 一句「可能是字体问题」。
- **真人剧硬门槛文档**（`providers/ark_seedance.md` 第五节 + SKILL.md 同步）：
  Seedance 2.5/2.0 全系列拒收直接上传的真人人脸参考图（`InputImageSensitiveContentDetected.
  PrivacyInformation`）。合规首帧只能来自同账号、近 30 天、未第三方修改的方舟自家产物：
  Seedream 5.0 文生图（出图）+ 平台 `return_last_frame=true` 官方尾帧（接力）；
  本地 ffmpeg 抽帧/PIL 裁切/第三方图床转发都断信任链。另两条路线：预置虚拟人像库
  （`asset://<id>`）与真人认证授权入库。画风不能为绕过审核自行改插画风，改前必须用户拍板。
- **新增 `说明.md`**（给人看的能力清单：15 阶段管线 / 锁脸 / 台词进提示词 / 道具防穿帮 /
  双 provider 通道对照 / 命令清单 / 出片成本口径 / 三条最贵的教训 / 已知限制）。

### v2.2.0（2026-11-13）—— 视频通道接入火山引擎 Ark · Seedance（双 provider 并存）

**背景**：Agnes 免费/付费/订阅档全撞 503 时，没有第二条云端视频通道可降级。
现在把火山方舟 Seedance 2.5/2.0/mini/fast 4 档接进来，档里写 `provider:"ark"`
即自动路由，调度器和 `_pending.json` 复用 Agnes 那套。

#### 改动一览

| 项 | 说明 |
|---|---|
| `video_tier_list` | 档里新增 `provider` / `ak` / `sk` 字段，`_idx` 塞回每个 tier |
| `_tier_is_ark` | 路由判定：`provider` ∈ {ark,volcengine,seedance,ark-seedance} **或** `model` 以 `ep-`/`cgt-` 开头 **或** 端点包含 `ark.cn-beijing.volces.com` / `ark.ap-southeast.bytepluses.com` |
| `_ark_video_payload` | 构造 Ark 请求体：`content[]`（text + image_url + role）+ `duration`/`ratio`/`resolution`/`generate_audio`/`watermark`；🔴 带首帧/尾帧时 `ratio` 强制 `adaptive`；🔴 不收 seed（2.5 明确禁） |
| `_ark_submit` | `POST /contents/generations/tasks`，429/5xx 退避策略与 Agnes 一致；超时/连接中断抛 `SubmitUncertain`（服务端可能已建任务并扣费，**绝不重提**） |
| `ark_video_status` | `GET /contents/generations/tasks/{id}`，归一化成 Agnes 的 `status` / `url` / `error`；`content.video_url` 交给 `download_file` 直接落盘（下载不需要鉴权） |
| `agnes_video_submit` / `agnes_video_status` | 按 tier 路由：Ark 档走 `_ark_submit` / `ark_video_status`，其它照旧 |
| `_submit_one` | Ark 档允许 4–30s（`_clamp_seconds` 压到 30）；日志打 `提交 Ark / 提交 Agnes` |
| 配置界面「生视频」TAB | 通道下拉加 `ark` 预设（自动填端点/模型/并发=1）；分辨率 480p/720p/1080p；附带音频/水印开关 |
| `_ui_test` | 端点是 `ark.cn-beijing.volces.com` 时走 `GET /models` 探活（不烧钱） |
| `DEFAULT_VIDEO_CH` | 新增 `ark` 默认块（endpoint / key / model / ratio / resolution / generate_audio / watermark）；`tier_slots` 文档注明「Ark 档务必写 1」 |
| `providers/ark_seedance.md` | 完整协议文档：端点、请求体、轮询、踩坑清单、实测记录 |

#### 平台差异速查（Agnes vs Ark Seedance 2.5）

| 维度 | Agnes | Ark Seedance 2.5 |
|---|---|---|
| 模型字段 | 模型名（`agnes-video-2.5`） | 推理接入点 id（`ep-...`） |
| 请求体 | `prompt + mode + first_frame` | `content[]`（多模态数组 + role） |
| 时长 | 4–12s（字符串） | 4–30s（整数） |
| 分辨率 | 720P/1080P（大写） | 480p/720p/1080p（小写），1080p 是 10-bit HEVC |
| 首帧 ratio | `aspect_ratio: "9:16"` | 🔴 **必须 `"adaptive"`**（保持图片比例，写死 9:16 会 400） |
| seed | 支持 | 🔴 **2.5 明确禁**，传了直接 400 |
| 音频 | 不带 | `generate_audio: true` 默认开，出片带同步环境音 |
| 并发 | 账号配额 3/10/50 路 | 🔴 **个人账号 1 路**（平台硬约束，`tier_slots` 全部写 1） |
| key 有效期 | 长期 | 🔴 **24h**（过期全档 401，换 key 即可） |
| 结果 URL | 24h | 24h（最多 100 次下载，下载无需鉴权） |

#### 实测记录（2026-11-13 20:30）

- `GET /models` 返回 55 个模型（kimi / deepseek / glm / qwen / seedance / seedream 等）
- 提交 4s 9:16 text-only：0.6s 拿到 `cgt-20261113203046-ej2ie`
- 8 次轮询（每次 8s）后 `status=completed`，`video_url` 返回 TOS 签名（`X-Tos-Expires=86400`）
- 整条链路 1 分钟内出片，验证了 `_ark_submit` / `ark_video_status` 全链路可用



#### 新功能一：多图接力 `link="prev-ref"`

以前的首尾帧接力是**把上一镜视频尾帧直接拷贝**成本镜首帧 —— 一次生图接口都不调。
既然不生成，就没有机会带角色脸和场景板，所以它只能用在无脸特写上，人物镜一接就漂。

`prev-ref` 换了个思路：把上一镜尾帧当成**一张参考图**，和角色脸、道具图、场景板一起
送进出图接口，**重新生成**本镜首帧。尾帧放在参考图列表末尾（身份锚和场景锚在前，
尾帧只负责接续动作、物件位置和光线）。

```bash
ac.py chain <dir> --mode prev-ref                # 预览配对
ac.py chain <dir> --mode prev-ref --apply       # 写回 shots.json
ac.py chain <dir> --mode prev-ref --apply --link-run 2
```

#### 新功能二：微表情终于进了提示词

`micro` / `micro_en` 以前**只写进剧本 md**，从来没进过任何提示词 ——
模型收到的只有动作和台词。这就是「人物没有微表情、一眼 AI」的根因：
首帧的脸永远是标准皱眉或标准微笑，视频只能在这个标准表情上演。

现在首帧和视频提示词都会带上它（首帧写「这一帧脸和身体带着这个微表情」，
视频写成「按这个顺序演」的时间序列，而不是形容词）。

#### 新功能三：纯正向地域锚

SKILL.md 早写了「地域锚不能有负面词」，代码一直没跟上。
`CN_SHOP_ANCHOR`、室内前缀、四个 preset 里所有
`NOT a Japanese izakaya` / `no paper lanterns` 这类否定句**全部改成纯正向** ——
「越禁越来」是实测结论：写 `no wooden machiya townhouses` 出来的**还是町屋**。

`scene.interior` 现在是显式声明，写了 `true` 就直接取纯正向室内锚，不再猜关键词
（旧版把「商超后场退货区」判成室外，把整段街景锚拼在室内前缀后面，模型照街景画）。

#### 新功能四：节奏体检 + 场景裁板 + 机位自检 + 并发出图

- **节奏体检**（`check` 新增）：台词密度、时长与字数的比值、空镜连排、十秒静默、首镜钩子。
  以前 retime 和台词检查只读单个 `line` 字段，而镜头表主流写法是 `lines` 数组 ——
  「一句 12 字给 6.5 秒」这种问题一条都报不出来，成片被说「节奏普遍太慢」。
- **场景裁板**（`ac.py scene-crop`）：场景板是整间店的照片，画面里全是方桌、木凳、面碗、
  敞开的门口街景。裁掉下半幅后，板仍能提供「还是同一家店」的墙、灯、菜单牌，但不再递家具。
- **机位自检**（`check` 新增）：查机位描述整段照抄、死配置、同镜两套空间锁打架。
- **并发出图**：首帧实测 **10 分钟一张**，20 张要三个多小时；场景板 13 张要两个多小时。
  现在首帧和场景板都并发跑，3 路稳定。并发数走 `project.json` 的 `agnes.image_jobs`（默认 3），
  跟视频的 `video.tier_slots`（账号并发）是两回事，别混。

#### 修掉的两个漏洞

| 漏洞 | 后果 | 修法 |
|---|---|---|
| 备份文件 `ac.py.bak_20261112_1637` 用**下划线**命名 | 旧的 `.gitignore` 规则是 `*.bak` / `*.bak.*`，扫描器的规则是 `\.bak(\.\|$)` —— **两道防线同时漏过去**，文件会被 `git add -A` 直接推上公开仓库 | 删掉 4 个备份文件；`.gitignore` 和扫描器都改成「扩展名位置 + 任意分隔符」匹配（`.bak_` `.bak-` `.bak.` `.bak` 全拦） |
| 长台词检查只读单个 `line` 字段 | 真实项目主流是 `lines` 数组（实测 huangjing 25/29 镜、ep13 35/36 镜），于是 **45 字红线一条都报不出来**，VO/旁白豁免也失效 | 新增 `shot_line_items()` 按句取台词和说话人；`LINE_IDEAL` / `LINE_RED` / `LONG_LINE_OK` 提为模块级常量，`check_pacing` 和 `do_logic_check` 共用，两处口径不再打架 |

#### 修掉的三个「只在特定条件下才触发」的崩溃

这三个都是老版本就带着的雷，因为**触发条件很隐蔽**（老项目的镜头表全都写全了相关字段）
所以一直没被发现。这版用 AST 静态扫描把全库的未定义名字一次扫干净。

| 崩溃 | 触发条件 | 修法 |
|---|---|---|
| `NameError: NOODLE_SCENE_SET` | 镜头表里**有一个场景漏写 `scene.set`** → `scene-gen` 和 `story` 直接崩。这两个常量从来只被使用、从未定义 | 补上定义（面馆给面馆清单，其它场景留空）；`normalize_story` 的兜底改走 `scene_set_for()` |
| `NameError: cfg` in `normalize_story` | 云端生成剧本时会崩 —— 函数里要用 `character_type_clause(cfg, paths)`，但 `cfg`/`paths` 沿调用链一路没传下来 | `normalize_story` 和 `generate_story` 补参数，调用链全程透传；`character_type_clause` 加 None 保护 |
| `NameError: queue` in `do_frames` | 首帧出图**一条都出不来** —— 并发改造加了 `queue.append()` 却忘了初始化 | 补 `queue = []` |

#### 其它

- 新增 `scripts/staging.py`：空间锁工具（谁在哪侧 + 桌上摆什么），机位名写两次直接报错。
  附带修了 `verify()` 的一个漏洞：以前只比对「已经写了锁的镜」，某镜压根漏写空间锁也不报。
- `_pending.json` 提交失败时不再丢任务（部分提交成功会先落盘再退出）。
- 外部字幕 `_subs_override.ass` 提到最高优先级，VAD 逐镜只取最长一段会漏句串镜。
- 两个 `scripts/region_lock.py`（agnes-clip 与 ai-video-pipeline）已同步为同一份（md5 一致）。

### v2.0.0（2026-11-01）—— 大版本：镜头语言线 + 安全加固 + 版本号规则改版

**背景**：v1.23.0 之后本机又迭代了 14 个版本（镜头语言线 + 一堆实战修复 + 安全加固），
但一直没同步到 GitHub。这次**一次性发布**，并把版本号规则换掉。

**为什么升到 2.0.0 而不是继续 1.38**：
旧的 `1.23.0 → 1.37.0` 让版本号越滚越长，中间发生了什么只能翻 GitHub 对比。
新规则是**三段各 0-9，满 9 自动进位**：

```
2.0.0 → 2.0.1 → … → 2.0.9 → 2.1.0 → … → 2.9.0 → 3.0.0
```

补丁位满 9 自动进到次版本，次版本满 9 进到主版本。
规则写在 `tools/version_rule.py`（全 skill 唯一真源），发布时自动校验，
写 `2.0.10` 这种会被直接拦下。`--bump` 不带参数就按规则自动进位。

#### 一、镜头语言线补齐

**背景**：镜头这块之前是断的 —— `camera_language.md` / `camera_setups.md` 从 10 月中旬就没动过，
而 ep07～ep13 踩的镜头坑一条都没进去。

| 缺口 | 修法 |
|---|---|
| `camera_language.md` 开篇就教"禁止切镜、一个 10 秒镜头连做 2–3 段运镜" | 拆成两种片型。**短剧流（本 skill 主线）4–6 秒一镜、该切就切、一镜一个运动**；10 秒长镜头那套保留给"一镜到底"专题片 |
| ep07 场景板四条坑（机位清单没定全 / 板内容是另一家店 / `no_plate` 画成日式 / 机位描述写了角色名） | `camera_language.md` 新增第三节「场景板与机位」 |
| ep08 two-shot 只有一个角色时模型自己补陌生人 | `shot_coverage.md` 第四节 + 排错表 B2 |
| ep11 实测体检（31 镜只有 1 种景别、0 特写、30/31 镜没运动、S31 猫哥从右跳到左） | `shot_coverage.md` 开头作为真实案例 |

**`ac.py check` 新增镜头覆盖体检（自动跑）**

| 检查项 | 级别 | 依据 |
|---|---|---|
| 特写（medium close-up / close-up / insert）占比 < 30% | 必须改 | ep11 观众要"用特写展现表情细节" |
| 全片只有一种景别 | 必须改 | 观众说"镜头语言死板" |
| 连续 3 镜同景别**且同机位** | 必须改 | 剪在一起是跳切（机位不同不算） |
| 同一机位下角色左右翻转 | 必须改 | 越轴 |
| 机位没有对应场景板 | 必须改 | 没喂场景参照 = 场景漂到别的店 |
| 一集里 wide < 2 次 | 建议确认 | 开场/结尾没交代空间 |
| 提示词里没有焦段/机位锚点/运动词 | 建议确认 | "角度一会儿又变了一会儿又变了" |

**景别识别口径**：`shot_size` → `camera` → `frame.prompt`+`video_prompt`，
三处都没有才判"没写景别"。
（实测 ep11/ep12/ep13 三集 100 镜，景别全是写在 `frame.prompt` 的 framing 句里的，
结构化字段全空——所以不能只看字段。）

**`shot_coverage.md` 重写成能落地的版本**：原来那份写的是一套代码根本不读的字段
（`setup` / `shotSize` / `lens` / `facing` / `move`），照抄无效。
现在字段全部对齐代码真实存在的 `angle` / `shot_size` / `camera`，并补了写法对照。

#### 二、发布前安全加固

趁着发版做了一次完整的代码审查，查出 **5 个安全漏洞**，其中 3 个属于"发到 GitHub 就会出事"级别。

| 问题 | 后果 | 修法 |
|---|---|---|
| 5 个 `ac.py.bak.*` 备份文件（46060 行旧代码）未被忽略 | `publish.py` 的 `git add -A` 会直接提交推送，**完全绕过安全扫描**（扫描只看固定后缀） | 删文件 + `.gitignore` 加 `*.bak`/`*.old`/`*.tmp` 等规则 |
| `banana` 通道写死了一个第三方网关地址 | 别人装了 skill 会把请求和自己的 key 发到**那台第三方服务器**上 | 端点改为必须显式配置，不给默认值；注释里的域名也一并中性化 |
| README / `commands/配置.md` 拿别人的域名当例子 | 公开仓库暴露第三方私有服务地址 | 改成中性表述 |
| `publish.py` 扫描只看 `.md/.py/.html/.json/.txt/.sh` | 其它后缀的文件**整个跳过**，等于没检查 | 改成按内容全量扫（不看后缀）+ 备份文件专项检测 + 私人端点/内网 IP 检测 |
| 本地 HTTP 服务无 Origin 校验 | 浏览器里任意网页可 POST 到 `127.0.0.1` 改你剧本、改全局凭据、触发付费合成（CSRF） | 新增 `scripts/web_guard.py`，三个服务统一接入 Origin + Host 校验（端到端实测：跨站 403 / 同源 200） |

**另外**：密钥正则扩了 AWS AKIA / Slack token / PEM 私钥；
发布扫描新增「私人中转端点 + 内网 IP（43.138 / 134.175 / 100.79）」检测。

#### 三、全量 bug 排查（4 个功能 bug）

| 问题 | 后果 | 修法 |
|---|---|---|
| Windows cmd.exe 默认 GBK 编不了 `🔴 ✅ ❌ ⚠ ▸` | **print 提示信息时整个脚本崩**（`UnicodeEncodeError`），且崩的地方跟真正的错误毫无关系 | 三个入口脚本加 `_fix_console_encoding()`，统一切 UTF-8 + 降级替换（对照实验已验证） |
| 全部 ffmpeg / edge-tts 调用**没有 timeout** | ffmpeg 卡死（读不到输入、滤镜死循环、磁盘满）= 整个流程永久挂住，用户只能强杀 | `ff_run()` 加默认 1800 秒超时 + 超时给明确诊断；7 处直连调用和 5 处其它子进程一并补上 |
| `save_json()` 直接覆盖写 | 写到一半崩溃留下**半截 JSON** → 凭据文件损坏 = key 全丢，镜头表损坏 = 整集剧本没了 | 改**原子写**（临时文件 + `os.replace`），实测写崩后原文件完好无损 |
| `fetch` 跑完无条件删 `_pending.json` | 有镜头失败时状态被抹掉，用户既不知道哪个镜没成，也没法只补跑那几个 | 只有全部成功才清；失败则保留并打印清单 |

#### 四、实战修复一并补上（ep07～ep13 踩出来的）

| 事故 | 改动 |
|---|---|
| ep06 某些角色台词整集没声 | `voice` 前置校验声线名（edge-tts 写错名字不报错只出静音）。可用中文声线只有 8 个 |
| ep06 天麻被画成玉米棒/土豆 | `shape_lock` 道具形态锁定 |
| ep06 用 TTS 把模型念好的台词压成 10% | 成片默认 `--native-voice` |
| ep07 食物参考图把人物压没 | 拆 `props`（纯食物镜喂图）/ `shape_props`（有人物只喂文字） |
| ep07 `frame.mode="gen"` 把人整段抹掉 | `mode` 空镜专用，有 cast 一律走 swap |
| ep07 每镜前静 4–6 秒才开口 | `retime` 按字数重算 + 声画契约（visual/dialogue/vo）+ `assemble-image` 双档 |
| ep08 two-shot 只写一个角色、模型补陌生人 | 占比两头都要防 |
| ep09 出图模型换了整集掉档 | gpt-image 第一顺位；回退打 `[FALLBACK]` + 落 `qa/channel_fallback.json` |
| ep09 整片音量忽大忽小 | `build_level_chain` 逐镜拉齐（原跨度 36 dB → 10 dB） |
| ep10 剧本没过确认就出图 | stage 0 剧本 gate |
| ep10/ep11 剧情不成立、画面死板 | 三条铁律 + `shot_coverage.md` |

**另外修好的暗坑**：视频档位降级 5 分钟后回第 1 档重试（原来永久降级）；
槽位满了不降级只等重试；轮询加 30 秒 socket 超时（原来能挂死 30 分钟）；
Agnes 报错原文完整落 `~/.workbuddy/agnes-clip-errors.log`（用户要拿去联系客服）。

### v1.23.0（2026-10-25）—— v1.9～v1.22 一次性发布 + 文档大整理

之前 v1.9.0～v1.22.0 的改动只在本机，没同步到 GitHub。这次一并发布，
并把 README 里散落的内容重新归位（原来 v1.13.0 被插到了 v1.22.0 前面，顺序是乱的）。

**这批新增的能力**

| 类别 | 内容 |
|---|---|
| **世界观工作台** | `ac.py worldview` + `scripts/wv_core.py` / `wv_server.py` / `worldview_ui.html`：定人设与场景基调，新项目开工前先把世界观定下来 |
| **流程引擎** | `ac.py flow`（`scripts/flow.py`）：把「一句话创意 → 成片」拆成 9 个显式阶段，需求可随时更新 |
| **流程控制台** | `ac.py studio`（`scripts/studio.py` / `studio.html`）：本地网页版，把流程引擎 + 真实图片 + 剧本分析 + 执行日志串在一起看 |
| **剧本分析报告** | `ac.py analyze`（`scripts/analysis.py`）：情绪曲线、logline 四要素、母题回环、因果链——从散在 shots.json 里的字段变成一份给人看的报告 |
| **剧本自检** | `ac.py check`：逻辑硬伤、问答闭环、结尾高潮、炒菜温度梯度、美食号专项 |
| **短剧工艺手册** | `short_drama_craft.md`（节奏五节点 / 1-3-10-16 / 去 AI 味）、`screenwriting_playbook.md`（编剧固定流程）、`conflict_extortion.md`（讹人冲突化解）、`food_show.md`（美食号套路）、`heat_ladder.md`（火候曲线） |
| **画面与人物** | `two_shot_faces.md`（双人同框脸被平均）、`group_scene.md`（群戏镜）、`human_and_props.md`（人类混居 + 道具参考图）、`scenic_beauty.md`（唯美山水词库） |
| **音效** | `sfx.py` 从 13 种扩到 **20 种**，新增 7 个厨房音效（剁/敲/油爆/颠勺/灶火/瓷盘/撕纸） |
| **地域锁定** | `region_lock.py` 强化：防止扩散模型默认输出日式町屋 |

**文档整理**
- 目录结构段重写：22 份参考手册按「主流程 / 短剧工艺 / 画面与人物 / 质检排错」四类分组，
  12 个脚本逐个说明用途（原来只列了 4 个）。
- 命令速查表补入 `worldview` / `flow` / `studio` / `analyze` / `check` 五个新命令。
- 版本记录按版本号降序重排（v1.13.0 原先被插到了 v1.22.0 前面）。

### v1.23.0（2026-10-25）—— 首尾帧接力：一键消灭分镜跳跃

**用户反馈「分镜之间跳、做菜部分不够连贯」**——根因是各镜首帧独立生成，
构图/色调/机位不保证连续；而 skill 里已有的接力能力（`link` / `tail_frame`）
既没文档也没自动配对，等于不存在。

新增 `ac.py chain <dir>` 命令，一键自动配对两种接力模式：

| 模式 | 字段 | 用在哪种镜 | 效果 |
|---|---|---|---|
| ① 尾帧截图接力 | `link: "prev"` | 无脸特写连续镜组（做菜六连） | 上一镜视频尾帧当本镜首帧，动作真接续 |
| ② 尾帧桥接 | `tail_frame: "next"` | 同场景相邻的人物镜 | 下一镜首帧钉成本镜尾帧，剪辑点零跳变 |

- 规矩按「有没有脸」分流：有人物的镜 `link` 连传 ≤2 段（ep04 脸漂移事故）；
  无脸特写连传不限——这正是它最大的用途（旧文档「不许连传三段」一刀切，已废）
- `tail_frame` 同场景连挂上限 `--tail-run`（默认 3），防「人物没演完就往下一镜漂」
- 接力帧改落 `frames/_chain/<sid>_in.jpg`，**不再覆盖原首帧**（旧 bug：audit 对不上）
- `check` 新增尾帧结构校验：第一镜接尾帧 / 接回忆镜 / 人物镜连传超限 / 末镜桥接，全部拦截
- 验收：`ac.py chain` 预览 → `--apply` → 出视频 → `ac.py seam` 量接缝差值（<35 顺，≥60 硬跳）
- 文档：`shot_schema.md` 补 `tail_frame` 字段与分流规矩；`full_pipeline.md` 接力节重写；
  `troubleshooting.md` 补 3 坑；`SKILL.md` 新增接力专节

### v1.22.0（2026-10-25）—— 提示词三大穿帮坑（比喻/食材形态/火灶结构/行进方向）

**用户逐帧挑出 5 处穿帮**：

> 「第一个分镜里面，车子与猫哥的方向相反，显然错了。」
> 「第三个分镜，它们掀开紫色的草，怎么有一堆绿芽？」
> 「猫哥说给我做盘好吃的之后，地上竟然冒烟了」
> 「拔鱼腥草的时候，根是不是，这像人参了，要参考鱼腥草的图片来生成啊。」
> 「搭建完灶之后竟然在锅中间烧火了」

**四个根因，全部写进 `references/prompt_template.md`（六点五~六点八）**：

| 坑 | 模型为什么会这样 | 修法 |
|---|---|---|
| **比喻被照字面执行** | 写「a puff of steam rising from the earth as if a plan has been made」→ 地面冒白烟 | 情绪用微表情/动作承载，**不用自然现象暗示**；要"没有"必须显式写 `NO smoke, NO steam` |
| **食材形态被默认成人参** | 白色根茎 → 默认粗长直的人参/胡萝卜形 | 尺寸+粗细+形状+表面特征写死，并明确 `NOT carrot-shaped, NOT ginseng-shaped`；必须喂真实参考图 |
| **火从锅正中心窜出** | `over a roaring fire` → 模型自己发挥成火在锅中间 | 写清**灶/锅/火三者空间关系**：石头圈留缝、锅架高、火在圈下和石缝里 |
| **行进方向与人物朝向矛盾** | 写了 `face each other, eyes meet`（对话镜专用）→ 逼人转头，与车头方向相反 | **载具/行进镜绝不用 `face each other`**，改成 `face FORWARD in the same direction the vehicle is travelling` + 明确 `does NOT look at the passenger, does NOT look at the camera` |

**ep05 同时瘦身**：删 S01/S02（纯出发铺垫、违反「首钩」铁律）、删 S20（用户「最后大家就不用逃跑了」），
**22 镜 181 秒 → 19 镜 157 秒**。羊大爷因此没了戏份，补进 S11「众人吃」和 S18「野炊宴」群戏。

### v1.21.0（2026-10-25）—— 流程化 + 短剧节奏工艺

**用户诉求**：
> 「一定要流程化，从最开始分析需求，确认方案，然后编剧，拆分镜，
> 这些都要一步步的显示出来给用户看到，而且用户随时可以更新需求的。
> 然后再生成角色，都要显示出来给用户看到真实的图片及进度，
> 然后还要把首帧图也显示出来，
> 之前的情绪分析这些咋没有了呢，怎么就弄丢了呢？逻辑也乱了。」

**新增：流程引擎（10 个显式阶段）**

`ac.py flow <项目>` 把整条链路拆成可单独执行、可单独重跑的阶段：

```
① 建项目 → ② 需求分析 → ③ 编剧 → ④ 拆分镜 → ⑤ 逻辑自检
→ ⑥ 角色定妆 → ⑦ 道具与场景 → ⑧ 首帧 → ⑨ 视频 → ⑩ 合成成片
```

- **需求随时能改**：改 `script/brief.md`（六行工单 + logline四要素 + 情绪曲线表 +
  母题 + 出场表），然后 `--from story` 从那一阶段接着跑
- 阶段状态记在 `script/_flow.json`，进度一目了然
- 每阶段落盘产物：`report/analysis.md`（剧本分析）、`report/check.md`（自检报告）

**新增：流程控制台（本地网页）**

`ac.py studio "<系列目录>"` —— 一个页面看全：

| 标签页 | 内容 |
|---|---|
| 总览 | 阶段进度条 + 情绪曲线图 + 一键跑 |
| **需求分析** | 工单可**直接编辑保存**，保存后后续阶段自动作废 |
| **情绪/逻辑分析** | logline四要素 / 情绪曲线 / 母题 / 因果链 / 问答闭环 / 短剧节奏指标 |
| 分镜表 | 每镜动作、台词、强度、「因为…所以…」 |
| **角色图 / 道具场景 / 首帧图** | **真实图片**，直接看 |
| 视频片段 | 可直接播放 |
| 执行日志 | 每步在干什么、跑了多久 |

**新增：剧本分析报告（`ac.py analyze <项目>`）**

把散在 `shots.json` 字段里的分析结果变成**给人看的一份报告**：
logline 四要素 / 情绪曲线（带波形图）/ 母题 / 因果链表 / 问答闭环 / 结尾高潮 /
角色表 / 台词一览 / **短剧节奏指标**。

**吸收 short-drama-writer 的短剧节奏工艺**

新增 `references/short_drama_craft.md`，并把可机器化的四条做进 `ac.py check`：

| 检查 | 说明 |
|---|---|
| **首钩** | 第一镜必须有冲突/悬念/反差，不许平开 |
| **爆点数 ≥3** | 一集至少 3 个刺激点，不然后半段全是流水账 |
| **尾钩** | 最后一镜必须留钩子，不能自然收尾 |
| **角色出场闭环** | 写了不演的角色是浪费，要清掉 |

台词长度从「≤18 字一道门槛」改成 **三级**：≤10 字理想 / >14 字必改 / 超长占比报警。
情绪曲线加了**平直段检测**（连续三镜同值）。

### v1.20.0（2026-10-24）—— 编剧流程固定化 + 结构级硬伤检查

**用户反馈**：「情节不顺畅，编剧还是有问题」「为什么每次都不一样呢？
这次运行时根本就没把剧本显示出来啊」

**根因三层**（越往里越致命）

1. **交付的剧本是旧版** —— shots.json 改了（21:29）但剧本还是 20:55 的，
   用户看到的剧本跟片子对不上
2. **生成剧本的脚本是一次性手写产物** —— 硬编码了集号、镜号、角色，换集就全错
3. **最致命：编剧环节被绕过去了** —— 每集镜头表都是在会话里现写 Python 脚本生成的，
   skill 里那套「先立骨架再写分镜」的规则**从来没生效过**，
   于是**每集编剧水平全看当场发挥 → 每次都不一样**

**新能力**

- 新增 `references/screenwriting_playbook.md` —— 把「靠发挥」变成「有固定流程」：
  六行工单 → 三张表（情绪曲线 / 母题 / 出场表）→ 逐镜填四空 →
  结构硬伤自查 → `check` 过了才准跑视频
- `STORY_SYSTEM` 补 4 条新规则（0.85–0.88）：
  **问答同题** / **冲突方不天降** / **跑了要交代折返** / **每镜删掉测试**
- `do_story()` 现在落盘的是**完整编剧作业单**，不是一段提示词

**新增结构级检查器** `_check_structural_holes()`

抓三类「逐镜看都通、连起来看莫名其妙」的伤（原来只查字段完整性，查不出）：

| 硬伤 | 症状 |
|---|---|
| **反派天降** | 冲突方毫无预兆出现，观众问「他刚才在哪」 |
| **问答不同题** | 问价格答好不好吃，被问的人全程没答 |
| **跑了又回来** | 离场后两镜内没交代折返，观众懵 |

> 写这个检查器时自己踩了 5 个坑（漏读 `frame.prompt`、
> 词表里写了「的地」导致判定永远为真、循环缩进弄丢……），
> 最后靠**反例测试**（把正确版本改坏，看检查器报不报）才确认它真的有效。

**其他修复**

- `_is_animal_character()` 补 40+ 犬种/物种词 —— 原来「an elderly female poodle dog」
  被判成人类，广场舞阿姨会被画成人脸
- `_is_human_character()` 加「强人类标记优先」+「动物体征防误判」
  （`no fur` 这种否定用法不能算动物特征）

### v1.19.0（2026-10-24）—— 真人邻居不被兽化 + 极近景不露脸

**修了两类真实事故**

① **真人被画成兽脸**（ep05 S18：老乡夫妇长出狐狸脸/狗脸）

三处代码级自相矛盾，单修一处不够：
- 无条件追加的「Every character's hands are furry animal paws」和真人声明
  「human hands with human fingers」正面打架 → 改成**按角色分别声明**
  （动物说爪子，真人说人手，全是动物才用原句）
- 世界观锚里的通用动物描述被套到真人身上 → 新增 `_human_cast_clause()`，
  真人角色**逐个点名定性**（人脸/无毛/无吻部/无胡须/无动物耳/无尾/人手）
- `project.json` 漏写 `character_type` → 混入 EAST_ASIAN 句把猫拉回人样。
  **拟人动物项目必须写 `"character_type": "anthropomorphic_animal"`**

另外：**视频阶段是另一条独立生成链**，首帧画对了视频里也可能被兽化，
所以真人定性句会**在视频提示词里再声明一次**。

② **极近景被顶成站立人物镜**（ep05 S06：挖折耳根特写变成两人站着对话）

提示词写了「Tight close-up…only his forearms and paws visible」，
但 skill 自动追加的「Headcount exactly 2」+「两人相对而立、视线交汇」跟它打架，
模型照着**后写的那句**画，特写彻底没了。

**新增 `shot.no_faces = true`**（极近景不露脸）：
- 不喂人脸参考图（没有脸要锁）
- 不追加人数白名单和两人站位句
- 换成极近景白名单：「画面里只有爪子、前臂、食材、泥土和草」
- 道具参考图编号自动从 1 开始

> `no_faces` 管人物参考，`no_plate` 管背景参考，极近景通常两个都开。

### v1.18.0（2026-10-24）—— 讹人冲突的化解套路

**新能力**
- 新增 `references/conflict_extortion.md`：
  - **标准五步化解**（冲突爆发 → 问塌前提 → 用菜说话 → 内部人拆台 → 自己打自己脸）
  - 关键原则：**化解靠「东西」不靠「话」** —— 别的行业吵不出结果，一盘菜能
  - 找茬的人怎么写（不能是纯恶人，普通人被说服才好看）
  - 台词模板（爆发要短、被征服要软，反差就是笑点）
  - 镜头安排（🔴 **反派别跟主角同框**，用反应镜剪）

### v1.17.0（2026-10-24）—— 唯美山水词库

**新能力**
- 新增 `references/scenic_beauty.md`：
  - **安全词 vs 危险词对照表**（`薄雾青山`/`桃花瓣`/`白梅花树` 安全；
    `樱花隧道`/`鸟居`/`町屋`/`枯山水` 危险）
  - 三个野外场景的**锚点模板**（乡间小路 / 山坡草地 / 河滩）
  - 光线词表（晨光/逆光/斑驳/黄昏）
  - **三层纵深**公式（前景虚化 + 中景主体 + 远景山雾）
  - 「抽象 vs 具体」对照——唯美要落在看得见的东西上

### v1.16.0（2026-10-24）—— 群戏镜（多角色同框）

**新能力**
- `shot.group_scene=True` + `shot.group_note="写清每个人站哪"` →
  `ac.py check` 放宽同框人数到 6 人（原默认 2 人）。
- **强制写站位说明**：声明了 `group_scene` 却没写 `group_note` → 直接报错。
  群戏镜不写站位，模型会自己乱排位置。
- 新增 `references/group_scene.md`（声明方式 / 站位顺序 / headcount 手写 /
  5 个实战要点 / 验收清单）。

**为什么改**
「同框超过 2 人」原本是**模型技术限制**（多人会串脸），不是创作约束。
ep05《清炒折耳根》用户明确要求「野炊来的动物要多一点儿」，
9 镜都是 3-5 人同框，被 check 全部报错。

> 群戏镜仍有硬上限 **6 人**——超过必串，要更多人请分镜。

### v1.15.0（2026-10-23）—— 人类角色混居 + 道具参考图

**新能力**
- **人类角色判定**（`_is_human_character`）：描述里有 `a real human / human being /
  human skin / woman / man / grandmother...` 且不含动物词 → 判为人类。
  `_species_clause()` 增加人类分支，返回
  `a real human being — a human person with a human face, human skin with no fur...`
- **世界观锚修正**：`ANTHROPOMORPHIC` 从「**所有**角色都是动物」改成
  「**大多数**角色是动物，明确写了人类的角色保持人类」——
  原来那句会把 `an elderly Tujia woman` 也画成兽脸（ep04 卖菜阿姨真实事故）。
- **道具参考图接入首帧**（`shot.props`）：`ac.py prop-gen` 生成的
  `assets/props/<name>.jpg` 可按镜挂载，自动喂给模型 +
  自动加绑定声明（`Reference photo N is a close-up of X itself`）。
- 新增 `references/human_and_props.md`。

**实测事故（ep04）**
- 卖菜阿姨被画成羊脸：世界观锚 `every inhabitant is an anthropomorphic animal`
  与角色描述 `an elderly Tujia woman` 打架，模型选了世界观锚。
  修法：角色描述显式声明「是人」，**镜头里的世界观句也要点名把她排除掉**。
- 鲊广椒被画成一坨深红褐糊状物：真品是**金黄小颗粒 + 深红辣椒碎泡在红油里**。
  修法：生成两张真实参考图（原料 + 成品）挂到 9 个炒菜镜上，
  并**回头把提示词里的颜色描述改成跟参考图一致**。

> 教训：地方菜/特色食材，**参考图是唯一事实来源**，
> 提示词写「deep red-brown」而参考图明明是金黄颗粒 —— 以图为准。

### v1.14.0（2026-10-23）—— 双人同框：脸被"平均"、手变成人手

**新能力**
- **参考图绑定声明**（双人镜自动生效）：
  `Reference photo 1 is the face of X; reference photo 2 is the face of Y. Do not blend the two faces together`
  并把每个角色的 `desc_en` **再念一遍**（单靠参考图模型会忽略文字）。
- **爪子强化**（双人镜自动生效）：
  `Every character's visible hands are furry animal paws..., never human fingers or human skin.`
- `ac.py check` 新增第 0 项：**shots.json 顶层缺 `characters` 字段 → 报警**；
  角色没档案 → 列出名字。
- 新增 `references/two_shot_faces.md`（症状表 / 三层修法 / 姿态保脸写法 /
  手部动作替换表 / 验收清单）。

**实测事故（ep04 S05/S06/S23）**
- 单人镜脸**完全正确**，双人同框就崩成"白底带褐斑"——模型把两张脸融合了。
- 决定性证据：ep03 的 shots.json **有** `characters` → 双人镜脸全对；
  ep04 **缺** → 双人镜脸崩。
- S23 猫嫂的手画成了**人类的手**：中文动作写了「捧脸」，
  但英文提示词里手是空白，模型自己填了人手。**动作 ≠ 提示词。**

**修的顺序 bug**
`ref_bind` 原先在 3309 行被引用、3348 行才赋值 → 绑定声明第一次**根本没进提示词**，
靠 `--dry-run | grep` 才看出来。**引用前必须确认赋值已完成。**

### v1.13.1（2026-10-23）—— 炒菜温度梯度检查

**新能力**
- `references/heat_ladder.md`：炒菜温度梯度完整手册。7 阶段火候表（空锅/五成油温/小火焙/
  大火逼油/大火断生/最小火焖/开盖）、5 条硬规矩、
  提示词对照表（❌穿帮 vs ✅正确 7 组）、音效音量对照。
- `ac.py check` 新增**温度梯度检查**：① 同镜既「冒烟」又「炸开」② 同镜既「冒烟」又「五成热」
  ③ 「最小火」+「蒸汽爆发」④ 盖盖镜必须交代调小火。
- 编剧提示词新增：炒菜段必须写明每一步的火候变化。

**修的隐蔽 bug（重要）**
```python
txt = " ".join((s.get("action") or "") + " " + (s.get("video_prompt") or ""))
```
`" ".join()` 传字符串进去 = **遍历字符**，拼接完全没生效，
导致所有基于 txt 的关键词检查**永远绿灯**。
正确：`txt = (a or "") + " " + (b or "")`。共 2 处。

> 教训：改完 check 的判定逻辑，**必须造已知有病的用例反向验证**，
> 否则很容易写出「永远通过」的检查而自己不知道。

### v1.13.0（2026-10-23）—— 美食号套路 + 7 个厨房音效

**新能力**
- `references/food_show.md`：美食号完整套路。22 镜骨架 + 情绪曲线、炒菜段六个招牌动作
  （备菜/切菜/扔刀/热锅下料/大颠勺/收汁装盘）、每样的提示词写法与机位建议、两种结尾收法。
- `ac.py check` 新增**美食号专项检查**：炒菜段是否够 30 秒纯做菜画面、
  招牌动作是否齐三种（切菜/颠勺/装盘）。触发条件严格 —— 自家灶间做菜不算美食号，
  不会误判温情剧。
- 编剧提示词新增规则 0.9「美食号专用规则」：3 秒钩子 / 炒菜段零台词 / 手活拆镜 /
  不许吵架（被一盘菜打服）/ 结尾只有「征服顾客」或「被老婆夸」两种。

**新增 7 个厨房音效**（`scripts/sfx.py`，现共 20 种）
- `chop` 刀剁案板 · `clang` 厚背刀敲板清声 · `sizzle` 油爆「滋啦」 ·
  `woktoss` 颠勺（气流+金属回响）· `flame` 灶火 · `plate` 瓷盘上桌 · `paper` 撕纸

**实测来源**：ep04《后厨风云》—— 用户要求「改成美食号套路、加 30 秒炒菜镜头、
给猫哥设计切菜/扔刀/颠勺/妥菜动作、结尾征服顾客或被老婆夸」。该集22 镜、计划 130 秒
（成片约 115 秒），炒菜段 S06-S11 共 41 秒零台词。

### v1.12.0（2026-10-23）—— 问答闭环检查（对话问了必须有人答）

**新能力**
- `ac.py check` 新增**问答闭环检查**：某镜台词是问句（以「？/?」结尾、句尾带「吗/呢」、
  或结尾三字内有「谁/哪儿/哪里/为何/多少」），但
  ① 提问者不在下一镜的同框名单里，且下一镜说话人不是电视主播/画外音/电话那头
     → 报「问句悬空没人接」
  ② 提问者在下一镜画面里，但那镜的台词不是应答 → 报「问句被晾在一边」
- 编剧提示词新增规则 0.8「问答必须闭环」，要求回答句尽量顺带埋伏笔。
- `references/logic_check.md` 新增 §1.4 问答闭环（含判定规则与正反例）；
  出片后复查清单新增「上一句有人问、下一句有没有人答」。
- `SKILL.md` 新增「问答必须闭环」小节。

**实测事故（本条规则的来源）**
- ep03 S04 羊大爷问「小伙子，你跟谁住一块啊？」，猫哥一句没答就切到下一镜（下一镜是灶间，
  只有猫哥一人），对话悬空。补了一镜猫哥回头作答「就我一个，媳妇儿在家守店呢。」，
  这句同时解释了后面猫嫂为什么守着空锅发火。

### v1.11.0（2026-10-23）—— 逻辑自检 + 结尾高潮 + 三处渲染修复

**新能力**
- `ac.py check <dir>`：剧本逻辑自检。因果链字段、情绪曲线、转折铺垫、结尾高潮、台词长度、同框人数，有问题退出码非 0。
- `references/ending_modes.md`：结尾动作高潮模式库 10 个（拥抱/挨打/揪耳朵/扛木头/扫地/泼水/挥手回头/点灯/鞠躬/接电话）。
- `references/logic_check.md`：剧本阶段自检清单 + 出片后复查清单。

**修的三个渲染问题**
- 动物角色被画成人脸：角色卡/三视图/定妆图提示词硬写 `East Asian Chinese person`。
  新增 `_is_animal_character()`，动物角色自动换成动物专属措辞（羊大爷的角色卡原来 9 格里 4 格是人脸）。
- 对话镜人物全朝镜头：口型指令改按同框人数分支（≥2 人朝对话对象，独角戏朝镜头/画外）；
  首帧追加「相对而立 + 视线交汇 + 不看镜头」约束。
- 场景锚污染：项目级 `scene_anchor` 对全片生效，老大爷灶间也冒出面馆菜单条。
  现在场景可自带 `scene.anchor` 优先；内景前缀改为通用中国内景。

### v1.10.0（2026-10-22）—— 全流程真跑后修的

**新能力：地域锁定（防日式）**
- 新增 `scripts/region_lock.py`：按场景关键词自动判断室内/室外，在首帧提示词**最前面**插地域锚。
- 室外锚全正向描述，室内锚含日式排除项。可用锚：`cn_street` / `cn_old_street` / `cn_city_night` /
  `cn_noodle_shop` / `cn_apartment` / `cn_cafe`（在 `project.json` 写 `"scene_anchor"` 指定）。
- **实测三次才修对**：负面约束无效（写 `no machiya townhouses` 反而出町屋）→ 改纯正向；
  锚放结尾压不住 → 改放最前面。

**修的 bug**
- `char-add` 复制到同一目录时 Windows 报文件占用 → 跳过同路径复制。
- 出图通道没配 endpoint 时静默卡死 → 明确报错 + 加等待提示。
- 加通道健康度：连续失败的通道自动跳过 15 分钟改用别的。
- `fetch` 无在途任务时不再报 ERROR。
- audit 把无台词镜头的环境音误判成台词 → 只在有台词时才做该检查。

### v1.9.0（2026-10-22）—— 世界观工作台

- 新增 `/世界观` 快捷指令与 `ac.py worldview <项目>` 命令：浏览器里看/改剧本、分镜、角色、道具、场景、世界观。
- 多集分集展示：以项目父目录为系列根，左栏列出所有集，点一下就切。
- 世界观与剧本可直接编辑保存；角色描述/音色/服装锁定、道具描述也能改。
- 三层数据保护：角色/道具按名字合并（漏掉不删）、shots.json 坏了拒绝写入、文件被别人改过拒绝写入。

### v1.8.1（2026-10-22）

- **分发包现在带 `tools/` 了**：装完的人可以跑 `python tools/git_sync.py link` 一条命令接入自动更新通道。
### v1.7.0 ~ v1.8.2（2026-10-21 ~ 10-22）—— 同步机制与质量修复

- 新增 GitHub 一键同步（`tools/git_sync.py` push/pull/check/status）：push 前自动扫密钥、本机路径、缓存，有问题直接中止不推。
- 分发包现在带 `tools/`，装完的人跑一条 `link` 命令就能接入自动更新通道。
- 修 ComfyUI Basic Auth 不生效（配了认证一定 401）、角色/道具生成加幂等守卫（不再重复烧额度）、
  `frame_upload` 的命令注入风险、配乐支持带唱词。
- 补齐 4 篇方法论文档（运镜库、微表情库、锁脸、崩坏排查表）。

### v1.6.1（2026-10-21）

- **GitHub 一键同步**：`tools/git_sync.py` 四个子命令 ——
  `push`（安全体检 → 打包 → 提交 → 打 tag → 推）、`pull`（拉远端最新）、
  `check`（只看有没有新版本）、`status`（本地/远端对照）。
  `push` 前自动全库扫密钥、本机路径、缓存文件，**有问题直接中止不推**。
- **新增 `tools/create_repo.py`**：给新 skill 一键建 GitHub 仓库（只需一个带 repo 权限的 token）。

### v1.6.0（2026-10-21）

- **修 ComfyUI Basic Auth 不生效**：配了 `music.auth` 但提交 `/prompt` 时没带头，配了认证的 ComfyUI 一定 401。现在提交、轮询、下载三处都带。
- **角色与道具生成加幂等守卫**：`char-gen` / `prop-gen` 之前每次跑都重新出图（**重复烧额度**）。
  现在资产已存在且描述/服装/通道没变就跳过，要重做加 `--force`。
- **配乐支持带唱词**：`music --lyrics "..."` 可以生成有唱词的歌；不传就是纯器乐。
  同 seed 同长度的配乐已存在就跳过（不再重复生成）。
- **修 `frame_upload` 的命令注入风险**：改成 `shlex.split` + `shell=False` 执行，不再走 shell。
- **补齐配置分区**：`image` / `banana` / `voices.doubao` / `video.tiers` 等原先只能手写 JSON，现在进 `DEFAULT_CFG`。
- **补四篇方法论文档**：`camera_language`（12 运镜 + 6 组合公式）、`micro_expression`（微表情库）、
  `face_lock`（锁脸与尾帧桥接）、`troubleshooting`（崩坏排查表）。
- **接缝报告补「最跳 6 处」摘要**（原来是空循环）。

### v1.5.0（2026-10-21）

- **视频提交支持分档降级**：按 `video.tiers` 的优先级依次尝试（订阅额度 → 免费额度 → 付费），
  某一档排上了就记住它，后续镜头优先走这一档，不重复撞墙。
- **付费档默认需要人工确认**：免费通道都排不上时，不会偷偷降级去烧钱，而是停下来提示。
  要放行就在本次命令加 `--allow-paid`，或把 `video.paid_requires_confirm` 设为 false。
- **区分 429 与 503**：429（速率限制）退避重试，503（队列满）在免费档上直接换下一档——
  队列满时死磕没有意义，只会白等。
- 配套开关：`video.free_tier_max_attempts`（免费档单次最多试几轮，默认 1）、
  `video.paid_requires_confirm`（付费档是否需确认，默认确认）。

### v1.2.0（2026-10-20）

- **配音换成豆包 TTS**：`voice` 走火山引擎语音合成，中文音色更自然；按角色自动分配音色，支持语速与音调微调。
- **配音按镜头时长自动适配**：`voice` 默认开启「超镜长自动提语速」——台词念完镜头还没结束就自动提速；提速后仍超长才裁掉句首句尾多余的停顿。台词不会被下个镜头切断，加 `--no-fit` 可关掉。
- **新增 `recall` 命令**：把别集（通常是第 1 集）的片段剪成本集的「回忆」镜头——支持指定入点与时长、变速、调色（暖/冷）、自动去原声。**不调 Agnes、不花额度**，系列剧做闪回最省的一招。镜头表里写 `"reuse": {"from": "../clips/S01.mp4", "in": 0.0, "dur": 5.0, "speed": 0.85, "grade": "warm"}` 即可。
- **合成阶段自动做响度归一**：`assemble` 结束会跑一次 loudnorm（目标 −16 LUFS、峰值 −1.5 dBTP）并打印实测值，取代以前要手工跑 ffmpeg 检查的做法。
- **叠化转场自动统一画面尺寸**：同一片里混了 flash（704×1280）和付费版（720×1280）时，转场前按出现最多的尺寸统一缩放裁切，不再报 `size does not match`。
- 文档补充两条排查项：叠化尺寸不一致、flash 额度耗尽导致持续 429/503。

### v1.1.0（2026-10-20）

- **配乐新增火山引擎通道**：`music --provider volc`，无显卡也能出配乐（0.002 元/秒）。含 V4 签名实现、提交/轮询、JSON 转 WAV、超 60 秒自动切段 + `acrossfade` 拼接 + 统一 loudnorm。
- 配置界面「配乐」TAB 拆成「通道 / ComfyUI 参数 / 火山参数 / 通用」四块，切换通道自动收起无关项；「测试连接」按通道分流（火山用 `QuerySong` 空任务验签名）。
- `setup` 支持 `--music-provider` / `--volc-ak` / `--volc-sk`，交互式向导也会问。
- 新增 `providers/volc_music.md`：接口字段、签名推导（中间密钥二进制）、错误码对照、分段策略。

### v1.0.0（2026-10-20 之前）

- 首个可分发版本：15 阶段全流程、共享角色库、配乐台、音效合成、转场、逐句字幕。

---

## 许可与免责

- Agnes 平台的调用需要你自己的 API Key，费用走你自己的账号。
- 生成的图片/视频版权归属请遵循所用平台的条款。
- 本 skill 是工具封装，成片质量取决于你给的创意和验收是否认真。

---

## 关于我们

**广州爱莱客智能科技有限公司**

| | |
|---|---|
| 联系人 | 平哥 |
| 邮箱 | 4530375@qq.com |
| 产品线 | AI 视频生成、达人建联、数字员工盒子（ilikeai.cc / aibox.ilikeai.cc） |

业务合作、技术咨询、定制开发欢迎来信。


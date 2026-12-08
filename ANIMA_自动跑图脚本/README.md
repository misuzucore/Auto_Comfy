# ANIMA 增强版 · TAG 字典批量跑图（GUI）

给 **`ANIMA_增强_模块独立开关_C.json`** 这套工作流专用的跑图脚本：从 `dictionary.html` 里随机抽 tag，
逐组填进六段提示词，按组数批量提交给 ComfyUI，并把「高清修复 / 面部细化 / 眼睛增强 / 手部修复 / 最终放大」
五个增强模块做成界面上的开关。

和之前的 SDXL 版（`..\自动跑图脚本\`）是两个独立程序，各用各的 `config.json`，互不影响。

---

## 一、快速开始

双击 **`run_gui.bat`**（需要装过带 tkinter 的 Python，脚本会自己找）。

命令行也可以：

```
python tag_batch.py 20 --yes                       # 20 组，按 config.json 里的设置
python tag_batch.py 20 --yes --no-modules          # 只跑基础生成，跳过全部增强
python tag_batch.py 20 --yes --modules hires,face,hands
python tag_batch.py 20 --yes --landscape           # 横图 1536×1024
```

---

## 二、界面

### 字典版本（ANIMA v3 / v2 / v1 / 标准 TAG）

| 版本 | 文件 | 说明 |
|---|---|---|
| **ANIMA v3（JSON·自然语言）** | dictionary_anima_v3.json | 你自己导出的 JSON 版：2522 组，每组 prompt = tag 串 + 句号后的自然语言描述，服装只留状态 |
| ANIMA v2（原始NSFW+自然语言） | dictionary_anima_v2.html | 从原始 docx 重建，HTML 版 |
| ANIMA v1（精简版+自然语言） | dictionary_anima.html | 基于精简版字典 |
| 标准 TAG 字典（精简版） | dictionary.html | 纯 tag 串 |

v3 是 **JSON 格式**（{meta, sections, groups[]}），脚本直接读 groups[].prompt 当抽到的 tag 串：
组名、分区路径、R18G 判定都沿用原字段，不需要再转 HTML。

`
dictionary_anima_v3.json  →  groups[].prompt   喂给工作流的 ④ 动作/姿势
`

**原说明**

界面最上面一行「字典版本」三选一：

| 版本 | 文件 | 特点 |
|---|---|---|
| **ANIMA v2（原始NSFW+自然语言）** | `dictionary_anima_v2.html` | **从原始 docx 重建**：NSFW 全保留，去掉身材与具体服装，衣服状态保留，每组再补 5~6 条自然语言描述 |
| ANIMA v1（精简版+自然语言） | `dictionary_anima.html` | 基于精简版字典，只做了自然语言补充 |
| 标准 TAG 字典（精简版） | `dictionary.html` | 原来的纯 tag 串版本 |

v2 的处理规则（对应 `make_anima_dict_v2.py`）：

- **保留**：性行为 / 体位 / 拘束 / 表情 / 场景 / 人数 / 视角构图 / 体液 / 身体部位等一切 NSFW tag；
- **删掉**：具体服装（款式、材质、图案、配饰、颜色+衣物）、人物外观（发型发色、瞳色、肤色、兽耳尾巴、
  纹身疤痕、年龄体型）、以及画师 / 画质 / 水印 / 风格 / 打光滤镜类元信息；
- **保留衣物状态**：shirt lift、skirt lift、panties aside、no bra、see-through、undressed、
  torn clothes、wet clothes、strap slip、cameltoe 这类「衣服现在什么状态」的 tag 不删；
- **删掉身材 / 身体特征的尺寸形状**：large breasts、thick thighs、wide hips、curvy、petite、muscular、height difference、loli/shota，
  以及 huge nipples / long nipples / large areolae / puffy nipples / inverted nipples、skinny / slim / thin 这类「尺寸形容词 + 身体部位」的组合；
  身体部位本身（nipples、areola、pussy、breasts）照旧保留；
- 每组末尾追加自然语言：光影 / 镜头构图 / 画面质感 / 氛围 / 衣物状态（裸体系列自动跳过布料描述）。

重新生成：

    python make_anima_dict_v2.py "E:\大肥鱼的闲聊\_tag整理_中间文件\structure2.json" dictionary_anima_v2.html

### 字典版本（标准 TAG / ANIMA 专用）

界面最上面一行「字典版本」可以切换两套字典：

| 版本 | 文件 | 特点 |
|---|---|---|
| 标准 TAG 字典 | dictionary.html | 原始精简版，纯 tag 串，2568 组 |
| **ANIMA 专用字典** | dictionary_anima.html | 同样的 2568 组 / 组名 / 分区，每组在原 tag 后面**补 4~6 条自然语言描述** |

ANIMA 用的是 Qwen3 文本编码器，长句理解比纯 tag 好，所以专用字典在原来 tag 的基础上补充了五类描述：

- **光影**：soft window light coming from the left、warm late-afternoon sunlight、
eon glow spilling in from outside…
- **镜头构图**：low-angle shot looking up at the subject、slight telephoto compression, background gently out of focus…
- **画面质感**：crisp lineart with gentle gradient shading、clean anime cel shading、 touch of film grain…
- **氛围**：quiet, intimate atmosphere、dreamy, hazy atmosphere…
- **衣物状态**：	he collar sits loose、one strap has slipped off the shoulder、	he hem is slightly lifted、
  	he fabric is damp and clings to the skin、	he zipper is half open…

**刻意不碰的东西**：身材（胸/腰/腿/身高/胖瘦）和服装种类（裙/衬衫/内衣/袜/鞋…）一个词都不加，
所以换字典只改变「画面感」，不改变角色长什么样、穿什么。裸体系列还会自动跳过布料类描述。

每条描述按「分区+组名」哈希固定挑选，同一组每次抽到的补充完全一样（可复现）；
和原 tag 重复的（比如原本已有 depth of field）会自动换一条。

想重新生成（比如改了片段库）：

`
python make_anima_dictionary.py dictionary.html dictionary_anima.html
`

### 工作流版本（标准 ANIMA / Turbo）

界面最上面一行「工作流版本」可以直接切换两套工作流：

| 版本 | 模型 | 步数 / CFG | 文件 |
|---|---|---|---|
| 标准 ANIMA | anima-base-v1.0.safetensors | 41 步 / CFG 5 | workflow_api.json |
| Turbo | anima-turbo-v1.1.safetensors | 12 步 / CFG 1（高清 8 步、细化 8 步） | workflow_turbo_api.json |

切换后：API 工作流路径、提示词默认值、LoRA 列表、模块开关状态都跟着换，
右边会显示当前模板的模型名和「步数 / CFG」。跑图中途这个下拉是锁住的（换模板要重开一批）。

命令行：python tag_batch.py 20 --yes --turbo，或 --variant turbo。

> 两套工作流的节点编号完全一样，所以 	ag_workflow.py 不需要改；区别只在模型 / 步数 / CFG / denoise。

### 抽样设置

| 项 | 说明 |
|---|---|
| ComfyUI 地址 | 默认 `http://127.0.0.1:10721` |
| API 工作流 | 默认本目录的 `workflow_api.json`（由 `ui_to_api.py` 从界面工作流转出来） |
| TAG 字典 | 默认本目录 `dictionary.html`（2568 组） |
| 跑多少组 / 每组几张 | 每组随机 1~2 张 |
| 抽样来源 | 动作场景 / 服装主题 / 混合 |
| R18G | 同时抽取重口、异种等分区 |
| 服装任务时清空③服饰 | 抽到「服装主题」组时，把工作流里的**服装段**清空并关掉它的开关，避免两套衣服打架 |
| 文件名前缀 | 默认 `auto`，成图 `auto_<批次>_<序号>_<组名>_00001_.png` |
| 追加 | 跑图途中随时加组；改完提示词/LoRA/模块再点追加，从下一组生效 |

### 跑图途中的设置（重要）

**一批图跑起来以后，整批都用「点开始跑图那一刻」的设置**，中途改提示词 / LoRA / 模块 / 画幅都不会影响这一批，
下一批才用新设置。日志里会提示一次：

    提示：本批已经带着开跑时的设置，改动不会中途生效；下一批（或勾选「用最新设置」后追加）才用新设置。

「追加」默认也**沿用本批设置**；如果这次追加想用刚改好的参数，勾上追加旁的 **用最新设置** 再点「追加」。

### 进度条里的「跳过」是什么意思

某个模块的节点跑起来了、但检测器在**这张图里没找到目标**（比如手在画面外、脸太小/眼睛太小），
Impact 的 FaceDetailer 就不会做重绘，进度条会显示：

    眼睛增强      ················ 跳过（未检测到目标）

这**不是开关没生效**，而是这一张确实没有可修的目标；节点照样提交、照样执行，只是没有采样步数。
想让它更容易命中：把工作流里对应检测器的 box_threshold 调低（面部 0.45→0.35、手部 0.35→0.25、
眼睛 0.30→0.20），或把 max_size / guide_size 调大。

### 增强模块（本工作流特有）

| 界面 | 工作流节点 | 说明 |
|---|---|---|
| 高清修复 | 74 | 1.25× 预放大 + 第二次采样（重绘 0.22） |
| 面部细化 | 75 | FaceDetailer，face_yolov9c |
| 眼睛增强 | 78 | 眼睛检测器，默认关 |
| 手部修复 | 81 | hand_yolov8s |
| 最终放大 | 82 | RealESRGAN 4× 再缩 0.5×（净 2×） |
| 画幅 | 46 | 竖图 1024×1536 / 横图 1536×1024 |

这三个按钮：**全部关闭**（=只跑基础生成，最快）、**推荐**（高清+面部+手部+放大）、**全部开启**。

打开界面时会**读取工作流里当前的开关状态**作为初始值；你改了以后，写回的是 GUI 的配置，
只有在真正提交时才会去改工作流 —— 原 json 文件不会被改动。

### 提示词 ①-⑥

| 段 | 节点 | 段开关 |
|---|---|---|
| ① 质量词 | 100 | 101 |
| ② 人物特征 | 102 | 103 |
| ③ 服装 | 104 | 105 |
| ④ 动作/姿势 | 106 | 107 |
| ⑤ 场景/光照 | 108 | 109 |
| ⑥ 补充/画风 | 110 | 111 |

段开关**自动维护**：某一段有字就把它的 boolean 置 true，清空就置 false。
所以留空的段不会白白占用提示词长度。

抽到的 tag 串写进 **④ 动作/姿势（106）**；抽到「服装主题」组时按勾选情况清空 ③。

### 角色 LoRA

读的是工作流里的 `Power Lora Loader (rgthree)`（节点 47，共 17 个槽位）。
下拉框默认显示**工作流当前启用的那个**；只有你换了 LoRA 或改了强度，提交时才会覆盖。

### 种子

工作流用 `Seed (rgthree)`（节点 43，默认 -1 = 随机）广播给五个采样节点。
本脚本每张图 **生成一个具体 seed**，直接把所有接在 43 上的种子替换掉并把 43 从提交里删掉 ——
这样每张的 seed 都记录在日志里，可以复现。

---

## 三、跑图时看到的

```
开始：10 组 · 来源 action · 不含 R18G · 每组 1~2 张 · 竖图 · 模块 高清修复、面部细化、手部修复
[3/10] 基础涩涩 > 过激性爱 › 抱起双脚离地（2 张）  belly grab, 1boy, nude, ...
   基础采样        ████████████████ 41/41
   高清二次采样    ████████░░░░░░░░ 8/20
   面部细化        ██████░░░░░░░░░░ 6/16
```

- 进度条是 ComfyUI 的 WebSocket 实时推的，不是估算；
- 关掉的模块不会有进度条（因为根本没执行）。

---

## 四、文件

| 文件 | 作用 |
|---|---|
| `tag_gui.py` | 图形界面 |
| `tag_batch.py` | 命令行版 |
| `tag_engine.py` | 提交、排队、等结果、进度事件 |
| `tag_workflow.py` | 把 tag / 开关 / 种子写进 API 工作流 |
| `tag_catalog.py` | 解析 `dictionary.html` |
| `tag_ws.py` | 极简 WebSocket 客户端（读进度） |
| `tag_config.py` | `config.json` 读写 |
| `workflow_api.json` | **API 格式**的工作流（由界面工作流转出） |
| `ui_to_api.py` | 界面工作流 → API 工作流的转换脚本 |
| `make_mascot.py` | 进度条旁边小肥鱼的帧生成 |

### 工作流换了怎么办

在 ComfyUI 里存好界面工作流后：

```
python ui_to_api.py "新的界面工作流.json" workflow_api.json
```

然后打开 GUI 点「检查」，确认节点都对得上（节点号变了就在 `tag_workflow.py` 顶部的 `DEFAULT_NODES` 里改）。

---

## 五、常见问题

- **点了开始没反应**：先点「检测」看 ComfyUI 通不通；再点「检查」看模板节点有没有缺。
- **提示「模板里找不到 XX 开关」**：说明 API 工作流不是这套「模块独立开关」的版本，重新导出/转换。
- **成图特别小**：所有模块都关着就是 1024×1536 的基础图，这是正常的。
- **模型/LoRA 路径报错**：`workflow_api.json` 里写的是 `anima-base-v1.0.safetensors` 等，跟你 ComfyUI 里实际的文件夹结构对齐才行。
- **模块开关改了但没效果**：确认点的是界面上的复选框（不是 ComfyUI 里的蓝色开关），并且这一批是在改完之后才抽的组。

<div align="center">

<img src="docs/images/logo.png" width="128" height="128" alt="Auto Comfy Logo" />

# Auto Comfy

**简体中文** | [English](README_EN.md)

**面向本地 ComfyUI 的零依赖桌面端批量自动跑图工具（ANIMA + SDXL 双引擎 · 中英双语）**

*Win11 硬件磨砂亚克力质感 · 120Hz iOS 弹簧动效 · 中英界面一键实时切换 · 滚轮缩放预览 · 独立零闪烁画廊 · 首启环境体检向导*

![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-0078D4?style=flat-square&logo=windows)
![Python](https://img.shields.io/badge/Python-3.10%2B%20Stdlib%20Only-3776AB?style=flat-square&logo=python)
![Dependencies](https://img.shields.io/badge/pip%20install-Zero%20Dependencies-2EA043?style=flat-square)
![Workflows](https://img.shields.io/badge/Workflows-ANIMA%20%2B%20SDXL-8957E5?style=flat-square)
![Language](https://img.shields.io/badge/UI%20Language-%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87%20%7C%20English-E34F26?style=flat-square)

</div>

---

## ✨ 界面预览

> 所有界面展示图均使用本工具通过本地 ComfyUI + 角色 LoRA（`nanakuni_kotone.safetensors`）实拍生成的 **100% 全年龄（SFW）演示样图** 录制，实际支持任意本地 ComfyUI 模型、LoRA 与自定义词典。

### 🌌 ANIMA 模式 · 深色 Win11 硬件磨砂亚克力（简体中文）
左控制栏一屏完整呈现，中栏支持悬浮高清大图与实时日志，右侧为独立通高零闪烁画廊：
<p align="center">
  <img src="docs/images/gui_anima_dark.png" alt="Auto Comfy ANIMA 深色磨砂亚克力界面（简体中文）" width="96%" />
</p>

### 🔍 SDXL 模式 · 预览图滚轮缩放（100% ~ 800%）& 字典快切
鼠标悬停在「最新出图」上直接滚动滚轮，即可以指针为锚点丝滑缩放（实测 106 FPS），左键拖拽平移并带 iOS 橡皮筋边缘回弹，标题栏实时显示缩放比例（如 `165% ↺`）并支持一键复位：
<p align="center">
  <img src="docs/images/gui_sdxl_dark.png" alt="Auto Comfy SDXL 界面与 165% 滚轮缩放预览" width="96%" />
</p>

### 🌐 实时双语切换 · English UI Mode（`EN ↔ 中文`）
点击顶栏右上角 **`EN` / `中文`** 按钮即可零重启实时切换简体中文与英文界面，涵盖主控台、提示词栏、画廊与环境体检向导，并自动在 ANIMA 与 SDXL 两套版本间同步保存语言偏好：
<p align="center">
  <img src="docs/images/gui_en_dark.png" alt="Auto Comfy English Dark Mode UI" width="96%" />
</p>

### ☀️ 亮色模式 · Apple 珠光磨砂主题
顶栏一键在「深色磨砂亚克力」与「亮色珠光」间切换，并可随时关闭/开启磨砂质感与小肥鱼动画：
<p align="center">
  <img src="docs/images/gui_light_mode.png" alt="Auto Comfy 亮色珠光主题" width="96%" />
</p>

### 🧩 工作流与模型中心 · ComfyUI 可视化编辑 & 双向同步
解决「节点检测通过、但本地底模/超分文件名与模板不一致导致跑图报错」的痛点：顶栏一键打开 **「工作流/模型」** 即可实时读取本机 ComfyUI 的全部底模（SDXL Checkpoint / ANIMA UNET）、CLIP、VAE、超分、检测器与采样参数，支持 **一键自动智能匹配**；也可点击 **「↗ 在 ComfyUI 界面打开编辑」** 直接推送工作流到 ComfyUI 网页端可视化修改并 `Ctrl+S` 保存，回到 GUI 点击 **「↻ 从 ComfyUI 同步」** 即可自动同步所有底模与节点参数：
<p align="center">
  <img src="docs/images/gui_workflow_studio.png" alt="工作流与模型中心与 ComfyUI 双向同步" width="84%" />
</p>

### 🩺 首次启动向导 · ComfyUI 节点与模型依赖自动体检
首次启动自动引导填写本机 ComfyUI 地址，扫描内置工作流所需全部自定义节点、模型与 LoRA；若检测到缺失插件包，直接给出对应插件名与 GitHub 地址，支持一键打开 ComfyUI 网页端通过 Manager 安装：
<p align="center">
  <img src="docs/images/gui_setup_wizard.png" alt="首次配置向导与节点模型体检报告" width="70%" />
</p>

---

## 🚀 核心特性

| 模块 | 亮点说明 |
|---|---|
| **零第三方依赖 · 无黑框启动** | 100% 纯 Python 标准库（`tkinter` / `ttk` / `ctypes`），**无需 `pip install`**；双击 `启动_Auto_Comfy.bat` 或 `Auto_Comfy.pyw` 直接弹出界面，不附带黑色命令行窗口。 |
| **工作流与模型中心 · ComfyUI 双向同步** | 顶栏一键检查全部模型（底模 / UNET / CLIP / VAE / V3 COMBO 超分 / 检测器）与节点详细参数，支持**严格精确校验 + 一键智能匹配相近模型名**；更可一键推送当前工作流到 ComfyUI 网页端可视化修改，`Ctrl+S` 保存后一键同步回 GUI，免手动导出 API JSON。 |
| **中英双语一键热切换** | 顶栏内置 **`EN / 中文`** 切换按钮，无需重启即可实时切换完整简体中文与英文 GUI（含画廊与首次体检向导），配置自动同步至 ANIMA 与 SDXL 两套脚本。 |
| **ANIMA + SDXL 双引擎集成** | 顶栏左上角 `[ ANIMA \| SDXL ]` 一键无缝切换两套工作流，各自独立保存参数与词典，互不干扰。 |
| **Win11 真·磨砂亚克力 + 120Hz 动效** | 调用 Windows 11 原生 DWM 硬件磨砂合成，自适应 1080p / 2K / 4K 与 100%~200% DPI 缩放并默认居中；引入 1ms 高精度时钟与解析解 iOS 弹簧引擎，照片切换、滚轮缩放、滑块、开关、画廊滚动均达 80~120 FPS 丝滑体验。 |
| **高清缩放视口 & 零闪烁独立画廊** | 原生 Win32 GDI+ 高质量双三次重采样预览，支持 **100%~800% 滚轮锚点缩放 + 拖拽平移**；右侧画廊采用增量句柄复用（新图入库 0 闪烁），默认上限 50 张（可自定义 5~500 张）。 |
| **顺序产图 & 一键跑满全池** | 支持 **`随机` / `顺序`** 两种抽样方式：顺序模式可自由指定起止区间（如第 `1 ~ 50` 组，实时预览首尾 TAG 组名），并提供 **`跑满动作`**、**`跑满服饰`**、**`跑满全部`** 一键设满全池。 |
| **角色预设联动 LoRA** | 保存预设时同时记录 ①②③⑤⑥ 提示词与当前**角色 LoRA、强度及独占开关**，在主界面「角色 LoRA」卡片与「提示词」页均可一键切换整套角色配置（向下兼容旧版纯提示词预设）。 |
| **`_Share_` 副本格式自定义（PNG/JPG/WebP）** | 左侧运行偏好可直接将 `_Share_` 无工作流分享副本切换为 **`PNG` / `JPG` / `WebP`** 并调节压缩画质（50%~100%），大幅节约硬盘空间，同时 `output` 带词主图始终保留无损 PNG。 |
| **一键「删龟图」保护原图** | 遇到画崩废图可一键移入 Windows 回收站；**默认仅删 `_Share_` 无提示词共享图，自动保留 `output` 带词原图**（可在左侧偏好中自由调整是否同时删除原图）。 |
| **跑图途中热切字典 & 追加任务** | 支持在跑图过程中直接下拉切换词典（HTML / JSON 均兼容）并点击 **`+ 追加`**，自动热切换抽样池从下一组无缝生效；也可不勾选「用最新设置」继续沿用开跑快照。 |
| **实时硬件遥测监控** | 顶栏实时显示 **内存 RAM**、**显卡占用率 GPU%**、**显存 VRAM**、**显卡功耗 W / TDP** 与 **核心温度 °C**，支持一键 `清理显存`（调用 ComfyUI `/free` 卸载缓存模型）。 |
| **JS 安全 15 位随机 Seed** | 随机种子严格限定在 `1 ~ 1125899906842624`（`2^50`）JS 安全整数范围，与 ComfyUI 前端完全一致，杜绝大整数被截断成 `...000` 的问题。 |

---

## 📦 部署与安装说明

### 1. 运行环境要求

- **操作系统**：Windows 10 / Windows 11（Win11 22H2+ 可享硬件磨砂亚克力效果，Win10 自动降级为纯色暗/亮主题）
- **Python**：Python **3.10 及以上**（官方安装包默认自带 `tkinter`，**无需额外执行 `pip install`**）
- **ComfyUI**：本地已部署并可正常启动的 ComfyUI（推荐已安装 [ComfyUI-Manager](https://github.com/ltdrdata/ComfyUI-Manager) 以便一键补齐缺失节点）

### 2. 获取项目

```bash
git clone https://github.com/misuzucore/Auto_Comfy.git
cd Auto_Comfy
```

或者直接点击 GitHub 页面的 **Code → Download ZIP** 解压到任意目录。

### 3. 启动方式（推荐无控制台黑框）

1. **统一入口（推荐）**：双击根目录 **`启动_Auto_Comfy.bat`** 或直接双击 **`Auto_Comfy.pyw`**。
2. **单独启动某一套**：也可分别双击 `ANIMA_自动跑图脚本\run_gui.bat` 或 `SDXL_自动跑图脚本\run_gui.bat`。
3. **可选：打包为独立 `.exe`**（无需配置 Python 启动方式）：
   ```bat
   pip install pyinstaller
   build_exe.bat
   ```
   运行后会在根目录生成带自定义图标且无黑框的 `Auto_Comfy.exe`（需与 `ANIMA_自动跑图脚本`、`SDXL_自动跑图脚本`、`assets` 保持同级目录）。

### 4. 首次运行与环境体检（重要）

1. 先启动你的本地 **ComfyUI**，确认浏览器可访问的地址（常见为 `http://127.0.0.1:8188`，秋叶整合包等可能为 `http://127.0.0.1:10721` 等自定义端口）。
2. 双击 **`启动_Auto_Comfy.bat`**，首次运行会自动弹出 **「首次配置向导 · ComfyUI 环境与节点体检」**（后续随时可点击顶栏右上角 **`环境体检`** 重新打开）。
3. 输入你的 ComfyUI 接口地址并点击 **`连接并体检`**：
   - 程序会自动扫描当前内置工作流所需的**自定义节点**（如 `rgthree-comfy`、`ComfyUI-Impact-Pack`、`ComfyUI-Crystools`、`was-node-suite-comfyui` 等）与**模型文件**（UNET / Checkpoint / CLIP / VAE / 超分 / 检测器 / LoRA）。
   - 若提示缺失依赖：点击左下角 **`打开 ComfyUI 网页端`** → 在 ComfyUI 顶栏打开 **Manager** 搜索安装体检报告列出的插件包，或将对应模型放入 ComfyUI 的 `models/` 目录，然后点 **`重新检测`**。
   - 若已全部就绪：在第 ③ 步下拉框选择你的角色 LoRA（也可留空沿用模板默认），点击 **`保存并进入主界面`** 即可开跑！

---

## 📖 使用说明

### 日常批量跑图流程

1. **选择模式与语言**：在窗口左上角点击 **`ANIMA`** 或 **`SDXL`** 切换引擎；右上角点 **`EN` / `中文`** 随时切换界面语言。
2. **设置基础参数**（「本批跑图」卡片）：
   - **工作流 / 出图模式**：ANIMA 支持 `Turbo`（12 步快出）与 `标准 ANIMA` 切换及 5 个增强模块独立开关；SDXL 支持 `标准（完整 4K）`、`快速（跳过超分）`、`超级快速（仅基础）` 三档速度。
   - **字典切换**：ANIMA 内置 `v3 (JSON·自然语言)` / `v2` / `v1` / `标准 TAG` 四套词典；SDXL 支持顶部直接切换或点击 `切换…` 载入任意自定义 `.html` / `.json` 词典。
   - **抽样数量、顺序与跑满**：设置「跑多少组」、每组随机张数、抽样来源（动作 / 服装 / 混合）、画幅方向（竖图 / 横图 / 随机）及是否包含 R18G 分组；可切换 **`顺序`** 指定 `第 N ~ M 组` 依次出图，或直接点击 **`跑满动作` / `跑满服饰` / `跑满全部`** 一键排满。
3. **选择角色 LoRA & 预设一键切换**：
   - 在「角色 LoRA」卡片点 `刷新` 读取本地全部 LoRA，设置强度并可勾选「只启用这一个」；顶部 **`角色预设`** 栏可直接一键载入或保存整套 **提示词 + LoRA** 配置。
   - 切换到 **`✎ 提示词 ①-⑥`** 标签页可精细编辑质量、人物、服饰、场景、补充提示词，并与「角色 LoRA」卡片共享同一套预设列表。
   - 在「界面与运行偏好」底部可按需将 `_Share_` 无工作流分享副本设为 **`JPG`** 或 **`WebP`** 并设置画质以节省磁盘空间。
4. **开始跑图 & 途中控制**：
   - 点击底部 **`▶ 开始跑图`**（开跑前会自动做连通性、模型、显存预检）。
   - 跑图途中支持 **`暂停`**、**`跳过本组`**、**`停止`**，也可以修改数量后点 **`+ 追加`**。
   - **途中热切换字典**：跑图进行中可直接切换字典下拉框（会自动勾选「用最新设置」），随后点 **`+ 追加`** 即可从下一组立即切换为新字典继续跑！

### 「最新出图」与右侧「画廊」交互技巧

| 操作 | 效果 |
|---|---|
| 鼠标移至「最新出图」滚动滚轮 | 以鼠标指针为中心平滑缩放（`100% ~ 800%`） |
| 放大后在「最新出图」左键拖拽 | 平滑平移查看细节（超出边缘带橡皮筋回弹） |
| 双击「最新出图」 | 放大状态下**丝滑复位 100%**；100% 状态下调用系统看图器打开原图 |
| 点击预览栏 `100%` / `xxx% ↺` | 快速在 200% 放大与 100% 适应间切换 |
| 单击 / 双击 / 右键 预览图或画廊卡片 | 单击切换大图预览（带弹簧过渡）· 双击开原图 · **右键弹出菜单**（打开原图 / 打开文件所在位置 / 复制文件可直接粘贴到微信、QQ、文件夹 / 复制路径 / 复制 Seed / 删龟图） |
| 点击 `删龟图` 或卡片右下角 `删` | 移入回收站；默认仅删 `_Share_` 无词图、保留 `output` 原图（左侧可自定义） |
| 顶栏 `收起画廊 / 展开画廊` | 按需折叠或展开右侧独立画廊栏 |

### 常用快捷键

- `Ctrl + Enter`：开始跑图
- `Ctrl + P`：暂停 / 继续
- `Ctrl + .`：立即停止并清空队列
- `Ctrl + S`：原子保存当前设置到 `config.json`

### 命令行模式（CLI）

适合无界面批处理或定时任务调用：

```bat
:: ANIMA 命令行跑 20 组（Turbo + 高清修复/面部/手部细化）
cd ANIMA_自动跑图脚本
python tag_batch.py 20 --yes --turbo --modules hires,face,hands

:: SDXL 命令行跑 10 组（超级快速模式）
cd SDXL_自动跑图脚本
python tag_batch.py 10 --yes --super-fast
```

---

## 📁 目录结构

```text
Auto_Comfy/
├── README.md                    # 简体中文说明文档
├── README_EN.md                 # English Documentation
├── 启动_Auto_Comfy.bat          # 统一无黑框一键启动脚本（推荐）
├── Auto_Comfy.pyw               # 统一无控制台 Python 启动器
├── build_exe.bat                # 可选 PyInstaller 打包独立 EXE 脚本
├── .gitignore                   # 自动忽略个人 config.json / 运行日志 / 临时预览图
├── assets/                      # 应用图标与顶栏 Logo（.ico / .png）
├── docs/images/                 # 双语 README 展示图与高清 Logo（100% SFW）
├── ANIMA_自动跑图脚本/           # ANIMA 版主程序、双工作流模板、4 套词典与小肥鱼帧资源
│   ├── tag_gui.py / tag_batch.py / i18n.py
│   ├── tag_engine.py / tag_workflow.py / tag_catalog.py / tag_ws.py / tag_config.py
│   ├── ios_anim.py / ui_theme.py / ui_widgets.py / gallery_panel.py
│   ├── setup_wizard.py / workflow_doctor.py / workflow_sync.py / workflow_studio.py / gpu_monitor.py
│   ├── workflow_api.json / workflow_turbo_api.json
│   └── dictionary_anima_v3.json / dictionary_anima_v2.html / dictionary_anima.html / dictionary.html
└── SDXL_自动跑图脚本/            # SDXL 版主程序、工作流模板、标准词典与小肥鱼帧资源
    ├── tag_gui.py / tag_batch.py / i18n.py
    ├── tag_engine.py / tag_workflow.py / tag_catalog.py / tag_ws.py / tag_config.py
    ├── ios_anim.py / ui_theme.py / ui_widgets.py / gallery_panel.py
    ├── setup_wizard.py / workflow_doctor.py / workflow_sync.py / workflow_studio.py / gpu_monitor.py
    ├── workflow_api.json
    └── dictionary.html
```

---

## ❓ 常见问题（FAQ）

1. **双击 `启动_Auto_Comfy.bat` 提示找不到 `pythonw.exe`？**
   - 请安装官方 Python 3.10+（安装向导中勾选 `tcl/tk and IDLE` 与 `Add Python to PATH`），或设置环境变量 `COMFY_PYTHONW` 指向 ComfyUI 内置 Python 目录下的 `pythonw.exe`。
2. **检测节点通过但一跑图就报错 / 如何替换底模（SDXL Checkpoint / ANIMA UNET）和采样参数？**
   - 常见原因是本机已下载底模/超分模型，但文件名或子目录路径与默认模板不完全一致。
   - **最快方式**：点击顶栏 **`工作流/模型`**（或卡片里的 **`改底模/节点`**），直接点 **`✦ 自动智能匹配模型`** 或下拉改选你本机的模型，点 **`✓ 保存并同步到 GUI`** 立即生效（不破坏原模板文件）。
   - **可视化在 ComfyUI 修改**：在「工作流与模型中心」点击 **`↗ 在 ComfyUI 界面打开编辑`** → 在 ComfyUI 网页端左侧 `Workflows` 打开刚推送的工作流 → 修改底模/节点参数并按 `Ctrl+S` 保存 → 回到 GUI 点 **`↻ 从 ComfyUI 同步`** 即可同步所有修改！
3. **「删龟图」提示找不到本地文件怎么办？**
   - 默认会自动通过 ComfyUI 接口侦测 `output` 目录；如果你的 ComfyUI 启动方式较为特殊，只需展开左侧「高级 · 路径与服务地址」，在 **`output 目录`** 手动选一次 ComfyUI 的输出目录即可永久生效。
4. **如何调整默认画廊数量以节省内存？**
   - 在左侧「界面与运行偏好」将 **`画廊上限`** 调小（如 `20` 或 `30` 张），或直接点击顶栏 `收起画廊` 仅保留中栏高清预览。

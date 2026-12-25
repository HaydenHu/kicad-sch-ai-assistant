# Sch AI Pin Assistant

KiCad 10+ 插件：AI 驱动的符号引脚助手，从芯片数据手册引脚图自动生成 KiCad 原理图符号。

<img width="1651" height="796" alt="image" src="https://github.com/user-attachments/assets/7e5c52a6-093f-4604-aa3f-c2a33043051b" />


## 功能

- 📷 粘贴或拖入芯片引脚图，AI 自动识别引脚信息
- 💬 对话式交互，可随时询问 AI 修改或补充引脚
- 📋 一键复制到符号编辑器，或保存为 `.kicad_sym` 文件
- 🚀 **KiCad 11**：点击「放置到原理图」像立创搜索插件一样，先生成到 `AI_KICAD` 符号库再从库放置，并吸附到鼠标指针（移动并单击落位，R 旋转、Esc 取消；自动分配参考号）
- 📐 粘贴尺寸图点击「识别封装」，AI 提取本体尺寸与焊盘坐标
- 📋 一键复制到封装编辑器（KiCad 10 剪贴板格式），或保存为 `.kicad_mod` 文件
- 🚀 **KiCad 11**：点击「放置到 PCB」同样生成到 `AI_KICAD.pretty` 封装库再从库放置，并吸附到鼠标指针点击落位
- 🌐 支持多模型：agnes、minimax、glm、kimi 等，支持自定义端点
- 🌍 中英文自动切换
- 📊 导出引脚数据为 JSON
- 🤖 内置 MCP 服务：一键启动，让 WorkBuddy / DSh / Claude Desktop 通过官方 IPC API 绘制原理图和 PCB（详见 `kicad_mcp/README.md`）

## 安装

### KiCad 扩展内容管理器（推荐）

1. 从 [Releases](https://github.com/HaydenHu/kicad-sch-ai-assistant/releases) 下载最新版本的 `sch-ai-assistant-<版本>-pcm.zip`
2. **偏好设置 → 插件** → 勾选 **启用 KiCad API**
3. **扩展内容管理器 → 从文件安装** → 选择下载的 zip 文件
4. 重启 KiCad；若提示缺少 `wxPython`，按 [依赖说明](#依赖) 在 KiCad 基础 Python 中安装一次
5. 在原理图编辑器或符号编辑器中，点击菜单 **文件 → 插件 → AI Pin Assistant**

## 使用步骤

1. 打开 KiCad 原理图编辑器
2. 点击 **AI Pin Assistant** 图标打开插件窗口
3. 在 **设置** 中配置 API Key（免费获取：<https://platform.agnes-ai.com/settings/apiKeys>）
4. 选择模型和接入点（也可手动输入自定义模型名和端点）
5. 复制芯片数据手册的引脚图，在插件窗口按 **Ctrl+V** 粘贴，或点击 **文件** 按钮拖入
6. 点击 **识别符号** 开始分析
7. 在右侧表格中查看并编辑引脚信息
8. 点击 **复制到符号编辑器** 或 **保存 .kicad_sym** 导出符号；KiCad 11 下也可直接点 **放置到原理图**：符号会先写入本地 `AI_KICAD.kicad_sym` 库并重载，再从库放置到当前原理图并吸附到鼠标指针——移动鼠标选位置、单击放下（R 旋转，Esc 取消），参考号自动递增。首次使用若提示重启 KiCad，完全退出后重开一次即可让库表生效（之后无需再重启）

### 从尺寸图生成封装

1. 复制数据手册中的封装尺寸图，在插件窗口按 **Ctrl+V** 粘贴（或点击 **文件** 打开）
2. 点击 **识别封装**，插件先从图片像素中量出焊盘数量、排列、节距和本体轮廓，再用 AI 读取图上印刷的尺寸数字进行毫米标定，结果填入右侧「封装焊盘」表格
3. 在 **设置 → 封装设置** 中可微调封装名称、本体尺寸、Courtyard 边距、丝印线宽（识别后已自动填入计算结果）
4. 点击 **复制到封装编辑器**，切换到 KiCad **封装编辑器** 按 **Ctrl+V** 即可粘贴；也可点击 **保存 .kicad_mod** 导出文件。KiCad 11 下若已在 PCB 编辑器中打开当前板子，可直接点 **放置到 PCB**：封装写入本地 `AI_KICAD.pretty` 库并重载后从库放置，吸附到鼠标指针，移动并单击落位（位号保持 `REF**`，之后在 PCB 编辑器里批量标注即可）

### 启动 MCP 服务（供其他 AI Agent 调用）

1. 点击插件顶栏的 **启动 MCP 服务** 按钮（KiCad 10.99/11 可用；仅 10.0 时会提示不支持）
2. 启动后状态栏显示服务 URL（默认 `http://127.0.0.1:18765/mcp`），聊天区会打印一段 `mcp.json` 配置
3. 点 **复制 MCP 配置** 把配置粘贴到 WorkBuddy / DSh / Claude Desktop 的 MCP 配置文件中，重启客户端即可使用 63 个原理图/PCB 绘制工具
4. 关闭插件窗口会自动停止服务；也可点 **停止 MCP 服务** 手动停止

在 **设置 → MCP 设置** 中可配置端口（默认 18765）、绘制模式（GUI 实时 / 无头）以及带 `mcp` 依赖的 Python 路径（留空自动探测）。详细工具清单见 `kicad_mcp/README.md`。

> 复制内容采用 KiCad 10 原生剪贴板格式 `(footprint "clipboard:..." ...)`，自带 Courtyard、F.Fab 本体框、**向内避让焊盘的 F.SilkS 丝印外框**、Pin-1 丝印标记和全部焊盘。

**识别稳定性**

- 焊盘数量、排列和节距完全由图像像素决定，不依赖 AI 的视觉猜测；AI 只读取少量印刷数字（含中央大焊盘尺寸），并采样 3 次取中位数，所有请求使用 `temperature=0`。
- 本体内部的大矩形会被识别为**中央散热焊盘**，按图中标注尺寸生成，并在焊盘表中排在外圈焊盘之后（例如 24 脚外圈 + 1 个中央焊盘 = 25 号）。
- 同一张图的结果按图片哈希缓存在插件目录的 `.footprint_cache.json`，再次识别不会漂移，也不会重复消耗 API 额度。
- 换图后可直接再次点 **识别封装**；每次载入新图片都会在聊天区显示图片指纹，旧分析的异步结果会被自动丢弃，不会覆盖新图结果。
- 如需对当前图片强制重算，点 **重新识别**（忽略缓存，会重新调用 API）；也可删除 `.footprint_cache.json`。聊天区会显示识别来源（像素几何识别 / AI 识别）、节距以及是否命中缓存。
- 若图片不是清晰的线条封装尺寸图、像素分析置信度不足，插件会退回 AI 几何识别并给出告警；这种退化情况下仍需人工核对表格。

## 配置

### 支持的模型

| 模型 | 接入点 |
|------|--------|
| agnes-2.5-flash | api.agnes-ai.cn |
| agnes-2.5-pro | api.agnes-ai.cn |
| minimax-m3 | api.minimax.chat |
| glm-5.3 | open.bigmodel.cn |
| kimi-k2.5 | api.moonshot.cn |

下拉框支持编辑，可输入任意模型名称和端点。

### API Key

插件设置中配置 API Key。免费 Key 获取地址：<https://platform.agnes-ai.com/settings/apiKeys>

## 依赖

```
protobuf>=7.35.1
pynng>=0.9.0,<0.10.0
zstandard>=0.25.0,<0.26.0
requests>=2.28
```

- 不再依赖 PyPI 的 `kicad-python`：最新 0.9.3 把 `protobuf` 钉在 `<6`，而插件内置的 KiCad 11 版 kipy（`kicad_mcp/_vendor/kipy`，用于原理图符号/封装直接放置）需要 `protobuf>=7.35.1`，两者无法同时解析。`pynng` 是 kipy 的 IPC 传输依赖，`zstandard` 用于图片数据。
- 「放置到原理图 / 放置到 PCB」按钮需要 **KiCad 11**（含 10.99 预览版）：与已安装的立创搜索插件同一流程——把生成的符号/封装写入本地 `AI_KICAD` 库（位于 KiCad 配置的 `plugins/com.github.haydenhu.sch-ai-assistant/ai_kicad/`），注册并重载库表，再通过官方 IPC 的 `place_symbol_from_library` / `place_footprint_from_library` 放置并吸附到鼠标指针；不解析也不改写任何 `.kicad_sch` / `.kicad_pcb` 文件。KiCad 11.0.0-rc1 的运行期库表注册需要重启一次 KiCad 才会被 IPC 识别。KiCad 10 下点击会提示版本不支持，请继续用复制 + Ctrl+V。

wxPython 由 KiCad 插件环境提供，不写入 `requirements.txt`（历史上在 venv 内安装会装坏 `wx/core.py`）：

- **KiCad 10.0/10.99**：插件 venv 以 `--system-site-packages` 继承 KiCad 自带 Python 的 wxPython，无需额外操作。
- **KiCad 11**：自带 Python 3.14 不再包含 wxPython。若点击按钮报 `ModuleNotFoundError: No module named 'wx'`，把 wxPython **装一次到 KiCad 基础 Python**（不要装进 venv，也不要加回 `requirements.txt`）：

  ```
  "D:\Program Files\KiCad\11.0\bin\python.exe" -m pip install wxPython==4.4.0
  ```

  插件 venv 以 `--system-site-packages` 继承基础 Python，因此这样装**能扛住 KiCad 重建/删除 venv**（装进 venv 会在重建时被清空）。wxPython 4.3.2/4.4.0 均有 cp314 轮子；网络卡住时可用本地 wheel 加 `--no-index` 离线安装。

## 许可证

MIT

# KiCad 原理图 MCP Server

基于 **KiCad 官方 IPC API**（不是文件解析）的原理图绘制 MCP 服务，让 WorkBuddy / DSh / Claude Desktop 等 MCP 客户端通过工具调用在 KiCad 中画原理图。

## 版本兼容

| KiCad 版本 | 原理图 IPC API | MCP 状态 |
|---|---|---|
| **10.99**（11.0 预览） | 完整（PlaceSymbolFromLibrary / CreateItems / Netlist / headless api-server） | ✅ 启用 |
| **11.0+** | 完整 | ✅ 启用 |
| **10.x** | 无（无 `kicad-cli api-server`、无原理图 RPC） | ❌ 自动禁用，工具返回明确原因 |

启动时通过 `kicad_status` 工具查看当前状态和选中的 KiCad。可在多个版本共存时自动选最高可用版本；也可用 `KICAD_CLI` 环境变量指定。

## 架构

```
kicad_mcp/
  compat.py     版本探测与 MCP 启用门控
  bridge.py     headless kicad-cli api-server 生命周期 + 原理图操作封装
  server.py     FastMCP 工具定义（stdio / streamable-http）
  _vendor/kipy/ 官方 kicad-python（GitLab master，含完整 schematic proto binding）
  examples/astable_blink.py   双三极管多谐振荡器闪灯（ERC 0 违规）
  tests/test_mcp_client.py    MCP 协议端到端测试
```

Python 依赖（装在插件运行环境）：`mcp>=1.9,<2`、`pynng`、`protobuf`、`zstandard`、`grpcio-tools`（仅用于从 KiCad `.proto` 生成绑定，运行时不需要）。vendored kipy 自带 27 个完整 pb2，无需运行时 protoc。

## 启动

```bash
# stdio（大多数 agent 用这个）
python -m kicad_mcp.server --transport stdio

# HTTP
python -m kicad_mcp.server --transport streamable-http --port 8000
```

WorkBuddy / Claude Desktop 的 MCP 配置示例（stdio）：

```json
{
  "mcpServers": {
    "kicad-schematic": {
      "command": "python",
      "args": ["-m", "kicad_mcp.server", "--transport", "stdio"],
      "cwd": "D:/Documents/KiCad/10.0/3rdparty/plugins/com_github_haydenhu_sch-ai-assistant"
    }
  }
}
```

## 工具列表（18 个）

诊断/库：`kicad_status`、`list_symbol_libraries`、`search_symbols`、`get_symbol_pins`

文档：`create_schematic`、`open_schematic`、`save_schematic`、`close_schematic`

绘制：`place_symbol`、`set_symbol_value`、`get_symbols`、`add_wire`、`add_junction`、`add_label`、`add_text`、`add_no_connect`

校验：`get_netlist`、`get_schematic_sexp`

## 用法要点

- 所有坐标单位为 **mm**，使用 1.27 mm 网格，导线端点必须与引脚/标签精确重合才建立连接。
- `get_symbol_pins(lib_id)` 返回库符号引脚的相对坐标，**绝对位置 = 放置点 + 相对坐标**（Y 方向同号）。
- 库符号引脚相对坐标示例：`Device:R` pin1=(0,-3.81)、pin2=(0,+3.81)；`BC547` C=(+2.54,-5.08)、B=(-5.08,0)、E=(+2.54,+5.08)；`Device:LED` K=(-3.81,0)、A=(+3.81,0)。
- 电源网络建议加 `power:PWR_FLAG` 以免 ERC 报 `power_pin_not_driven`。
- 交叉耦合节点用短导线 stub + 同名 `add_label` 连接，可避免长导线交叉。

## 测试

```bash
# 1. 画双三极管多谐振荡器（保存到 D:/Documents/KiCad/10.0/projects/astable_blink.kicad_sch）
python -m kicad_mcp.examples.astable_blink

# 2. ERC 校验（应为 0 违规）
kicad-cli sch erc <生成的 .kicad_sch>

# 3. MCP 协议端到端
python -m kicad_mcp.tests.test_mcp_client
```

## 已知说明

- 10.99 的 API 在连续放置同类符号时会丢失 `lib_id` 的库昵称（`bridge.place_symbol` 已自动修复为完整 `lib_id`）。
- 10.99 的 `CreateItems`/`UpdateItems` 响应有时返回非 `Any` 的 item（vendored kipy 的 `unpack_any` 已做兼容处理）。
- headless server 是单文档、单连接的事件驱动服务；启动有约 6 秒预热（`bridge` 已内置等待与单次连接策略）。
- KiCad 10 上没有原理图 IPC，本 MCP 会明确禁用并提示升级，而不会退化为文件生成。

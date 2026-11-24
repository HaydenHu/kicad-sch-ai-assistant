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
  bridge.py     GUI / headless 两种 IPC 连接 + 原理图操作封装
  server.py     FastMCP 工具定义（stdio / streamable-http）
  _vendor/kipy/ 官方 kicad-python（GitLab master，含完整 schematic proto binding）
  examples/astable_blink.py   双三极管多谐振荡器闪灯（ERC 0 违规）
  examples/rs485_auto_transceiver.py  三极管自动收发 RS485（ERC 0 违规）
  tests/test_mcp_client.py    MCP 协议端到端测试
```

Python 依赖（装在插件运行环境）：`mcp>=1.9,<2`、`pynng`、`protobuf`、`zstandard`、`grpcio-tools`（仅用于从 KiCad `.proto` 生成绑定，运行时不需要）。vendored kipy 自带 27 个完整 pb2，无需运行时 protoc。

## 绘制模式：GUI（默认）与 headless

`SchematicBridge(mode="gui")`（默认）直接连接**已打开的 eeschema 窗口**自身的 IPC server，放置/连线/节点会实时显示在界面上，能看到整个绘制过程。使用条件：

- `kicad_common.json` 中 `api.enable_server = true`（10.99/11 默认开启）。
- 在 eeschema 中**先打开目标原理图**，再调用工具；GUI 不支持通过 IPC 新建/打开文档。
- GUI 不支持 `LoadAllLibraries`（库由 GUI 自己加载），bridge 已自动跳过。

`SchematicBridge(mode="headless")` 启动私有 `kicad-cli api-server`，适合无人值守/后台调用（例如 MCP stdio 服务），但看不到界面。示例：`python -m kicad_mcp.examples.astable_blink --headless`。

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

封装分配：`set_symbol_footprint`、`assign_symbol_footprints`、`get_symbol_footprints`；封装查找：`list_footprint_libraries`、`search_footprints`

校验：`get_netlist`、`get_schematic_sexp`

## 封装分配（通过 IPC API）

全部通过 KiCad 原理图 IPC 写入符号的 `Footprint` 字段，不是改文件：

```python
# 放置时直接带封装
place_symbol("Device:R", 50.8, 50.8, reference="R1", value="10k",
             footprint="Resistor_SMD:R_0603_1608Metric")

# 给已放置的符号分配
set_symbol_footprint("C1", "Capacitor_SMD:C_0603_1608Metric")

# 批量分配
assign_symbol_footprints({
    "U1": "Package_SO:JEITA_SOIC-8_3.9x4.9mm_P1.27mm",
    "Q1": "Package_TO_SOT_THT:TO-92",
    "D1": "Package_TO_SOT_SMD:SOT-23",
    "J1": "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical",
})

# 查找可用封装
search_footprints("SOIC-8")      # -> Package_SO:JEITA_SOIC-8_3.9x4.9mm_P1.27mm ...
list_footprint_libraries("LED_SMD")
get_symbol_footprints()          # -> {"R1": "Resistor_SMD:R_0603_1608Metric", ...}
```

封装字段会随 `save_schematic` 写入 `.kicad_sch` 的 `(property "Footprint" "…")`，可直接用于 PCB 同步。GUI 模式下每次调用都会在 eeschema 里实时更新。

## 用法要点

- 所有坐标单位为 **mm**，使用 1.27 mm 网格，导线端点必须与引脚/标签精确重合才建立连接。
- `get_symbol_pins(lib_id)` 返回库符号引脚的相对坐标，**绝对位置 = 放置点 + 相对坐标**（Y 方向同号）。
- 库符号引脚相对坐标示例：`Device:R` pin1=(0,-3.81)、pin2=(0,+3.81)；`BC547` C=(+2.54,-5.08)、B=(-5.08,0)、E=(+2.54,+5.08)；`Device:LED` K=(-3.81,0)、A=(+3.81,0)。
- 电源网络建议加 `power:PWR_FLAG` 以免 ERC 报 `power_pin_not_driven`。
- 交叉耦合节点（双三极管多谐振荡器的 C1/C2）用真实导线连接，并在每个分支点 `add_junction`；两条不同网络的导线交叉时**不加**节点，表示不连接。示例原理图包含 12 个 junction、30 条 wire、0 个 label。
- 电源符号（`VCC`/`GND`）与 `PWR_FLAG` 不要放在同一坐标，否则重叠；bridge 示例把 PWR_FLAG 放到总线末端之外的独立 x 上。所有电源符号与电阻/发射极的 T 型接入点都要 `add_junction`。
- **junction 创建时机**：KiCad 只在「该坐标已有 ≥3 条导线端点」时才保留 junction；若在最后一条汇聚导线之前调用 `add_junction`，该节点会在保存时被静默丢弃。正确做法是先画完所有导线，最后统一加 junction；穿过式导线要在抽头点拆成两段，使节点落在公共端点。`bridge.add_junction` 文档与两个示例均已遵循。
- **重复运行**：`bridge.clear_schematic()` 在绘制前清空当前页所有图元，两个示例都会调用，因此 GUI 模式重绘不会叠加出第二份符号/导线。
- **旋转与引脚方向**：`Connector_Generic:Conn_01x02` 在 rotation=0 时引脚位于放置点左侧（x−5.08），rotation=180 时位于右侧。左侧 UART 接口用 180，右侧 A/B 总线接口用 0。`Device:LED` 默认 K 在左、A 在右；rotation=180 时相反，示例用它把 LED 阳极朝向限流电阻，避免交叉线。
- 所有坐标必须是 1.27 mm 的整数倍，否则 ERC 会报 `endpoint_off_grid`（例如 94.0 应改为 93.98）。

## 测试

```bash
# 1a. GUI 模式（默认）：先在 eeschema 打开目标原理图，再执行；过程实时可见
python -m kicad_mcp.examples.astable_blink D:/Documents/KiCad/10.0/projects/astable_blink.kicad_sch

# 1b. 无头模式（无界面）：适合后台/自动化
python -m kicad_mcp.examples.astable_blink --headless D:/Documents/KiCad/10.0/projects/astable_blink.kicad_sch

# 1c. 三极管自动收发 RS485（同样支持 GUI / --headless）
python -m kicad_mcp.examples.rs485_auto_transceiver D:/Documents/KiCad/10.0/projects/rs485_auto.kicad_sch

# 1d. 重复运行示例验证幂等（应始终得到 19 符号，而不是叠加）
python -m kicad_mcp.examples.rs485_auto_transceiver --headless D:/Documents/KiCad/10.0/projects/rs485_auto.kicad_sch

# 1e. RS485 电路要点：SP3485 3.3V、三极管自动方向、SM712 总线 TVS、
#     LED1 电源/LED2 发送指示、中文说明含 9600–115200 bps 通信速率；
#     ERC 0 违规、19 junction、42 wire、无符号重叠。

# 2. ERC 校验（应为 0 违规）
kicad-cli sch erc <生成的 .kicad_sch>

# 3. MCP 协议端到端
python -m kicad_mcp.tests.test_mcp_client
```

## 已知说明

- 10.99 的 API 在连续放置同类符号时会丢失 `lib_id` 的库昵称（`bridge.place_symbol` 已自动修复为完整 `lib_id`）。
- 10.99 的 `CreateItems`/`UpdateItems` 响应有时返回非 `Any` 的 item（vendored kipy 的 `unpack_any` 已做兼容处理）。
- headless server 是单文档、单连接的事件驱动服务；启动有约 6 秒预热（`bridge` 已内置等待与单次连接策略）。
- GUI 模式的 IPC 文档不能通过 API 关闭；`bridge.close()` 只断开客户端连接，不会关掉用户的 eeschema 窗口。
- KiCad 10 上没有原理图 IPC，本 MCP 会明确禁用并提示升级，而不会退化为文件生成。

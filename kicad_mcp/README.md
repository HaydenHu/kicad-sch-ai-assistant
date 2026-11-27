# KiCad 原理图 / PCB MCP Server

基于 **KiCad 官方 IPC API**（不是文件解析）的原理图与 PCB 绘制 MCP 服务，让 WorkBuddy / DSh / Claude Desktop 等 MCP 客户端通过工具调用在 KiCad 中画原理图和 PCB。全部 63 个工具（原理图 + 封装分配 + PCB）。

## 版本兼容

| KiCad 版本 | 原理图 / PCB IPC API | MCP 状态 |
|---|---|---|
| **10.99**（11.0 预览） | 完整（PlaceSymbolFromLibrary / PlaceFootprintFromLibrary / CreateItems / Netlist / headless api-server） | ✅ 启用 |
| **11.0+** | 完整 | ✅ 启用 |
| **10.x** | 无（无 `kicad-cli api-server`、无原理图/PCB RPC） | ❌ 自动禁用，工具返回明确原因 |

启动时通过 `kicad_status` 工具查看当前状态和选中的 KiCad。可在多个版本共存时自动选最高可用版本；也可用 `KICAD_CLI` 环境变量指定。

## 架构

```
kicad_mcp/
  compat.py     版本探测与 MCP 启用门控
  bridge.py       GUI / headless 两种 IPC 连接 + 原理图操作封装
  pcb_bridge.py   PCB 操作封装（继承连接管理，通过 pcbnew IPC 画图）
  server.py       FastMCP 工具定义（stdio / streamable-http，63 工具）
  _vendor/kipy/   官方 kicad-python（GitLab master，含完整 proto binding）
  examples/astable_blink.py   双三极管多谐振荡器闪灯（ERC 0 违规）
  examples/rs485_auto_transceiver.py  三极管自动收发 RS485（ERC 0 违规）
  examples/pcb_rc_filter.py   RC 滤波 PCB（DRC 0 违规）
  tests/test_mcp_client.py    MCP 协议端到端测试（原理图 + PCB）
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

## 工具命名规范

所有工具按对象统一加前缀，看名字即可判断操作对象：

- **`sch_`** = 原理图（eeschema）：符号、导线、标签、网表
- **`pcb_`** = 电路板（pcbnew）：封装、走线、过孔、板框
- **`kicad_status`** = 通用诊断（唯一不带前缀的工具）

## 工具列表（63 个）

诊断/库：`kicad_status`、`sch_list_symbol_libraries`、`sch_search_symbols`、`sch_get_symbol_pins`、`sch_get_pin_positions`（返回已放置元件每个引脚的**绝对坐标**，含旋转/镜像，可直接传给 `sch_add_wire`；规划连线端点时优先用它，避免 Y 方向和旋转二极管 K/A 判错。`sch_get_symbol_pins` 的偏移直接加到元件坐标即可，不要再翻转 Y）

文档：`sch_create`、`sch_open`、`sch_save`、`sch_close`

绘制：`sch_place_symbol`、`sch_set_symbol_value`、`sch_set_symbol_field`、`sch_get_symbols`、`sch_add_wire`、`sch_add_junction`、`sch_add_label`、`sch_fix_label`、`sch_add_text`、`sch_add_no_connect`
符号/标签调整：`sch_move_symbol`（移动/旋转/镜像元件，可选 `attach_wires` 让导线跟随引脚；镜像时禁止自动重接，见文档）、`sch_move_label`（移动标签并改方向，spin 1=LEFT/2=UP/3=RIGHT/4=BOTTOM）、`sch_rotate_symbol`（旋转180°修"连接器画反"）、`sch_move_wire_endpoint`（把导线端点移到指定坐标，如从元件本体移到真实引脚）

封装分配：`sch_set_symbol_footprint`、`sch_assign_symbol_footprints`、`sch_get_symbol_footprints`；封装查找：`pcb_list_footprint_libraries`、`pcb_search_footprints`

校验：`sch_get_netlist`（先自动保存再取，返回每个网络的 `ref-pin` 成员，来自 kicad-cli 原生网表）、`sch_get_sexp`、`sch_check_junctions`、`sch_auto_fix_junctions`、`sch_check_shortcuts`（导线穿元件体的短路预警，辅助检查可能有拐点误报，需人工确认）、`sch_check_overlaps`、`sch_auto_fix_overlaps`、`sch_run_erc`、`sch_auto_layout_fields`（把"视觉拥挤但未相交"的字段/标签自动挪开，如 value 贴着相邻标签 2mm；只动 value 字段、不动编号，也不动贴线标签）、`sch_check_wiring`（布线缺陷：导线端点停在本体内不在引脚、连接器引脚朝里被导线穿框、斜线）、`sch_fix_wire_endpoints`（把停在本体内的端点吸附到最近引脚）、`sch_fix_diagonal_wires`（斜线改正交折线）、`sch_fix_connector_backwards`（已接线的连接器被导线穿框时，不改符号方向，保持两端引脚不动，把直线改成绕开本体的三段正交折线）、`sch_fix_symbol_lib_ids`（修复 lib_id 丢失库昵称导致的 ERC `符号库 ''` 警告，如 `R_2`→`Device:R`、`PWR_FLAG_1`→`power:PWR_FLAG`）

撤销/重做：`sch_undo`、`sch_redo`、`sch_undo_status`（每个绘制/编辑工具算一步；基于 IPC 的 create/delete 快照，GUI 与 headless 都可用。GUI 重启会重置撤销栈）

## 收尾自检：节点 + ERC（画完必做，杜绝漏节点/ERC 报错）

画完**所有导线**后，按以下顺序做一次收尾，保证第一遍就正确：

```python
sch_check_junctions()       # 找出所有漏画 junction 的 T 连接；clean=true 即无漏
sch_auto_fix_junctions()    # 一次性补齐缺失节点（必要时切分穿线），再验一次 clean
sch_check_overlaps()        # 文字/符号重叠 + 拥挤检测；crowding_count=0 才算文字间距合格
sch_run_erc()               # 最终关：跑 KiCad ERC，clean=true / count=0 才算通过
```

节点检测规则（与 KiCad ERC 一致，避免误报）：**导线端点数 + 引脚数 ≥ 3** 才需要 junction。两根导线首尾对接、引脚压在连续导线中间都不需要节点（KiCad 自动连通），不会误报。

`sch_run_erc()` 先保存当前图纸，再调用 `kicad-cli sch erc` 对保存文件做**只读检查**，GUI 不会被重画或改动。典型 ERC 报错与原因：

| ERC 报错 | 原因 | 预防 |
|---|---|---|
| `当前配置不包含符号库 ''` (lib_symbol_issues) | 符号 lib_id 写成裸名（如 `R_1`）而非 `Device:R` | `sch_place_symbol` 已改为直接写 `sym.proto.lib_id`；旧图可执行 `sch_fix_symbol_lib_ids()` 一键修复 |

## 调整符号字段位置/角度（sch_set_symbol_field）

修复编号/数值文字重叠、压在符号或导线上，只改文字元数据，不动电气连接，GUI 模式实时可见：

```python
# 把 C1 的数值移到 (118.11, 86.36) 并固定不自动排布
sch_set_symbol_field("C1", "value", x=118.11, y=86.36, auto_place=False)

# 符号旋转 90° 时，字段 angle=90 才会水平显示（KiCad 角度相对符号）
sch_set_symbol_field("Q1", "ref", x=91.44, y=61.0, angle=90, auto_place=False)
sch_set_symbol_field("Q1", "val", x=91.44, y=63.5, angle=90, auto_place=False)

# field 支持 reference/ref、value/val、footprint/fp；x/y/angle/auto_place 可省略
```

改完调用 `sch_save()` 持久化。网络标签（VOUT/VBAT）必须贴在导线上，移动时只能沿同一条导线平移。

## 重叠检测（画完即验，一步到位）

绘图后调用 `sch_check_overlaps()` 一次即可拿到全图重叠报告，`clean=true` 表示零重叠、无需事后手工修补。检测覆盖 4 类：

| 类型 | 说明 |
|---|---|
| 文字 vs 文字 | 说明文字、网络标签、符号编号/数值互相压住 |
| 电源符号 vs 电源符号 | 如 PWR_FLAG 压在 +5V 正上方（同轴堆叠） |
| 导线穿过电源符号 | 连线视觉上穿过符号本体 |
| 文字压在电源符号上 | 标注与电源符号重叠 |
| 文字/标签压在普通元件本体上 | 如竖排 `MCU_HOLD` 标签压在电阻 R5 上、GND 的数值压在电容 C4 极板上（`component_overlaps`）。元件本体框由符号定义的图形 `bounding_box()` 算出，含旋转/镜像；元件自身的 ref/value 不算重叠 |

```python
# 画完一批后立即检测
r = sch_check_overlaps()
# r = {clean: bool, count: int, text_overlaps: n, symbol_overlaps: n,
#      overlaps: [{type, a, b, area_mm2, hint?}, ...]}

# 放置时就避让（推荐）——电源符号不再同轴堆叠
sch_place_symbol("power:PWR_FLAG", x, y, avoid_overlap=True)
sch_add_text("说明", x, y, avoid_overlap=True)   # 文字自动下移到空位

# 兜底自动修复自由文字/标签重叠（符号字段不动，用 sch_set_symbol_field 单独调）
sch_auto_fix_overlaps()
```

竖排网络标签的方向角由 `spin_style` 决定（`text.attributes.angle` 对标签只读、不可信）。重叠/拥挤检测已改为：标签角度从 spin 推导、对齐用标签自身的 `justify`，因此 `(at x y 90) justify left bottom` 这种"从锚点向上延伸"的竖排标签能被正确测量，不会再漏报压在元件上的情况。

## 布线缺陷检测与正交走线（避免斜线/导线插进符号）

`sch_check_overlaps()` 只查文字/符号重叠，接线错误用 `sch_check_wiring()`：

```python
r = sch_check_wiring()
# r = {clean, count, endpoints_in_body, connector_backwards, diagonal_wires,
#      issues: [{type, reference, endpoint, nearest_pin, hint}, ...]}
```

| 类型 | 说明 | 自动修复 |
|---|---|---|
| `wire_endpoint_in_body` | 导线端点停在元件本体里、却不在任何引脚上（如 VOUT 竖线停在 LED 三角形中间） | `sch_fix_wire_endpoints()` 吸附到最近引脚；或 `sch_move_wire_endpoint(old_x,old_y,new_x,new_y)` 精确移到指定引脚 |
| `connector_backwards` | 连接器引脚朝里、导线从引脚穿过符号框（连接器画反） | 换方向用 `sch_rotate_symbol(ref,180)` 或 `sch_move_symbol(ref, mirror_x=True)` |
| `diagonal_wire` | 斜导线（原理图只允许水平/垂直） | `sch_fix_diagonal_wires()` 改成绕开元件的正交折线 |

**从源头避免**（`sch_add_wire` 默认已开启）：

- `snap_to_pins=True`：端点若落在元件本体内却不在引脚上，自动吸附到最近引脚（≤4mm）。
- `orthogonal=True`：两个端点 x、y 都不同（本会是斜线）时，自动拆成水平/垂直折线，路径绕开元件本体（`orthogonal_waypoints` 在多个 L/ добlig 候选里选不穿元件的那条）。返回 `waypoints`、`was_diagonal`、`snapped`。

```python
sch_add_wire(264.16, 109.22, 260.35, 92.71)   # 自动变正交折线，不会画成斜线
sch_add_wire(x1, y1, x2, y2, orthogonal=False) # 确实需要斜线时关闭
```

注意：镜像（`mirror_x`/`mirror_y`）会改变 KiCad 对引脚电气锚点的计算，`get_pin_positions` 对镜像符号的换算不可靠。因此 `sch_move_symbol(..., attach_wires=True)` 遇到镜像会**拒绝自动重接并警告**——此时先手动用 `sch_move_wire_endpoint` 对齐导线，再查 `sch_get_netlist` 确认 `ref-pin` 连通。旋转（orientation）不受此限制，`attach_wires=True` 可靠。

关键点：隐藏字段（footprint/datasheet/电源符号的 Reference）不计入检测；KiCad 10.99 字段的 `text.attributes.visible` 恒为 True，真正的可见性在 `field.proto.visible`。

### 文字"拥挤"检测（未相交但贴太近）

AABB 严格相交检测抓不到"视觉挤在一起"的情况：例如 D3 的数值 `SS34` 与旁边 PWR_FLAG 的 `PWR_FLAG` 仅相距 ~2mm、其中一轴还重叠 0.25mm，但总面积为 0，纯相交检测会误报 clean。`sch_check_overlaps()` 现在同时返回 `crowding_count` / `crowding`，规则为：两个文字框的水平间距与垂直间距都 < 2mm（负间距=该轴重叠，也算）即算拥挤；**同一符号的 ref/value 除外**（KiCad 本就按 2.54mm 上下排布，是正常的）。`clean=true` 现在要求相交与拥挤都为 0。

```python
r = sch_check_overlaps()
# r['crowding_count'] == 0 表示没有贴太近的文字
# r['crowding'] = [{a, b, gap_x_mm, gap_y_mm, separate_axis}, ...]

sch_auto_layout_fields()   # 自动把拥挤的 value 字段沿最空的方向挪开（只动 value，不动编号/贴线标签）
```

竖排网络标签（spin_style = UP/BOTTOM，如竖直的 MCU_HOLD）的角度此前被当成 0，导致这类拥挤漏报；现已从标签的 `spin_style` 推导正确的角度与对齐，拥挤/重叠检测对竖排标签同样有效。

### 网络标签自动吸附 + 左右镜像（防止悬空端点和"文字下方没线"）

导线末端那个空心小方框表示"悬空未连接"——原因是标签锚点没精确落在导线端点上。此外，即使吸附成功，如果标签文字朝导线反方向延伸（例如导线从左来，文字却画在线头右侧），文字下方就没有线，看起来仍像悬空。`sch_add_label` 同时解决这两点：

```python
# 给导线末端加标签：即使坐标差 1-2mm，也会自动吸附到最近导线端点
sch_add_label("VOUT", 130.5, 76.2)   # 自动移到端点 (132.08, 76.2)

# 还会按导线方向自动左右镜像：
#   导线从左来 -> spin_style=SLSS_LEFT -> 锚点在文字右端、文字向左压在导线上方
#   导线从右来 -> spin_style=SLSS_RIGHT -> 锚点在文字左端、文字向右压在导线上方
# 保证"文字下方有导线"且"线头无悬空方框"，字形仍正向可读。
# 注意：不能用 mirrored=True——那会把字母翻转成 TUOV。
```

规则：
- 标签锚点必须**正好落在导线端点**（不是导线中间），否则 KiCad 显示悬空方框。吸附只认电气导线（`SLT_WIRE`），不认图形线。
- KiCad 标签的角度/对齐由 **`spin_style`** 决定，直接设 `text.attributes.angle`/`horizontal_alignment` 会被覆盖。`SLSS_LEFT` 才会把放置点移到文字右方（即"左右镜像"）。
- 修复已画好的标签：`sch_fix_label("VOUT")` 会重新吸附并按导线方向镜像，不必删掉重画。

## 封装分配（通过 IPC API）

全部通过 KiCad 原理图 IPC 写入符号的 `Footprint` 字段，不是改文件：

```python
# 放置时直接带封装
sch_place_symbol("Device:R", 50.8, 50.8, reference="R1", value="10k",
             footprint="Resistor_SMD:R_0603_1608Metric")

# 给已放置的符号分配
sch_set_symbol_footprint("C1", "Capacitor_SMD:C_0603_1608Metric")

# 批量分配
sch_assign_symbol_footprints({
    "U1": "Package_SO:JEITA_SOIC-8_3.9x4.9mm_P1.27mm",
    "Q1": "Package_TO_SOT_THT:TO-92",
    "D1": "Package_TO_SOT_SMD:SOT-23",
    "J1": "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical",
})

# 查找可用封装
pcb_search_footprints("SOIC-8")      # -> Package_SO:JEITA_SOIC-8_3.9x4.9mm_P1.27mm ...
pcb_list_footprint_libraries("LED_SMD")
sch_get_symbol_footprints()          # -> {"R1": "Resistor_SMD:R_0603_1608Metric", ...}
```

封装字段会随 `sch_save` 写入 `.kicad_sch` 的 `(property "Footprint" "…")`，可直接用于 PCB 同步。GUI 模式下每次调用都会在 eeschema 里实时更新。

## PCB 绘制（通过 IPC API）

所有 PCB 工具同样走 KiCad IPC，不写 S-expression。板管理：`pcb_create`、`pcb_open`、`pcb_save`、`pcb_get_info`、`pcb_clear`。绘制：`pcb_place_footprint`、`pcb_set_footprint_position`、`pcb_set_footprint_rotation`、`pcb_set_footprint_value`、`pcb_assign_pad_net`、`pcb_add_track`、`pcb_add_route`、`pcb_add_via`、`pcb_add_shape`、`pcb_add_text`；查询：`pcb_get_footprints`、`pcb_get_items`、`pcb_get_netlist`、`pcb_search_footprints`。

```python
pcb_create("D:/projects/demo.kicad_pcb")
pcb_place_footprint("Resistor_SMD:R_0603_1608Metric", 100, 100, reference="R1", value="1k")
pcb_assign_pad_net("R1", "1", "VCC")
pcb_add_track(100, 100, 110, 100, layer="F.Cu", width=0.25, net="VCC")
pcb_add_via(110, 100, net="VCC")
pcb_add_shape("segment", [[90,90],[120,90]], layer="Edge.Cuts", width=0.1)
pcb_add_text("HELLO", 105, 92, layer="F.SilkS")
pcb_save()
```

**走线转角规则**：不要用多条 `pcb_add_track` 首尾相接画折线（会留下 90° 硬转角）。改用 `pcb_add_route(points, layer, width, net, chamfer=0.5)`，传入有序折线路径点，它会在每个正交 90° 拐点自动插入倒角、转成 45° 转角；倒角长度默认 0.5 mm，且不会超过相邻线段长度的一半。已是 45° 的段落原样保留。

```python
# 3 点折线 -> 两个 45° 转角，共 5 段走线
pcb_add_route([[100,96],[100,90],[110,90],[110,96]], net="OUT", chamfer=0.5)
```

完整示例：`python -m kicad_mcp.examples.pcb_rc_filter D:/projects/rc.kicad_pcb --headless`，生成板经 `kicad-cli pcb drc` 验证为 **0 违规、0 未连接焊盘**，全部走线段落落在 45° 网格、所有转角均为 45°。

**GUI 实时模式注意**：PCB 的 GUI 模式连接的是**已打开 pcbnew 窗口**的 IPC，不是 eeschema——只开着原理图编辑器时 PCB 工具会提示先在 pcbnew 打开目标板。典型用法是先用 headless 创建/打开板文件，然后在 pcbnew 打开它，再用 `--mode gui` 调用工具实时看到封装/走线逐条出现。

## 用法要点

- 所有坐标单位为 **mm**，使用 1.27 mm 网格，导线端点必须与引脚/标签精确重合才建立连接。
- `sch_get_symbol_pins(lib_id)` 返回库符号引脚的相对坐标，**绝对位置 = 放置点 + 相对坐标**（Y 方向同号）。
- 库符号引脚相对坐标示例：`Device:R` pin1=(0,-3.81)、pin2=(0,+3.81)；`BC547` C=(+2.54,-5.08)、B=(-5.08,0)、E=(+2.54,+5.08)；`Device:LED` K=(-3.81,0)、A=(+3.81,0)。
- 电源网络建议加 `power:PWR_FLAG` 以免 ERC 报 `power_pin_not_driven`。
- 交叉耦合节点（双三极管多谐振荡器的 C1/C2）用真实导线连接，并在每个分支点 `sch_add_junction`；两条不同网络的导线交叉时**不加**节点，表示不连接。示例原理图包含 12 个 junction、30 条 wire、0 个 label。
- 电源符号（`VCC`/`GND`）与 `PWR_FLAG` 不要放在同一坐标，否则重叠；bridge 示例把 PWR_FLAG 放到总线末端之外的独立 x 上。所有电源符号与电阻/发射极的 T 型接入点都要 `sch_add_junction`。
- **junction 创建时机**：KiCad 只在「该坐标已有 ≥3 条导线端点」时才保留 junction；若在最后一条汇聚导线之前调用 `sch_add_junction`，该节点会在保存时被静默丢弃。正确做法是先画完所有导线，最后统一加 junction；穿过式导线要在抽头点拆成两段，使节点落在公共端点。`bridge.add_junction` 文档与两个示例均已遵循。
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

# 2b. PCB 示例（DRC 应为 0 违规）
python -m kicad_mcp.examples.pcb_rc_filter D:/Documents/KiCad/10.0/projects/pcb_rc_filter.kicad_pcb --headless
kicad-cli pcb drc <生成的 .kicad_pcb>

# 3. MCP 协议端到端（61 工具：原理图 + PCB）
python -m kicad_mcp.tests.test_mcp_client
```

## 已知说明

- 10.99 的 API 在连续放置同类符号时会丢失 `lib_id` 的库昵称（`bridge.place_symbol` 已自动修复为完整 `lib_id`）。
- 10.99 的 `CreateItems`/`UpdateItems` 响应有时返回非 `Any` 的 item（vendored kipy 的 `unpack_any` 已做兼容处理）。
- headless server 是单文档、单连接的事件驱动服务；启动有约 6 秒预热（`bridge` 已内置等待与单次连接策略）。
- GUI 模式的 IPC 文档不能通过 API 关闭；`bridge.close()` 只断开客户端连接，不会关掉用户的 eeschema 窗口。
- KiCad 10 上没有原理图 IPC，本 MCP 会明确禁用并提示升级，而不会退化为文件生成。

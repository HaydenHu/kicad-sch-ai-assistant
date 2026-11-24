"""Example: transistor-based RS485 auto-direction transceiver (Chinese labels).

Everything is drawn through the KiCad 11/10.99 schematic IPC API via
SchematicBridge -- no .kicad_sch text is written by hand.  GUI mode (default)
shows every edit live in eeschema; ``--headless`` runs unattended.

Circuit (classic single-NPN auto transceiver, 3.3 V SP3485):
    U1 SP3485CP: RO->RX, DI<-TX
    DE and ~RE are tied at a CTRL node.  Q1 NPN is driven from TX via R1;
    its collector pulls CTRL low, and R2 pulls CTRL up to 3V3.
      TX idle high -> Q1 ON  -> CTRL low  -> DE=0, ~RE=0 -> RECEIVE
      TX low (start bit) -> Q1 OFF -> CTRL high -> DE=1, ~RE=1 -> TRANSMIT
    R3 (A pull-up) and R4 (B pull-down) bias the bus so a transmitted '1' is
    held while the driver is off.  D1 SM712 is the RS485 bus TVS array.
    LED1 = power indicator, LED2 = transmit indicator.  Baud 9600-115200.

Run:
    python -m kicad_mcp.examples.rs485_auto_transceiver [output.kicad_sch]
    python -m kicad_mcp.examples.rs485_auto_transceiver --headless [output]
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from kicad_mcp.bridge import IpcUnavailable, SchematicBridge  # noqa: E402


def build(output_path: str, mode: str = "gui") -> dict:
    b = SchematicBridge(mode=mode)
    b.open(output_path, create=(mode != "gui"))
    b.clear_schematic()  # idempotent: re-running never appends a second copy

    def w(a, c):
        b.add_wire(a[0], a[1], c[0], c[1])

    def path(*pts):
        for a, c in zip(pts, pts[1:]):
            w(a, c)

    # KiCad only persists a junction when >=3 wire endpoints already exist at
    # that point.  Collect them all and add once after every wire is drawn.
    # Every rail tap is a real split so each junction has three endpoints.
    junctions = []

    def tap(p):
        junctions.append(p)

    # ---------------------------------------------------------------- symbols
    # U1: SP3485CP (3.3V RS485), centre (101.6, 88.9).
    #   RO(-10.16,-5.08) ~RE(-10.16,-2.54) DE(-10.16,0) DI(-10.16,5.08)
    #   A(+10.16,-7.62) B(+10.16,-2.54) VCC(0,-15.24) GND(0,+15.24)
    U1 = (101.6, 88.9)
    ro, nre, de, di = (91.44, 83.82), (91.44, 86.36), (91.44, 88.9), (91.44, 93.98)
    u_vcc, u_gnd = (101.6, 73.66), (101.6, 104.14)
    a_pin, b_pin = (111.76, 81.28), (111.76, 86.36)
    b.place_symbol("Interface_UART:SP3485CP", *U1, ref="U1", value="SP3485")

    # Q1: BC547 NPN at (81.28, 101.6): C(+2.54,-5.08) B(-5.08,0) E(+2.54,+5.08)
    Q1 = (81.28, 101.6)
    q1c, q1b, q1e = (83.82, 96.52), (76.2, 101.6), (83.82, 106.68)
    b.place_symbol("Transistor_BJT:BC547", *Q1, ref="Q1", value="BC547")

    # Resistors (pin1=y-3.81, pin2=y+3.81)
    R1 = (66.04, 96.52)     # TX base 1k
    R2 = (86.36, 71.12)     # CTRL pull-up 10k
    R3 = (121.92, 71.12)    # A bias pull-up 4.7k
    R4 = (127.0, 96.52)     # B bias pull-down 4.7k
    R6 = (86.36, 116.84)    # TX LED series 1k
    for pos, ref, val in [(R1, "R1", "1k"), (R2, "R2", "10k"),
                          (R3, "R3", "4.7k"), (R4, "R4", "4.7k"),
                          (R6, "R6", "1k")]:
        b.place_symbol("Device:R", *pos, ref=ref, value=val)
    r1t, r1b = (66.04, 92.71), (66.04, 100.33)
    r2t, r2b = (86.36, 67.31), (86.36, 74.93)
    r3t, r3b = (121.92, 67.31), (121.92, 74.93)
    r4t, r4b = (127.0, 92.71), (127.0, 100.33)
    r6t, r6b = (86.36, 113.03), (86.36, 120.65)

    # C1: decoupling 100n
    C1 = (170.18, 91.44)
    b.place_symbol("Device:C", *C1, ref="C1", value="100n")
    c1t, c1b = (170.18, 87.63), (170.18, 95.25)

    # D1: SM712 RS485 bus TVS array. pins: A1(x-8.89,0) A2(x+8.89,0) common(x,y+3.81)
    D1 = (139.7, 96.52)
    b.place_symbol("Diode:SM712_SOT23", *D1, ref="D1", value="SM712")
    tvs_a1, tvs_a2, tvs_gnd = (130.81, 96.52), (148.59, 96.52), (139.7, 100.33)

    # LED1 power: local +3V3 -> R5 -> LED1.A -> LED1.K -> GND rail.
    # LED2 TX:    CTRL        -> R6 -> LED2.A -> LED2.K -> GND rail.
    # Device:LED pins (rotation 0): K=(x-3.81,y), A=(x+3.81,y).
    # rotation 180 flips them: A=(x-3.81,y), K=(x+3.81,y), which keeps every
    # LED branch orthogonal and free of accidental crossings/shorts.
    R5 = (55.88, 106.68)
    b.place_symbol("Device:R", *R5, ref="R5", value="1k")
    b.place_symbol("power:+3V3", 50.8, 101.6, ref="#PWRV02", value="+3V3")
    r5t, r5b = (55.88, 102.87), (55.88, 110.49)
    LED1 = (67.31, 106.68)  # power indicator
    LED2 = (93.98, 116.84)  # transmit indicator (93.98 = 74 * 1.27, on grid)
    b.place_symbol("Device:LED", *LED1, ref="LED1", value="POWER", rotation=180)
    b.place_symbol("Device:LED", *LED2, ref="LED2", value="TX", rotation=180)
    led1_a, led1_k = (63.5, 106.68), (71.12, 106.68)
    led2_a, led2_k = (90.17, 116.84), (97.79, 116.84)

    # Connectors.  J1 (left) faces right into the circuit; J2 (right) must face
    # LEFT, so rotation=0 puts its pins at x-5.08.  rotation=180 was wrong: it
    # pointed the bus connector away from the circuit.
    J1 = (48.26, 88.9)
    J2 = (165.1, 81.28)
    b.place_symbol("Connector_Generic:Conn_01x02", *J1, ref="J1", value="UART", rotation=180)
    b.place_symbol("Connector_Generic:Conn_01x02", *J2, ref="J2", value="A/B_BUS", rotation=0)
    j1_tx, j1_rx = (53.34, 88.9), (53.34, 86.36)
    j2_a, j2_b = (160.02, 81.28), (160.02, 83.82)

    # Power rails. SP3485 is 3.3V, so use +3V3.
    VCC_Y, GND_Y = 60.96, 121.92
    RAIL_L, RAIL_R = 50.8, 177.8
    b.place_symbol("power:+3V3", RAIL_L, VCC_Y, ref="#PWRV01", value="+3V3")
    b.place_symbol("power:GND", RAIL_L, GND_Y, ref="#PWRG01", value="GND")
    b.place_symbol("power:PWR_FLAG", RAIL_R, VCC_Y, ref="#FLG01", value="PWR_FLAG")
    b.place_symbol("power:PWR_FLAG", RAIL_R, GND_Y, ref="#FLG02", value="PWR_FLAG")

    # ------------------------------------------------------------- +3V3 rail
    vcc_taps = [86.36, 101.6, 121.92, 170.18]
    vcc_xs = [RAIL_L] + vcc_taps + [RAIL_R]
    for x1, x2 in zip(vcc_xs, vcc_xs[1:]):
        w((x1, VCC_Y), (x2, VCC_Y))
    for top, x in [(r2t, 86.36), (u_vcc, 101.6), (r3t, 121.92), (c1t, 170.18)]:
        w(top, (x, VCC_Y))
        tap((x, VCC_Y))

    # ------------------------------------------------------------- GND rail
    gnd_taps = [71.12, 83.82, 97.79, 101.6, 127.0, 139.7, 170.18]
    gnd_xs = [RAIL_L] + gnd_taps + [RAIL_R]
    for x1, x2 in zip(gnd_xs, gnd_xs[1:]):
        w((x1, GND_Y), (x2, GND_Y))
    for bot, x in [(led1_k, 71.12), (q1e, 83.82), (led2_k, 97.79),
                   (u_gnd, 101.6), (r4b, 127.0), (tvs_gnd, 139.7), (c1b, 170.18)]:
        w(bot, (x, GND_Y))
        tap((x, GND_Y))

    # ------------------------------------------- CTRL: DE/~RE + pull-up + Q1.C
    path(de, nre)
    tap(nre)
    path(nre, (86.36, 86.36))
    path(r2b, (86.36, 86.36))
    tap((86.36, 86.36))
    # Split at (86.36,96.52) so the Q1 collector tap is a true three-way node.
    path((86.36, 86.36), (86.36, 96.52), r6t)
    tap((86.36, 96.52))
    w((86.36, 96.52), q1c)

    # ------------------------------------------------- TX: DI + Q1 base drive
    w(j1_tx, (57.15, 88.9))
    w((57.15, 88.9), (88.9, 88.9))
    tap((57.15, 88.9))
    path((57.15, 88.9), (57.15, 92.71), r1t)
    path((88.9, 88.9), (88.9, 93.98), di)
    path(r1b, (73.66, 100.33), (73.66, 101.6), q1b)

    # ------------------------------------------------------------ RX: RO <- J1
    path(ro, (60.96, 83.82), (60.96, 86.36), j1_rx)

    # --------------------------------------------------------------- A / B bus
    # A (y=81.28): U1.A -> R3 bias -> SM712 A1 -> J2.1
    path(a_pin, (121.92, 81.28))
    path((121.92, 81.28), (130.81, 81.28))
    path((130.81, 81.28), j2_a)
    tap((121.92, 81.28))
    tap((130.81, 81.28))
    path(r3b, (121.92, 81.28))
    path((130.81, 81.28), tvs_a1)
    # B (y=86.36): U1.B -> R4 bias -> SM712 A2 -> J2.2
    path(b_pin, (127.0, 86.36))
    path((127.0, 86.36), (148.59, 86.36))
    path((148.59, 86.36), (154.94, 86.36), (154.94, 83.82), j2_b)
    tap((127.0, 86.36))
    tap((148.59, 86.36))
    path(r4t, (127.0, 86.36))
    path((148.59, 86.36), tvs_a2)

    # --------------------------------------------------------- LED indicators
    path((50.8, 101.6), r5t)                 # local +3V3 -> R5
    path(r5b, (63.5, 110.49), led1_a)        # R5 -> LED1 anode
    path(r6b, (90.17, 120.65), led2_a)       # R6 -> LED2 anode
    # LED cathodes already drop straight to the split GND rail above.

    # Create all junctions now that every wire exists at each coordinate.
    for p in junctions:
        b.add_junction(p[0], p[1])

    # ------------------------------------------------------------------- notes (Chinese)
    b.add_text("三极管自动收发 RS485 电路（SP3485，3.3V）", 101.6, 33.02, 2.0)
    b.add_text("TX 空闲高电平 → Q1 导通 → DE/~RE 低 → 接收；TX 低（起始位）→ Q1 截止 → DE/~RE 高 → 发送", 101.6, 40.64, 1.27)
    b.add_text("R3 上拉 A、R4 下拉 B 提供总线偏置；发送“1”时驱动器关闭，总线仍保持标记态", 101.6, 47.625, 1.27)
    b.add_text("D1 SM712 为 A/B 总线 TVS 保护；LED1 电源指示，LED2 发送指示", 101.6, 54.61, 1.27)
    b.add_text("通信速率：9600–115200 bps（常用 115200，8N1）", 101.6, 61.595, 1.27)
    b.add_text("J1：1=TX 2=RX；J2：1=A 2=B；交叉无节点的导线不连接", 101.6, 68.58, 1.27)

    result = {"path": b.save(), "symbols": b.get_symbols(), "netlist": b.netlist()}
    b.close()
    return result


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    mode = "headless" if "--headless" in sys.argv else "gui"
    out = args[0] if args else os.path.join(tempfile.gettempdir(), "rs485_auto.kicad_sch")
    try:
        r = build(out, mode=mode)
    except IpcUnavailable as e:
        print("Schematic IPC unavailable:", e)
        sys.exit(2)
    print("Saved:", r["path"])
    print("Symbols:", len(r["symbols"]))
    print("Nets:", r["netlist"]["count"])
    for n in r["netlist"]["nets"]:
        print("  ", n["name"])


if __name__ == "__main__":
    main()

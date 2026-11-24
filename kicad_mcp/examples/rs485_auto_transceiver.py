"""Example: transistor-based RS485 auto-direction transceiver.

Everything is drawn through the KiCad 11/10.99 schematic IPC API via
SchematicBridge -- no .kicad_sch text is written by hand.  GUI mode (default)
shows every edit live in eeschema; ``--headless`` runs unattended.

Circuit (classic single-NPN auto transceiver):
    U1 MAX485E: RO->RX, DI<-TX
    DE and ~RE are tied at a CTRL node.  Q1 NPN is driven from TX via R1;
    its collector pulls CTRL low, and R2 pulls CTRL up to VCC.
      TX idle high -> Q1 ON  -> CTRL low  -> DE=0, ~RE=0 -> RECEIVE
      TX low (start bit) -> Q1 OFF -> CTRL high -> DE=1, ~RE=1 -> TRANSMIT
    R3 (A pull-up) and R4 (B pull-down) hold the bus at logic '1' while the
    transmitter is disabled, so a transmitted '1' is still seen on the bus.
    C1 is the supply decoupling capacitor.  J1 = UART side, J2 = A/B bus.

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

    def w(a, c):
        b.add_wire(a[0], a[1], c[0], c[1])

    def path(*pts):
        for a, c in zip(pts, pts[1:]):
            w(a, c)

    def j(x, y):
        b.add_junction(x, y)

    # ---------------------------------------------------------------- symbols
    # U1: MAX485E, centre (101.6, 88.9).
    # pins: RO(-10.16,-5.08) ~RE(-10.16,-2.54) DE(-10.16,0) DI(-10.16,5.08)
    #       A(+10.16,-7.62) B(+10.16,-2.54) VCC(0,-15.24) GND(0,+15.24)
    U1 = (101.6, 88.9)
    ro, nre, de, di = (91.44, 83.82), (91.44, 86.36), (91.44, 88.9), (91.44, 93.98)
    u_vcc, u_gnd = (101.6, 73.66), (101.6, 104.14)
    a_pin, b_pin = (111.76, 81.28), (111.76, 86.36)
    b.place_symbol("Interface_UART:MAX485E", *U1, ref="U1", value="MAX485E")

    # Q1: BC547 NPN at (81.28, 101.6): C(+2.54,-5.08) B(-5.08,0) E(+2.54,+5.08)
    Q1 = (81.28, 101.6)
    q1c, q1b, q1e = (83.82, 96.52), (76.2, 101.6), (83.82, 106.68)
    b.place_symbol("Transistor_BJT:BC547", *Q1, ref="Q1", value="BC547")

    # Resistors (pin1 = y-3.81, pin2 = y+3.81)
    R1 = (66.04, 96.52)    # TX base resistor 1k
    R2 = (86.36, 71.12)    # DE/~RE pull-up 10k
    R3 = (121.92, 71.12)   # A bias pull-up 4.7k
    R4 = (127.0, 96.52)    # B bias pull-down 4.7k
    for pos, ref, val in [(R1, "R1", "1k"), (R2, "R2", "10k"),
                          (R3, "R3", "4.7k"), (R4, "R4", "4.7k")]:
        b.place_symbol("Device:R", *pos, ref=ref, value=val)
    r1t, r1b = (66.04, 92.71), (66.04, 100.33)
    r2t, r2b = (86.36, 67.31), (86.36, 74.93)
    r3t, r3b = (121.92, 67.31), (121.92, 74.93)
    r4t, r4b = (127.0, 92.71), (127.0, 100.33)

    # C1: supply decoupling 100n
    C1 = (170.18, 91.44)
    b.place_symbol("Device:C", *C1, ref="C1", value="100n")
    c1t, c1b = (170.18, 87.63), (170.18, 95.25)

    # Connectors (rotation 180 => pins face right, toward the circuit)
    J1 = (48.26, 88.9)     # UART: pin1 TX @ (53.34,88.9), pin2 RX @ (53.34,86.36)
    J2 = (152.4, 83.82)    # BUS:  pin1 B  @ (157.48,83.82), pin2 A @ (157.48,81.28)
    b.place_symbol("Connector_Generic:Conn_01x02", *J1, ref="J1", value="UART", rotation=180)
    b.place_symbol("Connector_Generic:Conn_01x02", *J2, ref="J2", value="RS485_BUS", rotation=180)
    j1_tx, j1_rx = (53.34, 88.9), (53.34, 86.36)
    j2_b, j2_a = (157.48, 83.82), (157.48, 81.28)

    # Power rails + flags (flags kept clear of the power symbols)
    VCC_Y, GND_Y = 60.96, 121.92
    RAIL_L, RAIL_R = 50.8, 177.8
    b.place_symbol("power:VCC", RAIL_L, VCC_Y, ref="#PWRV01", value="VCC")
    b.place_symbol("power:GND", RAIL_L, GND_Y, ref="#PWRG01", value="GND")
    b.place_symbol("power:PWR_FLAG", RAIL_R, VCC_Y, ref="#FLG01", value="PWR_FLAG")
    b.place_symbol("power:PWR_FLAG", RAIL_R, GND_Y, ref="#FLG02", value="PWR_FLAG")

    # KiCad only persists a junction when >=3 wire endpoints already exist at
    # that point when it is created.  Collect all junctions and add them once,
    # after every wire is in place.
    junctions = []

    # ------------------------------------------------------------- VCC rail
    w((RAIL_L, VCC_Y), (RAIL_R, VCC_Y))
    for top, x in [(r2t, 86.36), (u_vcc, 101.6), (r3t, 121.92), (c1t, 170.18)]:
        w(top, (x, VCC_Y))
        junctions.append((x, VCC_Y))

    # ------------------------------------------------------------- GND rail
    w((RAIL_L, GND_Y), (RAIL_R, GND_Y))
    for bot, x in [(q1e, 83.82), (u_gnd, 101.6), (r4b, 127.0), (c1b, 170.18)]:
        w(bot, (x, GND_Y))
        junctions.append((x, GND_Y))

    # ------------------------------------------- CTRL: DE/~RE + pull-up + Q1.C
    path(de, nre)                       # tie DE to ~RE
    junctions.append(nre)
    path(nre, (86.36, 86.36))
    junctions.append((86.36, 86.36))
    path(r2b, (86.36, 86.36))           # R2 pull-up into CTRL
    path((86.36, 86.36), (86.36, 96.52), q1c)  # CTRL to Q1 collector

    # ------------------------------------------------- TX: DI + Q1 base drive
    # Split the horizontal TX wire at the base-resistor tap so the junction
    # sits on a shared wire endpoint (KiCad only persists junctions there).
    w(j1_tx, (57.15, 88.9))
    w((57.15, 88.9), (88.9, 88.9))
    junctions.append((57.15, 88.9))     # branch down to R1 / Q1 base
    path((57.15, 88.9), (57.15, 92.71), r1t)
    path((88.9, 88.9), (88.9, 93.98), di)
    path(r1b, (73.66, 100.33), (73.66, 101.6), q1b)

    # ------------------------------------------------------------ RX: RO <- J1
    path(ro, (60.96, 83.82), (60.96, 86.36), j1_rx)

    # --------------------------------------------------------------- A / B bus
    # Split A and B at the bias taps so each junction lands on a wire endpoint.
    w(a_pin, (121.92, 81.28))
    w((121.92, 81.28), j2_a)
    junctions.append((121.92, 81.28))   # R3 bias tap on A
    path(r3b, (121.92, 81.28))          # A bias pull-up
    w(b_pin, (127.0, 86.36))
    path((127.0, 86.36), (152.4, 86.36), (152.4, 83.82), j2_b)
    junctions.append((127.0, 86.36))    # R4 bias tap on B
    path(r4t, (127.0, 86.36))           # B bias pull-down

    # Create every junction now that all wires exist at each coordinate.
    for x, y in junctions:
        j(x, y)

    # ------------------------------------------------------------------- notes
    b.add_text("RS485 auto-direction transceiver (single NPN)", 101.6, 33.02, 2.0)
    b.add_text("TX idle high -> Q1 on -> DE/~RE low -> RECEIVE; TX low -> Q1 off -> TRANSMIT", 101.6, 40.64, 1.27)
    b.add_text("R3/R4 bias A/B so transmitted '1' is held when the driver is off. Add 120R at cable ends.", 101.6, 47.625, 1.27)
    b.add_text("J1: 1=TX 2=RX   J2: 1=B 2=A   Wires crossing without a dot are NOT connected.", 101.6, 54.61, 1.27)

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

"""Example/test: draw a two-transistor astable multivibrator LED blinker.

Everything is created through the KiCad 11/10.99 schematic IPC API via
SchematicBridge -- no .kicad_sch text is written by hand.

Connections use short orthogonal wire stubs + net labels: each labelled node
gets a 2.54 mm wire leaving the pin, with the label on the wire end. This is a
standard schematic pattern and avoids long crossing wires.

Circuit (classic astable multivibrator):
    VCC -- R1(1k)  -- NQ1C -- Q1.C ;  VCC -- R2(1k)  -- NQ2C -- Q2.C
    VCC -- R3(47k) -- NQ1B -- Q1.B ;  VCC -- R4(47k) -- NQ2B -- Q2.B
    C1 between NQ1C and NQ2B ; C2 between NQ2C and NQ1B
    Q1.E, Q2.E -- GND
    VCC -- R5(330) -- D1(LED) -- NQ2C  (blink indicator)

Run:
    python -m kicad_mcp.examples.astable_blink [output.kicad_sch]
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from kicad_mcp.bridge import IpcUnavailable, SchematicBridge  # noqa: E402


def build(output_path: str) -> str:
    b = SchematicBridge()
    b.open(output_path, create=True)

    def w(a, c):
        b.add_wire(a[0], a[1], c[0], c[1])

    def tag(name, pt, dx=0.0, dy=-2.54):
        """Add a wire stub from a pin and put a net label on its free end."""
        end = (pt[0] + dx, pt[1] + dy)
        w(pt, end)
        b.add_label(name, end[0], end[1])

    # Q pins: C(+2.54,-5.08), B(-5.08,0), E(+2.54,+5.08) relative to centre.
    Q1, Q2 = (63.5, 88.9), (127.0, 88.9)
    q1c, q1b, q1e = (66.04, 83.82), (58.42, 88.9), (66.04, 93.98)
    q2c, q2b, q2e = (129.54, 83.82), (121.92, 88.9), (129.54, 93.98)
    b.place_symbol("Transistor_BJT:BC547", *Q1, ref="Q1", value="BC547")
    b.place_symbol("Transistor_BJT:BC547", *Q2, ref="Q2", value="BC547")

    # Resistors: pin1=(x,y-3.81), pin2=(x,y+3.81)
    R1, R2 = (66.04, 68.58), (129.54, 68.58)     # collector 1k
    R3, R4 = (45.72, 68.58), (149.86, 68.58)     # base 47k
    for pos, ref, val in [(R1, "R1", "1k"), (R2, "R2", "1k"),
                          (R3, "R3", "47k"), (R4, "R4", "47k")]:
        b.place_symbol("Device:R", *pos, ref=ref, value=val)

    # Coupling caps vertical: pin1=(x,y-3.81), pin2=(x,y+3.81)
    C1, C2 = (88.9, 96.52), (104.14, 96.52)
    b.place_symbol("Device:C", *C1, ref="C1", value="10u")
    b.place_symbol("Device:C", *C2, ref="C2", value="10u")

    # LED branch
    R5, D1 = (165.1, 68.58), (165.1, 83.82)
    b.place_symbol("Device:R", *R5, ref="R5", value="330")
    b.place_symbol("Device:LED", *D1, ref="D1", value="LED")
    led_a, led_k = (168.91, 83.82), (161.29, 83.82)   # LED pin2 A=(x+3.81), pin1 K=(x-3.81)

    VCC_Y, GND_Y = 55.88, 110.49
    vcc_xs = [45.72, 66.04, 129.54, 149.86, 165.1]
    for i, x in enumerate(vcc_xs, 1):
        b.place_symbol("power:VCC", x, VCC_Y, ref=f"#PWRV{i:02d}", value="VCC")
    g1x, g2x = 73.66, 137.16
    b.place_symbol("power:GND", g1x, GND_Y, ref="#PWRG01", value="GND")
    b.place_symbol("power:GND", g2x, GND_Y, ref="#PWRG02", value="GND")
    # PWR_FLAGs tell ERC the rails are driven (no power output pins otherwise).
    b.place_symbol("power:PWR_FLAG", 175.26, VCC_Y, ref="#FLG01", value="PWR_FLAG")
    b.place_symbol("power:PWR_FLAG", 175.26, GND_Y, ref="#FLG02", value="PWR_FLAG")

    # --- VCC rail and resistor tops
    rail_xs = sorted(vcc_xs + [175.26])   # include PWR_FLAG x
    for x1, x2 in zip(rail_xs, rail_xs[1:]):
        w((x1, VCC_Y), (x2, VCC_Y))
    # GND rail to PWR_FLAG
    w((g2x, GND_Y), (175.26, GND_Y))
    for pos in [R1, R2, R3, R4, R5]:
        w((pos[0], pos[1] - 3.81), (pos[0], VCC_Y))

    # --- labelled nodes: every pin gets a stub + label
    # Collector nodes:
    tag("NQ1C", q1c, dx=0, dy=-1.27)
    tag("NQ1C", (R1[0], R1[1] + 3.81), dx=0, dy=+1.27)
    tag("NQ2C", q2c, dx=0, dy=-1.27)
    tag("NQ2C", (R2[0], R2[1] + 3.81), dx=0, dy=+1.27)
    # Base nodes:
    tag("NQ1B", q1b, dx=-1.27, dy=0)
    tag("NQ1B", (R3[0], R3[1] + 3.81), dx=0, dy=+1.27)
    tag("NQ2B", q2b, dx=+1.27, dy=0)
    tag("NQ2B", (R4[0], R4[1] + 3.81), dx=0, dy=+1.27)
    # Coupling caps:
    tag("NQ1C", (C1[0], C1[1] - 3.81), dx=0, dy=-1.27)
    tag("NQ2B", (C1[0], C1[1] + 3.81), dx=0, dy=+1.27)
    tag("NQ2C", (C2[0], C2[1] - 3.81), dx=0, dy=-1.27)
    tag("NQ1B", (C2[0], C2[1] + 3.81), dx=0, dy=+1.27)
    # LED cathode -> NQ2C
    tag("NQ2C", led_k, dx=-1.27, dy=0)

    # --- emitters -> GND (orthogonal)
    w(q1e, (g1x, q1e[1]))
    w((g1x, q1e[1]), (g1x, GND_Y))
    w(q2e, (g2x, q2e[1]))
    w((g2x, q2e[1]), (g2x, GND_Y))

    # --- LED anode -> R5 bottom (orthogonal)
    r5b = (R5[0], R5[1] + 3.81)
    w(r5b, (r5b[0], led_a[1]))
    w((r5b[0], led_a[1]), led_a)

    # --- notes
    b.add_text("Two-transistor astable multivibrator - LED blinker", 104.14, 35.56, 2.0)
    b.add_text("R1,R2=1k  R3,R4=47k  C1,C2=10uF  R5=330  VCC=5V", 104.14, 41.91, 1.27)

    result = {"path": b.save(), "symbols": b.get_symbols(), "netlist": b.netlist()}
    b.close()
    return result


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        tempfile.gettempdir(), "astable_blink.kicad_sch"
    )
    try:
        r = build(out)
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

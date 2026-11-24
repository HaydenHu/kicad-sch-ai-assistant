"""Example/test: draw a two-transistor astable multivibrator LED blinker.

Everything is created through the KiCad 11/10.99 schematic IPC API via
SchematicBridge -- no .kicad_sch text is written by hand.  By default it
attaches to the running eeschema GUI so the drawing appears live; pass
``mode="headless"`` for unattended runs.

All pins are joined by *real wires*.  Every T-branch carries an explicit
junction; the two places where different nets must cross have NO junction
(standard KiCad convention: crossing without a dot means "not connected").
There are no local net labels on transistor pins.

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


def build(output_path: str, mode: str = "gui") -> str:
    # GUI mode (default): attach to eeschema so every edit is drawn live.
    # Open the target schematic in eeschema before running this example.
    b = SchematicBridge(mode=mode)
    b.open(output_path, create=(mode != "gui"))
    b.clear_schematic()  # idempotent: re-running never appends a second copy

    def w(a, c):
        """Draw one orthogonal wire between two (x, y) mm points."""
        b.add_wire(a[0], a[1], c[0], c[1])

    def path(*pts):
        """Draw a chain of wires through successive points."""
        for a, c in zip(pts, pts[1:]):
            w(a, c)

    def j(x, y):
        """Explicit junction on a T-branch (3+ wires meeting)."""
        b.add_junction(x, y)

    # Q pins: C(+2.54,-5.08), B(-5.08,0), E(+2.54,+5.08) relative to centre.
    Q1, Q2 = (63.5, 88.9), (127.0, 88.9)
    q1c, q1b, q1e = (66.04, 83.82), (58.42, 88.9), (66.04, 93.98)
    q2c, q2b, q2e = (129.54, 83.82), (121.92, 88.9), (129.54, 93.98)
    b.place_symbol("Transistor_BJT:BC547", *Q1, ref="Q1", value="BC547")
    b.place_symbol("Transistor_BJT:BC547", *Q2, ref="Q2", value="BC547")

    # Resistors: pin1=(x,y-3.81), pin2=(x,y+3.81)
    R1, R2 = (66.04, 68.58), (129.54, 68.58)     # collector 1k
    R3, R4 = (45.72, 68.58), (121.92, 68.58)     # base 47k
    R5 = (165.1, 68.58)                          # LED series 330
    for pos, ref, val in [(R1, "R1", "1k"), (R2, "R2", "1k"),
                          (R3, "R3", "47k"), (R4, "R4", "47k"),
                          (R5, "R5", "330")]:
        b.place_symbol("Device:R", *pos, ref=ref, value=val)

    # Coupling caps vertical: pin1=(x,y-3.81), pin2=(x,y+3.81)
    C1, C2 = (88.9, 78.74), (104.14, 101.6)
    b.place_symbol("Device:C", *C1, ref="C1", value="10u")
    b.place_symbol("Device:C", *C2, ref="C2", value="10u")
    c1p1, c1p2 = (88.9, 74.93), (88.9, 82.55)
    c2p1, c2p2 = (104.14, 97.79), (104.14, 105.41)

    # LED: pin1 K=(x-3.81), pin2 A=(x+3.81)
    D1 = (165.1, 83.82)
    b.place_symbol("Device:LED", *D1, ref="D1", value="LED")
    led_a, led_k = (168.91, 83.82), (161.29, 83.82)

    VCC_Y, GND_Y = 55.88, 110.49
    vcc_xs = [45.72, 66.04, 121.92, 129.54, 165.1]
    for i, x in enumerate(vcc_xs + [175.26], 1):
        b.place_symbol("power:VCC", x, VCC_Y, ref=f"#PWRV{i:02d}", value="VCC")
    for i, x in enumerate([66.04, 129.54], 1):
        b.place_symbol("power:GND", x, GND_Y, ref=f"#PWRG{i:02d}", value="GND")
    # PWR_FLAGs tell ERC the rails are driven (no power output pins otherwise).
    # Keep them clear of the power symbols: extend each rail to a free x.
    FLAG_X = 187.96
    b.place_symbol("power:PWR_FLAG", FLAG_X, VCC_Y, ref="#FLG01", value="PWR_FLAG")
    b.place_symbol("power:PWR_FLAG", FLAG_X, GND_Y, ref="#FLG02", value="PWR_FLAG")

    # --- VCC rail: one horizontal bus + a vertical drop per resistor ---------
    rail_xs = sorted(vcc_xs + [175.26, FLAG_X])
    for x1, x2 in zip(rail_xs, rail_xs[1:]):
        w((x1, VCC_Y), (x2, VCC_Y))
    for x in vcc_xs:
        w((x, 64.77), (x, VCC_Y))
    for x in vcc_xs:              # every drop meeting the bus, incl. the left end
        j(x, VCC_Y)
    j(FLAG_X, VCC_Y)              # PWR_FLAG tap at the bus far end

    # --- GND rail: emitters drop straight into the bus -----------------------
    w((66.04, GND_Y), (FLAG_X, GND_Y))
    w(q1e, (66.04, GND_Y))
    w(q2e, (129.54, GND_Y))
    j(66.04, GND_Y)   # bus start + Q1 emitter drop
    j(129.54, GND_Y)  # Q2 emitter T-branch on the bus

    # --- NQ1C: R1 bottom -> Q1.C, with C1 tapped off ------------------------
    path((66.04, 72.39), q1c)
    w((66.04, 74.93), c1p1)
    j(66.04, 74.93)

    # --- NQ1B: R3 bottom -> Q1.B, with C2 tapped off ------------------------
    path((45.72, 72.39), (45.72, 88.9), q1b, (58.42, 97.79), c2p1)
    j(58.42, 88.9)                # left wire + Q1.B pin + wire down to C2

    # --- NQ2B: R4 bottom -> Q2.B, with C1 tapped off ------------------------
    path((121.92, 72.39), q2b)
    w(c1p2, (121.92, 82.55))
    j(121.92, 82.55)

    # --- NQ2C: R2 bottom -> Q2.C, with C2 and the LED branch ---------------
    path((129.54, 72.39), q2c)
    path((129.54, 80.01), (137.16, 80.01), (137.16, 105.41), c2p2)
    j(129.54, 80.01)
    path((129.54, 76.2), (161.29, 76.2), led_k)
    j(129.54, 76.2)

    # --- LED anode -> R5 bottom (orthogonal) --------------------------------
    path((165.1, 72.39), (168.91, 72.39), led_a)

    # --- notes --------------------------------------------------------------
    b.add_text("Two-transistor astable multivibrator - LED blinker", 104.14, 35.56, 2.0)
    b.add_text("R1,R2=1k  R3,R4=47k  C1,C2=10uF  R5=330  VCC=5V", 104.14, 41.91, 1.27)
    b.add_text("Wires crossing without a dot are NOT connected.", 104.14, 47.625, 1.27)

    result = {"path": b.save(), "symbols": b.get_symbols(), "netlist": b.netlist()}
    b.close()
    return result


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    mode = "headless" if "--headless" in sys.argv else "gui"
    out = args[0] if args else os.path.join(
        tempfile.gettempdir(), "astable_blink.kicad_sch"
    )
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

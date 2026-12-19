"""Check a board against datasheet pin functions and land-pattern geometry.

    python bridge/allegro/pin_check.py RULES.json [BOARD.brd] [--drill FILE.drl]

WHY THIS EXISTS

A board can pass DRC, a schematic-vs-board netlist compare, a pad/mask audit and a
layout review with a connector's signal and return swapped, or with a through-hole
footprint drawn at the wrong lead pitch or drilled smaller than the lead. Every one
of those checks compares the design with ITSELF. A symbol whose pin numbers mean
something different from the part's, or a footprint drawn to the wrong pitch, is
perfectly self-consistent. The only reference that can catch it is the
manufacturer's datasheet, so the datasheet facts are written down once, in a
per-project RULES.json (it lives with the board, not in this repo), and checked on
every build.

WHAT IS CHECKED (headless: extracta on the .brd, no Allegro session needed)

1. Function -> net. For each listed refdes, every named pin FUNCTION (TIP, SLEEVE,
   "+", PRI ...) must be on the expected net. Functions map to footprint pin numbers
   through the per-footprint table, which carries its datasheet source.
2. Geometry. Pin-to-pin distances from the datasheet (lead pitch, row spacing)
   against the placed pads, per instance.
3. Drill. With --drill <file.drl>, the finished hole at every pin of a footprint with a
   "drill_mm" rule is looked up in the Excellon file the fab will actually drill and
   compared with the datasheet (recommended hole, or the lead's diagonal + clearance).
4. Coverage. Any placed part using a footprint that has rules but is not itself
   listed is reported: a new connector added later must not slip past unchecked.

RULES.json (illustrative values)
    {
      "board": "path/to/board.brd",                       # optional default
      "footprints": {
        "JACK_3PIN": {
          "source": "<maker> <part> drawing, rev and page",
          "pins": {"1": "SLEEVE", "2": "TIP", "3": "SWITCH"},
          "geometry": [{"pins": ["2", "3"], "mil": 300.0, "tol": 6, "why": "tab pitch from the drawing"}],
          "drill_mm": {"min": 1.6, "max": 2.0, "why": "1.0 x 1.2 mm tab: diagonal 1.56 mm + clearance"}
        }
      },
      "parts": {
        "J?": {"footprint": "JACK_3PIN", "nets": {"TIP": "SIG_IN", "SLEEVE": "GND", "SWITCH": null}}
      }
    }
Footprint pin numbers are the footprint's, not necessarily the maker's: map each
function by pad position against the drawing and say so in "source". A net of
null means "must be unconnected". Exit status 1 on any failure.
"""
from __future__ import annotations
import json, math, re, sys, pathlib, subprocess, tempfile

CDS = pathlib.Path(r"C:\Cadence\SPB_17.4\tools\bin")
VIEW = """COMPONENT_PIN
  REFDES
  PIN_NUMBER
  NET_NAME
  PIN_X
  PIN_Y
  SYM_NAME
END
"""


def read_pins(brd: pathlib.Path) -> dict:
    """{refdes: {"footprint": str, "pins": {num: (net, x, y)}}} straight from the .brd."""
    # extracta runs in a temp folder, so the board path must be absolute; given a
    # path it cannot open it waits on the console instead of failing.
    brd = brd.resolve()
    if not brd.is_file():
        raise SystemExit(f"pin_check: no board at {brd}")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        (tmp / "v.cmd").write_text(VIEW)
        r = subprocess.run([str(CDS / "extracta.exe"), "-q", str(brd), "v.cmd", "pins.txt"],
                           cwd=tmp, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=120)
        out = tmp / "pins.txt"
        if r.returncode != 0 or not out.exists():
            raise SystemExit(f"extracta failed rc={r.returncode} on {brd}")
        parts: dict = {}
        for line in out.read_text(encoding="utf-8", errors="replace").splitlines():
            f = line.split("!")
            if f[0] != "S":
                continue
            ref, num, net, x, y, fp = f[1:7]
            p = parts.setdefault(ref, {"footprint": fp, "pins": {}})
            p["pins"][num] = (net or None, float(x), float(y))
    return parts


def read_drill(path: pathlib.Path) -> list[tuple[float, float, float]]:
    """Excellon (INCH, 2.4 leading-zero-suppressed as Allegro writes it) -> [(x_mil, y_mil, dia_mm)]."""
    tools, cur, holes = {}, None, []
    for ln in path.read_text(errors="replace").splitlines():
        m = re.match(r"T(\d+)C([\d.]+)", ln)
        if m:
            tools[m.group(1)] = float(m.group(2)) * 25.4
            continue
        m = re.match(r"T(\d+)$", ln)
        if m:
            cur = m.group(1)
            continue
        m = re.match(r"X(-?\d+)Y(-?\d+)", ln)
        if m and cur in tools:
            holes.append((int(m.group(1)) / 10.0, int(m.group(2)) / 10.0, tools[cur]))
    return holes


def check(rules: dict, parts: dict, holes=None) -> list[str]:
    bad: list[str] = []
    fps = rules["footprints"]
    for ref, want in sorted(rules["parts"].items()):
        fp = want["footprint"]
        spec = fps[fp]
        have = parts.get(ref)
        if have is None:
            bad.append(f"{ref}: not on the board")
            continue
        if have["footprint"] != fp:
            bad.append(f"{ref}: footprint is {have['footprint']}, rules expect {fp}")
            continue
        by_func = {func: num for num, func in spec["pins"].items()}
        for func, net in want["nets"].items():
            num = by_func.get(func)
            if num is None:
                bad.append(f"{ref}: rules name function {func!r}, footprint table has no such pin")
                continue
            actual = have["pins"].get(num, (None,))[0]
            ok = actual == net
            note = "" if ok else f"<-- expected {net or '(none)'}"
            print(f"  {'ok ' if ok else 'BAD'} {ref:4} {func:10} pin {num:>2}  {actual or '(none)':15} {note}")
            if not ok:
                bad.append(f"{ref}: {func} (pin {num}) is on {actual or 'no net'}, expected {net or 'no net'} "
                           f"[{spec['source']}]")
        for g in spec.get("geometry", []):
            a, b = g["pins"]
            pa, pb = have["pins"].get(a), have["pins"].get(b)
            if not pa or not pb:
                bad.append(f"{ref}: geometry check needs pins {a},{b}")
                continue
            d = math.dist(pa[1:], pb[1:])
            ok = abs(d - g["mil"]) <= g.get("tol", 5)
            print(f"  {'ok ' if ok else 'BAD'} {ref:4} pins {a}-{b} {d:7.1f} mil, datasheet {g['mil']} "
                  f"+/-{g.get('tol', 5)}  ({g['why']})")
            if not ok:
                bad.append(f"{ref}: pins {a}-{b} are {d:.1f} mil apart, datasheet says {g['mil']} mil "
                           f"({g['why']}) [{spec['source']}]")
        rule = spec.get("drill_mm")
        if rule and holes is not None:
            for num, (_net, x, y) in sorted(have["pins"].items()):
                h = min(holes, key=lambda t: math.hypot(t[0] - x, t[1] - y), default=None)
                if h is None or math.hypot(h[0] - x, h[1] - y) > 2:
                    bad.append(f"{ref}.{num}: no drilled hole at the pin")
                    continue
                ok = rule["min"] <= h[2] <= rule.get("max", 99)
                print(f"  {'ok ' if ok else 'BAD'} {ref:4} pin {num:>2} hole {h[2]:.2f} mm, datasheet "
                      f"{rule['min']}..{rule.get('max', '')} mm  ({rule['why']})")
                if not ok:
                    bad.append(f"{ref}.{num}: drilled {h[2]:.2f} mm, datasheet needs {rule['min']}.."
                               f"{rule.get('max', '')} mm ({rule['why']}) [{spec['source']}]")
    listed = set(rules["parts"])
    for ref, p in sorted(parts.items()):
        if p["footprint"] in fps and ref not in listed:
            bad.append(f"{ref}: uses {p['footprint']}, which has datasheet rules, but has no entry of its own")
    return bad


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    drill = None
    if "--drill" in argv:
        i = argv.index("--drill")
        drill = pathlib.Path(argv[i + 1])
        argv = argv[:i] + argv[i + 2:]
    rules = json.loads(pathlib.Path(argv[0]).read_text(encoding="utf-8"))
    brd = pathlib.Path(argv[1] if len(argv) > 1 else rules["board"])
    print(f"pin_check: {brd.name} against {pathlib.Path(argv[0]).name}"
          + (f", holes from {drill.name}" if drill else " (no drill file: hole sizes not checked)"))
    bad = check(rules, read_pins(brd), read_drill(drill) if drill else None)
    print(f"\n  {len(rules['parts'])} parts checked, {len(bad)} problem(s)")
    for b in bad:
        print(f"  *** {b}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

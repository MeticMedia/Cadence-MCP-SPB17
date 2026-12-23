#!/usr/bin/env python3
"""
cadence_mcp.py — MCP server exposing OrCAD Capture 17.4 as agent tools.

Wraps capture_bridge.py so any MCP client can query and (optionally) modify a
live Capture design through structured tool calls, rather than screenshots.

    Client  --JSON-RPC/stdio-->  this server  --TCP 9020-->  Capture

DEPENDENCY-FREE BY DESIGN. MCP over stdio is newline-delimited JSON-RPC 2.0,
which the standard library covers, so there is nothing to pip install on a
machine whose main job is running EDA tools.

USAGE
    python bridge/cadence_mcp.py                 # read-only (default)
    python bridge/cadence_mcp.py --allow-write   # enables mutation tools

Register with Claude Code:
    claude mcp add cadence -- python C:/path/to/bridge/cadence_mcp.py

PREREQUISITE — Capture must be running with the server started:
    package require capCommServer
    ::capCommServer::StartServer
(or deploy tcl/capAutoLoad/capBridgeServerInit.tcl to start it automatically,
loopback-only, on every launch.)

WRITE TOOLS ARE OFF BY DEFAULT. An agent that can silently alter a schematic
is a materially different risk from one that can only read it, so mutation is
opt-in per invocation rather than a runtime argument the model can set.
stdout carries protocol traffic ONLY; all diagnostics go to stderr.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from typing import Any, Callable

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))

from bridge.capture_bridge import (  # noqa: E402
    CaptureBridge,
    CaptureBridgeError,
    parse_tcl_list,
)
from bridge.allegro.allegro_client import (  # noqa: E402
    AllegroBridge,
    AllegroBridgeError,
)
from bridge.router_tools import (  # noqa: E402
    ROUTER_READ_TOOLS,
    ROUTER_WRITE_TOOLS,
)

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "cadence-capture", "version": "0.1.0"}

QUERY_TCL = (
    __import__("pathlib").Path(__file__).resolve().parent / "tcl" / "capBridgeQuery.tcl"
)
QUERY_IL = (
    __import__("pathlib").Path(__file__).resolve().parent / "allegro" / "allegroQuery.il"
)


def log(msg: str) -> None:
    """Diagnostics to stderr. stdout is reserved for JSON-RPC."""
    print(f"[cadence-mcp] {msg}", file=sys.stderr, flush=True)


class Session:
    """Lazily-connected bridge that re-sources the query layer as needed.

    Capture may be restarted independently of this process, so the connection
    is established on demand and torn down on error rather than held open and
    assumed healthy.
    """

    def __init__(self) -> None:
        self._cap: CaptureBridge | None = None

    def get(self) -> CaptureBridge:
        if self._cap is None:
            cap = CaptureBridge(timeout=120)
            cap.ping()
            if QUERY_TCL.exists():
                cap.source_file(str(QUERY_TCL).replace("\\", "/"))
            self._cap = cap
        return self._cap

    def reset(self) -> None:
        if self._cap is not None:
            try:
                self._cap.close()
            except Exception:
                pass
        self._cap = None


SESSION = Session()


# --------------------------------------------------------------------------
# Tool implementations. Each returns a plain string; the caller wraps it.
# --------------------------------------------------------------------------

def t_status(_: dict) -> str:
    cap = SESSION.get()
    lines = [
        f"tcl version   : {cap.tcl_version()}",
        f"Dbo* commands : {cap.dbo_command_count()}",
        f"active design : {cap.has_active_design()}",
    ]
    try:
        info = parse_tcl_list(cap.call("::capBridge::designInfo"))
        if info and info[0] == "OK":
            lines += [
                f"design        : {info[1]}",
                f"schematics    : {info[2]}",
                f"pages         : {info[3]}",
                f"parts         : {info[4]}",
            ]
    except CaptureBridgeError as exc:
        lines.append(f"designInfo    : {exc}")
    return "\n".join(lines)


def t_parts(args: dict) -> str:
    parts = SESSION.get().parts()
    page = args.get("page")
    if page:
        parts = [p for p in parts if p["page"] == page]
    if not parts:
        return "No parts matched."
    hdr = f"{'REFDES':8} {'PAGE':14} {'VALUE':14} {'FOOTPRINT':22} PART NUMBER"
    rows = [
        f"{p['refdes']:8} {p['page']:14} {p['value']:14} {p['footprint']:22} {p['part_number']}"
        for p in parts
    ]
    return f"{len(parts)} parts\n\n" + hdr + "\n" + "\n".join(rows)


def t_nets(_: dict) -> str:
    nets = _flat_nets(lambda cap: cap.nets())
    rows = "\n".join(f"{n['net']:16} {n['pin_count']:>3} pins" for n in nets)
    orphans = [n["net"] for n in nets if n["pin_count"] == 0]
    single = [n["net"] for n in nets if n["pin_count"] == 1]
    out = f"{len(nets)} nets\n\n{rows}"
    if orphans:
        out += f"\n\nORPHANED (0 pins): {', '.join(orphans)}"
    if single:
        out += f"\nSINGLE-NODE (1 pin): {', '.join(single)}"
    return out


def t_connectivity(args: dict) -> str:
    conns = _flat_nets(lambda cap: cap.connectivity())
    want = args.get("net")
    if want:
        conns = [c for c in conns if c["net"] == want]
        if not conns:
            return f"No net named {want!r}."
    rows = []
    for c in sorted(conns, key=lambda x: -int(x["pin_count"])):
        refs = ", ".join(sorted(set(c["refdes"])))
        rows.append(f"{c['net']:16} {c['pin_count']:>3} pins   {refs}")
    return f"{len(conns)} nets\n\n" + "\n".join(rows)


def t_part_properties(args: dict) -> str:
    refdes = args["refdes"]
    raw = SESSION.get().call("::capBridge::partProps", [refdes])
    els = parse_tcl_list(raw)
    if els and els[0] == "ERROR":
        return f"ERROR: {' '.join(els[1:])}"
    rows = []
    for r in els[1:]:
        f = parse_tcl_list(r)
        value = f[1] if len(f) > 1 else ""
        rows.append(f"  {f[0]:24} = {value!r}")
    return f"Properties of {refdes}:\n" + "\n".join(rows)


def t_hanging_wires(_: dict) -> str:
    els = parse_tcl_list(SESSION.get().call("::capBridge::hangingWires"))
    if els and els[0] == "ERROR":
        return f"ERROR: {' '.join(els[1:])}"
    rows = [parse_tcl_list(r) for r in els[1:]]
    if not rows:
        return "No hanging wire endpoints found."
    out = [f"{len(rows)} hanging wire endpoint(s):", ""]
    for r in rows:
        # Capture schematic coordinates are internal units, conventionally
        # 1/100 inch. Shown both ways; treat the inch figure as indicative.
        try:
            inches = f"  (~{int(r[1])/100:.2f}in, {int(r[2])/100:.2f}in)"
        except ValueError:
            inches = ""
        out.append(f"  page={r[0]:14} x={r[1]:>6} y={r[2]:>6}  {r[3]}{inches}")
    out.append(
        "\nA wire whose BOTH endpoints appear here, a unit or two apart, is a "
        "stray fragment — the usual cause of an orphaned (0-pin) auto-named net."
    )
    return "\n".join(out)


def t_run_workflow(args: dict) -> str:
    name = args["workflow"]
    cap = SESSION.get()
    lines = cap.run_workflow(name)
    t = cap.triage(lines)
    head = f"{name}: {len(t['errors'])} ERROR, {len(t['warnings'])} WARN"
    note = ""
    if name == "bomScrubber":
        note = (
            "\n(note: bomScrubber emits a table rather than ERROR/WARN prefixes, "
            "so the counts above under-report it; read the full output.)"
        )
    return head + note + "\n\n" + "\n".join(lines)


def t_set_part_property(args: dict) -> str:
    els = parse_tcl_list(
        SESSION.get().call(
            "::capBridge::setPartProp",
            [args["refdes"], args["property"], args["value"]],
        )
    )
    if els and els[0] == "ERROR":
        return f"ERROR: {' '.join(els[1:])}"
    # OK refdes prop old new
    return (
        f"Set {els[1]}.{els[2]}\n"
        f"  was : {els[3]!r}\n"
        f"  now : {els[4]!r}\n"
        f"Not yet saved — call capture_save_design to persist."
    )


def t_save_design(_: dict) -> str:
    els = parse_tcl_list(SESSION.get().call("::capBridge::saveDesign"))
    if els and els[0] == "ERROR":
        return f"ERROR: {' '.join(els[1:])}"
    return f"Saved design {els[2] if len(els) > 2 else ''}."


def _clean_guest_path(raw: str) -> str:
    return (raw or "").strip().strip('"').replace("\\", "/")


_LAST_OPEN_PATH = ""


def _flat_nets(query):
    """Run a flat-net query, then restore the active design if Capture dropped it.

    Computing flat nets switches Capture's active design away (observed on
    17.4 for both project and projectless designs); the query itself completes.

    A query with no active design, or one that returns nothing for a design
    that has parts, is reported as an error: "0 nets" looks like a result.
    """
    cap = SESSION.get()
    info = _design_info(cap)
    name = info[1] if info and len(info) > 1 else ""
    if not name:
        raise CaptureBridgeError(
            "Capture has no active design, so flat nets cannot be read. Open the "
            "project with capture_open_design (the .opj path) and retry.")
    try:
        result = query(cap)
    finally:
        if _LAST_OPEN_PATH.lower().endswith(".opj") and _active_design_name(cap) != name:
            try:
                cap.call("::capBridge::openDesign", [_LAST_OPEN_PATH])
            except CaptureBridgeError:
                pass
    parts = int(info[4]) if len(info) > 4 and info[4].isdigit() else 0
    if not result and parts:
        raise CaptureBridgeError(
            f"Flat-net query returned no nets for design {name!r} ({parts} parts). "
            "Capture reports empty flat nets when the design was opened projectless "
            "(.dsn without its .opj) or has been unloaded; re-open the .opj with "
            "capture_open_design and retry.")
    return result


def t_capture_open(args: dict) -> str:
    path = _clean_guest_path(args.get("path", ""))
    if not path:
        return "ERROR: path is required"
    if not os.path.isfile(path):
        return f"ERROR: file not found: {path}"
    # capFileOpen on a .dsn that has no project opens it projectless: flat-net
    # queries then return nothing or unload the design. Prefer the sibling .opj.
    projectless = False
    if path.lower().endswith(".dsn"):
        opj = path[:-4] + ".opj"
        if os.path.isfile(opj):
            path = opj
        else:
            projectless = True
    # A .dsn opened without its .opj raises a modal "Select Project Type"
    # box that stops the Communication Server until it is dismissed.
    cap = SESSION.get()
    global _LAST_OPEN_PATH
    _LAST_OPEN_PATH = path
    before = _active_design_name(cap)
    _run_session_script(_CAPTURE_CANCEL_TRIGGER)
    els = parse_tcl_list(cap.call("::capBridge::openDesign", [path]))
    if not els or els[0] not in ("OK", "PENDING"):
        return f"ERROR: {' '.join(els) if els else 'no reply'}"
    rc = els[3] if len(els) > 3 else ""
    name = els[2]
    if els[0] == "PENDING":
        # capFileOpen reports a failure code while the load continues in the
        # background; wait for the active design to switch.
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            time.sleep(2)
            name = _active_design_name(cap)
            if name and name != before:
                break
        else:
            if name and name == els[2]:
                # Already open and active: capFileOpen has nothing to switch.
                rc = "1"
            else:
                return (f"ERROR: capFileOpen returned {rc!r} for {path} and the active "
                        f"design is still {name!r}")
    info = parse_tcl_list(cap.call("::capBridge::designInfo"))
    note = "" if rc == "1" else f"\nnote: capFileOpen returned {rc!r}; open confirmed by the active design switching"
    if projectless:
        note += ("\nwarning: no .opj next to this .dsn, so Capture opened it projectless. "
                 "Flat-net tools (capture_list_nets, capture_connectivity, capture_pin_nets) "
                 "return empty or unload the design in this state; open the .opj instead.")
    if info and info[0] == "OK":
        return (
            f"Opened {path}\n"
            f"Active design: {info[1]}  "
            f"(schematics={info[2]}, pages={info[3]}, parts={info[4]}){note}"
        )
    return f"Opened {path}\nActive design: {name}{note}"


def _design_info(cap: CaptureBridge) -> list[str]:
    try:
        info = parse_tcl_list(cap.call("::capBridge::designInfo"))
    except CaptureBridgeError:
        return []
    return info if info and info[0] == "OK" else []


def _active_design_name(cap: CaptureBridge) -> str:
    info = _design_info(cap)
    return info[1] if len(info) > 1 else ""


# --------------------------------------------------------------------------
# Allegro PCB Editor — separate bridge, separate lifecycle.
#
# Capture and Allegro are independent processes; either can be closed or
# restarted without the other. Each session connects lazily and resets on
# error rather than being held open and assumed healthy.
# --------------------------------------------------------------------------

class AllegroSession:
    def __init__(self) -> None:
        self._a: AllegroBridge | None = None

    def get(self) -> AllegroBridge:
        if self._a is None:
            a = AllegroBridge(timeout=120)
            a.ping()
            if QUERY_IL.exists():
                a.send('load("{}")'.format(str(QUERY_IL).replace("\\", "/")))
            self._a = a
        return self._a

    def reset(self) -> None:
        if self._a is not None:
            try:
                self._a.close()
            except Exception:
                pass
        self._a = None


ALLEGRO = AllegroSession()

#: Delimiters used by allegroQuery.il — neither character appears in Allegro
#: constraint names, layer names or refdes, so no escaping is needed.
_FS, _RS = "^", "|"


def _arecords(expr: str) -> list[list[str]]:
    """Run an Allegro query and split its delimited response into records."""
    raw = ALLEGRO.get().send(expr).strip('"')
    if raw.startswith("ERROR"):
        raise AllegroBridgeError(raw.replace(_FS, " "))
    if not raw:
        return []
    return [r.split(_FS) for r in raw.split(_RS)]


def _pad(row: list[str], n: int) -> list[str]:
    return row + [""] * (n - len(row))


def t_allegro_status(_: dict) -> str:
    recs = _arecords("aqBoard()")
    if not recs:
        return "No active board."
    f = _pad(recs[0], 7)
    labels = ("board", "active DRCs", "waived DRCs", "placed symbols",
              "symbol defs", "padstacks", "nets")
    lines = [f"{k:15}: {v}" for k, v in zip(labels, f)]
    a = ALLEGRO.get()
    try:
        units = a.send("axlDBGetDesignUnits()").strip('"')
        conductors = [r[0] for r in _arecords("aqStackup()") if r[1:2] == ["CONDUCTOR"]]
        lines.append(f"{'units':15}: {units}")
        lines.append(f"{'conductor layers':15}: {len(conductors)} ({', '.join(conductors)})")
        o = _arecords("aqOutline()")
        if o:
            p = _pad(o[0], 7)
            w = float(p[5]) - float(p[3])
            h = float(p[6]) - float(p[4])
            lines.append(
                f"{'outline extent':15}: ({p[3]},{p[4]}) - ({p[5]},{p[6]})  "
                f"= {w:.2f} x {h:.2f} {units.split()[0].strip('(\"')}  [{p[0]}, {p[2]} segments]")
        for label, expr in (("diff pairs", "length(axlDBGetDesign()->diffpair)"),
                            ("match groups", "length(axlDBGetDesign()->matchgroup)"),
                            ("net classes", "length(axlDBGetDesign()->netclass)")):
            lines.append(f"{label:15}: {a.send(expr).strip('\"')}")
    except AllegroBridgeError as exc:
        lines.append(f"detail         : {exc}")
    return "\n".join(lines)


def t_allegro_drcs(args: dict) -> str:
    recs = _arecords("aqDrcs()")
    if not recs:
        return "No DRC violations."
    # Dedup on (constraint, location): a DRC marks EACH participating figure,
    # so one physical problem appears once per figure (max 2).
    seen: set = set()
    uniq: list[list[str]] = []
    by_name: dict[str, int] = {}
    for r in recs:
        p = _pad(r, 7)
        by_name[p[1]] = by_name.get(p[1], 0) + 1
        key = (p[1], p[5], p[6])
        if key not in seen:
            seen.add(key)
            uniq.append(p)
    out = [f"{len(recs)} DRC records, {len(uniq)} distinct locations", "", "BY CONSTRAINT:"]
    out += [f"  {v:5}  {k}" for k, v in sorted(by_name.items(), key=lambda kv: -kv[1])]
    if args.get("detail"):
        out += ["", "DETAIL (deduplicated):"]
        out += [f"  {r[1]:32} exp {r[3]:>10}  act {r[4]:>10}  @ ({r[5]},{r[6]})"
                for r in uniq[:200]]
    return "\n".join(out)


def t_allegro_symbols(_: dict) -> str:
    recs = _arecords("aqSymbols()")
    if not recs:
        return "No placed symbols."
    out = [f"{len(recs)} placed symbols", "",
           f"{'REFDES':10} {'SYMBOL':30} {'X':>10} {'Y':>10} LAYER"]
    for r in recs:
        p = _pad(r, 6)
        out.append(f"{p[0] or '(none)':10} {p[1]:30} {p[2]:>10} {p[3]:>10} {p[4]}")
    return "\n".join(out)


def t_allegro_nets(_: dict) -> str:
    recs = _arecords("aqNets()")
    if not recs:
        return "No nets."
    rows = []
    for r in recs:
        p = _pad(r, 4)
        rows.append((p[0], _int(p[1]), _int(p[2]), p[3]))
    rows.sort(key=lambda x: -x[1])
    out = [f"{len(rows)} nets", ""]
    out += [f"  {n:26} {c:>4} pins" + (f"  ({u} unconnected)" if u else "") for n, c, u, _ in rows]
    orphan = [n for n, c, _, _ in rows if c == 0]
    single = [n for n, c, _, _ in rows if c == 1]
    if orphan:
        out += ["", "ORPHANED (0 pins): " + ", ".join(orphan)]
    if single:
        out += ["SINGLE-NODE (1 pin): " + ", ".join(single)]
    return "\n".join(out)


def _int(text: str) -> int:
    try:
        return int(float(text))
    except ValueError:
        return 0


def _mm(text: str) -> tuple[float, str]:
    """Convert a value like '1.200000 mil' to millimetres."""
    m = re.fullmatch(r"\s*([-+0-9.eE]+)\s*([A-Za-z]+)?\s*", text or "")
    if not m:
        raise ValueError(f"unparseable thickness {text!r}")
    unit = (m.group(2) or "").lower()
    factor = {"mil": 0.0254, "mils": 0.0254, "mm": 1.0, "um": 0.001,
              "inch": 25.4, "in": 25.4, "cm": 10.0, "m": 1000.0}
    if unit not in factor:
        raise ValueError(f"unknown unit in {text!r}")
    return float(m.group(1)) * factor[unit], unit


def t_allegro_stackup(_: dict) -> str:
    recs = _arecords("aqStackup()")
    if not recs:
        return "No cross-section defined."
    out = [f"{'#':>2}  {'LAYER':10} {'TYPE':12} {'MATERIAL':10} {'THICKNESS':>28} {'Er':>6} {'LOSS TAN':>9}",
           "-" * 84]
    copper = dielectric = 0.0
    ncond = 0
    for i, r in enumerate(recs, 1):
        p = _pad(r, 6)
        try:
            mm, unit = _mm(p[3])
        except ValueError as exc:
            out.append(f"{i:>2}  {p[0] or '(none)':10} {p[1]:12} {p[2]:10} {p[3]:>28}   {exc}")
            continue
        shown = f"{mm:.4f} mm ({p[3].split()[0]} {unit})"
        if p[1] == "CONDUCTOR":
            copper += mm
            ncond += 1
        elif p[1] == "DIELECTRIC":
            dielectric += mm
        out.append(f"{i:>2}  {p[0] or '(none)':10} {p[1]:12} {p[2]:10} {shown:>28} {p[4]:>6} {p[5]:>9}")
    total = copper + dielectric
    out += ["-" * 84,
            f"Conductor layers : {ncond}",
            f"Copper total     : {copper:.4f} mm ({copper / 0.0254:.2f} mil)",
            f"Dielectric total : {dielectric:.4f} mm ({dielectric / 0.0254:.2f} mil)",
            f"Stackup total    : {total:.4f} mm ({total / 0.0254:.2f} mil)",
            "",
            "Total is the sum of the layers defined in the cross-section; "
            "it excludes solder mask, plating and surface finish."]
    return "\n".join(out)


def _fmt_val(text: str) -> str:
    text = text.strip()
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1]
    text = text.strip('"')
    try:
        return f"{float(text):g}"
    except ValueError:
        return text


def t_allegro_constraints(args: dict) -> str:
    want = (args.get("kind") or "").upper()
    recs = _arecords("aqConstraints()")
    if not recs:
        return "No constraint sets."
    kinds_seen = sorted({r[0] for r in recs})
    out = [f"Constraint sets: {', '.join(kinds_seen)}"]
    for kind in kinds_seen:
        if want and kind != want:
            continue
        krecs = [r for r in recs if r[0] == kind]
        csets = sorted({r[1] for r in krecs})
        out += ["", f"[{kind}] sets: {', '.join(csets)}"]
        if kind == "VIA":
            continue
        for cset in csets:
            layers = sorted({r[2] for r in krecs if r[1] == cset})
            out.append(f"  {cset}  (layers: {', '.join(layers)})")
            names = []
            for r in krecs:
                if r[1] == cset and r[3] not in names:
                    names.append(r[3])
            for name in names:
                vals = {r[2]: _fmt_val(_pad(r, 5)[4]) for r in krecs if r[1] == cset and r[3] == name}
                distinct = sorted(set(vals.values()))
                if len(distinct) == 1:
                    out.append(f"    {name:28} {distinct[0]}")
                else:
                    per = ", ".join(f"{ly}={vals[ly]}" for ly in layers)
                    out.append(f"    {name:28} {per}")
    out += ["", "Values are in design units (lengths typically mil); 0 for a max "
            "means no limit. A value identical on all layers is printed once."]
    return "\n".join(out)


def t_allegro_drc_refresh(args: dict) -> str:
    a = ALLEGRO.get()
    count = a.send("axlDRCUpdate(t)").strip('"')
    a.send("axlDBTransactionCommit(axlDBTransactionStart())")
    return f"axlDRCUpdate(t) returned {count}\n\n" + t_allegro_drcs(args)


def t_allegro_connectivity_audit(_: dict) -> str:
    recs = _arecords("aqNets()")
    if not recs:
        return "No nets."
    rows = [_pad(r, 4) for r in recs]
    out = [f"{len(rows)} nets"]
    unconn = [(r[0], _int(r[1]), _int(r[2])) for r in rows if _int(r[2]) > 0]
    out += ["", f"Nets with unconnected pins: {len(unconn)}",
            "  total unconnected pins: " + str(sum(u for _, _, u in unconn))]
    out += [f"  {n:26} {c:>4} pins  {u} unconnected" for n, c, u in sorted(unconn, key=lambda x: -x[2])[:100]]
    orphans = [r[0] for r in rows if _int(r[1]) == 0]
    single = [r[0] for r in rows if _int(r[1]) == 1]
    out += ["", f"0-pin nets: {len(orphans)}" + (": " + ", ".join(orphans[:50]) if orphans else ""),
            f"1-pin nets: {len(single)}" + (": " + ", ".join(single[:50]) if single else "")]
    inherited = [(r[0], r[3]) for r in rows if r[3] and r[3] != r[0]]
    out += ["", f"Nets whose rules come from a wider xnet: {len(inherited)}"]
    out += [f"  {n:26} -> {x}" for n, x in inherited[:100]]
    lonely = ALLEGRO.get().send("length(axlDBGetLonelyBranches())").strip('"')
    out += ["", f"Standalone branches (copper attached to no net): {lonely}",
            "", "This reads connectivity and copper attachment only; it does not "
            "detect traces that stop short or duplicate copper."]
    return "\n".join(out)


def t_allegro_net_classes(_: dict) -> str:
    recs = _arecords("aqNetClasses()")
    if not recs:
        return "No net classes defined."
    out = [f"{len(recs)} net classes", ""]
    for r in recs:
        p = _pad(r, 3)
        members = [m for m in p[2].split(",") if m]
        out.append(f"  {p[0]:20} domain={p[1] or '?':10} members={len(members)}: {', '.join(members[:40])}")
    return "\n".join(out)


def t_capture_pin_nets(args: dict) -> str:
    nets = _flat_nets(lambda cap: cap.pin_nets())
    want = args.get("net")
    if want:
        if want not in nets:
            return f"No net named {want!r}."
        nets = {want: nets[want]}
    rows = "\n".join(f"{n:16} {len(p):>3} pins  {', '.join(p)}" for n, p in nets.items())
    out = f"{len(nets)} nets\n\n{rows}"
    blank = sorted({p.split(".", 1)[0] for pins in nets.values() for p in pins if ".name:" in p})
    if blank:
        out += (
            f"\n\nPins with NO pin number in the library part (shown as name:<pin name>): "
            f"{', '.join(blank)}. The PCB netlist gives these pins the padstack name "
            "instead of a number; set the pin numbers in the library part."
        )
    return out


def t_capture_export_csv(args: dict) -> str:
    path = _clean_guest_path(args.get("path", ""))
    norm = path.lower()
    if not norm.startswith("c:/pcb/") or not norm.endswith(".csv"):
        return "ERROR: path must be a .csv file under C:/PCB/"
    what = args.get("what", "parts")
    cap = SESSION.get()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if what == "nets":
        header = ["net", "pin_count", "refdes"]
        data = [[c["net"], _int(str(c["pin_count"])), " ".join(sorted(set(c["refdes"])))]
                for c in _flat_nets(lambda c: c.connectivity())]
    elif what == "parts":
        header = ["refdes", "page", "value", "footprint", "part_number"]
        data = [[p["refdes"], p["page"], p["value"], p["footprint"], p["part_number"]]
                for p in cap.parts()]
    else:
        return "ERROR: what must be 'parts' or 'nets'"
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(data)
    return f"Wrote {len(data)} rows to {path}"


def t_allegro_eval(args: dict) -> str:
    return ALLEGRO.get().send(args["expression"])


_ALLEGRO_CONFIRM_TRIGGER = "C:/CadenceMcp/guest_allegro_confirm_trigger.ps1"
_CAPTURE_CANCEL_TRIGGER = "C:/CadenceMcp/guest_capture_cancel_trigger.ps1"
_POWERSHELL = os.path.join(
    os.environ.get("SystemRoot", "C:/Windows"),
    "System32", "WindowsPowerShell", "v1.0", "powershell.exe",
)


def _run_session_script(path: str, wait: bool = False, extra: list[str] | None = None) -> str:
    """Run a guest PowerShell helper inside the interactive desktop session.

    The MCP process itself runs in a non-interactive SSH session (session 0),
    where windows of the desktop session are not visible; the helpers
    re-register themselves as a logon-type task to reach that desktop.
    """
    if not os.path.isfile(path):
        return ""
    cmd = [_POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
           "-WindowStyle", "Hidden", "-File", path] + list(extra or [])
    try:
        if wait:
            cp = subprocess.run(cmd, capture_output=True, text=True, timeout=90,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return (cp.stdout or "").strip()
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def _arm_allegro_dialog_confirm() -> None:
    """Run the session-1 dialog watcher before opening a board.

    axlOpenDesign on an older-release .brd blocks on a Qt confirmation dialog
    ("The design created using release ... will be updated..."). The watcher
    brings that dialog to the front and sends Enter; it exits if no dialog
    appears within its timeout.
    """
    _run_session_script(_ALLEGRO_CONFIRM_TRIGGER)


def t_capture_dismiss_dialog(_: dict) -> str:
    out = _run_session_script(_CAPTURE_CANCEL_TRIGGER, wait=True)
    if not out:
        return ("ERROR: dialog helper did not report; check "
                "C:/CadenceMcp/guest_capture_cancel_trigger.ps1 on the guest")
    return out


def t_allegro_open(args: dict) -> str:
    path = _clean_guest_path(args.get("path", ""))
    if not path:
        return "ERROR: path is required"
    if not path.lower().endswith(".brd"):
        return "ERROR: expected a .brd board file"
    if '"' in path:
        return "ERROR: path contains a double quote"
    if not os.path.isfile(path):
        return f"ERROR: file not found: {path}"
    _arm_allegro_dialog_confirm()
    a = ALLEGRO.get()
    # axlOpenDesign silently returns nil while a GUI command or form is active.
    if a.send("axlOKToProceed()").strip('"') in ("", "nil"):
        a.send('axlShell("cancel")')
    expr = f'axlOpenDesign(?design "{path}" ?mode "wf")'
    try:
        reply = a.send(expr)
    except (AllegroBridgeError, OSError) as exc:
        raise AllegroBridgeError(
            f"axlOpenDesign did not return ({exc}); a modal dialog may be blocking Allegro"
        ) from exc
    if reply.strip() in ("", "nil"):
        return f"ERROR: axlOpenDesign returned {reply!r} for {path}"
    return f"Opened {path}\n\n" + t_allegro_status({})


# --------------------------------------------------------------------------
# Allegro: constraint writes, save, placement audit, fabrication output
# --------------------------------------------------------------------------

_CNS_KINDS = {"physical": "PHYSICAL", "spacing": "SPACING", "same_net": "SAME_NET"}
_CNS_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CNS_SET = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\- ]*$")
_NET_NAME = re.compile(r"^[^\"\\^|;()\r\n]+$")
_FAB_ROOT = "C:/PCB"


def _cns_set_name(value: str) -> str:
    if not _CNS_SET.match(value):
        raise AllegroBridgeError(f"invalid constraint set name {value!r}")
    return value


def _cns_value(value: str) -> str:
    """Render a JSON scalar as a SKILL literal; text values may not carry quotes."""
    text = str(value)
    try:
        return repr(float(text))
    except ValueError:
        if '"' in text or "\\" in text or "\n" in text:
            raise AllegroBridgeError(f"value may not contain quotes, backslashes or newlines: {text!r}")
        return f'"{text}"'


def _same(left: str, right: str) -> bool:
    try:
        return abs(float(left) - float(right)) < 1e-6
    except ValueError:
        return left.strip().lower() == right.strip().lower()


def _ax(expr: str) -> str:
    return ALLEGRO.get().send(expr).strip().strip('"')


def t_allegro_set_constraint(args: dict) -> str:
    kind = str(args["kind"]).lower()
    if kind not in _CNS_KINDS:
        return f"ERROR: kind must be one of {sorted(_CNS_KINDS)}"
    cset = _cns_set_name(args["cset"])
    name = str(args["name"])
    if not _CNS_NAME.match(name):
        return f"ERROR: invalid constraint name {name!r}"
    value = _cns_value(args["value"])
    layer = args.get("layer") or ""
    if layer and not _CNS_SET.match(layer):
        return f"ERROR: invalid layer {layer!r}"
    try:
        recs = _arecords(f'aqCnsSet("{_CNS_KINDS[kind]}" "{cset}" "{layer}" \'{name} {value})')
    except AllegroBridgeError as exc:
        return f"ERROR: {exc}"
    lines = []
    for row in recs:
        ly, nm, old, new, ok = _pad(row, 5)
        state = "ok" if _same(new, str(args["value"])) else "NOT APPLIED"
        lines.append(f"{ly:10} {nm:28} {old or '-':>10} -> {new or '-':<10} [{state}]")
    lines.append("In memory only — call allegro_save_board to persist.")
    return "\n".join(lines)


def t_allegro_create_constraint_set(args: dict) -> str:
    kind = str(args["kind"]).lower()
    if kind not in _CNS_KINDS:
        return f"ERROR: kind must be one of {sorted(_CNS_KINDS)}"
    name = _cns_set_name(args["name"])
    source = _cns_set_name(args.get("from") or "DEFAULT")
    kind_word = {"physical": "physical", "spacing": "spacing"}.get(kind, "same_net")
    try:
        made = _ax(f"axlCNSCreate('{kind_word} \"{name}\" \"{source}\")")
        listed = name in re.findall(r'"([^"]*)"', _ax(f"axlCnsList('{kind_word})"))
    except AllegroBridgeError as exc:
        return f"ERROR: {exc}"
    if made in ("", "nil"):
        return f"ERROR: axlCNSCreate returned {made!r} for {kind} set {name!r} (listed: {listed})"
    return f"Created {kind} constraint set {name!r} from {source!r}: {made}; listed: {listed}"


def t_allegro_assign_constraint_set(args: dict) -> str:
    net = str(args["net"])
    if not _NET_NAME.match(net):
        return f"ERROR: invalid net name {net!r}"
    kind = str(args["kind"]).lower()
    if kind not in _CNS_KINDS:
        return f"ERROR: kind must be one of {sorted(_CNS_KINDS)}"
    cset = _cns_set_name(args["cset"])
    try:
        reply = _arecords(f'aqNetAssign("{net}" "{_CNS_KINDS[kind]}" "{cset}")')
    except AllegroBridgeError as exc:
        return f"ERROR: {exc}"
    if reply and reply[0][0] == "ERROR":
        return f"ERROR: {' '.join(reply[0][1:])}"
    return f"Assigned {kind} constraint set {cset!r} to net {net!r} (property {reply[0][0]}). In memory only — call allegro_save_board."


def t_allegro_save_board(_: dict) -> str:
    if _ax("axlOKToProceed()") in ("", "nil"):
        return "ERROR: an Allegro command is active; clear it before saving"
    drawing = _ax("axlGetDrawingName()")
    if not drawing.lower().endswith(".brd"):
        return f"ERROR: cannot determine the board path (axlGetDrawingName -> {drawing!r})"
    # Without ?design, axlSaveDesign writes <working dir>/<name>.brd, not the opened file.
    reply = _ax(f'axlSaveDesign(?design "{drawing}" ?noConfirm t)')
    if reply in ("", "nil"):
        return f"ERROR: axlSaveDesign returned {reply!r} for {drawing}"
    return f"Saved board to {drawing}"


def t_allegro_layout_audit(_: dict) -> str:
    recs = _arecords("aqLayout()")
    summary = _pad(recs[0], 9) if recs else []
    if not summary or summary[0] != "SUMMARY":
        return "ERROR: layout audit returned no summary"
    syms, outside, origin, overlaps, symbox, layer, outline = summary[1:8]
    lines = [
        f"packaged symbols : {syms}",
        f"outline layer    : {layer}",
        f"outline bbox     : {outline}",
        f"symbol bbox      : {symbox}",
        f"outside outline  : {outside}",
        f"at (0,0)         : {origin}",
        f"overlapping pairs: {overlaps}",
        "",
        "Bounding-box candidates only; confirm each against the real board outline",
        "and courtyard before acting. A symbol over a cut corner is reported OUT.",
        "",
    ]
    for row in recs[1:]:
        row = _pad(row, 5)
        if row[0] == "OUT":
            lines.append(f"OUT      {row[1]}")
        elif row[0] == "ORIGIN":
            lines.append(f"ORIGIN   {row[1]}")
        elif row[0] == "OVERLAP":
            lines.append(f"OVERLAP  {row[1]} x {row[2]}  by {row[3]} x {row[4]}")
    if int(outside) > 60:
        lines.append(f"... {int(outside) - 60} more OUT records not listed")
    if int(overlaps) > 80:
        lines.append(f"... {int(overlaps) - 80} more OVERLAP records not listed")
    return "\n".join(lines)


_NC_PARAM = """INTEGER-PLACES         2
DECIMAL-PLACES         5
X-OFFSET               0.000000
Y-OFFSET               0.000000
FEEDRATE               1
COORDINATES            ABSOLUTE
OUTPUT-UNITS           ENGLISH
TOOL-ORDER             INCREASING
REPEAT-CODES           YES
SUPPRESS-LEAD-ZEROES   NO
SUPPRESS-TRAIL-ZEROES  NO
SUPPRESS-EQUAL         NO
TOOL-SELECT            YES
OPTIMIZE_DRILLING      NO
ENHANCED_EXCELLON      YES
HEADER                 none
LEADER                 12
CODE                   ASCII
SEPARATE               NO
SEPARATE-ROUTING       NO
DRILLING               LAYER-PAIR
BACKDRILL              NO
CAVITY                 NO
COUNTER                NO
TOLERANCE_DRILL        NO
TOLERANCE_TRAVEL       NO
TOOL_SIZE              NO
ROTATION               NO
NON_STANDARD           NO
TOTAL_DRILL            NO
SEPARATE_SLOT          NO
SUPPRESS_TOLERANCE     NO
SUPPRESS_TOOLSIZE      NO
SUPPRESS_ROTATION      NO
"""
_FAB_SUFFIXES = (".art", ".drl", "photoplot.log", "ncdrill.log")


def _fab_files(cwd: str, since: float) -> list[str]:
    found = []
    for name in os.listdir(cwd):
        lower = name.lower()
        if lower.endswith(_FAB_SUFFIXES) and os.path.getmtime(os.path.join(cwd, name)) >= since:
            found.append(name)
    return sorted(found)


def t_allegro_export_fabrication(args: dict) -> str:
    out = _clean_guest_path(args.get("output_dir", ""))
    if not out:
        return "ERROR: output_dir is required"
    norm = os.path.normpath(out).replace("\\", "/")
    if not norm.lower().startswith(_FAB_ROOT.lower() + "/"):
        return f"ERROR: output_dir must be under {_FAB_ROOT}/"
    if '"' in norm:
        return "ERROR: output_dir contains a double quote"
    try:
        a = ALLEGRO.get()
        if _ax("axlOKToProceed()") in ("", "nil"):
            a.send('axlShell("cancel")')
        cwd = _ax("getWorkingDir()").strip('"')
        start = time.time() - 2
        nc_param = os.path.join(cwd, "nc_param.txt")
        if os.path.isfile(nc_param):
            os.replace(nc_param, nc_param + ".orig")
        with open(nc_param, "w", encoding="ascii", newline="\n") as fh:
            fh.write(_NC_PARAM)
        _arm_allegro_dialog_confirm()
        a.send('axlShell("artwork")')
        a.send('axlShell("setwindow form.film_control")')
        a.send('axlShell("FORM film_control select_all YES")')
        a.send('axlShell("FORM film_control create")')
        a.send('axlShell("FORM film_control cancel")')
        a.send('axlShell("nctape_full")')
        a.send('axlShell("setwindow form.nc_drill")')
        _arm_allegro_dialog_confirm()
        a.send('axlShell("FORM nc_drill execute")')
        a.send('axlShell("FORM nc_drill cancel")')
        produced = _fab_files(cwd, start)
        if not produced:
            return f"ERROR: no artwork or drill files appeared in {cwd}"
        os.makedirs(norm, exist_ok=True)
        moved = []
        for name in produced:
            shutil.move(os.path.join(cwd, name), os.path.join(norm, name))
            moved.append((name, os.path.getsize(os.path.join(norm, name))))
        if os.path.isfile(nc_param):
            shutil.copy(nc_param, os.path.join(norm, "nc_param.txt"))
    except (AllegroBridgeError, OSError) as exc:
        return f"ERROR: {exc}"
    lines = [f"Wrote {len(moved)} files to {norm}:"]
    for name, size in moved:
        lines.append(f"  {size:>8}  {name}")
    lines.append("Gerber: RS-274X .art per film (photoplot.log lists apertures).")
    lines.append("Drill: enhanced Excellon (M48/INCH header, T-code tool table, M30).")
    return "\n".join(lines)


READ_TOOLS: dict[str, tuple[Callable[[dict], str], str, dict]] = {
    "capture_status": (
        t_status,
        "Connection and active-design summary for the running OrCAD Capture session.",
        {"type": "object", "properties": {}},
    ),
    "capture_list_parts": (
        t_parts,
        "List placed parts with refdes, page, value, footprint and part number.",
        {
            "type": "object",
            "properties": {"page": {"type": "string", "description": "Optional page name filter."}},
        },
    ),
    "capture_list_nets": (
        t_nets,
        "List every net with its pin count; flags orphaned and single-node nets.",
        {"type": "object", "properties": {}},
    ),
    "capture_pin_nets": (
        t_capture_pin_nets,
        "Netlist at pin level: net -> REFDES.PIN list. A pin whose library part has no pin "
        "number appears as REFDES.name:<pin name> and is listed in a warning at the end.",
        {
            "type": "object",
            "properties": {"net": {"type": "string", "description": "Optional single net name."}},
        },
    ),
    "capture_connectivity": (
        t_connectivity,
        "Netlist as net -> connected reference designators.",
        {
            "type": "object",
            "properties": {"net": {"type": "string", "description": "Optional single net name."}},
        },
    ),
    "capture_part_properties": (
        t_part_properties,
        "All effective properties of one part. Use this to discover exact property "
        "names before writing — Capture uses spaces, e.g. 'PCB Footprint'.",
        {
            "type": "object",
            "properties": {"refdes": {"type": "string"}},
            "required": ["refdes"],
        },
    ),
    "capture_hanging_wires": (
        t_hanging_wires,
        "Find wire endpoints that connect to nothing. Locates the physical cause "
        "of orphaned (0-pin) nets, which cannot be found by name because "
        "page-level nets are unnamed.",
        {"type": "object", "properties": {}},
    ),
    "allegro_status": (
        t_allegro_status,
        "Summary of the board open in Allegro PCB Editor: name, DRC counts, "
        "symbol/padstack/net counts.",
        {"type": "object", "properties": {}},
    ),
    "allegro_drcs": (
        t_allegro_drcs,
        "DRC violations grouped by constraint. Deduplicates the double-reporting "
        "caused by each violation marking both participating figures. Pass "
        "detail=true for per-violation locations.",
        {"type": "object", "properties": {"detail": {"type": "boolean"}}},
    ),
    "allegro_symbols": (
        t_allegro_symbols,
        "Placed footprint instances with refdes, symbol name and location.",
        {"type": "object", "properties": {}},
    ),
    "allegro_nets": (
        t_allegro_nets,
        "Board nets with pin counts; flags orphaned and single-node nets.",
        {"type": "object", "properties": {}},
    ),
    "allegro_eval": (
        t_allegro_eval,
        "Evaluate a SKILL expression in Allegro. Escape hatch for queries the "
        "typed tools do not cover. Must be a single line.",
        {
            "type": "object",
            "properties": {"expression": {"type": "string"}},
            "required": ["expression"],
        },
    ),
    "allegro_open_board": (
        t_allegro_open,
        "Open a .brd board in the running Allegro PCB Editor session. Replaces the "
        "current board; unsaved edits are discarded without prompting. Accepts an "
        "absolute path. Older-release boards are upgraded (confirmation handled).",
        {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Absolute path to a .brd file."}},
            "required": ["path"],
        },
    ),
    "capture_run_workflow": (
        t_run_workflow,
        "Run a design-audit workflow and return its full report.",
        {
            "type": "object",
            "properties": {
                "workflow": {
                    "type": "string",
                    "enum": list(CaptureBridge.WORKFLOWS),
                }
            },
            "required": ["workflow"],
        },
    ),
    "capture_open_design": (
        t_capture_open,
        "Open a .dsn schematic (or .opj project) in the running Capture session and "
        "make it the active design. Accepts an absolute path. Use before the capture_* "
        "query tools when no design is open yet.",
        {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Absolute path to a .dsn or .opj file."}},
            "required": ["path"],
        },
    ),
    "capture_export_csv": (
        t_capture_export_csv,
        "Write the schematic BOM (what=parts: refdes,page,value,footprint,part number) "
        "or netlist (what=nets: net,pin count,refdes) of the active design to a UTF-8 CSV "
        "under C:/PCB/ on the Cadence host, for cross-tool consistency checks. "
        "Reads the design; writes only the CSV file.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute .csv path under C:/PCB/."},
                "what": {"type": "string", "enum": ["parts", "nets"]},
            },
            "required": ["path"],
        },
    ),
    "capture_dismiss_dialog": (
        t_capture_dismiss_dialog,
        "Cancel a modal message box that blocks the Capture Communication Server "
        "(capture_* tools timing out while Capture is still running). Reports what "
        "was dismissed. Does not touch the design.",
        {"type": "object", "properties": {}},
    ),
    "allegro_stackup": (
        t_allegro_stackup,
        "Layer stackup of the open board (Setup > Cross-section): layer order, "
        "type, material, thickness, dielectric constant and loss tangent, with "
        "copper, dielectric and total thickness in mm and mil.",
        {"type": "object", "properties": {}},
    ),
    "allegro_constraints": (
        t_allegro_constraints,
        "Physical (line width, neck, vias), spacing and same-net constraint sets "
        "with their values on every conductor layer. Optional kind filter: "
        "PHYSICAL, SPACING, SAME_NET or VIA. Values in design units; use "
        "allegro_connectivity_audit to see which nets inherit rules from an xnet.",
        {
            "type": "object",
            "properties": {"kind": {"type": "string", "enum": ["PHYSICAL", "SPACING", "SAME_NET", "VIA"]}},
        },
    ),
    "allegro_drc_refresh": (
        t_allegro_drc_refresh,
        "Re-run the full DRC (axlDRCUpdate, on-line plus batch checks) so the "
        "violation list reflects the current constraints, then report counts "
        "grouped by constraint; detail=true adds per-violation locations. "
        "Constraint edits do not re-trigger DRC by themselves, so call this after "
        "any rule change. Enables on-line DRC if it was off; does not save the board.",
        {"type": "object", "properties": {"detail": {"type": "boolean"}}},
    ),
    "allegro_connectivity_audit": (
        t_allegro_connectivity_audit,
        "Connectivity health of the open board: nets with unconnected pins, "
        "0-pin and 1-pin nets, nets whose rules are inherited from a wider xnet, "
        "and standalone copper branches attached to no net.",
        {"type": "object", "properties": {}},
    ),
    "allegro_net_classes": (
        t_allegro_net_classes,
        "Net classes defined on the board with their domain and member nets.",
        {"type": "object", "properties": {}},
    ),
}

# Tools that change the state of the Cadence session rather than only reading it.
_NOT_READ_ONLY = {"capture_open_design", "allegro_open_board", "allegro_drc_refresh"}

READ_TOOLS["allegro_layout_audit"] = (
    t_allegro_layout_audit,
    "Placement audit of the open board: packaged symbols whose body extent leaves "
    "the design-outline bounding box, symbols placed at (0,0), and pairs of symbols "
    "whose body extents overlap. Bounding-box candidates only; no DRC is run.",
    {"type": "object", "properties": {}},
)
READ_TOOLS.update(ROUTER_READ_TOOLS)

WRITE_TOOLS: dict[str, tuple[Callable[[dict], str], str, dict]] = {
    "capture_set_part_property": (
        t_set_part_property,
        "Set a property on a part. Returns the previous value so the change can be "
        "undone. Does NOT save; call capture_save_design afterwards.",
        {
            "type": "object",
            "properties": {
                "refdes": {"type": "string"},
                "property": {"type": "string", "description": "Exact name, e.g. 'PCB Footprint'."},
                "value": {"type": "string"},
            },
            "required": ["refdes", "property", "value"],
        },
    ),
    "capture_save_design": (
        t_save_design,
        "Persist the active design to disk (every object is marked for save first, "
        "so property edits reach the .DSN). Irreversible — back up the project first. "
        "If several projects are open, only the foreground design is saved.",
        {"type": "object", "properties": {}},
    ),
    "allegro_set_constraint": (
        t_allegro_set_constraint,
        "Set one constraint value of a constraint set on one conductor layer, or on "
        "every conductor layer when layer is omitted. Each record shows the value "
        "before the write and the value read back afterwards. Does NOT save; call "
        "allegro_save_board. Constraint names are Allegro's, e.g. width_min, "
        "neckwidth_min, line_to_line, line_to_pad; values are in board units (mils).",
        {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["physical", "spacing", "same_net"]},
                "cset": {"type": "string", "description": "Constraint set name, e.g. 'DEFAULT'."},
                "name": {"type": "string", "description": "Constraint name, e.g. 'width_min'."},
                "value": {"type": "string", "description": "Number (e.g. '12.0') or text."},
                "layer": {"type": "string", "description": "Conductor layer; omit for all."},
            },
            "required": ["kind", "cset", "name", "value"],
        },
    ),
    "allegro_create_constraint_set": (
        t_allegro_create_constraint_set,
        "Create a constraint set of the given kind as a copy of an existing set "
        "(DEFAULT when from is omitted). Does NOT save; call allegro_save_board.",
        {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["physical", "spacing", "same_net"]},
                "name": {"type": "string"},
                "from": {"type": "string"},
            },
            "required": ["kind", "name"],
        },
    ),
    "allegro_assign_constraint_set": (
        t_allegro_assign_constraint_set,
        "Point a net at a constraint set by setting the net's "
        "PHYSICAL_CONSTRAINT_SET / SPACING_CONSTRAINT_SET / SAME_NET_CONSTRAINT_SET "
        "property. Does NOT save; call allegro_save_board.",
        {
            "type": "object",
            "properties": {
                "net": {"type": "string"},
                "kind": {"type": "string", "enum": ["physical", "spacing", "same_net"]},
                "cset": {"type": "string"},
            },
            "required": ["net", "kind", "cset"],
        },
    ),
    "allegro_save_board": (
        t_allegro_save_board,
        "Save the open board to its .brd. Irreversible — back up the board first.",
        {"type": "object", "properties": {}},
    ),
    "allegro_export_fabrication": (
        t_allegro_export_fabrication,
        "Generate Gerber (RS-274X .art per film, photoplot.log) and NC drill "
        "(enhanced Excellon .drl, ncdrill.log) for the open board and move them into "
        "output_dir, which must be under C:/PCB/. Drives the Artwork and NC Drill "
        "forms; a dialog watcher in the desktop session confirms the outline-subclass "
        "warning. Gerber parameters come from Allegro's defaults when no art_param.txt "
        "exists. The board itself is not modified or saved.",
        {
            "type": "object",
            "properties": {
                "output_dir": {"type": "string", "description": "Directory under C:/PCB/."},
            },
            "required": ["output_dir"],
        },
    ),
}


WRITE_TOOLS.update(ROUTER_WRITE_TOOLS)


def build_tools(allow_write: bool) -> dict:
    tools = dict(READ_TOOLS)
    if allow_write:
        tools.update(WRITE_TOOLS)
    return tools


# --------------------------------------------------------------------------
# JSON-RPC / MCP plumbing
# --------------------------------------------------------------------------

def send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def result(msg_id: Any, payload: dict) -> None:
    send({"jsonrpc": "2.0", "id": msg_id, "result": payload})


def error(msg_id: Any, code: int, message: str) -> None:
    send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})


def serve(allow_write: bool) -> int:
    tools = build_tools(allow_write)
    log(f"ready; {len(tools)} tools; write={'ENABLED' if allow_write else 'disabled'}")

    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            continue

        method = msg.get("method")
        msg_id = msg.get("id")

        # Notifications carry no id and must not be answered.
        if msg_id is None and method and method.startswith("notifications/"):
            continue

        try:
            if method == "initialize":
                requested = (msg.get("params") or {}).get("protocolVersion")
                result(
                    msg_id,
                    {
                        "protocolVersion": requested or PROTOCOL_VERSION,
                        "capabilities": {"tools": {}},
                        "serverInfo": SERVER_INFO,
                    },
                )
            elif method == "ping":
                result(msg_id, {})
            elif method == "tools/list":
                result(
                    msg_id,
                    {
                        "tools": [
                            {
                                "name": n,
                                "description": d,
                                "inputSchema": s,
                                "annotations": {
                                    "readOnlyHint": n not in _NOT_READ_ONLY and n not in WRITE_TOOLS,
                                    "destructiveHint": n in ("capture_save_design", "allegro_save_board"),
                                },
                            }
                            for n, (_, d, s) in tools.items()
                        ]
                    },
                )
            elif method == "tools/call":
                params = msg.get("params") or {}
                name = params.get("name")
                args = params.get("arguments") or {}
                entry = tools.get(name)
                if entry is None:
                    known = ", ".join(tools)
                    hint = ""
                    if not allow_write and name in WRITE_TOOLS:
                        hint = " (write tools require --allow-write)"
                    result(
                        msg_id,
                        {
                            "content": [{"type": "text", "text": f"Unknown tool {name!r}{hint}. Available: {known}"}],
                            "isError": True,
                        },
                    )
                else:
                    fn = entry[0]
                    try:
                        text = fn(args)
                        is_err = text.startswith("ERROR")
                    except CaptureBridgeError as exc:
                        SESSION.reset()
                        text = (
                            f"Capture bridge error: {exc}\n\n"
                            "If Capture was restarted, the Communication Server must be "
                            "started again:\n"
                            "  package require capCommServer\n"
                            "  ::capCommServer::StartServer"
                        )
                        is_err = True
                    except AllegroBridgeError as exc:
                        ALLEGRO.reset()
                        text = (
                            f"Allegro bridge error: {exc}\n\n"
                            "If Allegro was restarted, the bridge must be started again "
                            "at the Skill> prompt:\n"
                            '  load(".../bridge/allegro/allegroBridge.il")\n'
                            "  abStart()"
                        )
                        is_err = True
                    except Exception as exc:  # noqa: BLE001
                        SESSION.reset()
                        log(traceback.format_exc())
                        text = f"Unexpected error: {exc!r}"
                        is_err = True
                    result(
                        msg_id,
                        {"content": [{"type": "text", "text": text}], "isError": is_err},
                    )
            elif msg_id is not None:
                error(msg_id, -32601, f"Method not found: {method}")
        except Exception as exc:  # noqa: BLE001
            log(traceback.format_exc())
            if msg_id is not None:
                error(msg_id, -32603, f"Internal error: {exc!r}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--allow-write",
        action="store_true",
        help="Expose mutation tools (set property, save design). Off by default.",
    )
    ns = ap.parse_args()
    return serve(ns.allow_write)


if __name__ == "__main__":
    raise SystemExit(main())

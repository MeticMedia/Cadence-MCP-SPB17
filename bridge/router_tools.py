"""Headless SPECCTRA Router 25.1 helpers exposed as MCP tools.

All mutation tools work on an explicit input copy inside a fresh attempt
directory under an allow-listed root (default C:/PCB).  They never edit the
input DSN in place and never touch a production project.  Every result carries
release_granted=false: these helpers are engineering aids, not a sign-off.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent
REFERENCE_FILE = DATA_DIR / "router_reference.json"
MATRIX_FILE = DATA_DIR / "router_capability_matrix.json"
DEFAULT_ROOTS = r"C:/PCB"
RELEASE = False
NOTE_VERIFIED = "isolated minboard/shape fixtures only; original rules 0.2 mm width / 0.5 mm edge; release_granted=false"


def _allowed_roots():
    raw = os.environ.get("CADENCE_ROUTER_ALLOW_ROOTS", DEFAULT_ROOTS)
    return [Path(p.strip()).resolve() for p in raw.split(";") if p.strip()]


def _safe_path(raw, must_exist=False):
    if not raw:
        raise ValueError("path is required")
    p = Path(str(raw)).resolve()
    roots = _allowed_roots()
    if not any(p == r or r in p.parents for r in roots):
        raise ValueError(f"path outside allowed roots {[str(r) for r in roots]}: {p}")
    if must_exist and not p.exists():
        raise ValueError(f"path does not exist: {p}")
    return p


def _new_run_dir(raw=None):
    if raw:
        d = _safe_path(raw)
        if d.exists():
            raise ValueError(f"work_dir already exists (attempts are exclusive): {d}")
        d.mkdir(parents=True)
        return d
    root = _allowed_roots()[0]
    root.mkdir(parents=True, exist_ok=True)
    for _ in range(5):
        d = root / ("router_" + time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8])
        try:
            d.mkdir(exist_ok=False)
            return d
        except FileExistsError:
            continue
    raise RuntimeError("could not create unique attempt directory")


# --------------------------------------------------------------------------
# DSN surgery
# --------------------------------------------------------------------------

def _blk_end(s, i):
    d = 0
    for j in range(i, len(s)):
        if s[j] == "(":
            d += 1
        elif s[j] == ")":
            d -= 1
            if d == 0:
                return j
    raise ValueError("unbalanced parentheses in DSN")


def _section(s, name):
    i = s.find("(" + name)
    if i < 0:
        raise ValueError(f"DSN has no ({name} section")
    return i, _blk_end(s, i)


def _wiring_entries(s):
    i, k = _section(s, "wiring")
    span = s[i:k + 1]
    entries, pos = [], len("(wiring")
    while pos < len(span) - 1:
        if span[pos] == "(":
            j = _blk_end(span, pos)
            entries.append(span[pos:j + 1])
            pos = j + 1
        else:
            pos += 1
    return i, k, entries


def _net_of(entry):
    m = re.search(r"\(net\s+([^\s()]+)\)", entry)
    return m.group(1) if m else None


def _dsn_net_names(s):
    try:
        i, k = _section(s, "network")
    except ValueError:
        return set()
    return set(re.findall(r"\(net\s+([^\s()]+)", s[i:k + 1]))


def _require_nets(s, nets):
    nets = [str(n) for n in (nets or []) if str(n)]
    if not nets:
        raise ValueError("nets must be a non-empty list")
    known = _dsn_net_names(s)
    missing = [n for n in nets if known and n not in known]
    if missing:
        raise ValueError(f"nets not in DSN network: {missing}")
    return nets


def _set_net_types(dsn, nets, typ):
    i, k, entries = _wiring_entries(dsn)
    target = set(nets)
    out, changed = [], 0
    for e in entries:
        if _net_of(e) in target:
            if re.search(r"\(type\s+\w+\)", e):
                e2 = re.sub(r"\(type\s+\w+\)", f"(type {typ})", e)
            else:
                e2 = e[:-1] + f"(type {typ}))"
            if e2 != e:
                changed += 1
            e = e2
        out.append(e)
    return dsn[:i] + "(wiring\n" + "\n".join(out) + "\n  )" + dsn[k + 1:], changed


def _structure_rule_add(s, clauses):
    si, sk = _section(s, "structure")
    st = s[si:sk + 1]
    try:
        ri, rk = _section(st, "rule")
    except ValueError:
        add = "\n    (rule\n" + "\n".join("      " + c for c in clauses) + "\n    )\n"
        st = st[:-1] + add + "  )"
    else:
        rule = st[ri:rk + 1]
        rule2 = rule[:-1] + "".join("\n      " + c for c in clauses) + "\n    )"
        st = st[:ri] + rule2 + st[rk + 1:]
    return s[:si] + st + s[sk + 1:]


def _structure_insert_before_end(s, text):
    si, sk = _section(s, "structure")
    st = s[si:sk + 1]
    return s[:si] + st[:-1] + "\n    " + text + "\n  )" + s[sk + 1:]


def _rect_boundary_dsn(s):
    si, sk = _section(s, "structure")
    st = s[si:sk + 1]
    bi, bk = _section(st, "boundary")
    blk = st[bi:bk + 1]
    m = re.search(r"\(path\s+\S+\s+\S+((?:\s+[-\d.]+){4,})\)", blk)
    if not m:
        raise ValueError("cannot parse structure boundary path")
    nums = [float(x) for x in m.group(1).split()]
    if len(nums) % 2 or len(nums) < 8:
        raise ValueError("unexpected boundary path coordinate list")
    xs = nums[0::2]
    ys = nums[1::2]
    return min(xs), min(ys), max(xs), max(ys)


def _add_signal_rect(dsn, rect):
    x0, y0, x1, y1 = rect
    return _structure_insert_before_end(dsn, f"(boundary (rect signal {x0:g} {y0:g} {x1:g} {y1:g}))")


def _add_edge_keepouts(dsn, clearance, edges=("left", "right", "bottom", "top")):
    x0, y0, x1, y1 = _rect_boundary_dsn(dsn)
    d = float(clearance)
    strips = {
        "left": (x0, y0, x0 + d, y1),
        "right": (x1 - d, y0, x1, y1),
        "bottom": (x0, y0, x1, y0 + d),
        "top": (x0, y1 - d, x1, y1),
    }
    out = dsn
    for name in edges:
        if name not in strips:
            raise ValueError(f"unknown edge {name!r}; use left/right/bottom/top")
        a, b, c, e = strips[name]
        ko = (f"(keepout (rect signal {a:g} {b:g} {c:g} {e:g}) "
              f"(rule (clearance {d:g} (type area_wire)) (clearance {d:g} (type area_via))))")
        out = _structure_insert_before_end(out, ko)
    return out


def _write_dsn_copy(raw, work_dir, transform=None):
    src = _safe_path(raw, must_exist=True)
    d = _new_run_dir(work_dir)
    text = src.read_text(encoding="utf-8", errors="replace")
    if transform:
        text = transform(text)
    dst = d / "t.dsn"
    dst.write_text(text, encoding="utf-8")
    return d, dst, src


# --------------------------------------------------------------------------
# headless specctra execution
# --------------------------------------------------------------------------

def _specctra_paths():
    root = os.environ.get("CADENCE_ROOT", r"C:/SoftWare/Cadence/SPB_25.1")
    exe = os.environ.get("CADENCE_SPECCTRA_EXE", str(Path(root) / "tools/bin/32bit/specctra.exe"))
    return root, exe


def _run_specctra(run_dir, do_text, timeout_sec):
    root, exe = _specctra_paths()
    if not Path(exe).exists():
        raise RuntimeError(f"SPECCTRA executable not found: {exe} (run this tool on the SPB 25.1 host)")
    (run_dir / "r.do").write_text(do_text, encoding="ascii")
    env = os.environ.copy()
    binp = str(Path(root) / "tools/bin")
    env["CDSROOT"] = root
    env["PATH"] = binp + ";" + str(Path(binp) / "32bit") + ";" + env.get("PATH", "")
    args = [exe, "t.dsn", "-do", "r.do", "-nog", "-quit", "-o", "r.out", "-s", "p.sts"]
    t0 = time.time()
    timed_out = False
    rc = None
    try:
        cp = subprocess.run(args, cwd=str(run_dir), env=env, timeout=float(timeout_sec),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        rc = cp.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        rc = "killed"
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/IM", "specctra.exe"], capture_output=True)
    elapsed = round(time.time() - t0, 2)
    return {"rc": rc, "elapsed_sec": elapsed, "timeout": timed_out,
            "normal_rc_4": rc == 4, "ses_exists": (run_dir / "final.ses").exists()}


def _artifact_summary(run_dir):
    r_out = run_dir / "r.out"
    txt = r_out.read_text(encoding="utf-8", errors="replace") if r_out.exists() else ""
    ver = next((ln.strip("# ").strip() for ln in txt.splitlines() if "Allegro PCB Router v" in ln), "")
    errors = [ln.strip("# ").strip() for ln in txt.splitlines() if re.search(r"ERROR|Unrecognized|syntax error", ln)][:8]
    sts = []
    st = run_dir / "final.sts"
    if st.exists():
        sts = [ln.strip() for ln in st.read_text(encoding="utf-8", errors="replace").splitlines()
               if re.search(r"Completion|Unconnections|Unroutes|Routing", ln)][:6]
    arts = sorted(p.name for p in run_dir.iterdir() if p.is_file())
    return {"router_version": ver, "router_errors": errors, "status_lines": sts,
            "artifacts": arts, "run_dir": str(run_dir)}


def _out(meta, res=None, summary=None):
    payload = {"release_granted": RELEASE, "note": NOTE_VERIFIED, **meta}
    if res is not None:
        payload["router"] = res
    if summary is not None:
        payload.update(summary)
    return json.dumps(payload, ensure_ascii=False, indent=2)


# --------------------------------------------------------------------------
# read-only tools
# --------------------------------------------------------------------------

def router_reference_search(args):
    cmd = (args.get("command") or "").strip().lower()
    query = (args.get("query") or "").strip().lower()
    limit = max(1, min(int(args.get("limit", 8)), 40))
    data = json.loads(REFERENCE_FILE.read_text(encoding="utf-8"))
    cmds = data.get("commands", {})
    tokens = [t for t in re.split(r"[\s,]+", query) if t]
    hits = []
    for name, entries in cmds.items():
        if cmd and name != cmd:
            continue
        for e in entries:
            texts = e.get("snippets", [])
            blob = (name + " " + e.get("file", "") + " " + " ".join(texts)).lower()
            if tokens and not all(t in blob for t in tokens):
                continue
            hits.append({"command": name, "file": e.get("file"), "page": e.get("page"), "snippets": texts})
            if len(hits) >= limit:
                break
        if len(hits) >= limit:
            break
    return json.dumps({"query": query, "command": cmd or None, "docs": data.get("docs", []),
                       "missing_local_docs": data.get("missing_local_docs", {}),
                       "hits": hits, "total_indexed_commands": sorted(cmds)}, ensure_ascii=False, indent=2)


def router_capability_matrix(args):
    data = json.loads(MATRIX_FILE.read_text(encoding="utf-8"))
    sec = args.get("section")
    if sec:
        if sec not in data:
            return "ERROR: unknown section; available: " + ", ".join(sorted(data))
        data = {sec: data[sec]}
    return json.dumps(data, ensure_ascii=False, indent=2)


# --------------------------------------------------------------------------
# write tools (each operates on a fresh attempt copy)
# --------------------------------------------------------------------------

def router_select_nets(args):
    nets = [str(n) for n in (args.get("nets") or [])]
    route_cmd = int(args.get("route_passes", 25))
    clean_cmd = int(args.get("clean_passes", 2))
    src = _safe_path(args.get("dsn_path"), must_exist=True)
    text = src.read_text(encoding="utf-8", errors="replace")
    nets = _require_nets(text, nets)
    d, dsn, _ = _write_dsn_copy(args.get("dsn_path"), args.get("work_dir"))
    do = ("unselect all routing\nselect net " + " ".join(nets) + f"\nroute {route_cmd}\n"
          f"clean {clean_cmd}\nwrite wire before.w\nwrite wire out.w\nwrite session final.ses\nreport status final.sts\n")
    res = _run_specctra(d, do, args.get("timeout_sec", 120))
    return _out({"tool": "router_select_nets", "nets": nets, "input_dsn": str(src), "work_dsn": str(dsn),
                 "operation": "isolated copy: unselect all routing; select net <nets>; route; clean; write session (input untouched)"},
                res, _artifact_summary(d))


def router_protect_nets(args):
    nets = [str(n) for n in (args.get("nets") or [])]
    src = _safe_path(args.get("dsn_path"), must_exist=True)
    base = src.read_text(encoding="utf-8", errors="replace")
    nets = _require_nets(base, nets)
    d, dsn, _ = _write_dsn_copy(args.get("dsn_path"), args.get("work_dir"),
                               lambda t: _set_net_types(t, nets, "protect")[0])
    meta = {"tool": "router_protect_nets", "nets": nets, "input_dsn": str(src), "output_dsn": str(dsn),
            "operation": "DSN surgery on an isolated copy: target net wires/vias set to (type protect); input untouched"}
    if args.get("run_router", False):
        do = "write wire before.w\nprotect all wires\nwrite wire out.w\nwrite session final.ses\nreport status final.sts\n"
        res = _run_specctra(d, do, args.get("timeout_sec", 90))
        return _out(meta, res, _artifact_summary(d))
    return _out(meta)


def router_unprotect_nets(args):
    nets = [str(n) for n in (args.get("nets") or [])]
    src = _safe_path(args.get("dsn_path"), must_exist=True)
    base = src.read_text(encoding="utf-8", errors="replace")
    nets = _require_nets(base, nets)
    d, dsn, _ = _write_dsn_copy(args.get("dsn_path"), args.get("work_dir"),
                               lambda t: _set_net_types(t, nets, "normal")[0])
    meta = {"tool": "router_unprotect_nets", "nets": nets, "input_dsn": str(src), "output_dsn": str(dsn),
            "operation": "DSN surgery on an isolated copy: target net wires/vias set to (type normal) so delete/reroute can touch them; input untouched"}
    return _out(meta)


def _normalize_targets_text(text, nets):
    i, k, entries = _wiring_entries(text)
    target = set(nets)
    out = []
    for e in entries:
        if _net_of(e) in target:
            e = re.sub(r"\(type\s+\w+\)", "(type normal)", e) if re.search(r"\(type\s+\w+\)", e) else e[:-1] + "(type normal))"
        out.append(e)
    return text[:i] + "(wiring\n" + "\n".join(out) + "\n  )" + text[k + 1:]


def router_unroute_nets(args):
    nets = [str(n) for n in (args.get("nets") or [])]
    src = _safe_path(args.get("dsn_path"), must_exist=True)
    base = src.read_text(encoding="utf-8", errors="replace")
    nets = _require_nets(base, nets)
    d, dsn, _ = _write_dsn_copy(args.get("dsn_path"), args.get("work_dir"),
                               lambda t: _normalize_targets_text(t, nets))
    do = ("write wire before.w\nprotect all wires\nunprotect net " + " ".join(nets) +
          "\ndelete all wires\nwrite wire after_delete.w\nwrite wire out.w\nwrite session final.ses\nreport status final.sts\n")
    res = _run_specctra(d, do, args.get("timeout_sec", 120))
    return _out({"tool": "router_unroute_nets", "nets": nets, "input_dsn": str(src), "work_dsn": str(dsn),
                 "operation": "isolated copy: normalize target nets to normal; protect all wires; unprotect net <nets>; delete all wires; write session"},
                res, _artifact_summary(d))


def router_reroute_nets(args):
    nets = [str(n) for n in (args.get("nets") or [])]
    route_cmd = int(args.get("route_passes", 25))
    clean_cmd = int(args.get("clean_passes", 2))
    src = _safe_path(args.get("dsn_path"), must_exist=True)
    base = src.read_text(encoding="utf-8", errors="replace")
    nets = _require_nets(base, nets)
    d, dsn, _ = _write_dsn_copy(args.get("dsn_path"), args.get("work_dir"),
                               lambda t: _normalize_targets_text(t, nets))
    do = ("write wire before.w\nprotect all wires\nunprotect net " + " ".join(nets) +
          "\ndelete all wires\nwrite wire after_delete.w\nunselect all routing\nselect net " + " ".join(nets) +
          f"\nroute {route_cmd}\nclean {clean_cmd}\nwrite wire after_route.w\nwrite wire out.w\n"
          "write session final.ses\nreport status final.sts\n")
    res = _run_specctra(d, do, args.get("timeout_sec", 180))
    return _out({"tool": "router_reroute_nets", "nets": nets, "input_dsn": str(src), "work_dsn": str(dsn),
                 "operation": "isolated copy: normalize targets normal; protect all wires; unprotect net <nets>; delete all wires; select net <nets>; route; clean; write session"},
                res, _artifact_summary(d))


def router_set_area_clearance(args):
    clearance = int(args.get("clearance_um", 0))
    if clearance <= 0:
        raise ValueError("clearance_um must be positive (DSN unit um; 500 = 0.5 mm for KiCad exports)")
    kinds = args.get("types") or ["wire_area", "via_area"]
    clauses = [f"(clearance {clearance} (type {k}))" for k in kinds]
    src = _safe_path(args.get("dsn_path"), must_exist=True)
    d, dsn, _ = _write_dsn_copy(args.get("dsn_path"), args.get("work_dir"),
                               lambda t: _structure_rule_add(t, clauses))
    return _out({"tool": "router_set_area_clearance", "clearance_um": clearance, "types": list(kinds),
                 "input_dsn": str(src), "output_dsn": str(dsn),
                 "operation": "isolated DSN copy: add structure rule clearance wire_area/via_area (PCB boundary & keepout area rules); input untouched; rules not relaxed"})


def router_set_signal_boundary(args):
    inset = float(args.get("inset_um", 0))
    src = _safe_path(args.get("dsn_path"), must_exist=True)
    base = src.read_text(encoding="utf-8", errors="replace")
    if args.get("rect_um"):
        r = [float(x) for x in args["rect_um"]]
        if len(r) != 4:
            raise ValueError("rect_um must be [x0,y0,x1,y1] in DSN coordinates")
        rect = tuple(r)
    else:
        if inset <= 0:
            raise ValueError("inset_um must be positive when rect_um is not given")
        x0, y0, x1, y1 = _rect_boundary_dsn(base)
        rect = (x0 + inset, y0 + inset, x1 - inset, y1 - inset)
    d = _new_run_dir(args.get("work_dir"))
    dst = d / "t.dsn"
    dst.write_text(_add_signal_rect(base, rect), encoding="utf-8")
    return _out({"tool": "router_set_signal_boundary", "rect_dsn_units": rect, "input_dsn": str(src),
                 "output_dsn": str(dst), "operation": "isolated DSN copy: add independent (boundary (rect signal ...)); physical PCB boundary kept; rect inset currently implemented for axis-aligned rectangular boundary only"})


def router_generate_edge_keepout(args):
    clearance = float(args.get("clearance_um", 500))
    if clearance <= 0:
        raise ValueError("clearance_um must be positive (DSN unit um)")
    edges = args.get("edges") or ["left", "right", "bottom", "top"]
    if edges == "all":
        edges = ["left", "right", "bottom", "top"]
    src = _safe_path(args.get("dsn_path"), must_exist=True)
    d, dsn, _ = _write_dsn_copy(args.get("dsn_path"), args.get("work_dir"),
                               lambda t: _add_edge_keepouts(t, clearance, edges))
    return _out({"tool": "router_generate_edge_keepout", "clearance_um": clearance, "edges": list(edges),
                 "input_dsn": str(src), "output_dsn": str(dsn),
                 "operation": "isolated DSN copy: rectangular boundary edge strips (width=clearance_um) with area_wire/area_via rule clearance; rect boundary only; input untouched"})


# --------------------------------------------------------------------------
# geometry verification (pure Python; does not invoke KiCad)
# --------------------------------------------------------------------------

TOKEN_RE = re.compile(r'"(?:[^"\\]|\\.)*"|\(|\)|[^\s()]+')


def _sexp(text):
    toks = TOKEN_RE.findall(text)
    pos = 0

    def parse():
        nonlocal pos
        if toks[pos] == "(":
            pos += 1
            out = []
            while pos < len(toks) and toks[pos] != ")":
                out.append(parse())
            pos += 1
            return out
        t = toks[pos]
        pos += 1
        return t
    while pos < len(toks):
        yield parse()


def _head(node):
    return node[0] if isinstance(node, list) and node and isinstance(node[0], str) else None


def _children(node, head):
    return [c for c in node if isinstance(c, list) and _head(c) == head]


def _first(node, head):
    for c in node:
        if isinstance(c, list) and _head(c) == head:
            return c
    return None


def _find(node, head):
    if not isinstance(node, list):
        return None
    if _head(node) == head:
        return node
    for c in node:
        r = _find(c, head)
        if r is not None:
            return r
    return None


def _floats(tokens):
    return [float(x) for x in tokens if re.match(r"^[-+]?(?:\d+\.?\d*|\.\d+)$", str(x))]


def _poly_edges(pts):
    out = []
    if len(pts) >= 2:
        for a, b in zip(pts, pts[1:] + pts[:1]):
            if a != b:
                out.append((a, b))
    return out


def _pt_seg(p, a, b):
    px, py = p; ax, ay = a; bx, by = b
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _seg_seg(a, b, c, d):
    return min(_pt_seg(a, c, d), _pt_seg(b, c, d), _pt_seg(c, a, b), _pt_seg(d, a, b))


def _seg_edge_min(a, b, edges):
    if not edges:
        return None
    return min(_seg_seg(a, b, e0, e1) for e0, e1 in edges)


def _parse_dsn(text):
    root = None
    for n in _sexp(text):
        if isinstance(n, list) and _head(n) == "pcb":
            root = n
            break
    if root is None:
        raise ValueError("not a DSN (no pcb root)")
    res = _find(root, "resolution")
    unit = (res[1] if res and len(res) > 1 else "um")
    mm_per = 0.001 if unit == "um" else (0.0254 if unit == "mil" else (1.0 if unit == "mm" else 0.001))
    struct = _first(root, "structure") or []
    layers = []
    for lyr in _children(struct, "layer"):
        if len(lyr) > 1:
            layers.append(lyr[1])
    bnd = _first(struct, "boundary")
    boundary_pts = []
    if bnd is not None:
        pnode = _find(bnd, "path")
        if pnode is not None:
            nums = _floats(pnode[3:])
            boundary_pts = [(nums[i] * mm_per, nums[i + 1] * mm_per) for i in range(0, len(nums) - 1, 2)]
        rnode = _find(bnd, "rect")
        if rnode is not None and not boundary_pts:
            nums = _floats(rnode[2:6])
            if len(nums) == 4:
                x0, y0, x1, y1 = [v * mm_per for v in nums]
                boundary_pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    keepout_pts = []
    for ko in _children(struct, "keepout"):
        p = _find(ko, "polygon")
        if p is not None:
            nums = _floats(p[3:])
            keepout_pts.append([(nums[i] * mm_per, nums[i + 1] * mm_per) for i in range(0, len(nums) - 1, 2)])
        else:
            r = _find(ko, "rect")
            if r is not None:
                nums = _floats(r[2:6])
                if len(nums) == 4:
                    x0, y0, x1, y1 = [v * mm_per for v in nums]
                    keepout_pts.append([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
    via_d = {}
    lib = _first(root, "library") or []
    for ps in _children(lib, "padstack"):
        if len(ps) < 2:
            continue
        nm = ps[1].strip('"')
        shape = _find(ps, "shape")
        if shape is not None:
            c = _first(shape, "circle") or _first(shape, "circ")
            if c is not None:
                nums = _floats(c[1:])
                if nums:
                    via_d[nm] = nums[0] * mm_per
    wires, vias = {}, {}
    wiring = _first(root, "wiring")
    if wiring:
        for w in _children(wiring, "wire"):
            p = _first(w, "path"); net = _first(w, "net")
            if not p or not net:
                continue
            layer = p[1]; width = float(p[2]) * mm_per; nums = _floats(p[3:])
            pts = [(nums[i] * mm_per, nums[i + 1] * mm_per) for i in range(0, len(nums) - 1, 2)]
            nn = net[1]
            for a, b in zip(pts, pts[1:]):
                wires.setdefault(nn, []).append((layer, round(a[0], 4), round(a[1], 4), round(b[0], 4), round(b[1], 4), round(width, 4)))
        for v in _children(wiring, "via"):
            net = _first(v, "net")
            if not net or len(v) < 4:
                continue
            nm = v[1].strip('"')
            x, y = float(v[2]) * mm_per, float(v[3]) * mm_per
            vias.setdefault(net[1], []).append((round(x, 4), round(y, 4), round(via_d.get(nm, 0.6), 4)))
    return {"unit": unit, "mm_per_dsn_unit": mm_per, "layers": layers, "nets": sorted(_dsn_net_names(text)),
            "boundary": boundary_pts, "keepouts": keepout_pts, "wires": wires, "vias": vias}


def _parse_ses(text):
    root = None
    for n in _sexp(text):
        if isinstance(n, list) and _head(n) == "session":
            root = n
            break
    if root is None:
        raise ValueError("not a SPECCTRA session (no session root)")
    routes = _find(root, "routes") or root
    res = _find(routes, "resolution")
    unit = (res[1] if res and len(res) > 1 else "um")
    div = float(res[2]) if res and len(res) > 2 else 1.0
    unit_mm = 0.001 if unit == "um" else (0.0254 if unit == "mil" else (1.0 if unit == "mm" else 0.001))
    mm_per = unit_mm / div
    via_d = {}
    lib = _find(routes, "library_out")
    if lib:
        for ps in _children(lib, "padstack"):
            if len(ps) < 2:
                continue
            nm = ps[1].strip('"')
            for shape in _children(ps, "shape"):
                c = _first(shape, "circ") or _first(shape, "circle")
                if c is not None:
                    nums = _floats(c[1:])
                    if nums:
                        via_d[nm] = nums[0] * mm_per
    wires, vias = {}, {}
    netout = _find(routes, "network_out")
    if netout:
        for net in _children(netout, "Net"):
            if len(net) < 2:
                continue
            nn = net[1]
            for w in _children(net, "wire"):
                p = _first(w, "path")
                if not p:
                    continue
                layer = p[1]; width = float(p[2]) * mm_per; nums = _floats(p[3:])
                pts = [(nums[i] * mm_per, nums[i + 1] * mm_per) for i in range(0, len(nums) - 1, 2)]
                for a, b in zip(pts, pts[1:]):
                    wires.setdefault(nn, []).append((layer, round(a[0], 4), round(a[1], 4), round(b[0], 4), round(b[1], 4), round(width, 4)))
            for v in _children(net, "via"):
                if len(v) < 4:
                    continue
                nm = v[1].strip('"')
                x, y = float(v[2]) * mm_per, float(v[3]) * mm_per
                vias.setdefault(nn, []).append((round(x, 4), round(y, 4), round(via_d.get(nm, 0.6), 4)))
    return {"unit": unit, "resolution": div, "mm_per_ses_unit": mm_per, "wires": wires, "vias": vias}


def _geom_metrics(geom, edges_outer, edges_keepout):
    by_net = {}
    all_edges = edges_outer + edges_keepout
    for n in sorted(set(geom["wires"]) | set(geom["vias"])):
        best = None
        for (lay, x1, y1, x2, y2, w) in geom["wires"].get(n, []):
            d = _seg_edge_min((x1, y1), (x2, y2), all_edges)
            if d is not None:
                c = d - w / 2.0
                best = c if best is None else min(best, c)
        for (x, y, dia) in geom["vias"].get(n, []):
            d = min((_pt_seg((x, y), a, b) for a, b in all_edges), default=None)
            if d is not None:
                c = d - dia / 2.0
                best = c if best is None else min(best, c)
        entry = {"wires": len(geom["wires"].get(n, [])), "vias": len(geom["vias"].get(n, []))}
        if best is not None:
            entry["min_copper_to_edge_mm"] = round(best, 4)
        by_net[n] = entry
    by_layer = {}
    for n in geom["wires"]:
        for (lay, x1, y1, x2, y2, w) in geom["wires"][n]:
            d = _seg_edge_min((x1, y1), (x2, y2), all_edges)
            if d is not None:
                c = round(d - w / 2.0, 4)
                by_layer[lay] = min(by_layer.get(lay, 1e9), c)
    for n in geom["vias"]:
        for (x, y, dia) in geom["vias"][n]:
            d = min((_pt_seg((x, y), a, b) for a, b in all_edges), default=None)
            if d is not None:
                by_layer["VIA"] = min(by_layer.get("VIA", 1e9), round(d - dia / 2.0, 4))
    overall = min((v["min_copper_to_edge_mm"] for v in by_net.values() if "min_copper_to_edge_mm" in v), default=None)
    return {"by_net": by_net, "min_copper_to_edge_mm_overall": overall,
            "min_copper_to_edge_by_layer_mm": {k: round(v, 4) for k, v in sorted(by_layer.items())}}


def router_verify_geometry(args):
    dsn_path = _safe_path(args.get("dsn_path"), must_exist=True)
    ses_path = _safe_path(args.get("ses_path"), must_exist=True)
    base_path = _safe_path(args.get("baseline_dsn_path") or args.get("dsn_path"), must_exist=True)
    exclude = set(args.get("exclude_nets") or [])
    dsn = _parse_dsn(dsn_path.read_text(encoding="utf-8", errors="replace"))
    base = dsn if base_path == dsn_path else _parse_dsn(base_path.read_text(encoding="utf-8", errors="replace"))
    ses = _parse_ses(ses_path.read_text(encoding="utf-8", errors="replace"))
    outer_edges = _poly_edges(dsn["boundary"])
    keep_edges = []
    for poly in dsn["keepouts"]:
        keep_edges.extend(_poly_edges(poly))
    dm = _geom_metrics(ses, outer_edges, keep_edges)
    diffs = {}
    allnets = sorted(set(base["nets"]) | set(dsn["nets"]) | set(base["wires"]) | set(ses["wires"]) | set(base["vias"]) | set(ses["vias"]))
    for n in allnets:
        if n in exclude:
            continue
        bw = sorted(base["wires"].get(n, [])); sw = sorted(ses["wires"].get(n, []))
        bv = sorted(base["vias"].get(n, [])); sv = sorted(ses["vias"].get(n, []))
        diffs[n] = {"unchanged": bw == sw and bv == sv, "baseline_wires": len(bw), "ses_wires": len(sw),
                    "baseline_vias": len(bv), "ses_vias": len(sv)}
    drc = {"run": False, "reason": "no drc_json_path supplied; router_verify_geometry is pure geometry and does not claim KiCad DRC"}
    if args.get("drc_json_path"):
        dj = _safe_path(args["drc_json_path"], must_exist=True)
        j = json.loads(dj.read_text(encoding="utf-8", errors="replace"))
        counts = {}
        for v in j.get("violations", []):
            key = (v.get("severity") or "?") + ":" + (v.get("type") or "?")
            counts[key] = counts.get(key, 0) + 1
        drc = {"run": True, "source": str(dj), "violation_counts": counts,
               "unconnected_items": len(j.get("unconnected_items", []))}
    result = {
        "tool": "router_verify_geometry", "release_granted": False, "note": NOTE_VERIFIED,
        "dsn_path": str(dsn_path), "baseline_dsn_path": str(base_path), "ses_path": str(ses_path),
        "scale": {"dsn_unit": dsn["unit"], "dsn_mm_per_unit": dsn["mm_per_dsn_unit"],
                  "ses_unit": ses["unit"], "ses_resolution": ses["resolution"], "ses_mm_per_unit": ses["mm_per_ses_unit"]},
        "layers": dsn["layers"], "nets": allnets,
        "boundary_edges": len(outer_edges), "keepout_edges": len(keep_edges),
        "metrics": dm, "non_target_diff": diffs,
        "unexpected_changed_nets": [n for n, v in diffs.items() if not v["unchanged"]],
        "drc": drc,
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


ROUTER_READ_TOOLS = {
    "router_reference_search": (
        router_reference_search,
        "Search the bundled SPECCTRA Design Language Reference / Tutorial / sp_do command index "
        "(local PDF page citations and syntax snippets; guest has no spcmdref.pdf). Read-only.",
        {"type": "object", "properties": {
            "query": {"type": "string", "description": "Keywords searched in command names and snippets."},
            "command": {"type": "string", "description": "Optional exact command filter, e.g. 'rule', 'delete'."},
            "limit": {"type": "integer", "description": "Max hits (default 8)."}}},
    ),
    "router_capability_matrix": (
        router_capability_matrix,
        "Verified vs NOT_TESTED SPECCTRA Router 25.1 capabilities for this project (isolated fixtures only; "
        "release_granted=false; rules 0.2 mm width / 0.5 mm edge unchanged). Read-only.",
        {"type": "object", "properties": {
            "section": {"type": "string", "description": "Optional top-level section filter."}}},
    ),
    "router_verify_geometry": (
        router_verify_geometry,
        "Pure-Python verification of a SPECCTRA SES against a DSN: per-net wire/via counts, minimum copper-edge "
        "distance to DSN boundary/keepout polygons (outer copper edge, not centerline), and non-target geometry diffs. "
        "Does not invoke KiCad; optional drc_json_path incorporates an existing KiCad DRC JSON. Read-only.",
        {"type": "object", "properties": {
            "dsn_path": {"type": "string", "description": "DSN used for the run (absolute path under allowed roots)."},
            "ses_path": {"type": "string", "description": "Router output final.ses."},
            "baseline_dsn_path": {"type": "string", "description": "Optional pre-run DSN for non-target comparison (default dsn_path)."},
            "exclude_nets": {"type": "array", "items": {"type": "string"}, "description": "Nets intentionally changed/fixture."},
            "drc_json_path": {"type": "string", "description": "Optional existing KiCad DRC JSON to summarize."}},
         "required": ["dsn_path", "ses_path"]},
    ),
}

ROUTER_WRITE_TOOLS = {
    "router_select_nets": (
        router_select_nets,
        "Headless SPECCTRA Router on an isolated DSN copy: unselect all routing; select net <nets>; route; clean; "
        "write session. Input DSN is not modified. Requires --allow-write; runs on the SPB 25.1 host.",
        {"type": "object", "properties": {
            "dsn_path": {"type": "string"},
            "nets": {"type": "array", "items": {"type": "string"}},
            "route_passes": {"type": "integer", "description": "route argument, default 25 (verified)."},
            "clean_passes": {"type": "integer", "description": "clean argument, default 2."},
            "work_dir": {"type": "string", "description": "Optional new attempt directory under allowed roots; must not exist."},
            "timeout_sec": {"type": "integer"}},
         "required": ["dsn_path", "nets"]},
    ),
    "router_protect_nets": (
        router_protect_nets,
        "DSN surgery on an isolated copy: set target nets' wires/vias to (type protect); optionally run a "
        "protect-all validation session (run_router=true). Input not modified; no router run by default.",
        {"type": "object", "properties": {
            "dsn_path": {"type": "string"},
            "nets": {"type": "array", "items": {"type": "string"}},
            "run_router": {"type": "boolean"},
            "work_dir": {"type": "string"},
            "timeout_sec": {"type": "integer"}},
         "required": ["dsn_path", "nets"]},
    ),
    "router_unprotect_nets": (
        router_unprotect_nets,
        "DSN surgery on an isolated copy: set target nets' wires/vias to (type normal) so a following "
        "delete/reroute can alter them. Input not modified; no router run.",
        {"type": "object", "properties": {
            "dsn_path": {"type": "string"},
            "nets": {"type": "array", "items": {"type": "string"}},
            "work_dir": {"type": "string"}},
         "required": ["dsn_path", "nets"]},
    ),
    "router_unroute_nets": (
        router_unroute_nets,
        "Headless SPECCTRA Router native DO sequence on an isolated copy: normalize targets to normal; protect all "
        "wires; unprotect net <nets>; delete all wires; write before/after_delete wire files and session. "
        "Other nets stay protected; input DSN untouched.",
        {"type": "object", "properties": {
            "dsn_path": {"type": "string"},
            "nets": {"type": "array", "items": {"type": "string"}},
            "work_dir": {"type": "string"},
            "timeout_sec": {"type": "integer"}},
         "required": ["dsn_path", "nets"]},
    ),
    "router_reroute_nets": (
        router_reroute_nets,
        "Headless SPECCTRA Router native DO sequence on an isolated copy: normalize targets normal; protect all "
        "wires; unprotect net <nets>; delete all wires; select net <nets>; route; clean; write after_route.w and "
        "session. Input DSN untouched; non-target nets remain protected.",
        {"type": "object", "properties": {
            "dsn_path": {"type": "string"},
            "nets": {"type": "array", "items": {"type": "string"}},
            "route_passes": {"type": "integer"},
            "clean_passes": {"type": "integer"},
            "work_dir": {"type": "string"},
            "timeout_sec": {"type": "integer"}},
         "required": ["dsn_path", "nets"]},
    ),
    "router_set_area_clearance": (
        router_set_area_clearance,
        "Write an isolated DSN copy adding structure rule clearances (wire_area/via_area) for PCB boundary and "
        "keepout areas. Does not relax rules; input DSN untouched.",
        {"type": "object", "properties": {
            "dsn_path": {"type": "string"},
            "clearance_um": {"type": "integer", "description": "DSN units (KiCad exports um; 500 = 0.5 mm)."},
            "types": {"type": "array", "items": {"type": "string", "enum": ["wire_area", "via_area"]}},
            "work_dir": {"type": "string"}},
         "required": ["dsn_path", "clearance_um"]},
    ),
    "router_set_signal_boundary": (
        router_set_signal_boundary,
        "Write an isolated DSN copy adding an independent (boundary (rect signal ...)) inset from the axis-aligned "
        "rectangular PCB boundary (or explicit rect_um). Physical boundary is kept. Input DSN untouched.",
        {"type": "object", "properties": {
            "dsn_path": {"type": "string"},
            "inset_um": {"type": "number", "description": "Inset in DSN units; 500 = 0.5 mm for KiCad exports."},
            "rect_um": {"type": "array", "items": {"type": "number"}, "description": "Explicit [x0,y0,x1,y1] in DSN coordinates."},
            "work_dir": {"type": "string"}},
         "required": ["dsn_path"]},
    ),
    "router_generate_edge_keepout": (
        router_generate_edge_keepout,
        "Write an isolated DSN copy adding rectangular boundary edge keepout strips with area_wire/area_via "
        "clearance rules (verified for rectangular PCB boundary; input untouched).",
        {"type": "object", "properties": {
            "dsn_path": {"type": "string"},
            "clearance_um": {"type": "number", "description": "Strip width and keepout clearance in DSN units (500 = 0.5 mm)."},
            "edges": {"type": "array", "items": {"type": "string", "enum": ["left", "right", "bottom", "top"]}},
            "work_dir": {"type": "string"}},
         "required": ["dsn_path"]},
    ),
}

# Locally added MCP tools

Added on top of upstream `MeticMedia/Cadence-MCP-SPB17` for Cadence 17.4 +
HF039. Read tools are listed first; write tools are only registered when the
server is started with `--allow-write` and carry `destructiveHint` on the two
saving tools. `tools/list` carries `readOnlyHint` / `destructiveHint` annotations.

| Tool | Reads | Guest side effect |
|---|---|---|
| `capture_open_design(path)` | `.dsn` / `.opj` | opens the design in the running Capture session |
| `capture_export_csv(path, what)` | parts or flat nets | writes one CSV under `C:/PCB/` |
| `capture_dismiss_dialog()` | visible Capture message boxes | answers the dialog (OK by default) |
| `capture_pin_nets(net?)` | flat nets | none; see flat-net note below |
| `allegro_open_board(path)` | `.brd` | replaces the board in the editor |
| `allegro_stackup()` | `axlGetXSection()` | none |
| `allegro_constraints(kind?)` | `axlCnsList`, `axlCNSGetPhysical/Spacing/SameNet` | none |
| `allegro_drc_refresh(detail?)` | `axlDRCUpdate(t)` then `->drcs` | re-runs DRC in memory |
| `allegro_connectivity_audit()` | `aqNets()`, `axlDBGetLonelyBranches` | none |
| `allegro_net_classes()` | `design->netclass` | none |
| `allegro_layout_audit()` | `aqLayout()` | none |
| `capture_set_part_property(part, property, value)` (`--allow-write`) | — | property edit in Capture memory |
| `capture_save_design()` (`--allow-write`) | — | saves the active design (`DboSession_MarkAllLibForSave` + `SaveDesign`) |
| `allegro_set_constraint(kind, cset, name, value, layer?)` (`--allow-write`) | `axlCNSGet*` before/after | one constraint value in board memory |
| `allegro_create_constraint_set(kind, name, from?)` (`--allow-write`) | `axlCnsList` | new constraint set in board memory |
| `allegro_assign_constraint_set(net, kind, cset)` (`--allow-write`) | — | `*_CONSTRAINT_SET` property on the net, in memory |
| `allegro_save_board()` (`--allow-write`) | `axlGetDrawingName()` | overwrites the open `.brd` |
| `allegro_export_fabrication(output_dir)` (`--allow-write`) | open board | drives Artwork and NC Drill forms, moves output under `C:/PCB/` |

## Behaviours worth knowing

- **Modal dialogs block both bridges.** `axlOpenDesign` on an older-release
  board and `capFileOpen` on a `.dsn` without its `.opj` each raise a modal
  dialog; the single-threaded server then answers nothing until it is
  dismissed. Before opening, the server arms a helper that runs inside the
  desktop session and answers the dialog (Enter for Allegro's Qt box, OK for
  Capture's "Select Project Type"). The helpers live in `C:\CadenceMcp\`
  on the guest, not in this repo.
- **Open the `.opj`, not the `.dsn`.** A `.dsn` without its project makes
  Capture show "Select Project Type"; the design loads but flat nets stay
  empty. `capture_open_design` substitutes a sibling `.opj` when one exists
  and warns otherwise.
- **Flat-net queries switch Capture's active design away** (`nets`,
  `connectivity`, `pinNets`; seen on 17.4 for project and projectless designs
  alike). The query itself completes; the MCP then re-opens the last project
  to restore it. One earlier run crashed Capture after such a query on a
  projectless design.
- **A property containing CR/LF** (C11 footprint on the validation design)
  split the one-line reply and desynchronized every later response on the
  persistent connection. Property reads now fold CR/LF/tab to spaces.
- **`capFileOpen` may return an empty string** on success. `openDesign`
  therefore accepts the result when the active design name equals the file's
  root name.
- **Net pin counts come from `axlPinsOfNet`.** `net->pins` does not exist in
  the Allegro object model, which is why the upstream `aqNets` reported 0
  pins for every net.
- **Constraint values are read per conductor layer** with the constraint name
  set to `nil`, which returns every name/value pair of the set. The same
  value on all layers is printed once.
- **`allegro_drc_refresh` enables on-line DRC if it was off** (documented
  behaviour of `axlDRCUpdate`) and does not save the board.
- **`allegro_stackup` totals** are the sum of the cross-section layers; they
  exclude solder mask, plating and surface finish.
- **`axlSaveDesign` without `?design` writes `<working dir>/<name>.brd`**,
  not the file that was opened, and switches the drawing name to that path
  (measured: a board opened from `C:/PCB/...` was saved to
  `C:/Cadence/SPB_17.4/tools/bin/`). `allegro_save_board` therefore passes
  `?design axlGetDrawingName()` and reports the path it wrote.
- **Constraint values are written per conductor layer.** With `layer` omitted,
  `allegro_set_constraint` writes every conductor layer and prints one
  old -> new line per layer; the write is confirmed by reading the value back
  from the database. Persistence was checked by saving, re-opening the board
  and reading the value and the net property again.
- **`allegro_open_board` opens with mode `"wf"`**, which discards unsaved
  edits of the board currently open without a confirmer.
- **`allegro_export_fabrication` leaves `nc_param.txt` and
  `nc_tools_auto.txt` in Allegro's working directory.** Allegro's NC Drill
  form rewrites them on every run; a copy of `nc_param.txt` is placed in the
  output directory. The outline-subclass warning (SPMHA2-1188) is answered
  with Yes by the desktop-session helper.

## SPECCTRA Router 25.1 tools (local addition)

Added for the SPB 25.1 guest (`C:/SoftWare/Cadence/SPB_25.1/tools/bin/32bit/specctra.exe`).
They run headlessly (`t.dsn -do r.do -nog -quit -o r.out -s p.sts`) and work only on an
explicit input copy inside a fresh attempt directory under `CADENCE_ROUTER_ALLOW_ROOTS`
(default `C:/PCB`); the input DSN is never edited in place and no formal project is touched.
All results carry `release_granted=false`; original design rules (0.2 mm width / 0.5 mm board
edge) are not relaxed.

| Tool | Class | Guest side effect |
|---|---|---|
| `router_reference_search(query?, command?, limit?)` | read | none; searches bundled `bridge/router_reference.json` (PDF page citations) |
| `router_capability_matrix(section?)` | read | none; returns verified / NOT_TESTED matrix |
| `router_verify_geometry(dsn_path, ses_path, baseline_dsn_path?, exclude_nets?, drc_json_path?)` | read | none; pure-Python DSN/SES geometry metrics, outer copper edge distance, non-target diffs |
| `router_select_nets(dsn_path, nets, route_passes?, clean_passes?, work_dir?)` (`--allow-write`) | write | new attempt dir: `select net <nets>; route; clean; write session` |
| `router_protect_nets(dsn_path, nets, run_router?, work_dir?)` (`--allow-write`) | write | new isolated DSN copy with `(type protect)`; optional protect-all session |
| `router_unprotect_nets(dsn_path, nets, work_dir?)` (`--allow-write`) | write | new isolated DSN copy with `(type normal)` for target nets |
| `router_unroute_nets(dsn_path, nets, work_dir?)` (`--allow-write`) | write | new attempt dir: normalize targets, `protect all wires; unprotect net; delete all wires` |
| `router_reroute_nets(dsn_path, nets, route_passes?, clean_passes?, work_dir?)` (`--allow-write`) | write | new attempt dir: unroute targets then `select net <nets>; route; clean` |
| `router_set_area_clearance(dsn_path, clearance_um, types?, work_dir?)` (`--allow-write`) | write | new isolated DSN copy adding structure `wire_area`/`via_area` clearance |
| `router_set_signal_boundary(dsn_path, inset_um?, rect_um?, work_dir?)` (`--allow-write`) | write | new isolated DSN copy adding `(boundary (rect signal ...))`; rectangular boundary only |
| `router_generate_edge_keepout(dsn_path, clearance_um?, edges?, work_dir?)` (`--allow-write`) | write | new isolated DSN copy adding edge keepout strips; rectangular boundary only |

Behaviour notes:

- **No KiCad on the guest.** `router_verify_geometry` is pure Python (DSN/SES S-expression
  parsing, polygon distance, non-target geometry comparison). It can fold in an existing
  KiCad DRC JSON via `drc_json_path`, but it does not run KiCad and never reports DRC as run
  when no JSON is supplied.
- **DSN/SES unit scales differ.** KiCad exports DSN in `(unit um)` (1 unit = 1 um) and SES in
  `(resolution um 10)` (10 units per um, coordinate / 10 = um). The verifier parses each
  header instead of assuming one scale.
- **Original fallbacks retained.** DSN-surgery delete/rip-up and the temporary boundary inset
  fallback remain available; the new tools sit on top rather than replacing them.
- **Verified scope is narrow.** See `router_capability_matrix` (isolated minboard and shape
  fixtures: straight edge, concave corner, discretized arc edge, internal slot, bottom layer,
  forced via transition, 0.3 mm width, 0.8/1.0 mm via diameters near edge). Real R02 board,
  irregular signal-boundary paths and net-level rule loosening are NOT_TESTED.

## Limits

- No batch/headless run; all tools need the interactive Capture and Allegro
  sessions.
- Allegro writes are limited to constraint sets, constraint values, net
  constraint-set properties and saving. No placement, routing, or symbol
  edits. There is no tool to delete a constraint set or to remove a net's
  constraint-set property.
- `allegro_layout_audit` compares bounding boxes of symbol bodies against
  the design-outline bounding box. A board whose outline is a placeholder
  (the validation board: 310 x 310 mil outline for a 2440 x 1730 mil
  placement) reports every symbol as outside; confirm against the real
  outline before acting on it.
- Capture saves only the active (foreground) design. Property edits on a
  design that is open but not in the foreground are not saved.
- Capture reports flat nets from its in-memory cache.
- **A library pin with an empty pin number shows as `REFDES.name:<pin name>`**
  in `capture_pin_nets`, and the tool lists the affected parts at the end.
  On TSE2H71, C50 and D15-D22 (`RB520S30T1G.Normal`, `LIBRARY1.OLB`) have pin
  names "1"/"2" and no pin numbers; `GetPinByPinNumber "1"` finds nothing and
  the board shows both pads as `SMD16X16` / `PAD72CIR36D`. The fix is in the
  library part; the tool only makes the gap visible.
- **Flat-net tools raise an error instead of reporting 0 nets** when Capture
  has no active design (a previous flat-net query switched it away, or the
  design was opened projectless). Open the `.opj` with `capture_open_design`
  and retry; after that the MCP restores the design after each flat-net query.

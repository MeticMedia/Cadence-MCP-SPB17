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

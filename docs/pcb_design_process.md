# Schematic-to-fab process with checks

**v1.0, final.** The owner's decisions are in the last section and applied in the stages.

OrCAD Capture CIS 17.4 + Allegro PCB Editor 17.4 (Windows), driven through the Capture Tcl
bridge, the Allegro SKILL bridge, Cadence batch tools and Python.

This document is deliberately design-neutral. It names no board, refdes, net or part number.
Failures are described as failure modes; every one of them is something that really happened in
this workflow, and each check below exists because a specific self-consistent-but-wrong design
got past the checks that were there before it.

## How to read it

Each stage lists **Inputs → Actions → Checks (pass criteria) → Failure it catches → Status**.

Status of a check:

| Tag | Meaning |
|---|---|
| **EXISTS (repo)** | Generic tool in this repo; path given |
| **EXISTS (project)** | Works today, but lives as a project-local script beside a board. Described by role, to be recreated (or promoted to the repo) for the next board |
| **MANUAL** | Done by a person or ad hoc by the agent; no script |
| **PROPOSED** | Does not exist. A gap |

A statement that has not been confirmed by running it is marked "(unverified)".

## Five rules that apply at every stage

1. **A design that agrees with itself is not a design that agrees with the part.** DRC, netlist
   compare and pad audits all compare the design with itself. Only the manufacturer's drawing can
   catch a symbol whose pin numbers mean something else, or a footprint at the wrong pitch. The
   datasheet facts are written down once, in a rules file, and checked by machine.
2. **Check that what is required is present, not only that what is present is good.** Counting
   features in the films that exist says nothing about the film that is missing. Every gate has a
   written manifest.
3. **A success return is not verification.** Read the state back, from disk, in a fresh session.
   For Capture this means close and reopen, or — scriptable — a headless netlist of a *copy* of
   the saved `.DSN` (stage 3). A bridge save has returned OK, rewritten the file and still lost
   every property edit.
4. **Name the quantity that would be non-zero if the artifact were real, and measure that.**
   Features per layer, not layers; holes, not a drill file.
5. **An unconfigured or skipped check must fail loudly, never report pass.** A parked observation
   needs a home (the open-items list in stage 10) or it evaporates.

## Stage map

| # | Stage | Gate to leave it |
|---|---|---|
| 0 | Project setup | bridges answer a real query; board profile and rules file exist |
| 1 | Part selection, datasheet capture | every part has a datasheet record; application limits checked |
| 2 | Library: symbol, footprint, padstack, STEP | every at-risk footprint has datasheet rules and passes them, or a written waiver. **Owner signs the library release** |
| 3 | Schematic entry and properties | BOM properties complete and durable on disk |
| 4 | Schematic checks | audits clean; pin functions on the right nets |
| 5 | Netlist | netlist newer than the design; counts agree; diff is only what was intended |
| 6 | Board ECO (netrev) | import clean on a copy; component diff is only what was intended |
| 7 | Placement | placement checker clean or dispositioned |
| 8 | Routing and pours | after every pass: DRC, dangle, branches |
| 9 | DRC and custom checks (layout freeze) | full check set clean against a recorded baseline |
| 10 | SI / layout review | every finding fixed, waived with a reason, or deferred in writing. **Owner signs the review close** |
| 11 | Fab output and content verification | package verified by content. **Owner signs the package release** |
| 12 | BOM, CPL, assembly package | every copy of every part number agrees; manifest complete |
| 13 | Ordering | lifecycle and stock checked; substitutions fed back. **Owner checks out and pays** |
| 14 | Revision and snapshot discipline | (runs throughout) |

3D / STEP rendering is a side branch off stages 2 and 7; see "Where the 3D pipeline fits".

---

## Stage 0 — Project setup

**Inputs:** a new or branched project folder; this repo checked out.

**Actions**

- Folder convention beside the design: `allegro/` (board, netlist files, `nc_param.txt`),
  `allegro/snapshots/`, `fab/`, `datasheets/`, `automation/` (project-local scripts and the
  per-project datasheet rules file).
- Copy `board.example.json` to `board.json` (gitignored) and fill in the board path, snapshot
  folder, primary/mains nets, mounting holes, aggressor and sensitive nets, symmetry pairs.
- `CADENCE_PCB_REPO` must point at the live checkout of this repo (forward slashes); restart
  Capture and Allegro after changing it.
- Start the bridges. Capture: `package require capCommServer` then start the loopback-only
  server (`bridge/tcl/capBridgeServer.tcl`), then `source` `tcl/pcbWorkflows/pcbWorkflows.tcl`
  and `bridge/tcl/capBridgeQuery.tcl` (the procs are not always loaded at startup).
  Allegro: at the `Skill>` prompt `load("<repo>/bridge/allegro/allegroBridge.il")` then
  `abStart()`, after the board is open.
- If the fabricator publishes a constraint set, load it now with
  `Setup → DesignTrue DFM Wizard` so it checks during layout. Run only against a finished
  board, it found a real defect but also buried the DRC count under hundreds of intentional
  items, so record the intentional items in the baseline up front (decision g).

**Checks**

| Check | Pass | Status |
|---|---|---|
| `python bridge/test_bridge.py` | all offline protocol tests pass | EXISTS (repo) |
| Capture bridge: `python bridge/capture_bridge.py eval "::capBridge::designInfo {}"` | returns the expected design name and counts | EXISTS (repo) |
| Allegro bridge: a real expression, e.g. `length(axlDBGetDesign()->symbols)` | a number. **`--ping` is not a check**: an orphaned helper answers it | EXISTS (repo) |
| Every path in project-local scripts and `board.json` points inside *this* project and at the live repo | grep for the previous project's path returns nothing | **PROPOSED** (see failure below) |
| `netstat -ano` shows port 9020 bound to 127.0.0.1 only | loopback only | MANUAL |

**Failure it catches:** a project branched by copying kept scripts with hard-coded paths, and
the first fab build of the new board was written into the *old* project's fab folder. Also a
stale repo path in an environment variable or a script, which makes tools load nothing or the
wrong code.

---

## Stage 1 — Part selection and datasheet capture

**Inputs:** circuit intent; candidate parts.

**Actions**

- Save the datasheet **and** the mechanical/customer drawing for every part into `datasheets/`.
  For connectors and electromechanical parts the drawing is the document that matters.
- For each part with application constraints, write them into a project "requirements from
  datasheets" note with the quoted sentence and page: minimum input/output capacitance and ESR
  window for regulators, absolute maximum voltages, minimum load, required layout features
  (Kelvin connections, guard rings, thermal copper), polarity. (This note exists as a
  project-local document pattern.)
- Record for each part the facts stage 2 will need: pin-number → pin-function table, lead
  cross-section, recommended hole, pitch and row spacing, body size and height.

**Checks**

| Check | Pass | Failure it catches | Status |
|---|---|---|---|
| Absolute-maximum vs worst case | worst-case rail (high line, light load, transformer regulation) is below abs-max of every part on it, with the calculation written down | a regulator over its input rating at high line | MANUAL (hand calculation) |
| Headroom at worst-case low | regulator input trough minus output is above dropout | rails with no margin at low line | MANUAL |
| **Derated capacitance vs required minimum** | for every ceramic on a regulator input/output/compensation pin: effective C at the working DC bias (and temperature/tolerance) ≥ the datasheet minimum, with margin | a class-2 ceramic output capacitor that met the regulator's minimum on its label and fell below it at DC bias; the same class of error occurred on an input capacitor earlier | **PROPOSED**. Needs a per-part table: required min C, working voltage, chosen part's C-vs-bias figure from the manufacturer's curve. Suggested form: a small table in the rules file plus a script that fails when `C_eff < C_min`, with `C_eff` entered by hand from the curve (do not guess a derating percentage) |
| Capacitor voltage rating vs worst-case rail | rating ≥ worst-case peak with the project's margin | under-rated capacitor | MANUAL |
| **Lifecycle** | no part is EOL / NRND / "not for new designs" at selection time | a part inherited from a previous revision turned out to be end-of-life, and another was missing from its maker's current catalogue | **PROPOSED** as a recorded field (status + date checked) per BOM line; the look-up itself is manual |
| Second source / package risk | noted for any single-source or odd-package part | substitution forced late | MANUAL |

---

## Stage 2 — Library: symbol, footprint, padstack, STEP

This is the stage where the most expensive defects were created, because nothing downstream
compares the library with the part.

**Inputs:** stage 1 records; symbols (.OLB), footprints (.dra/.psm), padstacks (.pad), STEP files.

**Actions**

1. **Symbol.** Pin *numbers* must be the manufacturer's pin numbers for the function shown by the
   pin *name*. Use a polarised symbol for a polarised part (pin 1 = "+"). Check both sections of
   a multi-section or aliased device: variants of one device can share a wrong mapping.
2. **Footprint.** Pin numbers match the drawing; pitch and row spacing match; pin 1 / "+" is
   marked by a distinct pad shape and on silkscreen. Square is the default; use an octagon where
   a square corner would break a clearance rule (an octagon is flat on the diagonals). Body
   outline is the true extent, including any overhang past the board edge for panel-mount parts.
   The procedure for building or correcting a footprint over the bridge is in Appendix A.
3. **Padstack.** Every pin padstack has soldermask openings on each side that has copper; SMD
   pads have paste; through-hole pads have no paste. Where a padstack defines an inner-layer pad, its
   annular ring meets the fab minimum (an inner pad equal to the drill is a defect). A
   through-hole padstack with no inner pads is acceptable, but check plane clearance around
   the hole on the board. Vendor ECAD models are the usual source of missing mask and
   paste. `axlPadstackEdit` cannot fix layers; the working route is create → dump to `.pad` →
   refresh (`docs/allegro_api_notes.md` §12).
4. **Hole size.** Use the datasheet's recommended hole where it gives one. Otherwise the
   finished hole must exceed the lead's **diagonal** (`sqrt(w² + t²)` for a rectangular lead or
   tab) by a margin, with an upper bound that still solders well. Use lead diagonal + 0.15 mm
   as the minimum and + 0.6 mm as the maximum (decision c). **Check which one the drawing dimensions, the lead or the hole.** A callout in
   the board-layout view is the maker's recommended hole or slot and already includes the
   clearance: a round hole that encloses a recommended slot corner to corner is correct as it
   is, and adding lead clearance on top is a mistake. Record in `source` which view each
   number came from.
5. **Vendor-generated parts.** Expect: properties named `Manufacturer_Part_Number` /
   `Manufacturer_Name` instead of the `PART_NUMBER` / `Part Number` / `Manufacturer` trio; pins
   on fractional mils from metric footprints; `PKGDEF_STEP_FILE` naming models you do not
   have.
6. **Write the datasheet rules entry** for the footprint in the per-project rules file
   (`RULES.json` for `bridge/allegro/pin_check.py`): `source` (drawing and revision), `pins`
   (number → function), `geometry` (pin pairs, distance, tolerance, why), `drill_mm` (min, max,
   why).
7. **STEP model**, if wanted: `python bridge/allegro/step_mapping.py set <symdef> <file.step> ...`.
8. **After any pad-size or pad-shape change**, re-run DRC and the datasheet check on the board:
   bigger pads can break spacing rules the old pads met.

**Checks**

| Check | Pass | Failure it catches | Status |
|---|---|---|---|
| **Datasheet rules exist for every at-risk footprint**: every connector, every through-hole part, every polarised part, every tabbed or asymmetric package, every footprint that came from a vendor model or was drawn in-house | rules file has an entry for each, or a written waiver saying why not | see next rows. Note the tool's own coverage check only reports parts whose *footprint already has rules* but which are not listed; a footprint with no rules at all is invisible to it | **PROPOSED** (policy + a small "footprints on the board with no rules entry and no waiver" report). Decided: once built, the fab build fails on an uncovered, unwaived footprint (decision d). Until then, check it by hand before the library release |
| Pin-to-pin geometry vs datasheet: `python bridge/allegro/pin_check.py RULES.json BOARD.brd` | every listed distance within tolerance, per instance | a through-hole footprint whose lead pitch was half as large again as the part's; a terminal block at a rounded metric pitch instead of the true one. Both were inherited unchanged from an earlier revision and no board had been built, so nothing had ever tested them | EXISTS (repo), called by the project fab verify |
| Hole vs lead: same tool with `--drill <excellon>` | finished hole at every ruled pin within `drill_mm` min..max, read from the drill file the fab will use | a plated hole smaller than the pin's diagonal. Also the reverse: a recommended slot size misread as the lead size made correct holes look like zero-margin ones and nearly caused a needless board change | EXISTS (repo). Only runnable once a drill file exists |
| Hole vs lead at padstack level, before any drill file | drill diameter of every ruled pin's padstack within `drill_mm`, read over the bridge (`pin->definition->drillDiameter`, on a board or in a symbol drawing) | the same, caught at stage 2 or 7 instead of stage 11 | **PROPOSED**, method known |
| **1:1 fit check** | each new or changed through-hole or connector footprint printed 1:1 and the real part seated on it | land-pattern errors that survived several revisions only because no board had been built | MANUAL, optional (decision e). Most worthwhile for a part whose drawing leaves something unstated |
| Padstack mask/paste audit | every copper pad has a mask opening; no paste on through pins; every SMD pad has paste (vias exempt: tented) | connector pads and a regulator's pads that would have come back sealed under soldermask — twice, from two different vendor models, because the first occurrence was fixed and never turned into a check | EXISTS (project) inside the fab build/verify script. **PROPOSED:** promote to the repo and run it here, on the library or first placement, not only at fab time |
| Inner-layer pads on plated holes | every inner pad that is defined has a ring ≥ the fab's minimum; where none is defined, plane clearance around the hole is checked on the board | mounting-hole padstack whose inner pad equalled the drill | MANUAL (found by the DesignTrue DFM wizard, not by any script) |
| Symbol pin numbers vs datasheet function | a person reads symbol against drawing for each at-risk part and signs the rules entry `source` | connector symbol pin numbering that did not match the manufacturer's drawing, so signal and return were swapped at two connectors. It passed DRC, the netlist compare, the pad audit and a first layout review | MANUAL here; machine-checked in stage 4 and again in stages 9 and 11 |
| Footprint origin | origin-to-body-centre offset known per footprint | see stage 12 (centroid file) | EXISTS (project) as a printed delta in the centroid script |
| STEP mapping really loaded | `step_mapping.py attachments` lists `STEP3D_<symdef>`; the `axlStepSet` return value alone proves nothing | a mapping that names a file that was never read | EXISTS (repo) |

---

## Stage 3 — Schematic entry and properties

**Inputs:** library; circuit.

**Actions**

- Every placed part carries: `PCB Footprint`, `Value`, `Manufacturer`, and **both**
  part-number properties: `PART_NUMBER` (the one the netlist transfers to the board; it is the
  name listed under `[ComponentDefinitionProps]` in `<CDS_ROOT>/tools/capture/allegro.cfg`) and
  `Part Number` (read by Capture's BOM report and CIS). Capture property names use spaces
  (`PCB Footprint`, not `PCB_Footprint`); a wrong name reads back as empty.
- Write properties over the bridge:
  `python bridge/capture_bridge.py eval "::capBridge::setPartProp {REFDES {PART_NUMBER} {value}}"`
  and the same for `{Part Number}`. Use the `eval` form; the CLI `call` form fails.
- **Persist, then prove it.** `::capBridge::saveDesign` (DBO `SaveDesign`), Capture's Tcl
  `Menu "File::Save"` over the bridge, and Ctrl+S all returned success and rewrote the file
  while leaving a property edit **off** the disk in a controlled test. What persisted it: a
  GUI File → Save in Capture while the project tree showed the design modified (`*`), or the
  documented File → Close → Save and reopen. What sets the modified flag after a bridge write
  is not known. Treat every save as unproven until the disk check below agrees
  (`docs/capture_api_notes.md` §5; decision b).
- **Prove it from disk without a reopen:** copy the saved `.DSN` aside and netlist the copy
  headless (stage 5 command); `pstchip.dat` then shows what a reopen would show.
- Changing `Value` is not cosmetic: it feeds the board's device type, so it is a real ECO.
- Confirm which design the bridge is writing to: a design can be loaded in the session with no
  window.

**Checks**

| Check | Pass | Failure it catches | Status |
|---|---|---|---|
| `python bridge/capture_bridge.py eval "::capBridge::bomAudit {}"` (memory) **and** `PART_NUMBER` in `pstchip.dat` from a headless netlist of a copy of the saved file (disk) | every part has non-empty Value, footprint, Manufacturer; `PART_NUMBER` == `Part Number` on every part; disk agrees with memory | one part-number property correct on every part while the other was superseded on some and absent on most; a checker that read only one reported all clean. Also: memory correct, disk stale after a bridge save | EXISTS (repo) for the dump and the netlister; the equality/emptiness assertion is EXISTS (project) as an "expected BOM" verifier and **PROPOSED** as a generic repo script that needs no expected table |
| Never verify by grepping the `.DSN` | — | strings are interned; the new value appeared in the file after a save that did not persist it, which is exactly what makes the failure look like a success | rule |
| **MPN decodes to Value** | for resistor and capacitor families with a known value code, the value decoded from the MPN equals `Value`; families the decoder does not know are listed as UNVERIFIED, never as pass | a resistor whose `Value` was right and whose MPN encoded ten times that value (generic shape: a 10 k part carrying `…1003` instead of `…1002`). The assembly BOM happened to carry the right number, so the two sources disagreed silently | **PROPOSED**. Start with EIA 3- and 4-digit codes plus R-notation, and a per-family regex table; also decode tolerance, voltage and dielectric where the family encodes them and compare against a `Rating`/`Tolerance` property if present |
| MPN package matches footprint | package code in the MPN is consistent with `PCB Footprint` | right value, wrong case size | **PROPOSED** (same decoder) |
| Polarised parts use polarised symbols | every electrolytic/tantalum/diode symbol has a defined "+"/anode pin number matching the footprint's marked pad | polarised capacitors drawn with a non-polarised symbol went onto the board reversed relative to the footprint's "+" pad | MANUAL; machine-checkable through the rules file (`"+"` function → expected net) once entries exist |

---

## Stage 4 — Schematic checks

**Inputs:** saved design whose disk state is confirmed: reopen, or the stage 3 disk check.

**Actions and checks**

| Check | How | Pass | Status |
|---|---|---|---|
| Capture DRC | Tools → Design Rules Check (GUI) | no errors; warnings read; run with the project's saved, version-controlled settings (decision i) | MANUAL |
| Pre-netlist audit | `::capBridge::runWorkflow preNetlistCheck` (also `bomScrubber`, `netNamingAudit`, `hsNetAudit`) | no errors. Known issue: `::pcbWorkflows::_getRefDes` in the deployed package returns `?` for every part; use the bridge's own refdes helper results and treat "unannotated" findings with suspicion | EXISTS (repo) |
| Hanging wires, orphan nets | `::capBridge::hangingWires`, `::capBridge::nets` (pin counts) | no wire end on nothing; no net with one pin unless intended and listed | EXISTS (repo) |
| **Pin function → net, at schematic level** | take `::capBridge::pinNets` (`net → REFDES.PIN`) and evaluate the same datasheet rules file used by `pin_check.py`: each ruled pin function must be on the expected net | all ruled functions on expected nets | **PROPOSED**. This moves the connector-pin-swap catch from fab time to before the netlist. Needs a small adapter (the rules are keyed by footprint pin number, which is what `pinNets` returns) |
| Intended-change verification | for a deliberate rewire, write the expected `REFDES.PIN → net` table and compare against `pinNets`; two-terminal parts may be listed as symmetric | exact match | EXISTS (project) as a one-off script pattern; worth a generic "expected pin-net table" runner |
| Function / performance check | calculation or simulation from the as-built connectivity (not from what the schematic is believed to say) | meets the design target at the stated frequency/condition | EXISTS (project) pattern |
| Durability | all of the above run on a design whose disk state is confirmed: closed and reopened, or passed the stage 3 headless disk check | — | rule |

**Failure it catches:** in-session reads describe memory, not the file. Net tables are cached at
load: after a rename or a new wire the flattened net list did not change until the design was
reopened, and two wrong conclusions were drawn from the stale table.

---

## Stage 5 — Netlist

**Inputs:** checked design, saved (stage 3 procedure).

**Actions** — either route; the headless one is scriptable and reads the file on disk.

- **Headless**: write into a new, dated folder (never over the previous netlist):

  ```
  pstswp.exe -pst -d <design.dsn> -n <netlist dir> -c <CDS>\tools\capture\allegro.cfg ^
             -v 3 -l 255 -s "" -j "PCB Footprint" -hpath "HPathForCollision"
  ```

  `-l` is the maximum part-name (`DEVICE_TYPE`) length. `-l 31` truncated every device name and
  added `_1` suffixes on collisions; `-l 255` produced a `pstxnet.dat` byte-identical to the GUI's.
  `pstswp` does **not** write `pstcmdb.dat`, which netrev requires on a Constraint-Manager-enabled
  design (stage 6). The GUI netlist packs its pst files, including `pstcmdb.dat`, into
  `pstdedb.cdsz`, a plain zip.
- **GUI**: Tools → Create Netlist, **PCB** tab, output directory `allegro`. Under automation,
  mouse input to Capture has been intermittently ignored while keys still worked; prefer the
  headless route or Capture's Tcl `Menu "<menu>::<item>"` command over clicks (it runs the
  command; it is not proof that a save persisted).

**Checks**

| Check | Pass | Failure it catches | Status |
|---|---|---|---|
| Netlister log | 0 errors, 0 warnings (or each warning read and accepted) | aborted or partial netlist | MANUAL |
| Freshness | `pstxnet.dat`, `pstxprt.dat`, `pstchip.dat` are newer than the last design save | importing yesterday's netlist | **PROPOSED** (trivial script) |
| Counts | parts and nets in the netlist equal `designInfo` / `pinNets` from the reopened design | truncated netlist | **PROPOSED** |
| Netlist diff vs the previous netlist | only the intended pins/nets/devices changed. For a property-only change, `pstxnet.dat` must be identical apart from its timestamp line | an unintended rename or a dropped connection riding along with an ECO; a netlister option change (part-name length) silently renaming every device | MANUAL (done ad hoc); **PROPOSED** as a script |
| `PART_NUMBER` present in `pstchip.dat`/`pstxprt.dat` for every part | none blank | board gets no part number while the schematic BOM looks complete | **PROPOSED** |
| **The netlist carries the intended change**: before netrev, grep `pstchip.dat` for the changed property (`PART_NUMBER=`; `JEDEC_TYPE=` for the footprint) | the new value is there for every changed part | a netlist built right after a save that "succeeded" still carried the old footprints; an ECO from it would have changed nothing while every log said OK | MANUAL |

---

## Stage 6 — Board ECO (netrev)

**Inputs:** fresh netlist (a new dated folder for a headless netlist, or `allegro/` for a GUI
one); the live board, saved.

**Actions**

1. Snapshot: `python bridge/allegro/snapshot.py` (dated copy keyed to the repo commit; `-dirty`
   if the tree is dirty). Also copy the schematic aside before any schematic ECO.
2. Copy the board. **Batch tools refuse a board Allegro holds open**, so the ECO runs on a copy
   that Allegro does not have open.
3. From the `allegro` directory: `netrev -i <netlist dir> <copy>.brd < /dev/null` (Ripup etch:
   No). Never `netrev -h`: it waits on a prompt. On a Constraint-Manager-enabled design netrev
   stops with `SPMHNI-342` unless `pstcmdb.dat` is in the netlist directory; it leaves the board
   untouched when it stops. In a headless flow, extract `pstcmdb.dat` from the last GUI
   netlist's `pstdedb.cdsz`. That copy is valid only if Constraint Manager constraints have not
   changed since; if they have, run a GUI netlist.
4. Open the copy, place anything the import left unplaced, re-route what changed (stage 8), run
   the stage 9 checks, save. When a footprint changed, netrev ("Ripup symbols: Always") places
   the new symbol at the old origin and rotation: re-route to the new pads, run the netless
   sweep and DRC, and re-check any spacing rule the bigger pads now approach.
5. Promote: close the board in Allegro, replace the live board with the copy, reopen.

**Checks**

| Check | Pass | Failure it catches | Status |
|---|---|---|---|
| netrev log | 0 errors, 0 warnings; "Ripup etch: No" | silent partial import; etch ripped | MANUAL |
| Component/pin diff, old board vs new: extracta `COMPONENT_PIN` (refdes, pin, net, x, y, footprint) and `COMPONENT` (device, part number, value, x, y, rotation, mirror) on both | only the intended refdes, devices, part numbers and pin nets differ; everything else identical | an ECO that changed more than intended | MANUAL (done ad hoc); **PROPOSED** as a generic repo script (the pin view already exists inside `pin_check.py`) |
| Full-geometry diff, old board vs new (extracta `FULL_GEOMETRY`) | for a property-only ECO: identical except device text on assembly layers | etch or shapes disturbed by the import | MANUAL (done ad hoc); **PROPOSED** with the above |
| Netless copper sweep | no cline or via without a net, other than mounting-hole vias | the import leaves copper of deleted nets on the board with no net; net-based queries never list it and it throws spacing DRCs against new routing | EXISTS (repo): first pass of `dangle_check.py` |
| Unplaced parts | none | new part silently left off the board | MANUAL (`axlDBGetDesign()->components` vs placed symbols) |
| Exactly one live board file | no second copy in another folder | Allegro changed directory during a project re-association and saved a second board; two copies drifted | MANUAL. The association is the design property `ORCADCAPTURE_OPJ_PATH` (relative path); set it rather than browsing |
| Board `PART_NUMBER` vs schematic | equal for every part (it lives on the component definition, shared by every refdes using it) | board keeps the part numbers of the last import, not the schematic's | EXISTS (project) reader/writer; part of the **PROPOSED** all-copies diff in stage 12 |

Note: the board's `DEVICE_TYPE` is composed at import from source package, footprint, `Value`
and `PART_NUMBER`. It cannot be edited on the board, but a netrev after the schematic is synced
rebuilds it. A board-only `PART_NUMBER` write leaves it stale, and a substitution that keeps
an old orderable string in `Value` keeps that string in `DEVICE_TYPE`. It is a label; the BOM is
the authority and the fab README must say so.

---

## Stage 7 — Placement

**Inputs:** imported board; `board.json`; the stage 1 layout requirements.

**Actions**

- `python bridge/allegro/text_view.py place` to hide the component-text clutter a fresh import
  turns on.
- Move parts with `axlTransformObject` (not the interactive `move` command). Rotating a two-pad
  part 180° about its **body centre** swaps its pins in place.
- **Clines do not follow parts.** Every move is followed by the dangle check.

**Checks**

| Check | Pass | Status |
|---|---|---|
| `python bridge/allegro/place_check.py` | DRC count equals baseline; every part inside the place keepin or dispositioned; no body overlap; mains creepage ≥ the project limit to non-primary pins and mounting holes; aggressor-to-sensitive-net distances reported per channel; channel pairs at matching offsets | EXISTS (repo). Known false alarm: keepin margin uses `sym->bBox`, which includes assembly text. **Its creepage line is a coarse screen:** it reports pin-centre distances, and one pin-to-mounting-hole pair read comfortably over the limit centre-to-centre while DRC reported an edge gap under the rule. The gate for mains edge clearance is the Constraint Manager spacing rule, checked by DRC |
| Intentional violations recorded | each known-intentional marker (e.g. a panel-mount connector overhanging the edge) is in the baseline with its reason | MANUAL |
| Datasheet layout requirements | each item from the stage 1 note is satisfied or dispositioned | MANUAL |
| Mechanical fit | connector positions, mounting holes, heights against the enclosure; STEP view if models are mapped | MANUAL / optional 3D |
| Assembly: polarised parts orientation consistent or flagged; fiducials decided | noted in assembly notes | MANUAL |

---

## Stage 8 — Routing and pours

**Inputs:** placed board.

**Rules while routing over the bridge**

- The board must be at **no active GUI command**. With a command active, writes return `nil`
  silently. When a write returns `nil`, test the save call first.
- Endpoints come from `pin->xy` read at the moment of routing (print with `%.4f`), never from a
  document or a rounded table. A cline ending inside a pad but not on its exact point is not
  connected.
- `axlDBCreateLine` returns `(l_dbids g_flag)`, not a dbid, and splits existing clines at
  junctions: re-read by geometry, not by handle.
- Any script that creates copper has an idempotence guard; duplicate coincident copper is
  invisible to every check except the object count.
- No loop against the live database without an iteration cap.
- SMD pins on a plane net: `python bridge/allegro/route_to_plane.py --net <NET>` (plan), then
  `--apply`. Paired channels get one shared offset.
- Pours: convert to dynamic in the GUI; a dynamic shape cannot be deleted from the bridge; vias
  trigger the dynamic update, clines do not; `axlDBCreateShape` needs the first vertex repeated.
- Save with `axlSaveDesign(?noConfirm t)`, always with the flag (Appendix A); snapshot at
  milestones.

**Checks — after every routing pass and every part move**

| Check | Pass | Failure it catches | Status |
|---|---|---|---|
| `axlDRCUpdate(t)` then `axlDRCGetCount()` | equals the recorded baseline. Do not use `length(design->drcs)`: it is a cached list | stale DRC after a constraint edit or GUI work, in either direction | EXISTS (repo notes; `skill/pcbDrcAudit.il` for the breakdown) |
| `python bridge/allegro/dangle_check.py` | no NEAR-MISS, no floating endpoint, no netless cline | a supply rail open at a regulator pin by a fraction of a mil while DRC and unconnected both read 0; traces left behind by a part move | EXISTS (repo) |
| Per net: `unconnected == 0` and `nBranches == 1` | all nets | copper with no pin on it; an orphan via adopted by a pour | MANUAL over the bridge; **PROPOSED** to fold into `dangle_check.py` output |
| Expected unconnected count recorded after each pass on a partly routed board | matches | new breakage hiding inside an existing backlog | MANUAL |
| Dynamic shapes up to date; void count either side of a change | as expected | pour not updated; foreign via voiding a reference plane | MANUAL (`axlDBDynamicShapes(t)`) |
| Min width / neck rules | DRC record `expected`/`actual` read for any neck violation | long narrow run flagged as "Maximum Neck Length" | MANUAL |

---

## Stage 9 — DRC and custom checks (layout freeze gate)

Run the whole set on the saved board, from disk where the tool allows it.

| Check | Command | Pass | Status |
|---|---|---|---|
| DRC | `axlDRCUpdate(t)`; `axlDRCGetCount()`; `pcbDrcAudit()` | equals the written baseline of intentional markers, each with a reason | EXISTS (repo) |
| Dangling copper, netless copper | `dangle_check.py` | clean | EXISTS (repo) |
| Connectivity | every net one branch, zero unconnected | clean | MANUAL / PROPOSED (stage 8) |
| Placement | `place_check.py` | clean or dispositioned | EXISTS (repo) |
| Silkscreen | `python bridge/allegro/silk_check.py` (report); `--clean --dry-run` before `--clean`; `--fix-overlap` for text collisions | only REF DES and package-geometry (pin-1) text on silkscreen; no text over pads; no silk text over silk text; every part has a refdes. Silk text over another part's outline is reported as advisory | EXISTS (repo). It once counted assembly-layer text as silkscreen; that filter is fixed |
| Silkscreen, remaining | body-outline ink crossing the part's own pads; text past the board edge | none, or the fab README asks for silk clipping | **PROPOSED** |
| Schematic ↔ board netlist compare | fresh netlist vs extracta `COMPONENT_PIN` of the board, pin by pin | same parts, same devices, every connected pin on the same net | MANUAL (done ad hoc); **PROPOSED** as a repo script, now that the netlist can be made headless |
| **Datasheet pin functions and land patterns** | `python bridge/allegro/pin_check.py RULES.json BOARD.brd` | 0 failures; coverage report empty | EXISTS (repo), called by the project fab verify |
| Pad mask/paste audit | project fab script's pad audit | 0 defects | EXISTS (project) |
| Fabricator DFM rules | DesignTrue DFM with the fab's constraint set, on a **copy** if it was not loaded from the start | each finding dispositioned | MANUAL |
| Minimum trace, spacing, drill, hole count | measured from extracted geometry | recorded for the fab README (stage 11) | EXISTS (project) method |

**Failure it catches:** each of these exists because DRC count and unconnected count both read
clean on a board with the corresponding defect.

---

## Stage 10 — SI / layout review

An independent look at the frozen layout, on a **copy** of the board (display changes are stored
in the `.brd`).

**Actions** (all exist as project-local review tooling)

1. `extracta -q <ABSOLUTE path to board> <view>.cmd <out>.txt` for full geometry, layers and
   components.
2. Build a geometry model (traces, vias, pads, planes with voids) from the extract; short scripts
   over it check: a reference plane under every signal trace; same-layer coupling between
   sensitive and aggressor nets; victim/aggressor distances; decoupling placement; mains
   clearance.
3. Return-path study: a resistive model of the return pours, reporting volts per amp at the
   sensitive input reference for each return-current path.
4. Scripted, named Allegro views over the bridge for the report (layers, framing, highlights),
   restoring visibility and palette afterwards.
5. The repo checkers from stage 9.
6. **Datasheet check of every part-specific assumption, connector pinouts first.**

**Checks**

| Check | Pass | Status |
|---|---|---|
| Reference plane under every trace; coupling; aggressor distances; decoupling; mains clearance | no finding, or dispositioned | EXISTS (project) |
| **Ground / return topology review** | a written answer for: where each return current flows; where returns join (star point) and the shared-impedance voltage that results at the input; which mounting holes bond which net to chassis and why; what happens with the board in its enclosure | EXISTS (project) solver; the *checklist* is **PROPOSED**. Open items of exactly this kind (chassis bonding of mounting holes on two different return nets; input ground star shared impedance) were still open at the last review |
| Datasheet re-check | every rules-file `source` re-read against the placed part | MANUAL; this is where the connector pin swap was finally caught — by a person reading a drawing. Stages 2, 4, 9 and 11 now exist so that it does not depend on this step |
| **Open-items list** | every finding is FIXED (with the ECO reference), WAIVED (with reason, by the owner) or DEFERRED (with the revision it is deferred to) | **PROPOSED** as a file per board revision. A defect was once noticed, parked verbally and never revisited until another tool rediscovered it |

**A model's measurement is a claim about the model.** A geometry model drew an octagon pad as
its bounding square and reported a mains clearance under the limit; DRC and the true aperture
shape (the Gerber `P` polygon aperture, with its vertex angle) showed the clearance was met.
Two rules: before trusting new numbers, re-run the measuring method on the previous revision and
reproduce its published numbers; when a model and DRC disagree, check the true shape before
acting.

Any fix loops back to the stage it belongs to (3 → 5 → 6 → 8 → 9 for a schematic change).

---

## Stage 11 — Fab output and content verification

**Inputs:** frozen, saved board; `nc_param.txt` beside it (written by Allegro: Export → NC
Parameters; `ENHANCED_EXCELLON YES`, and `TOOL-SELECT YES` edited in by hand); film definitions
in the board.

**Actions** — one project "fab build and verify" script, never by hand:

1. **Save in Allegro first**, then copy the live board into the fab folder. A copy taken before
   the save exports yesterday's board and verifies perfectly.
2. Stage `nc_param.txt` next to the copy; fail if missing.
3. `artwork.exe <copy>` and `nctape.exe <copy>` in the Gerber folder;
   `ipc2581_out.exe <flags> -o <name> <copy>` in the fab folder.
4. Verify (below). The build is not done until verify passes; `--verify` re-checks what is on
   disk without rebuilding.

**Checks** (all inside the verify step unless marked)

| Check | Pass | Failure it catches | Status |
|---|---|---|---|
| Features per layer in the IPC-2581 (`<Set>` count per `LayerFeature`) | each required layer above a floor set well below the real value; current values printed | a package declared good three times — components, BOM items, nets, stackup all correct — with one Set per copper layer, i.e. no copper | EXISTS (project) |
| Required films present | every film in the written list exists, **including the board outline** | a package whose existing films all verified and which had no outline film | EXISTS (project) |
| Films that must contain strokes do (`D01` count > 0 in the outline) | > 0 | an outline file with a header and no geometry | EXISTS (project) |
| Poured layers contain `G36` regions | ≥ 1 per plane/pour layer | a plane layer shipped bare | EXISTS (project) |
| Drill count: explicit coordinates **plus `R` repeats** equals "Total holes" in `ncdrill.log`; file has `M48` header, units and tool codes | equal; header present | a drill file with no header, units or tools because `nctape` did not find `nc_param.txt` and silently used defaults | EXISTS (project) for the count; header presence is implied by the hole-size reader and should be an explicit assert (**PROPOSED**) |
| Pad mask/paste audit on the fab copy | 0 defects | pads sealed under mask; paste on through-holes | EXISTS (project) |
| Datasheet pin/geometry/hole check on the fab copy with the real drill file | 0 failures | pin swap; wrong pitch; undersized hole | EXISTS (repo tool, called by the project script) |
| Cross-format agreement: IPC polygon count vs Gerber `G36` count per layer | same story | one format broken | MANUAL; **PROPOSED** |
| **Diff against the previous package** (order-insensitive per film; drill; IPC) | differences confined to the areas the change log says changed. Method: compare sets of flashes and draws per film, keyed by aperture **definition**, not D-code number, and follow `G02`/`G03` arcs. New pad sizes renumber apertures, and an ignored arc shifts the next segment's start; either makes untouched copper look changed | an export that changed something nobody intended | MANUAL (done ad hoc); **PROPOSED** as a script |
| Independent view of the Gerbers and drill in a viewer that is not Allegro | a person looks at every layer once per release | anything the counters cannot see (wrong polarity, offset drill) | MANUAL; **PROPOSED** as a named step |
| README numbers (min trace, min spacing, hole count, min drill, clearances) | re-measured from extracted geometry for this revision, not carried over. The method must first reproduce the previous revision's published numbers; a result that disagrees with DRC is checked against the true pad shape before it is acted on (stage 10) | prose stating the previous revision's numbers; a false clearance alarm from a pad modelled as its bounding box | EXISTS (project) method, MANUAL trigger |

Decoding cautions when writing or reading these checks: Excellon repeat codes and the `FORMAT`
declared in the header (read it; do not assume); Gerber omits repeated coordinates, so a grep
for full `X…Y…` pairs undercounts. Both have produced a confident false "this is broken".

---

## Stage 12 — BOM, centroid file, assembly package

**Source-of-truth policy (decision a).** The hand-maintained
**assembly BOM is the authority for manufacturer part numbers**, because distributor
substitutions land there first. The BOM and centroid generators rebuild from the *board*, so
**the schematic and board must be synced to the BOM before either generator is run**, or they
restore superseded part numbers.

**Count every copy of a part number.** Besides BOM, schematic (two properties), board, IPC-2581
and centroid file, a project script may hold its own "expected" table — and may *write* it into
the schematic. Such a table carried an MPN that decoded to ten times the part's value and pushed
it into the schematic; the BOM was right. Every hand-kept table is a source that drifts and
belongs in the diff below, or should be deleted in favour of reading the BOM. Spreadsheet
copies of the BOM count too: one carried a footprint-name typo that the CSV did not.

**Actions**

1. After any substitution: update the assembly BOM with a change note → write `PART_NUMBER` and
   `Part Number` in Capture (stage 3 procedure: GUI save with the design shown modified,
   disk check, re-audit) → update the board's
   component-definition `PART_NUMBER` (bridge write, or the next ECO).
2. Centroid file from the fab copy via extracta. Position is the **body centre**, not the symbol
   origin: mean of pad centres for symmetric packages, body outline centre for tabbed or
   asymmetric ones. State the rotation zero convention and ask the assembler for their sign
   convention. Provide mm and mil.
3. Assembly BOM with mount type (SMT/TH) per line, quantities per board, DNP explicit.
4. Assembly notes: polarity conventions, mixed-orientation polarised parts, hazardous-voltage
   areas, large thermal pads, things that look wrong and are intentional, what is not supplied.
5. Package script: check the manifest, then write the versioned archive.

**Checks**

| Check | Pass | Failure it catches | Status |
|---|---|---|---|
| **MPN diff across every copy: assembly BOM ↔ schematic (`PART_NUMBER` and `Part Number`) ↔ board (compdef `PART_NUMBER`) ↔ IPC-2581 ↔ centroid ↔ any spreadsheet copy of the BOM ↔ any script-held expected table**, per refdes | all equal; any difference is an error the operator must resolve by saying which is right | schematic and board carrying pre-substitution part numbers while the BOM was right; a centroid file whose part-number column disagreed with the BOM on many lines; a superseded part number surviving in the property the netlist reads; a regenerated centroid file silently restoring old part numbers from a stale expected table | **PROPOSED** as one script; MANUAL (done ad hoc) once across all copies. Pieces exist (project): schematic-vs-expected verifier, board-vs-expected reader, BOM-vs-centroid cross-check |
| MPN decodes to Value, run on the BOM too | as stage 3 | value/MPN mismatch entering through the BOM side | **PROPOSED** |
| BOM refdes set == centroid refdes set == placed components on the board | identical | a part placed but not on the BOM, or the reverse | EXISTS (project) for BOM vs centroid; board leg **PROPOSED** |
| Centroid origin delta printed per part | large deltas explained (pin-1-origin footprints, tabbed parts) | a centroid file built from symbol origins that would misplace most chip parts by half a body while every IC, and so every spot check, was correct | EXISTS (project) |
| Package manifest: every required file present and above a plausible minimum size | all present | a package shipped with no BOM; a drill file that was "present" and empty of content | EXISTS (project) |
| Forbidden files absent (`.brd`, `.dsn`, logs, nested archives, `name,1` backups) | none | design database leaving with the package | EXISTS (project) |
| Prose drift guard: counts stated in the README are parsed back and must equal the BOM | equal | a README carrying several wrong numeric claims | EXISTS (project) |
| Revision string identical in README, notes, archive name; superseded packages named | equal | a vendor quoting from an old package | MANUAL; **PROPOSED** to add to the manifest check |

---

## Stage 13 — Ordering

**Inputs:** verified assembly BOM; build quantity and spares policy (kept in the project's
ordering note, not here).

**Actions**

- Generate the purchasing list **from** the assembly BOM (quantity × boards + spares rule);
  never maintain a second hand-edited BOM.
- The agent may search and fill distributor carts. **The owner reviews the cart, checks out and
  pays.** The agent does not place orders.
- Any shortage, backorder or EOL found here is a substitution: go back to stage 12 action 1, and
  to stage 1/2 if the package, dimensions, voltage, dielectric, tolerance or pinout differ.

**Checks**

| Check | Pass | Failure it catches | Status |
|---|---|---|---|
| **Lifecycle and stock at order time**, per line | active; in stock for the needed quantity; date checked recorded on the BOM line | a part that was already end-of-life in the design; a part number that no longer existed in the maker's catalogue; backordered parts forcing late substitutions | **PROPOSED** as recorded fields; look-up is manual or via distributor pages |
| Substitute equivalence | same footprint and lead pitch; body size and height fit; voltage ≥; dielectric/tolerance/power ≥; temperature grade acceptable; re-run MPN-decodes-Value and, for capacitors on regulators, the derating check | a substitute that is "the same value" and does not fit or does not meet the requirement | MANUAL; **PROPOSED** checklist line in the BOM change note |
| Cart vs purchasing list | every line present, quantity equal, MPN string exactly equal (suffixes matter: packaging, grade, lead-free) | wrong variant ordered | MANUAL; **PROPOSED** (export cart, diff) |
| All-copies MPN diff re-run after substitutions | clean | drift, again | PROPOSED (stage 12) |

---

## Stage 14 — Revision and snapshot discipline (throughout)

| Practice | Detail | Status |
|---|---|---|
| Board snapshot before any ECO, bulk edit or risky script, and at milestones | `python bridge/allegro/snapshot.py`; name carries date-time and repo commit | EXISTS (repo) |
| Schematic copy before any schematic ECO | dated copy of the `.DSN` | MANUAL |
| Work on copies for batch tools; promote deliberately | stages 6 and 11 | rule |
| One live board, one live schematic | check after any re-association or "save as" | MANUAL |
| Scripts in git; the board is not | binary that changes every save; pairing is by snapshot name | rule |
| Change log per board revision | what changed, why, which checks were re-run, what is known and not changed | EXISTS (project) pattern |
| Package revision bump on any change to copper, drill, BOM or notes; README says what changed and what is superseded | — | EXISTS (project) pattern |
| After any change, re-enter the flow at the earliest affected stage and run every gate after it | a schematic change re-runs 3–6, 8–12 | rule |
| A defect fixed once becomes a check | every incident ends with a row in this document | rule (the mask-opening defect recurred because its first fix did not become one) |

## Where the 3D / STEP pipeline fits

Not a gate. Two uses:

1. **Stage 2 / 7, optional mechanical check.** Map STEP models per package
   (`step_mapping.py set|apply`), confirm with `attachments`, open the 3D Canvas to look at
   connector overhang, heights and body collisions. The canvas does not pick up mapping changes
   while open: close and reopen it.
2. **After stage 9 or 11, presentation renders.** 3D Canvas File → Export → OBJ;
   `step_mapping.py dump placement.json`; then `render3d/render_board.py test|stills|turntable`
   and `render3d/make_video.py`. Per-instance differences (two colours of one device) use
   pin-less mechanical symbols (`step_mapping.py mech`). They have no DRC or netlist effect but
   are extra symbols on the board, so **renders are made on a render copy of the board, never
   the live one**. `board_anim.py` films a build using display overrides only and never saves.

---

## Appendix A — Known tool quirks

**Capture bridge (port 9020)**

- Server binds all interfaces by default and has no authentication; use
  `bridge/tcl/capBridgeServer.tcl` for loopback only.
- Procs are not always loaded: `source` `pcbWorkflows.tcl` then `capBridgeQuery.tcl`. The CLI
  `call X` form fails; use `eval "::capBridge::X {args}"`.
- One line per request and per response; every remote proc takes exactly one argument and
  returns (never `puts`) its data; never `return` inside a `catch` body.
- `info body` is disabled; it cannot tell you what is loaded.
- `PlaceWire` kills Capture from a socket; use `DboPage_NewWireScalar`. `DboSession_RemoveDesign`
  crashes Capture. A wrong-typed pointer to an object method kills Capture; `catch` does not
  help.
- In-session reads are cached; only close-and-reopen (or a headless netlist of a copy of the
  saved file) tells the truth.
- Neither `::capBridge::saveDesign` nor `eval 'Menu "File::Save"'` reliably persists property
  edits (both failed a controlled test); a GUI File → Save with the design shown modified (`*`)
  did. Capture's Tcl `Menu "<menu>::<item>"` does run menu commands from the bridge, but "it
  ran" is not "it saved".
- Two part-number properties, two spellings; write and assert both.
- A `catch` with a plausible default turns API misuse into confident wrong data (`?` as a
  refdes). Prefer defaults that cannot be mistaken for real values.
- One `bomAudit` call instead of per-refdes reads: per-property reads are slow enough to turn a
  full audit into tens of minutes.

**Capture GUI automation**

- Mouse input to Capture has been intermittently ignored under automation (menus, project tree)
  while keyboard accelerators (Alt+F …) still worked, and a menu item selected by keyboard has
  ignored Enter. Prefer the Tcl `Menu` command over the GUI where one exists.
- Zoom Area mode sticks until Escape.
- Select a part by clicking its filled graphic. `v` mirrors vertically.
- Create Netlist: Tools → Create Netlist, PCB tab, output directory `allegro`.

**Allegro SKILL bridge (port 9030)**

- Start with `abStart()` typed after the board is open; the copy started from `allegro.ilinit`
  at launch does not service requests. `--ping` is answered by the helper even when SKILL is
  dead; test with a real expression. Kill a dead helper before restarting.
- An active GUI command silently discards writes.
- Any modal dialog freezes the bridge (`__TIMEOUT__`). `python bridge/allegro/dialogs.py` lists
  every dialog on the desktop with its owner — the blocking dialog is not always a window of the
  process you are watching.
- **Always save with `axlSaveDesign(?noConfirm t)`.** Plain `axlSaveDesign()` raised "File
  exists, overwrite?" and blocked the bridge; with the flag, every board and symbol save ran
  with no prompt. Saving under a different name with the flag is (unverified).
- **Run `dialogs.py` after every `axlOpenDesign`.** A modal appeared once during a design
  switch even with mode `"wf"` and had to be answered by hand.
- One line per exchange; an oversized response desynchronises the channel permanently
  (`skill abStop()` / `skill abStart()` to recover). Filter in SKILL.
- `axlReportGenerate` blocks the bridge despite its quiet flag. `axlShell` returns `t` for a
  command that does not exist. `t` is a reserved variable name. `arglist`/`boundp` need a quoted
  symbol.
- `axlDRCUpdate(t)` needs its argument; `design->drcs` is cached; use `axlDRCGetCount()`.
- Multi-line paste at `Command:` runs only the first line, with no error. `load()` is not valid
  at `Command:`.
- Screenshots: frame with aspect pre-fit; `PrintWindow` returns black for the canvas, so grab
  from the screen with the window topmost; ctypes `SetWindowPos` needs declared argtypes on
  x64 or topmost silently fails; restore the user's window layout afterwards
  (`bridge/allegro/winlayout.py save|restore`).
- 3D Canvas has no camera API and its OBJ export drops STEP colours.

**Building or correcting a footprint over the bridge**

- Copy an existing `.dra` to the new name and `axlOpenDesign(?design <path> ?mode "wf")` it in
  the running editor (not `axlOpenDesignForBatch`, which has crashed on `.dra`). A drawing from
  an older release raises an upgrade confirm that blocks the bridge until answered; opening a
  board from a sub-folder raises "Capture project … not found, select another?", answer No.
- Check the drawing's units first (`axlDBGetDesignUnits()`); vendor drawings are often mm.
- Clear it: select-all only finds visible objects, and `design->pins` keeps deleted pins until
  `axlDBTransactionCommit(axlDBTransactionStart())`. Rebuild with `axlDBCreatePadStack`,
  `axlDBCreatePin`, `axlDBCreateLine`, `axlDBCreateRectangle` (place bound), `axlDBCreateText`.
- Padstacks built in a symbol drawing only have the drawing's layers (TOP/BOTTOM): no inner
  pads. Acceptable for through-hole; check plane clearance on the board afterwards.
- `axlSaveDesign` and `axlCompileSymbol` write to the editor's **working directory**, not the
  library folder the `.dra` came from; move the files, or a stale copy may shadow them.
- Swap the footprint on the board by changing `PCB Footprint` in the schematic and running the
  netlist ECO (stage 6); the new symbol lands at the old origin and rotation. Design the
  footprint's origin so the re-route is minimal.
- Re-routing: after deleting a cline segment the rest of that cline can go with it, or survive
  as **netless** copper invisible to per-net queries. Re-list after every delete, and finish
  with the dangle check's netless sweep.
- Changed pad sizes can break spacing rules the old pads met (a mains-to-mounting-hole rule was
  hit by a square pad's corner). An octagon is flat on the diagonals and still marks pin 1.

**Batch tools**

- They refuse a board Allegro holds open: always a copy.
- `netrev -i <netlist dir> <copy>.brd` from the `allegro` directory with stdin from
  `/dev/null`; never `netrev -h`. A Constraint-Manager-enabled design also needs `pstcmdb.dat`
  in the netlist directory (`SPMHNI-342` otherwise).
- `pstswp` netlists headless from the file on disk; use `-l 255` (stage 5).
- `extracta` needs an **absolute** board path when run from another working directory; a path it
  cannot open makes it wait on the console forever. Always pass `stdin=DEVNULL` and a timeout.
  A `COMPOSITE_PAD` view with a condition line hung; hole sizes are read from the Excellon file
  instead, or per padstack over the bridge (`pin->definition->drillDiameter`).
- `nctape` finds `nc_param.txt` through `NCDPATH` relative to where it **runs**; without it the
  drill file has no header, units or tool codes and only the log says so.
- `axlOpenDesignForBatch` on a `.dra` has crashed the editor repeatedly.
- The install is base 17.4 with no hotfix; several listed hotfix fixes overlap the failures seen
  (batch `.dra` open, netlist import, hangs).

---

## Appendix B — Proposed checks, in build order

1. All-copies MPN diff (BOM ↔ schematic ↔ board ↔ IPC-2581 ↔ centroid ↔ spreadsheet and script
   copies). It closes the most frequent failure, and most of the code exists in project-local
   form.
2. Rules-coverage report: every at-risk footprint has a rules entry or a waiver. Without it the
   datasheet check protects only the parts someone remembered.
3. Schematic-level pin-function check from `pinNets` with the same rules file: the earliest
   possible catch of a pin-numbering error.
4. Padstack-level hole check over the bridge, so hole size is tested before a drill file exists.
5. MPN-decodes-Value (and package) decoder with an explicit UNVERIFIED class.
6. Scripted ECO diffs (component/pin, full geometry) and the fab package diff keyed by aperture
   definition; netlist freshness, counts and "carries the intended change" checks.
7. Promote the pad mask/paste audit, the fab verify core and the package manifest check from
   project-local scripts into this repo, parameterised by `board.json` (film list, feature
   floors, paths), so the next board starts with them.
8. Derated-capacitance table and check for regulator capacitors.
9. Remaining silkscreen checks (outline ink over own pads; text past the board edge).
10. Lifecycle/stock fields and cart-vs-BOM diff.
11. Open-items file per revision; return-path review checklist.
12. Path hygiene: project scripts take all paths from `board.json` or their own location; a setup
    check greps for foreign paths.

The datasheet pin, geometry and hole check (`pin_check.py`) is built and in the fab verify.

---

## Owner decisions

All settled by the owner for v1.0. Revisit after the next board.

- **(a) Part-number source of truth.** The hand-kept assembly BOM. The all-copies diff must
  pass before any generator runs.
- **(b) Capture saves.** A GUI File → Save with the design shown modified (`*`), gated by the
  headless disk check (stage 3), until a scripted save is shown to persist property edits
  reliably.
- **(c) Hole size.** The datasheet's recommended hole (or a round hole enclosing its
  recommended slot) where one is given. Otherwise lead diagonal + 0.15 mm minimum and
  + 0.6 mm maximum, confirmed against the fabricator's finished-hole tolerance.
- **(d) Rules coverage.** The fab build fails if any at-risk footprint has neither a rules
  entry nor a written waiver.
- **(e) 1:1 fit check.** Optional. Without it, a new footprint rests on the datasheet numbers
  and the stage 2 checks alone, so those must cite the drawing view each number came from.
- **(f) Fiducials, IPC class, fabrication drawing, IPC-D-356 netlist.** Deliberately omitted
  for small hand-assembled runs and stated in the fab README; class 2 assumed.
- **(g) DesignTrue DFM.** Loaded at stage 0, with the intentional items baselined up front.
- **(h) Sign-offs.** The agent runs every check. The owner signs the stage 2 library release,
  the stage 10 review close, the stage 11 package release and the stage 13 checkout.
- **(i) Capture's own checks.** Capture DRC with saved, version-controlled settings. CIS is not
  used.

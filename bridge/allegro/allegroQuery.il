;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;; allegroQuery.il — structured board queries for the bridge, plus the
;; constraint writers and placement audit used by the --allow-write tools.
;;
;; Counterpart to capBridgeQuery.tcl on the Capture side. The query
;; procedures RETURN data and modify nothing; only the block near the end
;; of the file changes the board.
;;
;; Load over the bridge:
;;   python bridge/allegro/allegro_client.py "load(\"<repo>/bridge/allegro/allegroQuery.il\")"
;;
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;; OUTPUT FORMAT
;;
;; Responses must be a SINGLE LINE (the helper does one readline per
;; exchange). SKILL's %L rendering of nested lists is also awkward to parse
;; on the Python side, so records use explicit delimiters instead:
;;
;;     field separator  ^
;;     record separator |
;;
;; Neither character appears in Allegro constraint names, layer names or
;; refdes, so no escaping is needed. Empty result -> "".
;;
;; pcbDrcAudit.il (the earlier SKILL tool) prints a human report to the
;; command window. This file is the machine-readable path; both can coexist.
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;

aqFS = "^"
aqRS = "|"

;; Render any value as a plain string, nil-safe.
procedure( aqStr( v )
    cond(
        ( (v == nil)      "" )
        ( stringp(v)      v )
        ( t               let( (r) r = errset(sprintf(nil "%L" v))
                              if( r car(r) "?" ) ) )
    )
)

procedure( aqJoin( fields )
    buildString(foreach(mapcar f fields aqStr(f)) aqFS)
)

;; The queries below use prog() because return() is only legal inside a
;; prog; a prog yields nil unless the last expression is an explicit return().
;; Board-level summary.
;; -> name^activeDrcs^waivedDrcs^symbols^symdefs^padstacks^nets
procedure( aqBoard()
    prog( (d)
        d = axlDBGetDesign()
        unless( d return("ERROR^no active design") )
        return(aqJoin(list(
            axlGetVariable("module")
            length(d->drcs)
            length(d->waived)
            length(d->symbols)
            length(d->symdefs)
            length(d->padstacks)
            length(d->nets))))
    )
)

;; All active (non-waived) DRCs.
;; -> type^name^layer^expected^actual^x^y | ...
procedure( aqDrcs()
    prog( (d recs)
        d = axlDBGetDesign()
        unless( d return("ERROR^no active design") )
        recs = foreach( mapcar drc d->drcs
            aqJoin(list(drc->type drc->name drc->layer
                        drc->expected drc->actual
                        car(drc->xy) cadr(drc->xy)))
        )
        return(buildString(recs aqRS))
    )
)

;; Placed symbols (footprint instances).
;; -> refdes^symbolName^x^y^layer^mirrored | ...
procedure( aqSymbols()
    prog( (d recs)
        d = axlDBGetDesign()
        unless( d return("ERROR^no active design") )
        recs = foreach( mapcar s d->symbols
            aqJoin(list(s->refdes s->name
                        car(s->xy) cadr(s->xy)
                        s->layer s->mirrored))
        )
        return(buildString(recs aqRS))
    )
)

;; Nets with pin count, unconnected pin count and owning xnet.
;; A net has no ->pins attribute; axlPinsOfNet is the supported accessor.
;; -> netName^pinCount^unconnected^xnetName | ...
procedure( aqNets()
    prog( (d recs)
        d = axlDBGetDesign()
        unless( d return("ERROR^no active design") )
        recs = foreach( mapcar n d->nets
            aqJoin(list(n->name length(axlPinsOfNet(n 'pin)) n->unconnected
                        if( n->xnet n->xnet->name nil )))
        )
        return(buildString(recs aqRS))
    )
)

;; Cross-section (stackup) as defined in Setup > Cross-section.
;; -> name^type^material^thickness^er^lossTangent | ...
;;   type: SURFACE / CONDUCTOR / DIELECTRIC; unnamed layers have "" as name;
;;   thickness is a string in design units, e.g. "1.200000 mil".
procedure( aqStackup()
    prog( (xs)
        xs = axlGetXSection()
        unless( xs return("ERROR^no cross-section") )
        return(buildString(foreach( mapcar l xs
            aqJoin(list(nth(0 l) nth(1 l) nth(2 l) nth(3 l) nth(6 l) nth(9 l)))
        ) aqRS))
    )
)

;; Design outline extent.
;; -> layer^isRect^nSegments^x1^y1^x2^y2
procedure( aqOutline()
    prog( (o bb)
        o = axlDBGetDesign()->designOutline
        unless( o return("ERROR^no design outline") )
        bb = axlDBGetExtents(o nil)
        return(aqJoin(list(o->layer aqStr(o->isRect) length(o->segments)
                    caar(bb) cadar(bb) caadr(bb) cadadr(bb))))
    )
)

;; Constraint set values on every conductor layer.
;; -> kind^cset^layer^name^value | ...   kind: PHYSICAL / SPACING / SAME_NET
procedure( aqCnsVal( kv )
    prog( (v)
        v = cdr(kv)
        when( listp(v) && length(v) == 1 v = car(v) )
        return(aqStr(v))
    )
)

procedure( aqConstraints()
    let( (layers recs)
        layers = foreach( mapcar l setof( x axlGetXSection() equal(nth(1 x) "CONDUCTOR") )
            nth(0 l) )
        recs = nil
        foreach( cset append(axlCnsList('physical) nil)
            foreach( layer layers
                foreach( kv axlCNSGetPhysical(cset layer nil)
                    recs = cons(aqJoin(list("PHYSICAL" cset layer car(kv) aqCnsVal(kv))) recs) ) ) )
        foreach( cset append(axlCnsList('spacing) nil)
            foreach( layer layers
                foreach( kv axlCNSGetSpacing(cset layer nil)
                    recs = cons(aqJoin(list("SPACING" cset layer car(kv) aqCnsVal(kv))) recs) ) ) )
        foreach( cset append(axlCnsList('same_net) nil)
            foreach( layer layers
                foreach( kv axlCNSGetSameNet(cset layer nil)
                    recs = cons(aqJoin(list("SAME_NET" cset layer car(kv) aqCnsVal(kv))) recs) ) ) )
        foreach( cset append(axlCnsList('via) nil)
            recs = cons(aqJoin(list("VIA" cset "" "" "")) recs) )
        buildString(reverse(recs) aqRS)
    )
)

;; Net class definitions, the domains they exist in, and their members.
;; -> className^domain1+domain2^member,member,... | ...
procedure( aqNetClasses()
    let( (d recs)
        d = axlDBGetDesign()
        unless( d return("ERROR^no active design") )
        recs = foreach( mapcar nc d->netclass
            let( (types members)
                types = nil
                when( nc->electrical types = cons( "electrical" types ) )
                when( nc->physical   types = cons( "physical" types ) )
                when( nc->spacing    types = cons( "spacing" types ) )
                members = setof( m foreach( mapcar m nc->groupMembers aqStr(m->name) ) m )
                aqJoin(list(nc->name buildString(types "+") buildString(members ","))
            ) ) )
        buildString(recs aqRS)
    )
)

printf("allegroQuery.il loaded: aqBoard aqDrcs aqSymbols aqNets aqPadstacks aqStackup aqOutline aqConstraints aqNetClasses aqLayout aqCnsSet aqCnsNew aqNetAssign\n")

;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;
;; Constraint writes and the placement audit.
;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;

;; Conductor layer names in stackup order.
procedure( aqConductors()
    foreach( mapcar x setof( l axlGetXSection() equal(nth(1 l) "CONDUCTOR") )
        nth(0 x) )
)

;; One constraint value of a set on one layer; "" when the name is absent.
procedure( aqCnsRead( kind cset layer name )
    prog( (kvs v)
        kvs = cond(
            ( equal(kind "PHYSICAL") axlCNSGetPhysical(cset layer nil) )
            ( equal(kind "SPACING")  axlCNSGetSpacing(cset layer nil) )
            ( t                     axlCNSGetSameNet(cset layer nil) ) )
        unless( kvs return("") )
        v = cdr(assoc(name kvs))
        when( listp(v) && length(v) == 1 v = car(v) )
        return(aqStr(v))
    )
)

;; name is a symbol: stringToSymbol() yields a symbol that assoc() never matches.
procedure( aqCnsWrite( kind cset layer name value )
    cond(
        ( equal(kind "PHYSICAL") axlCNSSetPhysical(cset layer name value) )
        ( equal(kind "SPACING")  axlCNSSetSpacing(cset layer name value) )
        ( t                     axlCNSSetSameNet(cset layer name value) ) )
)

;; Set one constraint name on one layer, or on every conductor layer when
;; layer is "". Each record carries the value before the write and the
;; value read back afterwards so the caller can verify and undo.
;; -> layer^name^old^new^setterResult | ...   or ERROR^...
procedure( aqCnsSet( kind cset layer name value )
    prog( (layers)
        unless( axlOKToProceed()
            return("ERROR^an Allegro command is active; clear it before writing") )
        layers = if( layer && !equal(layer "") list(layer) aqConductors() )
        return(buildString(foreach( mapcar ly layers
            let( (old ok)
                old = aqCnsRead(kind cset ly name)
                ok  = aqCnsWrite(kind cset ly name value)
                aqJoin(list(ly name old aqCnsRead(kind cset ly name) aqStr(ok))) ) )
            aqRS))
    )
)

;; Create a constraint set of the given kind, copied from another set.
;; -> t / nil
procedure( aqCnsNew( kind name from )
    aqStr(axlCNSCreate(
        cond(
            ( equal(kind "PHYSICAL") 'physical )
            ( equal(kind "SPACING")  'spacing )
            ( t                     'same_net ) )
        name from ) )
)

;; Point a net at a constraint set.
;; -> property^cset   or ERROR^...
procedure( aqNetAssign( netName kind cset )
    prog( (prop nets n)
        prop = cond(
            ( equal(kind "PHYSICAL") "PHYSICAL_CONSTRAINT_SET" )
            ( equal(kind "SPACING")  "SPACING_CONSTRAINT_SET" )
            ( t                     "SAME_NET_CONSTRAINT_SET" ) )
        nets = setof( x axlDBGetDesign()->nets equal(x->name netName) )
        unless( nets return("ERROR^no net named " netName) )
        unless( axlOKToProceed()
            return("ERROR^an Allegro command is active; clear it before writing") )
        n = car(nets)
        unless( axlDBAddProp(list(n) list(list(prop cset)))
            return("ERROR^axlDBAddProp returned nil") )
        return(aqJoin(list(prop cset)))
    )
)

;; Placement audit of packaged symbols against the design outline.
;;   SUMMARY^symbols^outside^atOrigin^overlaps^symbolBBox^outlineLayer^outlineBBox
;;   OUT^refdes          body extent leaves the outline bounding box
;;   ORIGIN^refdes       placed at (0,0)
;;   OVERLAP^a^b^ox^oy   body extents overlap by ox x oy
;; At most 60 OUT and 80 OVERLAP records are listed; SUMMARY carries totals.
;; Bounding boxes only: a symbol over a cut corner is reported as OUT.
procedure( aqLayout()
    prog( (d ob syms out over outN orgN cnt i j a b ea eb x1 y1 x2 y2 ox oy sb)
        d = axlDBGetDesign()
        unless( d return("ERROR^no active design") )
        unless( d->designOutline return("ERROR^no design outline") )
        ob = d->designOutline->bBox
        syms = foreach( mapcar s setof( s d->symbols equal(s->type "PACKAGE") )
            list(if( s->refdes s->refdes s->name) s->layer car(s->xy) cadr(s->xy)
                 axlDBGetSymbolBodyExtent(s)) )
        out = nil
        over = nil
        outN = 0
        orgN = 0
        cnt = 0
        sb = nil
        foreach( s syms
            ea = nth(4 s)
            when( ea
                x1 = caar(ea) y1 = cadar(ea) x2 = caadr(ea) y2 = cadadr(ea)
                sb = if( sb
                        list(min(x1 car(sb)) min(y1 cadr(sb)) max(x2 caddr(sb)) max(y2 cadddr(sb)))
                        list(x1 y1 x2 y2) )
                when( x1 < caar(ob) || y1 < cadar(ob) ||
                      x2 > caadr(ob) || y2 > cadadr(ob)
                    outN = outN + 1
                    when( length(out) < 60
                        out = cons(aqJoin(list("OUT" car(s))) out) ) )
                when( nth(2 s) == 0.0 && nth(3 s) == 0.0
                    orgN = orgN + 1
                    out = cons(aqJoin(list("ORIGIN" car(s))) out) ) ) )
        for( i 0 sub1(sub1(length(syms)))
            a = nth(i syms)
            ea = nth(4 a)
            when( ea
                for( j add1(i) sub1(length(syms))
                    b = nth(j syms)
                    eb = nth(4 b)
                    when( eb
                        ox = min(caadr(ea) caadr(eb)) - max(caar(ea) caar(eb))
                        oy = min(cadadr(ea) cadadr(eb)) - max(cadar(ea) cadar(eb))
                        when( ox > 0.0 && oy > 0.0
                            cnt = cnt + 1
                            when( length(over) < 80
                                over = cons(aqJoin(list("OVERLAP" car(a) car(b)
                                    sprintf(nil "%.1f" ox) sprintf(nil "%.1f" oy))) over) ) ) ) ) ) )
        return(buildString(append(
            append(list(aqJoin(list("SUMMARY" length(syms) outN orgN cnt
                                     aqStr(sb) d->designOutline->layer aqStr(ob))))
                   reverse(out))
            reverse(over)) aqRS))
    )
)

;; Padstacks in use.
;; -> name | ...
procedure( aqPadstacks()
    prog( (d)
        d = axlDBGetDesign()
        unless( d return("ERROR^no active design") )
        return(buildString(foreach(mapcar p d->padstacks aqStr(p->name)) aqRS))
    )
)

"allegroQuery-loaded"

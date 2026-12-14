"""
Layer: pipeline

Rules:
- Project the supplied final snapshots and solve only. Never rerun a trial.
- Directed edges name inputs. Cyclic navigation belongs in refs.
- Lattice vertices are boundary endpoint occurrences joined by loops and actual stitches only.
- Recognition and filter intent cannot establish a stitch or a solved target.
"""

from __future__ import annotations

from collections import defaultdict
from math import isfinite

from scaffold_core.ids import PatchChainId
from scaffold_core.layer_1_topology.model import SurfaceModel
from scaffold_core.layer_1_topology.queries import patch_chain_vertices
from scaffold_core.layer_3_relations.patch_chain_incidence import build_chain_patch_chain_incidence_index
from scaffold_core.layer_5_runtime.pins import SolveResult
from scaffold_core.pipeline.bevel_binding import BevelBinding, bevel_chain_roles
from scaffold_core.pipeline.chain_plane import oriented_segments
from scaffold_core.pipeline.context import PipelineContext
from scaffold_core.pipeline.inspection import inspect_chain_structure, inspect_semantics


def _plain(value):
    """Detach arrays and mappings. An unavailable measurement has no numeric value."""
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return None if isinstance(value, float) and not isfinite(value) else value


def _edge_label(edges):
    if not edges:
        return "—"
    return edges[0] if len(edges) == 1 else f"{edges[0]} +{len(edges) - 1}"


def _ref(node, target, role):
    node["refs"].append(dict(id=target, role=role))


def patch_chain_labels(top: SurfaceModel) -> dict[PatchChainId, str]:
    """Number patches by id and their occurrences across all loops in boundary order."""
    labels = {}
    for number, patch_id in enumerate(sorted(top.patches), 1):
        index = 0
        for loop_id in top.patches[patch_id].loop_ids:
            for i, uid in enumerate(top.loops[loop_id].patch_chain_ids):
                use = top.patch_chains[uid]
                if (uid in labels or use.loop_id != loop_id or use.patch_id != patch_id
                        or use.position_in_loop != i):
                    raise ValueError(f"UV_GRAPH_LOOP_OCCURRENCE {uid}")
                index += 1
                labels[uid] = f"{number}P{index}C"
    if labels.keys() != top.patch_chains.keys():
        raise ValueError("UV_GRAPH_MISSING_OCCURRENCE")
    return labels


def _lattice(top, ids, incidence, result, relations):
    """A directed edge per use, including both sides of a stitched chain and closed single-use loops."""
    islands = result.assembly.island_by_patch_id
    parent = {(uid, end): (uid, end) for uid in ids for end in (0, 1)}

    def root(site):
        while site != parent[site]:
            parent[site] = parent[parent[site]]
            site = parent[site]
        return site

    def join(a, b):
        left, right = root(a), root(b)
        if left != right:
            parent[right] = left

    labels = patch_chain_labels(top)
    if labels.keys() != ids.keys():
        raise ValueError("UV_GRAPH_MISSING_OCCURRENCE")
    for uid in labels:
        use = top.patch_chains[uid]
        previous = top.loops[use.loop_id].patch_chain_ids[use.position_in_loop - 1]
        if patch_chain_vertices(top, previous)[1] == patch_chain_vertices(top, uid)[0]:
            join((previous, 1), (uid, 0))

    for chain in sorted(result.stitched_chain_ids):
        pair = incidence.get(chain, ())
        if len(pair) != 2 or islands[pair[0].patch_id] != islands[pair[1].patch_id]:
            raise ValueError(f"UV_GRAPH_STITCH_SIDES {chain}")
        a, b = pair
        reverse = int(a.orientation_sign != b.orientation_sign)
        join((a.id, 0), (b.id, reverse))
        join((a.id, 1), (b.id, 1 - reverse))

    vertices, edges = {}, []
    cuts = set(result.uv_cut_chain_ids)
    for uid, label in labels.items():
        use = top.patch_chains[uid]
        quilt = islands[use.patch_id]
        ends = []
        for end in (0, 1):
            key = root((uid, end))
            if key not in vertices:
                vertices[key] = dict(id=f"v{len(vertices) + 1}", quilt=quilt)
            ends.append(vertices[key]["id"])
        chain = use.chain_id
        state = "JOIN" if chain in result.stitched_chain_ids else "CUT" if chain in cuts else "BOUNDARY"
        edges.append({"id": ids[uid], "from": ends[0], "to": ends[1], "quilt": quilt, "state": state,
                      "label": label, "twin": ids.get(relations[uid].twin)})
    return dict(vertices=list(vertices.values()), edges=edges), labels


def _occurrences(context, binding, structure, semantics, ids, labels, islands, add):
    top, geometry = context.topology_snapshot, context.geometry_facts
    relations, traits, groups = semantics
    shapes = defaultdict(list)
    for piece in context.relation_snapshot.patch_chain_shape_relations:
        shapes[piece.patch_chain_id].append(piece.kind.value)
    roles = defaultdict(list)
    if binding is not None:
        for r in bevel_chain_roles(context, binding):
            roles[r.use.id].append(dict(role=r.role.value, slot=r.slot, strip=r.strip_index,
                                        junction=r.junction_index, edges=r.edge_ids))
    classes = {c.patch_id: c for c in context.filter_snapshot.patch_classes} if context.filter_snapshot else {}
    for number, loop in enumerate(structure.loops, 1):
        for i, use in enumerate(loop.uses):
            uid, chain, patch, sign = use.id, use.chain_id, use.patch_id, use.orientation_sign
            edges, vertices, faces, normals = oriented_segments(top, geometry, use)
            attrs = dict(patch_chain_id=uid, chain_id=chain, patch_id=patch, loop_id=use.loop_id,
                         loop_kind=loop.loop.kind.value, position_in_loop=use.position_in_loop,
                         orientation_sign=sign, start_vertex_id=use.start_vertex_id, end_vertex_id=use.end_vertex_id,
                         source_edge_ids=edges, source_face_ids=faces,
                         source_vertex_ids=vertices, normals=normals,
                         length=loop.lengths[i], angle_radians=loop.angles[i], side_status=loop.side_status[i],
                         loop_status=loop.status, loop_reason=loop.reason, rectangular=loop.rectangular)
            rel = relations[uid]
            attrs.update(patch_traits=traits[patch]["tags"], twin_status=rel.twin_status,
                         surface_pieces=shapes[uid], twin_surface_pieces=shapes.get(rel.twin, ()),
                         path_reason=rel.reason, outer_loops=rel.outer_loops, opening_loops=rel.opening_loops)
            if uid in roles:
                attrs["bevel_roles"] = roles[uid]
            if patch in classes:
                c = classes[patch]
                attrs.update(filter_class=c.patch_class.value, class_rule=c.rule.value, angle_to_up=c.angle_degrees)
            tag = roles[uid][0]["role"] if uid in roles else loop.side_status[i]
            face = next((f for f in faces if f is not None), patch)
            node = add(ids[uid], "pChain", f"{labels[uid]} · {_edge_label(edges)}",
                       f"{face} · {sign:+d} · {tag}", "FACT", attrs, quilts=[islands[patch]])
            for target, role in ((rel.previous, "Previous"), (rel.next, "Next"), (rel.opposite, "Across")):
                if target is not None:
                    _ref(node, ids[target], role)
            for targets, role in ((rel.twin_candidates, "Twin" if rel.twin else "Shared Chain"),
                                  (rel.continues, "Continues"), (rel.ambiguous, "Ambiguous"),
                                  (rel.common_support, "Common support"), (rel.orthogonal, "Orthogonal"),
                                  (rel.parallel, "Parallel"), (rel.across_bevel, "Across bevel"),
                                  (rel.through_opening, "Through opening"), (rel.ribs, "Rib")):
                for target in targets:
                    _ref(node, ids[target], role)
        members = [ids[use.id] for use in loop.uses]
        kind = loop.loop.kind.value
        add(f"loop{number}", "Loop", f"Loop {number} · {kind}", f"{loop.status} · {len(members)} pChains",
            "FACT", dict(loop_id=loop.loop.id, patch_id=loop.loop.patch_id, loop_kind=kind, members=members,
                         status=loop.status, reason=loop.reason, rectangular=loop.rectangular,
                         traits=traits[loop.loop.patch_id]),
            [(uid, "Boundary") for uid in members])

    for i, group in enumerate(groups, 1):
        members = [ids[k] for k in group.members]
        label = group.kind.replace("_", " ").title()
        add(f"compound{i}", "Compound", f"{label} {i}", f"{len(members)} pChains", "OBSERVED",
            dict(kind=group.kind, members=members, levels=group.levels), [(k, "Member") for k in members])


def _structure(structure, ids, labels, incidence, nodes, add):
    for i, link in enumerate(structure.links, 1):
        a, b, c = ids[link.before.id], ids[link.after.id], link.crossing
        if c is None:
            # Plain turns already have a Next reference and a measured angle.
            facts = nodes[a]["attrs"]
            if link.hinge is None:
                facts["turn_to_next"] = link.status
            else:
                facts["across_hinge"] = _plain(dict(after=b, chain=link.hinge, status=link.status, angle=link.angle))
            continue
        inputs = [(a, "Before"), (b, "After")]
        if link.hinge is not None:
            inputs.extend((ids[u.id], "Hinge") for u in incidence[link.hinge])
        attrs = dict(status=link.status, before=a, after=b, hinge=link.hinge, angle_radians=link.angle,
                     plane=link.plane.status, plane_normal=link.plane.normal)
        attrs.update(crossing=c.kind, node=c.scaffold_node_id, junction=c.run_endpoint_junction_id,
                     measured_angle_radians=c.measured_angle_radians, normal_dot=c.transported_normal_dot,
                     direction_dot=c.transported_direction_dot, dihedral_radians=c.signed_dihedral_radians)
        label = f"{labels[link.before.id]} → {labels[link.after.id]}"
        add(f"link{i}", "Relation", label, link.status, "OBSERVED", attrs, inputs)

    spines = {}
    count = 0
    for spine in structure.spines:
        plane = spine.plane
        members = [ids[u.id] for u in spine.uses]
        if len(members) == 1:
            nodes[members[0]]["attrs"]["path_status"] = spine.status
            continue
        count += 1
        inputs = [(key, "Member") for key in members] + [(ids[u.id], "Rib") for u in spine.ribs]
        attrs = dict(status=spine.status, members=members, plane=plane.status, plane_normal=plane.normal,
                     plane_reason=plane.reason, deviation=plane.deviation, roundoff=plane.roundoff,
                     deviations=[ids[u.id] for u in spine.deviations], straighten_candidate=spine.straighten_candidate)
        node = add(f"spine{count}", "Spine", f"Spine {count}", f"{spine.status} · {len(members)} pChains",
                   "OBSERVED", attrs, inputs)
        for use in spine.uses:
            spines[use.id] = node
    for x, y in structure.opposite_spines:
        if len(x.uses) == 1:
            continue
        a, b = spines[x.uses[0].id], spines[y.uses[0].id]
        _ref(a, b["id"], "Across")
        _ref(b, a["id"], "Across")
    rail_sections = defaultdict(list)
    for i, section in enumerate(structure.spine_sections, 1):
        a, b = spines[section.first.id], spines[section.second.id]
        inputs = [(ids[getattr(section, role).id], role.title()) for role in ("first", "second", "start", "end")]
        node = add(f"section{i}", "Relation", f"Section {i}", f'{a["label"]} ↔ {b["label"]}', "OBSERVED",
                   dict(loop_id=section.first.loop_id), inputs)
        for spine in (a, b):
            _ref(node, spine["id"], "Spine")
            _ref(spine, node["id"], "Section")
        for rail in (section.start, section.end):
            rail_sections[rail.chain_id].append(node)

    confirmed = 0
    for i, opening in enumerate(structure.openings, 1):
        if opening.status == "NOT_INNER_CONTOUR":
            continue
        pair = opening.pair
        centers = [belt.center for belt in pair.belts if belt.center]
        inputs = [(ids[u], "Center") for loop in centers for u in loop.patch_chain_ids]
        inputs.extend((ids[step.profile.end_use.id], "Profile") for belt in pair.belts
                      for step in belt.steps if step.profile.end_use is not None)
        inputs.extend((ids[u], "Reveal") for s in pair.supports for u in s.loop.patch_chain_ids
                      if opening.status == "THROUGH_OPENING")
        attrs = dict(status=opening.status, pair_status=pair.status, centers=[loop.id for loop in centers],
                     reveals=[p.id for p in opening.reveals], sides=[(ids[a.id], ids[b.id]) for a, b in opening.sides])
        if opening.status == "THROUGH_OPENING":
            confirmed += 1
            add(f"opening{confirmed}", "Opening", f"Opening {confirmed}", opening.status, "OBSERVED", attrs, inputs)
        else:
            add(f"contour{i}", "Relation", f"Contour {i}", opening.status, "OBSERVED", attrs, inputs)
    return rail_sections, spines


def _seams(context, result, ids, incidence, rail_sections, spines, belt, add):
    """Use the same chain + unordered patch pair as island assembly."""
    directives = {}
    filters = context.filter_snapshot
    if belt:
        requests = {d.chain_id: d.kind.value for d in filters.directives} if filters else {}
        if (not belt.outer_cuts.issubset(result.uv_cut_chain_ids)
                or not belt.rejoined.issubset(result.stitched_chain_ids)
                or any(requests.get(c) != "SPLIT" for c in belt.outer_cuts)
                or any(requests.get(c) != "JOIN" for c in belt.rejoined)):
            raise ValueError("UV_GRAPH_BELT_CUT_MISMATCH")
    for i, d in enumerate(filters.directives if filters else (), 1):
        patches = frozenset((d.first_patch_id, d.second_patch_id))
        edges = context.topology_snapshot.chains[d.chain_id].source_edge_ids
        inputs = [(ids[u.id], "Side") for u in incidence[d.chain_id] if u.patch_id in patches]
        key = f"directive{i}"
        attrs = dict(chain_id=d.chain_id, kind=d.kind.value, rule=d.rule, source_edge_ids=edges)
        approved = belt is not None and (d.chain_id in belt.rejoined or d.chain_id in belt.outer_cuts)
        if approved:
            inputs.extend((spines[head]["id"], "Belt spine") for head in belt.spine_heads)
            attrs.update(previous_cut=belt.previous_cut, members=sorted(belt.members), anchors=belt.anchors,
                         anchor_use_ids=belt.anchor_use_ids, spine_heads=belt.spine_heads,
                         outer_cuts=sorted(belt.outer_cuts), rejoined=sorted(belt.rejoined))
            if belt.wall_use_ids:
                attrs.update(wall_pairs=belt.wall_use_ids, bevel_pairs=belt.profile_use_ids,
                             shared_ribs=belt.support_use_ids)
                for a, b in belt.wall_use_ids + belt.profile_use_ids:
                    inputs.extend(((ids[a], "Row"), (ids[b], "Row")))
                inputs.extend((ids[uid], "Shared rib") for uid in belt.support_use_ids)
        node = add(key, "Directive", f"{d.kind.value} · {_edge_label(edges)}", d.rule, "REQUESTED", attrs, inputs)
        if approved:
            for u in incidence[belt.previous_cut]:
                _ref(node, ids[u.id], "Previous cut")
            for uid in belt.anchor_use_ids:
                _ref(node, ids[uid], "Anchor")
        directives[d.chain_id, patches] = key, d

    adjacencies = {a.chain_id: a for a in context.relation_snapshot.patch_adjacencies.values()}
    decisions = {d.chain_id: d for d in result.assembly.decisions}
    cuts = set(result.uv_cut_chain_ids)
    self_seams = {j.matched_chain_id for j in context.relation_snapshot.scaffold_junctions
                  if j.kind.value == "SELF_SEAM"}
    focus = None
    priority = -1
    for i, chain in enumerate(dict.fromkeys((*decisions, *result.uv_cut_chain_ids)), 1):
        d = decisions.get(chain)
        edges = context.topology_snapshot.chains[chain].source_edge_ids
        state = "JOIN" if d and d.accepted else "CUT"
        if (chain in cuts) != (state == "CUT") or (chain in result.stitched_chain_ids) != (state == "JOIN"):
            raise ValueError(f"UV_GRAPH_STITCH_MISMATCH {chain}")
        reason = d.reason if d else "UV cut set · " + ("SELF_SEAM" if chain in self_seams else "no stitch decision")
        attrs = dict(chain_id=chain, source_edge_ids=edges, reason=reason, accepted=d.accepted if d else None)
        if d and d.vertex_defects:
            attrs["vertex_defects"] = dict(d.vertex_defects)
        if chain in adjacencies:
            a = adjacencies[chain]
            attrs.update(dihedral=a.dihedral_kind.value, signed_angle_radians=a.signed_angle_radians)
        request = directives.get((chain, frozenset((d.first_patch_id, d.second_patch_id)))) if d else None
        inputs = [(request[0], "Directive")] if request else [(ids[u.id], "Side") for u in incidence[chain]]
        key = f"stitch{i}"
        node = add(key, "Stitch", f"{state} · {_edge_label(edges)}", reason, state, attrs, inputs)
        # Structural context is navigable even for a stitch made without a belt rule.
        sections = rail_sections.get(chain, ())
        for section in sections:
            _ref(node, section["id"], "Section")
            _ref(section, key, "Stitch")
        for spine in dict.fromkeys(r["id"] for s in sections for r in s["refs"] if r["role"] == "Spine"):
            _ref(node, spine, "Spine")
        score = 0
        if state == "CUT":
            rule = request[1].rule if request else ""
            inclined = chain == belt.cut if belt is not None else "inclined belt support" in rule
            score = 3 if inclined else 2 if request else 1
        if score > priority:
            priority, focus = score, key
    return focus


def _run_state(run, ladder_keys):
    if "CONTRADICTION_A" in run.issues or "CONTRADICTION_B" in run.issues:
        return "REJECTED"
    if run.kind == "FREE":
        return "FREE"
    if run.issues:
        return "OBSERVED"
    if run.kind == "LADDER":
        applied = all((end.vertex_id, end.patch_id) in ladder_keys for end in (run.start, run.end))
    elif run.kind == "BRIDGE":
        applied = run.delta_a_available and run.delta_b_available
    elif run.kind in ("SHARED_A", "SHARED_B"):
        axis = run.kind[-1].lower()
        coordinate = getattr(run.start, axis)
        applied = coordinate is not None and coordinate == getattr(run.end, axis)
    else:
        applied = False
    return "APPLIED" if applied else "OBSERVED"


def _constraints(context, result, ids, nodes, add):
    features = {}
    if context.feature_snapshot:
        for i, feature in enumerate(context.feature_snapshot.constraints, 1):
            key = f"feature{i}"
            features[feature.patch_id] = key
            add(key, "Constraint", feature.kind.value, feature.patch_id, "REQUESTED",
                dict(feature_id=feature.id, target_lengths=feature.target_lengths, patch_id=feature.patch_id),
                [(ids[u], "Feature side") for u in feature.patch_chain_ids])

    pins = {(p.vertex_id, p.patch_id) for p in result.vertices if p.pinned}
    for i, island in enumerate(result.constraints, 1):
        ladders = {(p.vertex_id, p.patch_id) for p in island.ladder_pins}
        runs = {}
        row_runs = {r.run_id for r in (*island.rows_a, *island.rows_b)}
        for j, run in enumerate(island.runs, 1):
            if island.profile_grid_pinned:
                nodes[ids[run.patch_chain_id]]["attrs"]["transfer"] = "PROFILE_RAIL_RECTANGLE"
            if (run.kind == "OBLIQUE" and not run.issues and run.delta_a is None and run.delta_b is None
                    and run.run_id not in row_runs):
                attrs = nodes[ids[run.patch_chain_id]]["attrs"]
                attrs["oblique_runs"] = attrs.get("oblique_runs", 0) + 1
                continue
            start, end = run.start, run.end
            inputs = [(ids[run.patch_chain_id], "Run")]
            if island.frame in ("STRIP", "LADDER") and start.patch_id in features:
                inputs.append((features[start.patch_id], "Layout"))
            attrs = dict(run_id=run.run_id, kind=run.kind, frame=island.frame, line_id=run.line_id,
                         axis_role=run.axis_role, source_edge_ids=run.source_edge_ids,
                         start_node=start.node_id, end_node=end.node_id,
                         start_ab=(start.a, start.b), end_ab=(end.a, end.b),
                         pinned_ends=[(v.vertex_id, v.patch_id) in pins for v in (start, end)],
                         delta_a=run.delta_a, delta_b=run.delta_b, unmeasured=run.unmeasured,
                         delta_a_available=run.delta_a_available, delta_b_available=run.delta_b_available,
                         issues=run.issues)
            if run.stations:
                attrs["stations"] = [s.vertex_id if s is not None else None for s in run.stations]
            state = _run_state(run, ladders)
            if state == "APPLIED" and run.kind in ("SHARED_A", "SHARED_B"):
                attrs["scope"] = f"Shared {run.kind[-1]} only · skeleton before UV transfer"
            key = f"run{i}.{j}"
            runs[run.run_id] = key
            add(key, "Constraint", f"{run.kind} · {_edge_label(run.source_edge_ids)}",
                f"{run.axis_role or '—'} · {island.frame}", state, attrs, inputs)

        for axis, rows in (("A", island.rows_a), ("B", island.rows_b)):
            for j, row in enumerate(rows, 1):
                target_pinned = (row.vertex_id, row.patch_id) in pins
                detail = "Already aligned" if row.already_aligned else "Aligned"
                add(f"row{i}.{axis}.{j}", "Constraint", f"Row {axis} · {row.edge_id}",
                    detail if target_pinned else "Skeleton only · target unpinned",
                    "APPLIED" if target_pinned else "OBSERVED",
                    dict(axis=axis, face_id=row.face_id, extension_edge_id=row.extension_edge_id,
                         edge_id=row.edge_id, vertex_id=row.vertex_id, source_vertex_id=row.source_vertex_id,
                         patch_id=row.patch_id, left=row.left, right=row.right, already_aligned=row.already_aligned,
                         scope="Accepted skeleton row before UV transfer", target_pinned=target_pinned),
                    [(runs[row.run_id], "Row")])

        applied = set(island.applied_ladder_keys)
        for j, tie in enumerate(island.ladder_ties, 1):
            add(f"tie{i}.{j}", "Constraint", f"Profile · {tie.source_vertex_id}", island.frame,
                "APPLIED" if tie.key in applied else "REQUESTED",
                dict(key=tie.key, partner=tie.partner, corners=tie.corners, t=tie.t, along_index=tie.along_index),
                [(features[tie.key[1]], "Ladder")])


def build_uv_graph(context: PipelineContext, binding: BevelBinding | None, result: SolveResult, *, belt=None) -> dict:
    """Return a detached JSON projection in dependency order. A/B are the solve frame before transfer."""
    top = context.topology_snapshot
    structure = inspect_chain_structure(context, binding)
    islands = result.assembly.island_by_patch_id
    quilts = [dict(id=q.id, label=f"Quilt {i}", patch_ids=list(q.patch_ids),
                   source_face_ids=[f for p in q.patch_ids for f in top.patches[p].source_face_ids])
              for i, q in enumerate(result.assembly.islands, 1)]
    ids = {uid: f"p{i}" for i, uid in enumerate(sorted(top.patch_chains), 1)}
    nodes, edges = {}, []

    def add(key, kind, label, detail, state, attrs, inputs=(), *, quilts=()):
        # Every source must already exist, so only refs can form cycles.
        if key in nodes:
            raise ValueError(f"UV_GRAPH_DUPLICATE {key}")
        owners = set(quilts)
        for source, role in dict.fromkeys(inputs):
            owners.update(nodes[source]["quilts"])
            edges.append(dict(source=source, target=key, role=role))
        node = dict(id=key, kind=kind, label=label, detail=detail, state=state,
                    quilts=sorted(owners), attrs=_plain(attrs), refs=[])
        nodes[key] = node
        return node

    incidence = {chain: sorted(uses, key=lambda use: use.id)
                 for chain, uses in build_chain_patch_chain_incidence_index(top).items()}
    semantics = inspect_semantics(context, structure, binding)
    lattice, labels = _lattice(top, ids, incidence, result, semantics[0])
    _occurrences(context, binding, structure, semantics, ids, labels, islands, add)
    rail_sections, spines = _structure(structure, ids, labels, incidence, nodes, add)
    focus = _seams(context, result, ids, incidence, rail_sections, spines, belt, add)
    _constraints(context, result, ids, nodes, add)
    if focus is None:
        focus = next((n["id"] for n in nodes.values() if n["state"] == "APPLIED"), next(iter(nodes), None))
    return dict(nodes=list(nodes.values()), edges=edges, quilts=quilts, focus=focus, lattice=lattice)

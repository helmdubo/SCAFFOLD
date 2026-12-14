"""
Layer: pipeline

Rules:
- Plan from the chosen cuts, ladder readings and measured lengths before solve.
- Transfer only isolated panels of a closed band with two full border rails.
- Use the solved rail as a gauge. Only Straighten requests a rectangular grid.
- Preserve the original solve, occurrence identities, cuts and explicit guides.
"""

from collections import defaultdict
from dataclasses import dataclass, replace
from itertools import accumulate, chain
from math import dist, fsum

from scaffold_core.ids import ChainId, PatchId, ShellId, SourceVertexId
from scaffold_core.layer_2_geometry.measures import COLLINEAR_SINE, average, cross, dot, normalize, subtract
from scaffold_core.layer_3_relations.patch_chain_incidence import build_chain_patch_chain_incidence_index
from scaffold_core.layer_5_runtime.islands import QuiltTopology
from scaffold_core.layer_5_runtime.pins import PinnedVertex, SolveResult
from scaffold_core.layer_5_runtime.uv_quality import strip_grid
from scaffold_core.pipeline.context import PipelineContext


@dataclass(frozen=True)
class ProfileRailProposal:
    shell_id: ShellId
    patch_id: PatchId
    island_id: str
    end_chains: tuple[ChainId, ...]
    rows: tuple[tuple[SourceVertexId, ...], ...]
    strongest_rail: tuple[SourceVertexId, ...]
    # Mean 3D edge lengths, only for an explicit rectangularization request.
    rail_steps: tuple[float, ...]
    profile_steps: tuple[float, ...]


@dataclass(frozen=True)
class ProfileRailPlan:
    proposals: tuple[ProfileRailProposal, ...]
    diagnostics: tuple[str, ...]


def _matches(first, second):
    """Compare successive sections normal to their sweep, allowing longitudinal slip."""
    sweep = tuple(map(subtract, second, first))
    axis = normalize(average(sweep))
    if any(dot(step, axis) <= 0 for step in sweep):
        return False

    def section(points):
        # A quarter turn in the normal plane also removes the axial component.
        projected = tuple(cross(axis, subtract(p, points[0])) for p in points)
        steps = tuple(normalize(subtract(b, a)) for a, b in zip(projected, projected[1:]))
        corners = tuple(zip(steps, steps[1:]))
        turns = tuple(dot(axis, cross(a, b)) for a, b in corners)
        signs = tuple((t > COLLINEAR_SINE) - (t < -COLLINEAR_SINE) for t in turns)
        return projected, signs, tuple(dot(a, b) < -COLLINEAR_SINE for a, b in corners)

    a, left, returns_a = section(first)
    b, right, returns_b = section(second)
    # Matching turn signs alone can conceal a return on just one profile.
    if left != right or returns_a != returns_b or not (-1 in left and 1 in left):
        return False
    # The topological partner must also be the unique nearest sample both ways.
    errors = tuple(map(dist, a, b))
    return all(dist(x, y) > max(errors[i], errors[j])
               for i, x in enumerate(a) for j, y in enumerate(b) if i != j)


def _panel(context, patch, readings, incidence, cuts):
    top, source = context.topology_snapshot, context.source_snapshot
    candidates = []
    for r in readings:
        ends = r.end_a_patch_chain_ids + r.end_b_patch_chain_ids
        rails = r.rail_a_patch_chain_ids + r.rail_b_patch_chain_ids
        if (r.is_closed or r.shared_patch_chain_ids or r.faces_per_column < 3
                or len(ends) != 2 or len(rails) != 2):
            continue
        seams = [top.patch_chains[e].chain_id for e in ends]
        if not cuts.issuperset(seams) or any(len(incidence[c]) != 2 for c in seams):
            continue
        neighbors = {u.patch_id for c in seams for u in incidence[c]} - {patch}
        if len(neighbors) == 2 and all(len(incidence[top.patch_chains[e].chain_id]) == 1 for e in rails):
            candidates.append((r, tuple(seams)))
    if len(candidates) != 1:
        return None
    reading, seams = candidates[0]
    faces = tuple(source.faces[f].vertex_ids for f in top.patches[patch].source_face_ids)
    edges = reading.rail_a_source_edge_ids + reading.rail_b_source_edge_ids
    rows = strip_grid(faces, {source.edges[e].vertex_ids for e in edges})
    return (rows, seams) if rows else None


def _steps(lines, xyz):
    return tuple(fsum(dist(xyz[a], xyz[b]) for a, b in zip(left, right)) / len(left)
                 for left, right in zip(lines, lines[1:]))


def _orient_panels(panels):
    """Follow one boundary around the band, so corresponding rows have one index."""
    successor = {rail[0]: rail[-1] for rows, _ in panels.values() for rail in (rows[0], rows[-1][::-1])}
    if len(successor) != 2 * len(panels) or successor.keys() != set(successor.values()):
        return None
    rim = set()
    vertex = next(iter(successor))
    while vertex not in rim:
        rim.add(vertex)
        vertex = successor[vertex]
    if (len(rim) != len(panels)
            or any((rows[0][0] in rim) == (rows[-1][0] in rim) for rows, _ in panels.values())):
        return None
    return {p: (rows if rows[0][0] in rim else tuple(r[::-1] for r in rows[::-1]), seams)
            for p, (rows, seams) in panels.items()}


def plan_profile_rails(context: PipelineContext, topology: QuiltTopology) -> ProfileRailPlan:
    """Resolve complete families on the selected cuts without consulting a skeleton."""
    top = context.topology_snapshot
    ladders = {r.patch_id: r.readings for r in context.relation_snapshot.patch_quad_ladder_relations}
    incidence = build_chain_patch_chain_incidence_index(top)
    cuts = set(topology.uv_cut_chain_ids)
    standalone = {q.patch_ids[0]: q.id for q in topology.assembly.islands if len(q.patch_ids) == 1}
    straighten = context.feature_snapshot and context.feature_snapshot.options.straighten_strips
    proposals, notes = [], []
    for shell in top.shells.values():
        if not all(p in standalone and p in ladders for p in shell.patch_ids):
            continue
        panels = {p: _panel(context, p, ladders[p], incidence, cuts) for p in shell.patch_ids}
        if None in panels.values():
            continue
        panels = _orient_panels(panels)
        if not panels:
            notes.append(f"PROFILE_RAIL_REFUSED {shell.id} AMBIGUOUS_RIM")
            continue
        xyz = {v: context.source_snapshot.vertices[v].position
               for rows, _ in panels.values() for row in rows for v in row}
        sections = {p: tuple(zip(*rows)) for p, (rows, _) in panels.items()}
        if not all(_matches(tuple(map(xyz.get, a)), tuple(map(xyz.get, b)))
                   for lines in sections.values() for a, b in zip(lines, lines[1:])):
            notes.append(f"PROFILE_RAIL_REFUSED {shell.id} SECTION_MISMATCH")
            continue
        # A section shared across a cut contributes once to the family's profile.
        unique = set(chain.from_iterable(sections.values()))
        profile_steps = _steps(tuple(zip(*unique)), xyz) if straighten else ()
        for patch, (rows, seams) in panels.items():
            rail = max((rows[0], rows[-1]), key=lambda row: fsum(dist(xyz[a], xyz[b]) for a, b in zip(row, row[1:])))
            proposals.append(ProfileRailProposal(shell.id, patch, standalone[patch], seams, rows, rail,
                                                 _steps(sections[patch], xyz) if straighten else (), profile_steps))
    return ProfileRailPlan(tuple(proposals), tuple(notes))


def _sites(context, result, patch):
    sites = {}
    for face in context.topology_snapshot.patches[patch].source_face_ids:
        for v in context.source_snapshot.faces[face].vertex_ids:
            site = result.vertex_by_face_corner.get((face, v))
            if site is None or sites.setdefault(v, site) != site:
                return None
    return sites


def apply_profile_rails(context: PipelineContext, result: SolveResult,
                        profiles: ProfileRailPlan) -> tuple[SolveResult, tuple[str, ...]]:
    """Check compatibility and supply a candidate for the caller's post-fill quality check."""
    if result.axis_parallel_violations or result.seam_length_mismatches:
        return result, (*profiles.diagnostics, "PROFILE_RAIL_REFUSED INVALID_SKELETON")
    if not profiles.proposals:
        return result, profiles.diagnostics
    standalone = {q.patch_ids[0]: q.id for q in result.assembly.islands if len(q.patch_ids) == 1}
    cuts = set(result.uv_cut_chain_ids)
    snapshots = {s.island_id: s for s in result.constraints}
    conflicts = {s.island_id for s in result.skeletons if s.rail_frame_conflicts or s.node_frame_mismatches}
    pins = defaultdict(list)
    for pin in result.vertices:
        pins[pin.patch_id].append(pin)
    changes, notes = {}, list(profiles.diagnostics)
    for proposal in profiles.proposals:
        patch, island, rows = proposal.patch_id, proposal.island_id, proposal.rows
        if standalone.get(patch) != island or not cuts.issuperset(proposal.end_chains):
            return result, (*profiles.diagnostics, f"PROFILE_RAIL_REFUSED {island} CUT_MISMATCH")
        sites = _sites(context, result, patch)
        if not sites or sites.keys() != set(chain.from_iterable(rows)):
            return result, (*profiles.diagnostics, f"PROFILE_RAIL_REFUSED {island} OCCURRENCE_MISMATCH")
        snapshot = snapshots.get(island)
        if (island in conflicts or not snapshot or snapshot.frame != "FRAME_FREE" or snapshot.rows_a
                or snapshot.rows_b or snapshot.ladder_ties or snapshot.ladder_pins or snapshot.profile_grid_pinned):
            notes.append(f"PROFILE_RAIL_REFUSED {island} EXISTING_GUIDE")
            continue
        snapshot = snapshots[island] = replace(snapshot, profile_rows=(proposal.shell_id, rows))
        if proposal.profile_steps:
            xs = tuple(accumulate(proposal.rail_steps, initial=0.))
            ys = tuple(accumulate(proposal.profile_steps, initial=0.))
            changes[patch] = tuple(PinnedVertex(v, island, patch, (x, y), True, sites[v])
                                   for row, y in zip(rows, ys) for v, x in zip(row, xs))
            snapshots[island] = replace(snapshot, profile_grid_pinned=True)
            notes.append(f"PROFILE_RAIL_RECTANGLE {island} {patch} {len(xs)}x{len(ys)}")
        else:
            by_site = {p.vertex_id: p for p in pins[patch] if p.pinned}
            rails = [rail for rail in (rows[0], rows[-1]) if all(sites[v] in by_site for v in rail)]
            if len(rails) != 2:
                notes.append(f"PROFILE_RAIL_SKIPPED {island} {patch} COMPLETE_RAILS {len(rails)}/2")
                continue
            rail = proposal.strongest_rail
            changes[patch] = tuple(by_site[sites[v]] for v in rail)
            # Sliding refinement must not put the transverse equalities back.
            runs = tuple(replace(run, kind="FREE") if run.parent_chain_id in proposal.end_chains
                         and run.kind in ("SHARED_A", "SHARED_B") else run for run in snapshot.runs)
            snapshots[island] = replace(snapshot, runs=runs)
            notes.append(f"PROFILE_RAIL_RELEASED {island} {patch} {len(rail)}/{len(pins[patch])}")
    if not changes and tuple(snapshots.values()) == result.constraints:
        return result, tuple(notes)
    vertices = tuple(p for p in result.vertices if p.patch_id not in changes)
    return replace(result, vertices=vertices + tuple(chain.from_iterable(changes.values())),
                   constraints=tuple(snapshots.values())), tuple(notes)

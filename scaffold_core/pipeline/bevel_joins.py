"""
Layer: pipeline

Rules:
- Project the explicit Join Bevels request onto whole bound seams after pass 3.
- Keep DD-55 classes and all unrelated directives. G5 decides actual stitches.
- A junction is a leaf. Only a strip with compatible rail owners may bridge.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from math import cos, radians

from scaffold_core.constants import DEFAULT_FLOAT_EPSILON
from scaffold_core.layer_2_geometry.measures import dot, normalize
from scaffold_core.layer_4_features.model import FeatureConstraintKind
from scaffold_core.layer_5_runtime.islands import QuiltTopology
from scaffold_core.layer_5_runtime.pins import SolveResult
from scaffold_core.layer_5_runtime.skeleton import FRAME_FREE
from scaffold_core.pipeline.bevel_binding import BevelBinding, BevelChainKind, bevel_chain_roles
from scaffold_core.pipeline.context import PipelineContext
from scaffold_core.pipeline.inspection import inspect_chain_structure
from scaffold_core.pipeline.surface_paths import paired_sections
from scaffold_core.user_filters.model import (
    RULE_VERTICAL_APART_FROM_HORIZONTAL, PatchClass, SeamDirective, SeamDirectiveKind,
)

_PARALLEL = cos(radians(0.1))
_JOIN_RULE = "Join Bevels"
_UPRIGHT_RULE = "Join Bevels: prefer upright bridges"
_BELT_RULE = "Join Bevels: common horizontal support"


def _upright_score(context, chain_id, up):
    # Project the chord but divide by the length along the entire rail.
    facts = context.geometry_facts.chain_facts[chain_id]
    return abs(dot(facts.chord_direction, up)) * facts.straightness


def _cycle_cuts(context, bridges):
    """Cut a weaker rail only if more upright strips already connect its owners."""
    up = normalize(context.filter_snapshot.options.world_up)
    groups = defaultdict(list)
    for (a, b), seams in bridges:
        if a == b:
            continue
        ranks = []
        for seam in seams:
            score = _upright_score(context, seam.chain_id, up)
            ranks.append((1.0 if score >= _PARALLEL else round(score, 9), seam.chain_id))
        (weak, rail), (strong, _) = sorted(ranks)
        groups[weak].append((a, b, rail if weak < strong else None))

    parent = {}

    def root(p):
        parent.setdefault(p, p)
        while parent[p] != p:
            parent[p] = parent[parent[p]]
            p = parent[p]
        return p

    cuts = set()
    for score in sorted(groups, reverse=True):
        # Delay unions until the whole group has voted. Ties remain G5's choice.
        cuts.update(rail for a, b, rail in groups[score] if rail and root(a) == root(b))
        for a, b, _ in groups[score]:
            parent[root(a)] = root(b)
    return cuts


def _whole_side(topology, adjacent, patch, records):
    """Require one complete Chain and its exact pair of patch uses."""
    if not records or records[0].opposite is None:
        raise ValueError(f"BEVEL_JOIN_MISSING_SIDE {patch.id}")
    side = records[0]
    use, other = side.use, side.opposite
    chain = topology.chains.get(use.chain_id)
    seam = adjacent.get(use.chain_id)
    if (len(records) != 1 or chain is None or seam is None or use.patch_id != patch.id
            or topology.patch_chains.get(use.id) is not use or topology.patch_chains.get(other.id) is not other
            or {seam.first_patch_id, seam.second_patch_id} != {use.patch_id, other.patch_id}
            or {seam.first_patch_chain_id, seam.second_patch_chain_id} != {use.id, other.id}
            or len(side.edge_ids) != len(chain.source_edge_ids)
            or set(side.edge_ids) != set(chain.source_edge_ids)):
        raise ValueError(f"BEVEL_JOIN_PARTIAL_SIDE {patch.id} {use.chain_id}")
    return side, seam


def _corner_space(context, fans, junction, support, pair):
    """An isometric opening needs a gap at the one shared rail/contact vertex."""
    geometry, topology = context.geometry_facts, context.topology_snapshot
    # One vertex cannot prove clearance along a multi-edge end profile.
    if (len(topology.patches[junction].source_face_ids) != 1
            or any(len(topology.chains[end.chain_id].source_edge_ids) != 1 for _, _, end in pair)):
        return "compound contact"
    endpoints = [{use.start_vertex_id, use.end_vertex_id} for _, rail, end in pair for use in (rail, end)]
    shared = set.intersection(*endpoints)
    if len(shared) != 1 or geometry is None:
        return "missing corner"
    vertex, = shared
    facts = geometry.vertex_facts.get(vertex)
    expected = {junction, support, *(patch for patch, _, _ in pair)}
    if (not facts or facts.is_boundary or len(expected) != 4
            or fans.get(vertex) != Counter(expected)):
        return "incomplete corner"
    return None if facts.angle_defect > 0 else "no free sector"


def _junction_owner(junction, choices, supports, context, fans):
    """Resolve the belt first. Existing contact rank breaks ties within it."""
    shared = {p: pair for p, pair in supports.items() if len({s for s, _, _ in pair}) >= 2}
    reason = "ambiguous belt" if shared else "no common belt"
    if len(shared) == 1:
        support, pair = next(iter(shared.items()))
        if len(pair) == 2:
            reason = _corner_space(context, fans, junction, support, pair)
            if not reason:
                contacts = {end.chain_id for _, _, end in pair}
                return min(c for c in choices if c[2] in contacts)[2], _BELT_RULE
    return min(choices)[2], f"{_JOIN_RULE}: junction fallback ({reason})"


def plan_bevel_joins(context: PipelineContext, binding: BevelBinding) -> PipelineContext:
    """Supply a separate set of user directives without changing the source classification."""
    filters, topology = context.filter_snapshot, context.topology_snapshot
    if filters is None or topology is None or context.relation_snapshot is None or not filters.patch_classes:
        raise ValueError("BEVEL_JOIN_CONTEXT requires classified pass 3")
    junctions = {p.id for p in binding.junctions}
    bevels = junctions | {s.patch.id for s in binding.strips}
    if not bevels:
        return context
    classes = {c.patch_id: c.patch_class for c in filters.patch_classes if not c.is_bevel}
    adjacent = {}
    for a in context.relation_snapshot.patch_adjacencies.values():
        if a.first_patch_id in bevels or a.second_patch_id in bevels:
            if a.chain_id in adjacent or a.first_patch_id == a.second_patch_id:
                raise ValueError(f"BEVEL_JOIN_AMBIGUOUS {a.chain_id}")
            adjacent[a.chain_id] = a

    slots, contacts = defaultdict(list), defaultdict(list)
    for record in bevel_chain_roles(context, binding):
        if record.role is BevelChainKind.JUNCTION_CONTACT:
            contacts[record.strip_index, record.junction_index].append(record)
        elif record.role is not BevelChainKind.JUNCTION_BOUNDARY:
            slots[record.strip_index, record.slot].append(record)
    decisions, choices, bridges = {}, defaultdict(list), []
    supports = defaultdict(lambda: defaultdict(list))
    for i, strip in enumerate(binding.strips):
        if strip.reading.is_closed:
            raise ValueError(f"BEVEL_JOIN_CLOSED {strip.patch.id}")
        rails, seams = zip(*(_whole_side(topology, adjacent, strip.patch, slots[i, slot])
                             for slot in ("RAIL_A", "RAIL_B")))
        owners = [rail.opposite.patch_id for rail in rails]
        if (any(rail.role is not BevelChainKind.STRIP_SIDE for rail in rails)
                or any(p in bevels or p not in classes for p in owners)):
            raise ValueError(f"BEVEL_JOIN_OWNER {strip.patch.id}")
        same = classes[owners[0]] == classes[owners[1]]
        if same and classes[owners[0]] is PatchClass.VERTICAL:
            bridges.append((owners, seams))
        for seam, owner in zip(seams, owners):
            decisions[seam.chain_id] = same or classes[owner] is PatchClass.HORIZONTAL
        for end in ("START", "END"):
            records = slots[i, end]
            if not records:
                raise ValueError(f"BEVEL_JOIN_MISSING_END {strip.patch.id} {end}")
            if all(r.opposite is None for r in records):
                continue
            side, seam = _whole_side(topology, adjacent, strip.patch, records)
            decisions[seam.chain_id] = False
            if side.role is BevelChainKind.FREE_END:
                continue
            # The join policy requires a single reciprocal terminal per strip/junction pair.
            pair = contacts.pop((i, side.junction_index), ())
            if side.role is not BevelChainKind.STRIP_END or len(pair) != 1:
                raise ValueError(f"BEVEL_JOIN_CONTACT {seam.chain_id}")
            contact, = pair
            if (contact.slot != end or contact.use is not side.opposite
                    or contact.opposite is not side.use or contact.edge_ids != side.edge_ids):
                raise ValueError(f"BEVEL_JOIN_CONTACT {seam.chain_id}")
            owner = contact.use.patch_id
            choices[owner].append((not same, -seam.shared_length, seam.chain_id))
            for rail, neighbor in zip(rails, owners):
                # When both rails may join, the stitch tree can keep either.
                if not same and classes[neighbor] is PatchClass.HORIZONTAL:
                    supports[owner][neighbor].append((strip.patch.id, rail.opposite, contact.use))
    if contacts or choices.keys() != junctions or decisions.keys() != adjacent.keys():
        raise ValueError("BEVEL_JOIN_INCOMPLETE uncovered contacts or seams")
    geometry = context.geometry_facts
    fans, reasons = defaultdict(Counter), {}
    if geometry and choices:
        for fan in geometry.local_face_fan_facts.values():
            fans[fan.vertex_id][fan.patch_id] += 1
    for junction, candidates in choices.items():
        winner, reason = _junction_owner(junction, candidates, supports[junction], context, fans)
        decisions[winner], reasons[winner] = True, reason

    directives = []
    for d in filters.directives:
        a = adjacent.get(d.chain_id)
        if a is None:
            directives.append(d)
        elif (d.kind is not SeamDirectiveKind.SPLIT or d.rule != RULE_VERTICAL_APART_FROM_HORIZONTAL
              or {d.first_patch_id, d.second_patch_id} != {a.first_patch_id, a.second_patch_id}):
            raise ValueError(f"BEVEL_JOIN_CONFLICT {d.chain_id}")
    cuts = _cycle_cuts(context, bridges)
    for chain, join in sorted(decisions.items()):
        a = adjacent[chain]
        kind = SeamDirectiveKind.JOIN if join and chain not in cuts else SeamDirectiveKind.SPLIT
        rule = _UPRIGHT_RULE if chain in cuts else reasons.get(chain, _JOIN_RULE)
        directives.append(SeamDirective(chain, a.first_patch_id, a.second_patch_id, kind, rule))
    return replace(context, filter_snapshot=replace(filters, directives=tuple(directives)))


def check_bevel_joins(result: QuiltTopology, binding: BevelBinding) -> frozenset[str]:
    """Require actual rail attachments and exactly one stitch per junction."""
    sewn = result.stitched_chain_ids
    islands = result.assembly.island_by_patch_id
    degree = Counter()
    for strip in binding.strips:
        if not any(rail[0].use.chain_id in sewn for rail in (strip.rail_a, strip.rail_b)):
            raise ValueError(f"BEVEL_JOIN_DETACHED {strip.patch.id}")
        for end in (strip.start, strip.end):
            if end and end[0].opposite and end[0].use.chain_id in sewn:
                degree[end[0].opposite.patch_id] += 1
    if degree != Counter(p.id for p in binding.junctions):
        raise ValueError("BEVEL_JOIN_JUNCTION expected one sewn contact per junction")
    strips = {s.patch.id for s in binding.strips}
    return frozenset(islands[p] for seam in result.assembly.decisions
                     if seam.first_patch_id in strips or seam.second_patch_id in strips
                     for p in (seam.first_patch_id, seam.second_patch_id))


@dataclass(frozen=True)
class BeltCut:
    """Two outer cuts, conditional on G5 preserving every other attachment."""

    plan: PipelineContext
    cut: str
    members: frozenset[str]
    anchors: tuple[tuple[str, str, str], ...]
    previous_cut: str
    anchor_use_ids: tuple[str, ...]
    spine_heads: tuple[str, str]
    outer_cuts: frozenset[str]
    rails: frozenset[str]
    wall_use_ids: tuple[tuple[str, str], ...]
    profile_use_ids: tuple[tuple[str, str], ...]
    support_use_ids: tuple[str, ...]

    @property
    def rejoined(self) -> frozenset[str]:
        return frozenset((self.previous_cut,)) - self.outer_cuts

    def validate(self, topology):
        """Prove both components directly on the one accepted G5 tree."""
        assembly = topology.assembly
        owners = assembly.island_by_patch_id
        end = owners.get(self.anchors[0][0])
        parts = {i.id: frozenset(i.patch_ids) for i in assembly.islands}
        sides = {p for d in assembly.decisions if d.chain_id in self.rails
                 for p in (d.first_patch_id, d.second_patch_id)}
        rest = {owners.get(p) for p in sides - self.members}
        if (self.rails - topology.stitched_chain_ids != self.outer_cuts
                or self.rails.intersection(topology.uv_cut_chain_ids) != self.outer_cuts
                or parts.get(end) != self.members or len(rest) != 1 or end in rest or None in rest
                or any(p not in parts.get(owners.get(p), ()) for p in sides | self.members)):
            raise ValueError("BELT_CUT_CLUSTER_CHANGED")
        return next(iter(rest)), end


def _wall_profile_conflict(facts, a, b, rows, i):
    """Test the straight-row layout hypothesis, before any UV is written.

    From the same transverse rib on both rows, the two wall lengths locate
    the ends of the outer rail. Each bevel profile can move its endpoint
    along the row by at most its length. Disjoint intervals preclude a
    common station on the inner rail. Final UV checks cannot move a cut.
    """
    n = len(rows)
    walls, profiles, supports = [], [], []
    end = max(facts[u.chain_id].length for u in (rows[i].first, rows[i].second))
    for step, rib in ((-1, rows[i-3].end), (1, rows[(i+3) % n].start)):
        wall, profile = rows[(i + 2 * step) % n], rows[(i + step) % n]
        if not all(any(u is rib for u in spine.ribs) for spine in (a, b)):
            return None
        x, y = (facts[u.chain_id] for u in (wall.first, wall.second))
        # Opposite uses walk the two matching bends in reverse directions.
        if (min(x.length, y.length) <= end or x.chord_area_vector is None or y.chord_area_vector is None
                or dot(x.chord_area_vector, y.chord_area_vector)
                * wall.first.orientation_sign * wall.second.orientation_sign >= 0):
            return None
        reach = sum(facts[u.chain_id].length for u in (profile.first, profile.second))
        if abs(x.length - y.length) <= reach + DEFAULT_FLOAT_EPSILON * max(x.length, y.length):
            return None
        walls.append((wall.first.id, wall.second.id))
        profiles.append((profile.first.id, profile.second.id))
        supports.append(rib.id)
    return tuple(walls), tuple(profiles), tuple(supports)


def plan_belt_cut(plan: PipelineContext, binding: BevelBinding) -> BeltCut | None:
    """Propose detaching one end together with both bevels before the solve.

    Only a reciprocally completed belt can have deviations on both closed spines.
    Only the planner's own provisional cycle opening may move.
    """
    filters = plan.filter_snapshot
    directives = {d.chain_id: d for d in filters.directives}
    cuts = {d.chain_id for d in filters.directives if d.rule == _UPRIGHT_RULE and d.kind is SeamDirectiveKind.SPLIT}
    if not cuts:
        return None
    if len(cuts) != 1:
        raise ValueError("BELT_CUT_AMBIGUOUS")
    vertical = {c.patch_id for c in filters.patch_classes if not c.is_bevel and c.patch_class is PatchClass.VERTICAL}
    strips = {s.patch.id for s in binding.strips}
    previous, = cuts
    joins = {d.chain_id for d in filters.directives if d.kind is SeamDirectiveKind.JOIN}
    up = normalize(filters.options.world_up)
    graph = inspect_chain_structure(plan, binding)
    candidates = []
    for a, b, rows in paired_sections(graph):
        if not (a.status == b.status == "CLOSED" and a.deviations and b.deviations and len(rows) >= 6):
            continue
        ids = [r.first.patch_id for r in rows]
        rails = tuple(r.start.chain_id for r in rows)
        n = len(rows)
        if set(rails) - joins != cuts:
            continue
        for i, owner in enumerate(ids):
            if (owner not in vertical or ids[i-1] not in strips or ids[(i+1) % n] not in strips
                    or ids[i-2] not in vertical or ids[(i+2) % n] not in vertical):
                continue
            uses = (rows[i-1].start, rows[i].start, rows[i].end, rows[(i+1) % n].end)
            local = {u.chain_id for u in uses}
            if previous not in local or any(directives[k].rule != _JOIN_RULE for k in local - cuts):
                continue
            # Unequal wall arcs alone cannot identify an inclined end. Keep
            # the same four inclined rails between two upright witnesses.
            if any((_upright_score(plan, rails[(i+k) % n], up) >= _PARALLEL) != (k in (-2, 3))
                   for k in range(-2, 4)):
                continue
            outer = frozenset((uses[0].chain_id, uses[-1].chain_id))
            evidence = _wall_profile_conflict(plan.geometry_facts.chain_facts, a, b, rows, i)
            if evidence is None:
                continue
            members = {u.patch_id for u in uses}
            members.update(binding.junctions[c.junction_index].id for c in binding.contacts
                           if binding.strips[c.strip_index].patch.id in members and c.sides[0].use.chain_id in joins)
            candidates.append((outer, members, uses, (a.uses[0].id, b.uses[0].id), frozenset(rails), evidence))
    if len(candidates) != 1:
        raise ValueError("BELT_CUT_AMBIGUOUS" if candidates else "BELT_CUT_UNSUPPORTED")
    outer, members, uses, heads, rails, evidence = candidates[0]
    anchors = []
    for u in uses:
        run = plan.geometry_facts.chain_facts[u.chain_id].source_vertex_run
        anchors.append((u.patch_id, run[0], run[-1]))
    added = outer - cuts
    updated = []
    for d in filters.directives:
        if d.chain_id in added:
            d = replace(d, kind=SeamDirectiveKind.SPLIT, rule="Join Bevels: inclined belt support")
        elif d.chain_id == previous and previous not in outer:
            d = replace(d, kind=SeamDirectiveKind.JOIN, rule=_JOIN_RULE)
        updated.append(d)
    cut = next(u.chain_id for u in uses if u.chain_id in added)
    return BeltCut(replace(plan, filter_snapshot=replace(filters, directives=tuple(updated))),
                   cut, frozenset(members), tuple(anchors), previous, tuple(u.id for u in uses), heads,
                   outer, rails, *evidence)


def _guide_sides(context, result, strip):
    """Four directed sides of one simple owner loop, starting on a rail."""
    topology, geometry = context.topology_snapshot, context.geometry_facts
    owner = topology.patches[strip.patch_id]
    uses = strip.patch_chain_ids
    if (strip.rail_pair not in (0, 1) or len(uses) != 4 or len(owner.loop_ids) != 1
            or topology.loops[owner.loop_ids[0]].patch_chain_ids != uses):
        raise ValueError("STRIP_GUIDE_LOOP")
    sides, seen = [], set()
    first = tail = None
    for key in uses[strip.rail_pair:] + uses[:strip.rail_pair]:
        use = topology.patch_chains[key]
        chain = geometry.chain_facts[use.chain_id]
        ids = chain.source_vertex_run
        faces = geometry.patch_chain_facts[key].segment_side_face_ids
        if (use.patch_id != owner.id or not chain.segments or len(faces) != len(chain.segments)
                or len(ids) != len(faces) + 1 or None in faces):
            raise ValueError("STRIP_GUIDE_SIDE")
        steps = tuple(zip(faces, (s.source_edge_id for s in chain.segments)))
        if topology.vertices[use.start_vertex_id].source_vertex_ids == (ids[-1],):
            ids, steps = ids[::-1], steps[::-1]
        if first is None:
            first = ids[0]
        if ((tail is not None and tail != ids[0]) or seen.intersection(ids[:-1])
                or len(set(ids)) != len(ids)
                or topology.vertices[use.start_vertex_id].source_vertex_ids != (ids[0],)
                or topology.vertices[use.end_vertex_id].source_vertex_ids != (ids[-1],)):
            raise ValueError("STRIP_GUIDE_LOOP")
        seen.update(ids[:-1])
        tail = ids[-1]
        # Without a loop tessellation there is no proof that straightening
        # three sites of the same polygon leaves its triangles nondegenerate.
        sites = set(ids)
        if any(len(sites.intersection(context.source_snapshot.faces[f].vertex_ids)) >= 3
               for f in owner.source_face_ids):
            raise ValueError("STRIP_GUIDE_FACE_COLLAPSE_RISK")
        for (face, edge), a, b in zip(steps, ids, ids[1:]):
            poly = context.source_snapshot.faces[face]
            if (result.patch_by_source_face.get(face) != owner.id or edge not in poly.edge_ids
                    or {a, b} != set(context.source_snapshot.edges[edge].vertex_ids)
                    or a not in poly.vertex_ids
                    or poly.vertex_ids[(poly.vertex_ids.index(a) + 1) % len(poly.vertex_ids)] != b):
                raise ValueError("STRIP_GUIDE_SIDE")
        sides.append(steps)
    if tail != first:
        raise ValueError("STRIP_GUIDE_LOOP")
    return tuple(sides)


def joined_strip_guides(context: PipelineContext, binding: BevelBinding, result: SolveResult):
    """Editable post-fill guides for a free quilt with one owner and bevel leaves.

    A junction may hang from one attached strip by a single belt contact.
    The ordinary shared-patch STRAIGHT_STRIP layout stays suppressed. These
    (face, edge) pairs request marks on the owner's side of the existing UV.
    """
    if any(fact is None for fact in (context.feature_snapshot, context.filter_snapshot,
                                     context.topology_snapshot, context.geometry_facts, context.source_snapshot)):
        return {}, ("STRIP_GUIDE_CONTEXT",)
    leaves = {s.patch.id: s for s in binding.strips}
    roles = set(leaves) | {p.id for p in binding.junctions}
    candidates = defaultdict(list)
    for item in context.feature_snapshot.constraints:
        if item.kind is FeatureConstraintKind.STRAIGHT_STRIP and item.patch_id not in roles:
            if item.patch_id not in result.assembly.island_by_patch_id:
                return {}, (f"STRIP_GUIDE_MISSING_FACT {item.patch_id}",)
            candidates[result.assembly.island_by_patch_id[item.patch_id]].append(item)
    joined = {d.chain_id for d in context.filter_snapshot.directives
              if d.kind is SeamDirectiveKind.JOIN and d.rule == _JOIN_RULE}
    belt = {d.chain_id for d in context.filter_snapshot.directives
            if d.kind is SeamDirectiveKind.JOIN and d.rule == _BELT_RULE}
    attached = defaultdict(list)
    for contact in binding.contacts:
        if (not contact.sides or not 0 <= contact.strip_index < len(binding.strips)
                or not 0 <= contact.junction_index < len(binding.junctions)):
            continue
        leaf = binding.strips[contact.strip_index]
        node = binding.junctions[contact.junction_index]
        side = {"START": leaf.start, "END": leaf.end}.get(contact.end)
        if side is contact.sides and side[0].use.chain_id in result.stitched_chain_ids:
            attached[node.id].append((leaf, side))
    skeletons = {s.island_id: s for s in result.skeletons}
    pinned = {p.island_id for p in result.vertices if p.pinned}
    unresolved = {s.island_id for s in result.constraints if any(r.issues for r in s.runs)}
    guides, notes = {}, []
    for island in sorted(result.assembly.islands, key=lambda x: x.id):
        key = island.id
        if key not in candidates or len(island.patch_ids) < 2:
            continue
        try:
            if len(candidates[key]) != 1:
                raise ValueError("STRIP_GUIDE_MULTIPLE_OWNERS")
            strip = candidates[key][0]
            other = set(island.patch_ids) - {strip.patch_id}
            if strip.patch_id not in island.patch_ids or not other <= roles or strip.free_end_patch_chain_ids:
                raise ValueError("STRIP_GUIDE_UNSUPPORTED_PROFILE")
            sk = skeletons[key]
            if sk.frame != FRAME_FREE or key in pinned or sk.ladder_pins or sk.ladder_ties:
                raise ValueError("STRIP_GUIDE_FIXED")
            if (key in unresolved or sk.node_frame_mismatches or sk.rail_frame_conflicts
                    or sk.axis_a.contradiction_by_run or sk.axis_b.contradiction_by_run
                    or result.axis_parallel_violations or result.seam_length_mismatches):
                raise ValueError("STRIP_GUIDE_CONFLICT")
            sewn = set(island.stitched_chain_ids)
            if len(sewn) != len(other) or not sewn <= (joined | belt) & result.stitched_chain_ids:
                raise ValueError("STRIP_GUIDE_NOT_JOINED")
            remaining = sewn.copy()
            for pid in sorted(other - leaves.keys()):
                if len(attached[pid]) != 1:
                    raise ValueError("STRIP_GUIDE_JUNCTION")
                leaf, side = attached[pid][0]
                chain = side[0].use.chain_id
                edges = {s.edge_id for s in side}
                if (leaf.patch.id not in other or chain not in remaining or chain not in belt
                        or len(side) != len(edges) or edges & result.uv_cut_source_edge_ids
                        or edges != set(context.topology_snapshot.chains[chain].source_edge_ids)
                        or any(s.use is not side[0].use or s.use.patch_id != leaf.patch.id
                               or s.opposite is None or s.opposite.patch_id != pid for s in side)):
                    raise ValueError("STRIP_GUIDE_JUNCTION")
                remaining.remove(chain)
            for pid in sorted(other & leaves.keys()):
                leaf = leaves[pid]
                rails = [rail for rail in (leaf.rail_a, leaf.rail_b) if rail and rail[0].use.chain_id in sewn]
                if len(rails) != 1:
                    raise ValueError("STRIP_GUIDE_ATTACHMENT")
                rail = rails[0]
                chain = rail[0].use.chain_id
                use = rail[0].opposite
                edges = {s.edge_id for s in rail}
                if (chain not in remaining or chain not in joined or use is None or use.id not in strip.patch_chain_ids
                        or len(rail) != len(edges) or edges & result.uv_cut_source_edge_ids
                        or edges != set(context.topology_snapshot.chains[chain].source_edge_ids)
                        or any(s.opposite is not use or s.use.patch_id != pid for s in rail)):
                    raise ValueError("STRIP_GUIDE_ATTACHMENT")
                remaining.remove(chain)
            guides[key] = _guide_sides(context, result, strip)
        except KeyError:
            notes.append(f"STRIP_GUIDE_MISSING_FACT {key}")
        except ValueError as exc:
            notes.append(f"{exc} {key}")
    return guides, tuple(notes)

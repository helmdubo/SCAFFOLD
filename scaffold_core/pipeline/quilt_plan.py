"""
Layer: pipeline

Rules:
- Resolve structural directives before building a single island assembly.
- Placement consumes its frozen topology. UV validation cannot select a different quilt.
"""

from dataclasses import dataclass

from scaffold_core.layer_5_runtime.islands import QuiltTopology, build_islands, compile_quilt_topology
from scaffold_core.layer_5_runtime.pins import solve_quilt_topology
from scaffold_core.pipeline.bevel_binding import BevelBinding
from scaffold_core.pipeline.bevel_joins import BeltCut, check_bevel_joins, plan_belt_cut
from scaffold_core.pipeline.context import PipelineContext
from scaffold_core.pipeline.profile_rails import ProfileRailPlan, apply_profile_rails, plan_profile_rails
from scaffold_core.pipeline.slope_bands import SlopeBand, check_slope_frames, plan_slope_bands, slope_axes
from scaffold_core.pipeline.wall_belts import WallBelt, plan_wall_belts, wall_belt_islands


@dataclass(frozen=True)
class QuiltPlan:
    context: PipelineContext
    topology: QuiltTopology
    binding: BevelBinding | None
    belt: BeltCut | None
    belt_islands: tuple[str, ...]
    slopes: tuple[SlopeBand, ...]
    axes: tuple[tuple[str, tuple[str, ...]], ...]
    wall_belts: tuple[WallBelt, ...]
    walls: frozenset[str]
    profiles: ProfileRailPlan
    checked: frozenset[str]
    notes: tuple[str, ...]

    @property
    def route(self):
        if self.belt:
            return "BELT_CUT"
        if self.binding:
            return "JOIN_BEVELS"
        if self.slopes or self.walls or self.profiles.proposals:
            return "STRUCTURAL_BANDS"
        return "PASS_3"


def plan_quilts(context: PipelineContext, binding: BevelBinding | None = None, *, automatic=True) -> QuiltPlan:
    """Consume pass 3 with any requested bevel directives, then assemble once."""
    belt, notes, slopes, belts = None, (), (), ()
    if binding and automatic:
        try:
            belt = plan_belt_cut(context, binding)
        except ValueError as exc:
            if str(exc) not in ("BELT_CUT_AMBIGUOUS", "BELT_CUT_UNSUPPORTED"):
                raise
            notes = (str(exc),)
        if belt:
            context = belt.plan
    elif automatic:
        context, slopes = plan_slope_bands(context)
        context, belts = plan_wall_belts(context)

    assembly = build_islands(context)
    topology = compile_quilt_topology(context.topology_snapshot, assembly)
    joined = check_bevel_joins(topology, binding) if binding else frozenset()
    parts = belt.validate(topology) if belt else ()
    walls = wall_belt_islands(belts, assembly)
    axes = slope_axes(slopes, topology)
    centres = {assembly.island_by_patch_id[b.centre_patch_id] for b in slopes}
    # Both owners of a bevel boundary and newly isolated reveals require readback.
    owners = assembly.island_by_patch_id
    reveals = {owners[p] for belt in belts for d in assembly.decisions if d.chain_id in belt.contacts
               and belt.inner_members.intersection((d.first_patch_id, d.second_patch_id))
               for p in (d.first_patch_id, d.second_patch_id) if p not in belt.members | belt.inner_members}
    checked = joined.union(parts, axes, centres, reveals)
    profiles = plan_profile_rails(context, topology) if automatic and not binding else ProfileRailPlan((), ())
    return QuiltPlan(context, topology, binding, belt, parts, slopes, tuple(axes.items()),
                     belts, walls, profiles, checked, notes)


def solve_quilts(plan: QuiltPlan, *, structural_rows: bool):
    result = solve_quilt_topology(plan.context, plan.topology, structural_rows=structural_rows)
    check_slope_frames(plan.slopes, result)
    if plan.walls:
        if (result.axis_parallel_violations or result.seam_length_mismatches
                or result.rail_frame_conflicts or result.node_frame_mismatches):
            raise ValueError("WALL_BELT_FRAME")
        if not plan.walls <= {s.island_id for s in result.skeletons
                              if not s.axis_a.contradiction_by_run and not s.axis_b.contradiction_by_run}:
            raise ValueError("WALL_BELT_CONTRADICTION")
    notes = plan.notes
    if plan.profiles.proposals or plan.profiles.diagnostics:
        result, messages = apply_profile_rails(plan.context, result, plan.profiles)
        notes += messages
    topology = plan.topology
    if (result.assembly is not topology.assembly or result.stitched_chain_ids != topology.stitched_chain_ids
            or result.uv_cut_chain_ids != topology.uv_cut_chain_ids
            or result.uv_cut_source_edge_ids != topology.uv_cut_source_edge_ids):
        raise ValueError("QUILT_TOPOLOGY_CHANGED")
    return result, notes

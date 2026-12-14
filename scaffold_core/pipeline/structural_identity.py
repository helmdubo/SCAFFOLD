"""
Layer: pipeline

Rules:
- Project existing final PatchChains only. Never rename or split topology.
- The caller supplies mesh and vertex identities. Every key is local to mesh_id.
- Follow DD-51 face winding, including both uses of a self seam.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from types import MappingProxyType
from typing import Iterable, Mapping

from scaffold_core.ids import ChainId, PatchChainId, PatchId, SourceEdgeId, SourceFaceId, SourceVertexId
from scaffold_core.layer_0_source.snapshot import SourceMeshSnapshot
from scaffold_core.layer_1_topology.build import (
    is_patch_boundary_edge,
    marked_patch_boundary_edge_ids,
    selected_edge_incidence,
    selected_face_ids,
)
from scaffold_core.layer_1_topology.model import BoundaryLoopKind, SurfaceModel


EdgeKey = tuple[int, int]
FaceKey = tuple[int, ...]
PatchKey = tuple[FaceKey, ...]
ChainKey = tuple[EdgeKey, ...]
PatchChainKey = tuple[PatchKey, ChainKey, EdgeKey]


@dataclass(frozen=True)
class StructuralIdentity:
    mesh_id: str
    edges: Mapping[SourceEdgeId, EdgeKey]
    faces: Mapping[SourceFaceId, FaceKey]
    patches: Mapping[PatchId, PatchKey]
    chains: Mapping[ChainId, ChainKey]
    patch_chains: Mapping[PatchChainId, PatchChainKey]
    _sides: Mapping[EdgeKey, tuple[tuple[PatchChainId, int], ...]]

    def resolve_side(self, a: int, b: int) -> PatchChainId:
        """Resolve an oriented boundary segment in this mesh namespace."""
        return self._side_position(a, b)[0]

    def _side_position(self, a: int, b: int) -> tuple[PatchChainId, int]:
        if type(a) is not int or type(b) is not int or a <= 0 or b <= 0 or a == b:
            raise ValueError("SIDE_INVALID")
        matches = self._sides.get((a, b), ())
        if not matches:
            raise ValueError("SIDE_MISSING")
        if len(matches) != 1:
            raise ValueError("SIDE_AMBIGUOUS")
        return matches[0]

    def resolve_span(self, directed_edges: Iterable[EdgeKey]) -> tuple[PatchChainId, ChainKey]:
        """Resolve consecutive edges of one existing use, retaining only the requested subset."""
        uid = end = previous = None
        keys = set()
        try:
            iterator = iter(directed_edges)
        except TypeError as exc:
            raise ValueError("SPAN_INVALID") from exc
        for pair in iterator:
            try:
                a, b = pair
            except (TypeError, ValueError) as exc:
                raise ValueError("SPAN_INVALID") from exc
            owner, position = self._side_position(a, b)
            key = (min(a, b), max(a, b))
            if key in keys:
                raise ValueError("SPAN_REPEATED_EDGE")
            if uid is not None:
                if owner != uid:
                    raise ValueError("SPAN_MULTIPLE_USES")
                if a != end:
                    raise ValueError("SPAN_DISCONNECTED")
                if position != (previous + 1) % len(self.patch_chains[uid][1]):
                    raise ValueError("SPAN_OUT_OF_ORDER")
            uid, end, previous = owner, b, position
            keys.add(key)
        if uid is None:
            raise ValueError("SPAN_EMPTY")
        return uid, tuple(sorted(keys))


def _source_keys(source, ids):
    edges = {}
    for eid, edge in source.edges.items():
        if len(edge.vertex_ids) != 2:
            raise ValueError("EDGE_INVALID")
        a, b = (ids[v] for v in edge.vertex_ids)
        if a == b:
            raise ValueError("EDGE_INVALID")
        edges[eid] = (min(a, b), max(a, b))
    if len(set(edges.values())) != len(edges):
        raise ValueError("EDGE_KEY_COLLISION")

    faces = {}
    for fid, face in source.faces.items():
        cycle = tuple(ids[v] for v in face.vertex_ids)
        if len(cycle) < 3 or len(set(cycle)) != len(cycle) or len(face.edge_ids) != len(cycle):
            raise ValueError("FACE_INVALID")
        for i, eid in enumerate(face.edge_ids):
            if edges[eid] != tuple(sorted((cycle[i], cycle[(i + 1) % len(cycle)]))):
                raise ValueError("FACE_EDGE_MISMATCH")
        first = cycle.index(min(cycle))
        faces[fid] = cycle[first:] + cycle[:first]
    if len(set(faces.values())) != len(faces):
        raise ValueError("FACE_KEY_COLLISION")
    return edges, faces


def _endpoint(topology, ids, vid):
    origins = topology.vertices[vid].source_vertex_ids
    if len(origins) != 1:
        raise ValueError("CHAIN_ENDPOINT_INVALID")
    return ids[origins[0]]


def _chain_steps(topology, chain, edges, ids):
    current = _endpoint(topology, ids, chain.start_vertex_id)
    steps = {}
    for eid in chain.source_edge_ids:
        a, b = edges[eid]
        if current not in (a, b):
            raise ValueError("CHAIN_DISCONNECTED")
        following = b if current == a else a
        steps[a, b] = (current, following)
        current = following
    if not steps or current != _endpoint(topology, ids, chain.end_vertex_id):
        raise ValueError("CHAIN_ENDPOINT_INVALID")
    return steps


def _check_use_endpoints(topology, ids, use, steps):
    # DD-37: seam occurrences can differ, so compare their source identities.
    start = _endpoint(topology, ids, use.start_vertex_id)
    end = _endpoint(topology, ids, use.end_vertex_id)
    chain = topology.chains[use.chain_id]
    a = _endpoint(topology, ids, chain.start_vertex_id)
    b = _endpoint(topology, ids, chain.end_vertex_id)
    if a == b:
        # DD-51: closed uses can start anywhere on the same cycle.
        if start != end or not any(start == v for v, _ in steps.values()):
            raise ValueError("PATCH_CHAIN_ENDPOINT_MISMATCH")
    elif (start, end) != ((a, b) if use.orientation_sign == 1 else (b, a)):
        raise ValueError("PATCH_CHAIN_ENDPOINT_MISMATCH")


def _project(source, topology, ids, mesh_id):
    if any(loop.kind == BoundaryLoopKind.DEGRADED for loop in topology.loops.values()):
        raise ValueError("BOUNDARY_LOOP_DEGRADED")
    edges, faces = _source_keys(source, ids)
    selected = selected_face_ids(source)
    owners = {}
    patches = {}
    for pid, patch in topology.patches.items():
        if not patch.source_face_ids:
            raise ValueError("PATCH_EMPTY")
        patches[pid] = tuple(sorted(faces[f] for f in patch.source_face_ids))
        for fid in patch.source_face_ids:
            if fid in owners:
                raise ValueError("PATCH_FACE_COLLISION")
            owners[fid] = pid
    if set(selected) != owners.keys() or len(selected) != len(owners):
        raise ValueError("PATCH_COVERAGE_INCOMPLETE")

    # Audit final uses against source face winding, also for closed chains.
    marks = marked_patch_boundary_edge_ids(source)
    incidence = selected_edge_incidence(source, selected)
    boundary = {e for e, fs in incidence.items() if is_patch_boundary_edge(e, fs, marks)}
    expected = Counter()
    for fid, pid in owners.items():
        face = source.faces[fid]
        cycle = face.vertex_ids
        for i, eid in enumerate(face.edge_ids):
            if eid in boundary:
                expected[pid, ids[cycle[i]], ids[cycle[(i + 1) % len(cycle)]]] += 1

    chains, steps = {}, {}
    seen = set()
    for cid, chain in topology.chains.items():
        for eid in chain.source_edge_ids:
            if eid in seen:
                raise ValueError("CHAIN_EDGE_COLLISION")
            seen.add(eid)
        chains[cid] = tuple(sorted(edges[e] for e in chain.source_edge_ids))
        steps[cid] = _chain_steps(topology, chain, edges, ids)
    if seen != boundary:
        raise ValueError("CHAIN_COVERAGE_INCOMPLETE")

    sides = defaultdict(list)
    uses = {}
    actual = Counter()
    seen_uses = set()
    for uid, use in topology.patch_chains.items():
        pid, cid = use.patch_id, use.chain_id
        loop = topology.loops[use.loop_id]
        if (loop.patch_id != pid or not 0 <= use.position_in_loop < len(loop.patch_chain_ids)
                or loop.patch_chain_ids[use.position_in_loop] != uid):
            raise ValueError("PATCH_CHAIN_LOOP_MISMATCH")
        _check_use_endpoints(topology, ids, use, steps[cid])
        # The raw orientation sign depends on which patch materialized the
        # Chain first. Orient its lexicographically least edge in this use.
        anchor = steps[cid][chains[cid][0]]
        if use.orientation_sign < 0:
            anchor = anchor[::-1]
        for position, (a, b) in enumerate(steps[cid].values()):
            if use.orientation_sign < 0:
                a, b = b, a
                position = len(steps[cid]) - 1 - position
            sides[a, b].append((uid, position))
            actual[pid, a, b] += 1
        if (pid, cid, anchor) in seen_uses:
            raise ValueError("PATCH_CHAIN_KEY_COLLISION")
        seen_uses.add((pid, cid, anchor))
        uses[uid] = (patches[pid], chains[cid], anchor)
    if actual != expected or sum(len(loop.patch_chain_ids) for loop in topology.loops.values()) != len(uses):
        raise ValueError("PATCH_CHAIN_COVERAGE_MISMATCH")
    return StructuralIdentity(
        mesh_id, MappingProxyType(edges), MappingProxyType(faces), MappingProxyType(patches),
        MappingProxyType(chains), MappingProxyType(uses),
        MappingProxyType({pair: tuple(matches) for pair, matches in sides.items()}),
    )


def build_structural_identity(
    source: SourceMeshSnapshot,
    topology_snapshot: SurfaceModel,
    mesh_id: str,
    vertex_ids: Mapping[SourceVertexId, int],
) -> StructuralIdentity:
    """Build a read-only index. Compare keys only within the same mesh_id."""
    if not isinstance(mesh_id, str) or not mesh_id.strip():
        raise ValueError("MESH_ID_INVALID")
    if not isinstance(vertex_ids, Mapping) or vertex_ids.keys() != source.vertices.keys():
        raise ValueError("VERTEX_ID_COVERAGE_MISMATCH")
    if any(type(i) is not int or i <= 0 for i in vertex_ids.values()):
        raise ValueError("VERTEX_ID_INVALID")
    if len(set(vertex_ids.values())) != len(vertex_ids):
        raise ValueError("VERTEX_ID_COLLISION")
    try:
        return _project(source, topology_snapshot, vertex_ids, mesh_id)
    except KeyError as exc:
        raise ValueError("SOURCE_REFERENCE_MISSING") from exc

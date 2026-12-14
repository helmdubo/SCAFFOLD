"""
Layer: tests

Rules:
- Traverse quad cycles supplied by one island only.
- Refuse missing, ambiguous or partial profile rows.
"""

from itertools import permutations

import pytest

from scaffold_core.layer_5_runtime.uv_quality import strip_grid


FACES = ((0, 1, 4, 3), (1, 2, 5, 4), (3, 4, 7, 6), (4, 5, 8, 7))
RAILS = {(0, 1), (1, 2), (6, 7), (7, 8)}


def test_each_row_has_the_same_winding_and_is_independent_of_face_order():
    for faces in permutations(FACES):
        shifted = tuple(f[i:] + f[:i] for i, f in enumerate(faces))
        assert strip_grid(shifted, RAILS) == ((0, 1, 2), (3, 4, 5), (6, 7, 8))
        reversed_faces = tuple(f[::-1] for f in faces)
        assert strip_grid(reversed_faces, RAILS) == ((2, 1, 0), (5, 4, 3), (8, 7, 6))


def test_only_the_supplied_rails_determine_the_direction():
    assert strip_grid(FACES, {(0, 3), (3, 6), (2, 5), (5, 8)}) == ((2, 5, 8), (1, 4, 7), (0, 3, 6))
    assert strip_grid(((50, 30, 20, 10),), {(30, 50), (10, 20)}) == ((20, 10), (30, 50))


@pytest.mark.parametrize("rails", [
    set(),
    RAILS - {(0, 1)},
    {(0, 1), (6, 7)},  # only the left profile
    {(0, 1), (1, 2), (3, 4), (4, 5)},  # an interior row
    {(0, 1), (1, 2), (2, 5), (5, 8)},  # adjacent sides
    {(0, 1), (1, 2), (6, 7), (7, 9)},  # foreign edge
    {(0, 1), (2, 5), (3, 6), (7, 8)},  # disconnected fragments
])
def test_only_two_complete_opposite_boundary_chains(rails):
    assert strip_grid(FACES, rails) == ()


@pytest.mark.parametrize("faces", [
    (),
    FACES[:-1],
    FACES[:2] + ((3, 4, 7), (7, 6, 3)) + FACES[3:],
    FACES[:1] + (FACES[1][::-1],) + FACES[2:],
    FACES[:2] + ((3, 4, 4, 6),) + FACES[3:],
    FACES + FACES[:2],  # nonmanifold
    FACES + ((10, 11, 12, 13), (11, 14, 15, 12)),  # second component
    (FACES[0], (1, 2, 5, 9), FACES[2], (9, 5, 8, 7)),  # internal slit
    ((0, 1, 4, 3), (1, 2, 3, 4), (3, 4, 7, 6), (4, 3, 8, 7)),  # pinched row
])
def test_never_returns_a_partial_or_tessellated_grid(faces):
    assert strip_grid(faces, RAILS) == ()

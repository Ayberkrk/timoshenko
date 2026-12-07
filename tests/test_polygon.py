import dataclasses
import json
import math

import numpy as np
import pytest

import timoshenko as tm


def rectangle(x0, y0, width, height):
    return [(x0, y0), (x0 + width, y0), (x0 + width, y0 + height), (x0, y0 + height)]


def test_rectangle_matches_section_formula_and_is_translation_invariant():
    reference = tm.rectangle_section(0.3, 0.6)
    for origin in ((0.0, 0.0), (1.0e6, -2.5e6)):
        result = tm.polygon_section(rectangle(*origin, 0.3, 0.6))
        assert result.area_m2 == pytest.approx(reference.area_m2, rel=1e-9)
        assert result.second_moment_x_m4 == pytest.approx(reference.second_moment_y_m4, rel=1e-6)
        assert result.second_moment_y_m4 == pytest.approx(reference.second_moment_z_m4, rel=1e-6)
        assert result.product_moment_xy_m4 == pytest.approx(0.0, abs=1e-9)
        assert result.centroid_x_m == pytest.approx(origin[0] + 0.15)
        assert result.centroid_y_m == pytest.approx(origin[1] + 0.3)


def test_right_triangle_centroid_and_product_moment():
    b, h = 0.6, 0.9
    result = tm.polygon_section([(0.0, 0.0), (b, 0.0), (0.0, h)])
    assert result.area_m2 == pytest.approx(b * h / 2)
    assert (result.centroid_x_m, result.centroid_y_m) == pytest.approx((b / 3, h / 3))
    assert result.second_moment_x_m4 == pytest.approx(b * h**3 / 36)
    assert result.second_moment_y_m4 == pytest.approx(h * b**3 / 36)
    assert result.product_moment_xy_m4 == pytest.approx(-(b**2) * h**2 / 72)
    assert result.section_modulus_x_positive_m3 == pytest.approx(
        result.second_moment_x_m4 / (2 * h / 3)
    )
    assert result.section_modulus_x_negative_m3 == pytest.approx(
        result.second_moment_x_m4 / (h / 3)
    )
    assert result.principal_second_moment_max_m4 >= result.principal_second_moment_min_m4 > 0.0


def test_winding_and_explicit_closure_do_not_change_result():
    ring = rectangle(0.0, 0.0, 0.4, 0.2)
    forward = dataclasses.astuple(tm.polygon_section(ring))
    assert dataclasses.astuple(tm.polygon_section(ring[::-1])) == pytest.approx(forward, abs=1e-15)
    assert dataclasses.astuple(tm.polygon_section(ring + [ring[0]])) == pytest.approx(
        forward, abs=1e-15
    )


def test_hollow_rectangle_matches_rectangular_tube():
    b, h, t = 0.15, 0.25, 0.008
    tube = tm.rectangular_tube_section(b, h, t)
    result = tm.polygon_section(
        rectangle(0, 0, b, h), holes=[rectangle(t, t, b - 2 * t, h - 2 * t)[::-1]]
    )
    assert result.area_m2 == pytest.approx(tube.area_m2)
    assert result.second_moment_x_m4 == pytest.approx(tube.second_moment_y_m4)
    assert result.second_moment_y_m4 == pytest.approx(tube.second_moment_z_m4)


def test_i_section_outline_matches_i_section_formula():
    b, h, tw, tf = 0.2, 0.4, 0.01, 0.015
    x1, x2 = (b - tw) / 2, (b + tw) / 2
    outline = [
        (0, 0),
        (b, 0),
        (b, tf),
        (x2, tf),
        (x2, h - tf),
        (b, h - tf),
        (b, h),
        (0, h),
        (0, h - tf),
        (x1, h - tf),
        (x1, tf),
        (0, tf),
    ]
    reference = tm.i_section(b, h, tw, tf)
    result = tm.polygon_section(outline)
    assert result.area_m2 == pytest.approx(reference.area_m2)
    assert result.second_moment_x_m4 == pytest.approx(reference.second_moment_y_m4)
    assert result.second_moment_y_m4 == pytest.approx(reference.second_moment_z_m4)


def test_rotation_preserves_principal_moments():
    base = tm.polygon_section(rectangle(0, 0, 0.5, 0.1))
    theta = math.radians(27.0)
    c, s = math.cos(theta), math.sin(theta)
    rotated = tm.polygon_section(
        [(c * x - s * y, s * x + c * y) for x, y in rectangle(0, 0, 0.5, 0.1)]
    )
    tensor = np.array(
        [
            [rotated.second_moment_x_m4, -rotated.product_moment_xy_m4],
            [-rotated.product_moment_xy_m4, rotated.second_moment_y_m4],
        ]
    )
    principal = sorted(np.linalg.eigvalsh(tensor))
    assert principal == pytest.approx(
        sorted([base.second_moment_x_m4, base.second_moment_y_m4]), rel=1e-9
    )
    assert rotated.principal_second_moment_min_m4 == pytest.approx(principal[0], rel=1e-9)
    assert rotated.principal_second_moment_max_m4 == pytest.approx(principal[1], rel=1e-9)
    major_axis = np.array(
        [math.cos(rotated.principal_axis_angle_rad), math.sin(rotated.principal_axis_angle_rad)]
    )
    major_inertia = major_axis @ tensor @ major_axis
    assert major_inertia == pytest.approx(rotated.principal_second_moment_max_m4, rel=1e-9)


def test_polygon_bending_stress_includes_axial_and_biaxial_terms():
    width, height = 0.4, 0.2
    section = tm.polygon_section(rectangle(0.0, 0.0, width, height))
    axial, moment_x, moment_y = 120e3, 18e3, 9e3
    points = [(0.0, 0.0), (width, 0.0), (width, height), (0.0, height)]
    stresses = tm.polygon_bending_stress_pa(
        section, points, axial_force_n=axial, moment_x_n_m=moment_x, moment_y_n_m=moment_y
    )
    expected = [
        axial / section.area_m2
        - moment_y * (x - width / 2) / section.second_moment_y_m4
        + moment_x * (y - height / 2) / section.second_moment_x_m4
        for x, y in points
    ]
    assert stresses == pytest.approx(expected)
    assert tm.polygon_bending_stress_pa(
        section, [(section.centroid_x_m, section.centroid_y_m)], axial_force_n=axial
    ) == pytest.approx((axial / section.area_m2,))


def test_regular_polygon_converges_to_circle():
    radius, sides = 0.2, 500
    ring = [
        (radius * math.cos(2 * math.pi * i / sides), radius * math.sin(2 * math.pi * i / sides))
        for i in range(sides)
    ]
    result = tm.polygon_section(ring)
    assert result.second_moment_x_m4 == pytest.approx(math.pi * radius**4 / 4, rel=1e-3)
    assert result.product_moment_xy_m4 == pytest.approx(0.0, abs=1e-12)


@pytest.mark.parametrize(
    ("outer", "holes", "message"),
    [
        ([(0, 0), (1, 1), (1, 0), (0, 1)], (), "ring 0 must not self-intersect"),
        ([(0, 0), (1, 0), (2, 0)], (), "backtracking overlapping edge"),
        (
            rectangle(0, 0, 1, 1),
            [rectangle(0.5, 0.5, 1, 1)],
            "hole 0 must not touch or cross the outer ring",
        ),
        (
            rectangle(0, 0, 1, 1),
            [rectangle(2, 2, 0.1, 0.1)],
            "hole 0 must be strictly inside the outer ring",
        ),
        (
            rectangle(0, 0, 1, 1),
            [rectangle(0.1, 0.1, 0.3, 0.3), rectangle(0.2, 0.2, 0.3, 0.3)],
            "holes 0 and 1 must not overlap",
        ),
        (
            [(0, 0), (1, 0), (1, 0), (0, 1)],
            (),
            "outer must not contain repeated consecutive vertices",
        ),
    ],
    ids=["bowtie", "collinear", "hole-crosses", "hole-outside", "holes-overlap", "repeated-vertex"],
)
def test_invalid_geometry_is_rejected(outer, holes, message):
    with pytest.raises(ValueError, match=message):
        tm.polygon_section(outer, holes=holes)


def test_vertex_limit():
    ring = [(math.cos(2 * math.pi * i / 513), math.sin(2 * math.pi * i / 513)) for i in range(513)]
    with pytest.raises(ValueError, match="at most 512 total vertices"):
        tm.polygon_section(ring)


def test_polygon_section_properties_to_dict_is_json_ready():
    result = tm.polygon_section([(0.0, 0.0), (0.2, 0.0), (0.0, 0.1)])
    fields = [
        "area_m2",
        "centroid_x_m",
        "centroid_y_m",
        "second_moment_x_m4",
        "second_moment_y_m4",
        "product_moment_xy_m4",
        "section_modulus_x_positive_m3",
        "section_modulus_x_negative_m3",
        "section_modulus_y_positive_m3",
        "section_modulus_y_negative_m3",
    ]
    data = result.to_dict()
    assert list(data) == fields
    assert data == {name: getattr(result, name) for name in fields}
    assert json.loads(json.dumps(data)) == data


@pytest.mark.parametrize(
    ("vertices", "message"),
    [
        ([(0, 0), (1, 0)], "at least three distinct vertices"),
        ([(0, 0), (1, 0), (0, float("nan"))], "coordinates must be finite"),
        ([(0, 0), (1, 0), (0, 1, 2)], "iterable of finite"),
        ([None, (1, 0), (0, 1)], "iterable of finite"),
    ],
)
def test_polygon_rejects_invalid_vertex_data(vertices, message):
    with pytest.raises(ValueError, match=message):
        tm.polygon_section(vertices)


@pytest.mark.parametrize("load", ["axial_force_n", "moment_x_n_m", "moment_y_n_m"])
def test_polygon_stress_rejects_nonfinite_loads(load):
    section = tm.polygon_section(rectangle(0, 0, 1, 1))
    with pytest.raises(ValueError, match="force and moments must be finite"):
        tm.polygon_bending_stress_pa(section, [(0, 0)], **{load: float("nan")})


@pytest.mark.parametrize(
    ("points", "message"),
    [
        ([], "at least one stress sample point"),
        ([(0, 0, 0)], "exactly two coordinates"),
        ([(float("inf"), 0)], "coordinates must be finite"),
        ([None], "finite \\(x, y\\) coordinate pairs"),
    ],
)
def test_polygon_stress_rejects_invalid_points(points, message):
    section = tm.polygon_section(rectangle(0, 0, 1, 1))
    with pytest.raises(ValueError, match=message):
        tm.polygon_bending_stress_pa(section, points)


def test_polygon_stress_requires_valid_section_and_inertia():
    with pytest.raises(TypeError, match="section must be a PolygonSectionProperties"):
        tm.polygon_bending_stress_pa(None, [(0, 0)])
    section = tm.polygon_section(rectangle(0, 0, 1, 1))
    singular = dataclasses.replace(section, second_moment_x_m4=0.0)
    with pytest.raises(ValueError, match="inertia tensor must be positive definite"):
        tm.polygon_bending_stress_pa(singular, [(0, 0)])

#!/usr/bin/env python3
"""Read-only, bounded Blender inspection; never saves or edits the input .blend.

Run in Blender (not a separately installed bpy package):
  blender --background /absolute/model.blend --python-exit-code 1 \
    --python /absolute/blender_probe.py -- \
    --expected-file /absolute/model.blend --out /absolute/new-report.json

Only temporary evaluated meshes and their triangulation caches are created and
released. No operators, datablock edits, packing, unpacking, or saving are used.
The source file is SHA-256 checked both before and after inspection. Existing
output paths are always refused. A successful report is NOT a printing,
watertightness, complete topology, collision, or assembly certification.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import struct
import sys
from datetime import datetime, timezone

import bpy


SCHEMA_VERSION = "yuu.blender_probe/1"
INSTANCE_SAMPLE_LIMIT = 100
INDEX_SAMPLE_LIMIT = 20


class ProbeError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def measured(**values):
    return {"status": "measured", **values}


def not_measured(reason, **values):
    return {"status": "not_measured", "reason": reason, **values}


def finite_number(value):
    value = float(value)
    return value if math.isfinite(value) else None


def matrix_rows(matrix):
    return [[finite_number(value) for value in row] for row in matrix]


def normalized_path(value, *, strict=False):
    return os.path.normcase(str(Path(value).expanduser().resolve(strict=strict)))


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def id_reference(datablock):
    if datablock is None:
        return None
    library = getattr(datablock, "library", None)
    return {
        "name": datablock.name_full,
        "library": library.filepath if library else None,
    }


def id_sort_key(datablock):
    ref = id_reference(datablock)
    return (ref["library"] or "", ref["name"])


class Fingerprint:
    """Versioned, index-sensitive hashes; no rounding or fuzzy equivalence."""

    def __init__(self, kind):
        self.digest = hashlib.sha256()
        self.text("yuu.blender_probe.fingerprint.v1")
        self.text(kind)

    def integer(self, value):
        self.digest.update(struct.pack("<q", int(value)))

    def text(self, value):
        encoded = str(value).encode("utf-8", errors="surrogatepass")
        self.integer(len(encoded))
        self.digest.update(encoded)

    def floating(self, value):
        value = float(value)
        # Canonicalize NaN payloads and signed zero, retaining infinities.
        if math.isnan(value):
            self.digest.update(bytes.fromhex("000000000000f87f"))
        else:
            self.digest.update(struct.pack("<d", 0.0 if value == 0.0 else value))

    def hexdigest(self):
        return self.digest.hexdigest()


def uv_fingerprints(mesh):
    aggregate = Fingerprint("uv_layers_in_datablock_order")
    aggregate.integer(len(mesh.uv_layers))
    layers = []
    for layer in mesh.uv_layers:
        digest = Fingerprint("uv_layer_name_and_loop_order")
        digest.text(layer.name)
        uv_collection = getattr(layer, "uv", None)
        if uv_collection is not None:
            values = (tuple(item.vector) for item in uv_collection)
            count = len(uv_collection)
        else:
            values = (tuple(item.uv) for item in layer.data)
            count = len(layer.data)
        digest.integer(count)
        non_finite = 0
        for uv in values:
            non_finite += int(not all(math.isfinite(value) for value in uv))
            for value in uv:
                digest.floating(value)
        value = digest.hexdigest()
        aggregate.text(layer.name)
        aggregate.text(value)
        layers.append(measured(
            name=layer.name,
            loop_value_count=count,
            non_finite_uv_count=non_finite,
            active_render=bool(layer.active_render),
            sha256=value,
        ))
    return measured(
        sha256=aggregate.hexdigest(),
        layer_count=len(layers),
        layers=layers,
        active_layer_index=mesh.uv_layers.active_index if layers else None,
        not_checked=["UV overlaps", "UV distortion", "seam quality", "texture appearance"],
    )


def bounding_box(points, mm_per_unit):
    valid_points = [point for point in points if all(math.isfinite(v) for v in point)]
    invalid = len(points) - len(valid_points)
    if not valid_points:
        return not_measured(
            "No finite evaluated vertices are available.",
            finite_vertex_count=0,
            non_finite_vertex_count=invalid,
            world_blender_units=None,
            world_mm=None,
        )
    low = [min(point[axis] for point in valid_points) for axis in range(3)]
    high = [max(point[axis] for point in valid_points) for axis in range(3)]
    dimensions = [high[axis] - low[axis] for axis in range(3)]
    return {
        "status": "partially_measured" if invalid else "measured",
        "method": "Axis-aligned bounds of transformed evaluated vertices, not Object.dimensions.",
        "finite_vertex_count": len(valid_points),
        "non_finite_vertex_count": invalid,
        "world_blender_units": {"min": low, "max": high, "dimensions": dimensions},
        "world_mm": {
            "min": [v * mm_per_unit for v in low],
            "max": [v * mm_per_unit for v in high],
            "dimensions": [v * mm_per_unit for v in dimensions],
        },
        "physical_scale_status": "not_verified_against_an_external_dimension",
        "limitation": "Invalid vertices, if present, are excluded; such bounds are incomplete.",
    }


def basic_mesh_checks(mesh, local_points, world_points, mm_per_unit, length_eps, area_eps):
    """Elementary incidence and degeneracy only; no mesh validity verdict."""
    edge_faces = [0] * len(mesh.edges)
    edge_direction_sum = [0] * len(mesh.edges)
    vertex_degree = [0] * len(mesh.vertices)
    vertices_used_by_faces = set()
    invalid_loop_edges = 0
    repeated_vertex_faces = []
    repeated_edge_faces = []
    short_edges = []
    invalid_edge_lengths = 0
    for edge in mesh.edges:
        a, b = edge.vertices
        vertex_degree[a] += 1
        vertex_degree[b] += 1
        delta = world_points[a] - world_points[b]
        length = math.sqrt(sum(float(v) * float(v) for v in delta)) * mm_per_unit
        if not math.isfinite(length):
            invalid_edge_lengths += 1
        elif length <= length_eps:
            short_edges.append(edge.index)
    for polygon in mesh.polygons:
        vertices = list(polygon.vertices)
        vertices_used_by_faces.update(vertices)
        if len(set(vertices)) < len(vertices):
            repeated_vertex_faces.append(polygon.index)
        seen_edges = set()
        repeated_edge = False
        for offset, loop_index in enumerate(polygon.loop_indices):
            edge_index = mesh.loops[loop_index].edge_index
            if not 0 <= edge_index < len(mesh.edges):
                invalid_loop_edges += 1
                continue
            if edge_index in seen_edges:
                repeated_edge = True
                continue
            seen_edges.add(edge_index)
            edge_faces[edge_index] += 1
            a = vertices[offset]
            b = vertices[(offset + 1) % len(vertices)]
            edge_a, edge_b = mesh.edges[edge_index].vertices
            if a == edge_a and b == edge_b:
                edge_direction_sum[edge_index] += 1
            elif a == edge_b and b == edge_a:
                edge_direction_sum[edge_index] -= 1
        if repeated_edge:
            repeated_edge_faces.append(polygon.index)

    # This cache belongs to the temporary evaluated mesh, never the source mesh.
    mesh.calc_loop_triangles()
    polygon_areas = [0.0] * len(mesh.polygons)
    polygon_bad_area = set()
    tiny_triangles = 0
    invalid_triangle_areas = 0
    for triangle in mesh.loop_triangles:
        a, b, c = (world_points[index] for index in triangle.vertices)
        cross = (b - a).cross(c - a)
        area = 0.5 * math.sqrt(sum(float(v) * float(v) for v in cross)) * mm_per_unit**2
        if not math.isfinite(area):
            invalid_triangle_areas += 1
            polygon_bad_area.add(triangle.polygon_index)
            continue
        polygon_areas[triangle.polygon_index] += area
        tiny_triangles += int(area <= area_eps)
    tiny_polygons = [
        index for index, area in enumerate(polygon_areas)
        if index not in polygon_bad_area and area <= area_eps
    ]
    wire_edges = sum(count == 0 for count in edge_faces)
    boundary_edges = sum(count == 1 for count in edge_faces)
    over_shared_edges = sum(count > 2 for count in edge_faces)
    inconsistent_edges = sum(
        count == 2 and abs(direction) == 2
        for count, direction in zip(edge_faces, edge_direction_sum)
    )
    local_bad = [
        index for index, point in enumerate(local_points)
        if not all(math.isfinite(value) for value in point)
    ]
    world_bad = [
        index for index, point in enumerate(world_points)
        if not all(math.isfinite(value) for value in point)
    ]
    return measured(
        scope="Basic edge-to-distinct-face incidence and numerical degeneracy only.",
        tolerances={
            "length_epsilon_mm": length_eps,
            "area_epsilon_mm2": area_eps,
            "comparison": "length <= epsilon; triangle or summed polygon area <= epsilon",
            "space": "evaluated world coordinates, converted using scene.unit_settings.scale_length",
            "purpose": "Numerical near-zero detection; not a manufacturing or fitting tolerance.",
            "area_method": "Sum of Blender loop-triangle areas after the full world transform.",
        },
        edge_incidence={
            "wire_edges_zero_faces": wire_edges,
            "boundary_edges_one_face": boundary_edges,
            "edges_two_faces": sum(count == 2 for count in edge_faces),
            "edges_more_than_two_faces": over_shared_edges,
            "non_manifold_by_edge_incidence": wire_edges + boundary_edges + over_shared_edges,
            "two_face_same_direction_edges": inconsistent_edges,
            "invalid_loop_edge_indices": invalid_loop_edges,
            "definition": "Incident distinct polygon count != 2; this does NOT detect all non-manifold vertices.",
        },
        degeneracy={
            "near_zero_length_edges": len(short_edges),
            "near_zero_length_edge_index_sample": short_edges[:INDEX_SAMPLE_LIMIT],
            "near_zero_area_polygons": len(tiny_polygons),
            "near_zero_area_polygon_index_sample": tiny_polygons[:INDEX_SAMPLE_LIMIT],
            "near_zero_area_loop_triangles": tiny_triangles,
            "polygons_with_repeated_vertex_indices": len(repeated_vertex_faces),
            "polygons_with_repeated_edge_indices": len(repeated_edge_faces),
            "isolated_vertices_no_edges": sum(degree == 0 for degree in vertex_degree),
            "vertices_unused_by_faces": len(mesh.vertices) - len(vertices_used_by_faces),
            "non_finite_local_vertices": len(local_bad),
            "non_finite_world_vertices": len(world_bad),
            "unmeasurable_edge_lengths": invalid_edge_lengths,
            "unmeasurable_triangle_areas": invalid_triangle_areas,
            "unmeasurable_polygon_areas": len(polygon_bad_area),
        },
        not_checked=[
            "Complete vertex manifoldness or complete topology validity",
            "Self-intersections, intersecting objects, duplicate or coincident faces",
            "Global outward orientation, surface closure proof, or watertightness proof",
            "Wall thickness, clearances, assembly paths, printability, or certification",
        ],
    )


def probe_mesh(obj_eval, depsgraph, mm_per_unit, args, in_view_layer):
    original = obj_eval.original
    record = measured(
        object=id_reference(original),
        evaluated_type=obj_eval.type,
        role="active_view_layer_object" if in_view_layer else "instance_source_or_dependency",
        included_in_aggregate_bbox=bool(in_view_layer),
        matrix_world=matrix_rows(obj_eval.matrix_world),
        matrix_world_space="Blender world coordinates; translation is in Blender units.",
        matrix_world_determinant=finite_number(obj_eval.matrix_world.determinant()),
        instance_placements_included=False,
        modifiers=[{
            "name": modifier.name,
            "type": modifier.type,
            "show_viewport": bool(modifier.show_viewport),
            "show_render": bool(modifier.show_render),
        } for modifier in original.modifiers],
    )
    mesh = None
    try:
        mesh = obj_eval.to_mesh(preserve_all_data_layers=True, depsgraph=depsgraph)
        if mesh is None:
            raise ProbeError("NO_EVALUATED_MESH", "to_mesh returned no mesh")
        local_points = [vertex.co.copy() for vertex in mesh.vertices]
        world_points = [obj_eval.matrix_world @ point for point in local_points]
        geometry = Fingerprint("local_vertex_coordinates_in_vertex_index_order")
        geometry.integer(len(local_points))
        for point in local_points:
            for value in point:
                geometry.floating(value)
        topology = Fingerprint("ordered_edges_polygons_and_loops")
        for count in (len(mesh.vertices), len(mesh.edges), len(mesh.polygons), len(mesh.loops)):
            topology.integer(count)
        for edge in mesh.edges:
            for index in edge.vertices:
                topology.integer(index)
        for polygon in mesh.polygons:
            topology.integer(polygon.loop_total)
            for loop_index in polygon.loop_indices:
                topology.integer(mesh.loops[loop_index].vertex_index)
                topology.integer(mesh.loops[loop_index].edge_index)
        uv = uv_fingerprints(mesh)
        transform = Fingerprint("matrix_world_row_major")
        for row in obj_eval.matrix_world:
            for value in row:
                transform.floating(value)
        effective_materials = [{
            "index": index,
            "link": slot.link,
            "material": id_reference(slot.material),
        } for index, slot in enumerate(obj_eval.material_slots)]
        mesh_materials = [id_reference(material) for material in mesh.materials]
        polygon_material_counts = {}
        for polygon in mesh.polygons:
            index = str(polygon.material_index)
            polygon_material_counts[index] = polygon_material_counts.get(index, 0) + 1
        record.update({
            "counts": measured(
                vertices=len(mesh.vertices), edges=len(mesh.edges),
                polygons=len(mesh.polygons), loops=len(mesh.loops),
            ),
            "fingerprints": measured(
                algorithm="SHA-256; versioned, length-prefixed strings; little-endian int64/float64",
                coordinate_space="evaluated object-local coordinates in Blender units",
                geometry_sha256=geometry.hexdigest(),
                topology_sha256=topology.hexdigest(),
                uv=uv,
                matrix_world_sha256=transform.hexdigest(),
                stability="Index-sensitive and exact, with signed zero and NaN payloads canonicalized; compare within the same Blender evaluation context/version.",
                not_checked=[
                    "Invariance under vertex, edge, polygon, or layer reordering",
                    "Shape equivalence within a tolerance or across Blender versions",
                    "Custom attributes, split normals, vertex colors, weights, or shader content",
                ],
            ),
            "bounding_box": bounding_box(world_points, mm_per_unit),
            "material_assignments": measured(
                slots=effective_materials,
                evaluated_mesh_materials=mesh_materials,
                polygon_count_by_slot_index=polygon_material_counts,
                method="Effective evaluated-object material_slots include OBJECT overrides; evaluated_mesh_materials are the underlying data slots.",
                not_checked=["Rendered appearance or shader correctness"],
            ),
            "basic_mesh_checks": basic_mesh_checks(
                mesh, local_points, world_points, mm_per_unit,
                args.length_epsilon_mm, args.area_epsilon_mm2,
            ),
        })
        if record["bounding_box"]["status"] != "measured":
            record["status"] = "partially_measured"
        if record["bounding_box"].get("world_blender_units") is None:
            record["included_in_aggregate_bbox"] = False
            record["bbox_exclusion_reason"] = record["bounding_box"]["reason"]
    except Exception as error:
        record.update({
            "status": "not_measured",
            "error_type": type(error).__name__,
            "reason": str(error),
            "included_in_aggregate_bbox": False,
        })
    finally:
        if mesh is not None:
            obj_eval.to_mesh_clear()
    return record


def image_nodes(node_tree, prefix=(), ancestors=frozenset()):
    if node_tree is None:
        return [], []
    pointer = node_tree.as_pointer()
    if pointer in ancestors:
        return [], ["Recursive node group skipped at " + "/".join(prefix)]
    ancestors = ancestors | {pointer}
    records, limitations = [], []
    for node in sorted(node_tree.nodes, key=lambda item: item.name):
        path = prefix + (node.name,)
        image = getattr(node, "image", None)
        if image is not None:
            records.append(measured(node_path=list(path), node_type=node.bl_idname, image=id_reference(image)))
        nested_tree = getattr(node, "node_tree", None)
        if nested_tree is not None:
            nested, notes = image_nodes(nested_tree, path, ancestors)
            records.extend(nested)
            limitations.extend(notes)
    return records, limitations


def external_path(raw_path, library=None):
    if not raw_path:
        return None
    return normalized_path(bpy.path.abspath(raw_path, library=library))


def probe_image(image):
    raw_path = image.filepath_raw or image.filepath
    resolved = external_path(raw_path, image.library)
    packed = []
    for entry in getattr(image, "packed_files", []):
        packed_file = getattr(entry, "packed_file", None)
        packed.append({
            "filepath": getattr(entry, "filepath", None),
            "size_bytes": packed_file.size if packed_file else None,
        })
    first_packed = getattr(image, "packed_file", None)
    is_packed = bool(packed) or first_packed is not None
    if not packed and first_packed is not None:
        packed.append({"filepath": raw_path, "size_bytes": first_packed.size})
    exists = bool(resolved and os.path.isfile(resolved))
    missing = None
    tile_paths = []
    limitations = ["Pixel decoding, pixel hashes, and texture appearance were not tested."]
    if image.source == "TILED":
        for tile in image.tiles:
            path = resolved
            if path:
                udim_offset = tile.number - 1001
                path = path.replace("<UDIM>", str(tile.number)).replace(
                    "<UVTILE>", f"u{udim_offset % 10 + 1}_v{udim_offset // 10 + 1}"
                )
            tile_paths.append({
                "tile_number": tile.number,
                "resolved_path": path,
                "file_exists": bool(path and os.path.isfile(path)),
            })
        if not is_packed:
            missing = any(not tile["file_exists"] for tile in tile_paths) if tile_paths else None
        availability = "packed_coverage_unverified" if is_packed else "tile_paths_checked"
        limitations.append("UDIM packed-tile coverage and all shader-referenced tiles were not validated.")
    elif image.source in {"FILE", "MOVIE", "SEQUENCE"}:
        missing = not is_packed and not exists
        availability = "packed" if is_packed else ("external_file_present" if exists else "missing")
        if image.source in {"MOVIE", "SEQUENCE"}:
            limitations.append("Only the stored base path was checked; frame coverage and decoding were not tested.")
    elif image.source == "GENERATED":
        missing = False
        availability = "packed" if is_packed else "generated_datablock"
    else:
        availability = "runtime_or_other_source_unverified"
        limitations.append("This source type is not treated as a verified persisted image asset.")
    return measured(
        image=id_reference(image), source=image.source, users=image.users,
        filepath=raw_path, resolved_path=resolved,
        packed=is_packed, packed_entries=packed,
        external_file_exists=exists if resolved else None,
        external_path_missing=(not exists) if resolved and image.source != "TILED" else None,
        missing_asset=missing, availability=availability,
        tile_paths=tile_paths,
        has_loaded_pixel_data=bool(image.has_data), is_dirty=bool(image.is_dirty),
        color_space=image.colorspace_settings.name,
        not_checked=limitations,
    )


def probe_resources():
    materials = []
    for material in sorted(bpy.data.materials, key=id_sort_key):
        nodes, limitations = image_nodes(material.node_tree if material.use_nodes else None)
        materials.append(measured(
            material=id_reference(material), users=material.users,
            use_nodes=bool(material.use_nodes), image_nodes=nodes,
            node_tree_limitations=limitations,
            not_checked=["Shader evaluation and rendered appearance"],
        ))
    worlds = []
    for world in sorted(bpy.data.worlds, key=id_sort_key):
        nodes, limitations = image_nodes(world.node_tree if world.use_nodes else None)
        worlds.append(measured(
            world=id_reference(world), image_nodes=nodes, node_tree_limitations=limitations,
            not_checked=["World shader evaluation and lighting appearance"],
        ))
    images = []
    for image in sorted(bpy.data.images, key=id_sort_key):
        try:
            images.append(probe_image(image))
        except Exception as error:
            images.append(not_measured(str(error), image=id_reference(image), error_type=type(error).__name__))
    libraries = []
    for library in sorted(bpy.data.libraries, key=lambda item: item.filepath):
        path = external_path(library.filepath, getattr(library, "parent", None))
        libraries.append(measured(
            name=library.name, filepath=library.filepath, resolved_path=path,
            file_exists=bool(path and os.path.isfile(path)),
            not_checked=["Linked-file byte integrity and complete external dependency coverage"],
        ))
    return measured(
        scope="All loaded material, image, world, and linked-library datablocks; presence/metadata only.",
        materials=materials, images=images, worlds=worlds, linked_libraries=libraries,
        not_checked=[
            "All external files, simulation caches, fonts, sounds, and modifier dependencies",
            "Shader connectivity correctness, unused image nodes, and pixel-content validity",
        ],
    )


def collect_instances(depsgraph):
    count = 0
    samples = []
    # These iterator items are transient: copy plain values immediately.
    for instance in depsgraph.object_instances:
        if not instance.is_instance:
            continue
        count += 1
        if len(samples) < INSTANCE_SAMPLE_LIMIT:
            samples.append({
                "object": id_reference(instance.object.original) if instance.object else None,
                "parent": id_reference(instance.parent.original) if instance.parent else None,
                "persistent_id": list(instance.persistent_id),
                "matrix_world": matrix_rows(instance.matrix_world),
                "geometry_status": "not_measured_at_this_instance_placement",
            })
    return measured(
        observed_instance_count=count,
        metadata_sample_limit=INSTANCE_SAMPLE_LIMIT,
        metadata_samples=samples,
        metadata_truncated=count > len(samples),
        expanded_geometry=not_measured(
            "Instances are not realized, transformed into mesh copies, or included in aggregate bounds."
        ),
    )


def scene_metadata(scene):
    settings = scene.unit_settings
    return measured(
        scene=id_reference(scene),
        frame=scene.frame_current, subframe=scene.frame_subframe,
        view_layers=[layer.name for layer in scene.view_layers],
        object_count=len(scene.objects),
        units={
            "system": settings.system, "scale_length": settings.scale_length,
            "length_unit": settings.length_unit, "rotation_unit": settings.system_rotation,
        },
        geometry_evaluation="current context only" if scene == bpy.context.scene else "not_measured",
    )


def collect_report(args, expected, actual, source_hash):
    scene = bpy.context.scene
    view_layer = bpy.context.view_layer
    mm_per_unit = float(scene.unit_settings.scale_length) * 1000.0
    if not math.isfinite(mm_per_unit) or mm_per_unit <= 0:
        raise ProbeError("INVALID_UNIT_SCALE", "Scene scale_length must be finite and positive for millimeter conversion.")
    dirty_at_start = bool(bpy.data.is_dirty)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    view_layer_pointers = {obj.as_pointer() for obj in view_layer.objects}
    evaluated_objects = sorted(list(depsgraph.objects), key=lambda obj: id_sort_key(obj.original))
    evaluated_pointers = {obj.original.as_pointer() for obj in evaluated_objects}
    meshes = []
    for obj_eval in evaluated_objects:
        if obj_eval.type == "MESH":
            meshes.append(probe_mesh(
                obj_eval, depsgraph, mm_per_unit, args,
                obj_eval.original.as_pointer() in view_layer_pointers,
            ))
    instances = collect_instances(depsgraph)
    objects = []
    for obj in sorted(scene.objects, key=id_sort_key):
        in_graph = obj.as_pointer() in evaluated_pointers
        is_mesh = obj.type == "MESH"
        objects.append(measured(
            object=id_reference(obj), type=obj.type,
            in_active_view_layer=obj.as_pointer() in view_layer_pointers,
            present_in_evaluated_depsgraph=in_graph,
            hide_viewport=bool(obj.hide_viewport), hide_render=bool(obj.hide_render),
            instance_type=obj.instance_type,
            instance_collection=id_reference(obj.instance_collection),
            geometry_status=("see_evaluated_mesh_record" if in_graph and is_mesh else "not_measured"),
            geometry_limitation=(
                "Instances and non-mesh geometry components are not covered."
                if is_mesh else "Only evaluated MESH objects are measured; EMPTYs, curves, collections, and other types are inventoried only."
            ),
        ))
    included_bounds = [
        record["bounding_box"] for record in meshes
        if record.get("included_in_aggregate_bbox")
        and record.get("bounding_box", {}).get("world_blender_units")
    ]
    aggregate_points = []
    for bounds in included_bounds:
        aggregate_points.extend((bounds["world_blender_units"]["min"], bounds["world_blender_units"]["max"]))
    aggregate = bounding_box(aggregate_points, mm_per_unit)
    # These are bound corners, not mesh vertices; avoid mislabeling their count.
    aggregate.pop("finite_vertex_count", None)
    aggregate.pop("non_finite_vertex_count", None)
    aggregate.update({
        "scope": "Evaluated MESH objects belonging to the active view layer; all instance placements and non-mesh objects excluded.",
        "included_mesh_count": len(included_bounds),
        "omitted_mesh_count": sum(
            record["role"] == "active_view_layer_object" for record in meshes
        ) - len(included_bounds),
        "omitted_meshes": [{
            "object": record["object"],
            "reason": record.get("bbox_exclusion_reason", record.get("reason", "No usable bounds.")),
        } for record in meshes
            if record["role"] == "active_view_layer_object"
            and not record.get("included_in_aggregate_bbox")],
        "is_complete_scene_or_render_bound": False,
        "not_checked": ["Full scene extent with instances", "Render-mode visibility or render-depsgraph bounds"],
    })
    if any(bounds["status"] != "measured" for bounds in included_bounds):
        aggregate["status"] = "partially_measured"
    if included_bounds and aggregate["omitted_mesh_count"]:
        aggregate["status"] = "partially_measured"
    resources = probe_resources()
    unverified = [
        {"check": "complete_topology", "status": "not_measured", "reason": "Edge incidence and near-zero tests do not establish complete topology, vertex manifoldness, closure, or watertightness."},
        {"check": "self_and_cross_object_intersections", "status": "not_measured"},
        {"check": "wall_thickness_and_internal_cavities", "status": "not_measured"},
        {"check": "clearances_and_assembly_paths", "status": "not_measured"},
        {"check": "printability_strength_supports_and_certification", "status": "not_measured"},
        {"check": "external_physical_scale_and_intended_front_axis", "status": "not_measured"},
        {"check": "expanded_instance_geometry", "status": "not_measured", "observed_instance_count": instances["observed_instance_count"]},
        {"check": "geometry_nodes_non_mesh_components_and_all_collection_instances", "status": "not_measured"},
        {"check": "other_scenes_view_layers_frames_and_render_evaluation", "status": "not_measured"},
        {"check": "UV_quality_material_appearance_and_image_pixels", "status": "not_measured"},
        {"check": "all_external_dependency_bytes_and_file_consistency", "status": "not_measured"},
        {"check": "runtime_equivalence_to_saved_bytes", "status": "not_measured", "reason": "The source SHA-256 hashes the on-disk blend, not the full in-memory scene or linked dependencies."},
        {"check": "other_Blender_versions", "status": "not_measured", "reason": "Only the executing Blender version is recorded; this run makes no cross-version compatibility claim."},
    ]
    if scene.unit_settings.system == "NONE":
        unverified.append({
            "check": "physical_units_when_unit_system_is_NONE", "status": "not_measured",
            "reason": "Millimeter values use scale_length as meters/BU by convention; no physical units were assigned in this scene.",
        })
    failures = [record["object"] for record in meshes if record["status"] == "not_measured"]
    partial_meshes = [record["object"] for record in meshes if record["status"] == "partially_measured"]
    resource_failures = [record["image"] for record in resources["images"] if record["status"] == "not_measured"]
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "partial" if failures or partial_meshes or resource_failures else "measured_with_limitations",
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "purpose": "Read-only engineering snapshot; no printability or complete topology verdict.",
        "source": measured(
            expected_file=expected, bpy_data_filepath=bpy.data.filepath,
            resolved_loaded_file=actual, resolved_path_match=True,
            source_sha256_before=source_hash,
            expected_sha256=args.expected_sha256,
            expected_sha256_check=("matched" if args.expected_sha256 else "not_requested"),
            byte_size=os.path.getsize(expected),
            in_memory_dirty_at_start=dirty_at_start,
            in_memory_dirty_at_end=bool(bpy.data.is_dirty),
            script_saved_or_edited_source=False,
            not_checked=["In-memory state equivalence to saved bytes", "External dependencies and startup handlers"],
        ),
        "runtime": measured(
            blender_version=bpy.app.version_string,
            blender_version_tuple=list(bpy.app.version),
            build_hash=bpy.app.build_hash.decode("utf-8", errors="replace"),
            binary_path=bpy.app.binary_path,
            background=bool(bpy.app.background),
            depsgraph_mode=depsgraph.mode,
            not_checked=["Behavior under any Blender version other than this actual runtime"],
        ),
        "context": measured(
            active_scene=scene.name_full, active_view_layer=view_layer.name,
            frame=scene.frame_current, subframe=scene.frame_subframe,
            coordinate_system="Blender right-handed world coordinates; +Z up. Object front direction is not inferred.",
            unit_system=scene.unit_settings.system,
            scale_length=scene.unit_settings.scale_length,
            length_unit_display=scene.unit_settings.length_unit,
            mm_per_blender_unit=mm_per_unit,
            mm_conversion="world Blender units * scene.unit_settings.scale_length * 1000",
            physical_scale=not_measured("Scene settings are recorded; real-world dimensions need an external reference."),
        ),
        "scene_inventory": [scene_metadata(item) for item in sorted(bpy.data.scenes, key=id_sort_key)],
        "active_scene_object_inventory": objects,
        "evaluated_meshes": meshes,
        "evaluated_mesh_count": len(meshes),
        "mesh_measurement_failures": failures,
        "partially_measured_meshes": partial_meshes,
        "resource_measurement_failures": resource_failures,
        "aggregate_world_bbox": aggregate,
        "instances": instances,
        "resources": resources,
        "unverified": unverified,
    }


def positive_finite(value):
    try:
        result = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a finite positive number") from error
    if not math.isfinite(result) or result <= 0:
        raise argparse.ArgumentTypeError("must be a finite positive number")
    return result


def parse_args():
    parser = argparse.ArgumentParser(
        description="Read-only Blender snapshot with source identity and SHA-256 checks. Not a printability audit.",
        epilog="Arguments must follow Blender's -- separator. Existing output files are never overwritten.",
    )
    parser.add_argument("--expected-file", required=True, help="Absolute path of the blend file that must already be loaded.")
    parser.add_argument("--expected-sha256", help="Optional 64-character SHA-256 of the source blend file.")
    parser.add_argument("--out", required=True, help="New JSON file; its parent directory must already exist.")
    parser.add_argument("--length-epsilon-mm", type=positive_finite, default=1e-6, help="Near-zero edge threshold in world mm (default: 1e-6).")
    parser.add_argument("--area-epsilon-mm2", type=positive_finite, default=1e-12, help="Near-zero area threshold in world mm^2 (default: 1e-12).")
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    args = parser.parse_args(argv)
    if args.expected_sha256 is not None:
        if not re.fullmatch(r"[0-9a-fA-F]{64}", args.expected_sha256):
            parser.error("--expected-sha256 must contain exactly 64 hexadecimal characters")
        args.expected_sha256 = args.expected_sha256.lower()
    return args


def main():
    args = parse_args()
    if not Path(args.expected_file).expanduser().is_absolute():
        raise ProbeError("EXPECTED_FILE_NOT_ABSOLUTE", "--expected-file must be an absolute path.")
    try:
        expected = normalized_path(args.expected_file, strict=True)
    except (OSError, RuntimeError) as error:
        raise ProbeError("EXPECTED_FILE_UNAVAILABLE", str(error)) from error
    if not os.path.isfile(expected):
        raise ProbeError("EXPECTED_FILE_NOT_REGULAR", "Expected source is not a regular file.")
    if not bpy.data.filepath:
        raise ProbeError("NO_LOADED_FILE", "bpy.data.filepath is empty; load the expected blend file first.")
    actual = normalized_path(bpy.data.filepath, strict=True)
    if expected != actual:
        raise ProbeError("FILE_IDENTITY_MISMATCH", f"Expected loaded file {expected!r}; Blender reports {actual!r}.")
    output_arg = str(Path(args.out).expanduser())
    output = normalized_path(output_arg)
    if output == expected:
        raise ProbeError("OUTPUT_IS_SOURCE", "--out resolves to the input blend file; refusing to write.")
    if os.path.lexists(output_arg) or os.path.lexists(output):
        raise ProbeError("OUTPUT_ALREADY_EXISTS", f"Output path already exists; choose a new file: {output!r}")
    if not Path(output).parent.is_dir():
        raise ProbeError("OUTPUT_PARENT_MISSING", "The output parent directory must already exist.")
    source_hash = sha256_file(expected)
    if args.expected_sha256 and not hmac.compare_digest(source_hash, args.expected_sha256):
        raise ProbeError("SOURCE_SHA256_MISMATCH", f"Expected SHA-256 {args.expected_sha256}; read {source_hash}.")
    report = collect_report(args, expected, actual, source_hash)
    if normalized_path(bpy.data.filepath, strict=True) != expected:
        raise ProbeError("LOADED_FILE_CHANGED_DURING_PROBE", "Blender's loaded-file path changed during inspection; no report written.")
    final_hash = sha256_file(expected)
    if not hmac.compare_digest(source_hash, final_hash):
        raise ProbeError("SOURCE_CHANGED_DURING_PROBE", "Source bytes changed during inspection; no report written.")
    report["source"].update({"source_sha256_after": final_hash, "source_bytes_unchanged": True})
    # Serialize before creating the path, so a serialization error cannot leave a
    # partial file. O_EXCL also refuses links and output races without overwrite.
    payload = (json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    try:
        descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError as error:
        raise ProbeError("OUTPUT_ALREADY_EXISTS", f"Output appeared during inspection; refusing overwrite: {output!r}") from error
    except OSError as error:
        raise ProbeError("OUTPUT_CREATE_FAILED", f"Cannot create output {output!r}: {error}") from error
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        # Remove only the new output this invocation created, never the source.
        try:
            os.unlink(output)
        except OSError:
            pass
        raise
    print(f"BLENDER_PROBE_OK status={report['status']} meshes={len(report['evaluated_meshes'])} out={output}")


if __name__ == "__main__":
    try:
        main()
    except ProbeError as error:
        print(json.dumps({"status": "failed", "error_code": error.code, "message": str(error)}), file=sys.stderr)
        raise RuntimeError(f"{error.code}: {error}") from None

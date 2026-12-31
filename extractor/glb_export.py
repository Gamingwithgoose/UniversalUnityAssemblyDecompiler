"""Skinned GLB export from UnityPy objects.

Unity is left-handed Y-up; glTF is right-handed Y-up. Like UnityPy's own
OBJ exporter we mirror X: position/normal (-x, y, z), tangent
(-x, y, z, -w), triangle winding reversed, quaternion (x, -y, -z, w),
scale unchanged, inverse-bind matrices conjugated by the mirror.

Supported: SkinnedMeshRenderer + MeshFilter/MeshRenderer, submesh ->
primitive per material, main-texture embedding (PNG), vertex colors,
tangents, bone weights (4 influences), legacy AnimationClip
position/rotation/scale curves matched by hierarchy path.

Not supported (reported, never silently faked): humanoid muscle clips,
compressed rotation curves, blend shapes/morph targets, Animator
state-machine graphs. Those need AssetRipper's project export.
"""
from __future__ import annotations

import io
import struct
from dataclasses import dataclass, field

# ---------------------------------------------------------------- data model


@dataclass
class MaterialData:
    name: str = "material"
    base_color: tuple = (1.0, 1.0, 1.0, 1.0)
    texture_png: bytes | None = None
    metallic: float = 0.0
    roughness: float = 1.0
    double_sided: bool = True


@dataclass
class PrimitiveData:
    indices: list
    material: int | None = None


@dataclass
class MeshData:
    name: str = "mesh"
    positions: list = field(default_factory=list)
    normals: list | None = None
    uvs: list | None = None
    colors: list | None = None
    tangents: list | None = None
    joints: list | None = None   # per-vertex (j0,j1,j2,j3) into skin joint list
    weights: list | None = None  # per-vertex (w0,w1,w2,w3)
    primitives: list = field(default_factory=list)


@dataclass
class NodeData:
    name: str = "node"
    translation: tuple = (0.0, 0.0, 0.0)
    rotation: tuple = (0.0, 0.0, 0.0, 1.0)  # xyzw, already glTF space
    scale: tuple = (1.0, 1.0, 1.0)
    children: list = field(default_factory=list)  # node indices
    mesh: int | None = None
    skin: int | None = None


@dataclass
class SkinData:
    joints: list = field(default_factory=list)          # node indices
    inverse_bind: list = field(default_factory=list)    # 16 floats, column-major
    skeleton: int | None = None


@dataclass
class ChannelData:
    node: int
    path: str            # translation | rotation | scale
    times: list
    values: list         # tuples matching path


@dataclass
class AnimationData:
    name: str = "animation"
    channels: list = field(default_factory=list)


# ------------------------------------------------------------- coord convert


def flip_pos(p):
    return (-p[0], p[1], p[2])


def flip_quat(q):
    # q is (x, y, z, w); conjugation by mirror-X
    return (q[0], -q[1], -q[2], q[3])


def flip_tangent(t):
    return (-t[0], t[1], t[2], -t[3])


def flip_matrix_colmajor(m):
    """Conjugate a column-major 4x4 by mirror-X: M' = S M S, S=diag(-1,1,1,1)."""
    s = (-1.0, 1.0, 1.0, 1.0)
    out = list(m)
    for col in range(4):
        for row in range(4):
            out[col * 4 + row] = m[col * 4 + row] * s[row] * s[col]
    return out


def matrix4x4f_to_colmajor(mat):
    """UnityPy Matrix4x4f is row-major e{row}{col}; glTF wants column-major."""
    return [
        mat.e00, mat.e10, mat.e20, mat.e30,
        mat.e01, mat.e11, mat.e21, mat.e31,
        mat.e02, mat.e12, mat.e22, mat.e32,
        mat.e03, mat.e13, mat.e23, mat.e33,
    ]


# ------------------------------------------------------------------ GLB write


class _BufferBuilder:
    def __init__(self):
        self.blob = bytearray()
        self.views = []
        self.accessors = []

    def add(self, data: bytes, component_type, count, acc_type, target=None,
            min_max=None):
        while len(self.blob) % 4:
            self.blob.append(0)
        offset = len(self.blob)
        self.blob += data
        view = {"buffer": 0, "byteOffset": offset, "byteLength": len(data)}
        if target:
            view["target"] = target
        self.views.append(view)
        acc = {
            "bufferView": len(self.views) - 1,
            "componentType": component_type,
            "count": count,
            "type": acc_type,
        }
        if min_max:
            acc["min"], acc["max"] = min_max
        self.accessors.append(acc)
        return len(self.accessors) - 1

    def floats(self, rows, acc_type, target=34962):
        flat = [float(v) for row in rows for v in row]
        data = struct.pack("<%df" % len(flat), *flat)
        min_max = None
        if acc_type == "VEC3" and rows:
            min_max = (
                [min(r[i] for r in rows) for i in range(3)],
                [max(r[i] for r in rows) for i in range(3)],
            )
        return self.add(data, 5126, len(rows), acc_type, target, min_max)

    def indices(self, idx):
        if idx and max(idx) > 65535:
            return self.add(struct.pack("<%dI" % len(idx), *idx), 5125, len(idx), "SCALAR", 34963)
        return self.add(struct.pack("<%dH" % len(idx), *idx), 5123, len(idx), "SCALAR", 34963)

    def joints(self, rows):
        flat = [int(v) for row in rows for v in row]
        if flat and max(flat) > 255:
            return self.add(struct.pack("<%dH" % len(flat), *flat), 5123, len(rows), "VEC4", 34962)
        return self.add(bytes(flat), 5121, len(rows), "VEC4", 34962)

    def image(self, png: bytes):
        while len(self.blob) % 4:
            self.blob.append(0)
        offset = len(self.blob)
        self.blob += png
        self.views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(png)})
        return len(self.views) - 1


def build_glb(nodes, meshes, materials, skins, animations, scene_roots) -> bytes:
    """Assemble a binary glTF (.glb) from the data model above via pygltflib."""
    from pygltflib import GLTF2

    buf = _BufferBuilder()
    gltf = {
        "asset": {"version": "2.0", "generator": "UniversalUnityAssemblyDumper"},
        "scene": 0,
        "scenes": [{"nodes": list(scene_roots)}],
        "nodes": [],
        "meshes": [],
        "materials": [],
        "textures": [],
        "images": [],
        "samplers": [{"magFilter": 9729, "minFilter": 9987,
                      "wrapS": 10497, "wrapT": 10497}],
        "skins": [],
        "animations": [],
        "accessors": buf.accessors,
        "bufferViews": buf.views,
        "buffers": [{"byteLength": 0}],
    }

    for mat in materials:
        entry = {
            "name": mat.name,
            "pbrMetallicRoughness": {
                "baseColorFactor": list(mat.base_color),
                "metallicFactor": mat.metallic,
                "roughnessFactor": mat.roughness,
            },
            "doubleSided": mat.double_sided,
        }
        if mat.texture_png:
            view = buf.image(mat.texture_png)
            gltf["images"].append({"bufferView": view, "mimeType": "image/png",
                                   "name": mat.name + "_tex"})
            gltf["textures"].append({"sampler": 0, "source": len(gltf["images"]) - 1})
            entry["pbrMetallicRoughness"]["baseColorTexture"] = {
                "index": len(gltf["textures"]) - 1}
        gltf["materials"].append(entry)

    for mesh in meshes:
        attrs = {"POSITION": buf.floats(mesh.positions, "VEC3")}
        if mesh.normals:
            attrs["NORMAL"] = buf.floats(mesh.normals, "VEC3")
        if mesh.uvs:
            attrs["TEXCOORD_0"] = buf.floats(mesh.uvs, "VEC2")
        if mesh.colors:
            attrs["COLOR_0"] = buf.floats(mesh.colors, "VEC4")
        if mesh.tangents:
            attrs["TANGENT"] = buf.floats(mesh.tangents, "VEC4")
        if mesh.joints and mesh.weights:
            attrs["JOINTS_0"] = buf.joints(mesh.joints)
            attrs["WEIGHTS_0"] = buf.floats(mesh.weights, "VEC4")
        prims = []
        for prim in mesh.primitives:
            p = {"attributes": attrs, "indices": buf.indices(prim.indices), "mode": 4}
            if prim.material is not None:
                p["material"] = prim.material
            prims.append(p)
        gltf["meshes"].append({"name": mesh.name, "primitives": prims})

    for skin in skins:
        entry = {"joints": list(skin.joints)}
        if skin.inverse_bind:
            rows = [tuple(m) for m in skin.inverse_bind]
            entry["inverseBindMatrices"] = buf.floats(rows, "MAT4", target=None)
        if skin.skeleton is not None:
            entry["skeleton"] = skin.skeleton
        gltf["skins"].append(entry)

    for node in nodes:
        entry = {"name": node.name}
        if tuple(node.translation) != (0.0, 0.0, 0.0):
            entry["translation"] = list(node.translation)
        if tuple(node.rotation) != (0.0, 0.0, 0.0, 1.0):
            entry["rotation"] = list(node.rotation)
        if tuple(node.scale) != (1.0, 1.0, 1.0):
            entry["scale"] = list(node.scale)
        if node.children:
            entry["children"] = list(node.children)
        if node.mesh is not None:
            entry["mesh"] = node.mesh
        if node.skin is not None:
            entry["skin"] = node.skin
        gltf["nodes"].append(entry)

    acc_type = {"translation": "VEC3", "scale": "VEC3", "rotation": "VEC4"}
    for anim in animations:
        samplers, channels = [], []
        for ch in anim.channels:
            if not ch.times:
                continue
            times = [(float(t),) for t in ch.times]
            time_acc = buf.add(
                struct.pack("<%df" % len(times), *[t[0] for t in times]),
                5126, len(times), "SCALAR", None,
                ([min(t[0] for t in times)], [max(t[0] for t in times)]))
            value_acc = buf.floats([tuple(v) for v in ch.values],
                                   acc_type[ch.path], target=None)
            samplers.append({"input": time_acc, "output": value_acc,
                             "interpolation": "LINEAR"})
            channels.append({"sampler": len(samplers) - 1,
                             "target": {"node": ch.node, "path": ch.path}})
        if channels:
            gltf["animations"].append(
                {"name": anim.name, "samplers": samplers, "channels": channels})

    for key in ("materials", "textures", "images", "skins", "animations"):
        if not gltf[key]:
            del gltf[key]
    if "textures" not in gltf:
        del gltf["samplers"]
    gltf["buffers"][0]["byteLength"] = len(buf.blob)

    doc = GLTF2.from_dict(gltf)
    doc.set_binary_blob(bytes(buf.blob))
    # pygltflib returns the GLB as a list of byte chunks.
    return b"".join(doc.save_to_bytes())


# ------------------------------------------------------------ UnityPy adapter


def _vec(v):
    return (v.x, v.y, v.z)


def _quat(q):
    return (q.x, q.y, q.z, q.w)


def _pptr_key(pptr):
    return (getattr(pptr, "m_FileID", 0), getattr(pptr, "m_PathID", 0),
            id(getattr(pptr, "assetsfile", None)))


def _read(pptr):
    try:
        return pptr.read()
    except Exception:
        return None


def _game_object_name(transform):
    go = _read(transform.m_GameObject) if getattr(transform, "m_GameObject", None) else None
    return getattr(go, "m_Name", "") or "node"


def _prop_name(name):
    return getattr(name, "name", None) or str(name)


def _material_data(material, cache):
    key = id(material)
    if key in cache:
        return cache[key]
    data = MaterialData(name=getattr(material, "m_Name", "") or "material")
    props = getattr(material, "m_SavedProperties", None)
    if props is not None:
        for name, color in getattr(props, "m_Colors", []) or []:
            if _prop_name(name) in ("_Color", "_BaseColor", "_MainColor"):
                data.base_color = (color.r, color.g, color.b, color.a)
        tex_envs = {}
        for name, env in getattr(props, "m_TexEnvs", []) or []:
            tex_envs[_prop_name(name)] = env
        for wanted in ("_MainTex", "_BaseMap", "_BaseColorMap", "_Diffuse"):
            env = tex_envs.get(wanted)
            if env is not None and getattr(env, "m_Texture", None) is not None:
                tex = _read(env.m_Texture)
                image = getattr(tex, "image", None) if tex is not None else None
                if image is not None:
                    out = io.BytesIO()
                    image.save(out, format="PNG")
                    data.texture_png = out.getvalue()
                    break
        for name, value in getattr(props, "m_Floats", []) or []:
            if _prop_name(name) == "_Metallic":
                data.metallic = float(value)
            elif _prop_name(name) in ("_Glossiness", "_Smoothness"):
                data.roughness = max(0.0, min(1.0, 1.0 - float(value)))
    cache[key] = data
    return data


def _mesh_data(mesh, material_indices):
    from UnityPy.helpers.MeshHelper import MeshHandler

    handler = MeshHandler(mesh)
    handler.process()
    if not handler.m_Vertices:
        return None
    data = MeshData(name=getattr(mesh, "m_Name", "") or "mesh")
    data.positions = [flip_pos(tuple(p[:3])) for p in handler.m_Vertices]
    if handler.m_Normals:
        data.normals = [flip_pos(tuple(n[:3])) for n in handler.m_Normals]
    if handler.m_UV0:
        # Unity UV origin is bottom-left, glTF top-left.
        data.uvs = [(uv[0], 1.0 - uv[1]) for uv in handler.m_UV0]
    if handler.m_Colors:
        data.colors = [tuple(c[:4]) for c in handler.m_Colors]
    if handler.m_Tangents:
        data.tangents = [flip_tangent(tuple(t[:4])) for t in handler.m_Tangents]
    if handler.m_BoneIndices and handler.m_BoneWeights:
        data.joints = [tuple(int(i) for i in (list(idx[:4]) + [0, 0, 0, 0])[:4])
                       for idx in handler.m_BoneIndices]
        data.weights = []
        for w in handler.m_BoneWeights:
            row = [max(0.0, float(x)) for x in (list(w[:4]) + [0, 0, 0, 0])[:4]]
            total = sum(row)
            if total > 0:
                row = [x / total for x in row]
            else:
                row = [1.0, 0.0, 0.0, 0.0]
            data.weights.append(tuple(row))

    triangles = handler.get_triangles()
    for i, tris in enumerate(triangles):
        indices = []
        for a, b, c in tris:
            indices.extend((a, c, b))  # reversed winding after mirror-X
        mat = material_indices[i] if i < len(material_indices) else (
            material_indices[0] if material_indices else None)
        if indices:
            data.primitives.append(PrimitiveData(indices=indices, material=mat))
    if not data.primitives:
        return None
    return data


def export_renderer_glb(renderer, animation_clips=(), mesh=None):
    """Build one GLB for a SkinnedMeshRenderer or MeshRenderer.

    MeshRenderer keeps its mesh on a sibling MeshFilter, so callers pass
    that mesh in. Returns (glb_bytes, warnings list). Raises ValueError
    if the renderer has no usable mesh.
    """
    warnings = []
    is_skinned = hasattr(renderer, "m_Bones") and hasattr(renderer, "m_Mesh")
    if mesh is None and is_skinned:
        mesh = _read(renderer.m_Mesh)
    owner_transform = None
    try:
        go = _read(renderer.m_GameObject)
        if go is not None:
            if mesh is None and getattr(go, "m_MeshFilter", None) is not None:
                mesh_filter = _read(go.m_MeshFilter)
                if mesh_filter is not None:
                    mesh = _read(mesh_filter.m_Mesh)
            if getattr(go, "m_Transform", None) is not None:
                owner_transform = _read(go.m_Transform)
    except Exception:
        pass
    if mesh is None:
        raise ValueError("renderer has no readable mesh")

    materials, material_cache, material_indices = [], {}, []
    for pptr in getattr(renderer, "m_Materials", []) or []:
        mat = _read(pptr)
        if mat is None:
            material_indices.append(None)
            continue
        materials.append(_material_data(mat, material_cache))
        material_indices.append(len(materials) - 1)

    mesh_data = _mesh_data(mesh, material_indices)
    if mesh_data is None:
        raise ValueError("mesh has no vertices/triangles")

    # --- hierarchy: bones (skinned) or the renderer's own transform chain
    nodes = []
    node_by_key = {}
    path_by_node = {}

    def ensure_transform(transform):
        key = _pptr_key(transform.object_reader) if getattr(
            transform, "object_reader", None) else id(transform)
        # object_reader identity is stable per object; fall back to id()
        key = id(transform.object_reader) if getattr(transform, "object_reader", None) else id(transform)
        if key in node_by_key:
            return node_by_key[key]
        idx = len(nodes)
        node_by_key[key] = idx
        nodes.append(NodeData(
            name=_game_object_name(transform),
            translation=flip_pos(_vec(transform.m_LocalPosition)),
            rotation=flip_quat(_quat(transform.m_LocalRotation)),
            scale=_vec(transform.m_LocalScale),
        ))
        return idx

    bone_transforms = []
    if is_skinned:
        for pptr in renderer.m_Bones or []:
            bone = _read(pptr) if getattr(pptr, "m_PathID", 0) else None
            bone_transforms.append(bone)  # None keeps joint indices aligned
    # Include ancestors of every bone plus full descendant chains so the
    # skeleton is complete even if some bones are not in m_Bones.
    all_transforms = {}

    def register(transform):
        key = id(transform.object_reader) if getattr(transform, "object_reader", None) else id(transform)
        if key not in all_transforms:
            all_transforms[key] = transform
            ensure_transform(transform)
        return key

    def walk_up(transform):
        seen = set()
        while transform is not None and id(transform) not in seen:
            seen.add(id(transform))
            register(transform)
            father = getattr(transform, "m_Father", None)
            transform = _read(father) if father is not None and getattr(father, "m_PathID", 0) else None

    def walk_down(transform):
        register(transform)
        for child_pptr in getattr(transform, "m_Children", []) or []:
            child = _read(child_pptr)
            if child is not None:
                walk_down(child)

    for bone in bone_transforms:
        if bone is not None:
            walk_up(bone)
    if owner_transform is not None:
        walk_up(owner_transform)
    roots = [t for t in all_transforms.values()
             if not getattr(getattr(t, "m_Father", None), "m_PathID", 0)]
    for root in roots:
        walk_down(root)

    # children links + hierarchy paths (for animation curve matching)
    for transform in list(all_transforms.values()):
        idx = ensure_transform(transform)
        for child_pptr in getattr(transform, "m_Children", []) or []:
            child = _read(child_pptr)
            if child is None:
                continue
            child_idx = ensure_transform(child)
            if child_idx not in nodes[idx].children:
                nodes[idx].children.append(child_idx)

    def compute_paths(idx, prefix):
        name = nodes[idx].name
        path = f"{prefix}/{name}" if prefix else name
        path_by_node[idx] = path
        for child in nodes[idx].children:
            compute_paths(child, path)

    scene_roots = []
    for root in roots:
        idx = ensure_transform(root)
        if idx not in scene_roots:
            scene_roots.append(idx)
    if not scene_roots and nodes:
        scene_roots = [0]
    for idx in scene_roots:
        compute_paths(idx, "")
    # Animation paths are relative to the animated root and exclude the
    # root's own name; index every suffix so either form matches.
    node_by_path = {}
    for idx, path in path_by_node.items():
        parts = path.split("/")
        for start in range(len(parts)):
            node_by_path.setdefault("/".join(parts[start:]), idx)
        node_by_path.setdefault("", scene_roots[0] if scene_roots else idx)

    skins = []
    if is_skinned and bone_transforms:
        joints = []
        for bone in bone_transforms:
            if bone is not None:
                joints.append(ensure_transform(bone))
            else:
                joints.append(len(nodes))
                nodes.append(NodeData(name="null_bone"))
        bind_poses = getattr(mesh, "m_BindPose", []) or []
        inverse_bind = []
        for i in range(len(joints)):
            if i < len(bind_poses):
                inverse_bind.append(flip_matrix_colmajor(
                    matrix4x4f_to_colmajor(bind_poses[i])))
            else:
                inverse_bind.append([1, 0, 0, 0, 0, 1, 0, 0,
                                     0, 0, 1, 0, 0, 0, 0, 1])
        if len(bind_poses) != len(joints):
            warnings.append(
                f"bind pose count {len(bind_poses)} != bone count {len(joints)}; "
                "missing poses use identity")
        root_bone = _read(renderer.m_RootBone) if getattr(
            renderer, "m_RootBone", None) is not None and getattr(
            renderer.m_RootBone, "m_PathID", 0) else None
        skins.append(SkinData(
            joints=joints,
            inverse_bind=inverse_bind,
            skeleton=ensure_transform(root_bone) if root_bone is not None else (
                scene_roots[0] if scene_roots else None),
        ))
    elif mesh_data.joints:
        warnings.append("mesh has bone weights but renderer has no bones; weights dropped")
        mesh_data.joints = mesh_data.weights = None

    # mesh node hangs off the scene root (skinning ignores its transform,
    # but keep it inside the hierarchy for viewers)
    mesh_node = len(nodes)
    nodes.append(NodeData(name=mesh_data.name + "_mesh", mesh=0,
                          skin=0 if skins else None))
    if skins:
        # Skinned vertices are already in bind-pose space; the mesh node
        # must not inherit a bone transform.
        parent = scene_roots[0] if scene_roots else None
    elif owner_transform is not None:
        parent = ensure_transform(owner_transform)
    else:
        parent = scene_roots[0] if scene_roots else None
    if parent is not None:
        nodes[parent].children.append(mesh_node)
    else:
        scene_roots = [mesh_node]

    animations = []
    for clip in animation_clips:
        anim, clip_warnings = _animation_data(clip, node_by_path)
        warnings.extend(clip_warnings)
        if anim.channels:
            animations.append(anim)

    glb = build_glb(nodes, [mesh_data], materials, skins, animations, scene_roots)
    return glb, warnings


def _animation_data(clip, node_by_path):
    warnings = []
    anim = AnimationData(name=getattr(clip, "m_Name", "") or "animation")
    if getattr(clip, "m_MuscleClip", None) is not None:
        warnings.append(
            f"{anim.name}: Mecanim clip (generic/humanoid muscle data) -- "
            "curves are not exported (use AssetRipper project export)")
        return anim, warnings
    if getattr(clip, "m_CompressedRotationCurves", None):
        warnings.append(
            f"{anim.name}: compressed rotation curves skipped "
            f"({len(clip.m_CompressedRotationCurves)})")

    def add_curves(curves, path, convert):
        for curve in curves or []:
            node = node_by_path.get(curve.path)
            if node is None:
                # last path segment may still identify the bone uniquely
                node = node_by_path.get(curve.path.rsplit("/", 1)[-1])
            if node is None:
                warnings.append(f"{anim.name}: no node for curve path '{curve.path}'")
                continue
            keys = sorted(curve.curve.m_Curve, key=lambda k: k.time)
            if not keys:
                continue
            anim.channels.append(ChannelData(
                node=node, path=path,
                times=[k.time for k in keys],
                values=[convert(k.value) for k in keys],
            ))

    add_curves(getattr(clip, "m_PositionCurves", []), "translation",
               lambda v: flip_pos(_vec(v)))
    add_curves(getattr(clip, "m_RotationCurves", []), "rotation",
               lambda v: flip_quat(_quat(v)))
    add_curves(getattr(clip, "m_ScaleCurves", []), "scale", _vec)
    return anim, warnings

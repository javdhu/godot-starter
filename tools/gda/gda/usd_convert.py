"""USD (UsdPhysics) asset -> Godot-ready glTF binary plus a physics sidecar.

Runs inside gda's USD venv (usd-core, numpy, scipy, Pillow, coacd), started by `gda asset import-usd`; it imports
nothing from gda so it can run with `python -I`.

    usd_convert.py ROOT.usd OUT_DIR [--name N] [--max-texture 1024] [--decompose coacd|hulls] [--json]

Output: OUT_DIR/N.glb (Y-up metres; one node per rigid body named after it, meshes in body space, PBR materials
with embedded, downscaled textures) and OUT_DIR/N.physics.json (format simready-godot/1: bodies with mass,
centre of mass, inertia, physics material and collision shapes; joints with frames, limits and drives; and every
UsdPhysics feature that has no Godot counterpart, listed under "unmapped").

Mapping (UsdPhysics -> sidecar -> Godot, built by addons/simready/simready_builder.gd):
- RigidBodyAPI prim -> body (RigidBody3D). Bodies joined by a FixedJoint merge into one. kinematicEnabled -> frozen.
  No rigid body anywhere: the whole asset is one body.
- MassAPI mass / centerOfMass / diagonalInertia (per collider, summed with the parallel-axis rule) -> mass,
  center_of_mass, inertia. Missing mass: density x hull volume. principalAxes other than identity: unmapped
  (Godot's inertia is diagonal in body space).
- CollisionAPI + MeshCollisionAPI approximation: convexHull -> one hull; convexDecomposition, sdf, none,
  meshSimplification -> CoACD decomposition (or connected-component hulls); boundingCube -> box;
  boundingSphere -> sphere. UsdGeom Cube/Sphere/Capsule/Cylinder colliders -> primitives.
- PhysicsMaterialAPI (bound with material:binding:physics) -> friction (dynamic), static_friction, bounce,
  density; one material per body, collider-mass weighted.
- Visual meshes past --max-triangles are simplified with meshoptimizer (positions, normals and UVs weighed).
- RevoluteJoint -> hinge, PrismaticJoint -> slider, SphericalJoint -> ball (cone limits), FixedJoint -> merge,
  D6 Joint with LimitAPI -> generic6dof. Limits relative to the rest pose (Godot's joint zero), radians/metres.
  DriveAPI with stiffness > 0 -> spring (equilibrium = target clamped to the limits); damping-only or
  velocity drives -> motor when target velocity is meaningful, else unmapped. breakForce/breakTorque: unmapped.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import struct
import sys
from pathlib import Path

import numpy as np

FORMAT = "simready-godot/1"


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- maths

def gf_to_np(m) -> np.ndarray:
    """Gf.Matrix4d (row-vector convention) -> 4x4 column-vector numpy matrix."""
    return np.array([[m[r][c] for c in range(4)] for r in range(4)], dtype=np.float64).T


def axis_matrix(up: str) -> np.ndarray:
    """Stage frame -> Y-up glTF frame."""
    if up == "Z":  # (x, y, z) -> (x, z, -y)
        return np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]], dtype=np.float64)
    return np.eye(4)


def rigid(m: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Splits a 4x4 into (rigid 4x4, remaining linear 3x3 so that m = rigid @ rest)."""
    a = m[:3, :3]
    u, _, vt = np.linalg.svd(a)
    r = u @ vt
    if np.linalg.det(r) < 0:
        u[:, -1] *= -1
        r = u @ vt
    out = np.eye(4)
    out[:3, :3] = r
    out[:3, 3] = m[:3, 3]
    return out, r.T @ a


def quat_from_matrix(r: np.ndarray) -> list[float]:
    t = np.trace(r)
    if t > 0:
        s = math.sqrt(t + 1.0) * 2
        q = [(r[2, 1] - r[1, 2]) / s, (r[0, 2] - r[2, 0]) / s, (r[1, 0] - r[0, 1]) / s, 0.25 * s]
    elif r[0, 0] > r[1, 1] and r[0, 0] > r[2, 2]:
        s = math.sqrt(1.0 + r[0, 0] - r[1, 1] - r[2, 2]) * 2
        q = [0.25 * s, (r[0, 1] + r[1, 0]) / s, (r[0, 2] + r[2, 0]) / s, (r[2, 1] - r[1, 2]) / s]
    elif r[1, 1] > r[2, 2]:
        s = math.sqrt(1.0 + r[1, 1] - r[0, 0] - r[2, 2]) * 2
        q = [(r[0, 1] + r[1, 0]) / s, 0.25 * s, (r[1, 2] + r[2, 1]) / s, (r[0, 2] - r[2, 0]) / s]
    else:
        s = math.sqrt(1.0 + r[2, 2] - r[0, 0] - r[1, 1]) * 2
        q = [(r[0, 2] + r[2, 0]) / s, (r[1, 2] + r[2, 1]) / s, 0.25 * s, (r[1, 0] - r[0, 1]) / s]
    n = math.sqrt(sum(x * x for x in q))
    return [x / n for x in q]


def quat_matrix(q) -> np.ndarray:
    """Gf.Quatf/Quatd -> 3x3."""
    w = q.GetReal()
    x, y, z = q.GetImaginary()
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def xform(m: np.ndarray, p: np.ndarray) -> np.ndarray:
    return p @ m[:3, :3].T + m[:3, 3]


def r4(v, n=5):
    return [round(float(x), n) for x in v]


def basis_json(m: np.ndarray) -> dict:
    """Godot Transform3D: basis columns x, y, z and origin."""
    return {"basis": [r4(m[:3, 0], 6), r4(m[:3, 1], 6), r4(m[:3, 2], 6)], "origin": r4(m[:3, 3], 6)}


# ---------------------------------------------------------------- hulls

def fib_dirs(n: int) -> np.ndarray:
    i = np.arange(n) + 0.5
    phi = np.arccos(1 - 2 * i / n)
    th = math.pi * (1 + 5 ** 0.5) * i
    return np.stack([np.cos(th) * np.sin(phi), np.sin(th) * np.sin(phi), np.cos(phi)], 1)


def hull_points(pts: np.ndarray, max_points: int = 64) -> np.ndarray:
    """Convex hull vertices, reduced to support points in up to `max_points` directions (plus the box corners'
    extremes) so Jolt gets a small hull. Degenerate input returns its bounding box corners."""
    from scipy.spatial import ConvexHull, QhullError
    pts = np.unique(np.round(pts, 5), axis=0)
    if len(pts) >= 3:
        # flat parts (a rivet disc, a blade) get 1 mm either side of their plane: Jolt cannot build a planar hull
        c = pts.mean(0)
        _, sv, vt = np.linalg.svd(pts - c, full_matrices=False)
        if sv[-1] / np.sqrt(len(pts)) < 5e-4:
            n = vt[-1]
            pts = np.concatenate([pts + n * 1e-3, pts - n * 1e-3])
    try:
        h = ConvexHull(pts)
        v = pts[h.vertices]
    except (QhullError, ValueError):
        lo, hi = pts.min(0), pts.max(0)
        hi = np.maximum(hi, lo + 1e-3)
        return np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    if len(v) <= max_points:
        return v
    d = np.concatenate([fib_dirs(max_points), np.eye(3), -np.eye(3)])
    return np.unique(v[np.argmax(v @ d.T, axis=0)], axis=0)


def hull_volume(pts: np.ndarray) -> float:
    from scipy.spatial import ConvexHull, QhullError
    try:
        return float(ConvexHull(pts).volume)
    except (QhullError, ValueError):
        return 0.0


def components(tris: np.ndarray, n: int) -> list[np.ndarray]:
    """Vertex index sets of the triangle mesh's connected components."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    e = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    g = coo_matrix((np.ones(len(e)), (e[:, 0], e[:, 1])), shape=(n, n))
    k, lab = connected_components(g, directed=False)
    used = np.unique(tris)
    return [np.intersect1d(np.where(lab == i)[0], used) for i in range(k) if np.isin(i, lab[used])]


def decompose(pts: np.ndarray, tris: np.ndarray, method: str, threshold: float, max_hulls: int) -> tuple[list[np.ndarray], str]:
    if method == "coacd" and len(tris) >= 4:
        try:
            import coacd
            coacd.set_log_level("error")
            # speed over fidelity: these are grab-scale props, not robot grasp planning
            parts = coacd.run_coacd(coacd.Mesh(pts.astype(np.float64), tris.astype(np.int32)), threshold=threshold,
                                    max_convex_hull=max_hulls, preprocess_mode="auto", preprocess_resolution=30,
                                    resolution=600, mcts_nodes=12, mcts_iterations=40, mcts_max_depth=2,
                                    max_ch_vertex=64, seed=1)
            hulls = [hull_points(np.asarray(v)) for v, _ in parts if len(v) >= 4]
            if hulls:
                return hulls, "coacd"
        except Exception as e:  # noqa: BLE001 - fall back below
            log(f"coacd failed ({type(e).__name__}: {e}); falling back to component hulls")
    comps = components(tris, len(pts))
    comps.sort(key=len, reverse=True)
    return [hull_points(pts[c]) for c in comps[:max_hulls] if len(c) >= 4] or [hull_points(pts)], "components"


# ---------------------------------------------------------------- mesh extraction

def read_primvar(prim, name):
    from pxr import UsdGeom
    pv = UsdGeom.PrimvarsAPI(prim).GetPrimvar(name)
    if not pv or not pv.HasValue():
        return None, None
    return pv.ComputeFlattened(), pv.GetInterpolation()


def mesh_arrays(prim):
    """Points, triangulated face-vertex corner indices and per-corner attribute arrays of a UsdGeom.Mesh."""
    from pxr import UsdGeom
    m = UsdGeom.Mesh(prim)
    pts = np.array(m.GetPointsAttr().Get() or [], dtype=np.float64).reshape(-1, 3)
    counts = np.array(m.GetFaceVertexCountsAttr().Get() or [], dtype=np.int64)
    idx = np.array(m.GetFaceVertexIndicesAttr().Get() or [], dtype=np.int64)
    if len(pts) == 0 or len(counts) == 0:
        return None
    left = m.GetOrientationAttr().Get() == "leftHanded"
    starts = np.concatenate([[0], np.cumsum(counts)[:-1]])
    # fan triangulation: corner ids (into the face-vertex list) and the face each triangle came from
    tri_c, tri_f = [], []
    for k in range(3, int(counts.max()) + 1):
        f = np.where(counts >= k)[0]
        if len(f) == 0:
            continue
        s = starts[f]
        tri_c.append(np.stack([s, s + k - 2, s + k - 1], 1))
        tri_f.append(f)
    tri_c = np.concatenate(tri_c)
    tri_f = np.concatenate(tri_f)
    if left:
        tri_c = tri_c[:, [0, 2, 1]]

    def per_corner(val, interp):
        val = np.asarray(val)
        if interp in ("faceVarying",) and len(val) == len(idx):
            return val
        if interp in ("vertex", "varying") and len(val) == len(pts):
            return val[idx]
        if interp == "uniform" and len(val) == len(counts):
            return np.repeat(val, counts, axis=0)
        if interp == "constant" or len(val) == 1:
            return np.repeat(val.reshape(1, -1), len(idx), axis=0)
        return None

    nrm = None
    n_val, n_int = read_primvar(prim, "normals")
    if n_val is None and m.GetNormalsAttr().HasValue():
        n_val, n_int = m.GetNormalsAttr().Get(), m.GetNormalsInterpolation()
    if n_val is not None and len(n_val):
        nrm = per_corner(np.array(n_val, dtype=np.float64).reshape(-1, 3), n_int)
        if nrm is not None and left:
            nrm = -nrm
    uv = None
    for nm in ("st", "st0", "UVMap", "uv", "map1"):
        u_val, u_int = read_primvar(prim, nm)
        if u_val is not None and len(u_val):
            uv = per_corner(np.array(u_val, dtype=np.float64).reshape(-1, 2), u_int)
            if uv is not None:
                break
    return {"points": pts, "idx": idx, "tri_c": tri_c, "tri_f": tri_f, "normals": nrm, "uv": uv,
            "double_sided": bool(m.GetDoubleSidedAttr().Get())}


def face_normals_corner(P: np.ndarray, tri_c: np.ndarray, n_corners: int, idx: np.ndarray) -> np.ndarray:
    """Smooth vertex normals (area weighted), returned per face-vertex corner."""
    v = P[idx]
    a, b, c = v[tri_c[:, 0]], v[tri_c[:, 1]], v[tri_c[:, 2]]
    fn = np.cross(b - a, c - a)
    vn = np.zeros((idx.max() + 1, 3))
    for k in range(3):
        np.add.at(vn, idx[tri_c[:, k]], fn)
    vn /= np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-12)
    return vn[idx]


# ---------------------------------------------------------------- materials

class Materials:
    def __init__(self, max_tex: int):
        self.max_tex = max_tex
        self.mats: list[dict] = []
        self.key_to_index: dict[str, int] = {}
        self.images: list[tuple[bytes, str]] = []
        self.image_index: dict[tuple[str, str], int] = {}
        self.textures: list[dict] = []
        self.notes: list[str] = []

    def image(self, path: str, kind: str) -> int | None:
        key = (path, kind)
        if key in self.image_index:
            return self.image_index[key]
        from PIL import Image
        try:
            im = Image.open(path)
            im.load()
        except Exception as e:  # noqa: BLE001
            self.notes.append(f"texture {Path(path).name} unreadable: {type(e).__name__}")
            return None
        if max(im.size) > self.max_tex:
            s = self.max_tex / max(im.size)
            im = im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))), Image.LANCZOS)
        buf = io.BytesIO()
        has_alpha = im.mode in ("RGBA", "LA") and kind == "albedo" and im.getchannel("A").getextrema()[0] < 255
        if kind == "normal" or has_alpha:
            im.convert("RGBA" if has_alpha else "RGB").save(buf, "PNG", optimize=True)
            mime = "image/png"
        else:
            im.convert("RGB").save(buf, "JPEG", quality=90)
            mime = "image/jpeg"
        self.images.append((buf.getvalue(), mime))
        self.textures.append({"source": len(self.images) - 1, "sampler": 0})
        self.image_index[key] = len(self.textures) - 1
        return self.image_index[key]

    def of(self, material) -> int:
        if material is None or not material.GetPrim().IsValid():
            return self.default()
        key = str(material.GetPath())
        # instance proxies share prototypes: key by the authored network, not the proxy path
        name = material.GetPrim().GetName()
        sig = name + "|" + self._signature(material)
        if sig in self.key_to_index:
            return self.key_to_index[sig]
        m = self._build(material, name)
        self.mats.append(m)
        self.key_to_index[sig] = len(self.mats) - 1
        self.key_to_index[key] = len(self.mats) - 1
        return len(self.mats) - 1

    def default(self) -> int:
        if "<default>" not in self.key_to_index:
            self.mats.append({"name": "default", "pbrMetallicRoughness": {"baseColorFactor": [0.7, 0.7, 0.7, 1],
                                                                         "metallicFactor": 0, "roughnessFactor": 0.6}})
            self.key_to_index["<default>"] = len(self.mats) - 1
        return self.key_to_index["<default>"]

    @staticmethod
    def _shaders(material):
        from pxr import Usd, UsdShade
        return [UsdShade.Shader(p) for p in Usd.PrimRange(material.GetPrim(), Usd.TraverseInstanceProxies())
                if p.IsA(UsdShade.Shader)]

    def _signature(self, material) -> str:
        parts = []
        for s in self._shaders(material):
            for i in s.GetInputs():
                v = i.Get()
                parts.append(f"{i.GetBaseName()}={getattr(v, 'resolvedPath', v)}")
        return "|".join(sorted(parts))

    def _build(self, material, name: str) -> dict:
        shaders = self._shaders(material)
        ids = {s: (s.GetIdAttr().Get() or "") for s in shaders}
        out = {"name": name, "pbrMetallicRoughness": {}}
        pbr = out["pbrMetallicRoughness"]
        prev = next((s for s in shaders if ids[s] == "UsdPreviewSurface"), None)
        mdl = next((s for s in shaders if s.GetSourceAsset("mdl") or "mdl" in ids[s]), None)
        mdl_name = (str(mdl.GetSourceAsset("mdl").path) if mdl and mdl.GetSourceAsset("mdl") else ids.get(mdl, "")) if mdl else ""

        def tex_of(inp):
            """(file path, scale/offset transform or None) feeding a UsdPreviewSurface input."""
            if not inp or not inp.HasConnectedSource():
                return None, None
            src = inp.GetConnectedSources()[0][0].source
            from pxr import UsdShade
            sh = UsdShade.Shader(src.GetPrim())
            if (sh.GetIdAttr().Get() or "") != "UsdUVTexture":
                return None, None
            f = sh.GetInput("file").Get()
            tr = None
            st = sh.GetInput("st")
            if st and st.HasConnectedSource():
                t2 = UsdShade.Shader(st.GetConnectedSources()[0][0].source.GetPrim())
                if (t2.GetIdAttr().Get() or "") == "UsdTransform2d":
                    sc = t2.GetInput("scale").Get() if t2.GetInput("scale") else None
                    tl = t2.GetInput("translation").Get() if t2.GetInput("translation") else None
                    tr = {"scale": list(sc) if sc is not None else [1, 1], "offset": list(tl) if tl is not None else [0, 0]}
            return (f.resolvedPath if f and f.resolvedPath else None), tr

        def texinfo(path, kind, tr):
            i = self.image(path, kind)
            if i is None:
                return None
            d = {"index": i}
            if tr and (tr["scale"] != [1, 1] or tr["offset"] != [0, 0]):
                d["extensions"] = {"KHR_texture_transform": {"scale": tr["scale"], "offset": [tr["offset"][0], -tr["offset"][1]]}}
            return d

        if prev is not None:
            g = prev.GetInput
            col, tr = tex_of(g("diffuseColor"))
            if col:
                ti = texinfo(col, "albedo", tr)
                if ti:
                    pbr["baseColorTexture"] = ti
            elif g("diffuseColor") and g("diffuseColor").Get() is not None:
                c = g("diffuseColor").Get()
                pbr["baseColorFactor"] = [float(c[0]), float(c[1]), float(c[2]), 1.0]
            rough, tr_r = tex_of(g("roughness"))
            metal, tr_m = tex_of(g("metallic"))
            occ, tr_o = tex_of(g("occlusion"))
            orm = rough if rough and rough == metal else None
            if orm:
                ti = texinfo(orm, "orm", tr_r)
                if ti:
                    pbr["metallicRoughnessTexture"] = ti
                    if occ == orm or occ is None and orm.lower().rsplit(".", 1)[0].endswith("orm"):
                        out["occlusionTexture"] = dict(ti)
            else:
                if rough or metal:
                    self.notes.append(f"{name}: separate roughness/metallic maps not packed; constants used")
                r = g("roughness").Get() if g("roughness") and not rough else None
                mt = g("metallic").Get() if g("metallic") and not metal else None
                pbr["roughnessFactor"] = float(r) if r is not None else 0.5
                pbr["metallicFactor"] = float(mt) if mt is not None else 0.0
            nrm, tr_n = tex_of(g("normal"))
            if nrm:
                ti = texinfo(nrm, "normal", tr_n)
                if ti:
                    out["normalTexture"] = ti
            op = g("opacity").Get() if g("opacity") else None
            op_tex, _ = tex_of(g("opacity"))
            if (op is not None and float(op) < 0.999) or op_tex or "Glass" in mdl_name:
                out["alphaMode"] = "BLEND"
                c = pbr.get("baseColorFactor", [1, 1, 1, 1])
                c[3] = float(op) if op is not None and float(op) < 0.999 else 0.3
                pbr["baseColorFactor"] = c
            em, _ = tex_of(g("emissiveColor"))
            if em:
                ti = texinfo(em, "albedo", None)
                if ti:
                    out["emissiveTexture"] = ti
                    out["emissiveFactor"] = [1, 1, 1]
        elif mdl is not None:
            g = mdl.GetInput

            def asset(n):
                i = g(n)
                v = i.Get() if i else None
                return v.resolvedPath if v is not None and getattr(v, "resolvedPath", None) else None

            def val(n, d):
                i = g(n)
                v = i.Get() if i else None
                return d if v is None else v
            a = asset("diffuse_texture")
            if a:
                ti = texinfo(a, "albedo", None)
                if ti:
                    pbr["baseColorTexture"] = ti
            c = val("diffuse_color_constant", None) or val("glass_color", None)
            if c is not None:
                pbr["baseColorFactor"] = [float(c[0]), float(c[1]), float(c[2]), 1.0]
            o = asset("ORM_texture")
            if o and val("enable_ORM_texture", True):
                ti = texinfo(o, "orm", None)
                if ti:
                    pbr["metallicRoughnessTexture"] = ti
                    out["occlusionTexture"] = dict(ti)
            else:
                pbr["roughnessFactor"] = float(val("reflection_roughness_constant", val("frosting_roughness", 0.5)))
                pbr["metallicFactor"] = float(val("metallic_constant", 0.0))
            n = asset("normalmap_texture")
            if n:
                ti = texinfo(n, "normal", None)
                if ti:
                    out["normalTexture"] = ti
            if "Glass" in mdl_name or float(val("opacity_constant", 1.0)) < 0.999:
                out["alphaMode"] = "BLEND"
                c = pbr.setdefault("baseColorFactor", [1, 1, 1, 1])
                c[3] = float(val("opacity_constant", 0.3)) if "Glass" not in mdl_name else 0.3
            self.notes.append(f"{name}: MDL {Path(mdl_name).name or 'shader'} read through its inputs (no UsdPreviewSurface)")
        else:
            pbr.update({"baseColorFactor": [0.7, 0.7, 0.7, 1], "metallicFactor": 0, "roughnessFactor": 0.6})
            self.notes.append(f"{name}: no UsdPreviewSurface or MDL shader; grey")
        if not pbr:
            pbr["metallicFactor"] = 0.0
        return out


# ---------------------------------------------------------------- glTF writer

class Gltf:
    def __init__(self):
        self.bin = bytearray()
        self.views: list[dict] = []
        self.accessors: list[dict] = []
        self.meshes: list[dict] = []
        self.nodes: list[dict] = []

    def _view(self, data: bytes, target: int | None) -> int:
        while len(self.bin) % 4:
            self.bin.append(0)
        v = {"buffer": 0, "byteOffset": len(self.bin), "byteLength": len(data)}
        if target:
            v["target"] = target
        self.bin += data
        self.views.append(v)
        return len(self.views) - 1

    def accessor(self, arr: np.ndarray, kind: str, target: int | None, minmax: bool = False) -> int:
        comp = {np.dtype(np.float32): 5126, np.dtype(np.uint32): 5125, np.dtype(np.uint16): 5123}[arr.dtype]
        a = {"bufferView": self._view(arr.tobytes(), target), "componentType": comp,
             "count": int(arr.shape[0]), "type": kind}
        if minmax:
            a["min"] = [float(x) for x in arr.min(0)]
            a["max"] = [float(x) for x in arr.max(0)]
        self.accessors.append(a)
        return len(self.accessors) - 1

    def image_view(self, data: bytes) -> int:
        return self._view(data, None)

    def write(self, path: Path, materials: Materials, scene_nodes: list[int], extras: dict):
        images = [{"bufferView": self.image_view(d), "mimeType": m} for d, m in materials.images]
        used_ext = any("KHR_texture_transform" in json.dumps(m) for m in materials.mats)
        doc = {"asset": {"version": "2.0", "generator": "gda usd_convert"},
               "scene": 0, "scenes": [{"nodes": scene_nodes, "extras": extras}],
               "nodes": self.nodes, "meshes": self.meshes, "materials": materials.mats,
               "accessors": self.accessors, "bufferViews": self.views,
               "buffers": [{"byteLength": len(self.bin)}]}
        if images:
            doc.update({"images": images, "textures": materials.textures,
                        "samplers": [{"magFilter": 9729, "minFilter": 9987, "wrapS": 10497, "wrapT": 10497}]})
        if used_ext:
            doc["extensionsUsed"] = ["KHR_texture_transform"]
        js = json.dumps(doc, separators=(",", ":")).encode()
        js += b" " * (-len(js) % 4)
        while len(self.bin) % 4:
            self.bin.append(0)
        out = struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(js) + 8 + len(self.bin))
        out += struct.pack("<II", len(js), 0x4E4F534A) + js
        out += struct.pack("<II", len(self.bin), 0x004E4942) + bytes(self.bin)
        path.write_bytes(out)


# ---------------------------------------------------------------- conversion

APPROX_HULL = {"convexHull"}
APPROX_DECOMP = {"convexDecomposition", "sdf", "none", "meshSimplification", ""}


def nice(name: str) -> str:
    return "".join(c if c.isalnum() or c in "_-" else "_" for c in name)


def package_info(usd: Path) -> dict:
    """Licence and provenance from a SimReady package (com.nvidia.simready.packaging.json above the USD)."""
    for d in [usd.parent, *usd.parents][:4]:
        f = d / "com.nvidia.simready.packaging.json"
        if f.exists():
            p = json.loads(f.read_text())
            asset = d.name
            lic = p.get("license", "")
            info = {"asset": asset, "package_id": p.get("package_id"), "license": lic,
                    "url": f"https://huggingface.co/datasets/nvidia/simready-assets/tree/main/{asset}"}
            if lic.upper().startswith("CC-BY"):
                info["attribution"] = (f"\"{asset}\" from NVIDIA SimReady Assets (https://huggingface.co/datasets/nvidia/simready-assets), "
                                       f"{lic.replace('-', ' ', 1).replace('CC BY-', 'CC BY ')}; converted from USD to glTF and a "
                                       f"physics sidecar (textures downscaled, colliders decomposed)")
            return info
    return {}


def simplify(verts: np.ndarray, ind: np.ndarray, ratio: float) -> tuple[np.ndarray, np.ndarray]:
    """meshoptimizer's attribute-aware simplifier (positions, normals, UVs) down to `ratio` of the triangles,
    within 0.5% of the primitive's extent; the vertex buffer is compacted after."""
    try:
        import meshoptimizer as mo
    except ImportError:
        return verts, ind
    target = max(3, int(len(ind) * ratio) // 3 * 3)
    if target >= len(ind):
        return verts, ind
    pos = np.ascontiguousarray(verts[:, 0:3], dtype=np.float32)
    att = np.ascontiguousarray(verts[:, 3:8], dtype=np.float32)
    import ctypes
    dst = np.zeros(len(ind), dtype=np.uint32)
    # meshoptimizer 0.2.30a0's wrapper declares no argtypes for this call: the float must be a ctypes value
    n = mo.simplify_with_attributes(dst, np.ascontiguousarray(ind, dtype=np.uint32), pos, att,
                                    np.array([0.5, 0.5, 0.5, 1.0, 1.0], dtype=np.float32),
                                    target_index_count=target, target_error=ctypes.c_float(0.005))
    if n <= 0:
        return verts, ind
    keep = dst[:n]
    used, remap = np.unique(keep, return_inverse=True)
    return verts[used], remap.reshape(-1)


def convert(usd: Path, out: Path, name: str, max_tex: int, method: str, threshold: float, max_hulls: int,
            max_tris: int = 0) -> dict:
    from pxr import Usd, UsdGeom, UsdPhysics, UsdShade
    stage = Usd.Stage.Open(str(usd))
    root = stage.GetDefaultPrim() or next(iter(stage.GetPseudoRoot().GetChildren()))
    up = UsdGeom.GetStageUpAxis(stage)
    mpu = UsdGeom.GetStageMetersPerUnit(stage) or 1.0
    C = axis_matrix(up) @ np.diag([mpu, mpu, mpu, 1.0])
    Cr = axis_matrix(up)
    xc = UsdGeom.XformCache()

    def world(prim) -> np.ndarray:
        return C @ gf_to_np(xc.GetLocalToWorldTransform(prim))

    unmapped: list[str] = []
    prims = list(Usd.PrimRange(root, Usd.TraverseInstanceProxies()))

    # --- bodies
    body_prims = [p for p in prims if p.HasAPI(UsdPhysics.RigidBodyAPI)
                  and UsdPhysics.RigidBodyAPI(p).GetRigidBodyEnabledAttr().Get() is not False]
    if not body_prims:
        body_prims = [root]
    body_paths = {str(p.GetPath()): p for p in body_prims}

    def owner_body(prim):
        p = prim
        while p and p.IsValid():
            if str(p.GetPath()) in body_paths:
                return str(p.GetPath())
            p = p.GetParent()
        return str(body_prims[0].GetPath())

    # fixed joints merge body1 into body0
    parent = {b: b for b in body_paths}

    def find(b):
        while parent[b] != b:
            parent[b] = parent[parent[b]]
            b = parent[b]
        return b
    joints_src = [p for p in prims if p.IsA(UsdPhysics.Joint)]
    anchored = set()
    for jp in joints_src:
        j = UsdPhysics.Joint(jp)
        if j.GetJointEnabledAttr().Get() is False:
            continue
        t0 = j.GetBody0Rel().GetTargets()
        t1 = j.GetBody1Rel().GetTargets()
        b0 = owner_body(stage.GetPrimAtPath(t0[0])) if t0 else None
        b1 = owner_body(stage.GetPrimAtPath(t1[0])) if t1 else None
        if jp.IsA(UsdPhysics.FixedJoint):
            if b0 and b1 and b0 != b1:
                parent[find(b1)] = find(b0)
            elif b0 or b1:
                anchored.add(b0 or b1)
    groups: dict[str, list[str]] = {}
    for b in body_paths:
        groups.setdefault(find(b), []).append(b)
    rep_of = {b: find(b) for b in body_paths}

    bodies: dict[str, dict] = {}
    for rep, members in groups.items():
        rp = body_paths[rep]
        w, _ = rigid(world(rp))
        rb = UsdPhysics.RigidBodyAPI(rp) if rp.HasAPI(UsdPhysics.RigidBodyAPI) else None
        bodies[rep] = {"name": nice(rp.GetName()), "world": w, "inv": np.linalg.inv(w),
                       "kinematic": bool(rb and rb.GetKinematicEnabledAttr().Get()),
                       "anchored": any(find(a) == rep for a in anchored if a in rep_of),
                       "merged_from": [nice(body_paths[m].GetName()) for m in members if m != rep],
                       "prims": {}, "shapes": [], "mass_parts": [], "mat_parts": [], "grasp": []}
    names = [b["name"] for b in bodies.values()]
    if len(set(names)) != len(names):  # disambiguate duplicate body names
        seen: dict[str, int] = {}
        for b in bodies.values():
            k = seen.get(b["name"], 0)
            seen[b["name"]] = k + 1
            if k:
                b["name"] = f"{b['name']}_{k}"

    mats = Materials(max_tex)
    gl = Gltf()
    tri_total = 0
    all_pts = []

    def physics_material(prim):
        b = UsdShade.MaterialBindingAPI(prim)
        m, _ = b.ComputeBoundMaterial("physics")
        if m and m.GetPrim().HasAPI(UsdPhysics.MaterialAPI):
            pm = UsdPhysics.MaterialAPI(m.GetPrim())
            return {"friction": pm.GetDynamicFrictionAttr().Get(), "static_friction": pm.GetStaticFrictionAttr().Get(),
                    "bounce": pm.GetRestitutionAttr().Get(), "density": pm.GetDensityAttr().Get(),
                    "name": m.GetPrim().GetName()}
        return None

    for p in prims:
        img = UsdGeom.Imageable(p)
        purpose = img.ComputePurpose() if img else "default"
        vis = img.ComputeVisibility() if img else "inherited"
        is_col = p.HasAPI(UsdPhysics.CollisionAPI) and UsdPhysics.CollisionAPI(p).GetCollisionEnabledAttr().Get() is not False
        if p.GetName().startswith(("Grasp_Point", "grasp_point")):
            rep = rep_of[owner_body(p)]
            g = bodies[rep]["inv"] @ world(p)
            bodies[rep]["grasp"].append({"name": p.GetName(), **basis_json(rigid(g)[0])})
            continue
        is_mesh = p.IsA(UsdGeom.Mesh)
        is_prim_shape = p.IsA(UsdGeom.Cube) or p.IsA(UsdGeom.Sphere) or p.IsA(UsdGeom.Capsule) or p.IsA(UsdGeom.Cylinder)
        if not (is_mesh or is_prim_shape):
            continue
        rep = rep_of[owner_body(p)]
        B = bodies[rep]
        local = B["inv"] @ world(p)  # mesh space -> body space (Y-up, metres)
        render = is_mesh and purpose in ("default", "render") and vis != "invisible"
        arr = mesh_arrays(p) if is_mesh else None
        if render and arr is not None:
            P = xform(local, arr["points"])
            all_pts.append(xform(B["world"], P))
            idx, tri_c = arr["idx"], arr["tri_c"]
            nrm = arr["normals"]
            if nrm is None:
                nrm = face_normals_corner(P, tri_c, len(idx), idx)
            else:
                nrm = nrm @ np.linalg.inv(local[:3, :3])  # inverse-transpose for normals (row vectors)
                nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
            if np.linalg.det(local[:3, :3]) < 0:
                tri_c = tri_c[:, [0, 2, 1]]
            uv = arr["uv"]
            # materials per face: GeomSubsets of familyName materialBind, else the prim's binding
            face_mat = np.full(len(arr["tri_f"]), -1, dtype=np.int64)
            fallback = mats.of(UsdShade.MaterialBindingAPI(p).ComputeBoundMaterial()[0])
            nfaces = int(arr["tri_f"].max()) + 1
            fm = np.full(nfaces, fallback, dtype=np.int64)
            for sub in UsdGeom.Subset.GetAllGeomSubsets(UsdGeom.Imageable(p)):
                if sub.GetFamilyNameAttr().Get() not in ("materialBind", None):
                    continue
                mi = mats.of(UsdShade.MaterialBindingAPI(sub.GetPrim()).ComputeBoundMaterial()[0])
                ids = np.array(sub.GetIndicesAttr().Get() or [], dtype=np.int64)
                fm[ids[ids < nfaces]] = mi
            face_mat = fm[arr["tri_f"]]
            corner_P = P[idx]
            # one glTF mesh per body, one primitive per material: draw calls scale with materials, not USD prims
            for mi in np.unique(face_mat):
                tc = tri_c[face_mat == mi].reshape(-1)
                u = uv[tc].copy() if uv is not None else np.zeros((len(tc), 2))
                u[:, 1] = 1.0 - u[:, 1]
                B["prims"].setdefault(int(mi), []).append(np.concatenate([corner_P[tc], nrm[tc], u], 1).astype(np.float32))
                tri_total += len(tc) // 3
                if arr["double_sided"]:
                    mats.mats[int(mi)]["doubleSided"] = True
        if not is_col:
            continue
        # --- collision
        pm = physics_material(p)
        if pm:
            B["mat_parts"].append(pm)
        mapi = UsdPhysics.MassAPI(p) if p.HasAPI(UsdPhysics.MassAPI) else None
        shape_pts = None
        if is_prim_shape:
            lo_hi = UsdGeom.Boundable(p).ComputeLocalBound(Usd.TimeCode.Default(), "default", "render", "proxy", "guide").ComputeAlignedRange()
            lo, hi = np.array(lo_hi.GetMin()), np.array(lo_hi.GetMax())
            corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
            cp = xform(local, corners)
            t, _ = rigid(local)
            size = np.abs(np.linalg.inv(t[:3, :3]) @ (xform(local, hi[None])[0] - xform(local, lo[None])[0]))
            if p.IsA(UsdGeom.Sphere):
                B["shapes"].append({"type": "sphere", "radius": round(float(size.max() / 2), 5), **basis_json(t)})
            elif p.IsA(UsdGeom.Capsule) or p.IsA(UsdGeom.Cylinder):
                ax = {"X": 0, "Y": 1, "Z": 2}[UsdGeom.Capsule(p).GetAxisAttr().Get() if p.IsA(UsdGeom.Capsule) else UsdGeom.Cylinder(p).GetAxisAttr().Get()]
                hull = hull_points(cp)
                B["shapes"].append({"type": "convex", "points": r4(hull.reshape(-1)), "from": f"{p.GetTypeName()} axis {'XYZ'[ax]} (as hull)"})
            else:
                B["shapes"].append({"type": "box", "size": r4(size), **basis_json(t)})
            shape_pts = cp
        elif arr is not None:
            approx = UsdPhysics.MeshCollisionAPI(p).GetApproximationAttr().Get() if p.HasAPI(UsdPhysics.MeshCollisionAPI) else "none"
            approx = approx or "none"
            P = xform(local, arr["points"])
            used = np.unique(arr["idx"])
            shape_pts = P[used]
            if approx in APPROX_HULL:
                B["shapes"].append({"type": "convex", "points": r4(hull_points(shape_pts).reshape(-1)), "from": f"{p.GetName()} convexHull"})
            elif approx == "boundingCube":
                lo, hi = shape_pts.min(0), shape_pts.max(0)
                t = np.eye(4)
                t[:3, 3] = (lo + hi) / 2
                B["shapes"].append({"type": "box", "size": r4(hi - lo), **basis_json(t), "from": f"{p.GetName()} boundingCube"})
            elif approx == "boundingSphere":
                c = (shape_pts.min(0) + shape_pts.max(0)) / 2
                t = np.eye(4)
                t[:3, 3] = c
                B["shapes"].append({"type": "sphere", "radius": round(float(np.linalg.norm(shape_pts - c, axis=1).max()), 5), **basis_json(t), "from": f"{p.GetName()} boundingSphere"})
            else:
                tris = arr["idx"][arr["tri_c"]]
                hulls, how = decompose(P, tris, method, threshold, max_hulls)
                for h in hulls:
                    B["shapes"].append({"type": "convex", "points": r4(h.reshape(-1)), "from": f"{p.GetName()} {approx} -> {how}"})
                if approx not in ("convexDecomposition", "none", ""):
                    unmapped.append(f"{p.GetName()}: collision approximation '{approx}' approximated by convex decomposition ({how}, {len(hulls)} hulls)")
        # --- mass
        if shape_pts is not None:
            mass = mapi.GetMassAttr().Get() if mapi else None
            com = mapi.GetCenterOfMassAttr().Get() if mapi else None
            inertia = mapi.GetDiagonalInertiaAttr().Get() if mapi else None
            pa = mapi.GetPrincipalAxesAttr().Get() if mapi else None
            vol = hull_volume(shape_pts)
            if not mass or mass <= 0:
                dens = (mapi.GetDensityAttr().Get() if mapi else 0) or (pm or {}).get("density") or 1000.0
                mass = dens * vol
            # com/inertia authored in the collider's local space (stage units, stage axes)
            c_local = xform(local, np.array([com]))[0] if com is not None and not (com[0] == com[1] == com[2] == -math.inf) else shape_pts.mean(0)
            I = None
            if inertia is not None and any(inertia):
                R = rigid(local)[0][:3, :3]
                if pa is not None and (abs(pa.GetReal() - 1) > 1e-4):
                    R = R @ quat_matrix(pa)
                I = R @ np.diag(np.array(inertia, dtype=np.float64) * mpu * mpu) @ R.T
            B["mass_parts"].append((float(mass), c_local, I, shape_pts))

    # --- per-body mass properties
    out_bodies = []
    total_mass = 0.0
    for rep, B in bodies.items():
        parts = B["mass_parts"]
        m = sum(x[0] for x in parts)
        if parts and m > 0:
            com = sum(x[0] * x[1] for x in parts) / m
            I = np.zeros((3, 3))
            for mm, c, Ii, pts in parts:
                if Ii is None:  # solid box of the part's extent
                    e = pts.max(0) - pts.min(0)
                    Ii = np.diag([mm / 12 * (e[1] ** 2 + e[2] ** 2), mm / 12 * (e[0] ** 2 + e[2] ** 2), mm / 12 * (e[0] ** 2 + e[1] ** 2)])
                d = c - com
                I += Ii + mm * (np.dot(d, d) * np.eye(3) - np.outer(d, d))
            off = np.abs(I - np.diag(np.diag(I))).max()
            if off > 0.05 * np.abs(np.diag(I)).max():
                unmapped.append(f"{B['name']}: inertia has off-diagonal terms (principal axes not body-aligned); Godot takes the diagonal")
            inertia = np.diag(I)
        else:
            m, com, inertia = 1.0, np.zeros(3), None
            if not B["shapes"]:
                unmapped.append(f"{B['name']}: no colliders; builder falls back to a hull of its meshes")
        total_mass += m
        mp = B["mat_parts"]
        mat = None
        if mp:
            mat = {k: round(float(np.mean([x[k] for x in mp if x.get(k) is not None] or [0])), 4)
                   for k in ("friction", "static_friction", "bounce", "density")}
            if len({x["name"] for x in mp}) > 1:
                mat["note"] = "averaged over " + ", ".join(sorted({x["name"] for x in mp}))
        out_bodies.append({"name": B["name"], "node": B["name"], "transform": basis_json(B["world"]),
                           "mass_kg": round(m, 6), "center_of_mass": r4(com, 6),
                           "inertia": r4(inertia, 9) if inertia is not None else None,
                           "kinematic": B["kinematic"], "anchored": B["anchored"], "material": mat,
                           "shapes": B["shapes"], "merged_from": B["merged_from"], "grasp_points": B["grasp"]})

    # --- joints
    name_of = {rep: B["name"] for rep, B in bodies.items()}
    out_joints = []
    for jp in joints_src:
        j = UsdPhysics.Joint(jp)
        if j.GetJointEnabledAttr().Get() is False or jp.IsA(UsdPhysics.FixedJoint):
            continue
        t0, t1 = j.GetBody0Rel().GetTargets(), j.GetBody1Rel().GetTargets()
        p0 = stage.GetPrimAtPath(t0[0]) if t0 else None
        p1 = stage.GetPrimAtPath(t1[0]) if t1 else None
        b0 = rep_of[owner_body(p0)] if p0 else None
        b1 = rep_of[owner_body(p1)] if p1 else None
        if b0 == b1:
            unmapped.append(f"{jp.GetName()}: joins two parts of one merged body; dropped")
            continue

        def frame(prim, pos, rot):
            m = world(prim) if prim else C.copy()
            f = np.eye(4)
            f[:3, :3] = quat_matrix(rot) if rot is not None else np.eye(3)
            f[:3, 3] = np.array(pos if pos is not None else (0, 0, 0), dtype=np.float64)
            w = m @ f
            return rigid(w)[0]
        F0 = frame(p0, j.GetLocalPos0Attr().Get(), j.GetLocalRot0Attr().Get())
        F1 = frame(p1, j.GetLocalPos1Attr().Get(), j.GetLocalRot1Attr().Get())
        kind, axis_tok = None, "X"
        if jp.IsA(UsdPhysics.RevoluteJoint):
            kind, axis_tok = "hinge", UsdPhysics.RevoluteJoint(jp).GetAxisAttr().Get() or "X"
        elif jp.IsA(UsdPhysics.PrismaticJoint):
            kind, axis_tok = "slider", UsdPhysics.PrismaticJoint(jp).GetAxisAttr().Get() or "X"
        elif jp.IsA(UsdPhysics.SphericalJoint):
            kind, axis_tok = "ball", UsdPhysics.SphericalJoint(jp).GetAxisAttr().Get() or "X"
        elif jp.IsA(UsdPhysics.DistanceJoint):
            unmapped.append(f"{jp.GetName()}: DistanceJoint has no Godot joint; dropped")
            continue
        else:
            kind = "generic6dof"
        ai = "XYZ".index(axis_tok)
        axis = F0[:3, ai]
        ref = F0[:3, (ai + 1) % 3]
        # rest-pose joint coordinate (Godot's zero is the pose at creation)
        if kind == "slider":
            q0 = float(np.dot(F1[:3, 3] - F0[:3, 3], axis))
            unit = 1.0
        elif kind == "hinge":
            R = F0[:3, :3].T @ F1[:3, :3]
            a2 = [(ai + 1) % 3, (ai + 2) % 3]
            q0 = math.atan2(R[a2[1], a2[0]], R[a2[0], a2[0]])
            unit = math.pi / 180.0
        else:
            q0, unit = 0.0, math.pi / 180.0
        J = {"name": jp.GetName(), "type": kind, "body_a": name_of.get(b0), "body_b": name_of.get(b1),
             "origin": r4(F0[:3, 3], 6), "axis": r4(axis, 6), "ref": r4(ref, 6), "rest_coordinate": round(q0, 6)}
        notes = []
        if kind in ("hinge", "slider"):
            lo = jp.GetAttribute("physics:lowerLimit").Get()
            hi = jp.GetAttribute("physics:upperLimit").Get()
            if lo is not None and hi is not None and math.isfinite(lo) and math.isfinite(hi) and hi >= lo:
                J["limits"] = [round(lo * unit - q0, 6), round(hi * unit - q0, 6)]
            drive_name = "angular" if kind == "hinge" else "linear"
            d = UsdPhysics.DriveAPI.Get(jp, drive_name) if jp.HasAPI(UsdPhysics.DriveAPI, drive_name) else None
            if d:
                k = d.GetStiffnessAttr().Get() or 0.0
                c = d.GetDampingAttr().Get() or 0.0
                tp = d.GetTargetPositionAttr().Get() or 0.0
                tv = d.GetTargetVelocityAttr().Get() or 0.0
                mf = d.GetMaxForceAttr().Get()
                typ = d.GetTypeAttr().Get()
                if k > 0:
                    target = tp * unit - q0
                    if "limits" in J:
                        clamped = min(max(target, J["limits"][0]), J["limits"][1])
                        if abs(clamped - target) > 1e-6:
                            notes.append(f"drive target {tp:g} lies outside the limits; spring rests at the {'upper' if clamped == J['limits'][1] else 'lower'} limit")
                        target = clamped
                    J["drive"] = {"mode": "spring", "stiffness": k / unit if kind == "hinge" else k,
                                  "damping": c / unit if kind == "hinge" else c, "target": round(target, 6),
                                  "max_force": mf if mf is not None and math.isfinite(mf) else None, "type": typ}
                    if typ == "acceleration":
                        notes.append("acceleration drive taken as force drive (gains not scaled by mass)")
                elif c > 0 and abs(tv) > 1e-3 and kind == "hinge" and abs(tv) * c > 0.05:
                    J["drive"] = {"mode": "motor", "target_velocity": tv * unit, "max_force": mf if mf and math.isfinite(mf) else None}
                elif c > 0 or tv:
                    notes.append(f"{drive_name} velocity drive (damping {c:g}, target velocity {tv:g}) too weak to matter; not mapped")
            other = "linear" if kind == "hinge" else "angular"
            if jp.HasAPI(UsdPhysics.DriveAPI, other):
                notes.append(f"{other} drive on a {kind}: meaningless for its single axis; dropped")
        elif kind == "ball":
            sj = UsdPhysics.SphericalJoint(jp)
            c0, c1 = sj.GetConeAngle0LimitAttr().Get(), sj.GetConeAngle1LimitAttr().Get()
            if c0 is not None and c0 >= 0:
                J["cone_limits"] = [round(c0 * unit, 6), round((c1 if c1 is not None else c0) * unit, 6)]
        else:
            lims = {}
            for dof in ("transX", "transY", "transZ", "rotX", "rotY", "rotZ"):
                if jp.HasAPI(UsdPhysics.LimitAPI, dof):
                    la = UsdPhysics.LimitAPI.Get(jp, dof)
                    lo, hi = la.GetLowAttr().Get(), la.GetHighAttr().Get()
                    u = 1.0 if dof.startswith("trans") else unit
                    lims[dof] = [lo * u if lo is not None else None, hi * u if hi is not None else None]
            J["dof_limits"] = lims
            J["axis"], J["ref"] = r4(F0[:3, 0], 6), r4(F0[:3, 1], 6)
        bf, bt = j.GetBreakForceAttr().Get(), j.GetBreakTorqueAttr().Get()
        if (bf is not None and math.isfinite(bf)) or (bt is not None and math.isfinite(bt)):
            notes.append("breakForce/breakTorque have no Godot counterpart; joint never breaks")
        if b0 is None or b1 is None:
            notes.append("joint to the world: body_a is null, the builder anchors to the prop's static frame")
        if notes:
            J["notes"] = notes
            unmapped += [f"{jp.GetName()}: {n}" for n in notes]
        out_joints.append(J)

    # --- glTF nodes: root -> one node per body
    ratio = min(1.0, max_tris / tri_total) if max_tris and tri_total else 1.0
    source_tris, tri_total = tri_total, 0
    body_nodes = []
    for rep, B in bodies.items():
        children = []
        prims_out = []
        for mi, chunks in sorted(B["prims"].items()):
            data = np.concatenate(chunks)
            uniq, inv = np.unique(data, axis=0, return_inverse=True)
            inv = inv.reshape(-1)
            if ratio < 1.0:
                uniq, inv = simplify(uniq, inv, ratio)
            tri_total += len(inv) // 3
            attrs = {"POSITION": gl.accessor(np.ascontiguousarray(uniq[:, 0:3]), "VEC3", 34962, True),
                     "NORMAL": gl.accessor(np.ascontiguousarray(uniq[:, 3:6]), "VEC3", 34962),
                     "TEXCOORD_0": gl.accessor(np.ascontiguousarray(uniq[:, 6:8]), "VEC2", 34962)}
            ind = inv.astype(np.uint16 if len(uniq) < 65535 else np.uint32)
            prims_out.append({"attributes": attrs, "indices": gl.accessor(ind, "SCALAR", 34963), "material": mi})
        if prims_out:
            gl.meshes.append({"name": B["name"], "primitives": prims_out})
            gl.nodes.append({"name": f"{B['name']}__mesh", "mesh": len(gl.meshes) - 1})
            children.append(len(gl.nodes) - 1)
        w = B["world"]
        node = {"name": B["name"], "translation": r4(w[:3, 3], 6), "rotation": r4(quat_from_matrix(w[:3, :3]), 7)}
        if children:
            node["children"] = children
        gl.nodes.append(node)
        body_nodes.append(len(gl.nodes) - 1)
    gl.nodes.append({"name": name, "children": body_nodes})
    allp = np.concatenate(all_pts) if all_pts else np.zeros((1, 3))
    lo, hi = allp.min(0), allp.max(0)
    out.mkdir(parents=True, exist_ok=True)
    glb = out / f"{name}.glb"
    gl.write(glb, mats, [len(gl.nodes) - 1], {"physics": f"{name}.physics.json"})
    unmapped += mats.notes
    side = {"format": FORMAT, "name": name, "glb": glb.name, "up": "Y", "units": "m",
            "source": {"usd": usd.name, "up_axis": up, "meters_per_unit": mpu, **package_info(usd)},
            "aabb": {"min": r4(lo), "max": r4(hi)}, "size_m": r4(hi - lo, 4), "mass_kg": round(total_mass, 4),
            "triangles": tri_total, "source_triangles": source_tris, "articulated": bool(out_joints),
            "bodies": out_bodies, "joints": out_joints, "unmapped": sorted(set(unmapped))}
    (out / f"{name}.physics.json").write_text(json.dumps(side, indent=1) + "\n")
    return {"glb": str(glb), "sidecar": str(out / f"{name}.physics.json"), "bytes": glb.stat().st_size,
            "bodies": len(out_bodies), "joints": len(out_joints), "triangles": tri_total, "source_triangles": source_tris,
            "shapes": sum(len(b["shapes"]) for b in out_bodies), "size_m": side["size_m"], "mass_kg": side["mass_kg"],
            "unmapped": side["unmapped"]}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("usd")
    ap.add_argument("out")
    ap.add_argument("--name")
    ap.add_argument("--max-texture", type=int, default=1024)
    ap.add_argument("--decompose", choices=["coacd", "hulls"], default="coacd")
    ap.add_argument("--threshold", type=float, default=0.08, help="CoACD concavity threshold (lower: more hulls)")
    ap.add_argument("--max-hulls", type=int, default=16)
    ap.add_argument("--max-triangles", type=int, default=0, help="simplify the visual meshes to about this many (0: keep)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    usd = Path(a.usd).resolve()
    name = a.name or usd.stem.removeprefix("sm_").rsplit("_", 1)[0] if usd.stem.startswith("sm_") else (a.name or usd.stem)
    r = convert(usd, Path(a.out).resolve(), name, a.max_texture, a.decompose, a.threshold, a.max_hulls, a.max_triangles)
    print(json.dumps(r, indent=None if a.json else 1))


if __name__ == "__main__":
    main()

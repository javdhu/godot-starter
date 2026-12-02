"""Asset cards for the SimReady index (the archive `fetch.py index` fills).

    cards.py ROOT        writes ROOT/<asset>/card.txt for every asset and ROOT/catalogue.json

A card is the text `know` embeds for an asset (the same lines as know.py's asset_card: "3D model:", "pack:",
"category:", the size/facts line, parts, folder, licence), plus what SimReady adds: mass, articulation (joint
names and kinds), physics materials, the wikidata class and description, the thumbnail, the full download
size and the USD root. Facts come from the asset's metadata, its physics and base layers (text USD, read with
pxr.Sdf, no composition) and, for assets converted with `gda asset import-usd` (ROOT/<asset>/<asset>.glb +
.physics.json), the converted size and mass. catalogue.json follows the polyperfect-godot schema 1 that
know's load_catalogue reads (models[] keyed by "glb", "name", "category", "aabb_m.size", "licence"), with the
SimReady fields beside them."""
from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from pathlib import Path

PACK = "NVIDIA SimReady Assets"
LICENCE = "CC BY 4.0, attribution required (LICENSE.txt in the pack root; per-asset credit line in the card)"
URL = "https://huggingface.co/datasets/nvidia/simready-assets"
JOINT_KINDS = {"PhysicsRevoluteJoint": "revolute", "PhysicsPrismaticJoint": "prismatic", "PhysicsSphericalJoint": "spherical",
               "PhysicsJoint": "d6", "PhysicsDistanceJoint": "distance", "PhysicsFixedJoint": "fixed"}


def words(s: str) -> str:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    return " ".join(w.lower() for w in re.split(r"[^A-Za-z0-9]+", s) if w)


def split_name(asset: str) -> tuple[str, str, str]:
    """appliance_toaster_a01 -> (category 'appliance', name 'appliance toaster', variant 'a01')."""
    parts = asset.split("_")
    variant = parts[-1] if re.fullmatch(r"[a-z]\d{2}", parts[-1]) else ""
    core = parts[:-1] if variant else parts
    return words(core[0]), words(" ".join(core)), variant


def layer_facts(paths: list[Path]) -> dict:
    """Masses, rigid bodies, joints, physics materials, semantics and description from text USD layers."""
    from pxr import Sdf
    masses: dict[str, float] = {}
    bodies, joints, mats = set(), {}, {}
    sem = {"class": None, "qcode": None, "doc": None}
    for p in paths:
        if not p.exists():
            continue
        layer = Sdf.Layer.FindOrOpen(str(p))
        if layer is None:
            continue

        def visit(path):
            spec = layer.GetPrimAtPath(path)
            if spec is None:
                return
            schemas = []
            info = spec.GetInfo("apiSchemas") if spec.HasInfo("apiSchemas") else None
            if info is not None:
                schemas = [str(x) for x in list(info.prependedItems) + list(info.explicitItems) + list(info.addedItems)]
            if "PhysicsRigidBodyAPI" in schemas:
                bodies.add(spec.name)
            if spec.typeName in JOINT_KINDS:
                joints[spec.name] = JOINT_KINDS[spec.typeName]
            attrs = {a.name: a.default for a in spec.attributes}
            if "PhysicsMaterialAPI" in schemas or "physics:density" in attrs and "physics:staticFriction" in attrs:
                mats[spec.name] = attrs.get("physics:density")
            for k in ("physics:mass", "pxr:usd:physics_mass"):
                if attrs.get(k) is not None and float(attrs[k]) > 0:
                    masses[str(path)] = max(masses.get(str(path), 0.0), float(attrs[k]))
            if spec.path.pathElementCount == 1:
                c = attrs.get("semantics:labels:wikidata_class")
                q = attrs.get("semantics:labels:wikidata_qcode")
                sem["class"] = sem["class"] or (str(c[0]) if c else None)
                sem["qcode"] = sem["qcode"] or (str(q[0]) if q else None)
                if spec.HasInfo("documentation") and spec.documentation:
                    sem["doc"] = sem["doc"] or spec.documentation
                d = attrs.get("omni:simready:documentation")
                if d and not sem["doc"]:
                    sem["doc"] = str(d)
            elif not sem["doc"] and attrs.get("omni:simready:documentation"):
                sem["doc"] = str(attrs["omni:simready:documentation"])
            for c in spec.nameChildren:
                visit(c.path)
        for root in layer.rootPrims:
            visit(root.path)
    # a mass authored on both the body xform and its collider mesh counts once: keep the deepest per subtree
    paths_sorted = sorted(masses, key=len, reverse=True)
    kept = {}
    for p in paths_sorted:
        if not any(k.startswith(p + "/") for k in kept):
            kept[p] = masses[p]
    return {"mass_kg": round(sum(kept.values()), 4) if kept else None, "bodies": sorted(bodies),
            "joints": joints, "materials": mats, **sem}


def material_words(names) -> list[str]:
    out = set()
    for n in names:
        m = re.search(r"m_[a-z]+__([A-Za-z]+)__", n)
        out.add(words(m.group(1)) if m else words(re.sub(r"^physics_mat_?", "", n)).split(" ")[0])
    return sorted(x for x in out if x)


def joint_words(name: str) -> str:
    """joint_lever_joint_00 -> 'lever'."""
    return words(re.sub(r"(^joint_)|(_joint)?_\d+$", "", name))


def card(asset: str, f: dict) -> str:
    cat, name, variant = split_name(asset)
    lines = [f"3D model: {name}" + (f" ({variant})" if variant else ""), f"pack: {PACK}", f"category: {cat}"]
    facts = []
    if f.get("size_m"):
        facts.append("size " + " x ".join(f"{x:g}" for x in f["size_m"]) + " m")
    if f.get("mass_kg"):
        facts.append(f"mass {f['mass_kg']:g} kg")
    if f.get("triangles"):
        facts.append(f"{f['triangles']} triangles")
    movable = {k: v for k, v in f["joints"].items() if v != "fixed"}
    if movable:
        facts.append(f"articulated ({len(movable)} joint{'s' if len(movable) > 1 else ''}: "
                     + ", ".join(f"{joint_words(k)} {v}" for k, v in movable.items()) + ")")
    else:
        facts.append("not articulated")
    facts.append(f"{len(f['bodies']) or 1} rigid bod{'ies' if len(f['bodies']) > 1 else 'y'}")
    lines.append(", ".join(facts))
    parts = sorted({words(re.sub(r"_obj_\d+$", "", b)) for b in f["bodies"]})
    if parts:
        lines.append("parts: " + ", ".join(parts[:16]))
    mw = material_words(f["materials"])
    if mw:
        lines.append("materials: " + ", ".join(mw))
    if f.get("class") or f.get("doc"):
        what = f.get("class") or ""
        if f.get("qcode"):
            what += f" (wikidata {f['qcode']})"
        if f.get("doc") and f["doc"] != f.get("class"):
            what += (": " if what else "") + f["doc"]
        lines.append(f"what: {what}")
    src = f"source: USD ({f['usd']}), full download {f['bytes'] / 1e6:.0f} MB"
    if f.get("glb"):
        src += f"; converted: {f['glb']} + {Path(f['glb']).stem}.physics.json"
    else:
        src += "; convert with `fetch.py full` then `gda asset import-usd`"
    lines.append(src)
    if f.get("thumbnail"):
        lines.append(f"thumbnail: {f['thumbnail']}")
    lines.append(f"folder: {words(asset)}")
    lines.append(f"credit: \"{asset}\" from {PACK} ({URL}), CC BY 4.0")
    lines.append(f"licence: {LICENCE}")
    return "\n".join(lines) + "\n"


def main():
    root = Path(sys.argv[1]).expanduser()
    tree = [json.loads(line) for line in (root / ".hf" / "tree.jsonl").open()]
    sizes, files = defaultdict(int), defaultdict(set)
    for e in tree:
        if "/" in e["path"]:
            a, rel = e["path"].split("/", 1)
            sizes[a] += e["size"]
            files[a].add(rel)
    rev = json.loads((root / ".hf" / "revision.json").read_text()) if (root / ".hf" / "revision.json").exists() else {}
    models, n_art = [], 0
    for a in sorted(sizes):
        d = root / a
        roots = []
        rf = d / ".metadata" / "com.nvidia.simready.root_usds.json"
        if rf.exists():
            roots = json.loads(rf.read_text()).get("entries", [])
        usd = roots[0] if roots else next((r for r in sorted(files[a]) if r.count("/") == 1 and r.endswith(".usd")), "")
        thumb = next((str(p.relative_to(root)).replace("\\", "/") for p in sorted(d.glob("simready_usd/.thumbs/256x256/*.png"))), None)
        f = layer_facts([d / "simready_usd/payloads/base.usda", d / "simready_usd/payloads/Physics/physics.usda"])
        pkg = json.loads((d / "com.nvidia.simready.packaging.json").read_text()) if (d / "com.nvidia.simready.packaging.json").exists() else {}
        f.update({"usd": usd, "bytes": sizes[a], "thumbnail": thumb})
        side = d / f"{a}.physics.json"
        if side.exists() and (d / f"{a}.glb").exists():
            s = json.loads(side.read_text())
            f.update({"glb": f"{a}/{a}.glb", "size_m": s.get("size_m"), "mass_kg": s.get("mass_kg") or f["mass_kg"],
                      "triangles": s.get("triangles")})
        text = card(a, f)
        d.mkdir(parents=True, exist_ok=True)
        (d / "card.txt").write_text(text)
        cat, name, variant = split_name(a)
        articulated = any(v != "fixed" for v in f["joints"].values())
        n_art += articulated
        m = {"id": a, "name": name + (f" {variant}" if variant else ""), "category": cat, "card": f"{a}/card.txt",
             "thumbnail": thumb, "usd": f"{a}/{usd}" if usd else None, "bytes": sizes[a], "mass_kg": f["mass_kg"],
             "articulated": articulated, "joints": f["joints"], "bodies": f["bodies"],
             "wikidata": {"class": f["class"], "qcode": f["qcode"]}, "description": f["doc"],
             "licence": pkg.get("license", "CC-BY-4.0"), "package_id": pkg.get("package_id"),
             "source": {"package": PACK, "path": f"{URL}/tree/main/{a}"}}
        if f.get("glb"):
            m.update({"glb": f["glb"], "physics": f"{a}/{a}.physics.json", "aabb_m": {"size": f["size_m"]},
                      "triangles": f.get("triangles")})
        models.append(m)
    cat = {"schema": 1, "pack": "nvidia-simready", "title": PACK, "licence": LICENCE, "url": URL,
           "revision": rev, "models": models}
    (root / "catalogue.json").write_text(json.dumps(cat, indent=1) + "\n")
    print(f"{len(models)} cards, {n_art} articulated, {sum(1 for m in models if m.get('glb'))} converted, "
          f"{sum(1 for m in models if m['thumbnail'])} with thumbnails, {sum(1 for m in models if m['mass_kg'])} with mass")


if __name__ == "__main__":
    main()

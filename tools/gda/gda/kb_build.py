"""Build the Godot knowledgebase: one SQLite file with an FTS5 index over the
class reference, the manual, demo projects, blog posts and local notes, plus
exact symbol, since-version, 3->4 rename and demo-usage tables.

Everything is pinned to one engine commit so agents query the API of the
binary they actually run.
"""
from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from . import paths
from .text import bbcode_to_md, symbol_variants

def since_tags(src: Path) -> list[str]:
    """Every X.Y-stable tag from 4.0 on, oldest first."""
    out = subprocess.run(["git", "-C", str(src), "tag", "-l", "4.*-stable"], capture_output=True, text=True).stdout
    tags = [t for t in out.split() if re.fullmatch(r"4\.\d+-stable", t)]
    return sorted(tags, key=lambda t: int(t.split(".")[1].split("-")[0]))


def ensure_tag_xml(src: Path, tags_root: Path, tags: list[str], log):
    """Sparse-checkout the class-reference XML of each tag (partial clone: fetches only those blobs)."""
    missing = [t for t in tags if not (tags_root / t).exists()]
    if not missing:
        return
    wt = src.parent / "godot-tagwt"
    if not wt.exists():
        subprocess.run(["git", "-C", str(src), "worktree", "add", "-q", "--no-checkout", "--detach", str(wt), missing[0]],
                       check=True)
        subprocess.run(["git", "-C", str(wt), "sparse-checkout", "set", "--no-cone", "/doc/classes/*.xml",
                        "/modules/*/doc_classes/*.xml", "/platform/*/doc_classes/*.xml"], check=True)
    import shutil
    for t in missing:
        subprocess.run(["git", "-C", str(wt), "checkout", "-q", "--detach", t], check=True)
        dst = tags_root / t
        for f in wt.rglob("*.xml"):
            rel = f.relative_to(wt)
            if rel.parts[0] == ".git":
                continue
            (dst / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dst / rel)
        log(f"  tag xml: {t}")

SCHEMA = """
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE docs(
  id INTEGER PRIMARY KEY,
  corpus TEXT NOT NULL,      -- api | manual | demo | blog | note
  key TEXT NOT NULL,         -- stable handle, e.g. api:Node3D.look_at
  title TEXT NOT NULL,
  path TEXT,                 -- source file (+ :line for demos)
  symbols TEXT,              -- identifier variants for matching
  body TEXT NOT NULL
);
CREATE UNIQUE INDEX docs_key ON docs(key);
CREATE VIRTUAL TABLE fts USING fts5(title, symbols, body, content='docs', content_rowid='id',
  tokenize="unicode61 remove_diacritics 2");
CREATE TABLE sym(
  key TEXT PRIMARY KEY,      -- Class or Class.name (members) ; lower() index below
  class TEXT NOT NULL,
  name TEXT,                 -- NULL for the class row
  kind TEXT NOT NULL,        -- class method member signal constant enum annotation operator constructor theme_item
  signature TEXT,
  since TEXT,                -- first stable tag containing it, or 'master'
  status TEXT,               -- deprecated / experimental message, else NULL
  doc_id INTEGER
);
CREATE INDEX sym_lower ON sym(lower(key));
CREATE INDEX sym_name ON sym(lower(name));
CREATE TABLE class(name TEXT PRIMARY KEY, inherits TEXT, api_type TEXT, brief TEXT);
CREATE TABLE renames(table_name TEXT, old TEXT, new TEXT, enabled INTEGER, note TEXT);
CREATE INDEX renames_old ON renames(lower(old));
CREATE TABLE usage(symbol TEXT, path TEXT, line INTEGER, text TEXT);
CREATE INDEX usage_sym ON usage(symbol);
"""


# --------------------------------------------------------------------------- api

def _xml_files(root: Path):
    yield from sorted((root / "doc" / "classes").glob("*.xml"))
    yield from sorted(root.glob("modules/*/doc_classes/*.xml"))
    yield from sorted(root.glob("platform/*/doc_classes/*.xml"))


def _status(el) -> str | None:
    for attr in ("deprecated", "experimental"):
        if attr in el.attrib:
            msg = el.attrib[attr].strip()
            return f"{attr}: {bbcode_to_md(msg)}" if msg else attr
    return None


def _type(el) -> str:
    t = el.get("type", "")
    if el.get("enum"):
        t = el.get("enum")
    return t


def _params(el) -> str:
    out = []
    for p in sorted(el.findall("param"), key=lambda p: int(p.get("index", 0))):
        s = f"{p.get('name')}: {_type(p)}"
        if p.get("default") is not None:
            s += f" = {p.get('default')}"
        out.append(s)
    if "vararg" in (el.get("qualifiers") or ""):
        out.append("...")
    return ", ".join(out)


def _desc(el) -> str:
    d = el.find("description")
    text = d.text if d is not None else el.text
    return bbcode_to_md(text or "")


KIND_TAGS = [("methods", "method"), ("members", "member"), ("signals", "signal"),
             ("constants", "constant"), ("annotations", "annotation"),
             ("constructors", "constructor"), ("operators", "operator"),
             ("theme_items", "theme_item")]


def parse_class(path: Path) -> dict:
    root = ET.parse(path).getroot()
    cls = {"name": root.get("name"), "inherits": root.get("inherits"),
           "api_type": root.get("api_type"), "status": _status(root),
           "keywords": root.get("keywords", ""),
           "brief": bbcode_to_md((root.findtext("brief_description") or "")),
           "description": bbcode_to_md(root.findtext("description") or ""),
           "tutorials": [(l.get("title") or "", (l.text or "").strip()) for l in root.iter("link")],
           "path": str(path), "items": []}
    for group, kind in KIND_TAGS:
        g = root.find(group)
        if g is None:
            continue
        for el in g.findall(kind):
            name = el.get("name")
            q = el.get("qualifiers") or ""
            if kind in ("method", "constructor", "operator", "annotation"):
                ret = el.find("return")
                rt = _type(ret) if ret is not None else "void"
                sig = f"{name}({_params(el)}) -> {rt}" + (f"  [{q}]" if q else "")
            elif kind == "signal":
                sig = f"{name}({_params(el)})"
            elif kind == "member":
                sig = f"{name}: {_type(el)}"
                if el.get("default") is not None:
                    sig += f" = {el.get('default')}"
                acc = [x for x in (el.get("setter"), el.get("getter")) if x]
                if acc:
                    sig += f"  [{', '.join(acc)}]"
            elif kind == "constant":
                sig = f"{name} = {el.get('value')}"
                if el.get("enum"):
                    sig = f"{el.get('enum')}.{sig}" + ("  [bitfield]" if el.get("is_bitfield") == "true" else "")
            else:  # theme_item
                sig = f"{el.get('data_type')} {name}: {el.get('type')}"
                if el.get("default") is not None:
                    sig += f" = {el.get('default')}"
            cls["items"].append({"kind": kind, "name": name, "sig": sig, "status": _status(el),
                                 "enum": el.get("enum"), "keywords": el.get("keywords", ""),
                                 "desc": _desc(el)})
    return cls


def item_keys(xml_root: Path) -> set[str]:
    """Cheap key set for since-version diffing."""
    keys = set()
    for f in _xml_files(xml_root):
        try:
            root = ET.parse(f).getroot()
        except ET.ParseError:
            continue
        c = root.get("name")
        keys.add(c)
        for group, kind in KIND_TAGS:
            g = root.find(group)
            if g is None:
                continue
            for el in g.findall(kind):
                keys.add(f"{c}.{kind}:{el.get('name')}")
    return keys


def build_api(db, src: Path, tags_root: Path, log):
    since: dict[str, str] = {}
    tags = since_tags(src)
    ensure_tag_xml(src, tags_root, tags, log)
    for tag in tags:
        troot = tags_root / tag
        if not troot.exists():
            log(f"  since: missing {tag}, skipped")
            continue
        for k in item_keys(troot):
            since.setdefault(k, tag.removesuffix("-stable"))
    log(f"  since: {len(since)} keys across {len(tags)} tags ({tags[0]}..{tags[-1]})")

    n = 0
    for f in _xml_files(src):
        cls = parse_class(f)
        c = cls["name"]
        db.execute("INSERT INTO class VALUES(?,?,?,?)", (c, cls["inherits"], cls["api_type"], cls["brief"]))
        member_lines = [f"- {it['kind']} {it['sig']}" + (f"  ({it['status']})" if it["status"] else "")
                        for it in cls["items"]]
        tut = "\n".join(f"- {t}: {u}" for t, u in cls["tutorials"])
        body = (f"{cls['brief']}\n\n{cls['description']}\n\n"
                + (f"Tutorials:\n{tut}\n\n" if tut else "")
                + "Members:\n" + "\n".join(member_lines))
        doc_id = _insert_doc(db, "api", f"api:{c}", f"class {c}" + (f" extends {cls['inherits']}" if cls["inherits"] else ""),
                             _rel(f, src), " ".join(symbol_variants(c)) + " " + cls["keywords"], body)
        db.execute("INSERT INTO sym VALUES(?,?,?,?,?,?,?,?)",
                   (c, c, None, "class", f"class {c} extends {cls['inherits'] or ''}".strip(),
                    since.get(c, "master"), cls["status"], doc_id))
        for it in cls["items"]:
            k = f"{c}.{it['name']}"
            sk = f"{c}.{it['kind']}:{it['name']}"
            body = f"{it['sig']}\n\n" + (f"**{it['status']}**\n\n" if it["status"] else "") + it["desc"]
            title = f"{c}.{it['name']} ({it['kind']})"
            doc_id = _insert_doc(db, "api", f"api:{c}.{it['kind']}:{it['name']}", title, _rel(f, src),
                                 " ".join(symbol_variants(c) + symbol_variants(it["name"])) + " " + it["keywords"], body)
            db.execute("INSERT OR IGNORE INTO sym VALUES(?,?,?,?,?,?,?,?)",
                       (k, c, it["name"], it["kind"], it["sig"], since.get(sk, "master"), it["status"], doc_id))
            n += 1
    log(f"  api: {n} members")


def _rel(p: Path, root: Path) -> str:
    try:
        return str(p.relative_to(root))
    except ValueError:
        return str(p)


def _insert_doc(db, corpus, key, title, path, symbols, body) -> int:
    cur = db.execute("INSERT OR REPLACE INTO docs(corpus,key,title,path,symbols,body) VALUES(?,?,?,?,?,?)",
                     (corpus, key, title, path, symbols, body))
    return cur.lastrowid


# ----------------------------------------------------------------------- renames

RENAME_TABLE_RE = re.compile(r"RenamesMap3To4::(\w+)\[\]\[2\]\s*=\s*\{(.*?)\n\};", re.S)
RENAME_ROW_RE = re.compile(r'^\s*(//)?\s*\{\s*"([^"]+)",\s*"([^"]*)"\s*\},?\s*(?://\s*(.*))?$')


def build_renames(db, src: Path, log):
    f = src / "editor/project_upgrade/renames_map_3_to_4.cpp"
    text = f.read_text()
    n = 0
    for m in RENAME_TABLE_RE.finditer(text):
        table = m.group(1)
        for line in m.group(2).splitlines():
            r = RENAME_ROW_RE.match(line)
            if not r:
                continue
            db.execute("INSERT INTO renames VALUES(?,?,?,?,?)",
                       (table, r.group(2), r.group(3), 0 if r.group(1) else 1, (r.group(4) or "").strip()))
            n += 1
    log(f"  renames: {n} rows")


# ------------------------------------------------------------------------ manual

RST_UNDERLINE = re.compile(r'^([=\-~^"#*+`:.\'_])\1{2,}\s*$')


def _clean_rst(t: str) -> str:
    t = re.sub(r":(?:ref|doc|class|meth|attr|signal|enum|const|member)`([^`<]*?)(?:\s*<([^>]+)>)?`",
               lambda m: m.group(1).strip() or (m.group(2) or ""), t)
    t = re.sub(r"``([^`]+)``", r"`\1`", t)
    t = re.sub(r"^\.\. (?:_[^:]+:|meta::.*|highlight::.*|seealso::|note::|warning::|tip::|important::|danger::)\s*$",
               "", t, flags=re.M)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def build_manual(db, docs_root: Path, log):
    n = 0
    for f in sorted(docs_root.rglob("*.rst")):
        rel = _rel(f, docs_root)
        if rel.startswith(("classes/", "_", "community/asset_library")) or "/_" in rel:
            continue
        lines = f.read_text(errors="replace").splitlines()
        # sections: heading line followed by underline
        sections, cur_title, cur = [], None, []
        page_title = None
        i = 0
        while i < len(lines):
            if i + 1 < len(lines) and lines[i].strip() and RST_UNDERLINE.match(lines[i + 1]) \
                    and len(lines[i + 1].strip()) >= len(lines[i].strip()) - 1:
                if cur_title is not None or cur:
                    sections.append((cur_title, cur))
                cur_title, cur = lines[i].strip(), []
                page_title = page_title or cur_title
                i += 2
                continue
            if RST_UNDERLINE.match(lines[i]) and i + 2 < len(lines) and RST_UNDERLINE.match(lines[i + 2]):
                i += 1  # overline style; heading handled next loop
                continue
            cur.append(lines[i])
            i += 1
        sections.append((cur_title, cur))
        for idx, (title, body) in enumerate(sections):
            text = _clean_rst("\n".join(body))
            if len(text) < 40:
                continue
            t = f"{page_title} › {title}" if title and title != page_title else (page_title or rel)
            idents = set(re.findall(r"\b[A-Z][A-Za-z0-9]+(?:2D|3D)?\b|\b[a-z]+_[a-z0-9_]+\b", text))
            _insert_doc(db, "manual", f"manual:{rel}#{idx}", t, rel, " ".join(sorted(idents))[:4000], text[:20000])
            n += 1
    log(f"  manual: {n} sections")


# ------------------------------------------------------------------------- demos

def build_demos(db, demos_root: Path, class_names: set[str], log):
    n = 0
    usage_rows = []
    word = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
    for f in sorted(demos_root.rglob("*.gd")):
        rel = _rel(f, demos_root)
        if "/addons/" in rel or rel.startswith("."):
            continue
        src = f.read_text(errors="replace")
        lines = src.splitlines()
        project = rel.split("/")[0] + "/" + rel.split("/")[1] if rel.count("/") > 1 else rel
        # chunk per top-level func (keep header with class-level code)
        starts = [i for i, l in enumerate(lines) if re.match(r"^(static )?func ", l)]
        bounds = [0] + starts + [len(lines)]
        for a, b in zip(bounds, bounds[1:]):
            chunk = "\n".join(lines[a:b]).strip()
            if len(chunk) < 30:
                continue
            first = lines[a].strip() if a in starts else "(script header)"
            idents = set(word.findall(chunk))
            _insert_doc(db, "demo", f"demo:{rel}:{a+1}", f"{project}: {first}", f"{rel}:{a+1}",
                        " ".join(sorted(idents))[:4000], chunk[:12000])
            n += 1
        for ln, l in enumerate(lines, 1):
            s = l.strip()
            if s.startswith("#"):
                continue
            for w in set(word.findall(l)):
                if w in class_names:
                    usage_rows.append((w, rel, ln, s[:200]))
            for m in re.finditer(r"\.([a-z_][a-z0-9_]*)\(", l):
                usage_rows.append(("." + m.group(1), rel, ln, s[:200]))
    db.executemany("INSERT INTO usage VALUES(?,?,?,?)", usage_rows)
    # scene files: index node types used per scene (cheap, helps "example of X in a scene")
    for f in sorted(demos_root.rglob("*.tscn")):
        rel = _rel(f, demos_root)
        types = sorted(set(re.findall(r'\[node name="[^"]*" type="([A-Za-z0-9_]+)"', f.read_text(errors="replace"))))
        if types:
            _insert_doc(db, "demo", f"demo:{rel}", f"scene {rel}", rel, " ".join(types), "Node types: " + ", ".join(types))
            n += 1
    log(f"  demos: {n} chunks, {len(usage_rows)} usage rows")


# -------------------------------------------------------------------------- blog

def build_blog(db, site_root: Path, since_year: int, log):
    n = 0
    for f in sorted((site_root / "collections/_article").glob("*.md")):
        text = f.read_text(errors="replace")
        m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
        if not m:
            continue
        fm, body = m.group(1), m.group(2)
        title = (re.search(r'^title:\s*"?(.*?)"?\s*$', fm, re.M) or [None, f.stem])[1]
        date = (re.search(r"^date:\s*(\S+)", fm, re.M) or [None, ""])[1]
        if not date[:4].isdigit() or int(date[:4]) < since_year:
            continue
        parts = re.split(r"^(#{2,3} .*)$", body, flags=re.M)
        chunks = [("", parts[0])] + [(parts[i].lstrip("# ").strip(), parts[i + 1]) for i in range(1, len(parts) - 1, 2)]
        for idx, (h, b) in enumerate(chunks):
            b = re.sub(r"<[^>]+>", "", b).strip()
            if len(b) < 60:
                continue
            t = f"{date} {title}" + (f" › {h}" if h else "")
            idents = set(re.findall(r"\b[A-Z][A-Za-z0-9]+(?:2D|3D)?\b|\b[a-z]+_[a-z0-9_]+\b", b))
            _insert_doc(db, "blog", f"blog:{f.stem}#{idx}", t, f"collections/_article/{f.name}",
                        " ".join(sorted(idents))[:4000], b[:20000])
            n += 1
    log(f"  blog: {n} sections (since {since_year})")


# ------------------------------------------------------------------------- notes

def build_notes(db, notes_root: Path, log):
    n = 0
    for f in sorted(notes_root.rglob("*.md")):
        text = f.read_text()
        parts = re.split(r"^(## .*)$", text, flags=re.M)
        chunks = [(f.stem, parts[0])] + [(parts[i][3:].strip(), parts[i + 1]) for i in range(1, len(parts) - 1, 2)]
        for idx, (h, b) in enumerate(chunks):
            if len(b.strip()) < 20:
                continue
            idents = set(re.findall(r"\b[A-Z][A-Za-z0-9]+(?:2D|3D)?\b|\b[a-z]+_[a-z0-9_]+\b", b))
            _insert_doc(db, "note", f"note:{f.stem}#{idx}", f"{f.stem} › {h}", _rel(f, notes_root),
                        " ".join(sorted(idents)), b.strip())
            n += 1
    log(f"  notes: {n} sections")


# ------------------------------------------------------------------------- main

def build(out: Path | None = None, log=lambda s: print(s, file=sys.stderr)) -> Path:
    src = paths.SRC / "godot"
    sha = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True, text=True,
                         check=True).stdout.strip()
    out = out or paths.KB_ROOT / sha[:9] / "kb.sqlite"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    t0 = time.time()
    db = sqlite3.connect(tmp)
    db.executescript(SCHEMA)
    log(f"building {out} from godot {sha[:9]}")
    build_api(db, src, paths.SRC / "tags", log)
    build_renames(db, src, log)
    build_manual(db, paths.SRC / "godot-docs", log)
    classes = {r[0] for r in db.execute("SELECT name FROM class")}
    build_demos(db, paths.SRC / "godot-demo-projects", classes, log)
    build_blog(db, paths.SRC / "godot-website", 2023, log)
    build_notes(db, paths.NOTES, log)
    db.execute("INSERT INTO fts(fts) VALUES('rebuild')")
    heads = {}
    for name in ("godot", "godot-docs", "godot-demo-projects", "godot-website"):
        heads[name] = subprocess.run(["git", "-C", str(paths.SRC / name), "rev-parse", "HEAD"],
                                     capture_output=True, text=True).stdout.strip()
    db.executemany("INSERT INTO meta VALUES(?,?)", [
        ("engine_sha", sha), ("sources", json.dumps(heads)),
        ("built_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
        ("since_tags", json.dumps(since_tags(src)))])
    db.commit()
    db.execute("INSERT INTO fts(fts) VALUES('optimize')")
    db.commit()
    db.close()
    tmp.replace(out)
    for stale in (out.with_suffix(".vec.npy"), out.with_suffix(".ids.npy")):
        stale.unlink(missing_ok=True)  # doc ids changed; `gda kb embed` rebuilds them
    cur = paths.KB_ROOT / "current"
    cur.unlink(missing_ok=True)
    cur.symlink_to(out.parent.name)
    log(f"done in {time.time()-t0:.1f}s, {out.stat().st_size/1e6:.1f} MB")
    return out

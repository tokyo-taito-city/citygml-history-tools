"""境界ごとの段階のスナップショットを作る（区の公式リポの main に積む中身）。

  python3 official/tools/stages.py plan  <古い版> <新しい版>   # 段階の候補と件数（書き出しなし）
  python3 official/tools/stages.py build <古い版> <新しい版>   # 段階を順に作り、準備用リポ prep のブランチ stages/<古い版>_<新しい版> に積む
  python3 official/tools/stages.py texts <古い版> <新しい版>   # 段階の題名・本文・件数だけを求める（データは組み立てない。数分）

古い版の固定点（prep の fixed/<古い版>、公式とバイト一致）から始め、新しい版の内容を「建物の直下の属性のまとまり」と「差の種類」（kinds.py）ごとに、
新しい版の要素のバイト列のまま置き換えていく。最後の F で新しい版の固定点そのものにする。
- 建物の対応：pairs_<境界>.csv（ID 一致かつ形が整合、残りは相互最良 IoU≥0.5。作り方は diff_years.py）。表がない境界（2020-v1→v2）は buildingID の一致。
- 比べ方：要素名（名前空間は見ない）・属性（codeSpace・schemaLocation を除く）・前後の空白を除いたテキスト（数値の並びは区切りの空白を正規化）、
  子要素は順不同（F1〜F5 で許す差は差としない。strict.py と同じ考え方）。テクスチャの定義は参照する画像の中身（blob）も含めて比べる。
- 段階の順：ファイル冒頭 → 消滅 → gml:id → まとまり×差の種類ごとの置き換え（種類が1つの建物は種類ごと、複数重なる建物は「複合」）→ 新規 → F。
- 区内の建物だけ（main）。区外の建物はリリースブランチで足す。
"""
import csv
import hashlib
import json
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from lxml import etree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from merge3 import layout, split_appearance, split_top, tag_of  # noqa: E402
import kinds as K  # noqa: E402
import paths  # noqa: E402
import texts as T  # noqa: E402

BASE = Path(__file__).resolve().parent.parent
PREP = BASE / "prep"
PAIRS = paths.PAIRS   # 建物の対応の表
GML = "http://www.opengis.net/gml"
XLINK = "{http://www.w3.org/1999/xlink}href"
IGNORED = {"codeSpace", "schemaLocation"}
NUMS = re.compile(r"^[\s+\-0-9.eE]+$")
TARGET = re.compile(rb'<app:target(?: uri="#([^"]+)"|>#([^<]+)<)')
IMAGE = re.compile(rb"<app:imageURI>([^<]+)</app:imageURI>")
ROOT_TAG = re.compile(rb"<core:CityModel[^>]*>")
PAIR_FILE = {("2020-v2", "2022"): "pairs_2020_2022.csv", ("2023", "2024"): "pairs_2023_2024.csv",
             ("2024", "2025"): "pairs_2024_2025.csv"}
SOLID = {"lod2Solid", "lod3Solid", "lod4Solid", "boundedBy", "outerBuildingInstallation", "interiorRoom",
         "interiorBuildingInstallation", "lod2MultiSurface", "lod3MultiSurface", "lod4MultiSurface"}
GEN = {"stringAttribute", "intAttribute", "doubleAttribute", "measureAttribute", "dateAttribute", "uriAttribute",
       "genericAttributeSet"}
SOLID_KEY = "立体（LOD2〜4）とテクスチャ"
NAME = {"2020-v1": "2020年度（v1）", "2020-v2": "2020年度（v2）", "2022": "2022年度", "2023": "2023年度", "2024": "2024年度", "2025": "2025年度"}   # 読む人向けの版の名前


def git(*args, input=None):
    return subprocess.run(["git", "-C", str(PREP), *args], input=input, capture_output=True, check=True).stdout


def ln(el):
    return etree.QName(el).localname


# ---- 比べ方 ----

def canon(el):
    attrs = tuple(sorted((etree.QName(k).localname, v) for k, v in el.attrib.items() if etree.QName(k).localname not in IGNORED))
    t = (el.text or "").strip()
    if t and NUMS.match(t):
        t = " ".join(t.split())
    kids = tuple(sorted(canon(c) for c in el if isinstance(c.tag, str)))
    return (ln(el), attrs, t, kids)


def chash(el):
    """canon(el) と同じ同一視で、要素ごとに1回だけハッシュを計算する（子要素は順不同）。"""
    attrs = sorted((etree.QName(k).localname, v) for k, v in el.attrib.items() if etree.QName(k).localname not in IGNORED)
    t = (el.text or "").strip()
    if t and NUMS.match(t):
        t = " ".join(t.split())
    kids = sorted(chash(c) for c in el if isinstance(c.tag, str))
    return hashlib.sha1(repr((ln(el), attrs, t, kids)).encode()).hexdigest()


def digest(x):
    return hashlib.sha1(repr(x).encode()).hexdigest()


def group_key(el):
    """建物の直下の要素のまとまりの名前。i-UR 3.0→3.1 の改名（building*→bldg*）は同じまとまりとみなす。"""
    n = ln(el)
    if n in SOLID:
        return SOLID_KEY
    if n in GEN:
        return f"汎用属性「{el.get('name')}」"
    if n == "buildingDetails":            # i-UR 1.x（2020-v1）
        return "建物詳細"
    if n in ("extendedAttribute", "keyValuePairAttribute"):   # i-UR 1.x の extendedAttribute（KeyValuePair）・2.0〜3.0
        return "キーと値"
    m = re.fullmatch(r"(?:building|bldg)(\w+)Attribute", n)
    if m:
        kind = m.group(1)
        if kind == "DisasterRisk":
            inner = next((ln(c) for c in el if isinstance(c.tag, str)), "")
            return f"災害リスク：{re.sub(r'^Building', '', inner)}"
        if kind == "KeyValuePair":
            return "キーと値"   # キーのコードごとに分けない（2024→2025 で 100〜105 の6種がほぼ同じ建物で変わるため）
        return {"DataQuality": "品質属性", "Detail": "建物詳細", "ID": "建物ID属性",
                "RealEstateID": "不動産ID"}.get(kind, f"i-UR：{kind}")
    return n


# ---- 読み込み ----

class Member:
    """cityObjectMember 1つ。建物なら直下の要素を (まとまり, バイト列) の列に分けて持つ。"""

    def __init__(self, chunk, nl, ind, root_tag):
        self.raw = chunk
        el = etree.fromstring(root_tag + chunk + b"</core:CityModel>", etree.XMLParser(huge_tree=True))
        obj = el[0][0]
        self.building = ln(obj) == "Building"
        self.gml_id = obj.get(f"{{{GML}}}id")
        self.ids = {e.get(f"{{{GML}}}id") for e in obj.iter() if e.get(f"{{{GML}}}id")}
        if not self.building:
            p = obj.find("{*}parent")
            self.parent = p.get(XLINK, "").lstrip("#") if p is not None else ""
            self.bid, self.children = "", []
            return
        v = next((e.text.strip() for e in obj.iter("{*}buildingID") if e.text), "")
        if not v:
            v = next((e.findtext("{*}value", "").strip() for e in obj.iter("{*}stringAttribute") if e.get("name") in ("建物ID", "buildingID")), "")
        self.bid = v
        a = chunk.index(b"<bldg:Building")
        a = chunk.index(b">", a) + 1
        z = chunk.rindex(nl + ind * 2 + b"</bldg:Building>")
        self.start, self.end = chunk[:a], chunk[z:]
        body = chunk[a:z]
        starts = [m.start() for m in re.finditer(re.escape(nl + ind * 3) + rb"<(?!/)", body)]
        if (starts[:1] or [len(body)])[0] != 0 and body.strip():
            raise ValueError(f"{self.gml_id}：建物の直下の要素の区切りが想定外")
        parts = [body[x:y] for x, y in zip(starts, starts[1:] + [len(body)])]
        kids = [c for c in obj if isinstance(c.tag, str)]
        if len(kids) != len(parts):
            raise ValueError(f"{self.gml_id}：直下の要素の数が合わない {len(kids)} {len(parts)}")
        self.children = [(group_key(k), p, chash(k)) for k, p in zip(kids, parts)]

    def bytes(self):
        if not self.building:
            return self.raw
        return self.start + b"".join(p for _, p, _ in self.children) + self.end

    def groups(self):
        g = defaultdict(list)
        for k, _, d in self.children:
            g[k].append(d)
        return {k: sorted(v) for k, v in g.items()}


class Doc:
    """4次メッシュのファイル1つ。"""

    def __init__(self, name, raw, blobs):
        self.name = name
        self.nl, self.ind = layout(raw)
        self.head, chunks, self.tail = split_top(raw)
        self.root_tag = ROOT_TAG.search(self.head).group(0)
        tags = [tag_of(c) for c in chunks]
        self.bounded_by = chunks[0]
        app = next((c for c, t in zip(chunks, tags) if t == "app:appearanceMember"), None)
        self.after = bool(tags) and tags[-1] == "app:appearanceMember"
        if app is not None:
            self.app_prefix, sdms, self.app_suffix = split_appearance(app, self.nl, self.ind)
        else:
            self.app_prefix, sdms, self.app_suffix = None, [], None
        self.members = [Member(c, self.nl, self.ind, self.root_tag) for c, t in zip(chunks, tags) if t == "core:cityObjectMember"]
        owner = {i: m.gml_id for m in self.members for i in m.ids}
        self.sdms = []
        for s in sdms:
            ts = [(a or b).decode() for a, b in TARGET.findall(s)]
            own = next((owner[t] for t in ts if t in owner), None)
            imgs = [u.decode() for u in IMAGE.findall(s)]
            el = etree.fromstring(self.root_tag + s + b"</core:CityModel>", etree.XMLParser(huge_tree=True))
            d = digest((chash(el), tuple(blobs.get(f"udx/bldg/{u}", "") for u in imgs)))
            self.sdms.append([own, s, d, imgs])

    def bytes(self):
        app = []
        if self.sdms:
            app = [self.app_prefix] + [sd[1] for sd in self.sdms] + [self.app_suffix]
        mem = [m.bytes() for m in self.members]
        return b"".join([self.head, self.bounded_by] + (mem + app if self.after else app + mem) + [self.tail])


def reindent(chunk, src, dst):
    """chunk の改行・字下げの単位を src (nl, ind) から dst へ変える（2023-v3 の 53394633 と他のファイルの間）。"""
    if src == dst:
        return chunk
    (snl, sind), (dnl, dind) = src, dst
    lines = chunk.split(snl)
    out = []
    for i, line in enumerate(lines):
        if i == 0:
            out.append(line)
            continue
        n = 0
        while line.startswith(sind * (n + 1)):
            n += 1
        out.append(dind * n + line[len(sind) * n:])
    return dnl.join(out)


def load(branch):
    """固定点のブランチから (ファイル名→Doc, 画像のパス→blob) を読む。"""
    blobs, gmls = {}, []
    for line in git("ls-tree", "-r", branch, "--", "udx").decode().splitlines():
        meta, path = line.split("\t", 1)
        _, _, sha = meta.split()
        if path.endswith(".gml"):
            gmls.append((path, sha))
        else:
            blobs[path] = sha
    with ProcessPoolExecutor(max_workers=6) as ex:
        docs = dict(ex.map(_load_doc, [(Path(p).name, sha, blobs) for p, sha in gmls]))
    return docs, blobs


def _load_doc(args):
    name, sha, blobs = args
    return name, Doc(name, git("cat-file", "blob", sha), blobs)


def buildings(docs):
    out = {}
    for d in docs.values():
        for m in d.members:
            if m.building:
                out[m.gml_id] = (d, m)
    return out


def sdm_groups(docs):
    g = defaultdict(list)
    for d in docs.values():
        for s in d.sdms:
            g[s[0]].append(s[2])
    return {k: sorted(v) for k, v in g.items()}


def pairs(old, new, ob, nb):
    if (old, new) == ("2022", "2023"):   # 全面の作り直し：対応づけない（全削除→全追加）
        return {}
    f = PAIR_FILE.get((old, new))
    if f is None:
        by_bid = {m.bid: gid for gid, (_, m) in nb.items()}
        return {gid: by_bid[m.bid] for gid, (_, m) in ob.items() if m.bid in by_bid}
    p = {}
    with open(PAIRS / f, encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if r["old_gml_id"] in ob and r["new_gml_id"] in nb:
                p[r["old_gml_id"]] = r["new_gml_id"]
    return p


# ---- 段階の候補 ----

def plan(old, new):
    od, oblobs = load(f"fixed/{old}")
    nd, nblobs = load(f"fixed/{new}")
    ob, nb = buildings(od), buildings(nd)
    pr = pairs(old, new, ob, nb)
    osdm, nsdm = sdm_groups(od), sdm_groups(nd)
    stages = Counter()
    per = defaultdict(list)
    for o, n in pr.items():
        om, nm = ob[o][1], nb[n][1]
        if om.gml_id != nm.gml_id:
            per[("gml:id", "変更")].append(o)
        og, ng = om.groups(), nm.groups()
        og[SOLID_KEY] = og.get(SOLID_KEY, []) + osdm.get(o, [])
        ng[SOLID_KEY] = ng.get(SOLID_KEY, []) + nsdm.get(n, [])
        for k in set(og) | set(ng):
            a, b = og.get(k) or None, ng.get(k) or None
            if a == b:
                continue
            kind = "追加" if a is None else "削除" if b is None else "変更"
            per[(k, kind)].append(o)
    removed = [g for g in ob if g not in pr]
    added = [g for g in nb if g not in set(pr.values())]
    others = [m for d in nd.values() for m in d.members if not m.building]
    for k, v in per.items():
        stages[k] = len(v)
    moved = sum(1 for o, n in pr.items() if ob[o][0].name != nb[n][0].name)
    return {"old": old, "new": new, "pairs": len(pr), "removed": len(removed), "added": len(added),
            "added_other_members": len(others), "moved_between_files": moved,
            "groups": sorted(([k, kind, c] for (k, kind), c in stages.items()), key=lambda x: (x[0], x[1])),
            "head_changed": sum(1 for n, d in od.items() if n in nd and nd[n].head != d.head)}


# ---- 段階の生成 ----

ORDER = ["lod0RoofEdge", "lod1Solid", SOLID_KEY]   # 形を先に。その後はまとまりの名前の順


class Batch:
    """git cat-file --batch で blob を読む。"""

    def __init__(self):
        self.p = subprocess.Popen(["git", "-C", str(PREP), "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def read(self, sha):
        self.p.stdin.write(sha.encode() + b"\n")
        self.p.stdin.flush()
        head = self.p.stdout.readline().split()
        return self.p.stdout.read(int(head[2]) + 1)[:-1]


class Builder:
    def __init__(self, old, new, dry=False):
        self.dry, self.texts, self.stats = dry, [], []       # stats：文面の組み立てに渡した引数（dry のときだけ作る。render_texts.py が使う）。dry：データは組み立てず、段階の題名・本文・件数だけを求める（文面の確認と、文面だけの差し替え用）
        self.old, self.new = old, new
        self.name = f"{old}_{new}"
        self.work = BASE / "build" / f"work_{self.name}"
        self.branch = f"refs/heads/stages/{self.name}"
        self.index = PREP / ".git" / f"index-stages_{self.name}"
        self.docs, self.oblobs = load(f"fixed/{old}")
        self.nd, self.nblobs = load(f"fixed/{new}")
        self.ob, self.nb = buildings(self.docs), buildings(self.nd)
        self.pairs = pairs(old, new, self.ob, self.nb)       # 古い gml:id → 新しい gml:id
        self.cur = dict(self.pairs)                          # 古い gml:id → いまの gml:id（gml:id の段階で変わる）
        self.nsdm = defaultdict(list)
        for d in self.nd.values():
            for sd in d.sdms:
                self.nsdm[sd[0]].append((d, sd))
        for d in self.docs.values():
            for sd in d.sdms:
                sd.append("old")
        self.batch = Batch()
        self.clo, self.cln = K.codelists_for(old), K.codelists_for(new)
        self.n = 0
        self.dirty = set(self.docs)

    # -- 書き出しとコミット --
    def mesh_doc(self, new_name):
        """新しい版のファイル名に当たる、いまのファイル（なければ新しい版の冒頭で空のファイルを作る）。"""
        for d in self.docs.values():
            if d.name[:9] == new_name[:9]:
                return d
        nd = self.nd[new_name]
        d = Doc.__new__(Doc)
        d.name, d.nl, d.ind, d.head, d.tail, d.root_tag = new_name, nd.nl, nd.ind, nd.head, nd.tail, nd.root_tag
        d.bounded_by, d.after = nd.bounded_by, nd.after
        d.app_prefix, d.app_suffix, d.members, d.sdms = nd.app_prefix, nd.app_suffix, [], []
        self.docs[new_name] = d
        return d

    def write(self):
        bldg = self.work / "udx" / "bldg"
        for name in list(self.dirty):
            d = self.docs.get(name)
            if d is None or not d.members:
                (bldg / name).unlink(missing_ok=True)
                self.docs.pop(name, None)
            else:
                if d.sdms and d.app_prefix is None:
                    raise ValueError(f"{name}：テクスチャの定義の入れ物がない")
                (bldg / name).write_bytes(d.bytes())
        self.dirty = set()
        need = {}
        for d in self.docs.values():
            for sd in d.sdms:
                for u in sd[3]:
                    path = f"udx/bldg/{u}"
                    sha = (self.nblobs if sd[4] == "new" else self.oblobs).get(path)
                    if sha is None or need.setdefault(path, sha) != sha:
                        raise ValueError(f"{path}：画像の取り違え（同じパスに別の中身）または画像がない")
        for path in set(self.cur_blob) - set(need):
            (self.work / path).unlink()
            del self.cur_blob[path]
        for path, sha in sorted(need.items()):
            if self.cur_blob.get(path) != sha:
                f = self.work / path
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(self.batch.read(sha))
                self.cur_blob[path] = sha
        for p in sorted(bldg.glob("*_appearance"), reverse=True):
            if p.is_dir() and not any(p.rglob("*")):
                shutil.rmtree(p)

    def commit(self, msg, tree=None):
        env = {"GIT_INDEX_FILE": str(self.index)}
        run = lambda *a: subprocess.run(["git", "-C", str(PREP), *a], capture_output=True, check=True, env={**__import__("os").environ, **env}).stdout
        if tree is None:
            run(f"--work-tree={self.work}", "add", "-A", "--", "udx", "records")
            tree = run("write-tree").decode().strip()
        parent = subprocess.run(["git", "-C", str(PREP), "rev-parse", "-q", "--verify", self.branch], capture_output=True, text=True).stdout.strip()
        c = run("commit-tree", tree, *(["-p", parent] if parent else []), "-m", msg).decode().strip()
        run("update-ref", self.branch, c)
        print(f"{self.n:03d} {msg.splitlines()[0]}  {c[:10]}", flush=True)
        if self.n % 5 == 4:
            subprocess.run(["git", "-C", str(PREP), "repack", "-d", "-q"], check=False)   # ディスクの節約（ゆるいオブジェクトを差分で詰める。失敗しても段階には影響しないので止めない）
        return c

    def record(self, slug, title, desc, rows, counts, group=None, kind=None):
        d = self.work / "records" / self.name / f"{self.n:03d}_{slug}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "step.json").write_text(json.dumps({"boundary": f"{NAME[self.old]} → {NAME[self.new]}", "number": self.n, "title": title,
                                                 "group": group, "kind": kind, "description": desc, "counts": counts},
                                                ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        with open(d / "manifest.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["buildingID", "gml_id_old", "gml_id_new", "file", "action"])
            w.writerows(rows)

    def stage(self, slug, title, desc, rows, counts, group=None, kind=None, stat=None):
        if self.dry:
            self.n += 1
            self.texts.append({"number": self.n, "slug": slug, "title": title, "body": desc, "counts": counts, "group": group, "kind": kind, "rows": len(rows)})
            if stat is not None:
                self.stats.append({**stat, "number": self.n, "slug": slug, "counts": counts, "rows": len(rows)})
            print(f"{self.n:03d} {title}", flush=True)
            return
        self.n += 1
        self.write()
        self.record(slug, title, desc, rows, counts, group, kind)
        if desc.startswith("## "):
            body = f"{title}\n\n{desc}"
        else:
            body = f"{title}\n\n{desc}\n\n" + "\n".join(f"- {k}: {v:,}" for k, v in counts.items())
        self.commit(body)

    # -- 操作 --
    def find(self, old_gid):
        d, m = self.loc[old_gid]
        return d, m

    def replace_group(self, d, cm, nm, nd, key):
        kids = [c for c in nm.children if c[0] == key]
        conv = [(k, reindent(p, (nd.nl, nd.ind), (d.nl, d.ind)), g) for k, p, g in kids]
        idx = [i for i, c in enumerate(cm.children) if c[0] == key]
        if idx:
            pos = idx[0]
        else:
            first = next((i for i, c in enumerate(nm.children) if c[0] == key), len(nm.children))
            before = {c[0] for c in nm.children[:first]}
            pos = max([i + 1 for i, c in enumerate(cm.children) if c[0] in before], default=0)
        rest = [c for c in cm.children if c[0] != key]
        pos -= sum(1 for i in idx if i < pos)
        cm.children = rest[:pos] + conv + rest[pos:]
        if key == SOLID_KEY:
            d.sdms = [sd for sd in d.sdms if sd[0] != cm.gml_id]
            for ndoc, sd in self.nsdm.get(nm.gml_id, []):
                d.sdms.append([cm.gml_id, reindent(sd[1], (ndoc.nl, ndoc.ind), (d.nl, d.ind)), sd[2], sd[3], "new"])
            if d.sdms and d.app_prefix is None:
                tmpl = next(x for x in self.nd.values() if x.app_prefix is not None)
                d.app_prefix = reindent(tmpl.app_prefix, (tmpl.nl, tmpl.ind), (d.nl, d.ind))
                d.app_suffix = reindent(tmpl.app_suffix, (tmpl.nl, tmpl.ind), (d.nl, d.ind))
        self.dirty.add(d.name)

    def run(self):
        if not self.dry:
            self._prepare()
        self.dirty = set()
        self.loc = {gid: (d, m) for gid, (d, m) in self.ob.items()}
        self._stages()

    def _prepare(self):
        if self.work.exists():
            shutil.rmtree(self.work)
        self.work.mkdir(parents=True)
        tar = subprocess.run(["git", "-C", str(PREP), "archive", f"fixed/{self.old}", "udx"], capture_output=True, check=True).stdout
        subprocess.run(["tar", "-x", "-C", str(self.work)], input=tar, check=True)
        self.cur_blob = {k: v for k, v in self.oblobs.items()}
        self.index.unlink(missing_ok=True)
        subprocess.run(["git", "-C", str(PREP), "update-ref", "-d", self.branch], check=False)
        self.commit(f"起点：{self.old} の固定点（公式とバイト一致）", tree=git("rev-parse", f"fixed/{self.old}^{{tree}}").decode().strip())

    def _stages(self):
        # ファイル名（2020-v1 → v2）
        ren = {n: n[:9] + next(iter(self.nd))[9:] for n in self.docs if n[9:] != next(iter(self.nd))[9:]}
        if ren:
            for a, b in ren.items():
                if not self.dry:
                    (self.work / "udx" / "bldg" / a).rename(self.work / "udx" / "bldg" / b)
                self.docs[b] = self.docs.pop(a)
                self.docs[b].name = b
            ft, fb = T.fixed("filename", self.old, self.new, len(ren), detail=f"名称の末尾を「{next(iter(ren))[9:]}」から「{next(iter(self.nd))[9:]}」に変更します。")
            self.stage("filename", ft, fb, [["", "", "", f"{a} → {b}", "名前の変更"] for a, b in sorted(ren.items())], {"ファイル": len(ren)},
                       stat={"type": "fixed", "kind": "filename", "n": len(ren), "detail": f"名称の末尾を「{next(iter(ren))[9:]}」から「{next(iter(self.nd))[9:]}」に変更します。"})

        # ファイル冒頭
        rows = []
        for d in self.docs.values():
            nd = self.nd.get(d.name) or next(x for x in self.nd.values() if x.name[:8] == d.name[:8])
            h = nd.head.replace(nd.nl, d.nl) if nd.nl != d.nl else nd.head
            if d.head != h:
                d.head = h
                self.dirty.add(d.name)
                rows.append(["", "", "", d.name, "冒頭の置き換え"])
        if rows:
            ft, fb = T.fixed("head", self.old, self.new, len(rows))
            self.stage("head", ft, fb, rows, {"ファイル": len(rows)}, stat={"type": "fixed", "kind": "head", "n": len(rows), "detail": ""})

        # 消滅
        rows = []
        gone = [g for g in self.ob if g not in self.pairs]
        for g in gone:
            d, m = self.loc.pop(g)
            d.members.remove(m)
            d.sdms = [sd for sd in d.sdms if sd[0] != m.gml_id]
            d.members = [x for x in d.members if x.building or x.parent not in m.ids]
            self.dirty.add(d.name)
            rows.append([m.bid, g, "", d.name, "消滅"])
        if rows:
            ft, fb = T.fixed("removed", self.old, self.new, len(rows))
            self.stage("removed", ft, fb, rows, {"建物": len(rows)}, stat={"type": "fixed", "kind": "removed", "n": len(rows), "detail": ""})

        # gml:id
        rows = []
        for o, n in self.pairs.items():
            d, m = self.loc[o]
            if m.gml_id != n:
                old_id = m.gml_id
                m.start = m.start.replace(f'gml:id="{old_id}"'.encode(), f'gml:id="{n}"'.encode(), 1)
                for sd in d.sdms:
                    if sd[0] == old_id:
                        sd[0] = n
                m.gml_id = n
                self.dirty.add(d.name)
                rows.append([m.bid, o, n, d.name, "gml:id の変更"])
        if rows:
            ft, fb = T.fixed("gml-id", self.old, self.new, len(rows))
            self.stage("gml-id", ft, fb, rows, {"建物": len(rows)}, stat={"type": "fixed", "kind": "gml-id", "n": len(rows), "detail": ""})

        # まとまりごと
        nsdm_d = {k: sorted(x[1][2] for x in v) for k, v in self.nsdm.items()}
        def cur_groups(d, m):
            g = m.groups()
            g[SOLID_KEY] = sorted((g.get(SOLID_KEY, []) or []) + [sd[2] for sd in d.sdms if sd[0] == m.gml_id]) or None
            if g[SOLID_KEY] is None:
                del g[SOLID_KEY]
            return g
        def new_groups(nm):
            g = nm.groups()
            s2 = sorted(g.get(SOLID_KEY, []) + nsdm_d.get(nm.gml_id, []))
            if s2:
                g[SOLID_KEY] = s2
            return g
        diffs = defaultdict(list)
        for o, n in self.pairs.items():
            d, m = self.loc[o]
            nd, nm = self.nb[n]
            cg, ng = cur_groups(d, m), new_groups(nm)
            for k in set(cg) | set(ng):
                if cg.get(k) != ng.get(k):
                    kinds, ex = K.classify(k, d, m, nd, nm, sorted(sd[2] for sd in d.sdms if sd[0] == m.gml_id),
                                           nsdm_d.get(nm.gml_id, []), self.clo, self.cln)
                    code, label = K.signature(kinds)
                    diffs[k].append((o, code, label, K.combo(kinds), ex))
        keys = sorted(diffs, key=lambda k: (ORDER.index(k) if k in ORDER else len(ORDER), k))
        codes = K.ORDER + ["MIXED"]
        for k in keys:
            # 同じ属性のほかの区分（本文の「対象件数」の表に載せる）
            sib = Counter()
            for _, code, label, cmb, _ in diffs[k]:
                sib[code] += 1
            names = {}
            for _, code, label, cmb, _ in diffs[k]:
                names.setdefault(code, set()).add(cmb)
            siblings = [(c, (next(iter(names[c])) if c == "MIXED" and len(names[c]) == 1 else ("複合" if c == "MIXED" else K.LABEL[c])), sib[c]) for c in codes if sib[c]]
            for code in codes:
                items = [x for x in diffs[k] if x[1] == code]
                if not items:
                    continue
                rows, examples, trans, metrics = [], [], Counter(), {"dz": [], "dxy": [], "n": []}
                for o, _, label, cmb, ex in items:
                    d, m = self.loc[o]
                    nd, nm = self.nb[self.pairs[o]]
                    self.replace_group(d, m, nm, nd, k)
                    rows.append([m.bid, o, self.pairs[o], d.name, cmb])
                    changes = [e for _, e in ex.get("_all", [])] or [e for kk, e in ex.items() if not kk.startswith("_") and e]
                    for e in set(changes):
                        trans[e] += 1
                    if len(examples) < 3 and changes:
                        examples.append((m.bid, changes[:4]))
                    for name, v in (ex.get("_metric") or {}).items():
                        metrics[name].append(v)
                label = items[0][2]
                breakdown = Counter(r[4] for r in rows).most_common()
                title = T.title(k, code, label, breakdown)
                shown = breakdown[:12] + ([("その他の組", sum(v for _, v in breakdown[12:]))] if len(breakdown) > 12 else [])
                body = T.body(self.old, self.new, k, code, label, len(rows), shown, examples, trans.most_common(8), metrics, siblings)
                self.stage(slugify(k, code), title, body, rows, {"建物": len(rows), **{f"内訳：{c}": v for c, v in breakdown}}, group=k, kind=code,
                           stat={"type": "body", "group": k, "kind": code, "label": label, "n": len(rows), "breakdown_full": [list(x) for x in breakdown],
                                 "shown": [list(x) for x in shown], "examples": [[bid, list(ch)] for bid, ch in examples],
                                 "trans": [list(x) for x in trans.most_common(8)], "metrics": {kk: list(vv) for kk, vv in metrics.items()},
                                 "siblings": [list(x) for x in siblings]})

        # 新規
        rows = []
        paired_new = set(self.pairs.values())
        for nd in self.nd.values():
            for nm in nd.members:
                if (nm.building and nm.gml_id in paired_new):
                    continue
                d = self.mesh_doc(nd.name)
                x = Member.__new__(Member)
                x.__dict__.update(nm.__dict__)
                if nm.building:
                    x.start = reindent(nm.start, (nd.nl, nd.ind), (d.nl, d.ind))
                    x.end = reindent(nm.end, (nd.nl, nd.ind), (d.nl, d.ind))
                    x.children = [(k, reindent(p, (nd.nl, nd.ind), (d.nl, d.ind)), g) for k, p, g in nm.children]
                    for ndoc, sd in self.nsdm.get(nm.gml_id, []):
                        d.sdms.append([nm.gml_id, reindent(sd[1], (ndoc.nl, ndoc.ind), (d.nl, d.ind)), sd[2], sd[3], "new"])
                    if d.sdms and d.app_prefix is None:
                        d.app_prefix = reindent(nd.app_prefix, (nd.nl, nd.ind), (d.nl, d.ind)) if nd.app_prefix else None
                        d.app_suffix = reindent(nd.app_suffix, (nd.nl, nd.ind), (d.nl, d.ind)) if nd.app_suffix else None
                else:
                    x.raw = reindent(nm.raw, (nd.nl, nd.ind), (d.nl, d.ind))
                d.members.append(x)
                self.dirty.add(d.name)
                rows.append([nm.bid, "", nm.gml_id, d.name, "新規" if nm.building else "新規（建物以外の地物）"])
        if rows:
            ft, fb = T.fixed("added", self.old, self.new, len(rows))
            self.stage("added", ft, fb, rows, dict(Counter(r[4] for r in rows)), stat={"type": "fixed", "kind": "added", "n": len(rows), "detail": ""})

        # F の前の検査と F
        moved = sum(1 for o, n in self.pairs.items() if self.loc[o][0].name != self.nb[n][0].name)
        if self.dry:      # 検査は行わない（データを組み立てていないため）。差は、既にある段階の記録の値（0）を前提とする
            ftitle, fdesc = T.finish(self.old, self.new, 0, moved)
            self.stage("F", ftitle, fdesc, [], {"F の前の検査の差": 0, "別のファイルへ移る建物": moved},
                       stat={"type": "finish", "differences": 0, "moved": moved})
            return
        self.write()
        chk = self.check()
        self.n += 1
        ftitle, fdesc = T.finish(self.old, self.new, chk["differences"], moved)
        self.record("F", ftitle, fdesc,
                    [], {"F の前の検査の差": chk["differences"], "別のファイルへ移る建物": moved})
        (self.work / "records" / self.name / f"{self.n:03d}_F" / "check_before_F.json").write_text(json.dumps(chk, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        if chk["differences"]:
            raise SystemExit(f"F の前の検査で差 {chk['differences']}：{json.dumps(chk, ensure_ascii=False)[:2000]}")
        env = {**__import__("os").environ, "GIT_INDEX_FILE": str(self.index)}
        subprocess.run(["git", "-C", str(PREP), "read-tree", f"fixed/{self.new}"], check=True, env=env)
        subprocess.run(["git", "-C", str(PREP), f"--work-tree={self.work}", "add", "-A", "--", "records"], check=True, env=env)
        tree = subprocess.run(["git", "-C", str(PREP), "write-tree"], capture_output=True, text=True, check=True, env=env).stdout.strip()
        self.commit(f"{ftitle}\n\n{fdesc}", tree=tree)
        shutil.rmtree(self.work)

    def check(self):
        """書き出したファイルを読み直し、新しい版と比べる（F の前の検査）。"""
        bldg = self.work / "udx" / "bldg"
        files = sorted(p for p in bldg.rglob("*") if p.is_file() and not p.name.endswith(".gml"))
        blobs = {}
        if files:      # 画像のハッシュは、1つのプロセスでまとめて求める（1枚ずつ起動すると、数万枚で数十分かかる）
            out = subprocess.run(["git", "hash-object", "--no-filters", "--stdin-paths"], input="\n".join(str(p) for p in files) + "\n",
                                 capture_output=True, text=True, check=True).stdout.split()
            blobs = {p.relative_to(self.work).as_posix(): h for p, h in zip(files, out)}
        docs = {p.name: Doc(p.name, p.read_bytes(), blobs) for p in sorted(bldg.glob("*.gml"))}
        cb, nb = buildings(docs), self.nb
        cs, ns = sdm_groups(docs), sdm_groups(self.nd)
        diff = Counter()
        examples = []
        for g in set(cb) | set(nb):
            if g not in cb or g not in nb:
                diff["建物の有無"] += 1
                examples.append(g)
                continue
            a, b = cb[g][1].groups(), nb[g][1].groups()
            for k in set(a) | set(b):
                if a.get(k) != b.get(k):
                    diff[k] += 1
                    examples.append(f"{g} {k}")
            if cs.get(g) != ns.get(g):
                diff["テクスチャの定義"] += 1
                examples.append(f"{g} テクスチャ")
        co = sorted(digest(m.raw) for d in docs.values() for m in d.members if not m.building)
        no = sorted(digest(m.raw) for d in self.nd.values() for m in d.members if not m.building)
        if co != no:
            diff["建物以外の地物"] += 1
        if blobs != {k: v for k, v in self.nblobs.items()}:
            diff["画像"] += len(set(blobs.items()) ^ set(self.nblobs.items()))
        return {"differences": sum(diff.values()), "by_kind": dict(diff), "examples": examples[:20],
                "buildings": len(cb), "allowed": "並び順・空白・改行、名前空間の版、参照パス、バイト表現の違いと、4次メッシュのファイル間の配置・範囲は差としない"}


def slugify(k, code):
    h = hashlib.sha1(k.encode()).hexdigest()[:6]
    base = re.sub(r"[^A-Za-z0-9]+", "-", k).strip("-") or "group"
    return f"{base}-{h}-{code.lower()}"


def main():
    if len(sys.argv) != 4 or sys.argv[1] not in ("plan", "build", "texts"):
        sys.exit(__doc__)
    cmd, old, new = sys.argv[1:]
    if cmd == "plan":
        r = plan(old, new)
        out = BASE / "build" / f"plan_{old}_{new}.json"
        out.write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(json.dumps({k: v for k, v in r.items() if k != "groups"}, ensure_ascii=False))
        for k, kind, c in r["groups"]:
            print(f"  {k}\t{kind}\t{c}")
    elif cmd == "texts":      # 文面だけを作る：build/texts_<古い版>_<新しい版>.json
        b = Builder(old, new, dry=True)
        b.run()
        out = BASE / "build" / f"texts_{old}_{new}.json"
        out.write_text(json.dumps(b.texts, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        st = BASE / "build" / f"stats_{old}_{new}.json"      # 文面の組み立てに渡した引数（render_texts.py が使う）
        st.write_text(json.dumps(b.stats, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"{out}：{len(b.texts)} 段階")
    else:
        Builder(old, new).run()


if __name__ == "__main__":
    main()

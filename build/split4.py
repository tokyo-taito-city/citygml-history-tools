"""公式の3次メッシュの建物 GML を4次メッシュのファイルに分ける（建物・テクスチャの定義はバイト列のまま移す）。

  python3 official/tools/split4.py <公式の udx/bldg> <出力 main> <出力 release>

main：台東区の建物（buildingID が 13106-。2020-v1 は汎用属性「建物ID」）と、そのテクスチャの定義・画像。
release：公式のとおり全建物（区外を含む）と、3次メッシュへ戻す台帳 release/ledger/<3次メッシュ>.json。
台帳の書式と組み立ては merge3.py。書き出した後、release から merge3.py で組み立てて公式とバイト一致することを確かめる。

4次メッシュへの振り分け（第2層計画 D-16 と同じ）：公式の3次メッシュの振り分けはそのまま、その中を平面形（LOD1 の最下面、
なければ LOD0）の重心で4つに分ける（1 南西、2 南東、3 北西、4 北東。3次メッシュの外の重心は最も近い4次メッシュ）。
テクスチャの定義を共有する建物と、階のグループ（grp:CityObjectGroup）とその親の建物は、ひとまとまりとして同じファイルに置く
（まとまりの中で公式の並びが最初の建物の重心で決める）。区内と区外にまたがるまとまりがあれば止める。
4次メッシュのファイルの gml:boundedBy は、中の地物の座標の最小・最大（元の文字列のまま）。
画像は公式のファイルへのハードリンク（ディスクの節約）。どのテクスチャの定義からも参照されない画像は release だけに置く。
"""
import hashlib
import json
import os
import re
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from lxml import etree
from shapely.geometry import Polygon
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).resolve().parent))
from merge3 import assemble, layout, split_appearance, split_top, tag_of  # noqa: E402

GML = "http://www.opengis.net/gml"
CITY = "13106-"
LIMIT = 100 * 1024 * 1024
TARGET = re.compile(rb'<app:target(?: uri="#([^"]+)"|>#([^<]+)<)')
IMAGE = re.compile(rb"<app:imageURI>([^<]+)</app:imageURI>")
ROOT_TAG = re.compile(rb"<core:CityModel[^>]*>")
CORNER = re.compile(rb"(<gml:(lowerCorner|upperCorner)>)([^<]*)(</gml:\2>)")


def mesh4(mesh3, lat, lon):
    p, u, q, v, r, w = int(mesh3[:2]), int(mesh3[2:4]), int(mesh3[4]), int(mesh3[5]), int(mesh3[6]), int(mesh3[7])
    fy = (lat - (p / 1.5 + q * (5 / 60) + r * (30 / 3600))) / (30 / 3600)
    fx = (lon - (100 + u + v * (7.5 / 60) + w * (45 / 3600))) / (45 / 3600)
    i, j = (1 if min(max(fy, 0), 1) >= 0.5 else 0), (1 if min(max(fx, 0), 1) >= 0.5 else 0)
    return str(i * 2 + j + 1)


def rings(el):
    for pl in el.iter(f"{{{GML}}}posList"):
        v = [float(x) for x in pl.text.split()]
        yield [(v[i], v[i + 1], v[i + 2]) for i in range(0, len(v) - 2, 3)]


def centroid(b):
    """平面形（LOD1 の最下面、なければ LOD0）の重心 (緯度, 経度)。diff_years.footprint() と同じ定義。"""
    faces = []
    for s in b.iter("{*}lod1Solid"):
        for r in rings(s):
            zs = [p[2] for p in r]
            if max(zs) - min(zs) < 0.01:
                faces.append((min(zs), r))
    if faces:
        zmin = min(z for z, _ in faces)
        rs = [r for z, r in faces if z - zmin < 0.05]
    else:
        rs = [r for e in b.iter("{*}lod0FootPrint", "{*}lod0RoofEdge") for r in rings(e)]
    polys = []
    for r in rs:
        if len(r) >= 3:
            p = Polygon([(lon, lat) for lat, lon, _ in r])
            polys.append(p if p.is_valid else p.buffer(0))
    c = unary_union([p for p in polys if not p.is_empty]).centroid
    return c.y, c.x


def envelope(boundedby, members, root_tag):
    """boundedBy の lowerCorner・upperCorner を members の座標の最小・最大（元の文字列）にする。"""
    lo, hi = None, None
    for c in members:
        el = etree.fromstring(root_tag + c + b"</core:CityModel>", etree.XMLParser(huge_tree=True))
        for e in el.iter(f"{{{GML}}}posList", f"{{{GML}}}pos"):
            t = e.text.split()
            dim = 3
            for k in range(0, len(t), dim):
                pt = t[k:k + dim]
                if lo is None:
                    lo, hi = [(float(x), x) for x in pt], [(float(x), x) for x in pt]
                    continue
                for i, x in enumerate(pt):
                    f = float(x)
                    if f < lo[i][0]:
                        lo[i] = (f, x)
                    if f > hi[i][0]:
                        hi[i] = (f, x)
    new = {b"lowerCorner": " ".join(x for _, x in lo).encode(), b"upperCorner": " ".join(x for _, x in hi).encode()}
    return CORNER.sub(lambda m: m.group(1) + new[m.group(2)] + m.group(4), boundedby)


def building_id(b):
    """buildingID（uro:buildingID。2020-v1 は汎用属性「建物ID」）。"""
    v = next((e.text.strip() for e in b.iter("{*}buildingID") if e.text), "")
    if not v:
        v = next((e.findtext("{*}value", "").strip() for e in b.iter("{*}stringAttribute") if e.get("name") in ("建物ID", "buildingID")), "")
    return v


class Find:
    def __init__(self, n):
        self.p = list(range(n))

    def __call__(self, i):
        while self.p[i] != i:
            self.p[i] = self.p[self.p[i]]
            i = self.p[i]
        return i

    def union(self, a, b):
        a, b = self(a), self(b)
        if a != b:
            self.p[max(a, b)] = min(a, b)


def split_file(args):
    src, out_main, out_rel = args
    src, out_main, out_rel = Path(src), Path(out_main), Path(out_rel)
    raw = src.read_bytes()
    m3, suffix = src.name[:8], src.name[8:]
    head, chunks, tail = split_top(raw)
    root_tag = ROOT_TAG.search(head).group(0)
    tags = [tag_of(c) for c in chunks]
    order = "".join({"gml:boundedBy": "B", "app:appearanceMember": "A", "core:cityObjectMember": "M"}[t] for t in tags)
    if not re.fullmatch(r"BA?M+|BM+A", order):
        raise ValueError(f"{src.name}：ルート直下の並びが想定外 {order[:20]}")
    nl, ind = layout(raw)
    after = order.endswith("A")
    bounded_by = chunks[0]
    app = next((c for c, t in zip(chunks, tags) if t == "app:appearanceMember"), None)
    members = [c for c, t in zip(chunks, tags) if t == "core:cityObjectMember"]
    prefix, sdms, app_suffix = split_appearance(app, nl, ind) if app is not None else (None, [], None)

    owner, side, cen, bid_of, parent_of = {}, [], [], [], {}
    for k, c in enumerate(members):
        el = etree.fromstring(root_tag + c + b"</core:CityModel>", etree.XMLParser(huge_tree=True))
        obj = el[0][0]
        for e in obj.iter():
            i = e.get(f"{{{GML}}}id")
            if i:
                owner[i] = k
        if etree.QName(obj).localname == "Building":
            bid = building_id(obj)
            bid_of.append(bid)
            side.append("in" if bid.startswith(CITY) else "out")
            cen.append(centroid(obj))
        else:
            parent = obj.find("{http://www.opengis.net/citygml/cityobjectgroup/2.0}parent")
            href = parent.get("{http://www.w3.org/1999/xlink}href", "").lstrip("#") if parent is not None else ""
            parent_of[k] = href
            bid_of.append("")
            side.append(None)
            cen.append(None)

    uf = Find(len(members))
    for k, href in parent_of.items():
        if href not in owner:
            raise ValueError(f"{src.name}：グループの親がファイル内にない {href}")
        uf.union(k, owner[href])
    sdm_owner, dangling = [], 0
    for s in sdms:
        ts = [(a or b).decode() for a, b in TARGET.findall(s)]
        ks = sorted({owner[t] for t in ts if t in owner})
        dangling += sum(1 for t in ts if t not in owner)
        if not ks:
            raise ValueError(f"{src.name}：参照先の建物がファイル内にないテクスチャの定義")
        for k in ks[1:]:
            uf.union(ks[0], k)
        sdm_owner.append(ks[0])

    rep_side, rep_code = {}, {}
    for k in range(len(members)):
        r = uf(k)
        if side[k] is not None:
            if rep_side.setdefault(r, side[k]) != side[k]:
                raise ValueError(f"{src.name}：区内と区外にまたがるまとまり（{bid_of[r]}）")
        if r not in rep_code:
            lat, lon = cen[r]
            rep_code[r] = mesh4(m3, lat, lon)
    m_code = [rep_code[uf(k)] for k in range(len(members))]
    m_side = [rep_side[uf(k)] for k in range(len(members))]
    s_code = [m_code[k] for k in sdm_owner]
    s_side = [m_side[k] for k in sdm_owner]

    stats = Counter()
    for k in range(len(members)):
        if uf(k) != k:
            stats["まとめて置いた地物"] += 1
    stats["参照先のない target"] = dangling
    files = {}
    for variant, out, keep in (("main", out_main, {"in"}), ("release", out_rel, {"in", "out"})):
        dst = out / "udx" / "bldg"
        dst.mkdir(parents=True, exist_ok=True)
        for d in "1234":
            ms = [c for c, cd, sd in zip(members, m_code, m_side) if cd == d and sd in keep]
            if not ms:
                continue
            ss = [c for c, cd, sd in zip(sdms, s_code, s_side) if cd == d and sd in keep]
            a = [prefix] + ss + [app_suffix] if ss else []
            body = [head, envelope(bounded_by, ms, root_tag)] + (ms + a if after else a + ms) + [tail]
            data = b"".join(body)
            if len(data) > LIMIT:
                raise ValueError(f"{m3}{d}{suffix}：100MiB を超える（{len(data):,}）")
            (dst / f"{m3}{d}{suffix}").write_bytes(data)
            files[f"{variant}/{m3}{d}{suffix}"] = (len(ms), len(ss), len(data))

    ledger = {
        "mesh3": m3, "suffix": suffix, "source": src.name, "sha256": hashlib.sha256(raw).hexdigest(),
        "head": head.decode("utf-8"), "bounded_by": bounded_by.decode("utf-8"),
        "app_prefix": prefix.decode("utf-8") if prefix is not None else None,
        "app_suffix": app_suffix.decode("utf-8") if app_suffix is not None else None,
        "app_after_members": after,
        "members": "".join(m_code), "sdms": "".join(s_code), "tail": tail.decode("utf-8"),
    }
    lp = out_rel / "release" / "ledger" / f"{m3}.json"
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(json.dumps(ledger, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    back = assemble(json.loads(lp.read_text(encoding="utf-8")), out_rel / "udx" / "bldg")
    if back != raw:
        raise ValueError(f"{src.name}：組み立てると公式と一致しない")

    images = {}
    for s, sd in zip(sdms, s_side):
        for u in IMAGE.findall(s):
            images.setdefault(u.decode(), set()).add(sd)
    stats.update({"建物（区内）": m_side.count("in") - sum(1 for k in parent_of if m_side[k] == "in"),
                  "建物（区外）": m_side.count("out") - sum(1 for k in parent_of if m_side[k] == "out"),
                  "建物以外の地物": len(parent_of), "テクスチャの定義（区内）": s_side.count("in"),
                  "テクスチャの定義（区外）": s_side.count("out")})
    return src.name, files, {k: sorted(v) for k, v in images.items()}, dict(stats)


def link(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        os.link(src, dst)


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    src, out_main, out_rel = (Path(a) for a in sys.argv[1:])
    gmls = sorted(src.glob("*.gml"))
    report = {"source": str(src), "files": {}, "stats": {}, "images": Counter()}
    referenced = {}
    with ProcessPoolExecutor(max_workers=4) as ex:
        for name, files, images, stats in ex.map(split_file, [(g, out_main, out_rel) for g in gmls]):
            report["files"].update(files)
            report["stats"][name] = stats
            for u, sides in images.items():
                if len(sides) > 1:
                    raise ValueError(f"{u}：区内と区外の両方から参照される画像")
                referenced[u] = sides[0]
            print(name, stats, flush=True)
    for d in sorted(p for p in src.iterdir() if p.is_dir()):
        for f in sorted(d.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(src).as_posix()
            sd = referenced.get(rel)
            report["images"][f"{sd or '参照なし'}"] += 1
            link(f, out_rel / "udx" / "bldg" / rel)
            if sd == "in":
                link(f, out_main / "udx" / "bldg" / rel)
    missing = [u for u in referenced if not (src / u).is_file()]
    report["images"]["参照先の画像がない"] = len(missing)
    report["images"] = dict(report["images"])
    print(json.dumps({k: report[k] for k in ("images",)}, ensure_ascii=False))
    return report


if __name__ == "__main__":
    r = main()
    Path(sys.argv[3], "split4_report.json").write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

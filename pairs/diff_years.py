"""台東区 PLATEAU 建物 CityGML の年度間差分（原本のみを入力とする）。

対象: ../<year>/<配布名>/udx/bldg/*.gml のうち uro:buildingID が 13106- で始まる建物。
i-UR の版（2.0/3.0/3.1/3.2）で名前空間が変わるため、要素はローカル名で扱う。

照合（隣接年度ごと）:
  1. uro:buildingID が一致し、フットプリントが整合（IoU>=0.5 かつ重心距離<=2m）→ "id"
     一致するが整合しない → "id_inconsistent"（ID 再利用の疑い。照合からは外す）
  2. 残りをフットプリントの相互最良 IoU>=0.5 で照合 → "geom"（ID 変更）
  3. 残りは消滅（removed）/新規（added）

出力: ../diff/ に summary.md、pairs_<y1>_<y2>.csv、attr_changes_<y1>_<y2>.csv、inventory_<year>.csv
"""
import csv
import hashlib
import math
import pickle
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from lxml import etree
from shapely import STRtree, wkb
from shapely.geometry import Polygon
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "diff"
YEARS = ["2020", "2022", "2023", "2024", "2025"]
CITY = "13106-"
LAT0 = math.radians(35.715)
MX, MY = 111320.0 * math.cos(LAT0), 110574.0  # 度→m（局所平面近似）

SKIP = {"boundedBy", "appearance", "outerBuildingInstallation", "interiorBuildingInstallation",
        "interiorRoom", "consistsOfBuildingPart"}


def ln(el):
    return etree.QName(el).localname


def ns(el):
    return etree.QName(el).namespace or ""


def norm(v):
    v = " ".join(v.split())
    try:
        f = float(v)
        return repr(f) if not f.is_integer() else str(int(f))
    except ValueError:
        return v


def collect_attrs(b):
    """建物直下のテーマ属性を ({キー: 値}, {キー: コードリスト名}) に平坦化する（幾何・表面・付属物は除く）。"""
    acc = defaultdict(list)
    cs = {}

    def walk(el, cls):
        for c in el:
            if not isinstance(c.tag, str):
                continue
            name = ln(c)
            if name.startswith("lod") or name in SKIP:
                continue
            if name == "KeyValuePairAttribute":
                k = next((x.text for x in c if ln(x) == "key"), None)
                cv = next((x for x in c if ln(x) == "codeValue"), None)
                v = cv.text if cv is not None else None
                if k:
                    acc[f"kvp:{k.strip()}"].append(norm(v or ""))
                    if cv is not None and cv.get("codeSpace"):
                        cs[f"kvp:{k.strip()}"] = cv.get("codeSpace").rsplit("/", 1)[-1]
                continue
            if name.endswith("Attribute") and "generics" in ns(c) and c.get("name"):
                v = next((x.text for x in c if ln(x) == "value"), None)
                acc[f"gen:{c.get('name')}"].append(norm(v or ""))
                continue
            if name == "address":
                txt = "".join(t.strip() for t in c.itertext() if t.strip())  # xAL の要素分割差は無視
                acc["address"].append(txt)
                continue
            kids = [x for x in c if isinstance(x.tag, str)]
            if kids:
                walk(c, name if name[:1].isupper() else cls)
            elif c.text and c.text.strip():
                key = f"{cls}.{name}" if "uro" in ns(c) else f"bldg.{name}"
                acc[key].append(norm(c.text))
                if c.get("codeSpace"):
                    cs[key] = c.get("codeSpace").rsplit("/", 1)[-1]

    walk(b, "Building")
    return {k: "|".join(sorted(v)) for k, v in acc.items()}, cs


def rings(el):
    for pl in el.iter("{*}posList"):
        nums = [float(x) for x in pl.text.split()]
        yield [(nums[i], nums[i + 1], nums[i + 2]) for i in range(0, len(nums) - 2, 3)]


def to_poly(ring):
    pts = [((lon) * MX, (lat) * MY) for lat, lon, _ in ring]
    if len(pts) < 3:
        return None
    p = Polygon(pts)
    return p if p.is_valid else p.buffer(0)


def footprint(b):
    """LOD1 立体の最下面（水平面）を合成。無ければ LOD0 面。"""
    solids = [e for e in b.iter("{*}lod1Solid")]
    faces = []
    for s in solids:
        for r in rings(s):
            zs = [p[2] for p in r]
            if max(zs) - min(zs) < 0.01:
                faces.append((min(zs), r))
    if faces:
        zmin = min(z for z, _ in faces)
        polys = [to_poly(r) for z, r in faces if z - zmin < 0.05]
    else:
        polys = [to_poly(r) for e in b.iter("{*}lod0FootPrint", "{*}lod0RoofEdge") for r in rings(e)]
    polys = [p for p in polys if p is not None and not p.is_empty]
    return unary_union(polys) if polys else None


def geom_hash(b, tag, xy_only=False):
    h = hashlib.sha1()
    n = 0
    for e in b.iter(tag):
        for pl in e.iter("{*}posList"):
            v = pl.text.split()
            if xy_only:
                v = [x for k, x in enumerate(v) if k % 3 != 2]
            h.update(" ".join(v).encode())
            n += 1
    return h.hexdigest()[:16] if n else ""


def parse_file(args):
    year, path = args
    out = []
    tree = etree.parse(str(path))
    for m in tree.getroot().iter("{*}cityObjectMember"):
        b = next((c for c in m if isinstance(c.tag, str) and ln(c) == "Building"), None)
        if b is None:
            continue
        bid = next((e.text.strip() for e in b.iter("{*}buildingID") if e.text), "")
        if not bid.startswith(CITY):
            continue
        fp = footprint(b)
        attrs, cs = collect_attrs(b)
        out.append(dict(cs=cs,
            year=year, mesh=path.name.split("_")[0], gml_id=b.get("{http://www.opengis.net/gml}id"),
            bid=bid, attrs=attrs, fp=wkb.dumps(fp) if fp is not None else None,
            lod1=geom_hash(b, "{*}lod1Solid"),
            lod1xy=geom_hash(b, "{*}lod1Solid", xy_only=True),
            lod2=geom_hash(b, "{*}boundedBy"),
        ))
    return out


def load_year(year, refresh=False):
    """解析結果は diff/_cache/<year>.pkl にキャッシュする（--refresh で再解析）。"""
    cache = OUT / "_cache" / f"{year}.pkl"
    if cache.exists() and not refresh:
        recs = pickle.loads(cache.read_bytes())
    else:
        files = sorted((ROOT / year).glob("*/udx/bldg/*.gml"))
        with ProcessPoolExecutor() as ex:
            recs = [r for chunk in ex.map(parse_file, [(year, f) for f in files]) for r in chunk]
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(pickle.dumps(recs))
    for r in recs:
        r["fp"] = wkb.loads(r["fp"]) if r["fp"] else None
    return recs


def metrics(a, b):
    if a is None or b is None or a.is_empty or b.is_empty:
        return None, None
    inter = a.intersection(b).area
    union = a.union(b).area
    iou = inter / union if union else 0.0
    return iou, a.centroid.distance(b.centroid)


def compare(old, new):
    o_by = defaultdict(list)
    n_by = defaultdict(list)
    for i, r in enumerate(old):
        o_by[r["bid"]].append(i)
    for j, r in enumerate(new):
        n_by[r["bid"]].append(j)
    pairs, used_o, used_n = [], set(), set()
    inconsistent = 0
    for k, ois in o_by.items():
        if k not in n_by or len(ois) != 1 or len(n_by[k]) != 1:
            continue
        i, j = ois[0], n_by[k][0]
        iou, cd = metrics(old[i]["fp"], new[j]["fp"])
        if iou is not None and iou >= 0.5 and cd <= 2.0:
            pairs.append((i, j, "id", iou, cd))
            used_o.add(i)
            used_n.add(j)
        else:
            inconsistent += 1
    # 残りを相互最良 IoU で照合
    ro = [i for i in range(len(old)) if i not in used_o and old[i]["fp"] is not None]
    rn = [j for j in range(len(new)) if j not in used_n and new[j]["fp"] is not None]
    best_o, best_n = {}, {}
    if ro and rn:
        tree = STRtree([new[j]["fp"] for j in rn])
        for i in ro:
            for k in tree.query(old[i]["fp"]):
                j = rn[k]
                iou, cd = metrics(old[i]["fp"], new[j]["fp"])
                if iou is None or iou < 0.5:
                    continue
                if iou > best_o.get(i, (0,))[0]:
                    best_o[i] = (iou, j, cd)
                if iou > best_n.get(j, (0,))[0]:
                    best_n[j] = (iou, i)
    for i, (iou, j, cd) in best_o.items():
        if best_n.get(j, (0, None))[1] == i:
            pairs.append((i, j, "geom", iou, cd))
            used_o.add(i)
            used_n.add(j)
    removed = [i for i in range(len(old)) if i not in used_o]
    added = [j for j in range(len(new)) if j not in used_n]
    return pairs, removed, added, inconsistent


def classify_geom(o, n, iou):
    if o["lod1"] and o["lod1"] == n["lod1"]:
        return "identical"
    if o["lod1xy"] and o["lod1xy"] == n["lod1xy"]:
        return "z_only"
    if iou >= 0.95:
        return "minor"
    return "changed"


def lod2_status(o, n):
    if not o["lod2"] and not n["lod2"]:
        return "none"
    if not o["lod2"]:
        return "added"
    if not n["lod2"]:
        return "removed"
    return "same" if o["lod2"] == n["lod2"] else "changed"


def main():
    OUT.mkdir(exist_ok=True)
    data = {}
    for y in YEARS:
        data[y] = load_year(y, refresh="--refresh" in sys.argv)
        with open(OUT / f"inventory_{y}.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["mesh", "gml_id", "buildingID", "footprint_m2", "has_lod2", "n_attrs"])
            for r in data[y]:
                w.writerow([r["mesh"], r["gml_id"], r["bid"], round(r["fp"].area, 1) if r["fp"] else "",
                            int(bool(r["lod2"])), len(r["attrs"])])
        print(f"{y}: {len(data[y])} buildings", file=sys.stderr)

    md = ["# 台東区 建物 CityGML 年度間差分", "",
          "原本（`../<year>/`）のうち buildingID が `13106-` の建物のみ。照合方法は `tools/diff_years.py` 冒頭参照。", "",
          "## 年度別の建物数", "", "| 年度 | 建物数 | LOD2 あり | 属性キー種類数 |", "|---|---|---|---|"]
    for y in YEARS:
        keys = set(k for r in data[y] for k in r["attrs"])
        md.append(f"| {y} | {len(data[y]):,} | {sum(1 for r in data[y] if r['lod2']):,} | {len(keys)} |")

    md += ["", "## 隣接年度の照合", "",
           "| 境界 | 旧 | 新 | ID一致 | 形状照合(ID変更) | ID一致だが形状不整合 | 消滅 | 新規 | LOD1同一 | LOD1高さのみ | LOD1微修正 | LOD1変更 | LOD2変更 | 属性変化あり |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    detail = []
    for y1, y2 in zip(YEARS, YEARS[1:]):
        old, new = data[y1], data[y2]
        pairs, removed, added, incons = compare(old, new)
        gstat, l2stat, keychg = Counter(), Counter(), Counter()
        k_old = Counter(k for r in old for k in r["attrs"])
        k_new = Counter(k for r in new for k in r["attrs"])
        n_attr_changed = 0
        with open(OUT / f"pairs_{y1}_{y2}.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["old_gml_id", "new_gml_id", "old_buildingID", "new_buildingID", "method", "iou",
                        "centroid_m", "lod1", "lod2", "changed_keys"])
            for i, j, meth, iou, cd in pairs:
                o, n = old[i], new[j]
                g = classify_geom(o, n, iou)
                l2 = lod2_status(o, n)
                gstat[g] += 1
                l2stat[l2] += 1
                ch = sorted(k for k in set(o["attrs"]) & set(n["attrs"]) if o["attrs"][k] != n["attrs"][k])
                if ch:
                    n_attr_changed += 1
                keychg.update(ch)
                w.writerow([o["gml_id"], n["gml_id"], o["bid"], n["bid"], meth, round(iou, 4), round(cd, 2),
                            g, l2, ";".join(ch)])
        with open(OUT / f"removed_added_{y1}_{y2}.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["status", "mesh", "gml_id", "buildingID", "footprint_m2"])
            for i in removed:
                r = old[i]
                w.writerow(["removed", r["mesh"], r["gml_id"], r["bid"], round(r["fp"].area, 1) if r["fp"] else ""])
            for j in added:
                r = new[j]
                w.writerow(["added", r["mesh"], r["gml_id"], r["bid"], round(r["fp"].area, 1) if r["fp"] else ""])
        with open(OUT / f"attr_changes_{y1}_{y2}.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["key", "changed_in_matched", "buildings_with_key_old", "buildings_with_key_new"])
            for k in sorted(set(k_old) | set(k_new), key=lambda k: (-keychg[k], k)):
                w.writerow([k, keychg[k], k_old[k], k_new[k]])
        n_id = sum(1 for p in pairs if p[2] == "id")
        n_geo = len(pairs) - n_id
        md.append(f"| {y1}→{y2} | {len(old):,} | {len(new):,} | {n_id:,} | {n_geo:,} | {incons:,} | {len(removed):,} | "
                  f"{len(added):,} | {gstat['identical']:,} | {gstat['z_only']:,} | {gstat['minor']:,} | {gstat['changed']:,} | "
                  f"{l2stat['changed'] + l2stat['added'] + l2stat['removed']:,} | {n_attr_changed:,} |")
        only_old = sorted(k for k in k_old if k not in k_new)
        only_new = sorted(k for k in k_new if k not in k_old)
        detail += [f"### {y1}→{y2}", "",
                   f"- LOD2: 同一 {l2stat['same']:,} / 変更 {l2stat['changed']:,} / 追加 {l2stat['added']:,} / 削除 {l2stat['removed']:,} / 両年なし {l2stat['none']:,}",
                   f"- 値が変わった属性（照合済み建物、上位15）: " + ", ".join(f"`{k}` {c:,}" for k, c in keychg.most_common(15)),
                   f"- 旧年度のみにある属性キー（{len(only_old)}）: " + ", ".join(f"`{k}`" for k in only_old[:30]) + (" …" if len(only_old) > 30 else ""),
                   f"- 新年度のみにある属性キー（{len(only_new)}）: " + ", ".join(f"`{k}`" for k in only_new[:30]) + (" …" if len(only_new) > 30 else ""),
                   ""]
        print(f"{y1}->{y2} done", file=sys.stderr)

    md += ["", "列の意味: LOD1同一＝LOD1立体の座標列が完全一致、高さのみ＝平面座標は完全一致で Z のみ相違、微修正＝フットプリント IoU>=0.95、変更＝それ未満。"
           "LOD2変更＝boundedBy 座標列の変更・追加・削除の合計。属性変化あり＝両年に存在する属性キーのうち値が変わったものが1つ以上。", "",
           "## 境界ごとの詳細", ""] + detail
    (OUT / "summary.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()

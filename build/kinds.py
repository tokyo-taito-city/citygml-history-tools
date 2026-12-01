"""建物の「属性のまとまり」1つについて、古い版と新しい版の差の種類を求める（段階を意味ごとに分けるための規則）。

  python3 official/tools/kinds.py <古い版> <新しい版>    # 実測：まとまり×差の種類の組ごとの建物数を build/run_*/kinds_<境界>.json に書く

規則はすべて厳密な一致で決める（許容誤差・しきい値・見た目による判断を使わない）。
比べ方の土台は stages.py と同じ：要素名は名前空間を見ない、codeSpace は見ない、前後の空白は除く、子要素は順不同。

属性のまとまり（葉＝子要素を持たない要素、を「入れ物の中の位置」で突き合わせる）：
  RENAME   入れ物の要素名の変更     入れ物（プロパティ・クラス）の要素名が変わった（i-UR の版による改名）
  LEAFRENAME 要素名の変更           葉の要素名が変わった（aliases.json に宣言した対応だけ）
  MOVE     要素の移設（値は同じ）   同じ名前の葉が、入れ物の中の別の位置へ移り、値は同じ
  LODSPLIT LOD 別の要素への分割      葉 X が X＋Lod0〜4 に分かれ、分かれた先の値がすべて元の値と同じ
  NUMFMT   数値の書き方のみ         数として等しく、書き方だけが違う（例 5 と 5.0）
  CODESAME コードの付け替え         コードは違うが、各版のコードリストでの説明が同じ
  UNKNOWN  不明値・未作成の付け外し 一方が 9999／-9999 で他方が 0、または、片方の版にしかない葉の値が 9999／-9999 か「未作成・不明」等のコード
  SCALE    比率⇔百分率              ちょうど 100 倍または 1/100
  ROUND    丸め                     新しい値が、古い値をより少ない小数桁に丸めた値（四捨五入または偶数丸め）と等しい
  VALUE    値の変化                 上のどれでもない値の違い
  ADD      要素の追加               新しい版にだけある葉（UNKNOWN・MOVE・LODSPLIT に当たらないもの）
  DELETE   要素の削除               古い版にだけある葉（同上）
  STRUCT   構成のみ                 葉はすべて同じで、入れ物の組み方だけが違う
  INSTADD  区域の追加               災害リスクで、新しい版にだけある区域（description と scale の組）
  INSTDEL  区域の削除               災害リスクで、古い版にだけある区域
  SPLITFMT 要素の分け方のみ         住所で、葉の文字列をつなげると同じ（都道府県・区・町名の要素への分け方だけが違う）

形のまとまり（lod0RoofEdge・lod1Solid・立体）：座標（gml:posList）を数として比べる。
  IDONLY   面の gml:id の付け替えのみ   gml:id と参照（xlink:href）を除くと同じ
  SRSONLY  座標参照系の属性の書き方のみ さらに srsName・srsDimension の属性を除くと同じ
  FACES    頂点は同じ（座標以外の記述のみ） 頂点の集合（緯度・経度・高さ）は同じ。違いは面の並びや、境界面の作成日など座標以外の記述
  ZROUND   高さの丸め                   平面の頂点の集合は同じで、高さの違いがすべて ROUND の規則に当たる
  ZVALUE   高さの変化                   平面の頂点の集合は同じで、高さが違う（ZROUND 以外）
  XYROUND  座標の丸め                   頂点の数と並びが同じで、座標の違いがすべて ROUND の規則に当たる
  XYMOVE   頂点の移動                   頂点の数は同じで、平面の座標が違う（XYROUND 以外）
  RESHAPE  形の作り直し                 頂点の数が違う
  TEXTURE  テクスチャの変更             テクスチャの定義または画像が違う（立体のまとまりだけ）

まとまり全体が新しい版にだけある／古い版にだけある場合は GROUPADD／GROUPDEL。
"""
import json
import re
import sys
import zipfile
from collections import Counter, defaultdict
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from lxml import etree

import paths

BASE = Path(__file__).resolve().parent.parent
LABEL = {
    "GROUPADD": "追加", "GROUPDEL": "削除",
    "RENAME": "入れ物の要素名の変更", "LEAFRENAME": "要素名の変更", "MOVE": "要素の移設（値は同じ）", "LODSPLIT": "LOD 別の要素への分割（値は同じ）",
    "NUMFMT": "数値の書き方のみ", "CODESAME": "コードの付け替え（意味は同じ）", "UNKNOWN": "不明値・未作成の付け外し",
    "SCALE": "比率⇔百分率", "ROUND": "丸め", "VALUE": "値の変化", "ADD": "要素の追加", "DELETE": "要素の削除",
    "STRUCT": "構成のみ", "INSTADD": "区域の追加", "INSTDEL": "区域の削除", "SPLITFMT": "要素の分け方のみ",
    "IDONLY": "面の gml:id の付け替えのみ", "SRSONLY": "座標参照系の属性の書き方のみ", "FACES": "頂点は同じ（座標以外の記述のみ）", "ZROUND": "高さの丸め", "ZVALUE": "高さの変化",
    "XYROUND": "座標の丸め", "XYMOVE": "頂点の移動", "RESHAPE": "形の作り直し", "TEXTURE": "テクスチャの変更",
}
ORDER = list(LABEL)
GEOM_GROUPS = {"lod0RoofEdge", "lod1Solid", "立体（LOD2〜4）とテクスチャ"}
UNKNOWN_VALUES = {"9999", "-9999"}
NOINFO = ("未作成", "不明", "なし", "該当なし", "対象外", "未調査")
IGNORED = {"codeSpace", "schemaLocation"}
NUMS = re.compile(r"^[\s+\-0-9.eE]+$")
LOD = re.compile(r"Lod\d$")
ALIASES = json.loads((Path(__file__).resolve().parent / "aliases.json").read_text(encoding="utf-8"))["leaf"] if (Path(__file__).resolve().parent / "aliases.json").exists() else {}
INSTANCE_KEYS = ("description", "scale")     # 災害リスク：同じ種類の要素が複数ある。区域（description）と規模（scale）で突き合わせる


def ln(el):
    return etree.QName(el).localname


def dec(s):
    try:
        d = Decimal(s)
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def is_round(a, b):
    """b が、a をより少ない小数桁に丸めた値と等しい。"""
    da, db = dec(a), dec(b)
    if da is None or db is None or da == db:
        return False
    ea, eb = max(0, -da.as_tuple().exponent), max(0, -db.as_tuple().exponent)
    if eb >= ea:
        return False
    q = Decimal(1).scaleb(-eb)
    return da.quantize(q, ROUND_HALF_UP) == db or da.quantize(q, ROUND_HALF_EVEN) == db


class Codelists:
    """公式配布物の zip の中のコードリスト（コード → 説明）。"""

    def __init__(self, zip_path):
        self.zf = zipfile.ZipFile(zip_path) if zip_path else None
        self.names = {}
        if self.zf:
            for n in self.zf.namelist():
                if "/codelists/" in "/" + n and n.endswith(".xml"):
                    self.names[n.rsplit("/", 1)[-1]] = n
        self.cache = {}

    def meaning(self, codespace, value):
        if not codespace or self.zf is None:
            return None
        name = codespace.rsplit("/", 1)[-1]
        if name not in self.cache:
            d = {}
            if name in self.names:
                root = etree.fromstring(self.zf.read(self.names[name]))
                for df in root.iter("{http://www.opengis.net/gml}Definition"):
                    code = df.findtext("{http://www.opengis.net/gml}name")
                    if code is not None:
                        d[code.strip()] = (df.findtext("{http://www.opengis.net/gml}description") or "").strip()
            self.cache[name] = d
        return self.cache[name].get(value)


def codelists_for(version):
    conf = json.loads((BASE / "releases.json").read_text(encoding="utf-8"))
    ds = next(r["dataset"] for r in conf["releases"] if r["fixed"] == version)
    z = sorted(paths.OFFICIAL_DATA.glob(f"*/{ds}.zip"))
    return Codelists(z[0] if z else None)


# ---- 属性 ----

DISPLAY = {}       # 突き合わせ用の位置の先頭（「区域6・2」「key=103」）→ 表示用の名前（コードリストの説明つき）
LEAF_JA = {"depth": "浸水深", "rank": "浸水ランク", "rankOrg": "浸水ランク", "duration": "浸水継続時間", "scale": "規模", "adminType": "指定機関の区分",
           "description": "区域", "codeValue": "値", "value": "値", "surveyYear": "調査年", "districtsAndZonesType": "用途地域", "areaClassificationType": "区域区分",
           "urbanPlanType": "都市計画区域", "specifiedBuildingCoverageRate": "指定建蔽率", "specifiedFloorAreaRate": "指定容積率", "fireproofStructureType": "耐火構造種別",
           "buildingStructureType": "構造種別", "landUseType": "土地利用区分", "detailedUsage": "詳細用途", "buildingRoofEdgeArea": "図形面積", "totalFloorArea": "延床面積",
           "buildingFootprintArea": "建築面積", "yearOfConstruction": "建築年", "buildingID": "建物 ID", "prefecture": "都道府県", "city": "市区町村", "branchID": "枝番",
           "partID": "部分 ID", "lod1HeightType": "LOD1 の高さの種類", "lodType": "LOD の種類", "thematicSrcDesc": "主題属性の出典", "srcScale": "地図情報レベル",
           "geometrySrcDesc": "形状の出典", "appearanceSrcDesc": "テクスチャの出典", "publicSurveySrcDesc": "公共測量成果の出典", "LocalityName": "住所", "DependentLocalityName": "町名",
           "CountryName": "国名", "realEstateIDOfBuilding": "不動産 ID"}


def show_path(path):
    """葉の位置を、読む人向けの表記にする（例：「荒川水系荒川（想定最大規模）の浸水深（depth）」）。"""
    parts = list(path)
    head = ""
    if parts and parts[0] in DISPLAY:
        head = DISPLAY[parts[0]] + "の"
        parts = parts[1:]
    elif parts and (parts[0].startswith("区域") or parts[0].startswith("key=")):
        head = parts[0] + "の"
        parts = parts[1:]
    if not parts:
        return head.rstrip("の")
    leaf = parts[-1]
    base = re.sub(r"Lod\d$", "", re.sub(r"\[.*\]$", "", leaf))
    ja = LEAF_JA.get(base)
    lod = re.search(r"Lod(\d)$", leaf)
    name = (f"{ja}" + (f"（LOD{lod.group(1)}）" if lod else "") + f"（{leaf}）") if ja else leaf
    return head + name


def leaves(elems, cl=None):
    """まとまりの要素の列 → (入れ物の要素名の集合, [(位置, 値, codeSpace)])。位置は入れ物（プロパティ・クラス）の名前を除いた道筋。"""
    containers, out = set(), []
    for el in elems:
        n = ln(el)
        kids = [c for c in el if isinstance(c.tag, str)]
        gen = el.get("name") is not None and n.endswith("Attribute") or n == "genericAttributeSet"
        if gen:
            _walk(el, (), out)
            continue
        if not kids:
            out.append(((n,), _val(el), el.get("codeSpace"), n))
            continue
        if len(kids) == 1 and ln(kids[0])[:1].isupper():      # プロパティ → クラス
            cls = kids[0]
            containers.add((n, ln(cls)))
            key = next((c.text.strip() for c in cls if isinstance(c.tag, str) and ln(c) == "key" and c.text), None)
            if key is not None:
                if cl is not None:
                    kel = next(c for c in cls if isinstance(c.tag, str) and ln(c) == "key")
                    m = cl.meaning(kel.get("codeSpace"), key)
                    DISPLAY[f"key={key}"] = f"キー {key}" + (f"（{m}）" if m else "")
                _walk(cls, (f"key={key}",), out, skip={"key"})
            elif ln(cls).endswith("RiskAttribute"):
                insts = [c for name in INSTANCE_KEYS for c in cls if isinstance(c.tag, str) and ln(c) == name]
                inst = [(c.text or "").strip() for c in insts]
                pre = "区域" + "・".join(inst)
                if cl is not None:
                    ms = [cl.meaning(c.get("codeSpace"), (c.text or "").strip()) or (c.text or "").strip() for c in insts]
                    DISPLAY[pre] = ms[0] + (f"（{ms[1]}）" if len(ms) > 1 else "")
                _walk(cls, (pre,), out, skip=set(INSTANCE_KEYS))
            else:
                _walk(cls, (), out)
        else:
            containers.add((n,))
            _walk(el, (), out)
    return containers, out


def _val(el):
    t = (el.text or "").strip()
    if t and NUMS.match(t):
        t = " ".join(t.split())
    attrs = tuple(sorted((etree.QName(k).localname, v) for k, v in el.attrib.items()
                         if etree.QName(k).localname not in IGNORED and etree.QName(k).localname != "name"))
    return (t, attrs)


def _walk(el, path, out, skip=()):
    for c in el:
        if not isinstance(c.tag, str):
            continue
        n = ln(c)
        if n in skip:
            continue
        a = ALIASES.get(n, {}).get("to", n)
        name = f"{a}[{c.get('name')}]" if c.get("name") is not None else a
        if any(isinstance(x.tag, str) for x in c):
            _walk(c, path + (name,), out)
        else:
            out.append((path + (name,), _val(c), c.get("codeSpace"), n))


def _noinfo(value, codespace, cl):
    if value[0] in UNKNOWN_VALUES:
        return True
    m = cl.meaning(codespace, value[0])
    return bool(m) and any(w in m for w in NOINFO)


def _value_kind(a, b, csa, csb, clo, cln):
    if a[1] != b[1]:
        return "VALUE"
    x, y = a[0], b[0]
    dx, dy = dec(x), dec(y)
    if dx is not None and dy is not None and dx == dy:
        return "NUMFMT"
    ma, mb = clo.meaning(csa, x), cln.meaning(csb, y)
    if ma and mb and ma == mb:
        return "CODESAME"
    if (x in UNKNOWN_VALUES and y == "0") or (y in UNKNOWN_VALUES and x == "0"):
        return "UNKNOWN"
    if dx is not None and dy is not None and x not in UNKNOWN_VALUES and y not in UNKNOWN_VALUES and dx != 0 and (dx * 100 == dy or dy * 100 == dx):
        return "SCALE"
    if is_round(x, y):
        return "ROUND"
    return "VALUE"


def attr_kinds(old_elems, new_elems, clo, cln, cand=None):
    """→ (差の種類の集合, {種類: 例})。"""
    kinds, ex = set(), {"_all": []}

    def hit(k, e):
        kinds.add(k)
        ex.setdefault(k, e)
        if len(ex["_all"]) < 40:
            ex["_all"].append((k, e))

    oc, ol = leaves(old_elems, clo)
    nc, nl = leaves(new_elems, cln)      # 表示用の名前は、新しい版のコードリストの説明を優先する
    if oc != nc:
        hit("RENAME", f"（要素の名称）：{'・'.join('/'.join(c) for c in sorted(oc))} → {'・'.join('/'.join(c) for c in sorted(nc))}")
    o, n = defaultdict(list), defaultdict(list)
    raw_o, raw_n = {}, {}
    for p, v, cs, raw in ol:
        o[p].append((v, cs))
        raw_o[p] = raw
    for p, v, cs, raw in nl:
        n[p].append((v, cs))
        raw_n[p] = raw
    for p in set(raw_o) & set(raw_n):
        if raw_o[p] != raw_n[p]:
            hit("LEAFRENAME", f"（項目の名称）：{raw_o[p]} → {raw_n[p]}")
    io = {p[0] for p in o if p[0].startswith("区域")}
    in_ = {p[0] for p in n if p[0].startswith("区域")}
    for inst in sorted(io - in_):
        hit("INSTDEL", f"{DISPLAY.get(inst, inst)}：記載あり → 記載なし")
    for inst in sorted(in_ - io):
        hit("INSTADD", f"{DISPLAY.get(inst, inst)}：記載なし → 記載あり")
    for inst in io ^ in_:
        for d_ in (o, n):
            for p in [p for p in d_ if p[0] == inst]:
                del d_[p]
    only_o, only_n = {}, {}
    for p in set(o) | set(n):
        a, b = list(o.get(p, [])), list(n.get(p, []))
        ca, cb = Counter(v for v, _ in a), Counter(v for v, _ in b)
        common = ca & cb
        a = _minus(a, common)
        b = _minus(b, common)
        if a and b:
            if len(a) == 1 and len(b) == 1:
                hit(_value_kind(a[0][0], b[0][0], a[0][1], b[0][1], clo, cln), f"{_p(p)}：{a[0][0][0]} → {b[0][0][0]}")
            else:
                hit("VALUE", f"{_p(p)}：{'|'.join(v[0] for v, _ in a)} → {'|'.join(v[0] for v, _ in b)}")
        elif a:
            only_o[p] = a
        elif b:
            only_n[p] = b
    # 位置だけが違う同じ名前の葉（移設）、LOD 別への分割
    for p in list(only_o):
        a = only_o[p]
        same = [q for q in only_n if q[-1] == p[-1] and q != p]
        if same and Counter(v for v, _ in a) == Counter(v for q in same for v, _ in only_n[q]):
            hit("MOVE", f"{_p(p)} → {_p(same[0])}")
            del only_o[p]
            for q in same:
                del only_n[q]
            continue
        split = [q for q in only_n if LOD.search(q[-1]) and LOD.sub("", q[-1]) == p[-1]]
        if split and len({v for v, _ in a}) == 1 and all(v == a[0][0] for q in split for v, _ in only_n[q]):
            hit("LODSPLIT", f"{_p(p)}（{a[0][0][0]}）→ {'・'.join(q[-1] for q in sorted(split))}")
            del only_o[p]
            for q in split:
                del only_n[q]
    if cand is not None:
        for p, a in only_o.items():
            for q, b in only_n.items():
                if p[:-1] == q[:-1]:
                    cand[(p[-1], q[-1], Counter(v for v, _ in a) == Counter(v for v, _ in b))] += 1
    for p, a in only_o.items():
        if all(_noinfo(v, cs, clo) for v, cs in a):
            hit("UNKNOWN", f"{_p(p)}：{a[0][0][0]} → 記載なし")
        else:
            hit("DELETE", f"{_p(p)}：{a[0][0][0]} → 記載なし")
    for p, b in only_n.items():
        if all(_noinfo(v, cs, cln) for v, cs in b):
            hit("UNKNOWN", f"{_p(p)}：記載なし → {b[0][0][0]}")
        else:
            hit("ADD", f"{_p(p)}：記載なし → {b[0][0][0]}")
    if not kinds:
        hit("STRUCT", "葉はすべて同じ")
    return kinds, ex


def _minus(items, common):
    left = Counter(common)
    out = []
    for v, cs in items:
        if left[v] > 0:
            left[v] -= 1
        else:
            out.append((v, cs))
    return out


def _p(path):
    return show_path(path)


# ---- 形 ----

def _noid_hash(el, drop=frozenset({"id", "href"})):
    attrs = tuple(sorted((etree.QName(k).localname, v) for k, v in el.attrib.items()
                         if etree.QName(k).localname not in IGNORED | drop))
    t = (el.text or "").strip()
    if t and NUMS.match(t):
        t = " ".join(t.split())
    return hash((ln(el), attrs, t, tuple(sorted(_noid_hash(c, drop) for c in el if isinstance(c.tag, str)))))


def _points(elems):
    pts = []
    for el in elems:
        for pl in el.iter("{*}posList"):
            v = (pl.text or "").split()
            pts += [(v[i], v[i + 1], v[i + 2]) for i in range(0, len(v) - 2, 3)]
    return pts


MX, MY = 111320.0 * 0.81197, 110574.0      # 経度・緯度 1度あたりのメートル（北緯 35.715 度付近の平面近似）。変化の量を示すためだけに使う（区分の判定には使わない）
METRIC = {}                                 # geom_kind が直近に求めた変化の量（classify が拾う）


def geom_kind(old_elems, new_elems):
    """→ (差の種類1つ, 例)。変化の量は METRIC に入れる（dz＝高さの差の最大 m、dxy＝平面のずれの最大 m、n＝頂点数の前後）。"""
    METRIC.clear()
    if sorted(_noid_hash(e) for e in old_elems) == sorted(_noid_hash(e) for e in new_elems):
        return "IDONLY", ""
    srs = frozenset({"id", "href", "srsName", "srsDimension"})
    if sorted(_noid_hash(e, srs) for e in old_elems) == sorted(_noid_hash(e, srs) for e in new_elems):
        a = next((e_.get("srsName") for e in old_elems for e_ in e.iter() if e_.get("srsName")), "（なし）")
        b = next((e_.get("srsName") for e in new_elems for e_ in e.iter() if e_.get("srsName")), "（なし）")
        return "SRSONLY", f"srsName {a} → {b}"
    po, pn = _points(old_elems), _points(new_elems)
    do = [(Decimal(x), Decimal(y), Decimal(z)) for x, y, z in po]
    dn = [(Decimal(x), Decimal(y), Decimal(z)) for x, y, z in pn]
    if Counter(do) == Counter(dn):
        co = Counter(ln(x) for e in old_elems for x in e.iter() if isinstance(x.tag, str))
        cn = Counter(ln(x) for e in new_elems for x in e.iter() if isinstance(x.tag, str))
        d = [f"{k} {co[k]} → {cn[k]}" for k in sorted(set(co) | set(cn)) if co[k] != cn[k]]
        return "FACES", f"頂点 {len(do)} は同じ。" + ("要素の数：" + "、".join(d[:4]) if d else "面の並びや属性の違い")
    if Counter((x, y) for x, y, _ in do) == Counter((x, y) for x, y, _ in dn):
        zo, zn = defaultdict(list), defaultdict(list)
        for (x, y, _), s in zip(do, po):
            zo[(x, y)].append(s[2])
        for (x, y, _), s in zip(dn, pn):
            zn[(x, y)].append(s[2])
        rounded, example = True, ""
        for k in zo:
            for a, b in zip(sorted(zo[k], key=Decimal), sorted(zn[k], key=Decimal)):
                METRIC["dz"] = max(METRIC.get("dz", 0.0), abs(float(Decimal(a) - Decimal(b))))
                if Decimal(a) != Decimal(b):
                    if not is_round(a, b):
                        if rounded:
                            example = f"高さ {a} → {b}"
                        rounded = False
                    example = example or f"高さ {a} → {b}"
        return ("ZROUND" if rounded else "ZVALUE"), example
    METRIC["n"] = (len(po), len(pn))
    if len(po) != len(pn):
        return "RESHAPE", f"頂点 {len(po)} → {len(pn)}"
    for a, b in zip(do, dn):
        dx, dy = float(a[1] - b[1]) * MX, float(a[0] - b[0]) * MY
        METRIC["dxy"] = max(METRIC.get("dxy", 0.0), (dx * dx + dy * dy) ** 0.5)
        METRIC["dz"] = max(METRIC.get("dz", 0.0), abs(float(a[2] - b[2])))
    rounded, example = True, ""
    for a, b in zip(po, pn):
        for i, (u, v) in enumerate(zip(a, b)):
            if Decimal(u) != Decimal(v):
                if i < 2 and not example.startswith(("緯度", "経度")):
                    example = f"{'緯度' if i == 0 else '経度'} {u} → {v}"
                example = example or f"高さ {u} → {v}"
                if not is_round(u, v):
                    rounded = False
    return ("XYROUND" if rounded else "XYMOVE"), example


def signature(kinds):
    """差の種類の集合 → 段階の区分 (区分, 表示)。1つならその種類、複数なら「複合」。"""
    ks = sorted(kinds, key=ORDER.index)
    if len(ks) == 1:
        return ks[0], LABEL[ks[0]]
    return "MIXED", "複合"


def combo(kinds):
    return "＋".join(LABEL[k] for k in sorted(kinds, key=ORDER.index))


# ---- 実測 ----

def parse_parts(root_tag, parts):
    if not parts:
        return []
    el = etree.fromstring(root_tag + b"<core:cityObjectMember><bldg:Building>" + b"".join(parts)
                          + b"</bldg:Building></core:cityObjectMember></core:CityModel>", etree.XMLParser(huge_tree=True))
    return [c for c in el[0][0] if isinstance(c.tag, str)]


def _text(elems):
    return "".join("".join("".join(e.itertext()).split()) for e in elems)


def classify(key, od, om, nd, nm, osd, nsd, clo, cln, cand=None):
    """対応する建物の、まとまり key の差の種類。od・nd は Doc、om・nm は Member、osd・nsd はテクスチャの定義の要約の列。"""
    op = [p for k, p, _ in om.children if k == key]
    np_ = [p for k, p, _ in nm.children if k == key]
    solid = key == "立体（LOD2〜4）とテクスチャ"
    if not op and not (solid and osd):
        return {"GROUPADD"}, {}
    if not np_ and not (solid and nsd):
        return {"GROUPDEL"}, {}
    oe, ne = parse_parts(od.root_tag, op), parse_parts(nd.root_tag, np_)
    if key in GEOM_GROUPS:
        kinds, ex = set(), {}
        if sorted(h for k, _, h in om.children if k == key) != sorted(h for k, _, h in nm.children if k == key):
            k, e = geom_kind(oe, ne)
            kinds.add(k)
            ex[k] = e
            ex["_metric"] = dict(METRIC)
        if solid and osd != nsd:
            kinds.add("TEXTURE")
            ex["TEXTURE"] = f"定義 {len(osd)} → {len(nsd)}"
        return kinds or {"STRUCT"}, ex
    if key == "address" and _text(oe) == _text(ne):
        a = "｜".join(t.strip() for e in oe for t in e.itertext() if t.strip())
        b = "｜".join(t.strip() for e in ne for t in e.itertext() if t.strip())
        return {"SPLITFMT"}, {"SPLITFMT": f"{a} → {b}"}
    return attr_kinds(oe, ne, clo, cln, cand)


def measure(old, new):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import stages as S
    od, _ = S.load(f"fixed/{old}")
    nd, _ = S.load(f"fixed/{new}")
    ob, nb = S.buildings(od), S.buildings(nd)
    pr = S.pairs(old, new, ob, nb)
    osdm, nsdm = S.sdm_groups(od), S.sdm_groups(nd)
    clo, cln = codelists_for(old), codelists_for(new)
    table = defaultdict(Counter)       # まとまり → 種類の組 → 建物数
    examples = defaultdict(dict)
    cands = defaultdict(Counter)
    for i, (o, n) in enumerate(pr.items()):
        (d1, m1), (d2, m2) = ob[o], nb[n]
        g1, g2 = m1.groups(), m2.groups()
        s1, s2 = osdm.get(o, []), nsdm.get(n, [])
        if s1:
            g1[S.SOLID_KEY] = g1.get(S.SOLID_KEY, []) + s1
        if s2:
            g2[S.SOLID_KEY] = g2.get(S.SOLID_KEY, []) + s2
        for k in set(g1) | set(g2):
            if g1.get(k) == g2.get(k):
                continue
            kinds, ex = classify(k, d1, m1, d2, m2, s1, s2, clo, cln, cands[k])
            c = combo(kinds)
            table[k][c] += 1
            for kk, e in ex.items():
                if not kk.startswith("_"):
                    examples[k].setdefault(LABEL[kk], f"{m1.bid}：{e}")
        if i % 5000 == 0:
            print(f"  {i:,}/{len(pr):,}", file=sys.stderr, flush=True)
    out = {"old": old, "new": new, "pairs": len(pr),
           "groups": {k: dict(v.most_common()) for k, v in sorted(table.items())},
           "examples": {k: v for k, v in sorted(examples.items())},
           "rename_candidates": {k: [[a, b, same, c] for (a, b, same), c in v.most_common(40)] for k, v in sorted(cands.items()) if v}}
    dst = sorted((BASE / "build").glob("run_*"))[-1] / f"kinds_{old}_{new}.json"
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for k, v in out["groups"].items():
        print(k)
        for c, cnt in v.items():
            print(f"    {cnt:>7,}  {c}")
    return out


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    measure(sys.argv[1], sys.argv[2])

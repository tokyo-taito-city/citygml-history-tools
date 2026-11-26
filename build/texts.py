"""段階の題名と本文（プルリクエストの本文になる）を組み立てる。

本文は、番号つきの節による構成とする：
  1 概要／2 変更内容／3 経緯及び背景／4 対象件数／5 利用上の留意事項／6 判定基準／7 検証及び記録
「経緯及び背景」「利用上の留意事項」の内容は commentary.py、差の種類の定義は kinds.py による。件数・主な変更・変更量は、段階を作るときに実データから数える。
"""
import re

import commentary as C

NAME = {"2020-v1": "2020年度（v1）", "2020-v2": "2020年度（v2）", "2022": "2022年度", "2023": "2023年度", "2024": "2024年度", "2025": "2025年度"}

GROUP = {
    "lod0RoofEdge": ("屋根の外周線（LOD0）", "bldg:lod0RoofEdge"),
    "lod1Solid": ("箱形の立体（LOD1）", "bldg:lod1Solid"),
    "立体（LOD2〜4）とテクスチャ": ("屋根や壁の形を持つ立体（LOD2〜4）とテクスチャ", "bldg:lod2Solid、bldg:boundedBy 等の立体に係る要素並びに当該建物のテクスチャの定義（app:surfaceDataMember）及び画像"),
    "address": ("住所", "bldg:address"),
    "class": ("建物の分類", "bldg:class"),
    "usage": ("用途", "bldg:usage"),
    "measuredHeight": ("計測高さ", "bldg:measuredHeight"),
    "storeysAboveGround": ("地上階数", "bldg:storeysAboveGround"),
    "storeysBelowGround": ("地下階数", "bldg:storeysBelowGround"),
    "creationDate": ("データの作成日", "core:creationDate"),
    "name": ("名称", "gml:name"),
    "キーと値": ("拡張属性（キーと値の組）", "uro:extendedAttribute、uro:keyValuePairAttribute 又は uro:bldgKeyValuePairAttribute"),
    "品質属性": ("データ品質属性（出典・精度・LOD の種類など）", "uro:buildingDataQualityAttribute 又は uro:bldgDataQualityAttribute"),
    "建物ID属性": ("建物 ID の属性", "uro:buildingIDAttribute"),
    "建物詳細": ("建物の詳細属性（用途地域、建蔽率・容積率、調査年など）", "uro:buildingDetails、uro:buildingDetailAttribute 又は uro:bldgDetailAttribute"),
    "不動産ID": ("不動産 ID の属性", "uro:buildingRealEstateIDAttribute 又は uro:bldgRealEstateIDAttribute"),
}
RISK = {"RiverFloodingRiskAttribute": "洪水浸水想定", "HighTideRiskAttribute": "高潮浸水想定", "LandSlideRiskAttribute": "土砂災害警戒区域",
        "TsunamiRiskAttribute": "津波浸水想定", "InlandFloodingRiskAttribute": "内水浸水想定"}

# 区分ごと：（概要に入れる句、変更内容の説明、判定基準）
KIND = {
    "GROUPADD": ("当該属性が新たに記載された", "変更前の公式データに当該属性の記載がなく、変更後の公式データに記載がある建物について、当該属性を追加します。", "変更前に当該要素がなく、変更後に当該要素があること。"),
    "GROUPDEL": ("当該属性の記載がなくなった", "変更前の公式データに当該属性の記載があり、変更後の公式データに記載がない建物について、当該属性を削除します。", "変更前に当該要素があり、変更後に当該要素がないこと。"),
    "RENAME": ("要素名のみが改められた", "属性を格納する要素の名称のみが改められ、その内部の項目及び値に変更がない建物について、変更後の記載に置き換えます。", "属性を格納する要素（プロパティ及びクラス）の名称が異なり、その内部の項目の位置及び値がすべて同一であること。"),
    "LEAFRENAME": ("項目の名称のみが改められた", "項目の名称のみが改められ、値に変更がない建物について、変更後の記載に置き換えます。", "項目の名称の相違が、対応表（aliases.json）に定める対応に該当し、値が同一であること。"),
    "MOVE": ("項目の位置のみが改められた", "項目が属性の内部の別の位置に移り、値に変更がない建物について、変更後の記載に置き換えます。", "同一の名称の項目が異なる位置にあり、値の集合が同一であること。"),
    "LODSPLIT": ("項目が LOD ごとの項目に分けられた", "一の項目が LOD ごとの項目（…Lod0〜…Lod4）に分けられ、分けられた先の値がすべて元の値と同一である建物について、変更後の記載に置き換えます。", "変更前の項目 X に対し、変更後に X に Lod0〜Lod4 を付した項目があり、その値がすべて X の値と同一であること。"),
    "NUMFMT": ("数値の記載方法のみが改められた", "数値としては同一で、記載方法（小数の桁の表し方）のみが異なる建物について、変更後の記載に置き換えます。", "変更前後の値が数値として等しく、文字列が異なること（例：546.00 と 546）。"),
    "CODESAME": ("コードが同一の意味の別のコードに改められた", "コードの値は異なるが、各年度のコードリストにおける説明が同一である建物について、変更後の記載に置き換えます。", "変更前後のコードが異なり、各年度のコードリストにおける説明が同一であること。"),
    "UNKNOWN": ("不明又は未作成を示す値の記載が改められた", "不明又は未作成を示す値（9999 等）が新たに記載され、又は記載されなくなった建物について、変更後の記載に置き換えます。", "一方が 9999 若しくは -9999 で他方が 0 であること、又は一方の年度にのみ記載された項目の値が 9999、-9999 若しくはコードリストにおいて未作成、不明等を示すコードであること。"),
    "SCALE": ("比率と百分率との間で記載が改められた", "比率による記載（例：0.8）と百分率による記載（例：80）とが入れ替わった建物について、変更後の記載に置き換えます。示される量は同一です。", "変更前後の値の一方が、他方のちょうど 100 倍であること。"),
    "ROUND": ("値が丸められた", "値が、より少ない小数桁に丸められた建物について、変更後の記載に置き換えます。", "変更後の値が、変更前の値をより少ない小数桁に丸めた値（四捨五入又は偶数丸め）と等しいこと。"),
    "VALUE": ("値が変更された", "値が変更された建物について、変更後の記載に置き換えます。", "変更前後の値が異なり、記載方法、コードの付け替え、不明値、百分率及び丸めのいずれの区分にも該当しないこと。"),
    "ADD": ("項目が新たに記載された", "当該属性の内部に、新たに値が記載された項目がある建物について、変更後の記載に置き換えます。", "変更後にのみ記載された項目があること（不明値、位置の変更及び LOD ごとの項目への分割に該当するものを除く。）。"),
    "DELETE": ("項目の記載がなくなった", "当該属性の内部に、記載がなくなった項目がある建物について、変更後の記載に置き換えます。", "変更前にのみ記載された項目があること（不明値、位置の変更及び LOD ごとの項目への分割に該当するものを除く。）。"),
    "STRUCT": ("要素の構成のみが改められた", "項目及び値はすべて同一で、要素の構成のみが異なる建物について、変更後の記載に置き換えます。", "項目の位置及び値がすべて同一で、要素の入れ子のみが異なること。"),
    "INSTADD": ("想定の区域が新たに記載された", "災害リスクに係る想定の区域（想定の種類及び規模の組）が新たに記載された建物について、変更後の記載に置き換えます。", "想定を示すコード（uro:description）及び規模（uro:scale）の組が、変更後にのみあること。"),
    "INSTDEL": ("想定の区域の記載がなくなった", "災害リスクに係る想定の区域（想定の種類及び規模の組）の記載がなくなった建物について、変更後の記載に置き換えます。", "想定を示すコード（uro:description）及び規模（uro:scale）の組が、変更前にのみあること。"),
    "SPLITFMT": ("要素への分け方のみが改められた", "住所の文字列は同一で、都道府県、区及び町名を格納する要素への分け方のみが異なる建物について、変更後の記載に置き換えます。", "住所の内部の文字列をすべて連結したものが、変更前後で同一であること。"),
    "IDONLY": ("面の識別子のみが付け替えられた", "形状は同一で、面に付された識別子（gml:id）のみが異なる建物について、変更後の記載に置き換えます。", "gml:id 及び参照（xlink:href）を除き、変更前後の記載が同一であること。"),
    "SRSONLY": ("座標参照系を示す属性の記載のみが改められた", "形状は同一で、座標参照系を示す属性（srsName 及び srsDimension）の記載のみが異なる建物について、変更後の記載に置き換えます。", "gml:id、参照（xlink:href）、srsName 及び srsDimension を除き、変更前後の記載が同一であること。"),
    "FACES": ("座標以外の記載のみが改められた", "頂点はすべて同一で、座標以外の記載（面の並び、境界面に付された作成日等の要素、属性）のみが異なる建物について、変更後の記載に置き換えます。", "頂点（緯度、経度及び高さ）の集合が変更前後で同一であり、gml:id、参照及び座標参照系を示す属性以外にも記載の相違があること。"),
    "ZROUND": ("高さのみが丸められた", "平面位置は同一で、高さが、より少ない小数桁に丸められた建物について、変更後の記載に置き換えます。", "変更前後で平面の頂点（緯度及び経度）の集合が同一であり、高さの相違がすべて「より少ない小数桁への丸め」（四捨五入又は偶数丸め）に該当すること。"),
    "ZVALUE": ("高さのみが変更された", "平面位置は同一で、高さが変更された建物について、変更後の記載に置き換えます。", "変更前後で平面の頂点（緯度及び経度）の集合が同一であり、高さが異なること（すべての相違が丸めに該当するものを除く。）。"),
    "XYROUND": ("座標が丸められた", "頂点の数及び並びは同一で、座標が、より少ない小数桁に丸められた建物について、変更後の記載に置き換えます。", "頂点の数及び並びが同一であり、座標の相違がすべて「より少ない小数桁への丸め」に該当すること。"),
    "XYMOVE": ("頂点の位置が変更された", "頂点の数は同一で、平面位置が異なる建物について、変更後の記載に置き換えます。", "頂点の数が同一であり、平面の座標が異なること（すべての相違が丸めに該当するものを除く。）。"),
    "RESHAPE": ("形状が作り直された", "頂点の数が異なる建物（形状が作り直されたもの）について、変更後の記載に置き換えます。", "頂点の数が変更前後で異なること。"),
    "TEXTURE": ("テクスチャのみが変更された", "立体の形状は同一で、テクスチャ（表面の画像及びその貼り方）のみが異なる建物について、変更後の記載に置き換えます。", "立体に係る記載が同一であり、テクスチャの定義又は画像の内容が異なること。"),
    "MIXED": ("複数の区分の変更が重なる", "同一の建物の同一の属性に、複数の区分の変更が重なる建物について、変更後の記載に置き換えます。属性は建物ごとに一括して置き換えるため、区分ごとに分けず、一件として反映しています。", "同一の建物の同一の属性に、2以上の区分が該当すること。区分の組合せ及び棟数は、「4　対象件数」のとおりです。"),
}
COMPARE = "比較に当たっては、要素名の名前空間、codeSpace、前後の空白及び子要素の並び順の相違は、差として扱っていません。"


def group_name(key):
    if key in GROUP:
        return GROUP[key]
    m = re.fullmatch(r"汎用属性「(.+)」", key)
    if m:
        return (f"汎用属性「{m.group(1)}」", f"汎用属性（gen:stringAttribute 等）のうち、名称が「{m.group(1)}」であるもの")
    m = re.fullmatch(r"災害リスク：(.+)", key)
    if m:
        return (f"災害リスク（{RISK.get(m.group(1), m.group(1))}）", f"uro:buildingDisasterRiskAttribute 又は uro:bldgDisasterRiskAttribute のうち、{m.group(1)} に係るもの")
    return (key, key)


def title(key, code, label, breakdown=()):
    if code == "MIXED" and len(breakdown) == 1:
        label = breakdown[0][0]          # 区分の組合せが1通りのみの場合は、その組合せを題名とする
    return f"{group_name(key)[0]}：{label}"


def _items(lines):
    """文の列を、（1）（2）… の項目にする（1件のみの場合は番号を付けない）。"""
    if len(lines) == 1:
        return [lines[0], ""]
    out = []
    for i, l in enumerate(lines, 1):
        out += [f"（{i}）{l}", ""]
    return out


def _change_table(trans):
    rows = []
    for e, n in trans:
        m = re.fullmatch(r"(.*?)：(.*) → (.*)", e)
        if m:
            rows.append(f"| {m.group(1)} | {m.group(2)} | {m.group(3)} | {n:,} |")
        else:
            m2 = re.fullmatch(r"(.*) → (.*)", e)
            rows.append(f"| | {m2.group(1)} | {m2.group(2)} | {n:,} |" if m2 else f"| | {e} | | {n:,} |")
    return ["| 項目 | 変更前 | 変更後 | 棟数 |", "|---|---|---|---:|"] + rows


def _bins(values, edges, unit):
    out, prev = [], None
    for hi, name in edges:
        n = sum(1 for v in values if (prev is None or v > prev) and v <= hi)
        if n:
            out.append(f"| {name} | {n:,} |")
        prev = hi
    n = sum(1 for v in values if v > edges[-1][0])
    if n:
        out.append(f"| {edges[-1][1].replace('以下', '').strip()}超 | {n:,} |")
    return out


def _metric_tables(metrics):
    lines = []
    dz = [v for v in metrics.get("dz", []) if v > 0]
    if dz:
        lines += ["高さの差の最大値（建物ごと）の分布は、下表のとおりです。", "", "| 高さの差 | 棟数 |", "|---|---:|"]
        lines += _bins(dz, [(0.05, "0.05m 以下"), (0.1, "0.05m 超 0.1m 以下"), (1.0, "0.1m 超 1m 以下"), (10.0, "1m 超 10m 以下")], "m") + [""]
    dxy = [v for v in metrics.get("dxy", []) if v > 0]
    if dxy:
        lines += ["平面位置の差の最大値（建物ごと）の分布は、下表のとおりです。", "", "| 平面位置の差 | 棟数 |", "|---|---:|"]
        lines += _bins(dxy, [(0.001, "1mm 以下"), (0.01, "1mm 超 1cm 以下"), (0.1, "1cm 超 10cm 以下"), (1.0, "10cm 超 1m 以下"), (10.0, "1m 超 10m 以下")], "m") + [""]
    return lines


def _sections(parts):
    """[(見出し, 行の列)] を、番号つきの節にする（内容のない節は省き、番号を詰める）。"""
    out, i = [], 0
    for head, lines in parts:
        if not lines:
            continue
        i += 1
        while lines and lines[-1] == "":
            lines = lines[:-1]
        out += [f"## {i}　{head}", ""] + lines + [""]
    return "\n".join(out).rstrip() + "\n"


def body(old, new, key, code, label, n, breakdown, examples, trans, metrics, siblings):
    """属性・区分ごとの段階の本文。"""
    name, target = group_name(key)
    phrase, detail, rule = KIND[code]
    shown = title(key, code, label, breakdown).split("：", 1)[1]
    back, care = C.lookup(old, new, key, code)
    p2 = [detail, "", f"対象の要素：{target}", ""]
    if trans and code not in ("GROUPADD", "GROUPDEL") and not metrics.get("n"):
        p2 += ["主な変更内容（棟数の多い順）は、下表のとおりです。", ""] + _change_table(trans) + [""]
    p2 += _metric_tables(metrics)
    if examples:
        p2 += ["変更の例は、下表のとおりです。", "", "| 建物 ID | 変更内容 |", "|---|---|"]
        p2 += [f"| {bid} | {'<br>'.join(c.replace('|', '｜') for c in dict.fromkeys(ch))} |" for bid, ch in examples] + [""]
    p4 = [f"本件の対象は、{n:,} 棟です。", ""]
    if code == "MIXED" and len(breakdown) > 1:
        p4 += ["区分の組合せごとの棟数は、下表のとおりです。", "", "| 区分の組合せ | 棟数 |", "|---|---:|"] + [f"| {c} | {v:,} |" for c, v in breakdown] + [""]
    if len(siblings) > 1:
        p4 += [f"「{name}」に係る変更は、下表のとおり区分して反映しています。", "", "| 区分 | 棟数 |", "|---|---:|"]
        p4 += [f"| {lab}{'（本件）' if c == code else ''} | {v:,} |" for c, lab, v in siblings] + [""]
    return _sections([
        ("概要", [f"{NAME[old]}から{NAME[new]}への更新のうち、「{name}」について、{phrase}建物を対象として、当該要素を{NAME[new]}の公式データの記載に置き換えるものです。"]),
        ("変更内容", p2),
        ("経緯及び背景", _items(back) if back else []),
        ("対象件数", p4),
        ("利用上の留意事項", _items(care) if care else []),
        ("判定基準", _rules(code, shown, rule, breakdown)),
        ("検証及び記録", _items(["対象建物の一覧は、本件の記録（`manifest.csv`）のとおりです。",
                                 f"{NAME[new]}に係るすべての変更を反映した状態と、{NAME[new]}の公式データとを比較し、内容に差がないことを確認しています（最後の段階の記録 `check_before_F.json`）。"])),
    ])


def _rules(code, shown, rule, breakdown):
    lines = ["次に該当する建物を対象としています。", "", f"- {shown if code != 'MIXED' else '複数の区分に該当するもの'}：{rule}", ""]
    if code == "MIXED":
        import kinds as K
        by_label = {v: k for k, v in K.LABEL.items()}
        seen = []
        for combo, _ in breakdown:
            for lab in combo.split("＋"):
                if lab in by_label and by_label[lab] not in seen:
                    seen.append(by_label[lab])
        if seen:
            lines += ["各区分の判定基準は、次のとおりです。", ""] + [f"- {K.LABEL[c]}：{KIND[c][2]}" for c in sorted(seen, key=K.ORDER.index)] + [""]
    return lines + [COMPARE]


FIXED = {
    "filename": ("ファイル名の変更", "建物ファイルの名称を、{new}の公式データの名称に合わせて変更するものです。ファイルの内容に変更はありません。",
                 ["{detail}"], "対象は、{n:,} ファイルです。"),
    "head": ("ファイル冒頭（名前空間の宣言・スキーマの場所）", "各建物ファイルの冒頭（XML 宣言並びに名前空間の宣言及びスキーマの場所を記載したルート要素の開始タグ）を、{new}の公式データの記載に置き換えるものです。建物の記載に変更はありません。",
             ["以降の変更において{new}の公式データの要素を反映するため、最初に行うものです。"], "対象は、{n:,} ファイルです。"),
    "removed": ("建物の消滅", "{new}の公式データに対応する建物がない建物を、削除するものです。当該建物のテクスチャの定義及び使用されなくなった画像も、併せて削除します。",
                [], "対象は、{n:,} 棟です。"),
    "gml-id": ("建物の gml:id の変更", "対応する建物の gml:id（建物の要素に付された識別子）を、{new}の公式データの値に変更するものです。",
               ["建物の内部の面に付された gml:id は、形状に係る変更において、要素ごと置き換えます。"], "対象は、{n:,} 棟です。"),
    "added": ("建物の新規", "{old}の公式データに対応する建物がない建物（階を示す地物等、建物以外の地物を含む。）を、追加するものです。当該建物のテクスチャの定義及び画像も、併せて追加します。",
              ["追加する建物は、{new}の公式データにおいて当該建物が格納されている4次メッシュのファイルの末尾に記載します。"], "対象は、{n:,} 件です。"),
}
PAIRING = "建物の対応は、建物 ID が一致し、かつ、平面形状が重なること等の所定の規則によっています（同一の建物であることを示すものではありません。）。"


def fixed(kind, old, new, n, detail=""):
    """ファイル名・冒頭・消滅・gml:id・新規の段階の題名と本文。"""
    t, summary, extra, count = FIXED[kind]
    f = lambda s: s.format(old=NAME[old], new=NAME[new], n=n, detail=detail)
    key = {"gml-id": "gml:id"}.get(kind, kind)
    back, care = C.lookup(old, new, key)
    p2 = [f(x) for x in extra if f(x)]
    if kind in ("removed", "added", "gml-id") and (old, new) != ("2022", "2023"):
        p2.append(PAIRING)
    return t, _sections([
        ("概要", [f(summary)]),
        ("変更内容", _items(p2) if p2 else []),
        ("経緯及び背景", _items(back) if back else []),
        ("対象件数", [f(count)]),
        ("利用上の留意事項", _items(care) if care else []),
        ("検証及び記録", _items(["対象の一覧は、本件の記録（`manifest.csv`）のとおりです。",
                                 f"{NAME[new]}に係るすべての変更を反映した状態と、{NAME[new]}の公式データとを比較し、内容に差がないことを確認しています（最後の段階の記録 `check_before_F.json`）。"])),
    ])


def finish(old, new, differences, moved, reordered=None):
    """最後の段階（仕上げ）の題名と本文。"""
    t = f"仕上げ：{NAME[new]}の公式データの記述に置き換え"
    p2 = ["本件により変更されるのは、次の事項のみです。値の変更はありません。", "",
          "- 要素の並び順、空白及び改行の記載",
          "- 4次メッシュのファイル間における建物の配置",
          "- 各ファイルの範囲（gml:boundedBy）"]
    p4 = [f"別の4次メッシュのファイルへ移る建物は、{moved:,} 棟です。"]
    return t, _sections([
        ("概要", [f"{NAME[old]}から{NAME[new]}への変更をすべて反映した状態を、{NAME[new]}の公式データの記載そのものに置き換えるものです。"]),
        ("変更内容", p2),
        ("経緯及び背景", _items(["これまでの変更は、対応する建物の要素を一つずつ置き換えたものであるため、要素の並び順等が公式データと異なります。本件は、これを公式データの記載に一致させるものです。",
                                 f"本件の後の状態は、{NAME[new]}のリリースの元となります（隣接区の建物を加えて3次メッシュのファイルに組み立てたものが、公式データと完全に一致します。）。"])),
        ("対象件数", p4),
        ("検証及び記録", _items([f"本件に先立ち、これまでの変更をすべて反映した状態と、{NAME[new]}の公式データとを比較し、内容の差が {differences} 件であることを確認しています（本件の記録 `check_before_F.json`）。",
                                 "当該比較に当たっては、要素の並び順、空白及び改行、名前空間の版、参照先の記載並びに4次メッシュのファイル間の配置及び範囲の相違は、差として扱っていません。"])),
    ])

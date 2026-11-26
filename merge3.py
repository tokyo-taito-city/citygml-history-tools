"""4次メッシュの建物 GML と台帳から、公式の3次メッシュの建物 GML を組み立てる（標準ライブラリのみ）。

  python3 merge3.py <出力ディレクトリ>                     # データのリポジトリのルートで実行（リリースのタグを取り出した状態）
  python3 merge3.py --repo <リポジトリ> <出力ディレクトリ>
  （--move-images を付けると、画像を写さずに移す。取り出した一時的なフォルダから組み立てるとき用）

台帳 provenance/release/ledger/<3次メッシュ>.json は、公式のファイルの先頭・範囲（gml:boundedBy）・テクスチャの定義の前後・末尾のバイト列と、
テクスチャの定義（appearanceMember）が建物の前か後ろか、
建物（core:cityObjectMember）とテクスチャの定義（app:surfaceDataMember）が公式の並びでどの4次メッシュのファイルにあるかを持つ。
4次メッシュのファイルの中では公式の並びを保っているので、台帳の順に取り出せば公式のファイルとバイト一致する。
テクスチャの画像（<3次メッシュ>_bldg_6697_appearance/）はそのまま出力にコピーする。
"""
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = re.compile(rb"<core:CityModel[^>]*>(\r?\n)([ \t]+)<")  # 改行と字下げの単位はファイルごとに読み取る（2023-v3 の 53394633 は CRLF・空白2つ）


def layout(raw):
    m = ROOT.search(raw)
    if m is None:
        raise ValueError("ルート直下の子要素がない")
    return m.group(1), m.group(2)


def tag_of(chunk):
    a = chunk.index(b"<") + 1
    return chunk[a:chunk.index(b">", a)].split()[0].decode()


def split_top(raw):
    """(先頭, [ルート直下の子要素のバイト列…], 末尾)。各要素は直前の改行・字下げを含む。"""
    nl, ind = layout(raw)
    end = raw.rindex(nl + b"</core:CityModel>")
    starts = [m.start() for m in re.finditer(re.escape(nl + ind) + rb"<(?!/)", raw[:end])]
    if not starts:
        raise ValueError("ルート直下の子要素がない")
    chunks = [raw[a:b] for a, b in zip(starts, starts[1:] + [end])]
    for c in chunks:
        t = tag_of(c)
        if not c.rstrip().endswith(f"</{t}>".encode()):
            raise ValueError(f"要素の区切りが想定外：{t}")
    return raw[:starts[0]], chunks, raw[end:]


def split_appearance(chunk, nl, ind):
    """appearanceMember を (前, [surfaceDataMember…], 後) に分ける。"""
    if chunk.count(b"<app:Appearance>") != 1:
        raise ValueError("appearanceMember に Appearance が1つでない")
    starts = [m.start() for m in re.finditer(re.escape(nl + ind * 3 + b"<app:surfaceDataMember>"), chunk)]
    end = chunk.rindex(nl + ind * 2 + b"</app:Appearance>")
    if len(starts) != chunk.count(b"<app:surfaceDataMember>"):
        raise ValueError("surfaceDataMember の字下げが想定外")
    if not starts:
        return chunk[:end], [], chunk[end:]
    return chunk[:starts[0]], [chunk[a:b] for a, b in zip(starts, starts[1:] + [end])], chunk[end:]


def parts(raw):
    """4次メッシュのファイルを (建物の列, テクスチャの定義の列) に分ける。"""
    _, chunks, _ = split_top(raw)
    nl, ind = layout(raw)
    members, sdms = [], []
    for c in chunks:
        t = tag_of(c)
        if t == "core:cityObjectMember":
            members.append(c)
        elif t == "app:appearanceMember":
            sdms.extend(split_appearance(c, nl, ind)[1])
        elif t != "gml:boundedBy":
            raise ValueError(f"想定外の要素：{t}")
    return members, sdms


def assemble(ledger, bldg):
    """台帳1つと4次メッシュのファイルのあるディレクトリから、3次メッシュのファイルのバイト列を作る。"""
    m3, suffix = ledger["mesh3"], ledger["suffix"]
    queues = {}
    for d in sorted(set(ledger["members"] + ledger["sdms"])):
        members, sdms = parts((bldg / f"{m3}{d}{suffix}").read_bytes())
        queues[d] = [iter(members), iter(sdms)]
    app = []
    if ledger["app_prefix"] is not None:
        app = [ledger["app_prefix"].encode()] + [next(queues[d][1]) for d in ledger["sdms"]] + [ledger["app_suffix"].encode()]
    members = [next(queues[d][0]) for d in ledger["members"]]
    after = ledger.get("app_after_members", False)
    out = [ledger["head"].encode(), ledger["bounded_by"].encode()] + (members + app if after else app + members)
    for d, (mi, si) in queues.items():
        if next(mi, None) is not None or next(si, None) is not None:
            raise ValueError(f"{m3}{d}{suffix}：台帳にない要素が残っている")
    out.append(ledger["tail"].encode())
    return b"".join(out)


def locate(root):
    """リポジトリの中の、建物のフォルダと台帳のフォルダ。4dcitygml.json の data_dirs があればその下。なければ直下の udx、それもなければ <フォルダ>/udx/bldg が1つだけあるフォルダ。"""
    data = root
    cfg = root / "4dcitygml.json"
    found = sorted(p.parent.parent for p in root.glob("*/udx/bldg") if p.is_dir())
    if cfg.exists() and (json.loads(cfg.read_text(encoding="utf-8")).get("data_dirs") or []):
        data = root / json.loads(cfg.read_text(encoding="utf-8"))["data_dirs"][0]
    elif not (root / "udx" / "bldg").is_dir() and len(found) == 1:
        data = found[0]
    ledger = root / "provenance" / "release" / "ledger"
    if not ledger.is_dir():
        ledger = root / "release" / "ledger"
    return data / "udx" / "bldg", ledger


def main():
    args = sys.argv[1:]
    move = "--move-images" in args        # 画像を写さずに移す（元のフォルダが一時的なものであるとき。ディスクの節約）
    args = [a for a in args if a != "--move-images"]
    root = Path.cwd()
    if len(args) == 3 and args[0] == "--repo":
        root, args = Path(args[1]).resolve(), args[2:]
    if len(args) != 1:
        sys.exit(__doc__)
    bldg, ledger_dir = locate(root)
    ledgers = sorted(ledger_dir.glob("*.json"))
    if not ledgers:
        sys.exit(f"台帳がない：{ledger_dir}（リリースのタグを取り出してから実行する）")
    dst = Path(args[0]) / "udx" / "bldg"
    dst.mkdir(parents=True, exist_ok=True)
    for p in ledgers:
        ledger = json.loads(p.read_text(encoding="utf-8"))
        data = assemble(ledger, bldg)
        sha = hashlib.sha256(data).hexdigest()
        name = ledger["mesh3"] + ledger["suffix"]
        (dst / name).write_bytes(data)
        ok = "一致" if sha == ledger["sha256"] else "不一致"
        print(f"{name} {len(data):,} バイト sha256 {sha[:16]} 台帳の公式の値と{ok}")
        if sha != ledger["sha256"]:
            sys.exit(1)
    for d in sorted(bldg.glob("*_appearance")):
        if move:
            shutil.move(str(d), str(dst / d.name))
        else:
            shutil.copytree(d, dst / d.name, dirs_exist_ok=True)


if __name__ == "__main__":
    main()

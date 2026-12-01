"""4dcitygml の導入のための差し替え（小さな zip）を作る。展開済みの一式（taito-official）に上書きして、同じ起動のしかたで続きを行う。

  python3 official/tools/make_intro_patch.py <出力先のフォルダ> --base-manifest <いま区で使っている一式の kit_manifest.json> --expected <導入まで含む正解表>

入れるもの（一式のフォルダ taito-official の下に、同じ名前で上書き・追加する）：
  go.py・replay.py／city_overlay（区の設定と文書の最終形）／city_template_snapshot_v3（4dcitygml v3 の雛形。元の city_template_snapshot は残す）／
  expected.json（v2025.0.0 までの手順は前と同じ。最後に導入の1手順が加わる）／手順書.html／kit_manifest.json（一式の全ファイルの一覧。差し替えた分だけ書き換え）。
大きなデータ（prep.git・bin・selftest）は入れない。until.txt は残るが、導入まで含む正解表に差し替わると go.py は最後まで進める。
作る前に確かめること：正解表の v2025.0.0 までの手順とタグが、いまの一式のものと同じ／差し替えるファイルに、出てはいけない文字列がない。
"""
import argparse
import hashlib
import json
import shutil
import sys
import time
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "tools"))
import replay as R  # noqa: E402

KIT = "taito-official"
SKIP = {".DS_Store"}


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out")
    ap.add_argument("--base-manifest", required=True)
    ap.add_argument("--expected", required=True)
    ap.add_argument("--base-expected", default=str(BASE / "handoff" / KIT / "expected.json"), help="いまの一式の正解表（v2025.0.0 まで）")
    ap.add_argument("--name", default="taito-official_patch_intro")
    ap.add_argument("--carry", action="append", default=[], help="前の差し替えの展開済みフォルダ（taito-official）。ここにあって今回入れないファイルも入れる（前の差し替えを当てていない一式にも使えるように）")
    a = ap.parse_args()
    out = Path(a.out).resolve()
    if out.exists():
        sys.exit(f"{out} が既にある。")
    exp, old = json.loads(Path(a.expected).read_text(encoding="utf-8")), json.loads(Path(a.base_expected).read_text(encoding="utf-8"))
    texts = json.loads((BASE / "city_overlay" / "pr_texts.json").read_text(encoding="utf-8"))
    n = len(old["steps"])
    if exp["steps"][:n] != old["steps"] or exp["tags"] != old["tags"] or len(exp["steps"]) != n + 1 or exp["steps"][-1]["title"] != texts["intro_title"]:
        sys.exit("正解表が合わない（v2025.0.0 までの手順・タグがいまの一式と違うか、最後が導入の1手順になっていない）。")
    kit = out / KIT
    kit.mkdir(parents=True)
    put = []      # (一式の中のパス, 元のファイル)
    for name in ("go.py", "replay.py"):
        put.append((name, BASE / "tools" / name))
    for p in sorted((BASE / "city_overlay").rglob("*")):
        if p.is_file() and p.name not in SKIP:
            put.append(("city_overlay/" + p.relative_to(BASE / "city_overlay").as_posix(), p))
    for p in sorted((BASE / "city_template_snapshot").rglob("*")):
        if p.is_file() and p.name not in SKIP:
            put.append(("city_template_snapshot_v3/" + p.relative_to(BASE / "city_template_snapshot").as_posix(), p))
    put.append(("expected.json", Path(a.expected)))
    for p in sorted((BASE / "tools_repo").rglob("*")):      # 道具のリポの中身（名前の変更と、今回の道具を反映したもの）
        if p.is_file() and p.name not in SKIP and "__pycache__" not in p.parts:
            put.append(("tools_repo/" + p.relative_to(BASE / "tools_repo").as_posix(), p))
    put.append(("手順書.html", BASE / "docs" / "作業手順書.html"))
    put.append(("導入と公開の手順書.html", BASE / "docs" / "導入と公開の手順書.html"))
    put.append(("ruleset_main.json", BASE / "ruleset_main.json"))      # ブランチの規則（人が Rulesets の画面で読み込む）
    have = {r for r, _ in put}
    for c in a.carry:      # 前の差し替えだけにあるファイル（例：v5 の start.cmd、自己診断の packed-refs）
        c = Path(c).resolve()
        for p in sorted(c.rglob("*")):
            rel = p.relative_to(c).as_posix()
            if p.is_file() and p.name not in SKIP and rel not in have and rel != "kit_manifest.json":
                put.append((rel, p))
                have.add(rel)
    bad = R.forbidden()
    for rel, src in put:
        if not rel.startswith(("city_template_snapshot_v3/", "tools_repo/", "selftest/")) and rel not in ("go.py", "replay.py", "start_tools.cmd", "start_check.cmd", "start.cmd"):      # 雛形は公開されているもの。スクリプトは検査用の一般の語を含む
            try:
                hit = [l[:80] for l in src.read_text(encoding="utf-8").splitlines() if bad.search(l)]
            except UnicodeDecodeError:
                hit = []
            if hit:
                sys.exit(f"出てはいけない文字列：{rel} {hit[:2]}")
        (kit / rel).parent.mkdir(parents=True, exist_ok=True)
        if src != kit / rel:
            shutil.copyfile(src, kit / rel)
    # 手順書の試験の PR のリンク：導入の後の main の建物データ（最後のリリースの固定点と同じ）から、go.py と同じ方法で建物を選ぶ
    import go as G
    import html as _html
    rel = json.loads((BASE / "releases.json").read_text(encoding="utf-8"))["releases"][-1]["fixed"]
    t = G.test_target(BASE / "prep", f"refs/heads/fixed/{rel}", "udx/bldg")
    cfg = json.loads((BASE / "city_overlay" / "4dcitygml.json").read_text(encoding="utf-8"))
    if t is None:
        sys.exit("試験の PR に使える建物が見つからない")
    doc = kit / "導入と公開の手順書.html"
    d = doc.read_text(encoding="utf-8")
    if "__TEST_PR_URL__" not in d:
        sys.exit("手順書に試験の PR のリンクの置き場所（__TEST_PR_URL__）がない")
    import subprocess as _sp
    raw = _sp.run(["git", "-C", str(BASE / "prep"), "show", f"refs/heads/fixed/{rel}:udx/bldg/{t[0]}"], capture_output=True, check=True).stdout
    at = next(i for i, (x, y) in enumerate(zip(raw, t[3])) if x != y)      # 書き換える値の位置（手で行う場合の行番号）
    line = raw[:at].count(b"\n") + 1
    if f">{t[2]}</bldg:usage>".encode() not in raw.splitlines()[line - 1]:
        sys.exit("手順書の試験用のブランチの行番号の計算が合わない")
    for k, v in (("__TEST_PR_URL__", _html.escape(G.test_pr_url(cfg["repo"], texts, t[1], t[2]))), ("__TEST_FILE__", t[0]), ("__TEST_LINE__", str(line)),
                 ("__TEST_ID__", t[1]), ("__TEST_OLD__", t[2])):
        d = d.replace(k, v)
    if "__TEST_" in d:
        sys.exit("手順書に置き換えていない __TEST_ が残っている")
    doc.write_text(d, encoding="utf-8")
    import make_handoff as H
    (kit / "start_tools.cmd").write_bytes(H.START.replace('go.py\" %*', 'go.py\" --tools-only %*').encode("ascii"))      # 道具のリポだけを設定する起動
    assert b"--tools-only" in (kit / "start_tools.cmd").read_bytes()
    put.append(("start_tools.cmd", kit / "start_tools.cmd"))
    (kit / "start_check.cmd").write_bytes(H.START.replace('go.py\" %*', 'go.py\" --check %*').encode("ascii"))      # 公開の後の確かめ（読み取るだけ）
    assert b"--check" in (kit / "start_check.cmd").read_bytes()
    put.append(("start_check.cmd", kit / "start_check.cmd"))
    man = json.loads(Path(a.base_manifest).read_text(encoding="utf-8"))
    files = {f["path"]: f for f in man["files"]}
    changed, added = [], []
    for rel, _ in put:
        e = {"path": rel, "bytes": (kit / rel).stat().st_size, "sha256": sha(kit / rel)}
        if rel not in files:
            added.append(rel)
        elif files[rel]["sha256"] != e["sha256"]:
            changed.append(rel)
        files[rel] = e
    lst = [files[k] for k in sorted(files)]
    kit_id = hashlib.sha256(json.dumps(lst, sort_keys=True).encode()).hexdigest()[:16] + time.strftime("-%Y%m%d%H%M")
    (kit / "kit_manifest.json").write_bytes((json.dumps({"id": kit_id, "files": lst}, ensure_ascii=False) + "\n").encode("utf-8"))
    z = out / f"{a.name}.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(kit.rglob("*")):
            if p.is_file():
                zf.write(p, f"{KIT}/{p.relative_to(kit).as_posix()}")
    with zipfile.ZipFile(z) as zf:
        if zf.testzip():
            sys.exit("zip の検査に失敗")
    print(f"{z}：{z.stat().st_size / 1024:.0f} KB、{len(put) + 1} ファイル（変更 {len(changed)}、追加 {len(added)}）、手順 {len(exp['steps'])}、一式の番号 {kit_id}")
    print("変更：" + "、".join(changed))
    print("追加：" + "、".join(x for x in added if not x.startswith("city_template_snapshot_v3/")) + f"、city_template_snapshot_v3/（{sum(1 for x in added if x.startswith('city_template_snapshot_v3/'))} ファイル）")


if __name__ == "__main__":
    main()

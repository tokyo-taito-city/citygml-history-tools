"""建物1棟の履歴を、段階の記録（provenance/yearly/）とコミットから取り出す（Python 3 の標準ライブラリと git のみ）。
データのリポジトリ（tokyo-taito-city/citygml）の clone の中で実行する。

  python3 history.py 13106-bldg-12345              # main の最新の建物を buildingID で指定
  python3 history.py bldg_xxxx --diff              # gml:id で指定。各段階の建物の記述の差分も表示
  python3 history.py 13106-bldg-12345 --at v2024.0.0 --html 履歴.html

指定した版（--at、既定は main）の建物から、main の PR のマージ（first-parent）を新しい順にたどり、各段階の記録
provenance/yearly/<境界>/<番号>_<名前>/manifest.csv に載っている段階を集める。段階の記録の gml:id の対応（gml:id の変更、
形による対応）をたどるので、gml:id が変わっても追える。対応のない「新規」で系列の始まりとする。
2022→2023 は全面の作り直し（全削除・全追加）なので、2023年度より前にはつながらない。
建物の対応は宣言した規則（ID の一致と形の重なり）によるもので、同じ建物であることを主張するものではない。
テクスチャの定義（appearanceMember の中）は差分に含めない。
"""
import argparse
import csv
import difflib
import html
import io
import re
import subprocess
import sys


def git(*args, binary=False):
    r = subprocess.run(["git", *args], capture_output=True)
    if r.returncode:
        sys.exit(r.stderr.decode())
    return r.stdout if binary else r.stdout.decode()


def member_at(commit, gml_id):
    """commit の中から gml:id の建物の cityObjectMember を探して (ファイル, バイト列) を返す。"""
    hits = git("grep", "-l", "-F", f'gml:id="{gml_id}"', commit, "--", "*/udx/bldg/*.gml").split()
    for h in hits:
        path = h.split(":", 1)[1]
        raw = git("show", f"{commit}:{path}", binary=True)
        i = raw.find(f'<bldg:Building gml:id="{gml_id}"'.encode())
        if i < 0:
            continue
        a = raw.rfind(b"<core:cityObjectMember>", 0, i)
        a = raw.rfind(b"\n", 0, a) + 1
        z = raw.find(b"</core:cityObjectMember>", i) + len(b"</core:cityObjectMember>")
        return path, raw[a:z]
    return None, None


def resolve(ref, key):
    """buildingID または gml:id から、ref の時点の gml:id を求める。"""
    if not key.startswith("13106-"):
        return key
    needle = f">{key}<"
    for h in git("grep", "-l", "-F", needle, ref, "--", "*/udx/bldg/*.gml").split():
        raw = git("show", f"{ref}:{h.split(':', 1)[1]}", binary=True)
        i = raw.find(needle.encode())
        b = raw.rfind(b'<bldg:Building gml:id="', 0, i)
        return re.match(rb'<bldg:Building gml:id="([^"]+)"', raw[b:]).group(1).decode()
    sys.exit(f"{ref} に {key} の建物がない")


def events(ref, gml_id):
    ids = {gml_id}
    out = []
    commits = git("rev-list", "--first-parent", ref).split()
    for c in commits:
        parents = git("rev-list", "--parents", "-n", "1", c).split()[1:]
        if not parents:
            continue
        names = git("diff-tree", "--no-commit-id", "-r", "--name-only", parents[0], c, "--", "provenance/yearly").split("\n")
        mans = sorted({n for n in names if n.endswith("/manifest.csv")})
        if not mans:
            continue
        title = git("log", "-1", "--format=%b", c).strip().splitlines()
        title = title[0] if title else git("log", "-1", "--format=%s", c).strip()
        for man in mans:
            rows = list(csv.DictReader(io.StringIO(git("show", f"{c}:{man}"))))
            hit = [r for r in rows if r["gml_id_old"] in ids or r["gml_id_new"] in ids]
            if not hit:
                continue
            for r in hit:
                if r["gml_id_old"]:
                    ids.add(r["gml_id_old"])
                if r["gml_id_new"]:
                    ids.add(r["gml_id_new"])
            r = hit[0]
            out.append({"commit": c, "parent": parents[0], "title": title, "boundary": man.split("/")[2],
                        "action": r["action"], "buildingID": r["buildingID"], "old": r["gml_id_old"], "new": r["gml_id_new"], "file": r["file"]})
            if r["action"].startswith("新規"):
                return list(reversed(out)), "新規"
    return list(reversed(out)), "記録の始まり"


def version_of(c):
    t = subprocess.run(["git", "describe", "--tags", "--contains", c], capture_output=True, text=True).stdout.strip()
    return t.split("~")[0].split("^")[0] if t else "（未リリース）"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("building", help="buildingID（13106-bldg-…）または gml:id")
    ap.add_argument("--at", default="main", help="建物を指定する時点（ブランチ・タグ。既定 main）")
    ap.add_argument("--diff", action="store_true", help="各段階の建物の記述の差分を表示")
    ap.add_argument("--html", help="結果を HTML に書き出す")
    a = ap.parse_args()
    gid = resolve(a.at, a.building)
    evs, start = events(a.at, gid)
    lines = [f"建物 {a.building}（{a.at} の gml:id {gid}）の履歴：{len(evs)} 段階（始まり：{start}）", ""]
    blocks = []
    for e in evs:
        lines.append(f"- {version_of(e['commit'])}  {e['title']}  [{e['action']}]  {e['buildingID']}  {e['file']}  {e['commit'][:10]}")
        if a.diff or a.html:
            old_id, new_id = e["old"] or e["new"], e["new"] or e["old"]
            _, before = member_at(e["parent"], old_id) if not e["action"].startswith("新規") else (None, b"")
            _, after = member_at(e["commit"], new_id) if e["action"] != "消滅" else (None, b"")
            d = list(difflib.unified_diff((before or b"").decode().splitlines(), (after or b"").decode().splitlines(),
                                          "変更前", "変更後", n=2, lineterm=""))
            blocks.append((e, d))
            if a.diff:
                lines += ["    " + x for x in d[:200]] + (["    …（以下略）"] if len(d) > 200 else [])
    print("\n".join(lines))
    if a.html:
        parts = [f"<!doctype html><meta charset='utf-8'><title>建物の履歴 {html.escape(a.building)}</title>",
                 "<style>body{font-family:sans-serif;margin:16px;max-width:1100px}pre{background:#f6f6f6;padding:8px;overflow-x:auto;font-size:12px}"
                 ".a{color:#0a6b2a}.d{color:#a01818}td,th{padding:2px 8px;text-align:left;border-bottom:1px solid #ddd}</style>",
                 f"<h1>建物 {html.escape(a.building)} の履歴</h1><p>{html.escape(a.at)} の gml:id {html.escape(gid)}。{len(evs)} 段階（始まり：{html.escape(start)}）。"
                 "建物の対応は宣言した規則によるもので、同じ建物であることを主張するものではありません。テクスチャの定義は差分に含めません。</p>",
                 "<table><tr><th>版</th><th>段階</th><th>種類</th><th>ファイル</th></tr>"]
        for e, _ in blocks:
            parts.append(f"<tr><td>{html.escape(version_of(e['commit']))}</td><td>{html.escape(e['title'])}</td><td>{html.escape(e['action'])}</td><td>{html.escape(e['file'])}</td></tr>")
        parts.append("</table>")
        for e, d in blocks:
            body = "\n".join(f"<span class='{'a' if x.startswith('+') else 'd' if x.startswith('-') else ''}'>{html.escape(x)}</span>" for x in d)
            parts.append(f"<h3>{html.escape(e['title'])}（{html.escape(e['action'])}）</h3><pre>{body}</pre>")
        open(a.html, "w", encoding="utf-8").write("\n".join(parts))
        print(f"\n{a.html} に書き出した")


if __name__ == "__main__":
    main()

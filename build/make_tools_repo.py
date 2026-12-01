"""道具のリポジトリ（tokyo-taito-city/citygml-history-tools）の中身を official/tools_repo/ に組み立てる。

  python3 official/tools/make_tools_repo.py

置くもの：使う人向けの merge3.py・history.py、履歴を作った道具（build/）、建物の対応の表と作ったスクリプト（pairs/）、README、LICENSE。
組み立てた後に、内部の文書への参照・個人のパス・名義が残っていないことを検査する。
"""
import csv
import re
import shutil
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DST = BASE / "tools_repo"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from replay import forbidden  # noqa: E402
import paths  # noqa: E402

FORBIDDEN = forbidden()
BUILD = ["split4.py", "stages.py", "kinds.py", "texts.py", "commentary.py", "aliases.json", "aux_tree.py", "replay.py", "go.py", "expected_dry.py", "retext.py",
         "make_handoff.py", "make_intro_patch.py", "make_tools_repo.py", "paths.py", "stages_all.sh", "commit_tree.sh", "fixed_all.sh"]
PAIRS = {"pairs_2020_2022.csv": "2020-v2 → 2022", "pairs_2023_2024.csv": "2023 → 2024", "pairs_2024_2025.csv": "2024 → 2025"}
COLS = ["old_gml_id", "new_gml_id", "old_buildingID", "new_buildingID", "method", "iou", "centroid_m"]

README = """# 台東区 建物3D都市モデル：履歴の道具

[tokyo-taito-city/citygml](https://github.com/tokyo-taito-city/citygml)（台東区の建物の CityGML を共同で保守するリポジトリ）のためのスクリプトです。
データのリポジトリにはスクリプトを置かない決まりのため、こちらに分けています。

運営：台東区 都市づくり部 都市計画課

## 使う人向け（Python 3 の標準ライブラリと git だけで動きます）

データのリポジトリを clone した中で実行します。

```
git checkout v2025.0.0
python3 <このリポジトリ>/merge3.py <出力先>                  # リリースのタグから、公式配布物と同じ3次メッシュのファイルを組み立てる

git checkout main
python3 <このリポジトリ>/history.py 13106-bldg-12345          # 建物1棟が変わった段階の一覧
python3 <このリポジトリ>/history.py 13106-bldg-12345 --diff   # 各段階の記述の差分も表示
python3 <このリポジトリ>/history.py 13106-bldg-12345 --html 履歴.html
```

- `merge3.py`：4次メッシュのファイルと台帳（`provenance/release/ledger/`）から3次メッシュのファイルを組み立て、公式配布物の SHA-256 と一致することを確かめます。
- `history.py`：段階の記録（`provenance/yearly/`）をたどって、その建物が変わった段階を一覧にします。2022年度から2023年度は全面的な作り直しのため、2023年度より前にはつながりません。建物の対応は宣言した規則によるもので、同じ建物であることを主張するものではありません。

## 履歴を作った道具（`build/`）

2020〜2025年度の段階（データのリポジトリの v2025.0.0 までのプルリクエスト）を作ったスクリプトです。第三者が段階の分け方を確かめられるように置いています。
実行には公式配布物（G空間情報センター、`build/releases.json` に URL と SHA-256）と、Python の lxml・shapely が必要です。

| ファイル | 役割 |
|---|---|
| `build/releases.json` | 各版の公式配布物（データセット名、URL、zip の SHA-256、公開日）と、版の並び |
| `build/split4.py` | 公式の3次メッシュのファイルを4次メッシュに分け、台帳を作る（建物の記述はバイト列のまま） |
| `build/aux_tree.py` | 公式配布物のコードリスト・メタデータ・スキーマ・仕様書を取り出す |
| `build/kinds.py` | 差の種類の規則（冒頭に定義の一覧）。厳密な一致だけで決め、許容誤差やしきい値は使わない |
| `build/aliases.json` | 要素名の対応の台帳（宣言した対応だけを「要素名の変更」とする） |
| `build/texts.py` | 段階の題名と説明文（プルリクエストの本文） |
| `build/stages.py` | 隣り合う2つの版ごとに、古い版から新しい版へ、属性と差の種類ごとの段階を作る。最後に新しい版の公式データとの差が 0 であることを確かめる |
| `build/replay.py` | 段階をプルリクエストとして積み、各年度でリリースを作る |
| `build/stages_all.sh`・`commit_tree.sh`・`fixed_all.sh`・`make_tools_repo.py` | 一括で実行するための補助 |

## 建物の対応（`pairs/`）

古い版と新しい版の建物の対応の表と、それを作ったスクリプトです。

- `pairs/diff_years.py`：対応の規則。①建物 ID が一致し、平面形の重なり（IoU）が 0.5 以上かつ重心の距離が 2m 以内（`method` が `id`）。②残りのうち、平面形の重なりが互いに最大で 0.5 以上（`geom`）。③どちらにも当たらない建物は消滅・新規。
- `pairs/pairs_<古い年度>_<新しい年度>.csv`：対応の表（変更前後の gml:id と建物 ID、方法、IoU、重心の距離）。
- 2020年度の v1 と v2 の間は建物 ID の一致だけで対応づけ、2022年度から2023年度は対応づけていません（全面的な作り直し）。

対応は宣言した規則によるもので、同じ建物であることを主張するものではありません。

## ライセンス

Apache License 2.0（[LICENSE](LICENSE)）。対応の表（`pairs/*.csv`）は、データのリポジトリと同じ条件（PLATEAU の利用条件、CC BY 4.0 と互換）です。

Issue・Pull Request は受け付けていません。データについての提案は [tokyo-taito-city/citygml](https://github.com/tokyo-taito-city/citygml) へお願いします。
"""


def main():
    if DST.exists():
        shutil.rmtree(DST)
    (DST / "build").mkdir(parents=True)
    (DST / "pairs").mkdir()
    for n in ("merge3.py", "history.py"):
        shutil.copy(BASE / "tools" / n, DST / n)
    for n in BUILD:
        shutil.copy(BASE / "tools" / n, DST / "build" / n)
    shutil.copy(BASE / "releases.json", DST / "build" / "releases.json")
    shutil.copy(BASE / "template" / "LICENSE", DST / "LICENSE")
    shutil.copy(paths.PAIRS_SCRIPT, DST / "pairs" / "diff_years.py")
    for n in PAIRS:
        with open(paths.PAIRS / n, encoding="utf-8") as src, open(DST / "pairs" / n, "w", newline="", encoding="utf-8") as out:
            w = csv.writer(out)
            w.writerow(COLS)
            for r in csv.DictReader(src):
                w.writerow([r[c] for c in COLS])
    (DST / "README.md").write_text(README, encoding="utf-8")
    bad = []
    for p in sorted(DST.rglob("*")):
        if p.is_file() and p.suffix in (".py", ".sh", ".json", ".md", ""):
            for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if FORBIDDEN.search(line) and "GENERIC = [" not in line and "帰属行" not in line:
                    bad.append(f"{p.relative_to(DST)}:{i}: {line.strip()[:120]}")
    print(f"{sum(1 for p in DST.rglob('*') if p.is_file())} ファイル、{sum(p.stat().st_size for p in DST.rglob('*') if p.is_file()) / 1e6:.1f} MB")
    print("検査：" + ("合格" if not bad else "要確認"))
    for b in bad:
        print("  ", b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

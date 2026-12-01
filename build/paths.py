"""このリポジトリの外に置いている入力の場所。

場所は、手元の設定ファイル local_paths.json（このリポジトリの根に置く。管理の対象外）で与える。書き方は local_paths.example.json。
設定がないものは、このリポジトリの中の既定の場所（sources/、pairs/）を見る。

  python3 tools/paths.py <名前>     # その場所を表示する（シェルのスクリプトから使う）
"""
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
_CONF = json.loads((BASE / "local_paths.json").read_text(encoding="utf-8")) if (BASE / "local_paths.json").exists() else {}
_DEFAULT = {
    "official_data": "sources",                  # 公式データ（配布の zip と、その展開）を、版ごとのフォルダに置いた場所
    "official_2020v1_repo": "sources/2020-v1.git",   # 2020年度（v1）の公式データを保管した git リポジトリ（タグ official-2020-v1）
    "pairs": "pairs",                            # 建物の対応の表（pairs_<古い版>_<新しい版>.csv）
    "pairs_script": "pairs/diff_years.py",       # 対応の表を作ったスクリプト
}


def get(name):
    return (BASE / _CONF.get(name, _DEFAULT[name])).resolve()


OFFICIAL_DATA, OFFICIAL_2020V1_REPO, PAIRS, PAIRS_SCRIPT = (get(k) for k in ("official_data", "official_2020v1_repo", "pairs", "pairs_script"))

if __name__ == "__main__":
    print(get(sys.argv[1]))

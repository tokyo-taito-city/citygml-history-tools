#!/bin/sh
# 固定点（各版の4次メッシュ・区内／リリース）を作り、準備用リポ prep に置く。各版で組み立て＝公式のバイト一致を確かめる。
set -e
cd "$(dirname "$0")/.."
T=$(python3 tools/paths.py official_data)   # 公式データの場所（local_paths.json）
ONLY="$*"
run() {  # run <名前> <公式の udx/bldg> <メッセージの版>。引数で版を指定したときはその版だけ
  [ -n "$ONLY" ] && ! echo " $ONLY " | grep -q " $1 " && return 0
  B=build/$1; rm -rf $B; mkdir -p $B
  python3 tools/split4.py "$2" $B/main $B/release
  M=$(mktemp -d build/merge.XXXX)
  (cd $B/release && python3 ../../../tools/merge3.py ../../../$M >/dev/null)
  (cd "$2" && find . -type f | sort | xargs shasum -a 256) > $M.off
  (cd $M/udx/bldg && find . -type f | sort | xargs shasum -a 256) > $M.gen
  cmp $M.off $M.gen && echo "$1: 公式と全 $(wc -l < $M.off | tr -d ' ') ファイル一致"
  rm -rf $M $M.off $M.gen
  tools/commit_tree.sh fixed/$1 $B/main "固定点 $1（$3、区内、4次メッシュ）"
  tools/commit_tree.sh release/$1 $B/release "固定点 $1 のリリース（$3、区外を含む全建物、台帳）"
  cp $B/release/split4_report.json build/split4_report_$1.json
  rm -rf $B
}
run 2025 $T/2025/13106_taito-ku_city_2025_citygml_1_op/udx/bldg 2025-v5
run 2024 $T/2024/13106_taito-ku_city_2024_citygml_1_op/udx/bldg 2024-v4
run 2023 $T/2023/13106_taito-ku_pref_2023_citygml_1_op/udx/bldg 2023-v3
run 2022 $T/2022/13100_tokyo23-ku_2022_citygml_1_2_op/udx/bldg 2022-v2
run 2020-v2 $T/2020/13100_tokyo23-ku_2020_citygml_4_2_op/udx/bldg 2020-v2
V1=build/official-2020-v1; rm -rf $V1; mkdir -p $V1
if [ -z "$ONLY" ] || echo " $ONLY " | grep -q " 2020-v1 "; then git -C $(python3 tools/paths.py official_2020v1_repo) archive official-2020-v1 official/udx/bldg | tar -x -C $V1; fi
run 2020-v1 $V1/official/udx/bldg 2020-v1
rm -rf $V1
echo 完了

#!/bin/sh
# 全境界の段階を順に作る。済んだ境界（印のファイルがある）は飛ばすので、途中で止まっても同じコマンドで続きから流せる。
#   sh official/tools/stages_all.sh <記録を置くディレクトリ>
set -u
cd "$(dirname "$0")/../.."
RUN="$1"
for p in "2020-v2 2022" "2020-v1 2020-v2" "2022 2023" "2023 2024" "2024 2025"; do
  set -- $p
  b="$1_$2"
  if [ -f "$RUN/done_$b" ]; then echo "$b は済み"; continue; fi
  echo "=== $b 開始 $(date '+%m-%d %H:%M')" | tee -a "$RUN/stages_all.log"
  if python3 official/tools/stages.py build "$1" "$2" > "$RUN/stages_$b.log" 2>&1; then
    date '+%m-%d %H:%M' > "$RUN/done_$b"
    echo "=== $b 完了 $(date '+%m-%d %H:%M')" | tee -a "$RUN/stages_all.log"
  else
    echo "=== $b 失敗 $(date '+%m-%d %H:%M')（$RUN/stages_$b.log の末尾を見る）" | tee -a "$RUN/stages_all.log"
    exit 1
  fi
done
echo "=== 全境界 完了 $(date '+%m-%d %H:%M')" | tee -a "$RUN/stages_all.log"

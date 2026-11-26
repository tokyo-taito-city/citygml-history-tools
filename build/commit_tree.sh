#!/bin/sh
# 使い方：commit_tree.sh <ブランチ> <データのディレクトリ> <メッセージ>
# データのディレクトリの中身（udx/・release/）をそのまま1コミットにして、準備用リポ prep のブランチに置く（作業ツリーは使わない）。
set -e
D=$(cd "$2" && pwd)
cd "$(dirname "$0")/../prep"
export GIT_INDEX_FILE="$PWD/.git/index-$(echo "$1" | tr / _)"
rm -f "$GIT_INDEX_FILE"
git --work-tree="$D" add -A -- udx $( [ -d "$D/release" ] && echo release )
tree=$(git write-tree)
parent=$(git rev-parse -q --verify "refs/heads/$1" || true)
commit=$(git commit-tree "$tree" ${parent:+-p $parent} -m "$3")
git update-ref "refs/heads/$1" "$commit"
rm -f "$GIT_INDEX_FILE"
echo "$1 $commit tree $tree"

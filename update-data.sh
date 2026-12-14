#!/usr/bin/env bash
# 毎日のルーティン用: 最新の catalog.json と写真を取り込み、新しい物件の追加写真を集め、変更があれば commit して push する。
# 使い方: ./update-data.sh [コミットメッセージ]
set -euo pipefail
cd "$(dirname "$0")"

./sync-data.sh

# 新しい物件だけ、元ページから追加写真（最大5枚）を集める。失敗しても更新は続ける。
if [ -f fetch-gallery.py ]; then
  python3 fetch-gallery.py || echo "写真集めでエラーがありました（データ更新は続けます）" >&2
fi

git add -A data photos gallery
if git diff --cached --quiet; then
  echo "データの変更はありません。"
  exit 0
fi

MSG="${1:-データ更新 $(date '+%Y-%m-%d %H:%M')}"
if ! git -c user.name="${GIT_AUTHOR_NAME:-$(git config user.name || echo kosei-chintai)}" \
         -c user.email="${GIT_AUTHOR_EMAIL:-$(git config user.email || echo kosei-chintai@localhost)}" \
         commit -q -m "$MSG"; then
  echo "commit に失敗しました。" >&2; exit 1
fi
echo "commit しました: $MSG"

if ! git remote get-url origin >/dev/null 2>&1; then
  echo "origin が未設定です（まだ公開前）。commit だけ済ませました。公開は ./publish.sh で行います。"
  exit 0
fi
if ! gh auth status >/dev/null 2>&1; then
  echo "GitHub にログインしていないため push していません。commit は済んでいます。" >&2
  exit 0
fi
git push origin main
echo "push しました。"

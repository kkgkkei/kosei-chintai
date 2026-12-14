#!/usr/bin/env bash
# GitHub にログイン済みなら、公開リポジトリ kosei-chintai を作って（なければ）push し、
# GitHub Pages（main / ルート）を有効にして公開URLを表示する。
# ログインはしない。未ログインなら案内を出して終了する。
set -euo pipefail
cd "$(dirname "$0")"

REPO_NAME="${REPO_NAME:-kosei-chintai}"

if ! command -v gh >/dev/null 2>&1; then
  echo "gh が見つかりません。" >&2; exit 1
fi
if ! gh auth status >/dev/null 2>&1; then
  echo "GitHub にログインしていません。先に gh auth login を済ませてから、もう一度 ./publish.sh を実行してください。" >&2
  exit 1
fi

OWNER="$(gh api user --jq .login)"
FULL="$OWNER/$REPO_NAME"
echo "アカウント: $OWNER"

git rev-parse --is-inside-work-tree >/dev/null
git branch -M main

if gh repo view "$FULL" >/dev/null 2>&1; then
  echo "リポジトリ $FULL は既にあります。"
  if git remote get-url origin >/dev/null 2>&1; then
    git remote set-url origin "https://github.com/$FULL.git"
  else
    git remote add origin "https://github.com/$FULL.git"
  fi
  gh auth setup-git >/dev/null 2>&1 || true
  git push -u origin main
else
  echo "公開リポジトリ $FULL を作ります。"
  gh auth setup-git >/dev/null 2>&1 || true
  gh repo create "$REPO_NAME" --public --source . --remote origin --push
fi

if gh api "repos/$FULL/pages" >/dev/null 2>&1; then
  echo "GitHub Pages は設定済みです。main / ルート に更新します。"
  gh api -X PUT "repos/$FULL/pages" \
    -f "source[branch]=main" -f "source[path]=/" >/dev/null
else
  echo "GitHub Pages を有効にします（main / ルート）。"
  gh api -X POST "repos/$FULL/pages" \
    -f "source[branch]=main" -f "source[path]=/" >/dev/null
fi

URL="https://$OWNER.github.io/$REPO_NAME/"
echo
echo "公開URL: $URL"
echo "反映まで1〜2分かかることがあります。"

#!/usr/bin/env bash
# 把桥包目录拆成「包在仓库根」的独立历史，推到 upm 分支并打 upm-vX.Y.Z 标签。
# 项目在 manifest.json 里引用 …/device_qa.git#upm 后，Package Manager 里点 Update 就能升到最新发布版；
# 需要钉版本的项目引用 #upm-vX.Y.Z。
# 用法：unity/publish_upm.sh [--dry-run]      （GitHub Actions 在推送 bridge-v* 标签时自动跑）
set -euo pipefail

PKG_DIR="unity/com.deviceqa.autotest-bridge"
BRANCH="upm"
REMOTE="${UPM_REMOTE:-origin}"
DRY=0; [[ "${1:-}" == "--dry-run" ]] && DRY=1

cd "$(git rev-parse --show-toplevel)"
VERSION=$(python3 -c "import json;print(json.load(open('$PKG_DIR/package.json'))['version'])")
TAG="upm-v$VERSION"

# 当前提交若带 bridge-v* 标签，版本必须和 package.json 一致，防止标签打错版本
for t in $(git tag --points-at HEAD 'bridge-v*'); do
  [[ "$t" == "bridge-v$VERSION" ]] || { echo "标签 $t 与 package.json 版本 $VERSION 不一致" >&2; exit 1; }
done

if [[ -n "$(git status --porcelain -- "$PKG_DIR")" ]]; then
  echo "$PKG_DIR 有未提交改动，先提交再发布" >&2; exit 1
fi

SPLIT=$(git subtree split --prefix="$PKG_DIR" HEAD)
echo "版本 $VERSION → 拆分提交 $SPLIT"

if git ls-remote --exit-code --tags "$REMOTE" "refs/tags/$TAG" >/dev/null 2>&1; then
  OLD=$(git ls-remote --tags "$REMOTE" "refs/tags/$TAG" | cut -f1)
  if [[ "$OLD" != "$SPLIT" ]]; then
    echo "远端已有 $TAG（$OLD）且内容不同：改了包请先升 package.json 版本" >&2; exit 1
  fi
fi

if (( DRY )); then
  echo "[dry-run] 将推送 $SPLIT → $REMOTE $BRANCH，并打标签 $TAG"; exit 0
fi

git tag -f "$TAG" "$SPLIT"
git push "$REMOTE" "$SPLIT:refs/heads/$BRANCH" --force
git push "$REMOTE" "refs/tags/$TAG"
echo "已发布：$BRANCH → $SPLIT，标签 $TAG"

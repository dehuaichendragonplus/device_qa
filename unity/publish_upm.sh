#!/usr/bin/env bash
# 发布给 Unity 项目用的两样东西（GitHub Actions 在推 bridge-v* / skills-v* 标签时自动跑）：
#   1. 桥包：把 unity/com.deviceqa.autotest-bridge 拆成「包在仓库根」的独立历史，推到 upm 分支并打 upm-vX.Y.Z 标签。
#      项目引用 …/device_qa.git#upm 后，Package Manager（或编辑器面板 Tools → device-qa）里点更新就能升到最新发布版；
#      需要钉版本的项目引用 #upm-vX.Y.Z。
#   2. skill：把 skills/ 拆到 skills 分支（根目录是 skills.json 清单 + 各 skill 目录），编辑器面板按清单里的版本下载更新。
# 用法：unity/publish_upm.sh [--dry-run] [--skills-only]
set -euo pipefail

PKG_DIR="unity/com.deviceqa.autotest-bridge"
SKILLS_DIR="skills"
REMOTE="${UPM_REMOTE:-origin}"
DRY=0; SKILLS_ONLY=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --skills-only) SKILLS_ONLY=1 ;;
    *) echo "未知参数 $a" >&2; exit 2 ;;
  esac
done

cd "$(git rev-parse --show-toplevel)"

# ---------------------------------------------------------------- 校验 skill 清单：每个 skill 目录下的文件都要列进 files，列了的都要存在
python3 - "$SKILLS_DIR" <<'PY'
import json, os, sys
root = sys.argv[1]
m = json.load(open(os.path.join(root, "skills.json"), encoding="utf-8"))
names = set()
bad = []
for s in m.get("skills", []):
    n = s.get("name") or ""
    names.add(n)
    if not s.get("version"):
        bad.append(f"{n}: 缺 version")
    listed = set(s.get("files") or [])
    d = os.path.join(root, n)
    if not os.path.isdir(d):
        bad.append(f"{n}: 目录不存在"); continue
    actual = set()
    for dp, _, fs in os.walk(d):
        for f in fs:
            if f.startswith(".") or f.endswith(".meta"):
                continue
            actual.add(os.path.relpath(os.path.join(dp, f), d).replace(os.sep, "/"))
    for f in sorted(actual - listed): bad.append(f"{n}: 文件 {f} 没列进 skills.json 的 files")
    for f in sorted(listed - actual): bad.append(f"{n}: skills.json 列了 {f} 但文件不存在")
for e in sorted(os.listdir(root)):
    if os.path.isdir(os.path.join(root, e)) and e not in names:
        bad.append(f"{e}: 目录没登记进 skills.json")
if bad:
    print("skills.json 校验失败：\n  " + "\n  ".join(bad), file=sys.stderr); sys.exit(1)
print("skills.json 校验通过：" + "、".join(f"{s['name']} {s['version']}" for s in m["skills"]))
PY

for p in "$PKG_DIR" "$SKILLS_DIR"; do
  if [[ -n "$(git status --porcelain -- "$p")" ]]; then
    echo "$p 有未提交改动，先提交再发布" >&2; exit 1
  fi
done

push() {   # push <提交> <分支> [标签]
  local sha="$1" branch="$2" tag="${3:-}"
  if (( DRY )); then
    echo "[dry-run] 将推送 $sha → $REMOTE $branch${tag:+，并打标签 $tag}"; return
  fi
  git push "$REMOTE" "$sha:refs/heads/$branch" --force
  if [[ -n "$tag" ]]; then
    git tag -f "$tag" "$sha"
    git push "$REMOTE" "refs/tags/$tag"
  fi
}

# ---------------------------------------------------------------- 桥包
if (( ! SKILLS_ONLY )); then
  VERSION=$(python3 -c "import json;print(json.load(open('$PKG_DIR/package.json'))['version'])")
  TAG="upm-v$VERSION"
  # 当前提交若带 bridge-v* 标签，版本必须和 package.json 一致，防止标签打错版本
  for t in $(git tag --points-at HEAD 'bridge-v*'); do
    [[ "$t" == "bridge-v$VERSION" ]] || { echo "标签 $t 与 package.json 版本 $VERSION 不一致" >&2; exit 1; }
  done
  SPLIT=$(git subtree split --prefix="$PKG_DIR" HEAD 2>/dev/null)
  echo "桥包 $VERSION → 拆分提交 $SPLIT"
  if git ls-remote --exit-code --tags "$REMOTE" "refs/tags/$TAG" >/dev/null 2>&1; then
    OLD=$(git ls-remote --tags "$REMOTE" "refs/tags/$TAG" | cut -f1)
    if [[ "$OLD" != "$SPLIT" ]]; then
      echo "远端已有 $TAG（$OLD）且内容不同：改了包请先升 package.json 版本" >&2; exit 1
    fi
    TAG=""   # 已发布过同一内容，只刷新分支
  fi
  push "$SPLIT" upm "$TAG"
fi

# ---------------------------------------------------------------- skill
SSPLIT=$(git subtree split --prefix="$SKILLS_DIR" HEAD 2>/dev/null)
echo "skills → 拆分提交 $SSPLIT"
push "$SSPLIT" skills

(( DRY )) || echo "已发布。"

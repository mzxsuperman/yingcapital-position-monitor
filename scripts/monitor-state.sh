#!/usr/bin/env bash
set -euo pipefail
shopt -s nullglob

# Work in a separate index without disturbing the code or checkout credentials.
runtime=$(pwd)/.runtime
index=$(mktemp)
trap 'rm -f -- "$index"' EXIT
rm -f -- "$index"
export GIT_INDEX_FILE="$index"
branch=refs/heads/monitor-state
tracking=refs/remotes/origin/monitor-state
marker="$runtime/.monitor-head"

set +e
remote=$(git ls-remote --exit-code --refs origin "$branch")
result=$?
set -e
case "$result" in
  0)
    git fetch --no-tags origin "$branch:$tracking"
    parent=$(git rev-parse "$tracking")
    [[ "$parent" == "${remote%%$'\t'*}" ]] || exit 1
    ;;
  2) parent= ;;
  *) exit "$result" ;;
esac

case "$1" in
  restore)
    mkdir -p "$runtime"
    if [[ -n "$parent" ]]; then
      files=$(git ls-tree --name-only "$parent")
      while IFS= read -r filename; do
        if [[ "$filename" =~ ^[0-9]+.json$ ]]; then
          git show "$parent:$filename" > "$runtime/$filename"
        fi
      done <<< "$files"
      if [[ ! -f "$runtime/5075281354358777856.json" ]] && git cat-file -e "$parent:state.json" 2>/dev/null; then
        git show "$parent:state.json" > "$runtime/5075281354358777856.json"
      fi
    fi
    printf '%s\n' "$parent" > "$marker"
    ;;
  persist)
    [[ -f "$marker" && "$(<"$marker")" == "$parent" ]] || {
      echo 'State branch changed since restore; refusing to overwrite.' >&2
      exit 1
    }
    files=("$runtime"/*.json)
    ((${#files[@]} > 0)) || exit 0
    set --
    if [[ -n "$parent" ]]; then
      git read-tree "$parent"
      set -- -p "$parent"
    else
      git read-tree --empty
    fi
    for file in "${files[@]}"; do
      filename=${file##*/}
      [[ "$filename" =~ ^[0-9]+.json$ ]] || exit 1
      blob=$(git hash-object -w "$file")
      git update-index --add --cacheinfo "100644,$blob,$filename"
    done
    tree=$(git write-tree)
    if [[ -n "$parent" && "$tree" == "$(git rev-parse "$parent^{tree}")" ]]; then
      exit 0
    fi
    commit=$(git -c 'user.name=github-actions[bot]' -c 'user.email=41898282+github-actions[bot]@users.noreply.github.com' commit-tree "$tree" "$@" -m 'Update monitor state')
    git push origin "$commit:$branch"
    printf '%s\n' "$commit" > "$marker"
    ;;
  *) exit 2 ;;
esac

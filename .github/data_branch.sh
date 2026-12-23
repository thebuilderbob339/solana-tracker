#!/usr/bin/env bash
# Load or save data/ on the "data" branch, which holds a single commit.
#
# A save only goes through if the branch is still the one this run loaded (or last
# saved), so a run can never wipe out data it hasn't seen.
set -euo pipefail
seen_file="$(git rev-parse --git-dir)/data-branch-seen"

load() {
  # ls-remote succeeds with no output when the branch doesn't exist. A network
  # failure stops the run here instead of looking like an empty history.
  local sha
  sha="$(git ls-remote origin refs/heads/data | cut -f1)"
  if [ -n "$sha" ]; then
    git fetch -q --depth=1 origin "$sha"
    git checkout "$sha" -- data/
    git rm -r -q --cached data/   # keep the files, leave main's index alone
    echo "Loaded data from the data branch ($sha)"
  else
    echo "No data branch yet; starting from whatever is in data/ on main"
  fi
  echo "$sha" > "$seen_file"
}

save() {
  [ -f data/tracker.db ] || { echo "No database to save"; return 0; }
  [ -f "$seen_file" ] || { echo "Data was never loaded; not saving"; return 1; }
  local seen index tree sha
  seen="$(cat "$seen_file")"
  index="$(mktemp -d)/index"
  GIT_INDEX_FILE="$index" git add -f data/
  tree="$(GIT_INDEX_FILE="$index" git write-tree)"
  export GIT_AUTHOR_NAME="solana-tracker-bot" GIT_AUTHOR_EMAIL="actions@users.noreply.github.com"
  export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME" GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"
  sha="$(git commit-tree "$tree" -m "data as of $(date -u +%FT%TZ)")"
  for attempt in 1 2 3; do
    if git push -q --force-with-lease="refs/heads/data:$seen" origin "$sha:refs/heads/data"; then
      echo "$sha" > "$seen_file"
      echo "Saved data ($sha)"
      return 0
    fi
    [ "$attempt" = 3 ] || sleep $((attempt * 5))
  done
  echo "Could not save: the push failed or another run changed the data branch"
  return 1
}

case "${1:-}" in
  load) load ;;
  save) save ;;
  *) echo "usage: $0 load|save"; exit 2 ;;
esac

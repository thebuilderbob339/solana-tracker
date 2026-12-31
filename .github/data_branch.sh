#!/usr/bin/env bash
# Load or save data/ on the "data" branch, which holds a single commit.
#
# A save only goes through if the branch is still the one this run loaded (or last
# saved), so a run can never wipe out data it hasn't seen.
#
# The database is stored compressed (tracker.db.xz, about a tenth of the size),
# because GitHub refuses any file over 100 MB.
set -euo pipefail
warn_mb=80   # start warning here, well before GitHub's 100 MB limit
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
    # Branches saved before compression hold a plain tracker.db, which is used as is.
    if [ -f data/tracker.db.xz ]; then
      xz -dc data/tracker.db.xz > data/tracker.db.tmp
      mv data/tracker.db.tmp data/tracker.db
      rm data/tracker.db.xz
    fi
    echo "Loaded data from the data branch ($sha)"
  else
    echo "No data branch yet; starting from whatever is in data/ on main"
  fi
  echo "$sha" > "$seen_file"
}

save() {
  [ -f data/tracker.db ] || { echo "No database to save"; return 0; }
  [ -f "$seen_file" ] || { echo "Data was never loaded; not saving"; return 1; }
  local seen tmp index blob tree sha mb
  seen="$(cat "$seen_file")"
  tmp="$(mktemp -d)"
  index="$tmp/index"
  # Compress, then check the copy unpacks to exactly the same database before it
  # replaces the saved one.
  xz -3 -T0 -c data/tracker.db > "$tmp/tracker.db.xz"
  xz -dc "$tmp/tracker.db.xz" | cmp - data/tracker.db || { echo "Compressed copy is damaged; not saving"; return 1; }
  mb=$(( $(wc -c < "$tmp/tracker.db.xz") / 1000000 ))
  echo "Database: $(( $(wc -c < data/tracker.db) / 1000000 )) MB, $mb MB compressed"
  [ "$mb" -lt "$warn_mb" ] || echo "::warning::The saved database is $mb MB; saving stops working at 100 MB"
  GIT_INDEX_FILE="$index" git add -f data/ ':!data/tracker.db'
  blob="$(git hash-object -w "$tmp/tracker.db.xz")"
  GIT_INDEX_FILE="$index" git update-index --add --cacheinfo "100644,$blob,data/tracker.db.xz"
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

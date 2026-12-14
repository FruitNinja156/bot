#!/usr/bin/env bash
# One-time cutover: move generated data out of the public code repo into the private data repo,
# deploy the new bot, and scrub the old data from the public repo's history.
#
#   tools/move-data-to-private-repo.sh <local clone with the feature branch> <empty work dir> [--push]
#
# Without --push it does everything in <work dir> and pushes nothing (a rehearsal).
# Run with --push only while the bot is idle: after the 3:45 PM EAT close run has finished and
# before 9:00 AM EAT (06:00 UTC). Needs: gh (logged in), git-filter-repo (pip install git-filter-repo),
# and the DATA_REPO_TOKEN secret already saved in the code repo.
set -euo pipefail

CODE_REPO=FruitNinja156/bot
DATA_REPO=FruitNinja156/bot-data
BRANCH=recaps-and-reports
DATA_PATHS=(data reports .esx_post_state.json)

SRC=$(cd "${1:?usage: $0 <local clone> <empty work dir> [--push]}" && pwd)
WORK=${2:?usage: $0 <local clone> <empty work dir> [--push]}
PUSH=${3:-}
mkdir -p "$WORK" && WORK=$(cd "$WORK" && pwd)
[ -z "$(ls -A "$WORK")" ] || { echo "work dir must be empty"; exit 1; }
cd "$WORK"

echo "== checks"
if [ -n "$(gh run list --repo $CODE_REPO --status in_progress --json databaseId --jq '.[].databaseId')" ] ||
   [ -n "$(gh run list --repo $CODE_REPO --status queued --json databaseId --jq '.[].databaseId')" ]; then
  echo "A workflow run is in progress or queued - try again when the bot is idle."; exit 1
fi
if [ "$PUSH" = "--push" ] && ! gh secret list --repo $CODE_REPO | grep -q '^DATA_REPO_TOKEN'; then
  echo "DATA_REPO_TOKEN secret is not set in $CODE_REPO - the new bot could not save data. Aborting."; exit 1
fi

echo "== 1. full backup of the public repo (kept in $WORK/backup.git)"
git clone -q --mirror "https://github.com/$CODE_REPO.git" backup.git
MAIN_SHA=$(git --git-dir=backup.git rev-parse refs/heads/main)
echo "   main is at $MAIN_SHA"

echo "== 2. seed the private data repo with the latest data from main"
git clone -q "https://github.com/$DATA_REPO.git" data
git --git-dir=backup.git archive "$MAIN_SHA" "${DATA_PATHS[@]}" | tar -x -C data
find data/reports -name '*.txt' -delete 2>/dev/null || true   # caption files are no longer used
(cd data && git add -A && git -c user.name="github-actions[bot]" \
   -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
   commit -q -m "Seed from the public repo at ${MAIN_SHA:0:7}" && git log --oneline -1)

echo "== 3. merge $BRANCH into main, without the data folders"
git clone -q backup.git code
cd code
git fetch -q "$SRC" "$BRANCH:$BRANCH"
git checkout -q -B main "$MAIN_SHA"
git -c user.name="Firew" -c user.email="$(git -C "$SRC" log -1 --format=%ae --author=Firew)" \
  merge -q --no-ff "$BRANCH" -m "Merge $BRANCH: midnight design, reports, private data storage"
git rm -r -q --cached "${DATA_PATHS[@]}" 2>/dev/null || true
git -c user.name="Firew" -c user.email="$(git -C "$SRC" log -1 --format=%ae --author=Firew)" \
  commit -q -m "Move generated data to the private data repository" || true
for p in "${DATA_PATHS[@]}"; do rm -rf "$p"; done

echo "== 4. scrub the data folders from every commit"
args=(); for p in "${DATA_PATHS[@]}"; do args+=(--path "$p"); done
git filter-repo --force --invert-paths "${args[@]}" --refs main >/dev/null
echo "   commits on main: $(git rev-list --count main)   (was $(git --git-dir=../backup.git rev-list --count "$MAIN_SHA"))"
left=$(git log main --name-only --format= -- "${DATA_PATHS[@]}" | sort -u | wc -l)
echo "   data paths left in main's history: $left"
[ "$left" -eq 0 ] || { echo "Scrub incomplete - aborting."; exit 1; }

if [ "$PUSH" != "--push" ]; then
  echo "== rehearsal finished: nothing was pushed. Re-run with --push to go live."
  exit 0
fi

echo "== 5. push: data first, then the rewritten public main"
(cd ../data && git push -q origin HEAD)
git push --force-with-lease="main:$MAIN_SHA" "https://github.com/$CODE_REPO.git" main
echo "== done. Re-clone the code repo locally; old clones still hold the old history."

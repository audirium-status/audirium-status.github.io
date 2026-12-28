#!/bin/bash
# bewaar.sh <map> - zet stand.json op de tak `stand`, altijd als één losse commit zonder voorgeschiedenis:
# een bericht dat is weggehaald, staat dan ook niet meer in de geschiedenis van deze openbare repo.
set -euo pipefail
cd "$1"
oud=$(git rev-parse HEAD)
boom=$(printf '100644 blob %s\tstand.json\n' "$(git hash-object -w stand.json)" | git mktree)
export GIT_AUTHOR_NAME=status GIT_AUTHOR_EMAIL=status@users.noreply.github.com
export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
git reset --quiet --soft "$(git commit-tree "$boom" -m stand)"
# lease: is de tak intussen door iets anders gewijzigd, dan mislukt dit zichtbaar in plaats van te overschrijven
git push --quiet --force-with-lease=refs/heads/stand:"$oud" origin HEAD:refs/heads/stand

#!/usr/bin/env bash
# Un passage complet (GitHub Actions) : récupère l'état, OddsPapi + Oddsmath, sauve l'état, publie la page.
# Appelé par loop.yml (toutes les 15 min) et par watch.yml (boutons de la page).
# Env : REPO_URL (avec jeton), ODDSPAPI_KEY, APIFOOTBALL_KEY, NTFY_TOPIC, SITE_URL, ACTION, FIXTURE.
set -u
rm -rf state-repo page
mkdir -p state-repo page
(cd state-repo && git init -q && { git fetch -q --depth=1 "$REPO_URL" state && git checkout -q FETCH_HEAD || true; })
BASE=$(cd state-repo && git rev-parse -q --verify HEAD || true)
mkdir -p state-repo/state

cp static/* page/ && touch page/.nojekyll
python3 server.py --once page/data --data state-repo/state --action "${ACTION:-auto}" --fixture "${FIXTURE:-}" \
  || echo "::warning::passage OddsPapi en erreur"
python3 oddsmath.py --out page/data --state state-repo/state || echo "::warning::passage Oddsmath en erreur"
python3 live.py --out page/data --state state-repo/state || echo "::warning::passage en direct (API-Football) en erreur"

# état : un seul commit réécrit ; si un autre passage l'a modifié entre-temps, on ne l'écrase pas
(
  cd state-repo
  git checkout -q --orphan new && git add -A state
  git -c user.name="odds-watch" -c user.email="odds-watch@users.noreply.github.com" commit -qm "état $(date -u +%FT%TZ)"
  if [ -n "$BASE" ]; then
    git push -q --force-with-lease="refs/heads/state:$BASE" "$REPO_URL" HEAD:refs/heads/state \
      || echo "::warning::état modifié par un autre passage : non sauvé cette fois"
  else
    git push -qf "$REPO_URL" HEAD:refs/heads/state
  fi
)

# page : branche gh-pages (un seul commit), servie par GitHub Pages
(
  cd page && git init -q && git checkout -q -b gh-pages && git add -A
  git -c user.name="odds-watch" -c user.email="odds-watch@users.noreply.github.com" commit -qm "page $(date -u +%FT%TZ)"
  git push -qf "$REPO_URL" HEAD:refs/heads/gh-pages || echo "::warning::publication de la page échouée"
)

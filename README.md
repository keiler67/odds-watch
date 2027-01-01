# odds-watch

Repère les cotes **1xBet** qui s'écartent du marché sur les championnats de **niche** (féminines, divisions inférieures, petits pays).
Référence : la cote **Pinnacle sans marge** (« cote juste »), ou à défaut le **consensus** des bookmakers (médiane, famille 1xBet exclue).
Source : [OddsPapi](https://oddspapi.io), offre gratuite (250 requêtes/mois, 300+ bookmakers dont 1xBet, Pinnacle, bet365, SBOBet, Singbet).
Python standard (aucune dépendance), interface web locale mise à jour en temps réel (Server-Sent Events).

## Installer la clé API (une seule fois)

La clé est stockée dans le trousseau GNOME, jamais dans un fichier :

```bash
secret-tool store --label='OddsPapi' service oddspapi
```

(taper la commande, coller la clé à l'invite `Password:`, puis Entrée). Alternative : `export ODDSPAPI_KEY=...`.

## Lancer

```bash
./run.sh          # données réelles
./run.sh --demo   # données simulées, sans clé ni quota (relevé toutes les 8 s)
```

→ http://127.0.0.1:8765 (écoute uniquement en local).

## Fonctionnement

1. **Calendrier** : 1 requête par jour (`/fixtures`) donne tous les matchs ayant des cotes 1xBet dans les 36 h (environ 240 matchs, 100 championnats).
2. **Relevés** : chaque match des championnats suivis est relevé à **H-60 et H-20 min** (réglable). L'app choisit la méthode la moins chère :
   - `/odds` par match : 1 requête, tous les bookmakers (permet le consensus) ;
   - `/odds-by-tournaments` : 1 requête par bookmaker pour 5 championnats (1xBet + Pinnacle = 2 requêtes), dès que plusieurs matchs démarrent ensemble.
3. **Écart** = cote 1xBet / cote juste − 1, ligne par ligne (Over/Under, 1X2, handicap asiatique : tous dans la même requête, sans surcoût).
   Les cotes marquées inactives chez un bookmaker sont ignorées.
4. **Budget** : le quota restant (moins une réserve) est réparti sur les jours restants du mois (≈ 8 à 10 requêtes/jour). Au-delà, les relevés du jour sont reportés.
   Le quota est lu sur `/account` (gratuit) et se remet à zéro le 1er du mois (UTC).

## Interface

- **Matchs suivis** : compte à rebours, relevés faits/prévus, **meilleur écart** du match, ligne O/U principale, 1X2 et handicap de 1xBet avec l'écart sous chaque cote (vert = value, rouge = anomalie). Ligne surlignée = value au-dessus du seuil.
- Clic sur un match : toutes les lignes (1xBet, précédente, Pinnacle, cote juste, écart, meilleure cote ailleurs).
- **⟳** sur un match : relevé immédiat (1 requête, tous les bookmakers).
- **Alertes** :
  - **value** : 1xBet au-dessus de la cote juste d'au moins X % (5 % par défaut, cotes ≤ 10) ;
  - **anomalie** : 1xBet très en dessous (−15 %) : souvent le signe d'une info connue du marché ;
  - **mouvement** de 1xBet entre deux relevés et **changement de ligne** (masqués par défaut).
  Les alertes value/anomalie déclenchent aussi un toast, une notification navigateur et une notification bureau.
- **⚙ Réglages** : marchés, horaires des relevés, seuils, championnats (liste de 2000 championnats avec filtres texte, région (Europe = membres UEFA, Israël et Turquie compris) et « féminins seulement », bouton « Cocher les affichés » ; le nombre en pastille = matchs avec cotes 1xBet dans le calendrier, soit les 36 h à venir (`schedule_hours_ahead`)), estimation du coût.

## Limites

- 250 requêtes/mois : de quoi suivre environ 100 à 120 matchs par mois avec 2 relevés, moins si on suit beaucoup de championnats. Choisir quelques championnats ciblés.
- Pinnacle ne couvre pas toutes les lignes sur les petits championnats : l'app passe alors au consensus, qui n'existe qu'avec un relevé par match (≥ 3 bookmakers sur la ligne).
- Sur l'offre gratuite, Pinnacle peut avoir jusqu'à 30 s de décalage ; l'historique des cotes n'est accessible que pour les matchs terminés.
- 1xBet peut annuler un pari pour « erreur manifeste » ou limiter les comptes : un écart détecté n'est pas une garantie.

## Configuration (`config.json`)

| Clé | Rôle |
|---|---|
| `tournaments` | ids OddsPapi des championnats suivis (ex. 48741 Turquie Super Lig féminine, 32313 Biélorussie féminine) |
| `focus_bookmaker` / `sharp_bookmaker` | `1xbet` / `pinnacle` |
| `compare_bookmakers` | autres bookmakers conservés pour l'affichage (bet365, SBOBet, Singbet, Betfair Exchange) |
| `markets` | `totals` (Over/Under), `1x2`, `spreads` (handicap asiatique) |
| `snapshots_minutes` | relevés à H-… minutes (`[60, 20]`) |
| `schedule_hours_ahead` / `schedule_refresh_hours` | horizon du calendrier (36 h) / rechargement (24 h) |
| `value_threshold_pct` / `low_threshold_pct` | seuils value (5) et anomalie (15) |
| `move_threshold_pct` | seuil d'alerte de mouvement 1xBet entre deux relevés (8) |
| `max_alert_odds` | pas d'alerte au-dessus de cette cote (10) |
| `budget_reserve` | requêtes gardées en réserve en fin de mois (10) |
| `desktop_notify` | notifications bureau |

Catalogues OddsPapi en cache dans `data/` (`oddspapi_markets.json`, `oddspapi_bookmakers.json`, `oddspapi_tournaments.json`) ; base SQLite `data/oddspapi.db`.
L'ancienne version (The Odds API) est conservée dans `legacy/`.

## Source Oddsmath (gratuite, sans quota)

`oddsmath.py` lit les données publiques d'Oddsmath (les mêmes fichiers JSON que son site), tous championnats de foot confondus :

1. listes « dropping odds » de 1xBet et de 6 bookmakers de référence (SBOBET, BetInAsia, Marathonbet, Betway, Dafabet, Bwin) → matchs dont le coup d'envoi est dans les 6 prochaines heures et qui ont bougé d'au moins 3 % ;
2. pour chacun, cotes actuelles et historique de tous les bookmakers (1 appel par match, 60 au plus par passage) ;
3. par issue 1X2 : drop 1xBet depuis l'ouverture vs drop médian des autres (famille 1xBet exclue, clones fusionnés), et cote 1xBet vs cote juste du consensus des autres (edge).

Alertes : **value** (edge ≥ 5 %, ou ≥ 25 % si la cote 1xBet dépasse 5 ; au moins 3 bookmakers de référence ; cote ≤ 10) → notification ntfy ; **1xBet chute seul** → affichée sur la page seulement. Pinnacle n'est pas disponible gratuitement chez Oddsmath : la référence est le consensus des autres. Réglages `om_*` dans `config.json` (voir `DEFAULTS` dans `oddsmath.py`). En hébergé, l'étape tourne après OddsPapi à chaque passage ; l'état (alertes déjà envoyées) est dans `state/oddsmath.json`. Usage discret d'un site dont les conditions interdisent la collecte automatisée : peut casser ou être bloqué sans préavis.

## En direct : Over qui baisse à score constant (API-Football)

`live.py` utilise l'offre gratuite d'API-Football (100 appels/jour, clé dans le trousseau `service api-football` ou secret `APIFOOTBALL_KEY`). À chaque passage de la boucle (toutes les 15 min) : un appel `/odds/live` (cotes en direct de tous les matchs en cours, minute, score), plus un appel `/fixtures?date=` par jour pour les noms. Alerte ntfy quand, entre deux relevés, le score n'a pas changé, la minute a avancé d'au moins 5 min (dès la 15e) et la cote Over de la même ligne a baissé d'au moins 8 % (cote ≤ 6), ou quand la ligne principale monte sans but. Garde-fous : 12 min minimum entre deux relevés et arrêt à 3 appels restants. Pas de volumes (API-Football ne donne que des cotes) ; un relevé toutes les 15 min repère les anomalies qui durent, pas les mouvements de quelques minutes (offre Pro : 7 500 appels/jour). Réglages `live_*` dans `config.json`.

## Version hébergée (GitHub Pages)

La même app tourne sans PC allumé : https://keiler67.github.io/odds-watch/

- **GitHub Actions** : `.github/workflows/loop.yml` est un job qui fait un passage toutes les 15 min pendant ~5 h 45 puis se relance lui-même (le cron GitHub seul ne passait qu'une ou deux fois par jour ; un cron toutes les 3 h relance la chaîne si elle s'arrête). Chaque passage (`ci/pass.sh`) relit `main` (code et réglages), lance `server.py --once` (OddsPapi) puis `oddsmath.py`, garde la base sur la branche `state` et publie la page sur la branche `gh-pages` (source de GitHub Pages). `watch.yml` fait un passage à la demande pour les boutons de la page. Pour tout arrêter : Actions → loop → *Disable workflow*.
- **Secrets du dépôt** : `ODDSPAPI_KEY` (clé OddsPapi) et `NTFY_TOPIC` (canal ntfy des alertes).
- **Alertes sur le téléphone** : appli **ntfy**, abonnement au canal `NTFY_TOPIC`. Seules les alertes value et anomalie sont envoyées.
- **Boutons de la page** (⟳, ⚡ Relever tout, ↻ Calendrier, Enregistrer les réglages) : ils passent par l'API GitHub avec un **jeton fine-grained** limité au dépôt odds-watch (droits *Contents* et *Actions* en lecture/écriture). Le jeton est demandé au premier clic et reste dans le navigateur. Les réglages sont écrits dans `config.json` sur `main`. Le résultat apparaît sur la page en 1 à 2 min.
- Un relevé « H-20 » part au passage de 15 min suivant (jusqu'à 15 min de décalage). La page met 1 à 2 min à se mettre à jour après un passage (build GitHub Pages).
- **Ne pas faire tourner la version locale en même temps** : les deux consommeraient le même quota OddsPapi.

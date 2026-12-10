# odds-watch

Surveillance des cotes **1xBet** sur les matchs de football qui commencent **dans l'heure**, pensée pour les championnats secondaires.
Marchés : **Over/Under** (par défaut), 1X2 et handicap en option. Source : [The Odds API](https://the-odds-api.com).
Python standard (aucune dépendance), interface web locale mise à jour en temps réel (Server-Sent Events).

## Installer la clé API (une seule fois)

La clé est stockée dans le trousseau GNOME, jamais dans un fichier :

```bash
secret-tool store --label='The Odds API' service odds-api
```

(colle la clé quand c'est demandé). Alternative : `export ODDS_API_KEY=...`.

## Lancer

```bash
./run.sh          # données réelles
./run.sh --demo   # données simulées, sans clé ni crédit (relevé toutes les 8 s)
```

→ http://127.0.0.1:8765 (écoute uniquement en local).

## Fonctionnement

1. Toutes les 30 min, l'app lit le **calendrier** des championnats suivis (`/events`, **gratuit**).
2. Dès qu'un championnat a un match qui commence dans la fenêtre (60 min), ses cotes sont relevées toutes les 5 min (`/odds`, payant), jusqu'au coup d'envoi. Tous les matchs de ce championnat présents dans la fenêtre sont relevés ensemble.
3. Aucun match dans la fenêtre : **aucun crédit consommé**.

## Interface

- **Dans la fenêtre** : compte à rebours, ligne (ex. 2.5) et cotes 1xBet avec ▲/▼. Sous chaque cote, la meilleure cote du marché **sur la même ligne** quand elle est meilleure, sinon la cote 1xBet est surlignée.
- Une ligne qui bouge (2.5 → 2.75) est marquée ⇄ et déclenche une alerte.
- Clic sur un match : graphiques d'évolution (avec les changements de ligne) et comparatif de tous les bookmakers.
- **Plus tard (24 h)** : calendrier des prochains matchs, sans cotes.
- **Alertes** (variation 1xBet ≥ seuil, ou changement de ligne) : panneau, toast, notification navigateur et notification bureau.
- **⚙ Réglages** : marchés, fenêtre, intervalle, seuil, championnats (liste complète de l'API avec filtre), avec une estimation du coût.

## Crédits

Coût d'un relevé = nombre de marchés × nombre de régions (ici 1 : `eu`, qui contient 1xBet).

| Marchés | 1 relevé | Créneau d'1 h toutes les 5 min (12 relevés) | Créneaux avec 500 crédits/mois |
|---|---|---|---|
| Over/Under seul | 1 | 12 | ~41 |
| Over/Under + 1X2 + handicap | 3 | 36 | ~13 |

Un « créneau » = un championnat avec un ou plusieurs matchs qui commencent à la même heure.
Le polling se suspend tout seul avant épuisement du quota (crédits restants affichés en haut).

**Limite** : seule la ligne principale de chaque bookmaker est fournie (ex. 2.5). Les lignes alternatives (1.5, 3.5…) passent par un autre endpoint facturé par match.

## Configuration (`config.json`)

| Clé | Rôle |
|---|---|
| `leagues` | clés des championnats (ex. `soccer_france_ligue_two`, `soccer_germany_liga3`, `soccer_sweden_superettan`) |
| `markets` | `totals` (Over/Under), `h2h` (1X2), `spreads` (handicap) |
| `window_minutes` | fenêtre avant coup d'envoi (60) |
| `poll_minutes` | intervalle des relevés dans la fenêtre (5) |
| `schedule_refresh_minutes` | rafraîchissement du calendrier gratuit (30) |
| `regions` / `bookmakers` | région (`eu`) ou liste explicite de bookmakers (10 max = 1 région) |
| `focus_bookmaker` | `onexbet` |
| `alert_threshold_pct` | seuil d'alerte en % |
| `desktop_notify` | notifications bureau |

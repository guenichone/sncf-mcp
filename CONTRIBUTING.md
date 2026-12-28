# Contribuer

Merci de votre aide. Le code et les échanges sont en français, mais une issue en anglais est bienvenue.

## Signaler un bug

Ouvrez une [issue](https://github.com/guenichone/sncf-mcp/issues/new/choose). Pour un horaire faux,
indiquez la gare, le numéro du train, l'heure de la question et ce qu'affichait la SNCF.

## Lancer le projet

```bash
git clone https://github.com/guenichone/sncf-mcp && cd sncf-mcp
uv sync
uv run pytest                          # tests, sans internet
uv run pytest -m live                  # contrôle sur les vraies données SNCF
uv run ruff check . && uv run mypy     # style et typage
```

## Où est quoi

Dans `src/sncf_mcp/` :

| Fichier | Rôle |
|---|---|
| `server.py` | Outils exposés au client MCP |
| `service.py` | Réponse à chaque question |
| `routing.py` | Calcul d'itinéraires |
| `timetable.py` | Fusion de l'horaire et du temps réel |
| `schedule.py`, `realtime.py`, `platforms.py`, `prices.py`, `booking.py` | Lecture des sources |
| `cards.py`, `cards.toml` | Cartes de réduction |

## Une carte de réduction a changé ?

Corrigez sa fiche dans `src/sncf_mcp/cards.toml`, avec le lien officiel et la date de lecture. Tous les
utilisateurs recevront la correction sans rien réinstaller.

## Avant de proposer un changement

Une correction de bug doit venir avec un test qui échoue sans elle.
Les tests, `ruff` et `mypy` doivent passer : GitHub les relance sur chaque proposition.

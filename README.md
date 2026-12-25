<div align="center">

# 🚄 sncf-mcp

**Les trains français dans Claude et tout client MCP, en temps réel.**
Sans clé API, sans compte, sans configuration.

[![CI](https://github.com/guenichone/sncf-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/guenichone/sncf-mcp/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/protocole-MCP-8A2BE2)](https://modelcontextprotocol.io/)
[![Licence MIT](https://img.shields.io/badge/licence-MIT-green)](LICENSE)

[Installation](#installation) · [Exemples](#exemples) · [Outils](#outils) · [Fiabilité](#fiabilité) · [Limites](#limites) · [Contribuer](#contribuer)

</div>

> 🇬🇧 **In English:** an MCP server for French trains (TGV, Intercités, TER, OUIGO): live
> departures, platforms, delays, journey planning, connection checks and booking links. No API key:
> it reads SNCF open data and plans journeys on your machine. Answers and docs are in French.

## Pourquoi ?

- 🔑 **Aucune clé à demander.** Tout vient des données ouvertes de la SNCF.
- ⏱️ **Du vrai temps réel** : retards, suppressions, détours, trains ajoutés et voies annoncées.
- 🧭 **Des itinéraires calculés chez vous**, qui tiennent compte des retards en cours.
- 🛡️ **Pensé pour la fiabilité** : une donnée absente ou incertaine est signalée, jamais inventée.
- 👀 **Lecture seule** : il ne peut ni acheter, ni modifier quoi que ce soit.

## Installation

Il faut [uv](https://docs.astral.sh/uv/getting-started/installation/).

### Claude Desktop

Ajoutez ceci à `claude_desktop_config.json`, puis redémarrez l'application :

```json
{
  "mcpServers": {
    "sncf": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/guenichone/sncf-mcp", "sncf-mcp"]
    }
  }
}
```

### Claude Code

```bash
claude mcp add sncf -- uvx --from git+https://github.com/guenichone/sncf-mcp sncf-mcp
```

### Autre client MCP

Lancez cette commande en transport `stdio` :

```bash
uvx --from git+https://github.com/guenichone/sncf-mcp sncf-mcp
```

Le tout premier lancement prend une dizaine de secondes, le temps de télécharger environ 20 Mo de
données. Ensuite, comptez en général moins d'une seconde, et une à trois secondes pour un long trajet
à une date pas encore consultée.

## Exemples

> **Vous :** Les prochains départs d'Uckange ?
>
> **Claude :**
>
> | Heure | Train | Destination | Voie | État |
> |---|---|---|---|---|
> | 18:13 | TER 88532 | Nancy | 1 | À l'heure |
> | 18:50 | TER 88579 | Luxembourg | 2 | À l'heure |
> | 19:09 | TER 88768 | Luxembourg | 2BIS | À l'heure |

Et aussi, en langage courant :

- « Je dois être à Lyon avant 14 h demain, je pars de Metz. »
- « Mon train a 20 minutes de retard, est-ce que j'aurai ma correspondance ? »
- « À quelle heure est le dernier train pour rentrer ce soir ? »
- « Où aller en moins de 1 h 30 sans changer, samedi ? »
- « On part de Metz, Paris et Lyon : où se retrouver au plus tôt ? »
- « J'ai 24 ans et j'habite Metz : quelle carte de réduction choisir ? »
- « Metz → Paris samedi, un adulte et un enfant de 10 ans : combien, et où acheter ? »

## Outils

| Outil | Ce qu'il fait |
|---|---|
| `sncf_plan_journey` | Itinéraires entre deux gares ou villes, avec correspondances et lien d'achat |
| `sncf_get_departures` | Prochains départs d'une gare, avec la voie |
| `sncf_get_arrivals` | Prochaines arrivées, avec la provenance |
| `sncf_get_train` | Suivi d'un train, arrêt par arrêt |
| `sncf_get_timetable` | Tous les trains directs d'une journée, premier et dernier compris |
| `sncf_check_connection` | Dit si une correspondance tient, et propose d'autres trains sinon |
| `sncf_get_disruptions` | Retards et suppressions en cours, dans une gare ou en France |
| `sncf_explore_destinations` | Où aller en train direct, en moins d'une durée donnée |
| `sncf_find_meeting_point` | Où se retrouver au plus tôt en partant de villes différentes |
| `sncf_get_prices` | Fourchette de prix et lien d'achat |
| `sncf_list_discount_cards` | Cartes et abonnements : âge, prix, validité, conditions, lien officiel |
| `sncf_search_stations` | Recherche de gares, tolère les fautes de frappe |

### Prix et achat

Chaque trajet est accompagné d'un **lien d'achat**. Il ouvre la recherche sur Trainline, déjà remplie
avec les gares, l'heure et l'âge des voyageurs, et affiche le **prix exact du moment**. Vous achetez
vous-même sur leur site : ce serveur ne le contacte jamais. Aucune affiliation, aucune commission.

- Une carte de réduction doit être ajoutée sur la page : le lien ne la transmet pas encore.
- `sncf_get_prices` donne la fourchette publiée par la SNCF pour les TGV INOUI, OUIGO et Intercités.
  Son plancher est un prix d'appel, rarement disponible : seul le lien donne le vrai prix.

## Fiabilité

| Situation | Ce que fait le serveur |
|---|---|
| Train supprimé | Il reste affiché, comme **supprimé**, même si la SNCF l'a déjà retiré de l'horaire |
| Pas de temps réel pour un train | Statut `scheduled` : l'horaire est théorique, et c'est dit |
| Temps réel en panne | Horaires théoriques, avec un avertissement explicite |
| Horaires injoignables | Dernière version enregistrée, avec sa date |
| Voies datant de plus de 15 minutes | Elles sont écartées |
| Nom de gare ambigu | Il propose les gares possibles, sans choisir à votre place |

Côté tests, plus de 700 cas s'exécutent à chaque modification. Le calcul d'itinéraires est comparé à
une **recherche exhaustive sur 400 réseaux aléatoires**, et un contrôle hebdomadaire vérifie que les
vraies données de la SNCF n'ont pas changé de format.

Le 25 décembre 2026, les horaires ont aussi été comparés à l'export NeTEx de la SNCF :
99,8 % de 1,37 million de circulations sont identiques, arrêt par arrêt.

## Limites

- **Places disponibles** : inconnues.
- **Voies** : souvent annoncées au dernier moment dans les grandes gares, et elles peuvent changer.
  L'écran en gare fait foi.
- **Temps réel** : il couvre surtout les trains en route ou partant dans l'heure. La SNCF ne le
  garantit que pour les TGV et Intercités.
- **Réseaux absents** : RER, Transilien, métro et compagnies concurrentes. Pour changer de gare à
  Paris, 60 minutes sont réservées, sans détailler le trajet.
- **Horizon** : environ cinq mois d'horaires publiés.

## Comment ça marche

```mermaid
flowchart LR
    A[Horaires<br/>GTFS] --> M
    B[Retards et messages<br/>GTFS-RT] --> M
    C[Voies<br/>SIRI Lite] --> M
    D[Prix et codes de gares<br/>CSV] --> M
    M[sncf-mcp<br/>sur votre machine] <--> K[Claude ou<br/>autre client MCP]
```

- Les horaires sont gardés en cache, et une nouvelle version est cherchée au plus une fois par heure.
- Les retards et les voies sont relus au plus une fois par minute, seulement quand vous posez une
  question.
- La recherche se fait sur votre machine : ce serveur n'envoie vos trajets à personne.
- Tout est lu à la source, sauf les cartes de réduction : aucune source ouverte ne les publie. Elles
  sont dans [`cards.toml`](src/sncf_mcp/cards.toml), relu en ligne chaque jour. Un agent compare ces
  fiches aux pages officielles et [propose les changements](.github/agents/cartes.agent.md) ; une
  personne les valide.

<details>
<summary><b>Variables d'environnement</b> (toutes facultatives)</summary>

| Variable | Rôle |
|---|---|
| `SNCF_MCP_CACHE_DIR` | Dossier du cache |
| `SNCF_GTFS_URL` | Horaires |
| `SNCF_TRIP_UPDATES_URL` | Retards et suppressions |
| `SNCF_ALERTS_URL` | Messages d'information |
| `SNCF_PLATFORMS_URL` | Voies |
| `SNCF_TGV_FARES_URL`, `SNCF_INTERCITES_FARES_URL` | Prix |
| `SNCF_CARDS_URL` | Fiches des cartes de réduction |
| `SNCF_VENDOR_IDS_URL` | Codes de gares pour le lien d'achat |

</details>

## Contribuer

Les signalements de bugs et les propositions sont bienvenus dans les
[issues](https://github.com/guenichone/sncf-mcp/issues). Pour un horaire faux, indiquez la gare, le
numéro du train, l'heure de la question et ce qu'affichait la SNCF.

```bash
git clone https://github.com/guenichone/sncf-mcp && cd sncf-mcp
uv sync
uv run pytest                          # tests, sans internet
uv run pytest -m live                  # contrôle sur les vraies données SNCF
uv run ruff check . && uv run mypy     # style et typage
```

| Fichier | Rôle |
|---|---|
| `server.py` | Outils exposés au client MCP |
| `service.py` | Réponse à chaque question |
| `routing.py` | Calcul d'itinéraires |
| `timetable.py` | Fusion de l'horaire et du temps réel |
| `schedule.py`, `realtime.py`, `platforms.py`, `prices.py`, `booking.py` | Lecture des sources |

**Une carte de réduction a changé ?** Corrigez sa fiche dans `cards.toml`, avec le lien officiel et la
date de lecture. Tous les utilisateurs recevront la correction sans rien réinstaller.

Une correction de bug doit venir avec un test qui échoue sans elle.

## Licence et données

Le code est sous licence [MIT](LICENSE). Les données gardent la leur :

| Données | Source | Licence |
|---|---|---|
| Horaires, temps réel, voies | [SNCF Voyageurs](https://ressources.data.sncf.com/explore/dataset/horaires-sncf/), via [transport.data.gouv.fr](https://transport.data.gouv.fr/datasets/horaires-sncf) | ODbL |
| Prix TGV INOUI et OUIGO | [SNCF Voyageurs](https://www.data.gouv.fr/datasets/tarifs-tgv-inoui-et-ouigo) | ODbL |
| Prix Intercités | [SNCF Open Data](https://ressources.data.sncf.com/explore/dataset/tarifs-intercites/) | Voir la source |
| Codes de gares | [trainline-eu/stations](https://github.com/trainline-eu/stations) | ODbL |

Projet indépendant, sans lien avec la SNCF ni Trainline. Les informations sont données sans garantie :
vérifiez-les avant de voyager.

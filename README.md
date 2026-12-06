# Pokédex Damage Calculator

[![Tests](https://github.com/yahir-langumas/pokedex-damage-calc/actions/workflows/tests.yml/badge.svg)](https://github.com/yahir-langumas/pokedex-damage-calc/actions/workflows/tests.yml)

A full-stack Django web app for calculating Pokémon battle damage, building teams, and browsing the Pokédex, built on [PokeAPI](https://pokeapi.co/) data. Pick an attacker, a defender and a move to see all 16 damage rolls, how much HP it takes and the chance to KO, using real Gen 9 battle mechanics.

**[Try the live site](https://pokecalc.0fq2cg9mvkzy8.us-east-2.cs.amazonlightsail.com/)**

![The damage calculator updating live as Life Orb, a critical hit and a new defender are picked](docs/images/damage-calculator.gif)

## About

The damage formula is based on [Smogon's open-source damage calculator](https://github.com/smogon/damage-calc): the same steps, in the same order, with the same rounding. Every full damage result in the tests was checked roll for roll against [Smogon's calc](https://calc.pokemonshowdown.com/).

## Features

- **Damage calculator:** pick two Pokémon, a move, each side's build, and the weather, terrain, and screens. See all 16 rolls, the % of HP, the KO chance, and a Smogon-style summary line. Results update live, and every calc has a link you can share.
- **Damage engine:** the Gen 9 formula with all 314 abilities and 218 held items, including multi-hit moves, moves whose power changes, and battle forms.
- **Team builder:** build your team and an enemy team of up to six, with full sets and real stats. Both teams are saved in the link.
- **Team matchups:** a grid of each Pokémon's best hit on each enemy and its best hit back, linking to that calc.
- **Quick calc:** type a battle like "Flutter Mane Moonblast on Kingambit" and the calculator opens filled in. An AI (Gemini, Claude or OpenAI, whichever has a key) turns the sentence into inputs, every name, move, item and ability is checked against the database, and the damage engine does the math. Anything you don't say comes from the common sets.
- **Common sets:** picking a Pokémon fills in its most used ability, item, nature, EVs, and moves from Smogon's monthly usage stats, in every calculator and the team builder. Running your own set? Turn off **Fill in common sets** and picking a Pokémon leaves your set alone.
- **Doubles calculator:** every hit in a 2v2 battle, with spread moves, Intimidate, Helping Hand, doubles screens, and allies' abilities like Friend Guard.
- **Pokédex and moves:** search all 1,025 Pokémon, with links to Bulbapedia, Smogon, and Limitless VGC, plus every move's stats.

## Screenshots

**Home page:** a live doubles calc, with Flutter Mane's Dazzling Gleam hitting both foes.

![The home page, with Flutter Mane's Dazzling Gleam hitting Chien-Pao and Rillaboom](docs/images/home.png)

**Damage calculator:** Life Orb Garchomp's Earthquake against Kingambit.

![The damage calculator showing Life Orb Garchomp's Earthquake against Kingambit](docs/images/damage-calculator.png)

**Doubles calculator:** Groudon and Rayquaza against Bronzong and Kyogre.

![The doubles calculator's damage tables for Groudon, Rayquaza, Bronzong and Kyogre](docs/images/doubles-calculator.png)

**Team matchups:** the 2016 World Championships final, Wolfe Glick's team against Jonathan Evans'.

![The matchup grid for Wolfe Glick's team against Jonathan Evans' team](docs/images/team-matchups.png)

**Pokédex**

![The Pokédex grid](docs/images/pokedex.png)

## Tech Stack

- **Backend:** Django (Python) with SQLite, and [PokeAPI](https://pokeapi.co/) data loaded with `requests`
- **AI:** [Gemini](https://aistudio.google.com/), the [Claude API](https://platform.claude.com/) and the [OpenAI API](https://platform.openai.com/), all with structured JSON output, for Quick calc. It tries them in that order and moves on when one fails.
- **Frontend:** server-rendered HTML/CSS and vanilla JavaScript, with no frontend framework
- **Testing & CI:** Django's test framework, with GitHub Actions running the tests, Ruff, and a coverage report on every push and pull request
- **Deployment:** Docker (Gunicorn + WhiteNoise) on AWS Lightsail Containers

## Getting Started

```bash
git clone https://github.com/yahir-langumas/pokedex-damage-calc.git
cd pokedex-damage-calc
python -m venv venv
source venv/bin/activate    # Windows: venv\Scripts\activate
pip install -r requirements.txt

export DJANGO_DEBUG=True    # Windows PowerShell: $env:DJANGO_DEBUG="True"
python manage.py migrate
python manage.py loaddata pokedata
python manage.py runserver
```

Then visit `http://127.0.0.1:8000/`. Quick calc only shows up with an AI key: set any of `GEMINI_API_KEY`, `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` (in `.env` for Docker) before `runserver`. Gemini has a free tier. To refresh the data from PokeAPI instead of the saved copy, run `import_types`, `import_moves`, `import_species`, and `import_learnset` with `python manage.py` (this takes a while). Then run `import_sets` to get last month's common sets from Smogon, or `import_sets --month 2026-11` for a given month.

## Running Tests

```bash
python manage.py test
```

With `DJANGO_DEBUG` set, this runs 525 tests covering the damage engine, the calculator, team builder, matchup and doubles pages, common sets, Quick calc, and the PokeAPI and Smogon imports (with every AI, PokeAPI and Smogon faked).

To check Quick calc against a real AI, run `python manage.py evaluate_quick_calc`. It runs 51 typed battles and prints how many came out right. Each run costs a few cents, or nothing on Gemini's free tier. Full damage results are checked roll for roll against Smogon's calculator.

## Credits & Attribution

- **[PokeAPI](https://pokeapi.co/):** all of the Pokémon data and sprite images.
- **[Smogon's damage calculator](https://calc.pokemonshowdown.com/)** ([source](https://github.com/smogon/damage-calc)): the damage formula here is based on it, and its results were used to check this calculator's numbers. MIT licensed, Copyright (c) 2013-2025 Honko and other contributors ([license](https://github.com/smogon/damage-calc/blob/master/LICENSE)).
- **[Smogon's usage stats](https://www.smogon.com/stats/):** the common sets, from Doubles OU and National Dex Doubles.
- **[Bulbapedia](https://bulbapedia.bulbagarden.net/):** reference for how abilities and held items work in battle.

This is a personal project and is not affiliated with or endorsed by Nintendo, Game Freak, The Pokémon Company, or Smogon.

## Roadmap

Done: the damage engine and calculator, the Pokédex and moves page, the live site, the team builder with enemy teams and matchups, the doubles calculator, and common sets.

- [ ] **Multi-hit moves:** pick how many times 2–5 hit moves hit (they count as 3 hits for now)
- [ ] **Accounts and saved teams:** sign up and log in to save your teams and come back to them

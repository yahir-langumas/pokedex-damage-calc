# Pokédex Damage Calculator

[![Tests](https://github.com/yahir-langumas/pokedex-damage-calc/actions/workflows/tests.yml/badge.svg)](https://github.com/yahir-langumas/pokedex-damage-calc/actions/workflows/tests.yml)

A Pokémon damage calculator built with Django. Pick an attacker, a defender and a move to see all 16 damage rolls, the % of HP taken and the chance to KO, using Gen 9 battle mechanics. Also includes a doubles calculator, a team builder and a searchable Pokédex, all built on [PokeAPI](https://pokeapi.co/) data.

**[Try the live site](https://pokecalc.0fq2cg9mvkzy8.us-east-2.cs.amazonlightsail.com/)**

![Typing "Life Orb Garchomp Earthquake on Kingambit" into Quick calc opens the calculator filled in, then a critical hit and a new defender are picked](docs/images/damage-calculator.gif)

## About

The damage formula follows [Smogon's open-source damage calculator](https://github.com/smogon/damage-calc): same steps, same order, same rounding. Every full damage result in the tests is checked roll for roll against [Smogon's calc](https://calc.pokemonshowdown.com/).

## Features

- **Damage calculator:** set up both Pokémon, a move, their builds, and the weather, terrain and screens. Shows all 16 rolls, the % of HP, the KO chance and a Smogon-style summary line. Results update as you go, and every calc has a shareable link.
- **Quick calc:** type a battle like "Flutter Mane Moonblast on Kingambit" and the calculator opens filled in. An AI reads the sentence, every Pokémon, move, item and ability is checked against the database, and the damage engine does the math. Anything left out comes from the common sets. Got 100 out of 100 typed test battles right, including typos, shorthand like "EQ", and doubles.
- **Common sets:** picking a Pokémon fills in its most used ability, item, nature, EVs and moves from Smogon's monthly usage stats. Untick **Fill in common sets** to keep your own set.
- **Doubles calculator:** every hit in a 2v2, with spread moves, Intimidate, Helping Hand, doubles screens and ally abilities like Friend Guard.
- **Team builder and matchups:** build your team and an enemy team of up to six. The matchup grid shows each Pokémon's best hit on each enemy and the best hit back, and every square links to that calc.
- **Damage engine:** all 314 abilities and 218 held items, plus multi-hit moves, moves whose power changes, and battle forms.
- **Pokédex and moves:** search all 1,025 Pokémon, with links to Bulbapedia, Smogon and Limitless VGC, and every move's stats.

## Screenshots

**Damage calculator:** Life Orb Garchomp's Earthquake against Kingambit, typed into Quick calc.

![The damage calculator with "Life Orb Garchomp Earthquake on Kingambit" typed into Quick calc, showing a 56.2% chance to OHKO](docs/images/damage-calculator.png)

**Home page:** a live doubles calc, with Flutter Mane's Dazzling Gleam hitting both foes.

![The home page, with Flutter Mane's Dazzling Gleam hitting Chien-Pao and Rillaboom](docs/images/home.png)

**Doubles calculator:** Groudon and Rayquaza against Bronzong and Kyogre.

![The doubles calculator's damage tables for Groudon, Rayquaza, Bronzong and Kyogre](docs/images/doubles-calculator.png)

**Team matchups:** the 2016 World Championships final, Wolfe Glick's team against Jonathan Evans'.

![The matchup grid for Wolfe Glick's team against Jonathan Evans' team](docs/images/team-matchups.png)

**Pokédex**

![The Pokédex grid](docs/images/pokedex.png)

## Tech Stack

- **Backend:** Django and SQLite, with [PokeAPI](https://pokeapi.co/) data loaded with `requests`
- **AI:** Quick calc uses [Gemini](https://aistudio.google.com/) Flash-Lite on the free tier, with the [Claude API](https://platform.claude.com/) and the [OpenAI API](https://platform.openai.com/) as backups when they have a key. All three return structured JSON.
- **Frontend:** server-rendered HTML and CSS with plain JavaScript, no framework
- **Testing and CI:** Django's test framework, with GitHub Actions running the tests, Ruff and a coverage report on every push and pull request
- **Deployment:** Docker (Gunicorn and WhiteNoise) on AWS Lightsail Containers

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

Then open `http://127.0.0.1:8000/`.

Quick calc shows up once there's an AI key. Add `GEMINI_API_KEY` (free from [Google AI Studio](https://aistudio.google.com/)), `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` to a `.env` file in the project folder. Both `runserver` and Docker read it.

The saved data covers everything. To pull fresh data from PokeAPI, run `import_types`, `import_moves`, `import_species` and `import_learnset` with `python manage.py` (this takes a while). `import_sets` loads last month's common sets from Smogon, or `import_sets --month 2026-11` for a given month.

## Running Tests

```bash
python manage.py test
```

With `DJANGO_DEBUG` set, this runs 525 tests covering the damage engine, the calculators, the team builder and matchups, common sets, Quick calc, and the PokeAPI and Smogon imports. The AIs, PokeAPI and Smogon are faked, so no key or internet is needed.

`python manage.py evaluate_quick_calc` sends 100 typed battles (60 singles and 40 doubles, with typos, items, natures and abilities) to the real AI and prints how many came out right. Free on Gemini's free tier.

## Credits & Attribution

- **[PokeAPI](https://pokeapi.co/):** all of the Pokémon data and sprites.
- **[Smogon's damage calculator](https://calc.pokemonshowdown.com/)** ([source](https://github.com/smogon/damage-calc)): the damage formula is based on it, and its results were used to check this calculator's numbers. MIT licensed, Copyright (c) 2013-2025 Honko and other contributors ([license](https://github.com/smogon/damage-calc/blob/master/LICENSE)).
- **[Smogon's usage stats](https://www.smogon.com/stats/):** the common sets, from Doubles OU and National Dex Doubles.
- **[Bulbapedia](https://bulbapedia.bulbagarden.net/):** reference for how abilities and held items work in battle.

This is a personal project and isn't affiliated with or endorsed by Nintendo, Game Freak, The Pokémon Company or Smogon.

## Roadmap

Done: the damage engine and calculator, the Pokédex and moves page, the live site, the team builder with enemy teams and matchups, the doubles calculator, common sets and Quick calc.

- [ ] **Voice input:** a mic button to say the battle instead of typing it
- [ ] **Multi-hit moves:** pick how many times 2–5 hit moves hit (they count as 3 hits for now)
- [ ] **Accounts and saved teams:** sign up and log in to save your teams and come back to them

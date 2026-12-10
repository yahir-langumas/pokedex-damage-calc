# Pokédex Damage Calculator

[![Tests](https://github.com/yahir-langumas/pokedex-damage-calc/actions/workflows/tests.yml/badge.svg)](https://github.com/yahir-langumas/pokedex-damage-calc/actions/workflows/tests.yml)

A Pokémon damage calculator built with Django. Pick an attacker, a defender and a move to see all 16 damage rolls, the % of HP taken and the chance to KO, using Gen 9 battle mechanics. Also includes a doubles calculator, a team builder and a searchable Pokédex, all built on [PokeAPI](https://pokeapi.co/) data.

**[Try the live site](https://pokecalc.0fq2cg9mvkzy8.us-east-2.cs.amazonlightsail.com/)**

![The home page, with Flutter Mane's Dazzling Gleam hitting Chien-Pao and Rillaboom](docs/images/home.png)

## About

The damage formula follows [Smogon's open-source damage calculator](https://github.com/smogon/damage-calc): same steps, same order, same rounding. Every full damage result in the tests is checked roll for roll against [Smogon's calc](https://calc.pokemonshowdown.com/).

## Features

- **Damage calculator:** set up both Pokémon, a move, their builds, their current HP, and the weather, terrain and screens. Shows all 16 rolls, the % of HP, the KO chance and a Smogon-style summary line. Results update as you go, and every calc has a shareable link.
- **Quick calc:** type a battle like "Flutter Mane Moonblast on Kingambit" and the calculator opens filled in. An AI reads the sentence, every Pokémon, move, item and ability is checked against the database, and the damage engine does the math. HP like "at 50%" or "half health" fills in the HP boxes. Anything left out comes from the common sets. Got 100 out of 100 typed test battles right, including typos, shorthand like "EQ", and doubles.
- **Common sets:** picking a Pokémon fills in its most used ability, item, nature, EVs and moves from Smogon's monthly usage stats. Untick **Fill in common sets** to keep your own set.
- **Mega Evolution:** give a Pokémon its Mega Stone and it battles as its Mega, with the Mega's types, stats, ability and weight. Works in every calculator and in Quick calc, and covers all 92 Mega Stones, including the new ones from Legends: Z-A that Pokémon Champions uses. The sprite switches to the Mega too, and to the Origin, Primal or masked form for those held items. A few Legends: Z-A Megas don't have a sprite yet and show the regular one.
- **Doubles calculator:** every hit in a 2v2, with spread moves, Intimidate, Helping Hand, doubles screens and ally abilities like Friend Guard.
- **Regional and alternate forms:** 109 forms like Alolan Ninetales, Galarian Slowking, Hisuian Arcanine, Paldean Tauros, Bloodmoon Ursaluna, Rotom's appliances and the Therian forms, each with its own types, stats, abilities, moves, sprite and common set. A form counts as the same Pokémon as its regular form on a team, like in real formats. Megas, Primals and battle-only forms like Aegislash Blade still come from their item or ability.
- **HP bars:** set each Pokémon's current HP as a number or a %, and the other box fills itself in. A green, yellow or red HP bar shows what's left, like in the games. Works in both calculators, so abilities like Multiscale, Blaze and Sturdy use the HP you pick.
- **Team builder and matchups:** build your team and an enemy team of up to six. The matchup grid shows each Pokémon's best hit on each enemy and the best hit back, and every square links to that calc.
- **Damage engine:** all 314 abilities and 310 held items, plus multi-hit moves, moves whose power changes, and battle forms.
- **Pokédex and moves:** search all 1,025 Pokémon plus 109 regional and alternate forms, with links to Bulbapedia, Smogon and Limitless VGC, and every move's stats.

## Screenshots

**Damage calculator:** Life Orb Garchomp's Earthquake against Kingambit.

![The damage calculator showing Life Orb Garchomp's Earthquake against Kingambit, a 56.2% chance to OHKO](docs/images/damage-calculator.png)

**Quick calc:** typing the battle opens the calculator filled in, then a critical hit and a new defender are picked.

![Typing "Life Orb Garchomp Earthquake on Kingambit" into Quick calc opens the calculator filled in, then a critical hit and a new defender are picked](docs/images/damage-calculator.gif)

**Doubles calculator:** Groudon and Rayquaza against Bronzong and Kyogre.

![The doubles calculator's damage tables for Groudon, Rayquaza, Bronzong and Kyogre](docs/images/doubles-calculator.png)

**Team matchups:** the 2016 World Championships final, Wolfe Glick's team against Jonathan Evans'.

![The matchup grid for Wolfe Glick's team against Jonathan Evans' team](docs/images/team-matchups.png)

**Pokédex**

![The Pokédex grid](docs/images/pokedex.png)

## Tech Stack

- **Backend:** Django and SQLite, with [PokeAPI](https://pokeapi.co/) data loaded with `requests`
- **AI:** Quick calc uses [Gemini](https://aistudio.google.com/) Flash-Lite on the free tier. [Groq](https://console.groq.com/) and [OpenRouter](https://openrouter.ai/)'s free NVIDIA Nemotron (both free), the [Claude API](https://platform.claude.com/) and the [OpenAI API](https://platform.openai.com/) are backups, tried in that order when they have a key. All five return structured JSON.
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

Quick calc shows up once there's an AI key. Add `GEMINI_API_KEY` (free from [Google AI Studio](https://aistudio.google.com/)), `GROQ_API_KEY` (free from [Groq](https://console.groq.com/keys)), `OPEN_ROUTER_API_KEY` (free from [OpenRouter](https://openrouter.ai/keys)), `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` to a `.env` file in the project folder. Both `runserver` and Docker read it.

The saved data covers everything. To pull fresh data from PokeAPI, run `import_types`, `import_moves`, `import_species` and `import_learnset` with `python manage.py` (this takes a while). `import_species` and `import_learnset` take `--forms-only` to just refresh the alternate forms. `import_learnset` also adds the moves PokeAPI is missing from Pokémon Showdown's data, and `import_learnset --showdown-only` does only that. `import_sets` loads last month's common sets from Smogon, or `import_sets --month 2026-11` for a given month.

## Running Tests

```bash
python manage.py test
```

With `DJANGO_DEBUG` set, this runs 767 tests covering the damage engine, the calculators, the team builder and matchups, common sets, Quick calc, and the PokeAPI and Smogon imports. The AIs, PokeAPI and Smogon are faked, so no key or internet is needed.

`python manage.py evaluate_quick_calc` sends 100 typed battles (60 singles and 40 doubles, with typos, items, natures and abilities) to the real AI and prints how many came out right. Free on Gemini's free tier.

## Credits & Attribution

- **[PokeAPI](https://pokeapi.co/):** all of the Pokémon data and sprites, except for the ones below.
- **[Pokémon Showdown](https://github.com/smogon/pokemon-showdown):** the Mega Evolution data, the moves PokeAPI is missing, and the sprites for Megas and alternate forms.
- **[Smogon's damage calculator](https://calc.pokemonshowdown.com/)** ([source](https://github.com/smogon/damage-calc)): the damage formula is based on it, and its results were used to check this calculator's numbers. MIT licensed, Copyright (c) 2013-2025 Honko and other contributors ([license](https://github.com/smogon/damage-calc/blob/master/LICENSE)).
- **[Smogon's usage stats](https://www.smogon.com/stats/):** the common sets, from Doubles OU and National Dex Doubles.
- **[Bulbapedia](https://bulbapedia.bulbagarden.net/):** reference for how abilities and held items work in battle.

This is a personal project and isn't affiliated with or endorsed by Nintendo, Game Freak, The Pokémon Company or Smogon.

## Roadmap

Done: the damage engine and calculator, the Pokédex and moves page, the live site, the team builder with enemy teams and matchups, the doubles calculator, common sets, Quick calc and Mega Evolution.

- [ ] **Voice input:** a mic button to say the battle instead of typing it
- [ ] **Multi-hit moves:** pick how many times 2–5 hit moves hit (they count as 3 hits for now)
- [ ] **Accounts and saved teams:** sign up and log in to save your teams and come back to them

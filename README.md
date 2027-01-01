# Pokédex Damage Calculator

[![Tests](https://github.com/yahir-langumas/pokedex-damage-calc/actions/workflows/tests.yml/badge.svg)](https://github.com/yahir-langumas/pokedex-damage-calc/actions/workflows/tests.yml)

A Gen 9 Pokémon damage calculator built with Django. Pick an attacker, a defender and a move to get all 16 rolls, the % of HP and the chance to KO.

**[Try the live site](https://pokecalc.0fq2cg9mvkzy8.us-east-2.cs.amazonlightsail.com/)**

![The home page, with Flutter Mane's Dazzling Gleam hitting Chien-Pao and Rillaboom](docs/images/home.png)

## Accuracy

The formula follows [Smogon's damage calculator](https://github.com/smogon/damage-calc) step for step, and the tests check results roll for roll against [Smogon's calc](https://calc.pokemonshowdown.com/).

## Features

- **Damage calculator:** builds, HP, weather, terrain and screens, with a Smogon-style summary and a shareable link. A blank weather or terrain box uses what abilities like Drizzle set.
- **Quick calc:** type "Flutter Mane Moonblast on Kingambit at 50%" and the calc opens filled in. 100/100 on typed test battles, typos and doubles included. Or click Speak and say it.
- **Doubles calculator:** spread moves, Intimidate, Helping Hand and ally abilities. When an ally has a support move picked, like Helping Hand, Coaching or Aromatic Mist, each hit also shows the damage if it's used.
- **Team builder:** your team against an enemy team, with each Pokémon's best hit both ways.
- **Showdown import and export:** paste a team from Pokémon Showdown into the team builder or doubles calc, or copy a side back out in Showdown's format.
- **Common sets:** abilities, items, EVs and moves filled in from Smogon's usage stats.
- **Mega Evolution:** all 92 Mega Stones, Legends: Z-A included, with Mega sprites.
- **Forms:** 109 regional and alternate forms, like Alolan Ninetales and Bloodmoon Ursaluna.
- **HP bars:** set HP as a number or %, with a bar that changes color like in the games.
- **Full engine:** all 314 abilities and 310 items.
- **Pokédex:** all 1,025 Pokémon and every move, searchable.

## Screenshots

**Damage calculator:** Life Orb Garchomp's Earthquake on Kingambit.

![The damage calculator showing Life Orb Garchomp's Earthquake against Kingambit, a 56.2% chance to OHKO](docs/images/damage-calculator.png)

**Quick calc:** type the battle and the calculator opens filled in.

![Typing "Life Orb Garchomp Earthquake on Kingambit" into Quick calc opens the calculator filled in, then a critical hit and a new defender are picked](docs/images/damage-calculator.gif)

**Doubles calculator:** Groudon and Rayquaza against Bronzong and Kyogre.

![The doubles calculator's damage tables for Groudon, Rayquaza, Bronzong and Kyogre](docs/images/doubles-calculator.png)

**Team matchups:** the 2016 World Championships final, Wolfe Glick against Jonathan Evans.

![The matchup grid for Wolfe Glick's team against Jonathan Evans' team](docs/images/team-matchups.png)

**Pokédex**

![The Pokédex grid](docs/images/pokedex.png)

## Tech Stack

- **Backend:** Django, SQLite and [PokeAPI](https://pokeapi.co/) data
- **AI:** [Gemini](https://aistudio.google.com/) Flash-Lite, with [Groq](https://console.groq.com/), [OpenRouter](https://openrouter.ai/), [Claude](https://platform.claude.com/) and [OpenAI](https://platform.openai.com/) as backups. Groq Whisper turns the mic into text
- **Frontend:** HTML, CSS and plain JavaScript
- **CI:** GitHub Actions running the tests, Ruff and coverage
- **Deployment:** Docker on AWS Lightsail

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

**Quick calc** needs one AI key in a `.env` file: `GEMINI_API_KEY`, `GROQ_API_KEY` or `OPEN_ROUTER_API_KEY` (all free), or `ANTHROPIC_API_KEY` or `OPENAI_API_KEY`. The mic needs `GROQ_API_KEY`.

**Fresh data:** run `import_types`, `import_moves`, `import_species` and `import_learnset` with `python manage.py`. Add `--forms-only` to refresh just the forms, or `import_learnset --showdown-only` for just Showdown's moves. `import_sets` loads last month's common sets (`--month 2026-11` for another month).

## Running Tests

```bash
python manage.py test
```

879 tests, no key or internet needed. `python manage.py evaluate_quick_calc` scores the real AI on 100 typed battles.

## Credits

- **[PokeAPI](https://pokeapi.co/):** Pokémon data and sprites.
- **[Pokémon Showdown](https://github.com/smogon/pokemon-showdown):** Mega data, missing moves, and Mega and form sprites.
- **[Smogon's damage calculator](https://calc.pokemonshowdown.com/)** ([source](https://github.com/smogon/damage-calc)): the formula this calc is based on and checked against. MIT licensed, Copyright (c) 2013-2025 Honko and other contributors ([license](https://github.com/smogon/damage-calc/blob/master/LICENSE)).
- **[Smogon's usage stats](https://www.smogon.com/stats/):** the common sets.
- **[Bulbapedia](https://bulbapedia.bulbagarden.net/):** how abilities and items work.

Not affiliated with or endorsed by Nintendo, Game Freak, The Pokémon Company or Smogon.

## Roadmap

- [x] **Voice input:** say the battle instead of typing it
- [ ] **Terastallization:** pick a Tera type for the attacker or defender
- [ ] **Multi-hit moves:** pick how many times 2-5 hit moves hit
- [ ] **Accounts:** log in to save your teams

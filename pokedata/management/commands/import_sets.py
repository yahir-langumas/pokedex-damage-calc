import re
from datetime import date, timedelta
import requests
from django.core.management.base import BaseCommand, CommandError
from pokedata.forms import ITEMS, STAT_KEYS, learnable_moves
from pokedata.models import CommonSet, Moves, Species
from pokedata.stats import MAX_EV, NATURES

# Smogon's monthly usage stats.
STATS_URL = "https://www.smogon.com/stats/{month}/chaos/{format}.json"
# Doubles OU first, then National Dex Doubles for the rest.
DEFAULT_FORMATS = ["gen9doublesou-1500", "gen9nationaldexdoubles-1500"]
MAX_TOTAL_EVS = 510


# Smogon's names, like "chienpao" for "chien-pao".
def to_id(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


# Most used first.
def by_usage(options):
    return [name for name, weight in sorted(options.items(), key=lambda option: -option[1])]


class Command(BaseCommand):
    help = "Saves each Pokémon's most common set from Smogon's usage stats."

    def add_arguments(self, parser):
        parser.add_argument("--month", default=(date.today().replace(day=1) - timedelta(days=1)).strftime("%Y-%m"), help="Like 2026-11. Defaults to last month.")
        parser.add_argument("--formats", nargs="+", default=DEFAULT_FORMATS, help="Smogon's file names, like gen9doublesou-1500. Earlier ones win.")

    def handle(self, *args, **options):
        # Champions uses stat points, not EVs.
        if any("champions" in name for name in options["formats"]):
            raise CommandError("Champions formats use stat points instead of EVs. Use a Scarlet/Violet format.")
        # Plain names point at default forms, like "urshifu-single-strike".
        species = {to_id(pokemon.name): pokemon for pokemon in Species.objects.all()}
        for pokemon in Species.objects.all():
            species.setdefault(to_id(pokemon.name.split("-")[0]), pokemon)
        items = {to_id(item): item for item in ITEMS}
        moves = {to_id(name): name for name in Moves.objects.values_list("name", flat=True)}
        saved = set()
        for stats_format in options["formats"]:
            response = requests.get(STATS_URL.format(month=options["month"], format=stats_format), timeout=60)
            response.raise_for_status()
            self.save_sets(response.json()["data"], species, items, moves, saved)
        # Drops sets nobody used this month.
        CommonSet.objects.exclude(name__in=saved).delete()
        self.stdout.write(f"Saved {len(saved)} sets from {', '.join(options['formats'])} ({options['month']}).")

    # Saves each new Pokémon's top set from one format.
    def save_sets(self, usage, species, items, moves, saved):
        for name in sorted(usage, key=lambda name: -usage[name]["usage"]):
            pokemon = species.get(to_id(name))
            # Skips forms not in the database and Pokémon already saved.
            if pokemon is None or pokemon.name in saved:
                continue
            stats = usage[name]
            abilities = {to_id(ability): ability for ability in pokemon.abilities}
            ability = next((abilities[key] for key in by_usage(stats["Abilities"]) if key in abilities), pokemon.abilities[0])
            item = next((items[key] for key in by_usage(stats["Items"]) if key in items), "")
            legal = set(learnable_moves(pokemon).values_list("name", flat=True)) or set(moves.values())
            picked = [moves[key] for key in by_usage(stats["Moves"]) if moves.get(key) in legal][:4]
            spread = next((spread for spread in map(read_spread, by_usage(stats["Spreads"])) if spread), None)
            if spread is None:
                continue
            nature, evs = spread
            CommonSet.objects.update_or_create(name=pokemon.name, defaults={"ability": ability, "item": item, "nature": nature, "evs": evs, "moves": picked})
            saved.add(pokemon.name)


# "Timid:4/0/0/252/0/252" as a nature and EVs, or None if it's not legal.
def read_spread(spread):
    nature, _, numbers = spread.partition(":")
    values = [int(value) for value in numbers.split("/") if value.isdigit()]
    if nature.lower() not in NATURES or len(values) != len(STAT_KEYS) or max(values) > MAX_EV or sum(values) > MAX_TOTAL_EVS:
        return None
    return nature.lower(), dict(zip(STAT_KEYS, values))

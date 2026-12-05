import re
from datetime import date, timedelta
import requests
from django.core.management.base import BaseCommand, CommandError
from pokedata.forms import ITEMS, STAT_KEYS, learnable_moves
from pokedata.models import CommonSet, Moves, Species
from pokedata.stats import MAX_EV, NATURES

# Smogon's monthly usage stats. "chaos" files have each Pokémon's abilities, items, spreads and moves, weighted by how often they're used.
STATS_URL = "https://www.smogon.com/stats/{month}/chaos/{format}.json"
# Scarlet/Violet Doubles OU first (the most battles), then National Dex Doubles for Pokémon it doesn't have. Both use real EVs, like the calc.
DEFAULT_FORMATS = ["gen9doublesou-1500", "gen9nationaldexdoubles-1500"]
MAX_TOTAL_EVS = 510


# Smogon writes names without spaces or dashes, like "chienpao" for "chien-pao".
def to_id(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


# The most used option first.
def by_usage(options):
    return [name for name, weight in sorted(options.items(), key=lambda option: -option[1])]


class Command(BaseCommand):
    help = "Saves each Pokémon's most common set from Smogon's usage stats."

    def add_arguments(self, parser):
        parser.add_argument("--month", default=(date.today().replace(day=1) - timedelta(days=1)).strftime("%Y-%m"), help="Like 2026-11. Defaults to last month.")
        parser.add_argument("--formats", nargs="+", default=DEFAULT_FORMATS, help="Smogon's file names, like gen9doublesou-1500. Earlier ones win.")

    def handle(self, *args, **options):
        # Champions spreads are stat points (32 max), not EVs, so they'd fill the calc wrong.
        if any("champions" in name for name in options["formats"]):
            raise CommandError("Champions formats use stat points instead of EVs. Use a Scarlet/Violet format.")
        # Default forms are saved with a suffix, like "urshifu-single-strike", so the plain name points at them too.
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
        # Pokémon nobody used this month lose their old set.
        CommonSet.objects.exclude(name__in=saved).delete()
        self.stdout.write(f"Saved {len(saved)} sets from {', '.join(options['formats'])} ({options['month']}).")

    # Saves the top set of each Pokémon in one format's stats that isn't saved yet.
    def save_sets(self, usage, species, items, moves, saved):
        for name in sorted(usage, key=lambda name: -usage[name]["usage"]):
            pokemon = species.get(to_id(name))
            # Forms like Mega Charizard aren't in the database, and a Pokémon's top entry beats its other forms.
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


# "Timid:4/0/0/252/0/252" as ("timid", {"hp": 4, ...}). None if it isn't a real nature and EV spread.
def read_spread(spread):
    nature, _, numbers = spread.partition(":")
    values = [int(value) for value in numbers.split("/") if value.isdigit()]
    if nature.lower() not in NATURES or len(values) != len(STAT_KEYS) or max(values) > MAX_EV or sum(values) > MAX_TOTAL_EVS:
        return None
    return nature.lower(), dict(zip(STAT_KEYS, values))

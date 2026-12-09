# Import Api data into database
import requests
from django.core.management.base import BaseCommand
from pokedata.forms import SHOWDOWN_NAMES, to_id
from pokedata.models import Learnset, Moves, Species

# The games to take a pokemon's moves from, in order. Scarlet-Violet first, then Pokemon Champions, then the newest main game the pokemon is in.
GAMES = ["scarlet-violet", "champions", "sword-shield", "brilliant-diamond-shining-pearl", "ultra-sun-ultra-moon", "sun-moon", "omega-ruby-alpha-sapphire", "x-y",
         "black-2-white-2", "black-white", "heartgold-soulsilver", "platinum", "diamond-pearl", "emerald", "firered-leafgreen", "ruby-sapphire",
         "crystal", "gold-silver", "yellow", "red-blue"]
# Pokémon Showdown's move and Pokémon data. PokeAPI is missing some moves, mostly for older Pokémon and some forms, so Showdown's fill them in.
SHOWDOWN_LEARNSETS = "https://play.pokemonshowdown.com/data/learnsets.json"
SHOWDOWN_POKEDEX = "https://play.pokemonshowdown.com/data/pokedex.json"


# Every move Showdown lists for a Pokémon with how it's learned, like {"earthquake": ["9M", "8L1"]}.
# Forms like Rotom-Wash also get their regular form's moves, and forms without a list of their own, like Deoxys-Attack, use their regular form's.
def showdown_sources(key, learnsets, pokedex):
    sources = {}
    while key in learnsets or key in pokedex:
        own = learnsets.get(key, {}).get("learnset")
        for move, ways in (own or {}).items():
            sources.setdefault(move, []).extend(ways)
        entry = pokedex.get(key, {})
        parent = entry.get("changesFrom") or (entry.get("baseSpecies") if own is None else None)
        if not parent or to_id(parent) == key:
            break
        key = to_id(parent)
    return sources


# The moves Showdown says a Pokémon learns in the newest generation it's in, using this database's move names.
def showdown_moves(name, learnsets, pokedex, move_names):
    key = to_id(SHOWDOWN_NAMES.get(name, name))
    if key not in pokedex:
        # Regular forms are just the Pokémon's name on Showdown, like Landorus for landorus-incarnate.
        key = to_id(name.split("-")[0])
    sources = showdown_sources(key, learnsets, pokedex)
    generations = [int(way[0]) for ways in sources.values() for way in ways if way[0].isdigit()]
    if not generations:
        return set()
    newest = str(max(generations))
    return {move_names[move] for move, ways in sources.items() if move in move_names and any(way.startswith(newest) for way in ways)}


class Command(BaseCommand): 
    def add_arguments(self, parser):
        parser.add_argument("--forms-only", action="store_true", help="Only import the moves for alternate forms, like Ursaluna-Bloodmoon.")
        parser.add_argument("--showdown-only", action="store_true", help="Only add Showdown's moves to the saved learnsets, without asking PokeAPI again.")

    def handle(self, *args, **options):
        # Showdown's data is one big file each, so it's fetched once before the loop.
        showdown_response = requests.get(SHOWDOWN_LEARNSETS, timeout = 60)
        showdown_response.raise_for_status()
        showdown_learnsets = showdown_response.json()
        showdown_response = requests.get(SHOWDOWN_POKEDEX, timeout = 60)
        showdown_response.raise_for_status()
        showdown_pokedex = showdown_response.json()
        move_names = {to_id(name): name for name in Moves.objects.values_list("name", flat=True)}

        # --showdown-only adds Showdown's moves to the saved learnsets without asking PokeAPI again.
        if options["showdown_only"]:
            for learnset in Learnset.objects.all():
                learnset.moves = sorted(set(learnset.moves) | showdown_moves(learnset.name, showdown_learnsets, showdown_pokedex, move_names))
                learnset.save()
            return

        species_id = 1
        max_species_id = 1025
        # --forms-only skips straight to the alternate forms.
        if options["forms_only"]:
            species_id = max_species_id + 1
        while species_id <= max_species_id:
            poke_api_response = requests.get(f"https://pokeapi.co/api/v2/pokemon/{species_id}/", timeout = 10)
            poke_api_response.raise_for_status()  # Raise an error if the request was unsuccessful
            pokemon_learnset = poke_api_response.json()
            # The moves the pokemon can learn in each game. A set is used here because pokemon can learn the same move in multiple ways, like leveling up or TM's.
            moves_by_game = {}
            for move_entry in pokemon_learnset["moves"]: 
                for version_detail in move_entry["version_group_details"]: 
                    moves_by_game.setdefault(version_detail["version_group"]["name"], set()).add(move_entry["move"]["name"])
            # Uses the first game in GAMES the pokemon has moves in.
            moves_known = next((moves_by_game[game] for game in GAMES if moves_by_game.get(game)), set())
            # Adds the moves PokeAPI is missing from Showdown's data.
            moves_known |= showdown_moves(pokemon_learnset["name"], showdown_learnsets, showdown_pokedex, move_names)
            pokedex_id = pokemon_learnset["id"]
            # update_or_create, so running it again picks up new moves.
            Learnset.objects.update_or_create( 
                species_id = pokedex_id,
                defaults = {
                    "name": pokemon_learnset["name"],
                    "moves": sorted(moves_known)
                }
            )
            species_id += 1

        # Alternate forms' ids skip around (10001 and up), so they come from the database. Run import_species first.
        for form in Species.objects.filter(dex_number__isnull = False):
            poke_api_response = requests.get(f"https://pokeapi.co/api/v2/pokemon/{form.pokedex_id}/", timeout = 10)
            poke_api_response.raise_for_status()
            pokemon_learnset = poke_api_response.json()
            moves_by_game = {}
            for move_entry in pokemon_learnset["moves"]:
                for version_detail in move_entry["version_group_details"]:
                    moves_by_game.setdefault(version_detail["version_group"]["name"], set()).add(move_entry["move"]["name"])
            moves_known = next((moves_by_game[game] for game in GAMES if moves_by_game.get(game)), set())
            moves_known |= showdown_moves(form.name, showdown_learnsets, showdown_pokedex, move_names)
            Learnset.objects.update_or_create(
                species_id = form.pokedex_id,
                defaults = {
                    "name": pokemon_learnset["name"],
                    "moves": sorted(moves_known)
                }
            )

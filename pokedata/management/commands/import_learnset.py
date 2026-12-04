# Import Api data into database 
import requests 
from django.core.management.base import BaseCommand
from pokedata.models import Learnset

# The games to take a pokemon's moves from, in order. Scarlet-Violet first, then Pokemon Champions, then the newest main game the pokemon is in.
GAMES = ["scarlet-violet", "champions", "sword-shield", "brilliant-diamond-shining-pearl", "ultra-sun-ultra-moon", "sun-moon", "omega-ruby-alpha-sapphire", "x-y",
         "black-2-white-2", "black-white", "heartgold-soulsilver", "platinum", "diamond-pearl", "emerald", "firered-leafgreen", "ruby-sapphire",
         "crystal", "gold-silver", "yellow", "red-blue"]


class Command(BaseCommand): 
    def handle(self, *args, **options):
        species_id = 1
        max_species_id = 1025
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
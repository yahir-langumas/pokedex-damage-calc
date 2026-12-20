# Import Api data into database

import requests
from django.core.management.base import BaseCommand
from pokedata.damage_calculator import BATTLE_FORMS
from pokedata.models import Species

# Forms the calc gets from a held item or not at all (Megas, Primals, masks, Gigantamax, Totems), and look-alikes that never battle.
SKIPPED_WORDS = ("-mega", "-gmax", "-totem", "-primal", "-mask", "-cap", "-starter", "-power-construct", "-battle-bond", "-eternamax")
# Forms a Pokémon only takes mid-battle. The calc changes into them itself, or they don't matter for damage.
BATTLE_ONLY = set(BATTLE_FORMS) | {
    "darmanitan-galar-zen", "mimikyu-busted", "cramorant-gulping", "cramorant-gorging", "morpeko-hangry", "greninja-ash", "necrozma-ultra",
    "terapagos-stellar", "castform-sunny", "castform-rainy", "castform-snowy",
    "minior-red", "minior-orange", "minior-yellow", "minior-green", "minior-blue", "minior-indigo", "minior-violet",
}


# A form is skipped if the calc handles it some other way, or it's Pikachu in a costume.
def skipped(name):
    return any(word in name for word in SKIPPED_WORDS) or name in BATTLE_ONLY or name.startswith("pikachu-")


# Use the API to get the data for each species (Pokemon) and its alternate forms, like Ursaluna-Bloodmoon, and store them in the database.

class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("--forms-only", action="store_true", help="Only import the alternate forms, like regional forms and Rotom's appliances.")

    def handle (self, *args, **options):
        species_id = 1
        max_species_id = 1025
        # --forms-only skips straight to the alternate forms.
        if options["forms_only"]:
            species_id = max_species_id + 1
        while species_id <= max_species_id:
            poke_api_response = requests.get(f"https://pokeapi.co/api/v2/pokemon/{species_id}/", timeout = 10)
            poke_api_response.raise_for_status()  # Raise an error if the request was unsuccessful
            pokemon_data = poke_api_response.json()
            pokemon_types = [type_info["type"]["name"] for type_info in pokemon_data["types"]]
            # PokeAPI's slot order: regular abilities first, hidden last. The first one is the default.
            pokemon_abilities = [ability_info["ability"]["name"] for ability_info in sorted(pokemon_data["abilities"], key=lambda ability_info: ability_info["slot"])]
            pokemon_stats = {stat_info["stat"]["name"]: stat_info["base_stat"] for stat_info in pokemon_data["stats"]}
            pokemon_total_stats = sum(pokemon_stats.values())
            Species.objects.get_or_create(
                pokedex_id = pokemon_data["id"],
                defaults= {
                    "name" : pokemon_data["name"],
                    "types" : pokemon_types,
                    "height" : pokemon_data["height"],
                    "weight" : pokemon_data["weight"],
                    "base_experience" : pokemon_data["base_experience"],
                    "abilities" : pokemon_abilities,
                    "stats" : pokemon_stats,
                    "total_stats" : pokemon_total_stats,
                    "sprite" : pokemon_data["sprites"]["other"]["official-artwork"]["front_default"],
                },
            )

            species_id +=1

        # Every Pokémon after the 1025 regular ones is an alternate form.
        forms_response = requests.get(f"https://pokeapi.co/api/v2/pokemon/?offset={max_species_id}&limit=2000", timeout = 10)
        forms_response.raise_for_status()
        for form in forms_response.json()["results"]:
            if skipped(form["name"]):
                continue
            poke_api_response = requests.get(form["url"], timeout = 10)
            poke_api_response.raise_for_status()
            pokemon_data = poke_api_response.json()
            pokemon_types = [type_info["type"]["name"] for type_info in pokemon_data["types"]]
            pokemon_abilities = [ability_info["ability"]["name"] for ability_info in sorted(pokemon_data["abilities"], key=lambda ability_info: ability_info["slot"])]
            pokemon_stats = {stat_info["stat"]["name"]: stat_info["base_stat"] for stat_info in pokemon_data["stats"]}
            pokemon_total_stats = sum(pokemon_stats.values())
            # The form's National Pokédex number, from its species, like 901 for Ursaluna-Bloodmoon.
            dex_number = int(pokemon_data["species"]["url"].rstrip("/").split("/")[-1])
            # Skip a form that battles exactly like one already saved, like Maushold-Family-Of-Three.
            saved_forms = Species.objects.filter(pokedex_id = dex_number) | Species.objects.filter(dex_number = dex_number)
            if any((saved.types, saved.abilities, saved.stats) == (pokemon_types, pokemon_abilities, pokemon_stats) for saved in saved_forms):
                continue
            Species.objects.get_or_create(
                pokedex_id = pokemon_data["id"],
                defaults= {
                    "name" : pokemon_data["name"],
                    "types" : pokemon_types,
                    "height" : pokemon_data["height"],
                    "weight" : pokemon_data["weight"],
                    "base_experience" : pokemon_data["base_experience"] or 0,  # Some forms have none.
                    "abilities" : pokemon_abilities,
                    "stats" : pokemon_stats,
                    "total_stats" : pokemon_total_stats,
                    "sprite" : pokemon_data["sprites"]["other"]["official-artwork"]["front_default"] or "",
                    "dex_number" : dex_number,
                },
            )

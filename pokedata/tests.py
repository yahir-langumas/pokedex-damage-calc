import importlib
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit
import anthropic
import httpx2
from unittest.mock import Mock, patch
import requests
from django.core.management import CommandError, call_command
from django.template import Context, Template
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import QueryDict
from django.test import TestCase, override_settings
from django.urls import clear_url_caches, reverse
import config.urls
from pokedata.models import CommonSet, Learnset, Moves, Species, Type
from pokedata.damage_calculator import MEGA_STONES, DamageCalculator, apply_stage, field_from_abilities, held_form, mega_evolve, chain_modifiers, damage_rolls, ko_chance_text, modifier_from, poke_round, to_4096
from pokedata.stats import DEFAULT_NATURE, calculate_stats, make_build
from pokedata.forms import ITEMS, DoublesForm, current_hp, learnable_moves, pretty, slug, species_ids, to_id
from pokedata.management.commands.import_species import skipped
from pokedata.management.commands.import_learnset import SHOWDOWN_LEARNSETS, SHOWDOWN_POKEDEX, showdown_moves, showdown_sources
from pokedata.views import form_from_query, hp_color, hp_details, intimidate, ready_slots
from pokedata.quick_calc import ASK, BUSY, CLAUDE_MODEL, DOWN, GEMINI_MODEL, GROQ_MODEL, MAX_AUDIO, MAX_LENGTH, OPEN_ROUTER_MODEL, OPENAI_MODEL, SYSTEM, UNHEARD, UNREADABLE, VOICE_MODEL, POKEMON, QuickCalcError, build_link, check_pokemon, quick_link, read_battle, strongest_moves, tidy
from pokedata.showdown import export_name, parse_team
from pokedata.templatetags.names import showdown_name, sprite

# Builds a DamageCalculator from Pokémon and move names.
def make_calc(attacker, defender, move, attacker_ability=None, defender_ability=None, attacker_item=None, defender_item=None, weather=None, attacker_build=None, defender_build=None):
    move_data = Moves.objects.get(name=move)
    return DamageCalculator(Species.objects.get(name=attacker), Species.objects.get(name=defender), move_data.type, move_data.power, move_data.name, None, None, weather, None, attacker_ability, defender_ability, attacker_item, defender_item, attacker_build, defender_build)
 
 
class TypeAndWeatherTests(TestCase):
    fixtures = ["pokedata"]
 
    # Fire is super effective on Grass.
    def test_super_effective(self):
        self.assertEqual(make_calc("charizard", "venusaur", "flamethrower").type_effectiveness_defender(), 2)
 
    # Normal moves can't hit Ghost types.
    def test_immune(self):
        self.assertEqual(make_calc("snorlax", "gengar", "tackle").type_effectiveness_defender(), 0)
 
    # Rain boosts Water moves by 50%.
    def test_rain_boosts_water(self):
        self.assertEqual(make_calc("blastoise", "snorlax", "surf", weather="rain").weather_move_power(), 135)

    # Sun boosts Fire moves and weakens Water moves by 50%.
    def test_sun(self):
        self.assertEqual(make_calc("charizard", "snorlax", "flamethrower", weather="sun").weather_move_power(), 135)
        self.assertEqual(make_calc("blastoise", "snorlax", "surf", weather="sun").weather_move_power(), 45)

    # Rain weakens Fire moves.
    def test_rain_weakens_fire(self):
        self.assertEqual(make_calc("charizard", "snorlax", "flamethrower", weather="rain").weather_move_power(), 45)

    # Weather doesn't change moves of other types.
    def test_weather_other_types(self):
        self.assertEqual(make_calc("machamp", "snorlax", "close-combat", weather="sun").weather_move_power(), 120)

    # Ground is super effective on both of Heatran's types, so it's 4x.
    def test_double_weakness(self):
        self.assertEqual(make_calc("garchomp", "heatran", "earthquake").type_effectiveness_defender(), 4)

    # Water resists Fire.
    def test_not_very_effective(self):
        self.assertEqual(make_calc("charizard", "blastoise", "flamethrower").type_effectiveness_defender(), 0.5)
 
 
class AbilityTests(TestCase):
    fixtures = ["pokedata"]
 
    # Levitate makes Ground moves miss.
    def test_levitate(self):
        self.assertEqual(make_calc("garchomp", "rotom", "earthquake", defender_ability="levitate").levitate_ability_defender(), 0)
 
    # Mold Breaker ignores Levitate.
    def test_mold_breaker_ignores_levitate(self):
        self.assertEqual(make_calc("excadrill", "rotom", "earthquake", "mold-breaker", "levitate").mold_breaker_ability_attacker(), [])
 
    # Huge Power doubles Attack.
    def test_huge_power(self):
        calc = make_calc("azumarill", "snorlax", "aqua-tail", attacker_ability="huge-power")
        self.assertEqual(calc.huge_power_ability_attacker(), calc.attacker_stats["attack"] * 2)
 
    # Thick Fat halves Fire damage.
    def test_thick_fat(self):
        self.assertEqual(make_calc("charizard", "snorlax", "flamethrower", defender_ability="thick-fat").thick_fat_ability_defender(), 45)
 
    # Technician boosts moves with 60 power or less.
    def test_technician(self):
        self.assertEqual(make_calc("scizor", "snorlax", "bullet-punch", attacker_ability="technician").technician_ability_attacker(), 60)

    # Adaptability makes STAB 2x instead of 1.5x, and does nothing for moves that aren't STAB.
    def test_adaptability(self):
        self.assertEqual(make_calc("porygon-z", "snorlax", "hyper-beam", attacker_ability="adaptability").adaptability_ability_attacker(), 2)
        self.assertEqual(make_calc("porygon-z", "snorlax", "hyper-beam", attacker_ability="download").adaptability_ability_attacker(), 1.5)
        self.assertEqual(make_calc("porygon-z", "snorlax", "shadow-ball", attacker_ability="adaptability").adaptability_ability_attacker(), 1)

    # Overgrow boosts Grass moves by 1.5x at 1/3 HP or less.
    def test_overgrow(self):
        calc = make_calc("venusaur", "snorlax", "energy-ball", attacker_ability="overgrow")
        self.assertEqual(calc.overgrow_ability_attacker(50, 155), 135)
        self.assertEqual(calc.overgrow_ability_attacker(155, 155), 90)

    # Fur Coat doubles Defense.
    def test_fur_coat(self):
        calc = make_calc("machamp", "furfrou", "close-combat", defender_ability="fur-coat")
        self.assertEqual(calc.fur_coat_ability_defender(), calc.defender_stats["defense"] * 2)

    # Reckless boosts recoil moves by 1.2x.
    def test_reckless(self):
        self.assertEqual(make_calc("staraptor", "snorlax", "double-edge", attacker_ability="reckless").reckless_ability_attacker(), 144)
        self.assertEqual(make_calc("staraptor", "snorlax", "tackle", attacker_ability="reckless").reckless_ability_attacker(), 40)

    # Mega Launcher boosts pulse moves and Sharpness boosts slicing moves by 1.5x.
    def test_mega_launcher_and_sharpness(self):
        self.assertEqual(make_calc("blastoise", "snorlax", "aura-sphere", attacker_ability="mega-launcher").mega_launcher_ability_attacker(), 120)
        self.assertEqual(make_calc("gallade", "snorlax", "leaf-blade", attacker_ability="sharpness").sharpness_ability_attacker(), 135)

    # Shadow Shield halves dmg at full HP.
    def test_shadow_shield(self):
        calc = make_calc("garchomp", "lunala", "earthquake", defender_ability="shadow-shield")
        self.assertEqual(calc.shadow_shield_ability_defender(100, 100), 50)
        self.assertEqual(calc.shadow_shield_ability_defender(99, 100), 100)
        
class ItemTests(TestCase):
    fixtures = ["pokedata"]
 
    # Oran Berry heals 10 HP at half HP or less.
    def test_oran_berry(self):
        self.assertEqual(make_calc("snorlax", "machamp", "tackle", attacker_item="oran-berry").oran_berry_item_attacker(40, 100), 10)
 
    # Klutz stops the Pokémon from using its item.
    def test_klutz(self):
        self.assertIsNone(make_calc("lopunny", "machamp", "tackle", attacker_ability="klutz", attacker_item="oran-berry").held_item_attacker())
 
    # Unnerve stops the other Pokémon from eating Berries.
    def test_unnerve(self):
        self.assertIsNone(make_calc("snorlax", "mewtwo", "tackle", defender_ability="unnerve", attacker_item="oran-berry").held_berry_attacker())

    # Life Orb boosts dmg by 1.3x and costs 10% HP, but Magic Guard stops the HP loss.
    def test_life_orb(self):
        self.assertEqual(make_calc("garchomp", "snorlax", "earthquake", attacker_item="life-orb").life_orb_item_attacker(), (1.3, 0.1))
        self.assertEqual(make_calc("clefable", "snorlax", "moonblast", attacker_ability="magic-guard", attacker_item="life-orb").life_orb_item_attacker(), (1.3, 0))

    # Choice Specs boosts Sp. Atk by 1.5x.
    def test_choice_specs(self):
        calc = make_calc("latios", "snorlax", "draco-meteor", attacker_item="choice-specs")
        self.assertEqual(calc.choice_specs_item_attacker(), calc.attacker_stats["special-attack"] * 1.5)

    # Charcoal boosts Fire moves by 1.2x but not other types.
    def test_type_boost_item(self):
        self.assertEqual(make_calc("charizard", "snorlax", "flamethrower", attacker_item="charcoal").type_boost_item_attacker(), 108)
        self.assertEqual(make_calc("charizard", "snorlax", "air-slash", attacker_item="charcoal").type_boost_item_attacker(), 75)

    # Fire Gem boosts Fire moves by 1.3x.
    def test_gem(self):
        self.assertEqual(make_calc("charizard", "snorlax", "flamethrower", attacker_item="fire-gem").gem_item_attacker(), 117)

    # Light Ball only works on Pikachu.
    def test_light_ball(self):
        pikachu = make_calc("pikachu", "snorlax", "thunderbolt", attacker_item="light-ball")
        self.assertEqual(pikachu.light_ball_item_attacker(), (pikachu.attacker_stats["attack"] * 2, pikachu.attacker_stats["special-attack"] * 2))
        raichu = make_calc("raichu", "snorlax", "thunderbolt", attacker_item="light-ball")
        self.assertEqual(raichu.light_ball_item_attacker(), (raichu.attacker_stats["attack"], raichu.attacker_stats["special-attack"]))

    # Metal Powder doubles Ditto's Defense.
    def test_metal_powder(self):
        calc = make_calc("machamp", "ditto", "close-combat", defender_item="metal-powder")
        self.assertEqual(calc.metal_powder_item_defender(), calc.defender_stats["defense"] * 2)

    
class StatTests(TestCase):
    fixtures = ["pokedata"]
 
    # With no build, a Pokémon is level 50 with 0 EVs, 31 IVs and a neutral nature.
    def test_default_build(self):
        machamp = Species.objects.get(name="machamp")
        self.assertEqual(calculate_stats(machamp.stats), {"hp": 165, "attack": 150, "defense": 100, "special-attack": 85, "special-defense": 105, "speed": 75})
 
    # 4 HP / 252 Atk / 252 Spe Jolly Garchomp. Matches Smogon's calc.
    def test_evs_and_nature(self):
        garchomp = Species.objects.get(name="garchomp")
        stats = calculate_stats(garchomp.stats, {"evs": {"hp": 4, "attack": 252, "speed": 252}, "nature": "jolly"})
        self.assertEqual((stats["hp"], stats["attack"], stats["special-attack"], stats["speed"]), (184, 182, 90, 169))
 
    # Lower levels mean lower stats.
    def test_level(self):
        garchomp = Species.objects.get(name="garchomp")
        self.assertEqual(calculate_stats(garchomp.stats, {"level": 1})["hp"], 13)
 
    # Shedinja always has 1 HP.
    def test_shedinja(self):
        shedinja = Species.objects.get(name="shedinja")
        self.assertEqual(calculate_stats(shedinja.stats, pokedex_id=shedinja.pokedex_id)["hp"], 1)
 
    # Levels over 50, more than 510 EVs and IVs over 31 aren't allowed.
    def test_bad_builds(self):
        for build in ({"level": 51}, {"evs": {"attack": 252, "speed": 252, "hp": 8}}, {"ivs": {"speed": 32}}):
            with self.assertRaises(ValueError):
                make_build(build)
 
    # The calculator uses real stats, so Choice Band boosts Machamp's level 50 Attack (150).
    def test_calculator_uses_real_stats(self):
        self.assertEqual(make_calc("machamp", "snorlax", "close-combat", attacker_item="choice-band").choice_band_item_attacker(), 225)

    # Adamant raises Attack by 10% and lowers Sp. Atk by 10%.
    def test_nature_raises_and_lowers(self):
        garchomp = Species.objects.get(name="garchomp")
        stats = calculate_stats(garchomp.stats, {"nature": "adamant"})
        self.assertEqual((stats["attack"], stats["special-attack"]), (165, 90))

    # All 5 neutral natures give the same stats.
    def test_neutral_natures(self):
        garchomp = Species.objects.get(name="garchomp")
        stats = calculate_stats(garchomp.stats)
        for nature in ("hardy", "docile", "serious", "bashful", "quirky"):
            self.assertEqual(calculate_stats(garchomp.stats, {"nature": nature}), stats)

    # make_build fills in level 50, 0 EVs, 31 IVs and a neutral nature.
    def test_make_build_defaults(self):
        build = make_build()
        self.assertEqual((build["level"], build["nature"]), (50, "serious"))
        self.assertEqual(set(build["evs"].values()), {0})
        self.assertEqual(set(build["ivs"].values()), {31})

    # Natures that don't exist aren't allowed.
    def test_bad_nature(self):
        with self.assertRaises(ValueError):
            make_build({"nature": "spicy"})

    # Level 0 and levels that aren't whole numbers aren't allowed.
    def test_bad_level_values(self):
        for level in (0, "50", 25.5):
            with self.assertRaises(ValueError):
                make_build({"level": level})

    # More than 252 EVs in one stat and negative IVs aren't allowed.
    def test_bad_ev_and_iv_values(self):
        with self.assertRaises(ValueError):
            make_build({"evs": {"attack": 253}})
        with self.assertRaises(ValueError):
            make_build({"ivs": {"hp": -1}})

    # Exactly 510 EVs is allowed.
    def test_max_evs_allowed(self):
        build = make_build({"evs": {"attack": 252, "speed": 252, "hp": 6}})
        self.assertEqual(sum(build["evs"].values()), 510)

    # 252 HP EVs gives Garchomp 215 HP.
    def test_hp_evs(self):
        garchomp = Species.objects.get(name="garchomp")
        self.assertEqual(calculate_stats(garchomp.stats, {"evs": {"hp": 252}})["hp"], 215)

    # 0 Speed IVs lowers Garchomp's Speed from 122 to 107.
    def test_zero_ivs(self):
        garchomp = Species.objects.get(name="garchomp")
        self.assertEqual(calculate_stats(garchomp.stats, {"ivs": {"speed": 0}})["speed"], 107)

# Calc helpers: Speed, Protosynthesis, weight, forms, ignored abilities and move type.
class SpeedTests(TestCase):
    fixtures = ["pokedata"]

    # A level 50 Garchomp with 0 Speed EVs has 122 Speed.
    def test_base_speed(self):
        self.assertEqual(make_calc("garchomp", "snorlax", "earthquake").final_speed_attacker(), 122)

    # +1 Speed is 1.5x.
    def test_speed_stage(self):
        self.assertEqual(make_calc("garchomp", "snorlax", "earthquake").final_speed_attacker({"speed": 1}), 183)

    # Choice Scarf is 1.5x and Iron Ball is 0.5x.
    def test_speed_items(self):
        self.assertEqual(make_calc("garchomp", "snorlax", "earthquake", attacker_item="choice-scarf").final_speed_attacker(), 183)
        self.assertEqual(make_calc("garchomp", "snorlax", "earthquake", attacker_item="iron-ball").final_speed_attacker(), 61)

    # Paralysis halves Speed, unless the Pokémon has Quick Feet (which boosts it 1.5x instead).
    def test_paralysis(self):
        species = Species.objects.get(name="garchomp")
        paralyzed = DamageCalculator(species, Species.objects.get(name="snorlax"), "ground", 100, "earthquake", "paralysis", None)
        quick_feet = DamageCalculator(species, Species.objects.get(name="snorlax"), "ground", 100, "earthquake", "paralysis", None, attacker_ability="quick-feet")
        self.assertEqual(paralyzed.final_speed_attacker(), 61)
        self.assertEqual(quick_feet.final_speed_attacker(), 183)

    # Swift Swim doubles Speed in rain.
    def test_swift_swim(self):
        self.assertEqual(make_calc("kingdra", "snorlax", "surf", attacker_ability="swift-swim", weather="rain").final_speed_attacker(), 210)

    # The defender version: Chlorophyll doubles Speed in sun.
    def test_defender_speed(self):
        self.assertEqual(make_calc("snorlax", "venusaur", "tackle", defender_ability="chlorophyll", weather="sun").final_speed_defender(), 200)

    # Quark Drive with Booster Energy boosts Iron Bundle's Speed (its highest stat) by 1.5x.
    def test_quark_drive_speed(self):
        self.assertEqual(make_calc("iron-bundle", "snorlax", "hydro-pump", attacker_ability="quark-drive", attacker_item="booster-energy").final_speed_attacker(), 234)

    # -1 Speed is 2/3.
    def test_speed_drop(self):
        self.assertEqual(make_calc("garchomp", "snorlax", "earthquake").final_speed_attacker({"speed": -1}), 81)

    # Sand Rush doubles Speed in sandstorm.
    def test_sand_rush(self):
        self.assertEqual(make_calc("excadrill", "snorlax", "earthquake", attacker_ability="sand-rush", weather="sandstorm").final_speed_attacker(), 216)

    # Slush Rush doubles Speed in snow.
    def test_slush_rush(self):
        self.assertEqual(make_calc("cetitan", "snorlax", "icicle-crash", attacker_ability="slush-rush", weather="snow").final_speed_attacker(), 186)


class ParadoxStatTests(TestCase):
    fixtures = ["pokedata"]

    # Without Protosynthesis or Quark Drive, nothing gets boosted.
    def test_not_active(self):
        self.assertIsNone(make_calc("garchomp", "snorlax", "earthquake").paradox_boosted_stat_attacker())

    # Quark Drive only works with Booster Energy or Electric Terrain.
    def test_needs_booster_or_terrain(self):
        self.assertIsNone(make_calc("iron-bundle", "snorlax", "hydro-pump", attacker_ability="quark-drive").paradox_boosted_stat_attacker())

    # Iron Bundle's highest stat is Speed.
    def test_highest_stat(self):
        self.assertEqual(make_calc("iron-bundle", "snorlax", "hydro-pump", attacker_ability="quark-drive", attacker_item="booster-energy").paradox_boosted_stat_attacker(), "speed")

    # Stat stages count, so +2 Sp. Atk makes Sp. Atk the highest instead.
    def test_stat_stages_count(self):
        calc = make_calc("iron-bundle", "snorlax", "hydro-pump", attacker_ability="quark-drive", attacker_item="booster-energy")
        self.assertEqual(calc.paradox_boosted_stat_attacker({"special-attack": 2}), "special-attack")

    # Great Tusk's Attack and Defense tie, and Attack wins ties.
    def test_ties_go_to_attack(self):
        self.assertEqual(make_calc("great-tusk", "snorlax", "headlong-rush", attacker_ability="protosynthesis", weather="sun").paradox_boosted_stat_attacker(), "attack")

    # The defender version.
    def test_defender(self):
        self.assertEqual(make_calc("snorlax", "iron-bundle", "tackle", defender_ability="quark-drive", defender_item="booster-energy").paradox_boosted_stat_defender(), "speed")


class WeightTests(TestCase):
    fixtures = ["pokedata"]

    # Weight is in hectograms. Snorlax is 460 kg.
    def test_base_weight(self):
        self.assertEqual(make_calc("snorlax", "machamp", "heavy-slam").final_weight_attacker(), 4600)

    # Heavy Metal doubles weight, Light Metal and Float Stone halve it.
    def test_weight_changes(self):
        self.assertEqual(make_calc("snorlax", "machamp", "heavy-slam", attacker_ability="heavy-metal").final_weight_attacker(), 9200)
        self.assertEqual(make_calc("snorlax", "machamp", "heavy-slam", attacker_ability="light-metal").final_weight_attacker(), 2300)
        self.assertEqual(make_calc("snorlax", "machamp", "heavy-slam", attacker_item="float-stone").final_weight_attacker(), 2300)

    # Light Metal and Float Stone together quarter it.
    def test_light_metal_and_float_stone(self):
        self.assertEqual(make_calc("snorlax", "machamp", "heavy-slam", attacker_ability="light-metal", attacker_item="float-stone").final_weight_attacker(), 1150)

    # The defender version.
    def test_defender_weight(self):
        self.assertEqual(make_calc("machamp", "snorlax", "low-kick", defender_ability="heavy-metal").final_weight_defender(), 9200)

    # Float Stone on the defender halves its weight.
    def test_defender_float_stone(self):
        self.assertEqual(make_calc("machamp", "snorlax", "low-kick", defender_item="float-stone").final_weight_defender(), 2300)


class BattleFormTests(TestCase):
    fixtures = ["pokedata"]

    # change_form swaps the form and stats without touching the database Pokémon.
    def test_change_form(self):
        calc = make_calc("groudon", "snorlax", "earthquake")
        original = calc.attacker
        primal_stats = {"hp": 100, "attack": 180, "defense": 160, "special-attack": 150, "special-defense": 90, "speed": 90}
        calc.change_form("attacker", "groudon-primal", ["ground", "fire"], primal_stats, "desolate-land")
        self.assertEqual((calc.attacker.name, calc.attacker.types, calc.attacker_abilities), ("groudon-primal", ["ground", "fire"], ["desolate-land"]))
        self.assertEqual(calc.attacker_stats["attack"], 200)
        self.assertEqual(original.name, "groudon")

    # Red Orb turns Groudon into Primal Groudon.
    def test_red_orb(self):
        calc = make_calc("groudon", "snorlax", "earthquake", attacker_item="red-orb")
        calc.use_battle_forms()
        self.assertEqual((calc.attacker.name, calc.attacker.types, calc.attacker_abilities), ("groudon-primal", ["ground", "fire"], ["desolate-land"]))

    # Blue Orb turns a defending Kyogre into Primal Kyogre.
    def test_blue_orb_defender(self):
        calc = make_calc("snorlax", "kyogre", "tackle", defender_item="blue-orb")
        calc.use_battle_forms()
        self.assertEqual((calc.defender.name, calc.defender_abilities), ("kyogre-primal", ["primordial-sea"]))

    # Aegislash goes into Blade Forme to attack, but King's Shield keeps it in Shield Forme.
    def test_stance_change(self):
        attacking = make_calc("aegislash-shield", "machamp", "shadow-ball")
        attacking.use_battle_forms()
        self.assertEqual(attacking.attacker.name, "aegislash-blade")
        self.assertEqual(attacking.attacker_stats["attack"], 160)
        shielding = make_calc("aegislash-shield", "machamp", "kings-shield")
        shielding.use_battle_forms()
        self.assertEqual(shielding.attacker.name, "aegislash-shield")

    # Castform turns Water type in rain.
    def test_castform(self):
        calc = make_calc("castform", "snorlax", "weather-ball", weather="rain")
        calc.use_battle_forms()
        self.assertEqual((calc.attacker.name, calc.attacker.types), ("castform-rainy", ["water"]))

    # Arceus turns Fire type with a Flame Plate.
    def test_arceus(self):
        calc = make_calc("arceus", "snorlax", "judgment", attacker_item="flame-plate")
        calc.use_battle_forms()
        self.assertEqual((calc.attacker.name, calc.attacker.types), ("arceus-fire", ["fire"]))

    # Ogerpon's Wellspring Mask makes it Grass/Water with Water Absorb.
    def test_ogerpon(self):
        calc = make_calc("ogerpon", "snorlax", "ivy-cudgel", attacker_item="wellspring-mask")
        calc.use_battle_forms()
        self.assertEqual((calc.attacker.name, calc.attacker.types, calc.attacker_abilities), ("ogerpon-wellspring-mask", ["grass", "water"], ["water-absorb"]))

    # Nothing changes for a Pokémon without a form-changing item or ability.
    def test_no_form(self):
        calc = make_calc("garchomp", "snorlax", "earthquake")
        calc.use_battle_forms()
        self.assertEqual(calc.attacker.name, "garchomp")


class IgnoreAbilityTests(TestCase):
    fixtures = ["pokedata"]

    # Without Mold Breaker, Levitate stays.
    def test_nothing_ignored(self):
        calc = make_calc("garchomp", "bronzong", "earthquake", defender_ability="levitate")
        calc.ignore_abilities()
        self.assertEqual(calc.defender_abilities, ["levitate"])

    # Mold Breaker ignores Levitate.
    def test_mold_breaker(self):
        calc = make_calc("excadrill", "bronzong", "earthquake", "mold-breaker", "levitate")
        calc.ignore_abilities()
        self.assertEqual(calc.defender_abilities, [""])

    # Ability Shield protects Levitate from Mold Breaker.
    def test_ability_shield(self):
        calc = make_calc("excadrill", "bronzong", "earthquake", "mold-breaker", "levitate", defender_item="ability-shield")
        calc.ignore_abilities()
        self.assertEqual(calc.defender_abilities, ["levitate"])

    # Mold Breaker can't ignore Shadow Shield.
    def test_unbreakable_ability(self):
        calc = make_calc("excadrill", "lunala", "earthquake", "mold-breaker", "shadow-shield")
        calc.ignore_abilities()
        self.assertEqual(calc.defender_abilities, ["shadow-shield"])

    # Sunsteel Strike ignores abilities like Mold Breaker does.
    def test_ability_ignoring_move(self):
        calc = make_calc("solgaleo", "bronzong", "sunsteel-strike", "full-metal-body", "levitate")
        calc.ignore_abilities()
        self.assertEqual(calc.defender_abilities, [""])

    # Neutralizing Gas turns off the other Pokémon's ability, on either side.
    def test_neutralizing_gas(self):
        attacking = make_calc("weezing", "bronzong", "sludge-bomb", "neutralizing-gas", "levitate")
        attacking.ignore_abilities()
        self.assertEqual((attacking.attacker_abilities, attacking.defender_abilities), (["neutralizing-gas"], [""]))
        defending = make_calc("garchomp", "weezing", "earthquake", "rough-skin", "neutralizing-gas")
        defending.ignore_abilities()
        self.assertEqual(defending.attacker_abilities, [""])


class MoveTypeTests(TestCase):
    fixtures = ["pokedata"]

    # Weather Ball's type matches the weather.
    def test_weather_ball(self):
        for weather, move_type in (("sun", "fire"), ("rain", "water"), ("sandstorm", "rock"), ("snow", "ice"), (None, "normal")):
            self.assertEqual(make_calc("castform", "snorlax", "weather-ball", weather=weather).final_move_type(), (move_type, False))

    # Utility Umbrella keeps Weather Ball Normal type in rain.
    def test_weather_ball_umbrella(self):
        self.assertEqual(make_calc("pelipper", "snorlax", "weather-ball", attacker_item="utility-umbrella", weather="rain").final_move_type(), ("normal", False))

    # Plates, Drives, Memories and Masks change their signature moves' types.
    def test_item_moves(self):
        self.assertEqual(make_calc("arceus", "snorlax", "judgment", attacker_item="zap-plate").final_move_type(), ("electric", False))
        self.assertEqual(make_calc("genesect", "snorlax", "techno-blast", attacker_item="douse-drive").final_move_type(), ("water", False))
        self.assertEqual(make_calc("silvally", "snorlax", "multi-attack", attacker_item="fire-memory").final_move_type(), ("fire", False))
        self.assertEqual(make_calc("ogerpon", "snorlax", "ivy-cudgel", attacker_item="hearthflame-mask").final_move_type(), ("fire", False))
        self.assertEqual(make_calc("ogerpon", "snorlax", "ivy-cudgel").final_move_type(), ("grass", False))

    # Terrain Pulse matches the terrain, but only if the user is on the ground.
    def test_terrain_pulse(self):
        grounded = DamageCalculator(Species.objects.get(name="garchomp"), Species.objects.get(name="snorlax"), "normal", 50, "terrain-pulse", None, None, terrain="electric-terrain")
        flying = DamageCalculator(Species.objects.get(name="pelipper"), Species.objects.get(name="snorlax"), "normal", 50, "terrain-pulse", None, None, terrain="electric-terrain")
        self.assertEqual(grounded.final_move_type(), ("electric", False))
        self.assertEqual(flying.final_move_type(), ("normal", False))

    # Revelation Dance matches the user's first type.
    def test_revelation_dance(self):
        self.assertEqual(make_calc("charizard", "snorlax", "revelation-dance").final_move_type(), ("fire", False))

    # Hidden Power's type comes from the IVs. All 31 IVs is Dark.
    def test_hidden_power(self):
        self.assertEqual(make_calc("snorlax", "machamp", "hidden-power").final_move_type(), ("dark", False))
        fire_ivs = {"attack": 30, "special-attack": 30, "speed": 30}
        self.assertEqual(make_calc("snorlax", "machamp", "hidden-power", attacker_build={"ivs": fire_ivs}).final_move_type(), ("fire", False))
        ice_ivs = {"attack": 30, "defense": 30}
        self.assertEqual(make_calc("snorlax", "machamp", "hidden-power", attacker_build={"ivs": ice_ivs}).final_move_type(), ("ice", False))

    # Struggle has no type.
    def test_struggle(self):
        self.assertEqual(make_calc("snorlax", "gengar", "struggle").final_move_type(), ("typeless", False))

    # Pixilate turns Normal moves Fairy type (and boosts them), but leaves other types alone.
    def test_pixilate(self):
        self.assertEqual(make_calc("sylveon", "snorlax", "hyper-voice", attacker_ability="pixilate").final_move_type(), ("fairy", True))
        self.assertEqual(make_calc("sylveon", "snorlax", "shadow-ball", attacker_ability="pixilate").final_move_type(), ("ghost", False))

    # Normalize turns every move Normal type and boosts it, even moves that were already Normal.
    def test_normalize(self):
        self.assertEqual(make_calc("delcatty", "snorlax", "shadow-ball", attacker_ability="normalize").final_move_type(), ("normal", True))
        self.assertEqual(make_calc("delcatty", "snorlax", "hyper-voice", attacker_ability="normalize").final_move_type(), ("normal", True))

    # Liquid Voice turns sound moves Water type, without a power boost.
    def test_liquid_voice(self):
        self.assertEqual(make_calc("primarina", "snorlax", "boomburst", attacker_ability="liquid-voice").final_move_type(), ("water", False))

    # A move with nothing changing it keeps its type.
    def test_no_change(self):
        self.assertEqual(make_calc("gengar", "snorlax", "shadow-ball").final_move_type(), ("ghost", False))

    # Aerilate, Galvanize and Refrigerate change Normal moves and boost them.
    def test_other_ate_abilities(self):
        self.assertEqual(make_calc("salamence", "snorlax", "double-edge", attacker_ability="aerilate").final_move_type(), ("flying", True))
        self.assertEqual(make_calc("golem", "snorlax", "double-edge", attacker_ability="galvanize").final_move_type(), ("electric", True))
        self.assertEqual(make_calc("glalie", "snorlax", "double-edge", attacker_ability="refrigerate").final_move_type(), ("ice", True))
class TypeEffectivenessTests(TestCase):
    fixtures = ["pokedata"]

    # Fire is super effective on Grass.
    def test_super_effective(self):
        self.assertEqual(make_calc("charizard", "venusaur", "flamethrower").final_type_effectiveness(155), 2)

    # Normal moves can't hit Ghost types.
    def test_immune(self):
        self.assertEqual(make_calc("snorlax", "gengar", "tackle").final_type_effectiveness(120), 0)

    # Scrappy lets Normal moves hit Ghost types. Normal is neutral on Gengar's Poison type.
    def test_scrappy(self):
        self.assertEqual(make_calc("kangaskhan", "gengar", "tackle", attacker_ability="scrappy").final_type_effectiveness(120), 1)

    # Mind's Eye lets Fighting hit Ghost. Gengar still resists it.
    def test_minds_eye(self):
        self.assertEqual(make_calc("machamp", "gengar", "close-combat", attacker_ability="minds-eye").final_type_effectiveness(120), 0.5)

    # Freeze-Dry is super effective on Water types.
    def test_freeze_dry(self):
        self.assertEqual(make_calc("lapras", "vaporeon", "freeze-dry").final_type_effectiveness(205), 2)
        self.assertEqual(make_calc("lapras", "gyarados", "freeze-dry").final_type_effectiveness(170), 4)

    # Flying Press counts as Fighting and Flying. Both are super effective on Breloom.
    def test_flying_press(self):
        self.assertEqual(make_calc("hawlucha", "breloom", "flying-press").final_type_effectiveness(135), 4)

    # Ring Target removes immunities, so Normal moves hit Gengar for neutral dmg.
    def test_ring_target(self):
        self.assertEqual(make_calc("snorlax", "gengar", "tackle", defender_item="ring-target").final_type_effectiveness(120), 1)

    # Iron Ball and Thousand Arrows let Ground moves hit Flying types for neutral dmg.
    def test_iron_ball_and_thousand_arrows(self):
        self.assertEqual(make_calc("garchomp", "charizard", "earthquake").final_type_effectiveness(153), 0)
        self.assertEqual(make_calc("garchomp", "charizard", "earthquake", defender_item="iron-ball").final_type_effectiveness(153), 1)
        self.assertEqual(make_calc("garchomp", "charizard", "thousand-arrows").final_type_effectiveness(153), 1)

    # Strong winds make Electric only 2x on Gyarados.
    def test_strong_winds(self):
        self.assertEqual(make_calc("pikachu", "gyarados", "thunderbolt").final_type_effectiveness(170), 4)
        self.assertEqual(make_calc("pikachu", "gyarados", "thunderbolt", weather="strong-winds").final_type_effectiveness(170), 2)

    # Tera Shell makes every hit not very effective while Terapagos is at full HP.
    def test_tera_shell(self):
        calc = make_calc("machamp", "terapagos", "close-combat", defender_ability="tera-shell")
        full_hp = calc.defender_stats["hp"]
        self.assertEqual(calc.final_type_effectiveness(full_hp), 0.5)
        self.assertEqual(calc.final_type_effectiveness(full_hp - 1), 2)

    # Bug is resisted by both of Charizard's types, so it's 1/4.
    def test_double_resist(self):
        self.assertEqual(make_calc("butterfree", "charizard", "bug-buzz").final_type_effectiveness(153), 0.25)

class MoveBlockedTests(TestCase):
    fixtures = ["pokedata"]

    # A normal hit isn't blocked.
    def test_not_blocked(self):
        self.assertFalse(make_calc("machamp", "snorlax", "close-combat").move_blocked())

    # Levitate and Air Balloon block Ground moves, but Thousand Arrows still hits.
    def test_levitate_and_air_balloon(self):
        self.assertTrue(make_calc("garchomp", "bronzong", "earthquake", defender_ability="levitate").move_blocked())
        self.assertTrue(make_calc("garchomp", "heatran", "earthquake", defender_item="air-balloon").move_blocked())
        self.assertFalse(make_calc("garchomp", "bronzong", "thousand-arrows", defender_ability="levitate").move_blocked())

    # Abilities that absorb a type block moves of that type.
    def test_absorb_abilities(self):
        for move, ability in (("flamethrower", "flash-fire"), ("flamethrower", "well-baked-body"), ("surf", "water-absorb"), ("surf", "storm-drain"), ("surf", "dry-skin"),
                              ("thunderbolt", "volt-absorb"), ("thunderbolt", "lightning-rod"), ("thunderbolt", "motor-drive"), ("energy-ball", "sap-sipper"),
                              ("earthquake", "earth-eater"), ("hurricane", "wind-rider")):
            self.assertTrue(make_calc("mew", "snorlax", move, defender_ability=ability).move_blocked(), f"{ability} should block {move}")

    # Soundproof blocks sound moves and Bulletproof blocks ball and bomb moves.
    def test_soundproof_and_bulletproof(self):
        self.assertTrue(make_calc("mew", "snorlax", "boomburst", defender_ability="soundproof").move_blocked())
        self.assertTrue(make_calc("mew", "snorlax", "shadow-ball", defender_ability="bulletproof").move_blocked())

    # Wonder Guard only lets super-effective moves hit.
    def test_wonder_guard(self):
        self.assertFalse(make_calc("charizard", "shedinja", "flamethrower", defender_ability="wonder-guard").move_blocked())
        self.assertTrue(make_calc("scizor", "shedinja", "x-scissor", defender_ability="wonder-guard").move_blocked())

    # Queenly Majesty, Dazzling and Armor Tail block priority moves only.
    def test_priority_blockers(self):
        for ability in ("queenly-majesty", "dazzling", "armor-tail"):
            self.assertTrue(make_calc("snorlax", "machamp", "quick-attack", defender_ability=ability).move_blocked())
        self.assertFalse(make_calc("snorlax", "machamp", "tackle", defender_ability="queenly-majesty").move_blocked())

    # Psychic Terrain blocks priority moves on Pokémon that are on the ground.
    def test_psychic_terrain(self):
        grounded = DamageCalculator(Species.objects.get(name="snorlax"), Species.objects.get(name="machamp"), "normal", 40, "quick-attack", None, None, terrain="psychic-terrain")
        flying = DamageCalculator(Species.objects.get(name="snorlax"), Species.objects.get(name="pelipper"), "normal", 40, "quick-attack", None, None, terrain="psychic-terrain")
        self.assertTrue(grounded.move_blocked())
        self.assertFalse(flying.move_blocked())

    # Heavy rain stops Fire, extreme sun stops Water, regular sun stops nothing.
    def test_primal_weather(self):
        self.assertTrue(make_calc("charizard", "snorlax", "flamethrower", weather="heavy-rain").move_blocked())
        self.assertTrue(make_calc("blastoise", "snorlax", "surf", weather="extreme-sun").move_blocked())
        self.assertFalse(make_calc("blastoise", "snorlax", "surf", weather="sun").move_blocked())

    # Poltergeist needs an item, Dream Eater needs sleep, Steel Roller needs terrain.
    def test_moves_that_need_something(self):
        self.assertTrue(make_calc("gengar", "machamp", "poltergeist").move_blocked())
        self.assertFalse(make_calc("gengar", "machamp", "poltergeist", defender_item="leftovers").move_blocked())
        awake = DamageCalculator(Species.objects.get(name="gengar"), Species.objects.get(name="machamp"), "psychic", 100, "dream-eater", None, None)
        asleep = DamageCalculator(Species.objects.get(name="gengar"), Species.objects.get(name="machamp"), "psychic", 100, "dream-eater", None, "sleep")
        self.assertTrue(awake.move_blocked())
        self.assertFalse(asleep.move_blocked())
        self.assertTrue(make_calc("melmetal", "machamp", "steel-roller").move_blocked())

    # Synchronoise, Burn Up, Double Shock and Sky Drop fail when their conditions aren't met.
    def test_moves_that_need_types_or_weight(self):
        self.assertTrue(make_calc("alakazam", "machamp", "synchronoise").move_blocked())
        self.assertFalse(make_calc("alakazam", "espeon", "synchronoise").move_blocked())
        self.assertTrue(make_calc("snorlax", "machamp", "burn-up").move_blocked())
        self.assertFalse(make_calc("charizard", "machamp", "burn-up").move_blocked())
        self.assertTrue(make_calc("snorlax", "machamp", "double-shock").move_blocked())
        self.assertTrue(make_calc("charizard", "pelipper", "sky-drop").move_blocked())
        self.assertTrue(make_calc("charizard", "snorlax", "sky-drop").move_blocked())
        self.assertFalse(make_calc("charizard", "machamp", "sky-drop").move_blocked())

class FixedDamageTests(TestCase):
    fixtures = ["pokedata"]

    # Seismic Toss does dmg equal to the user's level.
    def test_seismic_toss(self):
        self.assertEqual(make_calc("machamp", "snorlax", "seismic-toss").fixed_damage(165, 235), 50)
        self.assertEqual(make_calc("machamp", "snorlax", "seismic-toss", attacker_build={"level": 37}).fixed_damage(165, 235), 37)

    # Night Shade works the same way.
    def test_night_shade(self):
        self.assertEqual(make_calc("gengar", "snorlax", "night-shade").fixed_damage(120, 235), 50)

    # Dragon Rage always does 40 and Sonic Boom always does 20.
    def test_dragon_rage_and_sonic_boom(self):
        self.assertEqual(make_calc("dragonite", "snorlax", "dragon-rage").fixed_damage(166, 235), 40)
        self.assertEqual(make_calc("magnezone", "snorlax", "sonic-boom").fixed_damage(130, 235), 20)

    # Super Fang does half the target's current HP, and always at least 1.
    def test_super_fang(self):
        self.assertEqual(make_calc("raticate", "snorlax", "super-fang").fixed_damage(115, 157), 78)
        self.assertEqual(make_calc("raticate", "snorlax", "super-fang").fixed_damage(115, 1), 1)

    # Ruination and Nature's Madness work the same way.
    def test_ruination_and_natures_madness(self):
        self.assertEqual(make_calc("chien-pao", "snorlax", "ruination").fixed_damage(155, 200), 100)
        self.assertEqual(make_calc("tapu-lele", "snorlax", "natures-madness").fixed_damage(130, 200), 100)

    # Final Gambit does dmg equal to the user's HP.
    def test_final_gambit(self):
        self.assertEqual(make_calc("machamp", "snorlax", "final-gambit").fixed_damage(120, 235), 120)

    # Endeavor brings the target down to the user's HP.
    def test_endeavor(self):
        self.assertEqual(make_calc("machamp", "snorlax", "endeavor").fixed_damage(10, 150), 140)
        self.assertEqual(make_calc("machamp", "snorlax", "endeavor").fixed_damage(150, 10), 0)

    # OHKO moves do all its HP unless Sturdy, a higher level, or Sheer Cold on an Ice type.
    def test_ohko_moves(self):
        self.assertEqual(make_calc("garchomp", "snorlax", "fissure").fixed_damage(183, 200), 200)
        self.assertEqual(make_calc("garchomp", "snorlax", "fissure", defender_ability="sturdy").fixed_damage(183, 200), 0)
        self.assertEqual(make_calc("garchomp", "snorlax", "fissure", attacker_build={"level": 40}).fixed_damage(150, 200), 0)
        self.assertEqual(make_calc("lapras", "lapras", "sheer-cold").fixed_damage(205, 205), 0)
        self.assertEqual(make_calc("lapras", "snorlax", "sheer-cold").fixed_damage(205, 235), 235)

    # Regular moves don't do set dmg.
    def test_regular_move(self):
        self.assertIsNone(make_calc("snorlax", "machamp", "tackle").fixed_damage(235, 165))


class KnockOffTests(TestCase):
    fixtures = ["pokedata"]

    # Knock Off gets its boost when the target is holding an item.
    def test_has_item(self):
        self.assertTrue(make_calc("weavile", "snorlax", "knock-off", defender_item="leftovers").knock_off_boost())

    # No item means no boost.
    def test_no_item(self):
        self.assertFalse(make_calc("weavile", "snorlax", "knock-off").knock_off_boost())

    # Groudon's Red Orb can't be knocked off, but anyone else's can.
    def test_primal_orbs(self):
        self.assertFalse(make_calc("weavile", "groudon", "knock-off", defender_item="red-orb").knock_off_boost())
        self.assertTrue(make_calc("weavile", "snorlax", "knock-off", defender_item="red-orb").knock_off_boost())

    # Arceus's Plates and Silvally's Memories can't be knocked off.
    def test_arceus_and_silvally(self):
        self.assertFalse(make_calc("weavile", "arceus", "knock-off", defender_item="flame-plate").knock_off_boost())
        self.assertTrue(make_calc("weavile", "snorlax", "knock-off", defender_item="flame-plate").knock_off_boost())
        self.assertFalse(make_calc("weavile", "silvally", "knock-off", defender_item="fire-memory").knock_off_boost())

    # Genesect's Drives can't be knocked off.
    def test_genesect_drives(self):
        self.assertFalse(make_calc("weavile", "genesect", "knock-off", defender_item="douse-drive").knock_off_boost())
        self.assertTrue(make_calc("weavile", "snorlax", "knock-off", defender_item="douse-drive").knock_off_boost())

    # The Origin Forme items and Ogerpon's masks can't be knocked off.
    def test_origin_items_and_masks(self):
        self.assertFalse(make_calc("weavile", "dialga", "knock-off", defender_item="adamant-crystal").knock_off_boost())
        self.assertFalse(make_calc("weavile", "ogerpon", "knock-off", defender_item="wellspring-mask").knock_off_boost())

    # Booster Energy can't be knocked off a Pokémon with Protosynthesis or Quark Drive.
    def test_booster_energy(self):
        self.assertFalse(make_calc("weavile", "great-tusk", "knock-off", defender_ability="protosynthesis", defender_item="booster-energy").knock_off_boost())
        self.assertTrue(make_calc("weavile", "snorlax", "knock-off", defender_item="booster-energy").knock_off_boost())

    # Memories and masks can be knocked off a Pokémon that isn't Silvally or Ogerpon.
    def test_other_pokemon_items(self):
        self.assertTrue(make_calc("weavile", "snorlax", "knock-off", defender_item="fire-memory").knock_off_boost())
        self.assertTrue(make_calc("weavile", "snorlax", "knock-off", defender_item="wellspring-mask").knock_off_boost())


class VariablePowerTests(TestCase):
    fixtures = ["pokedata"]

    # Full HP, no stages and equal Speed unless a test says otherwise.
    def power(self, calc, attacker_hp=None, defender_hp=None, attacker_boosts=None, defender_boosts=None, attacker_speed=100, defender_speed=100):
        attacker_hp = calc.attacker_stats["hp"] if attacker_hp is None else attacker_hp
        defender_hp = calc.defender_stats["hp"] if defender_hp is None else defender_hp
        return calc.variable_move_power(attacker_hp, defender_hp, attacker_boosts or {}, defender_boosts or {}, attacker_speed, defender_speed)

    # Regular moves keep their power.
    def test_regular_move(self):
        self.assertEqual(self.power(make_calc("snorlax", "machamp", "tackle")), 40)

    # Moves that do set dmg have no power.
    def test_set_damage_move(self):
        self.assertIsNone(self.power(make_calc("machamp", "snorlax", "seismic-toss")))

    # Low Kick scales with weight. Float Stone and Heavy Metal change it.
    def test_low_kick(self):
        self.assertEqual(self.power(make_calc("machamp", "snorlax", "low-kick")), 120)
        self.assertEqual(self.power(make_calc("machamp", "machamp", "low-kick")), 100)
        self.assertEqual(self.power(make_calc("machamp", "pikachu", "low-kick")), 20)
        self.assertEqual(self.power(make_calc("machamp", "machamp", "low-kick", defender_item="float-stone")), 80)
        self.assertEqual(self.power(make_calc("machamp", "machamp", "low-kick", defender_ability="heavy-metal")), 120)

    # Heavy Slam gets stronger the heavier the user is compared to the target.
    def test_heavy_slam(self):
        self.assertEqual(self.power(make_calc("snorlax", "pikachu", "heavy-slam")), 120)
        self.assertEqual(self.power(make_calc("snorlax", "machamp", "heavy-slam")), 80)
        self.assertEqual(self.power(make_calc("snorlax", "snorlax", "heavy-slam")), 40)

    # Gyro Ball likes being slower, Electro Ball likes being faster.
    def test_speed_moves(self):
        self.assertEqual(self.power(make_calc("ferrothorn", "machamp", "gyro-ball"), attacker_speed=30, defender_speed=200), 150)
        self.assertEqual(self.power(make_calc("ferrothorn", "machamp", "gyro-ball")), 26)
        self.assertEqual(self.power(make_calc("pikachu", "machamp", "electro-ball"), attacker_speed=200, defender_speed=50), 150)
        self.assertEqual(self.power(make_calc("pikachu", "machamp", "electro-ball")), 60)
        self.assertEqual(self.power(make_calc("pikachu", "machamp", "electro-ball"), attacker_speed=50, defender_speed=100), 40)

    # Eruption gets weaker as the user loses HP.
    def test_eruption(self):
        calc = make_calc("typhlosion", "snorlax", "eruption")
        max_hp = calc.attacker_stats["hp"]
        self.assertEqual(self.power(calc), 150)
        self.assertEqual(self.power(calc, attacker_hp=max_hp // 2), 74)
        self.assertEqual(self.power(calc, attacker_hp=1), 1)

    # Flail gets stronger as the user loses HP.
    def test_flail(self):
        calc = make_calc("magikarp", "snorlax", "flail")
        self.assertEqual(self.power(calc, attacker_hp=1), 200)
        self.assertEqual(self.power(calc), 20)

    # Crush Grip and Hard Press get weaker as the target loses HP.
    def test_crush_grip_and_hard_press(self):
        crush_grip = make_calc("regigigas", "pikachu", "crush-grip")
        self.assertEqual(self.power(crush_grip), 120)
        self.assertEqual(self.power(crush_grip, defender_hp=crush_grip.defender_stats["hp"] // 2), 60)
        self.assertEqual(self.power(make_calc("regigigas", "snorlax", "hard-press")), 100)

    # Stored Power counts the user's boosts, Punishment the target's. Drops don't count.
    def test_stat_stage_moves(self):
        self.assertEqual(self.power(make_calc("espeon", "snorlax", "stored-power"), attacker_boosts={"attack": 2, "speed": 1}), 80)
        self.assertEqual(self.power(make_calc("espeon", "snorlax", "stored-power"), attacker_boosts={"attack": -2}), 20)
        self.assertEqual(self.power(make_calc("weavile", "snorlax", "punishment"), defender_boosts={"defense": 3}), 120)

    # Return and Frustration have 102 power at max friendship.
    def test_friendship_moves(self):
        self.assertEqual(self.power(make_calc("snorlax", "machamp", "return")), 102)
        self.assertEqual(self.power(make_calc("snorlax", "machamp", "frustration")), 102)

    # Weather Ball doubles in weather, terrain moves get stronger in terrain.
    def test_weather_and_terrain(self):
        self.assertEqual(self.power(make_calc("castform", "snorlax", "weather-ball", weather="rain")), 100)
        self.assertEqual(self.power(make_calc("pelipper", "snorlax", "weather-ball", attacker_item="utility-umbrella", weather="rain")), 50)
        self.assertEqual(self.power(make_calc("castform", "snorlax", "weather-ball", weather="strong-winds")), 50)
        electric = DamageCalculator(Species.objects.get(name="pikachu"), Species.objects.get(name="snorlax"), "electric", 70, "rising-voltage", None, None, terrain="electric-terrain")
        self.assertEqual(self.power(electric), 140)
        terrain_pulse = DamageCalculator(Species.objects.get(name="pikachu"), Species.objects.get(name="snorlax"), "normal", 50, "terrain-pulse", None, None, terrain="electric-terrain")
        self.assertEqual(self.power(terrain_pulse), 100)
        psyblade = DamageCalculator(Species.objects.get(name="iron-leaves"), Species.objects.get(name="snorlax"), "psychic", 80, "psyblade", None, None, terrain="electric-terrain")
        self.assertEqual(self.power(psyblade), 120)

    # Hex, Acrobatics, Payback and Bolt Beak double when their condition is met.
    def test_doubled_power(self):
        burned = DamageCalculator(Species.objects.get(name="gengar"), Species.objects.get(name="machamp"), "ghost", 65, "hex", None, "burn")
        self.assertEqual(self.power(burned), 130)
        self.assertEqual(self.power(make_calc("gengar", "machamp", "hex")), 65)
        self.assertEqual(self.power(make_calc("hawlucha", "machamp", "acrobatics")), 110)
        self.assertEqual(self.power(make_calc("hawlucha", "machamp", "acrobatics", attacker_item="leftovers")), 55)
        self.assertEqual(self.power(make_calc("umbreon", "machamp", "payback"), attacker_speed=50, defender_speed=100), 100)
        self.assertEqual(self.power(make_calc("umbreon", "machamp", "payback"), attacker_speed=150, defender_speed=100), 50)
        self.assertEqual(self.power(make_calc("dracozolt", "machamp", "bolt-beak"), attacker_speed=150, defender_speed=100), 170)

    # Heat Crash works like Heavy Slam and Water Spout works like Eruption.
    def test_heat_crash_and_water_spout(self):
        self.assertEqual(self.power(make_calc("snorlax", "pikachu", "heat-crash")), 120)
        calc = make_calc("kyogre", "snorlax", "water-spout")
        self.assertEqual(self.power(calc), 150)
        self.assertEqual(self.power(calc, attacker_hp=70), 60)

    # Power Trip works like Stored Power, and Punishment caps at 200.
    def test_power_trip_and_punishment_cap(self):
        self.assertEqual(self.power(make_calc("grimmsnarl", "snorlax", "power-trip"), attacker_boosts={"attack": 1, "defense": 1, "speed": 1}), 80)
        self.assertEqual(self.power(make_calc("weavile", "snorlax", "punishment"), defender_boosts={"attack": 6, "defense": 6}), 200)

    # Wake-Up Slap, Smelling Salts and Barb Barrage double on the right status.
    def test_status_doubled_moves(self):
        asleep = DamageCalculator(Species.objects.get(name="machamp"), Species.objects.get(name="snorlax"), "fighting", 70, "wake-up-slap", None, "sleep")
        self.assertEqual(self.power(asleep), 140)
        paralyzed = DamageCalculator(Species.objects.get(name="snorlax"), Species.objects.get(name="machamp"), "normal", 70, "smelling-salts", None, "paralysis")
        self.assertEqual(self.power(paralyzed), 140)
        poisoned = DamageCalculator(Species.objects.get(name="qwilfish"), Species.objects.get(name="machamp"), "poison", 60, "barb-barrage", None, "poison")
        self.assertEqual(self.power(poisoned), 120)

class HitCountTests(TestCase):
    fixtures = ["pokedata"]

    # Most moves only hit once.
    def test_single_hit(self):
        self.assertEqual(make_calc("snorlax", "machamp", "tackle").damage_calc_hits(), 1)

    # Moves like Double Kick always hit the same number of times.
    def test_fixed_hits(self):
        self.assertEqual(make_calc("machamp", "snorlax", "double-kick").damage_calc_hits(), 2)

    # 2-5 hit moves count as 3 hits.
    def test_two_to_five_hits(self):
        self.assertEqual(make_calc("cinccino", "snorlax", "bullet-seed").damage_calc_hits(), 3)

    # Skill Link makes 2-5 hit moves always hit 5 times.
    def test_skill_link(self):
        self.assertEqual(make_calc("cinccino", "snorlax", "bullet-seed", attacker_ability="skill-link").damage_calc_hits(), 5)

    # Skill Link doesn't change moves that already hit a set number of times.
    def test_skill_link_fixed_hits(self):
        self.assertEqual(make_calc("machamp", "snorlax", "double-kick", attacker_ability="skill-link").damage_calc_hits(), 2)

    # Loaded Dice makes 2-5 hit moves count as 4 hits, but does nothing for single hit moves.
    def test_loaded_dice(self):
        self.assertEqual(make_calc("cinccino", "snorlax", "bullet-seed", attacker_item="loaded-dice").damage_calc_hits(), 4)
        self.assertEqual(make_calc("snorlax", "machamp", "tackle", attacker_item="loaded-dice").damage_calc_hits(), 1)

    # Klutz stops Loaded Dice from working.
    def test_klutz_loaded_dice(self):
        self.assertEqual(make_calc("lopunny", "snorlax", "bullet-seed", attacker_ability="klutz", attacker_item="loaded-dice").damage_calc_hits(), 3)

    # Newer moves PokeAPI is missing hit counts for.
    def test_missing_hit_counts(self):
        self.assertEqual(make_calc("maushold-family-of-four", "snorlax", "population-bomb").damage_calc_hits(), 10)
        self.assertEqual(make_calc("dondozo", "snorlax", "triple-dive").damage_calc_hits(), 3)
        self.assertEqual(make_calc("espeon", "snorlax", "twin-beam").damage_calc_hits(), 2)

    # Dragon Darts always hits twice and Surging Strikes always hits 3 times.
    def test_more_fixed_hits(self):
        self.assertEqual(make_calc("dragapult", "snorlax", "dragon-darts").damage_calc_hits(), 2)
        self.assertEqual(make_calc("urshifu-single-strike", "snorlax", "surging-strikes").damage_calc_hits(), 3)


class BasePowerTests(TestCase):
    fixtures = ["pokedata"]

    # Physical, neutral, non-contact at full HP unless a test says otherwise.
    def power(self, calc, physical=True, effectiveness=1, ate_changed=False, moves_last=False, makes_contact=False, attacker_boosts=None, defender_hp=None):
        defender_hp = calc.defender_stats["hp"] if defender_hp is None else defender_hp
        return calc.final_base_power(physical, effectiveness, ate_changed, moves_last, makes_contact, attacker_boosts or {}, defender_hp)

    # Regular moves keep their power.
    def test_regular_move(self):
        self.assertEqual(self.power(make_calc("snorlax", "machamp", "tackle")), 40)

    # Facade doubles with a status, Brine doubles at half HP.
    def test_facade_and_brine(self):
        burned = DamageCalculator(Species.objects.get(name="snorlax"), Species.objects.get(name="machamp"), "normal", 70, "facade", "burn", None)
        self.assertEqual(self.power(burned), 140)
        self.assertEqual(self.power(make_calc("snorlax", "machamp", "facade")), 70)
        self.assertEqual(self.power(make_calc("pelipper", "snorlax", "brine"), physical=False, defender_hp=117), 130)
        self.assertEqual(self.power(make_calc("pelipper", "snorlax", "brine"), physical=False), 65)

    # Knock Off's 1.5x boost makes 97.5 power, and .5 rounds down.
    def test_knock_off(self):
        self.assertEqual(self.power(make_calc("weavile", "snorlax", "knock-off", defender_item="leftovers")), 97)
        self.assertEqual(self.power(make_calc("weavile", "snorlax", "knock-off")), 65)

    # Solar Beam is halved in rain, but not in sun or with Utility Umbrella.
    def test_solar_beam(self):
        self.assertEqual(self.power(make_calc("venusaur", "snorlax", "solar-beam", weather="rain"), physical=False), 60)
        self.assertEqual(self.power(make_calc("venusaur", "snorlax", "solar-beam", weather="sun"), physical=False), 120)
        self.assertEqual(self.power(make_calc("venusaur", "snorlax", "solar-beam", attacker_item="utility-umbrella", weather="rain"), physical=False), 120)

    # Collision Course gets 1.33x power when it's super effective.
    def test_collision_course(self):
        self.assertEqual(self.power(make_calc("koraidon", "snorlax", "collision-course"), effectiveness=2), 133)
        self.assertEqual(self.power(make_calc("koraidon", "snorlax", "collision-course")), 100)

    # Electric Terrain boosts Electric moves by 1.3x and Grassy Terrain halves Earthquake.
    def test_terrain(self):
        electric = DamageCalculator(Species.objects.get(name="pikachu"), Species.objects.get(name="machamp"), "electric", 90, "thunderbolt", None, None, terrain="electric-terrain")
        self.assertEqual(self.power(electric, physical=False), 117)
        grassy = DamageCalculator(Species.objects.get(name="garchomp"), Species.objects.get(name="snorlax"), "ground", 100, "earthquake", None, None, terrain="grassy-terrain")
        self.assertEqual(self.power(grassy), 50)

    # Technician boosts moves with 60 power or less by 1.5x.
    def test_technician(self):
        self.assertEqual(self.power(make_calc("scizor", "snorlax", "bullet-punch", attacker_ability="technician")), 60)
        self.assertEqual(self.power(make_calc("scizor", "snorlax", "iron-head", attacker_ability="technician")), 80)

    # Iron Fist 1.2x, Strong Jaw 1.5x, Sheer Force 1.3x.
    def test_boosting_abilities(self):
        self.assertEqual(self.power(make_calc("hitmonchan", "snorlax", "mach-punch", attacker_ability="iron-fist")), 48)
        self.assertEqual(self.power(make_calc("feraligatr", "snorlax", "crunch", attacker_ability="strong-jaw")), 120)
        self.assertEqual(self.power(make_calc("nidoking", "machamp", "flamethrower", attacker_ability="sheer-force"), physical=False), 117)

    # Tough Claws 1.3x on contact, -ate abilities 1.2x.
    def test_tough_claws_and_ate(self):
        self.assertEqual(self.power(make_calc("barbaracle", "snorlax", "tackle", attacker_ability="tough-claws"), makes_contact=True), 52)
        self.assertEqual(self.power(make_calc("barbaracle", "snorlax", "tackle", attacker_ability="tough-claws")), 40)
        self.assertEqual(self.power(make_calc("sylveon", "snorlax", "hyper-voice"), physical=False, ate_changed=True), 108)

    # Type items 1.2x, Gems 1.3x, Muscle Band and Wise Glasses by category.
    def test_items(self):
        self.assertEqual(self.power(make_calc("charizard", "machamp", "flamethrower", attacker_item="charcoal"), physical=False), 108)
        self.assertEqual(self.power(make_calc("charizard", "machamp", "flamethrower", attacker_item="fire-gem"), physical=False), 117)
        self.assertEqual(self.power(make_calc("snorlax", "machamp", "tackle", attacker_item="muscle-band")), 44)
        self.assertEqual(self.power(make_calc("snorlax", "machamp", "tackle", attacker_item="wise-glasses")), 40)
        self.assertEqual(self.power(make_calc("charizard", "machamp", "flamethrower", attacker_item="wise-glasses"), physical=False), 99)

    # Abilities and items stack. Technician and Metal Coat on Bullet Punch is 40 x 1.5 x 1.2.
    def test_modifiers_stack(self):
        self.assertEqual(self.power(make_calc("scizor", "snorlax", "bullet-punch", attacker_ability="technician", attacker_item="metal-coat")), 72)

    # Venoshock doubles on a poisoned target and Expanding Force gets 1.5x in Psychic Terrain.
    def test_venoshock_and_expanding_force(self):
        poisoned = DamageCalculator(Species.objects.get(name="toxapex"), Species.objects.get(name="machamp"), "poison", 65, "venoshock", None, "poison")
        self.assertEqual(self.power(poisoned, physical=False), 130)
        expanding_force = DamageCalculator(Species.objects.get(name="alakazam"), Species.objects.get(name="machamp"), "psychic", 80, "expanding-force", None, None, terrain="psychic-terrain")
        self.assertEqual(self.power(expanding_force, physical=False), 156)

    # Mega Launcher boosts pulse moves by 1.5x and Reckless boosts recoil moves by 1.2x.
    def test_mega_launcher_and_reckless(self):
        self.assertEqual(self.power(make_calc("blastoise", "snorlax", "aura-sphere", attacker_ability="mega-launcher"), physical=False), 120)
        self.assertEqual(self.power(make_calc("staraptor", "snorlax", "double-edge", attacker_ability="reckless")), 144)


class AttackStatTests(TestCase):
    fixtures = ["pokedata"]

    # Physical, no crit, full HP, no stages unless a test says otherwise.
    def attack(self, calc, physical=True, critical_hit=False, attacker_boosts=None, defender_boosts=None, attacker_hp=None):
        attacker_hp = calc.attacker_stats["hp"] if attacker_hp is None else attacker_hp
        return calc.final_attack(physical, critical_hit, attacker_boosts or {}, defender_boosts or {}, attacker_hp)

    # Physical moves use Attack and special moves use Sp. Atk.
    def test_attack_and_special_attack(self):
        self.assertEqual(self.attack(make_calc("garchomp", "machamp", "earthquake")), 150)
        self.assertEqual(self.attack(make_calc("garchomp", "machamp", "draco-meteor"), physical=False), 100)

    # Stat stages raise or lower the stat. +2 doubles it and -1 makes it 2/3.
    def test_stat_stages(self):
        self.assertEqual(self.attack(make_calc("garchomp", "machamp", "earthquake"), attacker_boosts={"attack": 2}), 300)
        self.assertEqual(self.attack(make_calc("garchomp", "machamp", "earthquake"), attacker_boosts={"attack": -1}), 100)

    # Crits ignore the attacker's stat drops but keep its boosts.
    def test_critical_hit(self):
        self.assertEqual(self.attack(make_calc("garchomp", "machamp", "earthquake"), critical_hit=True, attacker_boosts={"attack": -1}), 150)
        self.assertEqual(self.attack(make_calc("garchomp", "machamp", "earthquake"), critical_hit=True, attacker_boosts={"attack": 1}), 225)

    # Unaware ignores the attacker's stat boosts.
    def test_unaware(self):
        self.assertEqual(self.attack(make_calc("garchomp", "machamp", "earthquake", defender_ability="unaware"), attacker_boosts={"attack": 2}), 150)

    # Foul Play uses the target's Attack and the target's stat stages.
    def test_foul_play(self):
        self.assertEqual(self.attack(make_calc("umbreon", "garchomp", "foul-play")), 150)
        self.assertEqual(self.attack(make_calc("umbreon", "garchomp", "foul-play"), defender_boosts={"attack": 1}), 225)
        self.assertEqual(self.attack(make_calc("umbreon", "garchomp", "foul-play"), attacker_boosts={"attack": 2}), 150)

    # Body Press uses the user's Defense and Defense stages.
    def test_body_press(self):
        self.assertEqual(self.attack(make_calc("snorlax", "machamp", "body-press")), 85)
        self.assertEqual(self.attack(make_calc("snorlax", "machamp", "body-press"), attacker_boosts={"defense": 1}), 127)

    # Huge Power doubles Attack. Hustle boosts Attack by 1.5x but not Sp. Atk.
    def test_huge_power_and_hustle(self):
        self.assertEqual(self.attack(make_calc("azumarill", "machamp", "aqua-tail", attacker_ability="huge-power")), 140)
        self.assertEqual(self.attack(make_calc("garchomp", "machamp", "earthquake", attacker_ability="hustle")), 225)
        self.assertEqual(self.attack(make_calc("garchomp", "machamp", "draco-meteor", attacker_ability="hustle"), physical=False), 100)

    # Choice Band and Choice Specs give 1.5x. Light Ball doubles Pikachu's Attack and Sp. Atk.
    def test_choice_items_and_light_ball(self):
        self.assertEqual(self.attack(make_calc("garchomp", "machamp", "earthquake", attacker_item="choice-band")), 225)
        self.assertEqual(self.attack(make_calc("garchomp", "machamp", "draco-meteor", attacker_item="choice-specs"), physical=False), 150)
        self.assertEqual(self.attack(make_calc("pikachu", "machamp", "volt-tackle", attacker_item="light-ball")), 150)
        self.assertEqual(self.attack(make_calc("pikachu", "machamp", "thunderbolt", attacker_item="light-ball"), physical=False), 140)

    # Blaze boosts Fire moves by 1.5x at 1/3 HP or less. 193.5 rounds down to 193.
    def test_blaze(self):
        calc = make_calc("charizard", "machamp", "flamethrower", attacker_ability="blaze")
        third = calc.attacker_stats["hp"] // 3
        self.assertEqual(self.attack(calc, physical=False, attacker_hp=third), 193)
        self.assertEqual(self.attack(calc, physical=False, attacker_hp=third + 1), 129)

    # Thick Fat halves Fire and Ice, Tablets of Ruin is 0.75x Atk.
    def test_defender_abilities(self):
        self.assertEqual(self.attack(make_calc("charizard", "snorlax", "flamethrower", defender_ability="thick-fat"), physical=False), 64)
        self.assertEqual(self.attack(make_calc("garchomp", "machamp", "earthquake", defender_ability="tablets-of-ruin")), 112)

class DefenseStatTests(TestCase):
    fixtures = ["pokedata"]

    # Physical, no crit, no stages unless a test says otherwise.
    def defense(self, calc, physical_hit=True, critical_hit=False, attacker_boosts=None, defender_boosts=None):
        return calc.final_defense(physical_hit, critical_hit, attacker_boosts or {}, defender_boosts or {})

    # Physical hits use Defense and special hits use Sp. Def.
    def test_defense_and_special_defense(self):
        self.assertEqual(self.defense(make_calc("machamp", "snorlax", "tackle")), 85)
        self.assertEqual(self.defense(make_calc("machamp", "snorlax", "tackle"), physical_hit=False), 130)

    # Stat stages raise or lower the stat. +1 is 1.5x and -2 is 1/2.
    def test_stat_stages(self):
        self.assertEqual(self.defense(make_calc("machamp", "snorlax", "tackle"), defender_boosts={"defense": 1}), 127)
        self.assertEqual(self.defense(make_calc("machamp", "snorlax", "tackle"), defender_boosts={"defense": -2}), 42)

    # Crits ignore the defender's stat boosts but keep its drops.
    def test_critical_hit(self):
        self.assertEqual(self.defense(make_calc("machamp", "snorlax", "tackle"), critical_hit=True, defender_boosts={"defense": 2}), 85)
        self.assertEqual(self.defense(make_calc("machamp", "snorlax", "tackle"), critical_hit=True, defender_boosts={"defense": -1}), 56)

    # Unaware and Sacred Sword ignore the defender's stat changes.
    def test_unaware_and_sacred_sword(self):
        self.assertEqual(self.defense(make_calc("machamp", "snorlax", "tackle", attacker_ability="unaware"), defender_boosts={"defense": 2}), 85)
        self.assertEqual(self.defense(make_calc("gallade", "snorlax", "sacred-sword"), defender_boosts={"defense": 2}), 85)
        self.assertEqual(self.defense(make_calc("gallade", "snorlax", "sacred-sword"), defender_boosts={"defense": -2}), 85)

    # Sand gives Rock types 1.5x SpD and nothing else.
    def test_sandstorm(self):
        self.assertEqual(self.defense(make_calc("machamp", "tyranitar", "tackle", weather="sandstorm"), physical_hit=False), 180)
        self.assertEqual(self.defense(make_calc("machamp", "tyranitar", "tackle", weather="sandstorm")), 130)
        self.assertEqual(self.defense(make_calc("machamp", "snorlax", "tackle", weather="sandstorm"), physical_hit=False), 130)

    # Snow boosts Ice types' Defense by 1.5x. 142.5 rounds down to 142.
    def test_snow(self):
        self.assertEqual(self.defense(make_calc("machamp", "abomasnow", "tackle", weather="snow")), 142)
        self.assertEqual(self.defense(make_calc("machamp", "abomasnow", "tackle")), 95)

    # Eviolite boosts both defenses by 1.5x, but only on Pokémon that can still evolve.
    def test_eviolite(self):
        self.assertEqual(self.defense(make_calc("machamp", "chansey", "tackle", defender_item="eviolite")), 37)
        self.assertEqual(self.defense(make_calc("machamp", "chansey", "tackle", defender_item="eviolite"), physical_hit=False), 187)
        self.assertEqual(self.defense(make_calc("machamp", "blissey", "tackle", defender_item="eviolite")), 30)

    # Assault Vest boosts Sp. Def by 1.5x but not Defense.
    def test_assault_vest(self):
        self.assertEqual(self.defense(make_calc("machamp", "snorlax", "tackle", defender_item="assault-vest"), physical_hit=False), 195)
        self.assertEqual(self.defense(make_calc("machamp", "snorlax", "tackle", defender_item="assault-vest")), 85)

    # Fur Coat doubles Def, Marvel Scale is 1.5x with a status.
    def test_fur_coat_and_marvel_scale(self):
        self.assertEqual(self.defense(make_calc("machamp", "snorlax", "tackle", defender_ability="fur-coat")), 170)
        burned = DamageCalculator(Species.objects.get(name="machamp"), Species.objects.get(name="milotic"), "normal", 40, "tackle", None, "burn", defender_ability="marvel-scale")
        self.assertEqual(self.defense(burned), 148)
        self.assertEqual(self.defense(make_calc("machamp", "milotic", "tackle", defender_ability="marvel-scale")), 99)

    # Sword and Beads of Ruin are 0.75x. 97.5 rounds down to 97.
    def test_ruin_abilities(self):
        self.assertEqual(self.defense(make_calc("chien-pao", "snorlax", "tackle", attacker_ability="sword-of-ruin")), 64)
        self.assertEqual(self.defense(make_calc("chi-yu", "snorlax", "tackle", attacker_ability="beads-of-ruin"), physical_hit=False), 97)

    # Metal Powder doubles Ditto's Defense.
    def test_metal_powder(self):
        calc = make_calc("machamp", "ditto", "close-combat", defender_item="metal-powder")
        self.assertEqual(self.defense(calc), calc.defender_stats["defense"] * 2)


class FinalModifierTests(TestCase):
    fixtures = ["pokedata"]

    # Physical, no crit, neutral, first hit, full HP, no screens unless a test says otherwise.
    def modifier(self, calc, physical=True, critical_hit=False, effectiveness=1, defender_hp=None, makes_contact=False, reflect=False, light_screen=False, aurora_veil=False, first_hit=True):
        defender_hp = calc.defender_stats["hp"] if defender_hp is None else defender_hp
        return calc.final_modifiers(physical, critical_hit, effectiveness, defender_hp, makes_contact, reflect, light_screen, aurora_veil, first_hit)

    # No modifiers means 4096 (1x).
    def test_no_modifiers(self):
        self.assertEqual(self.modifier(make_calc("snorlax", "machamp", "tackle")), 4096)

    # Reflect halves physical dmg and Light Screen halves special dmg. Aurora Veil halves both.
    def test_screens(self):
        self.assertEqual(self.modifier(make_calc("snorlax", "machamp", "tackle"), reflect=True), 2048)
        self.assertEqual(self.modifier(make_calc("snorlax", "machamp", "tackle"), physical=False, reflect=True), 4096)
        self.assertEqual(self.modifier(make_calc("snorlax", "machamp", "tackle"), physical=False, light_screen=True), 2048)
        self.assertEqual(self.modifier(make_calc("snorlax", "machamp", "tackle"), aurora_veil=True), 2048)
        self.assertEqual(self.modifier(make_calc("snorlax", "machamp", "tackle"), physical=False, aurora_veil=True), 2048)

    # Crits, Infiltrator and Brick Break go through screens.
    def test_ignoring_screens(self):
        self.assertEqual(self.modifier(make_calc("snorlax", "machamp", "tackle"), critical_hit=True, reflect=True), 4096)
        self.assertEqual(self.modifier(make_calc("snorlax", "machamp", "tackle", attacker_ability="infiltrator"), reflect=True), 4096)
        self.assertEqual(self.modifier(make_calc("machamp", "snorlax", "brick-break"), reflect=True), 4096)

    # Multiscale halves dmg at full HP, but only on the first hit.
    def test_multiscale(self):
        calc = make_calc("garchomp", "dragonite", "dragon-claw", defender_ability="multiscale")
        self.assertEqual(self.modifier(calc), 2048)
        self.assertEqual(self.modifier(calc, defender_hp=calc.defender_stats["hp"] - 1), 4096)
        self.assertEqual(self.modifier(calc, first_hit=False), 4096)

    # Filter takes 0.75x dmg from super effective moves.
    def test_filter(self):
        self.assertEqual(self.modifier(make_calc("machamp", "mr-mime", "tackle", defender_ability="filter"), effectiveness=2), 3072)
        self.assertEqual(self.modifier(make_calc("machamp", "mr-mime", "tackle", defender_ability="filter")), 4096)

    # Fluffy halves contact dmg but doubles Fire dmg. A Fire contact move cancels out.
    def test_fluffy(self):
        self.assertEqual(self.modifier(make_calc("machamp", "dubwool", "tackle", defender_ability="fluffy"), makes_contact=True), 2048)
        self.assertEqual(self.modifier(make_calc("charizard", "dubwool", "flamethrower", defender_ability="fluffy"), physical=False), 8192)
        self.assertEqual(self.modifier(make_calc("charizard", "dubwool", "fire-punch", defender_ability="fluffy"), makes_contact=True), 4096)

    # Ice Scales halves special dmg but not physical dmg.
    def test_ice_scales(self):
        self.assertEqual(self.modifier(make_calc("charizard", "frosmoth", "flamethrower", defender_ability="ice-scales"), physical=False), 2048)
        self.assertEqual(self.modifier(make_calc("machamp", "frosmoth", "tackle", defender_ability="ice-scales")), 4096)

    # Tinted Lens doubles resisted hits, Neuroforce 1.25x super effective, Sniper 1.5x crits.
    def test_attacker_abilities(self):
        self.assertEqual(self.modifier(make_calc("butterfree", "machamp", "bug-buzz", attacker_ability="tinted-lens"), physical=False, effectiveness=0.5), 8192)
        self.assertEqual(self.modifier(make_calc("necrozma", "machamp", "psychic", attacker_ability="neuroforce"), physical=False, effectiveness=2), 5120)
        self.assertEqual(self.modifier(make_calc("kingdra", "machamp", "surf", attacker_ability="sniper"), physical=False, critical_hit=True), 6144)

    # Expert Belt gives 1.2x on super effective hits and Life Orb gives 1.3x on everything.
    def test_expert_belt_and_life_orb(self):
        self.assertEqual(self.modifier(make_calc("snorlax", "machamp", "tackle", attacker_item="expert-belt"), effectiveness=2), 4915)
        self.assertEqual(self.modifier(make_calc("snorlax", "machamp", "tackle", attacker_item="expert-belt")), 4096)
        self.assertEqual(self.modifier(make_calc("snorlax", "machamp", "tackle", attacker_item="life-orb")), 5324)

    # Resist Berries halve the first hit. Ripen makes it 1/4, Chilan works on Normal.
    def test_resist_berries(self):
        self.assertEqual(self.modifier(make_calc("charizard", "scizor", "flamethrower", defender_item="occa-berry"), physical=False, effectiveness=4), 2048)
        self.assertEqual(self.modifier(make_calc("charizard", "snorlax", "flamethrower", defender_item="occa-berry"), physical=False), 4096)
        self.assertEqual(self.modifier(make_calc("charizard", "scizor", "flamethrower", defender_ability="ripen", defender_item="occa-berry"), physical=False, effectiveness=4), 1024)
        self.assertEqual(self.modifier(make_calc("charizard", "scizor", "flamethrower", defender_item="occa-berry"), physical=False, effectiveness=4, first_hit=False), 4096)
        self.assertEqual(self.modifier(make_calc("snorlax", "machamp", "tackle", defender_item="chilan-berry")), 2048)

    # Unnerve stops the defender from eating its Berry.
    def test_unnerve(self):
        self.assertEqual(self.modifier(make_calc("charizard", "scizor", "flamethrower", attacker_ability="unnerve", defender_item="occa-berry"), physical=False, effectiveness=4), 4096)

    # Modifiers round after each one. Reflect plus Life Orb is 2662.5 -> 2662.
    def test_modifiers_stack(self):
        self.assertEqual(self.modifier(make_calc("snorlax", "machamp", "tackle", attacker_item="life-orb"), reflect=True), 2662)

    # Shadow Shield halves dmg at full HP, like Multiscale.
    def test_shadow_shield(self):
        calc = make_calc("garchomp", "lunala", "earthquake", defender_ability="shadow-shield")
        self.assertEqual(self.modifier(calc), 2048)
        self.assertEqual(self.modifier(calc, defender_hp=calc.defender_stats["hp"] - 1), 4096)

    # Solid Rock and Prism Armor work like Filter, and Punk Rock halves sound moves.
    def test_solid_rock_prism_armor_and_punk_rock(self):
        self.assertEqual(self.modifier(make_calc("lapras", "rhyperior", "surf", defender_ability="solid-rock"), physical=False, effectiveness=4), 3072)
        self.assertEqual(self.modifier(make_calc("lapras", "necrozma", "surf", defender_ability="prism-armor"), physical=False, effectiveness=2), 3072)
        self.assertEqual(self.modifier(make_calc("primarina", "toxtricity-amped", "boomburst", defender_ability="punk-rock"), physical=False), 2048)

class DamageCalcTests(TestCase):
    fixtures = ["pokedata"]

    # Calls calculate() and returns the lowest and highest dmg roll.
    def damage(self, calc, **options):
        result = calc.calculate(**options)
        return (result["min_damage"], result["max_damage"])

    # A level 50 Machamp's Close Combat on a level 50 Snorlax.
    def test_basic_damage(self):
        result = make_calc("machamp", "snorlax", "close-combat").calculate()
        self.assertEqual((result["min_damage"], result["max_damage"]), (240, 284))
        self.assertEqual(len(result["rolls"]), 16)
        self.assertEqual(result["ko_chance"], "Guaranteed OHKO")

    # 252 Atk Jolly Garchomp's Earthquake on 4 HP Heatran.
    def test_evs_and_nature(self):
        result = make_calc("garchomp", "heatran", "earthquake", attacker_build={"evs": {"hp": 4, "attack": 252, "speed": 252}, "nature": "jolly"}, defender_build={"evs": {"hp": 4}}).calculate()
        self.assertEqual((result["min_damage"], result["max_damage"]), (328, 388))

    # A crit at +2 Attack.
    def test_crit_and_boosts(self):
        result = make_calc("machamp", "snorlax", "close-combat").calculate(critical_hit=True, attacker_boosts={"attack": 2})
        self.assertEqual((result["min_damage"], result["max_damage"]), (716, 846))

    # Sun boosts Fire moves.
    def test_weather(self):
        result = make_calc("charizard", "venusaur", "flamethrower", weather="sun").calculate()
        self.assertEqual((result["min_damage"], result["max_damage"]), (168, 198))

    # Huge Power and Choice Band stack.
    def test_ability_and_item(self):
        result = make_calc("azumarill", "snorlax", "aqua-tail", attacker_ability="huge-power", attacker_item="choice-band").calculate()
        self.assertEqual((result["min_damage"], result["max_damage"]), (126, 148))

    # Multiscale halves the dmg at full HP.
    def test_multiscale(self):
        result = make_calc("dragonite", "dragonite", "outrage", attacker_ability="inner-focus", defender_ability="multiscale").calculate()
        self.assertEqual((result["min_damage"], result["max_damage"]), (91, 108))

    # A burned Pokémon's physical moves do half dmg.
    def test_burn(self):
        calc = DamageCalculator(Species.objects.get(name="snorlax"), Species.objects.get(name="machamp"), "normal", 85, "body-slam", "burn", None)
        result = calc.calculate()
        self.assertEqual((result["min_damage"], result["max_damage"]), (31, 37))

    # Skill Link makes Icicle Spear hit 5 times. Thick Fat halves each hit.
    def test_multi_hit(self):
        result = make_calc("cloyster", "snorlax", "icicle-spear", attacker_ability="skill-link", defender_ability="thick-fat").calculate()
        self.assertEqual(result["hits"], 5)
        self.assertEqual((result["min_damage"], result["max_damage"]), (50, 65))

    # Red Orb turns Groudon into Primal Groudon.
    def test_primal_groudon(self):
        result = make_calc("groudon", "snorlax", "precipice-blades", attacker_item="red-orb", weather="extreme-sun").calculate()
        self.assertEqual((result["min_damage"], result["max_damage"]), (160, 189))

    # Immunities do no dmg.
    def test_immunities(self):
        self.assertEqual(make_calc("snorlax", "gengar", "tackle").calculate()["max_damage"], 0)
        self.assertEqual(make_calc("garchomp", "heatran", "earthquake", defender_item="air-balloon").calculate()["max_damage"], 0)
        self.assertEqual(make_calc("garchomp", "rotom", "earthquake", defender_ability="levitate").calculate()["max_damage"], 0)

    # Seismic Toss does dmg equal to the user's level.
    def test_fixed_damage(self):
        result = make_calc("machamp", "snorlax", "seismic-toss", attacker_build={"level": 37}).calculate()
        self.assertEqual(result["rolls"], [37] * 16)

    # Status moves don't do dmg.
    def test_status_move(self):
        result = make_calc("machamp", "snorlax", "growl").calculate()
        self.assertEqual(result["max_damage"], 0)
        self.assertEqual(result["note"], "Status moves don't do damage.")

    # calculate() puts the calculator back how it was, so it can be run again.
    def test_calculate_twice(self):
        calc = make_calc("groudon", "snorlax", "precipice-blades", attacker_item="red-orb", weather="extreme-sun")
        first = calc.calculate()
        self.assertEqual(calc.attacker.name, "groudon")
        self.assertEqual(calc.calculate(), first)

    # Reflect halves physical dmg and Light Screen halves special dmg. Crits go through screens.
    def test_screens(self):
        reflect = make_calc("machamp", "snorlax", "close-combat").calculate(reflect=True)
        self.assertEqual((reflect["min_damage"], reflect["max_damage"]), (120, 142))
        light_screen = make_calc("charizard", "venusaur", "flamethrower").calculate(light_screen=True)
        self.assertEqual((light_screen["min_damage"], light_screen["max_damage"]), (55, 66))
        crit = make_calc("machamp", "snorlax", "close-combat").calculate(critical_hit=True, reflect=True)
        self.assertEqual((crit["min_damage"], crit["max_damage"]), (360, 426))

    # The % is out of the defender's max HP, but the KO chance goes by its current HP.
    def test_percent_and_ko_text(self):
        result = make_calc("garchomp", "snorlax", "earthquake").calculate()
        self.assertEqual((result["min_percent"], result["max_percent"]), (42.5, 50.2))
        self.assertEqual(result["ko_chance"], "Possible 2HKO")
        hurt = make_calc("garchomp", "snorlax", "earthquake").calculate(defender_hp=150)
        self.assertEqual((hurt["min_percent"], hurt["max_percent"]), (42.5, 50.2))
        self.assertEqual(hurt["ko_chance"], "Guaranteed 2HKO")

    # When only some rolls KO, it says the chance. 7 of the 16 rolls KO here.
    def test_ohko_chance(self):
        result = make_calc("gengar", "alakazam", "shadow-ball").calculate()
        self.assertEqual((result["min_damage"], result["max_damage"]), (116, 140))
        self.assertEqual(result["ko_chance"], "43.8% chance to OHKO")

    # Triple Axel hits 3 times with 20, 40 and 60 power.
    def test_triple_axel(self):
        result = make_calc("weavile", "garchomp", "triple-axel").calculate()
        self.assertEqual(result["hits"], 3)
        self.assertEqual((result["min_damage"], result["max_damage"]), (340, 412))

    # Moves that can't hit or can't be calculated yet say why in the note.
    def test_notes(self):
        self.assertEqual(make_calc("garchomp", "dragonite", "earthquake").calculate()["note"], "The move doesn't affect the target.")
        self.assertEqual(make_calc("machamp", "snorlax", "counter").calculate()["note"], "This move's damage can't be calculated yet.")
        self.assertIsNone(make_calc("machamp", "snorlax", "close-combat").calculate()["note"])

    # Adaptability makes STAB 2x instead of 1.5x. Technician boosts Bullet Punch to 60 power.
    def test_adaptability_and_technician(self):
        self.assertEqual(self.damage(make_calc("porygon-z", "snorlax", "hyper-beam", attacker_ability="adaptability")), (136, 160))
        result = make_calc("scizor", "gardevoir", "bullet-punch", attacker_ability="technician").calculate()
        self.assertEqual(result["base_power"], 60)
        self.assertEqual((result["min_damage"], result["max_damage"]), (120, 144))
        self.assertEqual(result["ko_chance"], "6.2% chance to OHKO")

    # 4x super effective and not very effective hits.
    def test_type_effectiveness(self):
        result = make_calc("lapras", "garchomp", "ice-beam").calculate()
        self.assertEqual(result["effectiveness"], 4)
        self.assertEqual((result["min_damage"], result["max_damage"]), (204, 244))
        resisted = make_calc("charizard", "blastoise", "flamethrower").calculate()
        self.assertEqual(resisted["effectiveness"], 0.5)
        self.assertEqual((resisted["min_damage"], resisted["max_damage"]), (26, 31))

    # Rain boosts Water moves and weakens Fire moves.
    def test_rain(self):
        surf = make_calc("blastoise", "charizard", "surf", weather="rain").calculate()
        self.assertEqual((surf["min_damage"], surf["max_damage"]), (152, 182))
        self.assertEqual(surf["ko_chance"], "93.8% chance to OHKO")
        self.assertEqual(self.damage(make_calc("charizard", "venusaur", "flamethrower", weather="rain")), (54, 66))

    # Electric Terrain boosts Electric moves and Grassy Terrain halves Earthquake.
    def test_terrain(self):
        electric = DamageCalculator(Species.objects.get(name="pikachu"), Species.objects.get(name="gyarados"), "electric", 90, "thunderbolt", None, None, terrain="electric-terrain")
        self.assertEqual(self.damage(electric), (160, 192))
        grassy = DamageCalculator(Species.objects.get(name="garchomp"), Species.objects.get(name="snorlax"), "ground", 100, "earthquake", None, None, terrain="grassy-terrain")
        self.assertEqual(self.damage(grassy), (51, 60))

    # Life Orb boosts everything, Expert Belt only super effective, Sheer Force keeps Life Orb.
    def test_life_orb_and_expert_belt(self):
        self.assertEqual(self.damage(make_calc("garchomp", "snorlax", "earthquake", attacker_item="life-orb")), (130, 153))
        self.assertEqual(self.damage(make_calc("garchomp", "heatran", "earthquake", attacker_item="expert-belt")), (322, 389))
        self.assertEqual(self.damage(make_calc("nidoking", "snorlax", "flamethrower", attacker_ability="sheer-force", attacker_item="life-orb")), (47, 56))

    # Yache Berry only halves the first hit of a multi-hit move.
    def test_resist_berries(self):
        self.assertEqual(self.damage(make_calc("lapras", "garchomp", "ice-beam", defender_item="yache-berry")), (102, 122))
        self.assertEqual(self.damage(make_calc("cloyster", "garchomp", "icicle-spear", attacker_ability="skill-link")), (320, 380))
        self.assertEqual(self.damage(make_calc("cloyster", "garchomp", "icicle-spear", attacker_ability="skill-link", defender_item="yache-berry")), (288, 342))

    # The defender's stat boosts lower the dmg.
    def test_defender_boosts(self):
        self.assertEqual(self.damage(make_calc("machamp", "snorlax", "close-combat"), defender_boosts={"defense": 1}), (162, 192))

    # Lower level, 0 IVs and a full EV spread on both sides all change the dmg.
    def test_level_ivs_and_evs(self):
        level_30 = make_calc("machamp", "snorlax", "close-combat", attacker_build={"level": 30}).calculate()
        self.assertEqual((level_30["min_damage"], level_30["max_damage"]), (96, 114))
        self.assertEqual(level_30["ko_chance"], "Guaranteed 3HKO")
        zero_ivs = make_calc("machamp", "snorlax", "close-combat", attacker_build={"ivs": {"hp": 0, "attack": 0, "defense": 0, "special-attack": 0, "special-defense": 0, "speed": 0}}).calculate()
        self.assertEqual((zero_ivs["min_damage"], zero_ivs["max_damage"]), (216, 254))
        self.assertEqual(zero_ivs["ko_chance"], "50.0% chance to OHKO")
        spread = make_calc("machamp", "snorlax", "close-combat", attacker_build={"evs": {"attack": 252}, "nature": "adamant"}, defender_build={"evs": {"hp": 252, "defense": 252}, "nature": "impish"})
        self.assertEqual(self.damage(spread), (212, 252))

    # Guts ignores the burn drop. Facade does too and doubles.
    def test_guts_and_facade(self):
        guts = DamageCalculator(Species.objects.get(name="machamp"), Species.objects.get(name="snorlax"), "fighting", 120, "close-combat", "burn", None, attacker_ability="guts")
        self.assertEqual(self.damage(guts), (356, 422))
        facade = DamageCalculator(Species.objects.get(name="snorlax"), Species.objects.get(name="machamp"), "normal", 70, "facade", "burn", None)
        self.assertEqual(self.damage(facade), (103, 123))

    # Assault Vest boosts Sp. Def and Eviolite boosts Chansey's Defense.
    def test_assault_vest_and_eviolite(self):
        self.assertEqual(self.damage(make_calc("gengar", "snorlax", "sludge-bomb", defender_item="assault-vest")), (40, 48))
        self.assertEqual(self.damage(make_calc("machamp", "chansey", "close-combat", defender_item="eviolite")), (548, 648))

    # Foul Play uses the target's Attack, Body Press uses Defense, and Psyshock hits Defense.
    def test_moves_that_use_other_stats(self):
        self.assertEqual(self.damage(make_calc("umbreon", "garchomp", "foul-play")), (70, 84))
        self.assertEqual(self.damage(make_calc("corviknight", "snorlax", "body-press")), (90, 106))
        self.assertEqual(self.damage(make_calc("alakazam", "blissey", "psyshock")), (232, 274))

    # Knock Off, Low Kick, Eruption and Gyro Ball get their power worked out before the dmg.
    def test_variable_power_moves(self):
        knock_off = make_calc("weavile", "alakazam", "knock-off", defender_item="leftovers").calculate()
        self.assertEqual((knock_off["base_power"], knock_off["min_damage"], knock_off["max_damage"]), (97, 236, 278))
        self.assertEqual(make_calc("machamp", "snorlax", "low-kick").calculate()["base_power"], 120)
        eruption = make_calc("typhlosion", "snorlax", "eruption", attacker_ability="flash-fire").calculate(attacker_hp=50)
        self.assertEqual((eruption["base_power"], eruption["min_damage"], eruption["max_damage"]), (49, 28, 34))
        gyro_ball = make_calc("ferrothorn", "weavile", "gyro-ball").calculate()
        self.assertEqual((gyro_ball["base_power"], gyro_ball["min_damage"], gyro_ball["max_damage"]), (91, 138, 164))

    # Sandstorm boosts Tyranitar's Sp. Def.
    def test_sandstorm(self):
        self.assertEqual(self.damage(make_calc("gardevoir", "tyranitar", "moonblast", weather="sandstorm")), (86, 104))

    # Sacred Sword ignores Def boosts, Unaware ignores Atk boosts.
    def test_ignoring_stat_changes(self):
        self.assertEqual(self.damage(make_calc("gallade", "snorlax", "sacred-sword"), defender_boosts={"defense": 2}), (174, 206))
        self.assertEqual(self.damage(make_calc("machamp", "snorlax", "close-combat", defender_ability="unaware"), attacker_boosts={"attack": 2}), (240, 284))

    # Filter lowers super effective dmg and Fluffy doubles Fire dmg.
    def test_filter_and_fluffy(self):
        self.assertEqual(self.damage(make_calc("lapras", "garchomp", "ice-beam", defender_ability="filter")), (153, 183))
        self.assertEqual(self.damage(make_calc("charizard", "dubwool", "flamethrower", defender_ability="fluffy")), (120, 144))

    # Tinted Lens doubles a 1/4 effective hit and Sniper boosts crits.
    def test_tinted_lens_and_sniper(self):
        self.assertEqual(self.damage(make_calc("butterfree", "charizard", "bug-buzz", attacker_ability="tinted-lens")), (26, 32))
        self.assertEqual(self.damage(make_calc("kingdra", "snorlax", "surf", attacker_ability="sniper"), critical_hit=True), (103, 123))

    # Loaded Dice makes Bullet Seed hit 4 times.
    def test_loaded_dice(self):
        result = make_calc("cinccino", "snorlax", "bullet-seed", attacker_item="loaded-dice").calculate()
        self.assertEqual(result["hits"], 4)
        self.assertEqual((result["min_damage"], result["max_damage"]), (52, 64))

    # Spectral Thief, Meteor Beam and Photon Geyser.
    def test_stat_changing_moves(self):
        self.assertEqual(self.damage(make_calc("marshadow", "garchomp", "spectral-thief"), defender_boosts={"attack": 2}), (127, 151))
        self.assertEqual(self.damage(make_calc("gardevoir", "snorlax", "meteor-beam")), (76, 90))
        photon_geyser = make_calc("necrozma", "snorlax", "photon-geyser").calculate(attacker_boosts={"attack": 2})
        self.assertEqual(photon_geyser["category"], "physical")
        self.assertEqual((photon_geyser["min_damage"], photon_geyser["max_damage"]), (169, 199))

    # Freeze-Dry hits Water, Scrappy hits Ghost, Mold Breaker skips Levitate.
    def test_type_tricks(self):
        freeze_dry = make_calc("lapras", "gyarados", "freeze-dry").calculate()
        self.assertEqual(freeze_dry["effectiveness"], 4)
        self.assertEqual((freeze_dry["min_damage"], freeze_dry["max_damage"]), (136, 168))
        self.assertEqual(self.damage(make_calc("kangaskhan", "gengar", "body-slam", attacker_ability="scrappy")), (69, 82))
        self.assertEqual(self.damage(make_calc("excadrill", "rotom", "earthquake", attacker_ability="mold-breaker", defender_ability="levitate")), (182, 216))

    # Wonder Guard only lets super effective moves hit, and Fire moves fail in heavy rain.
    def test_moves_that_fail(self):
        blocked = make_calc("garchomp", "shedinja", "earthquake", defender_ability="wonder-guard").calculate()
        self.assertEqual(blocked["note"], "The move doesn't affect the target.")
        self.assertEqual(make_calc("garchomp", "shedinja", "fire-fang", defender_ability="wonder-guard").calculate()["ko_chance"], "Guaranteed OHKO")
        heavy_rain = make_calc("charizard", "snorlax", "flamethrower", weather="heavy-rain").calculate()
        self.assertEqual((heavy_rain["max_damage"], heavy_rain["note"]), (0, "The move doesn't affect the target."))

    # Battle Armor blocks crits and Frost Breath always crits.
    def test_crit_rules(self):
        blocked = make_calc("machamp", "snorlax", "close-combat", defender_ability="battle-armor").calculate(critical_hit=True)
        self.assertFalse(blocked["critical_hit"])
        self.assertEqual((blocked["min_damage"], blocked["max_damage"]), (240, 284))
        frost_breath = make_calc("lapras", "garchomp", "frost-breath").calculate()
        self.assertTrue(frost_breath["critical_hit"])
        self.assertEqual((frost_breath["min_damage"], frost_breath["max_damage"]), (208, 252))

    # Sword of Ruin lowers the target's Defense and Booster Energy boosts Great Tusk's Attack.
    def test_ruin_and_booster_energy(self):
        self.assertEqual(self.damage(make_calc("chien-pao", "garchomp", "icicle-crash")), (312, 372))
        self.assertEqual(self.damage(make_calc("great-tusk", "snorlax", "headlong-rush", attacker_item="booster-energy")), (156, 184))

    # Choice Specs Latios's Draco Meteor on Garchomp.
    def test_choice_specs(self):
        self.assertEqual(self.damage(make_calc("latios", "garchomp", "draco-meteor", attacker_item="choice-specs")), (314, 372))

    # Choice Band Dragonite's Outrage on Garchomp.
    def test_choice_band(self):
        self.assertEqual(self.damage(make_calc("dragonite", "garchomp", "outrage", attacker_item="choice-band")), (272, 324))

    # Kyogre's Water Spout in rain gets weaker as Kyogre loses HP.
    def test_water_spout_in_rain(self):
        full = make_calc("kyogre", "heatran", "water-spout", weather="rain").calculate()
        self.assertEqual((full["base_power"], full["min_damage"], full["max_damage"]), (150, 344, 408))
        hurt = make_calc("kyogre", "heatran", "water-spout", weather="rain").calculate(attacker_hp=100)
        self.assertEqual((hurt["base_power"], hurt["min_damage"], hurt["max_damage"]), (85, 198, 234))

    # Volcarona's Fiery Dance is 4x on Ferrothorn.
    def test_four_times_weak(self):
        result = make_calc("volcarona", "ferrothorn", "fiery-dance").calculate()
        self.assertEqual(result["effectiveness"], 4)
        self.assertEqual((result["min_damage"], result["max_damage"]), (208, 252))

    # Snow boosts Abomasnow's Defense, which turns a guaranteed OHKO into a 12.5% chance.
    def test_snow(self):
        self.assertEqual(make_calc("machamp", "abomasnow", "close-combat").calculate()["ko_chance"], "Guaranteed OHKO")
        snow = make_calc("machamp", "abomasnow", "close-combat", weather="snow").calculate()
        self.assertEqual((snow["min_damage"], snow["max_damage"]), (144, 170))
        self.assertEqual(snow["ko_chance"], "12.5% chance to OHKO")

    # Aurora Veil halves dmg like Reflect.
    def test_aurora_veil(self):
        self.assertEqual(self.damage(make_calc("machamp", "snorlax", "close-combat"), aurora_veil=True), (120, 142))

    # A level 1 Magikarp's Tackle still does at least 1 dmg.
    def test_minimum_damage(self):
        self.assertEqual(self.damage(make_calc("magikarp", "blissey", "tackle", attacker_build={"level": 1})), (1, 2))


# Tests for the dmg math helpers at the top of damage_calculator.py.
class MathHelperTests(TestCase):

    # .5 rounds down and anything over .5 rounds up.
    def test_poke_round(self):
        self.assertEqual(poke_round(2.5), 2)
        self.assertEqual(poke_round(2.51), 3)
        self.assertEqual(poke_round(3.4), 3)
        self.assertEqual(poke_round(7), 7)

    # Multipliers turn into modifiers out of 4096.
    def test_to_4096(self):
        self.assertEqual(to_4096(1.5), 6144)
        self.assertEqual(to_4096(1.3), 5325)
        self.assertEqual(to_4096(1.2), 4915)
        self.assertEqual(to_4096(0.5), 2048)

    # No modifiers means 4096 (1x).
    def test_chain_modifiers_empty(self):
        self.assertEqual(chain_modifiers([], 41, 131072), 4096)
        self.assertEqual(chain_modifiers([4096, 4096], 41, 131072), 4096)

    # Modifiers round after each one. Reflect and Life Orb is 2662.5, which rounds down.
    def test_chain_modifiers_rounding(self):
        self.assertEqual(chain_modifiers([6144], 41, 131072), 6144)
        self.assertEqual(chain_modifiers([2048, 5324], 41, 131072), 2662)

    # The combined modifier can't go below or above the limits.
    def test_chain_modifiers_limits(self):
        self.assertEqual(chain_modifiers([1], 41, 131072), 41)
        self.assertEqual(chain_modifiers([131072, 131072], 41, 131072), 131072)

    # Stat stages. +1 is 1.5x, +6 is 4x, -1 is 2/3 and -6 is 1/4.
    def test_apply_stage(self):
        self.assertEqual(apply_stage(150, 0), 150)
        self.assertEqual(apply_stage(150, 1), 225)
        self.assertEqual(apply_stage(150, 6), 600)
        self.assertEqual(apply_stage(150, -1), 100)
        self.assertEqual(apply_stage(150, -6), 37)

    # Stages past +6 or -6 count as +6 or -6.
    def test_apply_stage_caps(self):
        self.assertEqual(apply_stage(150, 8), 600)
        self.assertEqual(apply_stage(150, -8), 37)

    # Before and after values turn into a modifier. No change, a 0 or a None gives 4096.
    def test_modifier_from(self):
        self.assertEqual(modifier_from(150, 100), 6144)
        self.assertEqual(modifier_from(50, 100), 2048)
        self.assertEqual(modifier_from(100, 100), 4096)
        self.assertEqual(modifier_from(100, 0), 4096)
        self.assertEqual(modifier_from(None, 100), 4096)

    # No dmg, a guaranteed OHKO and a chance to OHKO.
    def test_ko_chance_one_hit(self):
        self.assertEqual(ko_chance_text([0] * 16, 100), "No damage")
        self.assertEqual(ko_chance_text([100] * 16, 100), "Guaranteed OHKO")
        self.assertEqual(ko_chance_text([90] * 12 + [100] * 4, 100), "25.0% chance to OHKO")

    # Guaranteed and possible multi-hit KOs.
    def test_ko_chance_more_hits(self):
        self.assertEqual(ko_chance_text([50] * 16, 100), "Guaranteed 2HKO")
        self.assertEqual(ko_chance_text(list(range(40, 56)), 100), "Possible 2HKO")

    # With no modifiers the 16 rolls go from 85% to 100% of the base dmg.
    def test_damage_rolls(self):
        self.assertEqual(damage_rolls(100, 4096, 1, False, 4096), list(range(85, 101)))

    # STAB, type effectiveness and burn change each roll, and every roll does at least 1.
    def test_damage_rolls_modifiers(self):
        self.assertEqual(damage_rolls(100, 6144, 1, False, 4096)[-1], 150)
        self.assertEqual(damage_rolls(100, 4096, 2, False, 4096)[-1], 200)
        self.assertEqual(damage_rolls(100, 4096, 1, True, 4096)[-1], 50)
        self.assertEqual(damage_rolls(1, 4096, 0.25, False, 4096), [1] * 16)


# Import commands. requests.get is faked, so no real API calls.

STAT_NAMES = ["hp", "attack", "defense", "special-attack", "special-defense", "speed"]


# Fake PokeAPI response. error=True acts like a 404.
def fake_response(data, error=False):
    response = Mock()
    response.json.return_value = data
    if error:
        response.raise_for_status.side_effect = requests.HTTPError("404 Not Found")
    return response


# PokeAPI's form list. Empty unless a test fills it.
FORMS_LIST = "?offset=1025&limit=2000"
# Empty Showdown data for import_learnset, so only PokeAPI's moves get saved.
NO_SHOWDOWN = {"learnsets.json": fake_response({}), "pokedex.json": fake_response({})}


# Runs an import with requests.get faked. special = {url end: response} for ones that need real data.
# Returns every (url, timeout) it asked for.
def run_import(command, fake, special=None):
    special = special or {}
    with patch(f"pokedata.management.commands.{command}.requests.get") as get:
        get.side_effect = lambda url, timeout: special.get(url.rstrip("/").split("/")[-1]) or fake_response(fake(url.rstrip("/").split("/")[-1]))
        call_command(command)
    return [(call.args[0], call.kwargs["timeout"]) for call in get.call_args_list]


# Fake /type/ response. Missing relations are empty.
def fake_type(name, relations=None):
    keys = ["double_damage_from", "double_damage_to", "half_damage_from", "half_damage_to", "no_damage_from", "no_damage_to"]
    relations = relations or {}
    return {"name": name, "damage_relations": {key: [{"name": other, "url": ""} for other in relations.get(key, [])] for key in keys}}


# A fake /move/ response. Anything not given gets a plain default.
def fake_move(move_id, **changes):
    move = {
        "id": int(move_id), "name": f"move-{move_id}", "power": 50, "accuracy": 100, "priority": 0, "pp": 10, "effect_chance": None,
        "damage_class": {"name": "physical"}, "type": {"name": "normal"}, "stat_changes": [],
        "meta": {"ailment": {"name": "none"}, "category": {"name": "damage"}, "min_hits": None, "max_hits": None, "min_turns": None, "max_turns": None,
                 "drain": 0, "healing": 0, "crit_rate": 0, "ailment_chance": 0, "flinch_chance": 0, "stat_chance": 0},
    }
    move.update(changes)
    return move


# Fake /pokemon/ response. moves = [(name, [version groups])].
def fake_pokemon(pokedex_id, name=None, types=("normal",), abilities=("run-away",), stats=(50, 50, 50, 50, 50, 50), moves=()):
    return {
        "id": int(pokedex_id), "name": name or f"pokemon-{pokedex_id}", "height": 10, "weight": 100, "base_experience": 60,
        "types": [{"slot": slot, "type": {"name": type_name}} for slot, type_name in enumerate(types, 1)],
        "abilities": [{"slot": slot, "ability": {"name": ability}} for slot, ability in enumerate(abilities, 1)],
        "stats": [{"base_stat": value, "stat": {"name": stat}} for stat, value in zip(STAT_NAMES, stats)],
        "sprites": {"other": {"official-artwork": {"front_default": f"https://example.com/{pokedex_id}.png"}}},
        "moves": [{"move": {"name": move}, "version_group_details": [{"version_group": {"name": group}} for group in groups]} for move, groups in moves],
    }


class ImportTypesTests(TestCase):

    # Runs the import once with real data for Fire. Each test checks what it saved.
    @classmethod
    def setUpTestData(cls):
        fire = fake_type("fire", {"double_damage_to": ["grass", "ice", "bug", "steel"], "half_damage_from": ["fire", "grass"], "double_damage_from": ["water", "ground", "rock"]})
        cls.requests_made = run_import("import_types", fake_type, {"fire": fake_response(fire)})

    # All 18 types get saved.
    def test_saves_all_types(self):
        self.assertEqual(Type.objects.count(), 18)
        self.assertTrue(Type.objects.filter(name="fairy").exists())

    # Each type's damage relations get saved as lists of type names.
    def test_damage_relations(self):
        type_data = Type.objects.get(name="fire").type_data
        self.assertEqual(type_data["double_damage_to"], ["grass", "ice", "bug", "steel"])
        self.assertEqual(type_data["double_damage_from"], ["water", "ground", "rock"])
        self.assertEqual(type_data["no_damage_to"], [])
        self.assertEqual(len(type_data), 6)

    # It asks PokeAPI for each type by name, with a 10 second timeout.
    def test_api_calls(self):
        self.assertEqual(len(self.requests_made), 18)
        self.assertIn(("https://pokeapi.co/api/v2/type/fire/", 10), self.requests_made)

    # Running it again doesn't make duplicates.
    def test_run_twice(self):
        run_import("import_types", fake_type)
        self.assertEqual(Type.objects.count(), 18)

    # An API error stops the import, and earlier types stay saved.
    def test_api_error(self):
        Type.objects.all().delete()
        with self.assertRaises(requests.HTTPError):
            run_import("import_types", fake_type, {"poison": fake_response({}, error=True)})
        self.assertEqual(sorted(Type.objects.values_list("name", flat=True)), ["fighting", "flying", "normal"])


class ImportMovesTests(TestCase):

    # Runs the import once with a few real moves mixed in. Each test checks what it saved.
    @classmethod
    def setUpTestData(cls):
        paralysis = {**fake_move(85)["meta"], "ailment": {"name": "paralysis"}, "category": {"name": "damage+ailment"}, "ailment_chance": 10}
        special = {
            "89": fake_response(fake_move(89, name="earthquake", power=100, type={"name": "ground"})),
            "14": fake_response(fake_move(14, name="swords-dance", power=None, accuracy=None, pp=20, damage_class={"name": "status"}, stat_changes=[{"change": 2, "stat": {"name": "attack"}}])),
            "98": fake_response(fake_move(98, name="quick-attack", power=40, priority=1, pp=30)),
            "85": fake_response(fake_move(85, name="thunderbolt", power=90, effect_chance=10, damage_class={"name": "special"}, meta=paralysis)),
            "331": fake_response(fake_move(331, name="bullet-seed", power=25, meta={**fake_move(331)["meta"], "min_hits": 2, "max_hits": 5})),
            "1": fake_response(fake_move(1, meta=None)),
            "2": fake_response(fake_move(2, meta={**fake_move(2)["meta"], "ailment": None})),
        }
        cls.requests_made = run_import("import_moves", fake_move, special)

    # All 919 moves get saved.
    def test_saves_all_moves(self):
        self.assertEqual(Moves.objects.count(), 919)
        self.assertEqual(Moves.objects.get(move_id=919).name, "move-919")

    # A move's type, category, power, accuracy, PP, priority and stat changes get saved.
    def test_move_fields(self):
        earthquake = Moves.objects.get(name="earthquake")
        self.assertEqual((earthquake.move_id, earthquake.type, earthquake.damage_class, earthquake.power, earthquake.accuracy, earthquake.pp), (89, "ground", "physical", 100, 100, 10))
        swords_dance = Moves.objects.get(name="swords-dance")
        self.assertEqual((swords_dance.damage_class, swords_dance.power, swords_dance.accuracy), ("status", None, None))
        self.assertEqual(swords_dance.stat_changes, [{"change": 2, "stat": {"name": "attack"}}])
        self.assertEqual(Moves.objects.get(name="quick-attack").priority, 1)

    # The move's meta (ailment, hits, drain, crit rate, etc.) gets flattened into plain values.
    def test_meta(self):
        thunderbolt = Moves.objects.get(name="thunderbolt")
        self.assertEqual((thunderbolt.meta["ailment"], thunderbolt.meta["category"], thunderbolt.meta["ailment_chance"], thunderbolt.effect_chance), ("paralysis", "damage+ailment", 10, 10))
        self.assertEqual(len(thunderbolt.meta), 12)
        bullet_seed = Moves.objects.get(name="bullet-seed")
        self.assertEqual((bullet_seed.meta["min_hits"], bullet_seed.meta["max_hits"]), (2, 5))

    # Moves with no meta (like Z-Moves) save None, and a missing ailment saves None.
    def test_missing_meta(self):
        self.assertIsNone(Moves.objects.get(move_id=1).meta)
        self.assertIsNone(Moves.objects.get(move_id=2).meta["ailment"])

    # It asks PokeAPI for each move by its number, with a 10 second timeout.
    def test_api_calls(self):
        self.assertEqual(len(self.requests_made), 919)
        self.assertIn(("https://pokeapi.co/api/v2/move/919/", 10), self.requests_made)

    # Running it again doesn't make duplicates.
    def test_run_twice(self):
        run_import("import_moves", fake_move)
        self.assertEqual(Moves.objects.count(), 919)


class ImportSpeciesTests(TestCase):

    # Runs the import once with real data for Charizard. Each test checks what it saved.
    @classmethod
    def setUpTestData(cls):
        charizard = fake_pokemon(6, "charizard", types=("fire", "flying"), abilities=("blaze", "solar-power"), stats=(78, 84, 78, 109, 85, 100))
        cls.requests_made = run_import("import_species", fake_pokemon, {"6": fake_response(charizard), FORMS_LIST: fake_response({"results": []})})

    # All 1025 Pokémon get saved.
    def test_saves_all_species(self):
        self.assertEqual(Species.objects.count(), 1025)
        self.assertEqual(Species.objects.get(pokedex_id=1025).name, "pokemon-1025")

    # Types, abilities, stats, size and sprite get saved.
    def test_species_fields(self):
        charizard = Species.objects.get(name="charizard")
        self.assertEqual((charizard.pokedex_id, charizard.types, charizard.abilities), (6, ["fire", "flying"], ["blaze", "solar-power"]))
        self.assertEqual(charizard.stats, {"hp": 78, "attack": 84, "defense": 78, "special-attack": 109, "special-defense": 85, "speed": 100})
        self.assertEqual(charizard.total_stats, 534)
        self.assertEqual((charizard.height, charizard.weight, charizard.base_experience), (10, 100, 60))
        self.assertEqual(charizard.sprite, "https://example.com/6.png")

    # One request per Pokémon, then the form list, 10 second timeout.
    def test_api_calls(self):
        self.assertEqual(len(self.requests_made), 1026)
        self.assertIn(("https://pokeapi.co/api/v2/pokemon/25/", 10), self.requests_made)
        self.assertEqual(self.requests_made[-1], (f"https://pokeapi.co/api/v2/pokemon/{FORMS_LIST}", 10))

    # Running it again doesn't make duplicates.
    def test_run_twice(self):
        run_import("import_species", fake_pokemon, {FORMS_LIST: fake_response({"results": []})})
        self.assertEqual(Species.objects.count(), 1025)

    # An API error stops the import, and earlier Pokémon stay saved.
    def test_api_error(self):
        Species.objects.all().delete()
        with self.assertRaises(requests.HTTPError):
            run_import("import_species", fake_pokemon, {"4": fake_response({}, error=True)})
        self.assertEqual(Species.objects.count(), 3)


class ImportLearnsetTests(TestCase):

    # Imports once with real moves for a few Pokémon.
    @classmethod
    def setUpTestData(cls):
        # The learnset import goes through the Pokémon in the database.
        run_import("import_species", fake_pokemon, {FORMS_LIST: fake_response({"results": []})})
        pikachu = fake_pokemon(25, "pikachu", moves=[("thunderbolt", ["scarlet-violet", "sword-shield"]), ("volt-tackle", ["scarlet-violet"]), ("thunder-punch", ["sword-shield"])])
        garchomp = fake_pokemon(445, "garchomp", moves=[("earthquake", ["scarlet-violet", "scarlet-violet"]), ("dragon-claw", ["scarlet-violet"])])
        alakazam = fake_pokemon(65, "alakazam", moves=[("psychic", ["champions", "sword-shield"]), ("psybeam", ["sword-shield"]), ("shadow-ball", ["legends-za"])])
        ferrothorn = fake_pokemon(598, "ferrothorn", moves=[("power-whip", ["sword-shield", "x-y"]), ("gyro-ball", ["x-y"])])
        rattata = fake_pokemon(19, "rattata", moves=[("super-fang", ["legends-arceus", "lets-go-pikachu-lets-go-eevee", "brilliant-diamond-shining-pearl"]), ("tackle", ["legends-arceus"])])
        cls.pikachu = fake_response(pikachu)
        cls.requests_made = run_import("import_learnset", fake_pokemon, {"25": cls.pikachu, "445": fake_response(garchomp), "65": fake_response(alakazam),
                                                                         "598": fake_response(ferrothorn), "19": fake_response(rattata), **NO_SHOWDOWN})

    # A learnset gets saved for all 1025 Pokémon.
    def test_saves_all_learnsets(self):
        self.assertEqual(Learnset.objects.count(), 1025)
        self.assertEqual(Learnset.objects.get(species_id=25).name, "pikachu")

    # Only moves learnable in Scarlet and Violet get saved.
    def test_scarlet_violet_only(self):
        self.assertEqual(sorted(Learnset.objects.get(species_id=25).moves), ["thunderbolt", "volt-tackle"])

    # A move learned two ways only shows up once.
    def test_no_duplicate_moves(self):
        self.assertEqual(sorted(Learnset.objects.get(species_id=445).moves), ["dragon-claw", "earthquake"])

    # A Pokémon with no Scarlet and Violet moves gets an empty learnset.
    def test_empty_learnset(self):
        self.assertEqual(Learnset.objects.get(species_id=1).moves, [])

    # Showdown first, then one PokeAPI request per Pokémon, 10 second timeout.
    def test_api_calls(self):
        self.assertEqual(len(self.requests_made), 1027)
        self.assertIn(("https://pokeapi.co/api/v2/pokemon/1/", 10), self.requests_made)

    # Running it again doesn't make duplicates.
    def test_run_twice(self):
        run_import("import_learnset", fake_pokemon, NO_SHOWDOWN)
        self.assertEqual(Learnset.objects.count(), 1025)

    # A Pokémon that isn't in Scarlet and Violet gets its Pokémon Champions moves.
    def test_champions_next(self):
        self.assertEqual(Learnset.objects.get(species_id=65).moves, ["psychic"])

    # Without SV or Champions it uses the newest game. Sword and Shield beats X and Y.
    def test_newest_main_game_next(self):
        self.assertEqual(Learnset.objects.get(species_id=598).moves, ["power-whip"])

    # Legends Arceus and Let's Go are skipped, since their moves don't work like the main games.
    def test_skips_legends_and_lets_go(self):
        self.assertEqual(Learnset.objects.get(species_id=19).moves, ["super-fang"])

    # Running it again updates a learnset that's out of date.
    def test_updates_old_learnset(self):
        Learnset.objects.filter(species_id=25).update(moves=["splash"])
        run_import("import_learnset", fake_pokemon, {"25": self.pikachu, **NO_SHOWDOWN})
        self.assertEqual(Learnset.objects.get(species_id=25).moves, ["thunderbolt", "volt-tackle"])


# Tests for the damage calculator page and the endpoint that fills in its dropdowns.
class CalcPageTests(TestCase):
    fixtures = ["pokedata"]

    # Loads the calc page with the given form values.
    def get(self, **values):
        return self.client.get(reverse("damage_calculator"), values)

    # With nothing picked, the page shows Garchomp's Earthquake on Snorlax.
    def test_default_matchup(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        result = response.context["result"]
        self.assertEqual((result["min_damage"], result["max_damage"]), (100, 118))
        self.assertContains(response, "Possible 2HKO")

    # The page gives the exact same result as calling calculate() directly.
    def test_matches_calculate(self):
        response = self.get(attacker_pokemon="machamp", move="close-combat", defender_pokemon="snorlax")
        self.assertEqual(response.context["result"], make_calc("machamp", "snorlax", "close-combat").calculate())

    # EVs and natures from the form go into the builds.
    def test_evs_and_nature(self):
        response = self.get(attacker_pokemon="garchomp", move="earthquake", defender_pokemon="heatran", attacker_ev_hp=4, attacker_ev_atk=252, attacker_ev_spe=252, attacker_nature="jolly", defender_ev_hp=4)
        result = response.context["result"]
        self.assertEqual((result["min_damage"], result["max_damage"]), (328, 388))

    # Stat stages and crits from the form.
    def test_boosts_and_crit(self):
        response = self.get(attacker_pokemon="machamp", move="close-combat", defender_pokemon="snorlax", attacker_boost_atk=2, critical_hit="on")
        result = response.context["result"]
        self.assertEqual((result["min_damage"], result["max_damage"]), (716, 846))

    # Weather, screens, abilities and items from the form.
    def test_field_abilities_and_items(self):
        sun = self.get(attacker_pokemon="charizard", move="flamethrower", defender_pokemon="venusaur", weather="sun").context["result"]
        self.assertEqual((sun["min_damage"], sun["max_damage"]), (168, 198))
        reflect = self.get(attacker_pokemon="machamp", move="close-combat", defender_pokemon="snorlax", reflect="on").context["result"]
        self.assertEqual((reflect["min_damage"], reflect["max_damage"]), (120, 142))
        band = self.get(attacker_pokemon="azumarill", move="aqua-tail", defender_pokemon="snorlax", attacker_ability="huge-power", attacker_item="choice-band").context["result"]
        self.assertEqual((band["min_damage"], band["max_damage"]), (126, 148))

    # HP % sets the defender's HP, so Earthquake can now OHKO.
    def test_hp_percent(self):
        result = self.get(defender_hp_percent=50).context["result"]
        self.assertEqual(result["defender_hp"], 117)
        self.assertEqual(result["ko_chance"], "12.5% chance to OHKO")

    # The summary reads like Smogon's.
    def test_description(self):
        band = self.get(attacker_pokemon="garchomp", move="earthquake", defender_pokemon="heatran", attacker_ev_atk=252, attacker_nature="adamant", attacker_item="choice-band", defender_ev_hp=4)
        self.assertEqual(band.context["description"], "252+ Atk Choice Band Garchomp Earthquake vs. 4 HP / 0 Def Heatran: 540-636 (323.3 - 380.8%) -- Guaranteed OHKO")
        sun = self.get(attacker_pokemon="charizard", move="flamethrower", defender_pokemon="venusaur", weather="sun", critical_hit="on", attacker_boost_spa=1, attacker_level=30)
        self.assertEqual(sun.context["description"], "+1 0 SpA Lvl 30 Charizard Flamethrower vs. 0 HP / 0 SpD Venusaur in Sun on a critical hit: 146-174 (94.1 - 112.2%) -- 68.8% chance to OHKO")

    # Reset opens a blank calc with a note instead of errors.
    def test_blank_calc(self):
        response = self.get(empty=1)
        self.assertIsNone(response.context["result"])
        self.assertEqual(response.context["form"].error_list(), [])
        self.assertEqual((response.context["form"]["attacker_pokemon"].value(), response.context["form"]["defender_pokemon"].value()), (None, None))
        self.assertContains(response, "Pick an attacker, a defender and a move to see the damage.")
        self.assertNotContains(response, "is required")

    # A half-filled calc asks for what's missing and still loads moves.
    def test_half_filled_calc(self):
        response = self.client.get(reverse("damage_calculator"), {"empty": 1, "attacker_pokemon": "garchomp", "defender_pokemon": "", "move": ""})
        self.assertEqual(response.context["form"].error_list(), [])
        self.assertContains(response, "Pick an attacker, a defender and a move to see the damage.")
        self.assertIn(("earthquake", "Earthquake"), response.context["moves"])

    # Pokémon, moves and items that don't exist show an error instead of a result.
    def test_bad_names(self):
        for values in ({"attacker_pokemon": "notamon"}, {"move": "growl"}, {"attacker_item": "banana"}):
            response = self.get(**values)
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(response.context["result"])
            self.assertTrue(response.context["form"].error_list())

    # Bad EVs, levels and abilities show errors.
    def test_bad_builds(self):
        self.assertIn("Attacker Spe EVs: Ensure this value is less than or equal to 252.", self.get(attacker_ev_spe=300).context["form"].error_list())
        self.assertIn("Attacker: EVs can't add up to more than 510.", self.get(attacker_ev_hp=252, attacker_ev_atk=252, attacker_ev_spe=252).context["form"].error_list())
        self.assertIn("Attacker level: Ensure this value is less than or equal to 50.", self.get(attacker_level=60).context["form"].error_list())
        self.assertIn("Attacker ability: Garchomp can't have Levitate.", self.get(attacker_ability="levitate").context["form"].error_list())

    # The options endpoint gives abilities and damaging moves only.
    def test_pokemon_options(self):
        data = self.client.get(reverse("pokemon_options", args=["garchomp"])).json()
        self.assertEqual([ability["name"] for ability in data["abilities"]], ["sand-veil", "rough-skin"])
        moves = [move["name"] for move in data["moves"]]
        self.assertIn("earthquake", moves)
        self.assertNotIn("swords-dance", moves)
        self.assertEqual(moves, sorted(moves))

    # The options endpoint 404s for a Pokémon that doesn't exist.
    def test_pokemon_options_unknown(self):
        self.assertEqual(self.client.get(reverse("pokemon_options", args=["notamon"])).status_code, 404)

    # The nav bar links to the calc page.
    def test_nav_link(self):
        self.assertContains(self.client.get(reverse("home")), f'href="{reverse("damage_calculator")}"')


# Tests for the home page and the nav bar.
class HomePageTests(TestCase):
    fixtures = ["pokedata"]

    # The home page shows how many Pokémon, moves and held items there are.
    def test_counts(self):
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.context["species_count"], response.context["moves_count"], response.context["items_count"]), ("1,025", "919", "310"))

    # The home page links to the damage calculator and the Pokédex.
    def test_links(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, f'href="{reverse("damage_calculator")}"')
        self.assertContains(response, f'href="{reverse("pokemon_table")}"')

        # The home page and nav bar link to the team builder.
    def test_team_builder_link(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, f'href="{reverse("team_builder")}"', count=2)
        self.assertNotContains(response, "Coming soon")


# Every page has its Reset button in the same spot.
class ResetButtonTests(TestCase):
    fixtures = ["pokedata"]

    # Each page's Reset link, inside the header tools, opens the page blank.
    def test_reset_buttons(self):
        pages = {"damage_calculator": "?empty=1", "doubles_calculator": "?empty=1", "team_builder": "?empty=1"}
        for page, query in pages.items():
            with self.subTest(page=page):
                html = self.client.get(reverse(page)).content.decode()
                tools = html[html.index('<div class="page-tools">'):]
                tools = tools[:tools.index("</div>")]
                self.assertIn(f'<a class="btn btn-secondary" href="{reverse(page)}{query}">Reset</a>', tools)
                self.assertEqual(html.count(">Reset</a>"), 1)


class HealthCheckTests(TestCase):
    # The health check works even with an unknown Host, like Lightsail's.
    def test_health_check_any_host(self):
        response = self.client.get("/health/", HTTP_HOST="10.0.0.5")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"ok")

    # Every other page still turns away hosts that aren't in ALLOWED_HOSTS.
    def test_other_pages_check_host(self):
        response = self.client.get("/", HTTP_HOST="10.0.0.5")
        self.assertEqual(response.status_code, 400)


class AdminSiteTests(TestCase):
    # Reloads the URLs, since urls.py only checks DEBUG when it's first loaded.
    def reload_urls(self):
        importlib.reload(config.urls)
        clear_url_caches()

    # The admin site is turned off when DEBUG is off, like on the live site.
    def test_admin_off_without_debug(self):
        response = self.client.get("/admin/")
        self.assertEqual(response.status_code, 404)

    # The admin site is on when DEBUG is on, like when running it locally.
    def test_admin_on_with_debug(self):
        self.addCleanup(self.reload_urls)
        with self.settings(DEBUG=True):
            self.reload_urls()
            response = self.client.get("/admin/login/")
        self.assertEqual(response.status_code, 200)


class NameFormatTests(TestCase):
    fixtures = ["pokedata"]

    # pretty turns database names into names people read, and slug turns them back.
    def test_pretty_and_slug(self):
        self.assertEqual(pretty("choice-scarf"), "Choice Scarf")
        self.assertEqual(slug("  Choice Scarf "), "choice-scarf")
        self.assertEqual((pretty(""), slug(None)), ("", ""))

    # Every name the page shows turns back into the same database name.
    def test_every_name_round_trips(self):
        names = list(Species.objects.values_list("name", flat=True)) + list(Moves.objects.values_list("name", flat=True)) + ITEMS
        self.assertEqual([name for name in names if slug(pretty(name)) != name], [])

    # The calc page shows readable names in its boxes and name lists.
    def test_calc_shows_readable_names(self):
        response = self.client.get(reverse("damage_calculator"), {"attacker_item": "choice-band"})
        self.assertContains(response, 'value="Garchomp"')
        self.assertContains(response, 'value="Choice Band"')
        self.assertContains(response, '<option value="Iron Valiant">')
        self.assertNotContains(response, '<option value="iron-valiant">')

    # The calc gives the same result with readable names and database names.
    def test_calc_takes_readable_names(self):
        readable = self.client.get(reverse("damage_calculator"), {"attacker_pokemon": "Garchomp", "attacker_item": "Choice Band", "defender_pokemon": "Iron Valiant"})
        database = self.client.get(reverse("damage_calculator"), {"attacker_pokemon": "garchomp", "attacker_item": "choice-band", "defender_pokemon": "iron-valiant"})
        self.assertIsNotNone(readable.context["result"])
        self.assertEqual(readable.context["result"], database.context["result"])

    # Calc errors show names the way they were typed.
    def test_calc_error_names(self):
        errors = self.client.get(reverse("damage_calculator"), {"attacker_pokemon": "Notamon", "defender_item": "Rare Candy"}).context["form"].error_list()
        self.assertIn("Attacker Pokémon: Notamon isn't a Pokémon.", errors)
        self.assertIn("Defender item: Rare Candy isn't an item the calc knows.", errors)

    # The team builder shows readable names in its boxes and name list.
    def test_team_shows_readable_names(self):
        response = self.client.get(reverse("team_builder"), {"pokemon_1": "iron-valiant"})
        self.assertContains(response, 'value="Iron Valiant"')
        self.assertContains(response, '<option value="Iron Valiant">')

    # The team builder takes names with spaces, like "Iron Valiant".
    def test_team_takes_readable_names(self):
        response = self.client.get(reverse("team_builder"), {"pokemon_1": "Iron Valiant"})
        self.assertEqual(response.context["slots"][0]["species"].name, "iron-valiant")

    # The Pokédex shows readable names but keeps the database name for its links.
    def test_pokedex_names(self):
        response = self.client.get(reverse("pokemon_table"))
        self.assertContains(response, '<div class="pokemon-name">Iron Valiant</div>')
        self.assertContains(response, 'data-name="iron-valiant"')

    # The moves page shows readable move names and categories.
    def test_moves_page_names(self):
        response = self.client.get(reverse("moves"))
        self.assertContains(response, '<td class="move-name">Close Combat</td>')
        self.assertContains(response, "<td>Physical</td>")
        self.assertNotContains(response, ">close-combat<")

    # Name boxes are marked so links use short database names.
    def test_name_boxes_marked_for_links(self):
        for page, boxes in (("damage_calculator", 4), ("team_builder", 12)):
            html = self.client.get(reverse(page), {"empty": 1}).content.decode()
            self.assertEqual(len(re.findall(r"<input[^>]*data-slug", html)), boxes)


class TeamBuilderTests(TestCase):
    fixtures = ["pokedata"]

    # Loads the team builder with the given slots filled in.
    def get(self, **slots):
        return self.client.get(reverse("team_builder"), slots)

    # The names in each slot, or None for empty slots.
    def team_names(self, response):
        return [slot["species"].name if slot["species"] else None for slot in response.context["slots"]]

    # One slot's real stats, like {"HP": 183, "Atk": 150, ...}.
    def stats(self, response, slot=1):
        return {row["label"]: row["stat"] for row in response.context["slots"][slot - 1]["rows"]}

    # One slot's errors.
    def errors(self, response, slot=1):
        return response.context["slots"][slot - 1]["errors"]

    # With nothing picked, the page shows six empty slots.
    def test_empty_team(self):
        response = self.get(empty=1)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.team_names(response), [None] * 6)
        self.assertContains(response, "0 / 6 Pokémon")
        self.assertContains(response, "Empty slot", count=6)

    # An empty link opens the 2016 Worlds final, with every set valid.
    def test_default_team(self):
        response = self.get()
        self.assertEqual(self.team_names(response), ["rayquaza", "kyogre", "gengar-mega", "hitmontop", "raichu", "bronzong"])
        self.assertEqual([slot["species"].name for slot in response.context["enemy_slots"]], ["gengar", "kyogre", "bronzong", "groudon", "manectric-mega", "talonflame"])
        self.assertTrue(all(not slot["errors"] for slot in response.context["slots"] + response.context["enemy_slots"]))
        self.assertContains(response, "6 / 6 Pokémon", count=2)
        self.assertNotContains(response, "Empty enemy slot")
        kyogre = response.context["slots"][1]
        self.assertEqual(kyogre["fields"]["item"].value(), "Blue Orb")
        self.assertEqual([move.value() for move in kyogre["moves"]], ["Origin Pulse", "Ice Beam", "Water Spout", "Protect"])

    # Any slot in the link turns the default team off.
    def test_link_skips_default_team(self):
        self.assertEqual(self.team_names(self.get(pokemon_1="garchomp")), ["garchomp", None, None, None, None, None])

    # Picked Pokémon show up in their slots.
    def test_picks_pokemon(self):
        response = self.get(pokemon_1="garchomp", pokemon_2="snorlax")
        self.assertEqual(self.team_names(response), ["garchomp", "snorlax", None, None, None, None])
        self.assertContains(response, "2 / 6 Pokémon")

    # A full team of six.
    def test_full_team(self):
        team = ["garchomp", "snorlax", "pikachu", "gengar", "dragonite", "tyranitar"]
        response = self.get(**{f"pokemon_{slot}": name for slot, name in enumerate(team, start=1)})
        self.assertEqual(self.team_names(response), team)
        self.assertContains(response, "6 / 6 Pokémon")
        self.assertNotContains(response, "Empty slot")

    # Slots can be left empty in between.
    def test_gaps(self):
        response = self.get(pokemon_3="pikachu", pokemon_6="gengar")
        self.assertEqual(self.team_names(response), [None, None, "pikachu", None, None, "gengar"])

    # Names work with any capitals and extra spaces.
    def test_name_cleanup(self):
        response = self.get(pokemon_1="  GarChomp ")
        self.assertEqual(self.team_names(response)[0], "garchomp")

    # The boxes keep the team, with names the way people read them.
    def test_keeps_typed_names(self):
        response = self.get(pokemon_1="garchomp")
        self.assertContains(response, 'value="Garchomp"')

    # A name that isn't a Pokémon shows an error, and the rest of the team still shows.
    def test_unknown_pokemon(self):
        response = self.get(pokemon_1="garchomp", pokemon_2="notamon")
        self.assertContains(response, "Notamon isn&#x27;t a Pokémon.")
        self.assertEqual(self.team_names(response)[:2], ["garchomp", None])
        self.assertContains(response, "1 / 6 Pokémon")

    # Like in real formats, the same Pokémon can't be on the team twice.
    def test_no_duplicates(self):
        response = self.get(pokemon_1="garchomp", pokemon_4="garchomp")
        self.assertContains(response, "Garchomp is already on your team.")
        self.assertEqual(self.team_names(response), ["garchomp", None, None, None, None, None])

    # Each Pokémon shows its types and base stats.
    def test_types_and_stats(self):
        response = self.get(pokemon_1="garchomp")
        self.assertContains(response, "type-badge type-dragon")
        self.assertContains(response, "type-badge type-ground")
        base = {row["label"]: row["base"] for row in response.context["slots"][0]["rows"]}
        self.assertEqual(base, {"HP": 108, "Atk": 130, "Def": 95, "SpA": 80, "SpD": 85, "Spe": 102})
        self.assertContains(response, "Base stat total: 600")

    # A team only has six slots, so anything past slot 6 is ignored.
    def test_only_six_slots(self):
        response = self.get(pokemon_7="pikachu")
        self.assertEqual(self.team_names(response), [None] * 6)
        self.assertContains(response, "0 / 6 Pokémon")

    # A new Pokémon starts at level 50, neutral, 31 IVs, 0 EVs, first ability.
    def test_default_set(self):
        response = self.get(pokemon_1="garchomp")
        self.assertEqual(self.stats(response), {"HP": 183, "Atk": 150, "Def": 115, "SpA": 100, "SpD": 105, "Spe": 122})
        self.assertEqual(response.context["slots"][0]["ability"], "sand-veil")
        self.assertEqual(self.errors(response), [])

    # EVs and nature change the real stats. Jolly raises Speed and lowers Sp. Atk.
    def test_evs_and_nature(self):
        response = self.get(pokemon_1="garchomp", nature_1="jolly", ev_hp_1=4, ev_atk_1=252, ev_spe_1=252)
        self.assertEqual(self.stats(response), {"HP": 184, "Atk": 182, "Def": 115, "SpA": 90, "SpD": 105, "Spe": 169})
        marks = {row["label"]: row["nature"] for row in response.context["slots"][0]["rows"]}
        self.assertEqual((marks["Spe"], marks["SpA"], marks["Atk"]), ("+", "-", ""))
        self.assertEqual(response.context["slots"][0]["ev_total"], 508)

    # IVs change the real stats too. 0 Speed IVs is common on slow Pokémon.
    def test_ivs(self):
        response = self.get(pokemon_1="garchomp", iv_spe_1=0)
        self.assertEqual(self.stats(response)["Spe"], 107)

    # Level changes the real stats.
    def test_level(self):
        response = self.get(pokemon_1="garchomp", level_1=1)
        self.assertEqual(self.stats(response)["HP"], 13)

    # Any of the Pokémon's abilities can be picked.
    def test_pick_ability(self):
        response = self.get(pokemon_1="garchomp", ability_1="rough-skin")
        self.assertEqual(response.context["slots"][0]["ability"], "rough-skin")
        self.assertEqual(self.errors(response), [])

    # An ability the Pokémon can't have shows an error.
    def test_wrong_ability(self):
        response = self.get(pokemon_1="garchomp", ability_1="levitate")
        self.assertEqual(self.errors(response), ["Ability: Garchomp can't have Levitate."])

    # Items work with spaces and capitals, like "Choice Scarf".
    def test_item(self):
        response = self.get(pokemon_1="garchomp", item_1="Choice Scarf")
        self.assertEqual(self.errors(response), [])
        self.assertContains(response, 'value="Choice Scarf"')

    # An item the calc doesn't know shows an error.
    def test_unknown_item(self):
        response = self.get(pokemon_1="garchomp", item_1="rare-candy")
        self.assertEqual(self.errors(response), ["Item: Rare Candy isn't an item the calc knows."])

    # Four moves the Pokémon can learn, including status moves like Swords Dance.
    def test_moves(self):
        response = self.get(pokemon_1="garchomp", move1_1="earthquake", move2_1="dragon-claw", move3_1="Swords Dance", move4_1="stone-edge")
        self.assertEqual(self.errors(response), [])
        self.assertEqual([move.value() for move in response.context["slots"][0]["moves"]], ["Earthquake", "Dragon Claw", "Swords Dance", "Stone Edge"])

    # Each Pokémon's move list only has moves it can learn.
    def test_move_options(self):
        response = self.get(pokemon_1="garchomp")
        options = response.context["slots"][0]["move_options"]
        self.assertIn("Earthquake", options)
        self.assertIn("Swords Dance", options)
        self.assertNotIn("Thunderbolt", options)

    # A Pokémon with no learnset can't pick any move.
    def test_moves_without_learnset(self):
        Learnset.objects.filter(species_id=445).delete()
        response = self.get(pokemon_1="garchomp", move1_1="thunderbolt")
        self.assertEqual(response.context["slots"][0]["move_options"], [])
        self.assertEqual(self.errors(response), ["Move 1: Garchomp can't learn Thunderbolt."])

    # A move the Pokémon can't learn shows an error.
    def test_unlearnable_move(self):
        response = self.get(pokemon_1="garchomp", move1_1="thunderbolt")
        self.assertEqual(self.errors(response), ["Move 1: Garchomp can't learn Thunderbolt."])

    # A Pokémon can't know the same move twice.
    def test_duplicate_move(self):
        response = self.get(pokemon_1="garchomp", move1_1="earthquake", move3_1="earthquake")
        self.assertEqual(self.errors(response), ["Move 3: Earthquake is already one of its moves."])

    # EVs can't go over 252 in one stat.
    def test_ev_limit(self):
        response = self.get(pokemon_1="garchomp", ev_atk_1=300)
        self.assertEqual(self.errors(response), ["Atk EVs: Ensure this value is less than or equal to 252."])

    # EVs can't add up to more than 510.
    def test_ev_total(self):
        response = self.get(pokemon_1="garchomp", ev_hp_1=252, ev_atk_1=252, ev_spe_1=252)
        self.assertEqual(self.errors(response), ["EVs can't add up to more than 510."])
        self.assertContains(response, 'class="over"')

    # IVs can't go over 31.
    def test_iv_limit(self):
        response = self.get(pokemon_1="garchomp", iv_hp_1=32)
        self.assertEqual(self.errors(response), ["HP IVs: Ensure this value is less than or equal to 31."])

    # Level can't go over 50.
    def test_level_limit(self):
        response = self.get(pokemon_1="garchomp", level_1=51)
        self.assertEqual(self.errors(response), ["Level: Ensure this value is less than or equal to 50."])

    # Each slot has its own set, so one slot's errors don't show up in another.
    def test_sets_are_separate(self):
        response = self.get(pokemon_1="garchomp", nature_1="jolly", ev_spe_1=252, pokemon_2="snorlax", ev_hp_2=300)
        self.assertEqual(self.errors(response, 1), [])
        self.assertEqual(self.stats(response, 1)["Spe"], 169)
        self.assertEqual(self.errors(response, 2), ["HP EVs: Ensure this value is less than or equal to 252."])

    # The boxes keep the set from the link, so a shared team opens with everything filled in.
    def test_set_saved_in_link(self):
        response = self.get(pokemon_1="garchomp", item_1="choice-scarf", nature_1="jolly", ev_atk_1=252)
        self.assertContains(response, 'value="Choice Scarf"')
        self.assertContains(response, 'value="252"')
        self.assertContains(response, '<option value="jolly" selected>')

    # An empty slot ignores anything else set for it, so it doesn't show errors.
    def test_empty_slot_ignores_set(self):
        response = self.get(ev_atk_1=300)
        self.assertEqual(self.errors(response), [])
        self.assertContains(response, "Empty slot", count=6)


class EnemyTeamTests(TestCase):
    fixtures = ["pokedata"]

    # Loads the team builder with these slots. Enemy slots end in e1-e6.
    def get(self, **slots):
        return self.client.get(reverse("team_builder"), slots)

    # The names in each enemy slot, or None for empty slots.
    def enemy_names(self, response):
        return [slot["species"].name if slot["species"] else None for slot in response.context["enemy_slots"]]

    # The names in each of your slots, or None for empty slots.
    def team_names(self, response):
        return [slot["species"].name if slot["species"] else None for slot in response.context["slots"]]

    # One enemy slot's real stats, like {"HP": 183, "Atk": 150, ...}.
    def stats(self, response, slot=1):
        return {row["label"]: row["stat"] for row in response.context["enemy_slots"][slot - 1]["rows"]}

    # One enemy slot's errors.
    def errors(self, response, slot=1):
        return response.context["enemy_slots"][slot - 1]["errors"]

    # A blank page (Reset) shows six empty enemy slots.
    def test_empty_enemy_team(self):
        response = self.get(empty=1)
        self.assertEqual(self.enemy_names(response), [None] * 6)
        self.assertContains(response, "Empty enemy slot", count=6)
        self.assertEqual(response.context["enemy_count"], 0)

    # Picked enemies show up in their slots.
    def test_picks_enemies(self):
        response = self.get(pokemon_e1="heatran", pokemon_e2="rotom")
        self.assertEqual(self.enemy_names(response), ["heatran", "rotom", None, None, None, None])
        self.assertEqual(response.context["enemy_count"], 2)

    # A full enemy team of six.
    def test_full_enemy_team(self):
        team = ["heatran", "rotom", "corviknight", "toxapex", "landorus-incarnate", "amoonguss"]
        response = self.get(**{f"pokemon_e{slot}": name for slot, name in enumerate(team, start=1)})
        self.assertEqual(self.enemy_names(response), team)
        self.assertNotContains(response, "Empty enemy slot")
        self.assertContains(response, "6 / 6 Pokémon")

    # Enemy slots can be left empty in between.
    def test_enemy_gaps(self):
        response = self.get(pokemon_e2="pikachu", pokemon_e5="gengar")
        self.assertEqual(self.enemy_names(response), [None, "pikachu", None, None, "gengar", None])

    # Enemy names work with any capitals and extra spaces.
    def test_enemy_name_cleanup(self):
        response = self.get(pokemon_e1="  GarChomp ")
        self.assertEqual(self.enemy_names(response)[0], "garchomp")

    # Enemy boxes show names the way people read them.
    def test_enemy_readable_names(self):
        response = self.get(pokemon_e1="iron-valiant", item_e1="choice-specs", move1_e1="moonblast")
        for name in ("Iron Valiant", "Choice Specs", "Moonblast"):
            self.assertContains(response, f'value="{name}"')

    # A name that isn't a Pokémon shows an error in that enemy slot.
    def test_enemy_unknown_pokemon(self):
        response = self.get(pokemon_e1="heatran", pokemon_e2="notamon")
        self.assertEqual(self.errors(response, 2), ["Notamon isn't a Pokémon."])
        self.assertEqual(self.enemy_names(response)[:2], ["heatran", None])

    # Like your team, the enemy team can't have the same Pokémon twice.
    def test_enemy_no_duplicates(self):
        response = self.get(pokemon_e1="heatran", pokemon_e3="heatran")
        self.assertEqual(self.errors(response, 3), ["Heatran is already on the enemy team."])
        self.assertEqual(self.enemy_names(response), ["heatran", None, None, None, None, None])

    # The enemy team can have Pokémon that are also on your team, like in a mirror match.
    def test_enemy_can_share_with_your_team(self):
        response = self.get(pokemon_1="garchomp", pokemon_e1="garchomp")
        self.assertEqual(self.team_names(response)[0], "garchomp")
        self.assertEqual(self.enemy_names(response)[0], "garchomp")
        self.assertEqual(self.errors(response), [])

    # Your picks stay on your team and enemy picks stay on theirs.
    def test_teams_are_separate(self):
        response = self.get(pokemon_1="garchomp", pokemon_e2="heatran")
        self.assertEqual(self.team_names(response), ["garchomp", None, None, None, None, None])
        self.assertEqual(self.enemy_names(response), [None, "heatran", None, None, None, None])
        self.assertEqual((response.context["team_count"], response.context["enemy_count"]), (1, 1))

    # The enemy team only has six slots, so anything past e6 is ignored.
    def test_enemy_only_six_slots(self):
        response = self.get(pokemon_e7="pikachu")
        self.assertEqual(self.enemy_names(response), [None] * 6)

    # Each enemy shows its types and base stats.
    def test_enemy_types_and_stats(self):
        response = self.get(pokemon_e1="garchomp")
        self.assertContains(response, "type-badge type-dragon")
        base = {row["label"]: row["base"] for row in response.context["enemy_slots"][0]["rows"]}
        self.assertEqual(base, {"HP": 108, "Atk": 130, "Def": 95, "SpA": 80, "SpD": 85, "Spe": 102})

    # A new enemy starts at level 50 with a neutral nature, 31 IVs, 0 EVs and its first ability.
    def test_enemy_default_set(self):
        response = self.get(pokemon_e1="garchomp")
        self.assertEqual(self.stats(response), {"HP": 183, "Atk": 150, "Def": 115, "SpA": 100, "SpD": 105, "Spe": 122})
        self.assertEqual(response.context["enemy_slots"][0]["ability"], "sand-veil")

    # EVs and nature change an enemy's real stats. Jolly raises Speed and lowers Sp. Atk.
    def test_enemy_evs_and_nature(self):
        response = self.get(pokemon_e1="garchomp", nature_e1="jolly", ev_hp_e1=4, ev_atk_e1=252, ev_spe_e1=252)
        self.assertEqual(self.stats(response), {"HP": 184, "Atk": 182, "Def": 115, "SpA": 90, "SpD": 105, "Spe": 169})
        self.assertEqual(response.context["enemy_slots"][0]["ev_total"], 508)

    # IVs change an enemy's real stats.
    def test_enemy_ivs(self):
        response = self.get(pokemon_e1="garchomp", iv_spe_e1=0)
        self.assertEqual(self.stats(response)["Spe"], 107)

    # Level changes an enemy's real stats.
    def test_enemy_level(self):
        response = self.get(pokemon_e1="garchomp", level_e1=1)
        self.assertEqual(self.stats(response)["HP"], 13)

    # Any of the enemy's abilities can be picked.
    def test_enemy_pick_ability(self):
        response = self.get(pokemon_e1="bronzong", ability_e1="heatproof")
        self.assertEqual(response.context["enemy_slots"][0]["ability"], "heatproof")
        self.assertEqual(self.errors(response), [])

    # An ability the enemy can't have shows an error.
    def test_enemy_wrong_ability(self):
        response = self.get(pokemon_e1="garchomp", ability_e1="levitate")
        self.assertEqual(self.errors(response), ["Ability: Garchomp can't have Levitate."])

    # Enemy items work with spaces and capitals, like "Choice Scarf".
    def test_enemy_item(self):
        response = self.get(pokemon_e1="garchomp", item_e1="Choice Scarf")
        self.assertEqual(self.errors(response), [])

    # An item the calc doesn't know shows an error.
    def test_enemy_unknown_item(self):
        response = self.get(pokemon_e1="garchomp", item_e1="rare-candy")
        self.assertEqual(self.errors(response), ["Item: Rare Candy isn't an item the calc knows."])

    # Four moves the enemy can learn, including status moves.
    def test_enemy_moves(self):
        response = self.get(pokemon_e1="heatran", move1_e1="magma-storm", move2_e1="Earth Power", move3_e1="flash-cannon", move4_e1="stealth-rock")
        self.assertEqual(self.errors(response), [])
        self.assertEqual([move.value() for move in response.context["enemy_slots"][0]["moves"]], ["Magma Storm", "Earth Power", "Flash Cannon", "Stealth Rock"])

    # Each enemy's move list only has moves it can learn.
    def test_enemy_move_options(self):
        options = self.get(pokemon_e1="heatran").context["enemy_slots"][0]["move_options"]
        self.assertIn("Magma Storm", options)
        self.assertNotIn("Thunderbolt", options)

    # A move the enemy can't learn shows an error.
    def test_enemy_unlearnable_move(self):
        response = self.get(pokemon_e1="heatran", move1_e1="thunderbolt")
        self.assertEqual(self.errors(response), ["Move 1: Heatran can't learn Thunderbolt."])

    # An enemy can't know the same move twice.
    def test_enemy_duplicate_move(self):
        response = self.get(pokemon_e1="heatran", move1_e1="magma-storm", move2_e1="magma-storm")
        self.assertEqual(self.errors(response), ["Move 2: Magma Storm is already one of its moves."])

    # Enemy EVs can't go over 252 in one stat.
    def test_enemy_ev_limit(self):
        response = self.get(pokemon_e1="heatran", ev_spa_e1=300)
        self.assertEqual(self.errors(response), ["SpA EVs: Ensure this value is less than or equal to 252."])

    # Enemy EVs can't add up to more than 510.
    def test_enemy_ev_total(self):
        response = self.get(pokemon_e1="heatran", ev_hp_e1=252, ev_spa_e1=252, ev_spe_e1=252)
        self.assertEqual(self.errors(response), ["EVs can't add up to more than 510."])

    # Enemy IVs can't go over 31, and level can't go over 50.
    def test_enemy_iv_and_level_limits(self):
        response = self.get(pokemon_e1="heatran", iv_hp_e1=32, level_e1=51)
        self.assertEqual(sorted(self.errors(response)), ["HP IVs: Ensure this value is less than or equal to 31.", "Level: Ensure this value is less than or equal to 50."])

    # An enemy's error only shows in that enemy slot, not in your slot with the same number.
    def test_enemy_errors_stay_in_their_slot(self):
        response = self.get(pokemon_1="garchomp", pokemon_e1="heatran", ev_spa_e1=300)
        self.assertEqual(response.context["slots"][0]["errors"], [])
        self.assertEqual(self.errors(response), ["SpA EVs: Ensure this value is less than or equal to 252."])

    # Shared links open with both teams filled in.
    def test_enemy_set_saved_in_link(self):
        response = self.get(pokemon_1="garchomp", pokemon_e1="heatran", item_e1="leftovers", nature_e1="modest", ev_spa_e1=252)
        self.assertEqual(self.team_names(response)[0], "garchomp")
        self.assertContains(response, 'value="Leftovers"')
        self.assertContains(response, 'value="252"')
        self.assertContains(response, '<option value="modest" selected>')

    # Each team's Clear button keeps the other team.
    def test_clear_buttons_keep_the_other_team(self):
        response = self.get(pokemon_1="garchomp", ev_atk_1=252, pokemon_e1="heatran", ev_spa_e1=252)
        self.assertEqual(response.context["clear_team_link"], reverse("team_builder") + "?pokemon_e1=heatran&ev_spa_e1=252")
        self.assertEqual(response.context["clear_enemy_link"], reverse("team_builder") + "?pokemon_1=garchomp&ev_atk_1=252")

    # Clearing the last team gives a blank page, otherwise Clear keeps the other team.
    def test_clear_last_team(self):
        self.assertEqual(self.get(pokemon_1="garchomp").context["clear_team_link"], reverse("team_builder") + "?empty=1")
        default = self.get()
        self.assertIn("pokemon_e1=gengar", default.context["clear_team_link"])
        self.assertNotIn("pokemon_1=", default.context["clear_team_link"])
        self.assertIn("pokemon_1=rayquaza", default.context["clear_enemy_link"])
        self.assertNotIn("pokemon_e1=", default.context["clear_enemy_link"])


class MatchupGridTests(TestCase):
    fixtures = ["pokedata"]

    # Your Garchomp and Gengar against an enemy Heatran and Rotom, used by most of these tests.
    TEAMS = {"pokemon_1": "garchomp", "move1_1": "dragon-claw", "move2_1": "earthquake", "item_1": "choice-band", "nature_1": "adamant", "ev_atk_1": 252,
             "pokemon_2": "gengar", "move1_2": "shadow-ball", "move2_2": "sludge-bomb",
             "pokemon_e1": "heatran", "move1_e1": "magma-storm", "move2_e1": "earth-power", "ev_hp_e1": 252,
             "pokemon_e2": "rotom", "move1_e2": "thunderbolt"}

    # Loads the matchup grid for the given slots.
    def get(self, **slots):
        return self.client.get(reverse("team_matchups"), slots)

    # The grid's rows, one for each of your Pokémon.
    def rows(self, response):
        return response.context["rows"]

    # One square of the grid: your Pokémon in row, against the enemy in column.
    def cell(self, response, row, column):
        return response.context["rows"][row]["cells"][column]

    # Opens a hit's link on the damage calculator page and returns that calc's result.
    def calc_page_result(self, hit):
        return self.client.get(hit["link"]).context["result"]

    # The team builder page has a spot for the grid, which loads it from its own URL.
    def test_page_loads_grid_separately(self):
        response = self.client.get(reverse("team_builder"))
        self.assertContains(response, 'id="matchups"')
        self.assertContains(response, f'data-url="{reverse("team_matchups")}"')

    # The grid is just the grid, not a whole page with the nav bar.
    def test_grid_is_a_fragment(self):
        response = self.get(**self.TEAMS)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "<nav>")
        self.assertContains(response, '<table class="matchup-grid">')

    # With no Pokémon picked, the grid says to pick both teams.
    def test_no_teams(self):
        response = self.get(empty=1)
        self.assertContains(response, "Pick Pokémon for both teams to see the matchups.")

    # The default teams fill a 6 by 6 grid. Groudon is slower, so extreme sun stays and Kyogre's best hit is Ice Beam.
    def test_default_team_grid(self):
        response = self.get()
        rows = response.context["rows"]
        self.assertEqual((len(rows), len(response.context["enemies"])), (6, 6))
        self.assertEqual(rows[1]["cells"][3]["yours"]["move"], "Ice Beam")

    # With only your team, the grid asks for enemies.
    def test_only_your_team(self):
        response = self.get(pokemon_1="garchomp")
        self.assertContains(response, "Add Pokémon to the enemy team to see how your team does against them.")

    # With only the enemy team, the grid asks for your team.
    def test_only_enemy_team(self):
        response = self.get(pokemon_e1="heatran")
        self.assertContains(response, "Add Pokémon to your team to see how they do against the enemy team.")

    # There's a row for each of your Pokémon and a column for each enemy.
    def test_grid_size(self):
        response = self.get(pokemon_1="garchomp", pokemon_2="gengar", pokemon_e1="heatran", pokemon_e2="rotom", pokemon_e3="toxapex")
        self.assertEqual(len(self.rows(response)), 2)
        self.assertEqual([len(row["cells"]) for row in self.rows(response)], [3, 3])

    # Rows and columns go in slot order and skip empty slots.
    def test_slot_order(self):
        response = self.get(pokemon_2="gengar", pokemon_5="garchomp", pokemon_e3="rotom", pokemon_e1="heatran")
        self.assertEqual([row["slot"] for row in self.rows(response)], ["2", "5"])
        self.assertEqual([enemy["slot"] for enemy in response.context["enemies"]], ["e1", "e3"])

    # Your best hit is your strongest move. Earthquake beats Dragon Claw on Heatran.
    def test_your_best_hit(self):
        yours = self.cell(self.get(**self.TEAMS), 0, 0)["yours"]
        self.assertEqual((yours["move"], yours["result"]["ko_chance"]), ("Earthquake", "Guaranteed OHKO"))

    # The enemy's best hit uses its own moves. Earth Power hits Gengar harder than Magma Storm.
    def test_their_best_hit(self):
        theirs = self.cell(self.get(**self.TEAMS), 1, 0)["theirs"]
        self.assertEqual((theirs["move"], theirs["result"]["ko_chance"]), ("Earth Power", "Guaranteed 2HKO"))

    # Rotom's Levitate stops Earthquake, so Dragon Claw wins.
    def test_each_square_is_its_own_matchup(self):
        response = self.get(**self.TEAMS)
        self.assertEqual(self.cell(response, 0, 0)["yours"]["move"], "Earthquake")
        self.assertEqual(self.cell(response, 0, 1)["yours"]["move"], "Dragon Claw")

    # A move that can't hurt never wins. Gengar's best on Heatran is Shadow Ball.
    def test_immune_move_loses(self):
        self.assertEqual(self.cell(self.get(**self.TEAMS), 1, 0)["yours"]["move"], "Shadow Ball")

    # If every move does nothing, the hit says so. Rotom's Thunderbolt can't hurt Garchomp.
    def test_no_damage(self):
        theirs = self.cell(self.get(**self.TEAMS), 0, 1)["theirs"]
        self.assertEqual((theirs["move"], theirs["result"]["max_damage"], theirs["result"]["ko_chance"]), ("Thunderbolt", 0, "No damage"))

    # Every square matches the calc page, both ways, rain included.
    def test_every_square_matches_calc_page(self):
        weather = {"pokemon_1": "kyogre", "move1_1": "surf", "pokemon_e1": "incineroar", "move1_e1": "flare-blitz"}
        for row in self.rows(self.get(**self.TEAMS)) + self.rows(self.get(**weather)):
            for cell in row["cells"]:
                for hit in (cell["yours"], cell["theirs"]):
                    page = self.calc_page_result(hit)
                    self.assertEqual((page["min_damage"], page["max_damage"], page["ko_chance"]), (hit["result"]["min_damage"], hit["result"]["max_damage"], hit["result"]["ko_chance"]))

    # Your hit's link has your set as the attacker and the enemy's set as the defender.
    def test_your_link_has_both_sets(self):
        link = self.cell(self.get(**self.TEAMS), 0, 0)["yours"]["link"]
        for part in ("move=earthquake", "attacker_pokemon=garchomp", "attacker_item=choice-band", "attacker_nature=adamant", "attacker_ev_atk=252", "defender_pokemon=heatran", "defender_ev_hp=252"):
            self.assertIn(part, link)

    # The enemy's hit's link has the enemy as the attacker.
    def test_their_link_swaps_sides(self):
        link = self.cell(self.get(**self.TEAMS), 0, 0)["theirs"]["link"]
        for part in ("move=earth-power", "attacker_pokemon=heatran", "attacker_ev_hp=252", "defender_pokemon=garchomp", "defender_item=choice-band"):
            self.assertIn(part, link)

    # Links leave out values that are the defaults, so they stay short.
    def test_links_leave_out_defaults(self):
        link = self.cell(self.get(**self.TEAMS), 0, 0)["yours"]["link"]
        for part in ("_iv_", "_level", "defender_nature", "defender_item"):
            self.assertNotIn(part, link)

    # A Pokémon with no moves picked says so instead of showing a hit.
    def test_no_moves_picked(self):
        response = self.get(pokemon_1="garchomp", pokemon_e1="heatran", move1_e1="earth-power")
        self.assertIsNone(self.cell(response, 0, 0)["yours"])
        self.assertContains(response, "You: no damaging moves")

    # Status moves like Swords Dance don't count as hits.
    def test_status_moves_only(self):
        response = self.get(pokemon_1="garchomp", move1_1="swords-dance", pokemon_e1="heatran", move1_e1="stealth-rock")
        self.assertIsNone(self.cell(response, 0, 0)["yours"])
        self.assertContains(response, "It: no damaging moves")

    # The enemy's ability counts. Bronzong's Levitate stops Earthquake, but Heatproof doesn't.
    def test_enemy_ability_counts(self):
        levitate = self.cell(self.get(pokemon_1="garchomp", move1_1="earthquake", pokemon_e1="bronzong"), 0, 0)["yours"]
        heatproof = self.cell(self.get(pokemon_1="garchomp", move1_1="earthquake", pokemon_e1="bronzong", ability_e1="heatproof"), 0, 0)["yours"]
        self.assertEqual(levitate["result"]["max_damage"], 0)
        self.assertEqual(heatproof["result"]["max_damage"], 150)

    # Your item counts. Choice Band makes Garchomp's Earthquake hit harder.
    def test_your_item_counts(self):
        plain = self.cell(self.get(pokemon_1="garchomp", move1_1="earthquake", pokemon_e1="heatran"), 0, 0)["yours"]
        banded = self.cell(self.get(pokemon_1="garchomp", move1_1="earthquake", item_1="choice-band", pokemon_e1="heatran"), 0, 0)["yours"]
        self.assertGreater(banded["result"]["max_damage"], plain["result"]["max_damage"])

    # The enemy's item counts. Assault Vest makes Heatran take less from Shadow Ball.
    def test_enemy_item_counts(self):
        plain = self.cell(self.get(pokemon_1="gengar", move1_1="shadow-ball", pokemon_e1="heatran"), 0, 0)["yours"]
        vest = self.cell(self.get(pokemon_1="gengar", move1_1="shadow-ball", pokemon_e1="heatran", item_e1="assault-vest"), 0, 0)["yours"]
        self.assertLess(vest["result"]["max_damage"], plain["result"]["max_damage"])

    # Natures count. Adamant makes Garchomp's Earthquake hit harder than a neutral nature.
    def test_nature_counts(self):
        neutral = self.cell(self.get(pokemon_1="garchomp", move1_1="earthquake", pokemon_e1="tyranitar"), 0, 0)["yours"]
        adamant = self.cell(self.get(pokemon_1="garchomp", move1_1="earthquake", nature_1="adamant", pokemon_e1="tyranitar"), 0, 0)["yours"]
        self.assertGreater(adamant["result"]["max_damage"], neutral["result"]["max_damage"])

    # The enemy's EVs count. 252 HP EVs make Heatran take a smaller % of its HP.
    def test_enemy_evs_count(self):
        frail = self.cell(self.get(pokemon_1="gengar", move1_1="shadow-ball", pokemon_e1="heatran"), 0, 0)["yours"]
        bulky = self.cell(self.get(pokemon_1="gengar", move1_1="shadow-ball", pokemon_e1="heatran", ev_hp_e1=252), 0, 0)["yours"]
        self.assertLess(bulky["result"]["max_percent"], frail["result"]["max_percent"])

    # Levels count. A level 1 enemy takes a bigger % of its HP than a level 50 one.
    def test_level_counts(self):
        level_50 = self.cell(self.get(pokemon_1="gengar", move1_1="shadow-ball", pokemon_e1="heatran"), 0, 0)["yours"]
        level_1 = self.cell(self.get(pokemon_1="gengar", move1_1="shadow-ball", pokemon_e1="heatran", level_e1=1), 0, 0)["yours"]
        self.assertGreater(level_1["result"]["max_percent"], level_50["result"]["max_percent"])

    # Hits that can KO get colored: one-hit KOs as ko-1 and two-hit KOs as ko-2.
    def test_ko_colors(self):
        response = self.get(**self.TEAMS)
        self.assertEqual(self.cell(response, 0, 0)["yours"]["ko"], "ko-1")
        self.assertEqual(self.cell(response, 1, 0)["theirs"]["ko"], "ko-2")
        self.assertContains(response, 'class="hit yours ko-1"')
        self.assertContains(response, 'class="hit theirs ko-2"')

    # The same Pokémon can be on both teams.
    def test_mirror_match(self):
        response = self.get(pokemon_1="garchomp", move1_1="earthquake", pokemon_e1="garchomp", move1_e1="earthquake")
        cell = self.cell(response, 0, 0)
        self.assertEqual((cell["yours"]["move"], cell["theirs"]["move"]), ("Earthquake", "Earthquake"))

    # One of your Pokémon with a mistake in its set is left out of the grid until it's fixed.
    def test_your_errors_left_out(self):
        response = self.get(pokemon_1="garchomp", pokemon_2="gengar", ev_hp_2=300, pokemon_e1="heatran")
        self.assertEqual([row["slot"] for row in self.rows(response)], ["1"])

    # An enemy with a mistake in its set is left out of the grid until it's fixed.
    def test_enemy_errors_left_out(self):
        response = self.get(pokemon_1="garchomp", pokemon_e1="heatran", move1_e1="thunderbolt", pokemon_e2="rotom")
        self.assertEqual([enemy["slot"] for enemy in response.context["enemies"]], ["e2"])

    # The grid shows readable names.
    def test_readable_names(self):
        response = self.get(pokemon_1="iron-valiant", pokemon_e1="landorus-incarnate")
        self.assertContains(response, "<span>Iron Valiant</span>")
        self.assertContains(response, "<span>Landorus Incarnate</span>")

    # Two full teams, each Pokémon with four moves, give a full 6 by 6 grid.
    def test_full_teams(self):
        team = {"garchomp": ["earthquake", "dragon-claw", "stone-edge", "fire-fang"], "tyranitar": ["stone-edge", "crunch", "earthquake", "dragon-dance"],
                "gengar": ["shadow-ball", "sludge-bomb", "focus-blast", "thunderbolt"], "dragonite": ["outrage", "extreme-speed", "earthquake", "dragon-dance"],
                "snorlax": ["body-slam", "crunch", "earthquake", "curse"], "pikachu": ["thunderbolt", "iron-tail", "quick-attack", "volt-switch"]}
        slots = {}
        for number, (name, moves) in enumerate(team.items(), start=1):
            for prefix in ("", "e"):
                slots[f"pokemon_{prefix}{number}"] = name
                slots.update({f"move{move}_{prefix}{number}": move_name for move, move_name in enumerate(moves, start=1)})
        rows = self.rows(self.get(**slots))
        self.assertEqual([len(row["cells"]) for row in rows], [6] * 6)
        self.assertTrue(all(cell["yours"] and cell["theirs"] for row in rows for cell in row["cells"]))


class DoublesEngineTests(TestCase):
    fixtures = ["pokedata"]

    # The dmg rolls for a calc in doubles, with the doubles options passed to calculate().
    def rolls(self, attacker, defender, move, attacker_build=None, defender_build=None, attacker_ability=None, defender_ability=None, attacker_item=None, weather=None, **options):
        calc = make_calc(attacker, defender, move, attacker_ability=attacker_ability, defender_ability=defender_ability, attacker_item=attacker_item, weather=weather,
                         attacker_build=attacker_build, defender_build=defender_build)
        return calc.calculate(doubles=True, **options)["rolls"]

    # Jolly 252 Atk Garchomp's Earthquake on 252 HP Calm Heatran, used by a few tests.
    def earthquake(self, **options):
        return self.rolls("garchomp", "heatran", "earthquake", {"nature": "jolly", "evs": {"attack": 252, "speed": 252}}, {"nature": "calm", "evs": {"hp": 252}}, "rough-skin", "flash-fire", **options)

    # Garchomp's Dragon Claw on Dragonite. Inner Focus keeps Multiscale out of it.
    def dragon_claw(self, **options):
        return self.rolls("garchomp", "dragonite", "dragon-claw", {"nature": "adamant", "evs": {"attack": 252}}, {"evs": {"hp": 252}}, "rough-skin", "inner-focus", **options)

    # Modest 252 SpA Gengar's Shadow Ball on Alakazam.
    def shadow_ball(self, **options):
        return self.rolls("gengar", "alakazam", "shadow-ball", {"nature": "modest", "evs": {"special-attack": 252}}, None, "cursed-body", "synchronize", **options)

    # Spread moves do 75% to each target. Matches Smogon's calc.
    def test_spread_move(self):
        self.assertEqual(self.earthquake(spread=True), [244, 252, 252, 256, 256, 264, 264, 268, 268, 276, 276, 280, 280, 288, 288, 292])

    # Helping Hand boosts the move by 50%. Matches Smogon's calc.
    def test_helping_hand(self):
        self.assertEqual(self.dragon_claw(helping_hand=True), [236, 236, 240, 242, 246, 248, 252, 254, 258, 260, 264, 266, 270, 272, 276, 278])

    # An ally's Battery boosts special moves by 30%. Matches Smogon's calc.
    def test_battery_boosts_special_moves(self):
        self.assertEqual(self.shadow_ball(attacker_ally_ability="battery"), [204, 206, 210, 212, 216, 216, 218, 222, 224, 228, 228, 230, 234, 236, 240, 242])

    # Battery doesn't boost physical moves.
    def test_battery_skips_physical_moves(self):
        self.assertEqual(self.dragon_claw(attacker_ally_ability="battery"), self.dragon_claw())

    # An ally's Power Spot boosts every move by 30%. Matches Smogon's calc.
    def test_power_spot(self):
        rolls = self.rolls("garchomp", "garchomp", "dragon-claw", {"nature": "adamant", "evs": {"attack": 252}}, {"evs": {"hp": 252}}, "rough-skin", "rough-skin", attacker_ally_ability="power-spot")
        self.assertEqual(rolls, [204, 206, 210, 212, 216, 216, 218, 222, 224, 228, 228, 230, 234, 236, 240, 242])

    # Ally Steely Spirit boosts Steel moves 1.5x and nothing else, like Smogon's calc.
    def test_steely_spirit(self):
        def scizor(move, ally=None):
            return self.rolls("scizor", "tyranitar", move, {"nature": "adamant", "evs": {"attack": 252}}, {"evs": {"hp": 252}}, "technician", "sand-stream", attacker_ally_ability=ally)
        self.assertEqual(scizor("bullet-punch", "steely-spirit"), [156, 158, 158, 162, 164, 164, 168, 170, 170, 174, 174, 176, 180, 180, 182, 186])
        self.assertEqual(scizor("bug-bite", "steely-spirit"), scizor("bug-bite"))

    # An ally's Flower Gift boosts Attack by 50% in sun. Matches Smogon's calc.
    def test_flower_gift_boosts_attack_in_sun(self):
        rolls = self.rolls("garchomp", "heatran", "earthquake", {"nature": "adamant", "evs": {"attack": 252}}, {"evs": {"hp": 252}}, "rough-skin", "flash-fire", weather="sun", spread=True, attacker_ally_ability="flower-gift")
        self.assertEqual(rolls, [400, 400, 408, 412, 420, 424, 424, 432, 436, 444, 448, 448, 456, 460, 468, 472])

    # Flower Gift only works in sun.
    def test_flower_gift_needs_sun(self):
        self.assertEqual(self.dragon_claw(attacker_ally_ability="flower-gift"), self.dragon_claw())

    # An ally's Flower Gift boosts the defender's Sp. Def by 50% in sun. Matches Smogon's calc.
    def test_flower_gift_boosts_sp_def_in_sun(self):
        self.assertEqual(self.shadow_ball(weather="sun", defender_ally_ability="flower-gift"), [104, 108, 108, 108, 110, 110, 114, 114, 116, 116, 116, 120, 120, 122, 122, 126])

    # An ally's Friend Guard cuts the dmg by 25%. Matches Smogon's calc.
    def test_friend_guard(self):
        rolls = self.rolls("garchomp", "heatran", "earthquake", {"nature": "jolly", "evs": {"attack": 252}}, {"nature": "calm", "evs": {"hp": 252}}, "rough-skin", "flash-fire", spread=True, defender_ally_ability="friend-guard")
        self.assertEqual(rolls, [183, 189, 189, 192, 192, 198, 198, 201, 201, 207, 207, 210, 210, 216, 216, 219])

    # Mold Breaker ignores the ally's Friend Guard, same as in Pokémon Showdown.
    def test_mold_breaker_ignores_friend_guard(self):
        with_guard = self.rolls("excadrill", "heatran", "earthquake", attacker_ability="mold-breaker", spread=True, defender_ally_ability="friend-guard")
        self.assertEqual(with_guard, self.rolls("excadrill", "heatran", "earthquake", attacker_ability="mold-breaker", spread=True))

    # Doubles screens cut about a third, like Smogon's calc.
    def test_doubles_screens(self):
        self.assertEqual(self.dragon_claw(reflect=True), [105, 108, 108, 109, 112, 112, 113, 113, 116, 117, 117, 120, 121, 121, 124, 125])
        singles = make_calc("garchomp", "dragonite", "dragon-claw", "rough-skin", "inner-focus", attacker_build={"nature": "adamant", "evs": {"attack": 252}}, defender_build={"evs": {"hp": 252}}).calculate(reflect=True)
        self.assertGreater(self.dragon_claw(reflect=True)[-1], singles["rolls"][-1])

    # Crits still ignore screens in doubles. Matches Smogon's calc.
    def test_crit_ignores_doubles_screens(self):
        self.assertEqual(self.dragon_claw(reflect=True, critical_hit=True), [236, 240, 242, 246, 248, 252, 254, 258, 260, 264, 266, 270, 272, 276, 278, 282])

    # Everything at once, matching Smogon's calc.
    def test_everything_at_once(self):
        rolls = self.rolls("garchomp", "heatran", "earthquake", {"nature": "jolly", "evs": {"attack": 252}}, {"nature": "calm", "evs": {"hp": 252}}, "rough-skin", "flash-fire", "life-orb",
                           spread=True, helping_hand=True, attacker_ally_ability="power-spot", defender_ally_ability="friend-guard", reflect=True)
        self.assertEqual(rolls, [307, 312, 315, 320, 322, 328, 330, 335, 338, 343, 346, 351, 354, 359, 361, 367])

    # Doubles options don't leak into the next singles calc.
    def test_doubles_options_reset(self):
        calc = make_calc("garchomp", "heatran", "earthquake")
        singles = calc.calculate()["rolls"]
        calc.calculate(doubles=True, spread=True, helping_hand=True, defender_ally_ability="friend-guard", reflect=True)
        self.assertEqual(calc.calculate()["rolls"], singles)


class DoublesPageTests(TestCase):
    fixtures = ["pokedata"]

    # Garchomp and Clefairy (Friend Guard) vs Heatran and Incineroar (Intimidate).
    BATTLE = {"pokemon_1": "garchomp", "nature_1": "jolly", "ev_atk_1": 252, "move1_1": "earthquake", "move2_1": "rock-slide", "move3_1": "dragon-claw",
              "pokemon_2": "clefairy", "ability_2": "friend-guard", "move1_2": "moonblast",
              "pokemon_e1": "heatran", "ev_hp_e1": 252, "move1_e1": "heat-wave", "move2_e1": "earth-power",
              "pokemon_e2": "incineroar", "ability_e2": "intimidate", "move1_e2": "flare-blitz", "move2_e2": "knock-off"}

    # Loads the doubles calc with these fields.
    def get(self, **fields):
        return self.client.get(reverse("doubles_calculator"), fields)

    # The damage section for these fields.
    def results(self, **fields):
        return self.get(**fields).context["results"]

    # One attacker's part of the damage section, by its label like "Your Garchomp".
    def attacker(self, results, label):
        return next(attacker for attacker in results["attackers"] if attacker["label"] == label)

    # One square: what this attacker's move does to this target. None if the move can't hit it.
    def cell(self, results, attacker_label, move, target_label):
        attacker = self.attacker(results, attacker_label)
        row = next(row for row in attacker["moves"] if row["name"] == move)
        return row["cells"][[target["label"] for target in attacker["targets"]].index(target_label)]

    # Four Pokémon boxes, the field options and a nav link.
    def test_page_and_nav(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'<a href="{reverse("doubles_calculator")}">Doubles Calculator</a>')
        for name in ("pokemon_1", "pokemon_2", "pokemon_e1", "pokemon_e2", "weather", "terrain", "reflect_enemy", "helping_hand_e1"):
            self.assertContains(response, f'name="{name}"')

    # An empty link opens Groudon and Rayquaza vs Bronzong and Kyogre.
    def test_default_battle(self):
        response = self.get()
        names = [slot["species"].name for slot in response.context["your_slots"] + response.context["enemy_slots"]]
        self.assertEqual(names, ["groudon", "rayquaza", "bronzong", "kyogre"])
        self.assertTrue(all(not slot["errors"] for slot in response.context["your_slots"] + response.context["enemy_slots"]))
        self.assertEqual([attacker["label"] for attacker in response.context["results"]["attackers"]],
                         ["Your Groudon", "Your Rayquaza", "Enemy Bronzong", "Enemy Kyogre"])
        self.assertEqual(response.context["form"].cleaned_data["weather"], "")

    # The default battle shows spread moves and Levitate dodging Precipice Blades.
    def test_default_battle_spread_moves(self):
        results = self.get().context["results"]
        for label, move, targets in (("Your Groudon", "Precipice Blades", ["Enemy Bronzong", "Enemy Kyogre"]), ("Enemy Kyogre", "Origin Pulse", ["Your Groudon", "Your Rayquaza"])):
            attacker = self.attacker(results, label)
            row = next(row for row in attacker["moves"] if row["name"] == move)
            self.assertTrue(row["spread"])
            self.assertEqual([target["label"] for target in attacker["targets"]], targets)
            self.assertTrue(all(cell and cell["spread"] for cell in row["cells"]))
        blades = self.cell(results, "Your Groudon", "Precipice Blades", "Enemy Bronzong")
        self.assertEqual((blades["result"]["max_damage"], blades["result"]["ko_chance"]), (0, "No damage"))

    # Any field in the link turns the default battle off.
    def test_link_skips_default_battle(self):
        response = self.get(pokemon_1="garchomp")
        self.assertEqual(response.context["your_slots"][0]["species"].name, "garchomp")
        self.assertIsNone(response.context["your_slots"][1]["species"])
        self.assertContains(response, "Empty enemy slot", count=2)

    # Clearing every slot keeps the page empty.
    def test_empty_page(self):
        response = self.get(empty=1)
        self.assertContains(response, "Pick Pokémon on either side to see the damage.")
        self.assertContains(response, "Empty slot", count=2)
        self.assertContains(response, "Empty enemy slot", count=2)

    # Reset opens a blank battle.
    def test_reset_button(self):
        self.assertContains(self.get(**self.BATTLE), f'<a class="btn btn-secondary" href="{reverse("doubles_calculator")}?empty=1">Reset</a>')

    # Squares match the engine with spread, Intimidate and Friend Guard.
    def test_squares_match_engine(self):
        results = self.results(**self.BATTLE)
        garchomp = {"nature": "jolly", "evs": {"attack": 252}}
        heatran = {"evs": {"hp": 252}}
        mine = make_calc("garchomp", "heatran", "earthquake", attacker_build=garchomp, defender_build=heatran).calculate(doubles=True, spread=True, attacker_boosts={"attack": -1}, attacker_ally_ability="friend-guard", defender_ally_ability="intimidate")
        theirs = make_calc("heatran", "garchomp", "heat-wave", attacker_build=heatran, defender_build=garchomp).calculate(doubles=True, spread=True, attacker_ally_ability="intimidate", defender_ally_ability="friend-guard")
        self.assertEqual(self.cell(results, "Your Garchomp", "Earthquake", "Enemy Heatran")["result"]["rolls"], mine["rolls"])
        self.assertEqual(self.cell(results, "Enemy Heatran", "Heat Wave", "Your Garchomp")["result"]["rolls"], theirs["rolls"])

    # Earthquake hits everyone, Rock Slide hits the foes, Dragon Claw hits one.
    def test_who_each_move_hits(self):
        response = self.get(**self.BATTLE)
        garchomp = self.attacker(response.context["results"], "Your Garchomp")
        self.assertEqual([(target["label"], target["ally"]) for target in garchomp["targets"]], [("Enemy Heatran", False), ("Enemy Incineroar", False), ("Your Clefairy", True)])
        self.assertEqual([(row["name"], row["spread"], row["cells"][2] is None) for row in garchomp["moves"]], [("Earthquake", True, False), ("Rock Slide", True, True), ("Dragon Claw", False, True)])
        self.assertContains(response, '<span class="spread-tag">Spread</span>')
        self.assertContains(response, '<span class="ally-tag">Ally</span>')

    # With only one target, a spread move does full damage.
    def test_one_target_no_spread(self):
        results = self.results(pokemon_1="garchomp", move1_1="earthquake", pokemon_e1="heatran")
        cell = self.cell(results, "Your Garchomp", "Earthquake", "Enemy Heatran")
        self.assertFalse(cell["spread"])
        self.assertEqual(cell["result"]["rolls"], make_calc("garchomp", "heatran", "earthquake").calculate()["rolls"])

    # Earthquake can't hurt a Levitate ally, but it still counts as a spread move.
    def test_immune_ally(self):
        results = self.results(pokemon_1="garchomp", move1_1="earthquake", pokemon_2="rotom", pokemon_e1="heatran", pokemon_e2="incineroar")
        self.assertEqual(self.cell(results, "Your Garchomp", "Earthquake", "Your Rotom")["result"]["ko_chance"], "No damage")
        self.assertTrue(self.cell(results, "Your Garchomp", "Earthquake", "Enemy Heatran")["spread"])

    # Intimidate lowers both foes' Atk.
    def test_intimidate_hits_both_foes(self):
        effects = self.results(**self.BATTLE)["effects"]
        self.assertIn("Enemy Incineroar's Intimidate lowers your Garchomp's Atk by 1.", effects)
        self.assertIn("Enemy Incineroar's Intimidate lowers your Clefairy's Atk by 1.", effects)

    # Clear Body blocks Intimidate, and Competitive raises SpA by 2 after it.
    def test_intimidate_blocked_and_competitive(self):
        effects = self.results(pokemon_1="incineroar", ability_1="intimidate", pokemon_e1="metagross", pokemon_e2="milotic", ability_e2="competitive")["effects"]
        self.assertIn("Your Incineroar's Intimidate doesn't affect enemy Metagross (Clear Body).", effects)
        self.assertIn("Your Incineroar's Intimidate lowers enemy Milotic's Atk by 1 and raises its SpA by 2 (Competitive).", effects)

    # Two Intimidates drop the foes' Atk by 2.
    def test_two_intimidates(self):
        results = self.results(pokemon_1="incineroar", ability_1="intimidate", pokemon_2="gyarados", ability_2="intimidate", pokemon_e1="garchomp", move1_e1="earthquake")
        expected = make_calc("garchomp", "incineroar", "earthquake").calculate(doubles=True, spread=True, attacker_boosts={"attack": -2}, defender_ally_ability="intimidate")
        self.assertEqual(self.cell(results, "Enemy Garchomp", "Earthquake", "Your Incineroar")["result"]["rolls"], expected["rolls"])

    # Defiant raises Atk instead, like in Smogon's calc.
    def test_defiant(self):
        results = self.results(pokemon_1="kingambit", ability_1="defiant", move1_1="kowtow-cleave", pokemon_e1="incineroar", ability_e1="intimidate")
        self.assertIn("Enemy Incineroar's Intimidate raises your Kingambit's Atk by 1 (Defiant).", results["effects"])
        expected = make_calc("kingambit", "incineroar", "kowtow-cleave", attacker_ability="defiant", defender_ability="intimidate").calculate(doubles=True, attacker_boosts={"attack": 1})
        self.assertEqual(self.cell(results, "Your Kingambit", "Kowtow Cleave", "Enemy Incineroar")["result"]["rolls"], expected["rolls"])

    # Helping Hand on a Pokémon boosts its moves.
    def test_helping_hand(self):
        results = self.results(pokemon_1="garchomp", move1_1="dragon-claw", pokemon_e1="heatran", helping_hand_1="on")
        self.assertIn("Helping Hand: your Garchomp's moves do 50% more damage.", results["effects"])
        expected = make_calc("garchomp", "heatran", "dragon-claw").calculate(doubles=True, helping_hand=True)
        self.assertEqual(self.cell(results, "Your Garchomp", "Dragon Claw", "Enemy Heatran")["result"]["rolls"], expected["rolls"])

    # Screens on the enemy side use the doubles numbers.
    def test_enemy_screens(self):
        results = self.results(pokemon_1="garchomp", move1_1="dragon-claw", pokemon_e1="heatran", reflect_enemy="on")
        self.assertIn("Reflect is up on the enemy side. In doubles it cuts the damage by about a third instead of half.", results["effects"])
        expected = make_calc("garchomp", "heatran", "dragon-claw").calculate(doubles=True, reflect=True)
        self.assertEqual(self.cell(results, "Your Garchomp", "Dragon Claw", "Enemy Heatran")["result"]["rolls"], expected["rolls"])

    # A Battery ally boosts the partner's special moves, and the page says so.
    def test_battery_ally(self):
        results = self.results(pokemon_1="gengar", move1_1="shadow-ball", pokemon_2="charjabug", ability_2="battery", pokemon_e1="alakazam")
        self.assertIn("Your Charjabug's Battery: your Gengar's special moves do 30% more damage.", results["effects"])
        expected = make_calc("gengar", "alakazam", "shadow-ball").calculate(doubles=True, attacker_ally_ability="battery")
        self.assertEqual(self.cell(results, "Your Gengar", "Shadow Ball", "Enemy Alakazam")["result"]["rolls"], expected["rolls"])

    # Expanding Force hits both foes in Psychic Terrain if the user is on the ground.
    def test_expanding_force(self):
        fields = {"pokemon_1": "hatterene", "move1_1": "expanding-force", "pokemon_e1": "heatran", "pokemon_e2": "incineroar"}
        self.assertTrue(self.cell(self.results(**fields, terrain="psychic-terrain"), "Your Hatterene", "Expanding Force", "Enemy Heatran")["spread"])
        self.assertFalse(self.cell(self.results(**fields), "Your Hatterene", "Expanding Force", "Enemy Heatran")["spread"])

    # A Pokémon with a mistake in its set is left out until it's fixed.
    def test_errors_left_out(self):
        results = self.results(**{**self.BATTLE, "move2_e1": "fly"})
        self.assertNotIn("Enemy Heatran", [attacker["label"] for attacker in results["attackers"]])
        self.assertEqual([target["label"] for target in self.attacker(results, "Your Garchomp")["targets"]], ["Enemy Incineroar", "Your Clefairy"])

    # A side can't have the same Pokémon twice, but both sides can have it.
    def test_same_pokemon_twice(self):
        response = self.get(pokemon_1="garchomp", pokemon_2="garchomp", pokemon_e1="garchomp")
        self.assertContains(response, "Garchomp is already on your side.")
        self.assertNotContains(response, "Garchomp is already on the enemy side.")


class LearnsetTests(TestCase):
    fixtures = ["pokedata"]

    # The moves in a Pokémon's learnset that are in the database, as readable names.
    def learnset(self, name):
        learnset = Learnset.objects.get(species_id=Species.objects.get(name=name).pokedex_id)
        return sorted(pretty(move.name) for move in Moves.objects.filter(name__in=learnset.moves))

    # Every Pokémon has moves, even ones not in Scarlet and Violet.
    def test_every_pokemon_has_moves(self):
        moves = set(Moves.objects.values_list("name", flat=True))
        learnsets = {learnset.species_id: learnset.moves for learnset in Learnset.objects.all()}
        empty = [species.name for species in Species.objects.all() if not set(learnsets.get(species.pokedex_id, [])) & moves]
        self.assertEqual(empty, [])

    # On the doubles page, Alakazam's move list only has its own moves.
    def test_move_list_only_learnable(self):
        options = self.client.get(reverse("doubles_calculator"), {"pokemon_1": "alakazam"}).context["your_slots"][0]["move_options"]
        self.assertEqual(options, self.learnset("alakazam"))
        self.assertNotIn("Earthquake", options)

    # A move it can't learn shows an error and keeps it out of the damage.
    def test_unlearnable_move(self):
        response = self.client.get(reverse("doubles_calculator"), {"pokemon_1": "alakazam", "move1_1": "earthquake", "pokemon_e1": "garchomp"})
        self.assertContains(response, "Alakazam can&#x27;t learn Earthquake.")
        self.assertEqual([attacker["label"] for attacker in response.context["results"]["attackers"]], ["Enemy Garchomp"])

    # A move from Alakazam's own learnset works on the doubles page.
    def test_learnable_move_works(self):
        results = self.client.get(reverse("doubles_calculator"), {"pokemon_1": "alakazam", "move1_1": "psychic", "pokemon_e1": "garchomp"}).context["results"]
        alakazam = results["attackers"][0]
        self.assertEqual((alakazam["label"], alakazam["moves"][0]["name"]), ("Your Alakazam", "Psychic"))

    # Smeargle can Sketch almost any move, but not the ones Sketch can't copy.
    def test_smeargle_sketch(self):
        response = self.client.get(reverse("team_builder"), {"pokemon_1": "smeargle", "move1_1": "earthquake", "move2_1": "dark-void"})
        self.assertNotContains(response, "Smeargle can&#x27;t learn Earthquake.")
        self.assertContains(response, "Smeargle can&#x27;t learn Dark Void.")

    # The calc page's move dropdown for Alakazam only has its own damaging moves.
    def test_calc_page_moves(self):
        moves = [move["label"] for move in self.client.get(reverse("pokemon_options", args=["alakazam"])).json()["moves"]]
        self.assertTrue(set(moves) <= set(self.learnset("alakazam")))
        self.assertIn("Psychic", moves)
        self.assertNotIn("Earthquake", moves)


# A fake Pokémon in Smogon's stats.
def smogon_entry(usage, abilities=None, items=None, spreads=None, moves=None):
    return {"usage": usage, "Abilities": abilities or {}, "Items": items or {}, "Spreads": spreads or {"Adamant:252/252/0/0/4/0": 1}, "Moves": moves or {}}


# Runs import_sets with Smogon faked. Returns every (url, timeout).
def run_import_sets(stats, *args):
    with patch("pokedata.management.commands.import_sets.requests.get") as get:
        get.side_effect = lambda url, timeout: fake_response({"data": stats.get(url.rsplit("/", 1)[-1].removesuffix(".json"), {})})
        call_command("import_sets", *args, stdout=Mock())
    return [(call.args[0], call.kwargs["timeout"]) for call in get.call_args_list]


class ImportSetsTests(TestCase):
    fixtures = ["pokedata"]

    GARCHOMP = smogon_entry(0.5, abilities={"sandveil": 10, "roughskin": 90}, items={"lifeorb": 60, "choicescarf": 40},
                            spreads={"Jolly:4/252/0/0/0/252": 70, "Adamant:252/252/0/0/4/0": 30},
                            moves={"earthquake": 90, "protect": 80, "dragonclaw": 70, "rockslide": 60, "swordsdance": 10})

    # Starts with no sets.
    def setUp(self):
        CommonSet.objects.all().delete()

    # Runs the import with one fake format.
    def run_one(self, data, *args):
        return run_import_sets({"gen9doublesou-1500": data}, "--month", "2026-11", *args)

    # Garchomp gets its top ability, item, nature, EVs and 4 moves.
    def test_saves_top_set(self):
        self.run_one({"Garchomp": self.GARCHOMP})
        garchomp = CommonSet.objects.get(name="garchomp")
        self.assertEqual((garchomp.ability, garchomp.item, garchomp.nature), ("rough-skin", "life-orb", "jolly"))
        self.assertEqual(garchomp.evs, {"hp": 4, "atk": 252, "def": 0, "spa": 0, "spd": 0, "spe": 252})
        self.assertEqual(garchomp.moves, ["earthquake", "protect", "dragon-claw", "rock-slide"])

    # "Chien-Pao" matches chien-pao.
    def test_matches_smogon_names(self):
        self.run_one({"Chien-Pao": smogon_entry(0.4, abilities={"swordofruin": 1})})
        self.assertEqual(CommonSet.objects.get(name="chien-pao").ability, "sword-of-ruin")

    # "Urshifu" matches urshifu-single-strike.
    def test_default_form(self):
        self.run_one({"Urshifu": smogon_entry(0.3)})
        self.assertTrue(CommonSet.objects.filter(name="urshifu-single-strike").exists())

    # Mega Charizard Y is skipped.
    def test_skips_unknown_forms(self):
        self.run_one({"Charizard-Mega-Y": smogon_entry(0.9, items={"charizarditey": 1}), "Charizard": smogon_entry(0.1, items={"heavydutyboots": 1, "lifeorb": 1})})
        self.assertEqual(CommonSet.objects.count(), 1)
        self.assertEqual(CommonSet.objects.get(name="charizard").item, "life-orb")

    # The more used entry wins.
    def test_higher_usage_wins(self):
        self.run_one({"Urshifu": smogon_entry(0.1, spreads={"Jolly:0/252/0/0/4/252": 1}), "Urshifu-Single-Strike": smogon_entry(0.6, spreads={"Adamant:0/252/0/0/4/252": 1})})
        self.assertEqual(CommonSet.objects.get(name="urshifu-single-strike").nature, "adamant")

    # Skips abilities it can't have.
    def test_skips_wrong_ability(self):
        self.run_one({"Garchomp": smogon_entry(0.5, abilities={"levitate": 90, "sandveil": 10})})
        self.assertEqual(CommonSet.objects.get(name="garchomp").ability, "sand-veil")

    # Falls back to its first ability.
    def test_ability_fallback(self):
        self.run_one({"Garchomp": smogon_entry(0.5, abilities={"levitate": 1})})
        self.assertEqual(CommonSet.objects.get(name="garchomp").ability, "sand-veil")

    # Skips items the calc doesn't have.
    def test_items(self):
        self.run_one({"Garchomp": smogon_entry(0.5, items={"heavydutyboots": 90, "": 5, "focussash": 1}), "Snorlax": smogon_entry(0.4, items={"nothing": 1})})
        self.assertEqual(CommonSet.objects.get(name="garchomp").item, "focus-sash")
        self.assertEqual(CommonSet.objects.get(name="snorlax").item, "")

    # Skips moves it can't learn and blank moves.
    def test_skips_illegal_moves(self):
        self.run_one({"Garchomp": smogon_entry(0.5, moves={"moonblast": 99, "": 98, "earthquake": 50, "protect": 40})})
        self.assertEqual(CommonSet.objects.get(name="garchomp").moves, ["earthquake", "protect"])

    # Skips illegal spreads.
    def test_skips_bad_spreads(self):
        spreads = {"Jolly:252/252/252/0/0/0": 90, "Fake:4/252/0/0/0/252": 80, "Jolly:0/255/0/0/0/252": 70, "Adamant:4/252/0/0/0/252": 1}
        self.run_one({"Garchomp": smogon_entry(0.5, spreads=spreads)})
        self.assertEqual(CommonSet.objects.get(name="garchomp").nature, "adamant")

    # No legal spread, no set.
    def test_no_spread_no_set(self):
        self.run_one({"Garchomp": smogon_entry(0.5, spreads={"Jolly:252/252/252/0/0/0": 1})})
        self.assertFalse(CommonSet.objects.exists())

    # The first format wins.
    def test_earlier_format_wins(self):
        run_import_sets({"first": {"Garchomp": self.GARCHOMP}, "second": {"Garchomp": smogon_entry(1, items={"choiceband": 1}), "Snorlax": smogon_entry(1)}},
                        "--month", "2026-11", "--formats", "first", "second")
        self.assertEqual(CommonSet.objects.get(name="garchomp").item, "life-orb")
        self.assertTrue(CommonSet.objects.filter(name="snorlax").exists())

    # A rerun updates sets and drops unused ones.
    def test_rerun_updates_and_drops(self):
        self.run_one({"Garchomp": self.GARCHOMP, "Snorlax": smogon_entry(0.4)})
        self.run_one({"Garchomp": smogon_entry(0.5, items={"choicescarf": 1})})
        self.assertEqual(list(CommonSet.objects.values_list("name", "item")), [("garchomp", "choice-scarf")])

    # Asks Smogon for each default format with a 60 second timeout.
    def test_api_calls(self):
        self.assertEqual(run_import_sets({}, "--month", "2026-11"), [("https://www.smogon.com/stats/2026-11/chaos/gen9doublesou-1500.json", 60),
                                                                     ("https://www.smogon.com/stats/2026-11/chaos/gen9nationaldexdoubles-1500.json", 60)])

    # Champions formats are refused.
    def test_refuses_champions(self):
        with self.assertRaises(CommandError):
            self.assertEqual(run_import_sets({}, "--formats", "gen9championsvgc2026regmc-1500"), [])

    # A Smogon error stops the import.
    def test_api_error(self):
        with patch("pokedata.management.commands.import_sets.requests.get", return_value=fake_response({}, error=True)):
            with self.assertRaises(requests.HTTPError):
                call_command("import_sets", stdout=Mock())
        self.assertFalse(CommonSet.objects.exists())


# Tests for filling in common sets.
class CommonSetPageTests(TestCase):
    fixtures = ["pokedata"]

    # Fixed sets, so new usage stats don't break the tests.
    @classmethod
    def setUpTestData(cls):
        CommonSet.objects.update_or_create(name="garchomp", defaults={"ability": "rough-skin", "item": "life-orb", "nature": "jolly",
                                                                      "evs": {"hp": 4, "atk": 252, "def": 0, "spa": 0, "spd": 0, "spe": 252},
                                                                      "moves": ["protect", "earthquake", "dragon-claw", "rock-slide"]})
        CommonSet.objects.update_or_create(name="snorlax", defaults={"ability": "thick-fat", "item": "", "nature": "brave",
                                                                     "evs": {"hp": 252, "atk": 252, "def": 0, "spa": 0, "spd": 4, "spe": 0}, "moves": ["earthquake"]})
        CommonSet.objects.filter(name="pikachu").delete()

    # One slot from a team page.
    def slot(self, page, query, number=0, side="slots"):
        return self.client.get(reverse(page), query).context[side][number]

    # The calc page's options include the set.
    def test_options_have_set(self):
        common = self.client.get(reverse("pokemon_options", args=["garchomp"])).json()["set"]
        self.assertEqual(common, {"ability": "rough-skin", "item": "life-orb", "nature": "jolly", "evs": {"hp": 4, "atk": 252, "def": 0, "spa": 0, "spd": 0, "spe": 252},
                                  "moves": ["protect", "earthquake", "dragon-claw", "rock-slide"]})

    # No set gives null.
    def test_options_no_set(self):
        self.assertIsNone(self.client.get(reverse("pokemon_options", args=["pikachu"])).json()["set"])

    # The calc page only fills sets while the switch is on.
    def test_calc_page_script(self):
        self.assertContains(self.client.get(reverse("damage_calculator")), 'if (data.set && document.getElementById("common-sets").checked) fillSet(side, data.set);')

    # All three pages have the switch, on by default.
    def test_switch_on_every_page(self):
        for page in ("damage_calculator", "team_builder", "doubles_calculator"):
            response = self.client.get(reverse(page))
            self.assertContains(response, '<input type="checkbox" id="common-sets" checked> Fill in common sets', count=1)
            self.assertNotIn("common-sets", response.context["form"].fields if "form" in response.context else {})

    # The team pages only fill sets while the switch is on.
    def test_team_script_uses_switch(self):
        response = self.client.get(reverse("team_builder"))
        self.assertContains(response, 'if (document.getElementById("common-sets").checked) params.set("fill", newSlot);')
        self.assertContains(response, 'localStorage.setItem("commonSets", box.checked ? "on" : "off")')

    # fill=1 fills in Garchomp's set.
    def test_team_builder_fill(self):
        slot = self.slot("team_builder", {"pokemon_1": "garchomp", "fill": "1"})
        self.assertEqual((slot["ability"], slot["fields"]["item"].value(), slot["fields"]["nature"].value()), ("rough-skin", "Life Orb", "jolly"))
        self.assertEqual([row["ev"].value() for row in slot["rows"]], [4, 252, 0, 0, 0, 252])
        self.assertEqual([move.value() for move in slot["moves"]], ["Protect", "Earthquake", "Dragon Claw", "Rock Slide"])

    # The filled set is valid.
    def test_filled_set_valid(self):
        slot = self.slot("team_builder", {"pokemon_1": "garchomp", "fill": "1"})
        self.assertEqual(slot["errors"], [])
        self.assertEqual(slot["rows"][5]["stat"], calculate_stats(slot["species"].stats, make_build({"nature": "jolly", "evs": {"hp": 4, "attack": 252, "speed": 252}}), 445)["speed"])

    # Enemy slots fill in too.
    def test_enemy_fill(self):
        slot = self.slot("team_builder", {"pokemon_e1": "garchomp", "fill": "e1"}, side="enemy_slots")
        self.assertEqual(slot["fields"]["item"].value(), "Life Orb")

    # The set replaces what the link had for that slot.
    def test_fill_overrides(self):
        slot = self.slot("team_builder", {"pokemon_1": "garchomp", "item_1": "leftovers", "nature_1": "modest", "fill": "1"})
        self.assertEqual((slot["fields"]["item"].value(), slot["fields"]["nature"].value()), ("Life Orb", "jolly"))

    # Without fill, the link's values stay.
    def test_no_fill_keeps_link(self):
        slot = self.slot("team_builder", {"pokemon_1": "garchomp", "item_1": "leftovers"})
        self.assertEqual(slot["fields"]["item"].value(), "Leftovers")

    # Filling one slot doesn't touch the others.
    def test_fill_one_slot(self):
        slot = self.slot("team_builder", {"pokemon_1": "garchomp", "pokemon_2": "snorlax", "item_2": "leftovers", "fill": "1"}, number=1)
        self.assertEqual((slot["fields"]["item"].value(), slot["ability"]), ("Leftovers", "immunity"))

    # A short set leaves the rest empty.
    def test_short_set(self):
        slot = self.slot("team_builder", {"pokemon_1": "snorlax", "fill": "1"})
        self.assertEqual([move.value() for move in slot["moves"]], ["Earthquake", None, None, None])
        self.assertEqual(slot["fields"]["item"].value(), "")

    # No set keeps the slot as it was.
    def test_fill_without_set(self):
        slot = self.slot("team_builder", {"pokemon_1": "pikachu", "item_1": "light-ball", "fill": "1"})
        self.assertEqual((slot["fields"]["item"].value(), slot["ability"]), ("Light Ball", "static"))

    # A fill value that isn't a slot is ignored.
    def test_bad_fill(self):
        response = self.client.get(reverse("team_builder"), {"pokemon_1": "garchomp", "fill": "<script>"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["slots"][0]["fields"]["item"].value())

    # The doubles calc fills in sets too.
    def test_doubles_fill(self):
        response = self.client.get(reverse("doubles_calculator"), {"pokemon_1": "garchomp", "pokemon_e1": "snorlax", "fill": "1"})
        garchomp = response.context["results"]["attackers"][0]
        self.assertEqual([move["name"] for move in garchomp["moves"]], ["Earthquake", "Dragon Claw", "Rock Slide"])

    # Every real set is legal.
    def test_real_sets_legal(self):
        CommonSet.objects.all().delete()
        call_command("loaddata", "pokedata", verbosity=0)
        self.assertGreater(CommonSet.objects.count(), 500)
        for common in CommonSet.objects.all():
            species = Species.objects.get(name=common.name)
            self.assertIn(common.ability, species.abilities, common.name)
            self.assertIn(common.item, ITEMS + [""], common.name)
            self.assertLessEqual(sum(common.evs.values()), 510, common.name)
            self.assertLessEqual(set(common.moves), set(learnable_moves(species).values_list("name", flat=True)) or set(common.moves), common.name)


# One Pokémon the way Claude sends it back.
def said(name, item="", ability="", nature="", moves=(), hp=100):
    return {"name": name, "item": item, "ability": ability, "nature": nature, "moves": list(moves), "hp": hp}


# A whole battle the way Claude sends it back.
def battle(yours, enemy, attacker="", move="", target="", format="singles", weather="", terrain=""):
    return {"format": format, "yours": yours, "enemy": enemy, "attacker": attacker, "move": move, "target": target, "weather": weather, "terrain": terrain}


# A link's page and its params.
def link_parts(url):
    parts = urlsplit(url)
    return parts.path, dict(parse_qsl(parts.query, keep_blank_values=True))


# Fakes the Claude client so it replies with the battle as JSON.
def fake_claude(reply=None, stop_reason="end_turn"):
    client = Mock()
    client.messages.create.return_value = Mock(stop_reason=stop_reason, content=[Mock(type="text", text=json.dumps(reply))])
    return patch("pokedata.quick_calc.anthropic.Anthropic", return_value=client)


class QuickCalcCheckTests(TestCase):
    fixtures = ["pokedata"]

    # Fixed sets, so new usage stats don't break the tests.
    @classmethod
    def setUpTestData(cls):
        CommonSet.objects.all().delete()
        CommonSet.objects.create(name="garchomp", ability="rough-skin", item="life-orb", nature="jolly", evs={"hp": 4, "atk": 252, "spe": 252},
                                 moves=["protect", "earthquake", "dragon-claw", "rock-slide"])
        CommonSet.objects.create(name="kingambit", ability="defiant", item="black-glasses", nature="adamant", evs={"hp": 252, "atk": 252},
                                 moves=["kowtow-cleave", "iron-head", "protect"])

    # Builds the link and splits it up.
    def build(self, *args, **kwargs):
        return link_parts(build_link(battle(*args, **kwargs)))

    # The message for a battle that doesn't check out.
    def problem(self, *args, **kwargs):
        with self.assertRaises(QuickCalcError) as caught:
            build_link(battle(*args, **kwargs))
        return str(caught.exception)

    # A singles battle opens the damage calculator with both Pokémon and the move.
    def test_singles_link(self):
        path, params = self.build([said("Garchomp")], [said("Kingambit")], "Garchomp", "Earthquake")
        self.assertEqual(path, reverse("damage_calculator"))
        self.assertEqual((params["attacker_pokemon"], params["defender_pokemon"], params["move"]), ("garchomp", "kingambit", "earthquake"))

    # Anything not said comes from the common set.
    def test_common_set_fills_gaps(self):
        params = self.build([said("Garchomp")], [said("Kingambit")], "Garchomp", "Earthquake")[1]
        self.assertEqual((params["attacker_item"], params["attacker_nature"], params["attacker_ev_atk"]), ("life-orb", "jolly", "252"))
        self.assertEqual((params["defender_ability"], params["defender_ev_hp"]), ("defiant", "252"))

    # What the user said beats the common set.
    def test_said_beats_set(self):
        params = self.build([said("Garchomp", item="Choice Band", nature="Adamant")], [said("Kingambit", ability="Supreme Overlord")], "Garchomp", "Earthquake")[1]
        self.assertEqual((params["attacker_item"], params["attacker_nature"], params["defender_ability"]), ("choice-band", "adamant", "supreme-overlord"))

    # Misspelled names still match, like "Garchmop" and "Chien Pow".
    def test_fuzzy_names(self):
        params = self.build([said("Garchmop")], [said("Chien Pow")], "Garchmop", "Earthquake")[1]
        self.assertEqual((params["attacker_pokemon"], params["defender_pokemon"]), ("garchomp", "chien-pao"))

    # "Urshifu" means the default form.
    def test_default_form(self):
        self.assertEqual(self.build([said("Garchomp")], [said("Urshifu")], "Garchomp", "Earthquake")[1]["defender_pokemon"], "urshifu-single-strike")

    # An unknown Pokémon is an error.
    def test_unknown_pokemon(self):
        self.assertEqual(self.problem([said("Garchomp")], [said("Bobmon")], "Garchomp", "Earthquake"), 'Couldn\'t find a Pokémon called "Bobmon".')

    # A misspelled item matches, and a made-up one is an error.
    def test_items(self):
        self.assertEqual(self.build([said("Garchomp", item="Choice Specks")], [said("Kingambit")], move="Earthquake")[1]["attacker_item"], "choice-specs")
        self.assertIn('Couldn\'t find an item called "Magic Rock".', self.problem([said("Garchomp", item="Magic Rock")], [said("Kingambit")], move="Earthquake"))

    # An ability the Pokémon can't have is an error.
    def test_wrong_ability(self):
        self.assertEqual(self.problem([said("Garchomp", ability="Levitate")], [said("Kingambit")], move="Earthquake"), "Garchomp can't have Levitate.")

    # A nature that doesn't exist is an error.
    def test_bad_nature(self):
        self.assertEqual(self.problem([said("Garchomp", nature="Angry")], [said("Kingambit")], move="Earthquake"), '"Angry" isn\'t a nature.')

    # A move the Pokémon can't learn is an error.
    def test_unlearnable_move(self):
        self.assertEqual(self.problem([said("Garchomp")], [said("Kingambit")], "Garchomp", "Moonblast"), "Garchomp can't learn Moonblast.")

    # Every problem shows up in one message.
    def test_problems_together(self):
        message = self.problem([said("Garchomp", item="Magic Rock")], [said("Bobmon")], "Garchomp", "Earthquake")
        self.assertIn("Magic Rock", message)
        self.assertIn("Bobmon", message)

    # Without a move, it uses the set's first damaging move.
    def test_first_damaging_move(self):
        self.assertEqual(self.build([said("Garchomp")], [said("Kingambit")])[1]["move"], "earthquake")

    # With no move named and no moves saved at all, it asks which move.
    def test_no_move(self):
        Species.objects.create(pokedex_id=20011, name="nomoves", types=["normal"], height=1, weight=1, base_experience=0,
                               abilities=["run-away"], stats={}, total_stats=0, sprite="")
        self.assertEqual(self.problem([said("Nomoves")], [said("Kingambit")]), "Which move does Nomoves use?")

    # No common set gives its first ability and the default nature.
    def test_no_common_set(self):
        params = self.build([said("Snorlax")], [said("Kingambit")], move="Body Slam")[1]
        self.assertEqual((params["attacker_ability"], params["attacker_nature"], params["attacker_item"]), ("immunity", DEFAULT_NATURE, ""))

    # Both sides need a Pokémon.
    def test_needs_both_sides(self):
        self.assertEqual(self.problem([said("Garchomp")], [], move="Earthquake"), "Name at least one Pokémon on each side.")

    # An attacker on the enemy side swaps the sides.
    def test_attacker_side_swapped(self):
        params = self.build([said("Kingambit")], [said("Garchomp")], "Garchomp", "Earthquake")[1]
        self.assertEqual((params["attacker_pokemon"], params["defender_pokemon"]), ("garchomp", "kingambit"))

    # Two enemies opens doubles with both, even with a target named.
    def test_target(self):
        params = self.build([said("Garchomp")], [said("Kingambit"), said("Rillaboom")], "Garchomp", "Earthquake", "Rillaboom")[1]
        self.assertEqual((params["pokemon_e1"], params["pokemon_e2"]), ("kingambit", "rillaboom"))

    # Doubles opens the doubles calc with two Pokémon a side.
    def test_doubles_link(self):
        path, params = self.build([said("Flutter Mane"), said("Chien-Pao"), said("Snorlax")], [said("Rillaboom"), said("Kingambit")], format="doubles")
        self.assertEqual(path, reverse("doubles_calculator"))
        self.assertEqual([params.get(f"pokemon_{slot}") for slot in ("1", "2", "e1", "e2")], ["flutter-mane", "chien-pao", "rillaboom", "kingambit"])
        self.assertNotIn("snorlax", params.values())

    # The attacker's named move goes first.
    def test_doubles_move_first(self):
        params = self.build([said("Garchomp")], [said("Kingambit")], "Garchomp", "Rock Slide", format="doubles")[1]
        self.assertEqual([params[f"move{number}_1"] for number in range(1, 5)], ["rock-slide", "protect", "earthquake", "dragon-claw"])

    # A second-slot attacker moves to slot 1.
    def test_doubles_attacker_first(self):
        params = self.build([said("Pelipper"), said("Archaludon")], [said("Kingambit")], "Archaludon", "Electro Shot", format="doubles")[1]
        self.assertEqual((params["pokemon_1"], params["pokemon_2"], params["move1_1"]), ("archaludon", "pelipper", "electro-shot"))

    # Said moves go before the set's moves.
    def test_said_moves_first(self):
        params = self.build([said("Garchomp", moves=["Swords Dance"])], [said("Kingambit")], format="doubles")[1]
        self.assertEqual([params[f"move{number}_1"] for number in range(1, 5)], ["swords-dance", "protect", "earthquake", "dragon-claw"])

    # The doubles link fills in the common set's items and EVs.
    def test_doubles_common_set(self):
        params = self.build([said("Garchomp")], [said("Kingambit")], format="doubles")[1]
        self.assertEqual((params["item_1"], params["ev_spe_1"], params["item_e1"]), ("life-orb", "252", "black-glasses"))


@override_settings(QUICK_CALC_KEYS={"anthropic": "test-key"})
class QuickCalcClaudeTests(TestCase):

    # It asks Claude Haiku 5.5 with the text, a JSON schema and low effort.
    def test_request(self):
        with fake_claude(battle([], [])) as client:
            read_battle("Garchomp Earthquake on Kingambit")
        request = client.return_value.messages.create.call_args.kwargs
        self.assertEqual((request["model"], CLAUDE_MODEL), ("claude-haiku-5-5", "claude-haiku-5-5"))
        self.assertEqual(request["messages"], [{"role": "user", "content": "Garchomp Earthquake on Kingambit"}])
        self.assertEqual((request["output_config"]["effort"], request["output_config"]["format"]["type"]), ("low", "json_schema"))

    # Claude's JSON comes back as a dict.
    def test_reply(self):
        reply = battle([said("Garchomp")], [said("Kingambit")], "Garchomp", "Earthquake")
        with fake_claude(reply):
            self.assertEqual(read_battle("Garchomp Earthquake on Kingambit"), reply)

    # A refusal or a cut-off reply is an error.
    def test_bad_stop(self):
        for stop_reason in ("refusal", "max_tokens"):
            with fake_claude(stop_reason=stop_reason), self.assertRaises(QuickCalcError):
                read_battle("Garchomp Earthquake on Kingambit")

    # API errors turn into messages the user can read.
    def test_api_errors(self):
        request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
        for error, message in ((anthropic.RateLimitError("busy", response=httpx2.Response(429, request=request), body=None), "Quick calc is busy. Try again in a minute."),
                               (anthropic.APIConnectionError(request=request), "Quick calc isn't working right now. Try again later.")):
            with patch("pokedata.quick_calc.anthropic.Anthropic") as client:
                client.return_value.messages.create.side_effect = error
                with self.assertRaises(QuickCalcError) as caught:
                    read_battle("Garchomp Earthquake on Kingambit")
            self.assertEqual(str(caught.exception), message)


# A fake HTTP reply from Gemini or OpenAI.
def fake_post(status=200, reply=None):
    return Mock(status_code=status, ok=status < 400, json=Mock(return_value=reply))


# Gemini's reply with the given JSON text.
def gemini_reply(text, finish="STOP"):
    return {"candidates": [{"finishReason": finish, "content": {"parts": [{"text": text}]}}]}


# OpenAI's reply with the given JSON text.
def openai_reply(text, finish="stop", refusal=None):
    return {"choices": [{"finish_reason": finish, "message": {"content": text, "refusal": refusal}}]}


class QuickCalcProviderTests(TestCase):
    TEXT = "Garchomp Earthquake on Kingambit"
    REPLY = battle([said("Garchomp")], [said("Kingambit")], "Garchomp", "Earthquake")

    # Reads the text with the given keys and a faked requests.post.
    def read(self, keys, post):
        with override_settings(QUICK_CALC_KEYS=keys), patch("pokedata.quick_calc.requests.post", **post) as fake:
            return read_battle(self.TEXT), fake

    # Gemini gets the text, the system prompt and the JSON schema.
    def test_gemini_request(self):
        _, post = self.read({"gemini": "g-key"}, {"return_value": fake_post(reply=gemini_reply(json.dumps(self.REPLY)))})
        url, kwargs = post.call_args.args[0], post.call_args.kwargs
        self.assertIn(f"models/{GEMINI_MODEL}:generateContent", url)
        self.assertEqual(kwargs["headers"], {"x-goog-api-key": "g-key"})
        self.assertEqual(kwargs["json"]["contents"][0]["parts"][0]["text"], self.TEXT)
        self.assertEqual(kwargs["json"]["generationConfig"]["responseMimeType"], "application/json")

    # Gemini's JSON comes back as a dict.
    def test_gemini_reply(self):
        result, _ = self.read({"gemini": "g-key"}, {"return_value": fake_post(reply=gemini_reply(json.dumps(self.REPLY)))})
        self.assertEqual(result, self.REPLY)

    # A Gemini reply cut off or blocked is an error.
    def test_gemini_bad_finish(self):
        for reply in (gemini_reply("{", "MAX_TOKENS"), {"candidates": []}):
            with self.assertRaises(QuickCalcError) as caught:
                self.read({"gemini": "g-key"}, {"return_value": fake_post(reply=reply)})
            self.assertEqual(str(caught.exception), UNREADABLE)

    # OpenAI gets the model, a bearer key and a strict JSON schema.
    def test_openai_request(self):
        _, post = self.read({"openai": "o-key"}, {"return_value": fake_post(reply=openai_reply(json.dumps(self.REPLY)))})
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer o-key"})
        self.assertEqual(kwargs["json"]["model"], OPENAI_MODEL)
        self.assertTrue(kwargs["json"]["response_format"]["json_schema"]["strict"])

    # OpenAI's JSON comes back as a dict.
    def test_openai_reply(self):
        result, _ = self.read({"openai": "o-key"}, {"return_value": fake_post(reply=openai_reply(json.dumps(self.REPLY)))})
        self.assertEqual(result, self.REPLY)

    # An OpenAI refusal or cut-off reply is an error.
    def test_openai_bad_finish(self):
        for reply in (openai_reply("{", "length"), openai_reply(None, refusal="No.")):
            with self.assertRaises(QuickCalcError):
                self.read({"openai": "o-key"}, {"return_value": fake_post(reply=reply)})

    # A 429 means busy and other errors mean down.
    def test_http_errors(self):
        for post, message in (({"return_value": fake_post(429)}, BUSY), ({"return_value": fake_post(500)}, DOWN),
                              ({"side_effect": requests.ConnectionError()}, DOWN)):
            with self.assertRaises(QuickCalcError) as caught:
                self.read({"gemini": "g-key"}, post)
            self.assertEqual(str(caught.exception), message)

    # Broken JSON is an error the user can read.
    def test_bad_json(self):
        with self.assertRaises(QuickCalcError) as caught:
            self.read({"gemini": "g-key"}, {"return_value": fake_post(reply=gemini_reply("not json"))})
        self.assertEqual(str(caught.exception), UNREADABLE)

    # When one AI fails, the next one with a key answers.
    def test_fallback(self):
        replies = [fake_post(429), fake_post(reply=openai_reply(json.dumps(self.REPLY)))]
        result, post = self.read({"gemini": "g-key", "anthropic": "", "openai": "o-key"}, {"side_effect": replies})
        self.assertEqual(result, self.REPLY)
        self.assertEqual(post.call_count, 2)

    # AIs without a key are skipped.
    def test_skips_missing_keys(self):
        _, post = self.read({"gemini": "", "anthropic": "", "openai": "o-key"}, {"return_value": fake_post(reply=openai_reply(json.dumps(self.REPLY)))})
        self.assertEqual(post.call_count, 1)
        self.assertIn("openai.com", post.call_args.args[0])


@override_settings(QUICK_CALC_KEYS={"anthropic": "test-key"})
class QuickCalcPageTests(TestCase):
    fixtures = ["pokedata"]

    # Sends text to the Quick calc endpoint.
    def post(self, text):
        return self.client.post(reverse("quick_calc"), {"text": text})

    # Without an API key, the box is hidden and the endpoint is a 404.
    @override_settings(QUICK_CALC=False)
    def test_off_without_key(self):
        for page in ("damage_calculator", "doubles_calculator"):
            self.assertNotContains(self.client.get(reverse(page)), 'id="quick-calc"')
        self.assertEqual(self.post("Garchomp Earthquake on Kingambit").status_code, 404)

    # With a key, the box is right under the title.
    @override_settings(QUICK_CALC=True)
    def test_box_under_title(self):
        for page, form in (("damage_calculator", "calc-form"), ("doubles_calculator", "team-form")):
            html = self.client.get(reverse(page)).content.decode()
            self.assertLess(html.index("</h1>"), html.index('id="quick-calc"'))
            self.assertLess(html.index('id="quick-calc"'), html.index(f'id="{form}"'))

    # The endpoint returns the calc link.
    @override_settings(QUICK_CALC=True)
    def test_returns_link(self):
        with fake_claude(battle([said("Garchomp")], [said("Kingambit")], "Garchomp", "Earthquake")):
            url = self.post("Garchomp Earthquake on Kingambit").json()["url"]
        self.assertEqual(link_parts(url)[1]["move"], "earthquake")

    # Problems come back as a 400 with the message.
    @override_settings(QUICK_CALC=True)
    def test_returns_problem(self):
        with fake_claude(battle([said("Garchomp")], [said("Bobmon")], "Garchomp", "Earthquake")):
            response = self.post("Garchomp Earthquake on Bobmon")
        self.assertEqual((response.status_code, response.json()["error"]), (400, 'Couldn\'t find a Pokémon called "Bobmon".'))

    # Empty or too-long text never reaches Claude.
    @override_settings(QUICK_CALC=True)
    def test_text_limits(self):
        with fake_claude() as client:
            self.assertEqual(self.post("").status_code, 400)
            self.assertEqual(self.post("a" * 301).status_code, 400)
        client.assert_not_called()
        self.assertEqual(self.client.get(reverse("quick_calc")).status_code, 405)



class MegaEvolutionTests(TestCase):
    fixtures = ["pokedata"]

    # Charizardite Y turns Charizard into Mega Charizard Y with Drought.
    def test_charizardite_y(self):
        calc = make_calc("charizard", "venusaur", "flamethrower", attacker_item="charizardite-y")
        self.assertEqual((calc.attacker.name, calc.attacker.types, calc.attacker_abilities), ("charizard-mega-y", ["fire", "flying"], ["drought"]))

    # Charizardite X makes it Fire/Dragon with Tough Claws.
    def test_charizardite_x(self):
        calc = make_calc("charizard", "venusaur", "dragon-claw", attacker_item="charizardite-x")
        self.assertEqual((calc.attacker.name, calc.attacker.types, calc.attacker_abilities), ("charizard-mega-x", ["fire", "dragon"], ["tough-claws"]))

    # The Mega's base stats go into its real stats. 159 base SpA with 252+ is 232 at level 50.
    def test_mega_stats(self):
        calc = make_calc("charizard", "venusaur", "flamethrower", attacker_item="charizardite-y", attacker_build={"nature": "modest", "evs": {"special-attack": 252}})
        self.assertEqual(calc.attacker_stats["special-attack"], 232)

    # A Mega Stone does nothing on the wrong Pokémon.
    def test_wrong_pokemon(self):
        calc = make_calc("venusaur", "snorlax", "giga-drain", attacker_item="charizardite-y")
        self.assertEqual((calc.attacker.name, calc.attacker_abilities), ("venusaur", ["overgrow"]))

    # The defender Mega Evolves too.
    def test_defender(self):
        calc = make_calc("garchomp", "gengar", "earthquake", defender_item="gengarite")
        self.assertEqual((calc.defender.name, calc.defender_abilities, calc.defender.stats["special-attack"]), ("gengar-mega", ["shadow-tag"], 170))

    # A Mega always has its Mega ability, whatever ability was picked.
    def test_mega_ability_wins(self):
        calc = make_calc("charizard", "venusaur", "flamethrower", attacker_ability="solar-power", attacker_item="charizardite-y")
        self.assertEqual(calc.attacker_abilities, ["drought"])

    # The Pokémon from the database doesn't change.
    def test_database_unchanged(self):
        charizard = Species.objects.get(name="charizard")
        mega_evolve(charizard, "charizardite-y")
        self.assertEqual((charizard.name, charizard.abilities), ("charizard", ["blaze", "solar-power"]))
        self.assertIs(mega_evolve(charizard, None), charizard)

    # Megas have their own weight, for moves like Low Kick.
    def test_weight(self):
        self.assertEqual(make_calc("weavile", "metagross", "low-kick", defender_item="metagrossite").defender.weight, 9429)

    # Knock Off can't remove a Mega Stone from its Mega, but can from anyone else.
    def test_knock_off(self):
        self.assertFalse(make_calc("weavile", "gengar", "knock-off", defender_item="gengarite").knock_off_boost())
        self.assertTrue(make_calc("weavile", "snorlax", "knock-off", defender_item="gengarite").knock_off_boost())

    # The new Megas from Legends: Z-A work too.
    def test_new_megas(self):
        calc = make_calc("meganium", "snorlax", "giga-drain", attacker_item="meganiumite")
        self.assertEqual((calc.attacker.name, calc.attacker.types, calc.attacker_abilities), ("meganium-mega", ["grass", "fairy"], ["mega-sol"]))

    # Absol has two Mega Stones, each with its own form.
    def test_two_stones(self):
        self.assertEqual(make_calc("absol", "snorlax", "night-slash", attacker_item="absolite").attacker.name, "absol-mega")
        self.assertEqual(make_calc("absol", "snorlax", "night-slash", attacker_item="absolite-z").attacker.types, ["dark", "ghost"])

    # Every Mega Stone points at a real Pokémon and is in the item list.
    def test_stone_data(self):
        types = set(Type.objects.values_list("name", flat=True))
        ids = set(Species.objects.values_list("pokedex_id", flat=True))
        for stone, mega in MEGA_STONES.items():
            self.assertIn(mega["pokedex_id"], ids, stone)
            self.assertTrue(set(mega["types"]) <= types, stone)
            self.assertEqual(set(mega["stats"]), {"hp", "attack", "defense", "special-attack", "special-defense", "speed"}, stone)
            self.assertIn(stone, ITEMS)

    # Mega Kangaskhan's Parental Bond adds a second hit for 1/4 damage.
    def test_parental_bond(self):
        result = make_calc("kangaskhan", "snorlax", "double-edge", attacker_item="kangaskhanite").calculate()
        calc = make_calc("kangaskhan", "snorlax", "double-edge", attacker_item="kangaskhanite")
        calc.attacker_abilities = ["scrappy"]
        single = calc.calculate()
        self.assertEqual(result["hits"], 2)
        self.assertTrue(single["max_damage"] * 1.2 < result["max_damage"] < single["max_damage"] * 1.3)

    # Parental Bond doesn't add a hit to spread moves in doubles.
    def test_parental_bond_spread(self):
        result = make_calc("kangaskhan", "snorlax", "earthquake", attacker_item="kangaskhanite").calculate(doubles=True, spread=True)
        self.assertEqual(result["hits"], 1)


class MegaPageTests(TestCase):
    fixtures = ["pokedata"]

    # The singles calc with Charizard holding Charizardite Y.
    def calc_page(self, **values):
        return self.client.get(reverse("damage_calculator"), {"attacker_pokemon": "charizard", "attacker_item": "charizardite-y", "move": "flamethrower", "defender_pokemon": "venusaur", **values})

    # The singles calc names the Mega in its summary.
    def test_calc_summary(self):
        response = self.calc_page()
        self.assertIn("Charizardite Y Charizard Mega Y Flamethrower", response.context["description"])

    # The stat table shows the Mega's base stats.
    def test_calc_base_stats(self):
        rows = {row["label"]: row["base"] for row in self.calc_page().context["attacker"]["rows"]}
        self.assertEqual((rows["SpA"], rows["SpD"]), (159, 115))

    # The ability dropdown shows the Mega's ability.
    def test_calc_ability_dropdown(self):
        attacker = self.calc_page(attacker_ability="blaze").context["attacker"]
        self.assertEqual((attacker["abilities"], attacker["ability"]), ([("drought", "Drought")], "drought"))

    # The Mega's ability is allowed with its stone, but not without it.
    def test_calc_ability_check(self):
        self.assertEqual(self.calc_page(attacker_ability="drought").context["form"].errors, {})
        response = self.calc_page(attacker_ability="drought", attacker_item="")
        self.assertIn("Charizard can't have Drought.", response.context["form"].errors["attacker_ability"])

    # The page gives the same result as calling calculate() directly, in the sun from Drought.
    def test_calc_matches_calculate(self):
        self.assertEqual(self.calc_page().context["result"], make_calc("charizard", "venusaur", "flamethrower", attacker_item="charizardite-y", weather="sun").calculate())

    # Mega Stones are in the item list.
    def test_calc_item_list(self):
        self.assertContains(self.calc_page(), '<option value="Charizardite Y">')

    # A team slot holding its Mega Stone shows the Mega, its ability and its base stats.
    def test_team_slot(self):
        slot = self.client.get(reverse("team_builder"), {"pokemon_1": "gengar", "item_1": "gengarite"}).context["slots"][0]
        self.assertEqual((slot["species"].name, slot["name"], slot["ability"]), ("gengar-mega", "Gengar Mega", "shadow-tag"))
        self.assertEqual({row["label"]: row["base"] for row in slot["rows"]}["SpA"], 170)

    # A team slot can have the Mega's ability with its stone, but not without it.
    def test_team_ability_check(self):
        self.assertEqual(self.client.get(reverse("team_builder"), {"pokemon_1": "gengar", "item_1": "gengarite", "ability_1": "shadow-tag"}).context["slots"][0]["errors"], [])
        errors = self.client.get(reverse("team_builder"), {"pokemon_1": "gengar", "ability_1": "shadow-tag"}).context["slots"][0]["errors"]
        self.assertIn("Ability: Gengar can't have Shadow Tag.", errors)

    # A Mega and its regular form still count as the same Pokémon on a team.
    def test_team_duplicate(self):
        errors = self.client.get(reverse("team_builder"), {"pokemon_1": "gengar", "item_1": "gengarite", "pokemon_2": "gengar"}).context["slots"][1]["errors"]
        self.assertIn("Gengar is already on your team.", errors)

    # The default team's Gengar is Mega Gengar with Shadow Tag.
    def test_default_team_mega(self):
        slot = self.client.get(reverse("team_builder")).context["slots"][2]
        self.assertEqual((slot["species"].name, slot["ability"]), ("gengar-mega", "shadow-tag"))

    # In doubles, Mega Manectric's Intimidate lowers both foes' Atk.
    def test_doubles_intimidate(self):
        effects = self.client.get(reverse("doubles_calculator"), {"pokemon_1": "garchomp", "move1_1": "earthquake", "pokemon_2": "clefairy",
                                                                   "pokemon_e1": "manectric", "ability_e1": "lightning-rod", "item_e1": "manectite", "pokemon_e2": "heatran"}).context["results"]["effects"]
        self.assertIn("Enemy Manectric Mega's Intimidate lowers your Garchomp's Atk by 1.", effects)

    # Mega Gyarados loses Intimidate, since its ability becomes Mold Breaker.
    def test_doubles_mega_loses_ability(self):
        effects = self.client.get(reverse("doubles_calculator"), {"pokemon_1": "garchomp", "move1_1": "earthquake", "pokemon_2": "clefairy",
                                                                   "pokemon_e1": "gyarados", "ability_e1": "intimidate", "item_e1": "gyaradosite", "pokemon_e2": "heatran"}).context["results"]["effects"]
        self.assertFalse(any("Intimidate" in effect for effect in effects))

    # Quick calc takes a Mega's stone and ability.
    def test_quick_calc_mega(self):
        path, params = link_parts(build_link(battle([said("Charizard", item="Charizardite Y", ability="Drought")], [said("Venusaur")], "Charizard", "Flamethrower")))
        self.assertEqual((params["attacker_item"], params["attacker_ability"]), ("charizardite-y", "drought"))

    # Quick calc won't give the Mega's ability without the stone.
    def test_quick_calc_mega_ability_needs_stone(self):
        with self.assertRaises(QuickCalcError) as caught:
            build_link(battle([said("Charizard", item="Leftovers", ability="Drought")], [said("Venusaur")], "Charizard", "Flamethrower"))
        self.assertIn("Charizard can't have Drought.", str(caught.exception))

    # Quick calc tells the AI how to send a Mega.
    def test_quick_calc_prompt(self):
        self.assertIn("Mega Stone as the item", SYSTEM)

    # The doubles calc labels a Mega by its Mega name.
    def test_doubles_label(self):
        results = self.client.get(reverse("doubles_calculator"), {"pokemon_1": "charizard", "item_1": "charizardite-y", "move1_1": "heat-wave", "pokemon_e1": "venusaur", "pokemon_e2": "snorlax"}).context["results"]
        self.assertIn("Your Charizard Mega Y", [attacker["label"] for attacker in results["attackers"]])


SHOWDOWN = "https://play.pokemonshowdown.com/sprites/gen5"


class FormSpriteTests(TestCase):
    fixtures = ["pokedata"]

    # Showdown names a form without the hyphens inside it.
    def test_name_mega_y(self):
        self.assertEqual(showdown_name("charizard-mega-y"), "charizard-megay")

    # A plain Mega keeps its hyphen.
    def test_name_mega(self):
        self.assertEqual(showdown_name("gengar-mega"), "gengar-mega")

    # Showdown calls male Meowstic's Mega meowstic-mmega.
    def test_name_meowstic(self):
        self.assertEqual(showdown_name("meowstic-male-mega"), "meowstic-mmega")

    # Curly Tatsugiri's Mega joins both words.
    def test_name_tatsugiri(self):
        self.assertEqual(showdown_name("tatsugiri-curly-mega"), "tatsugiri-curlymega")

    # Legends: Z-A's Z Megas join "mega" and "z".
    def test_name_mega_z(self):
        self.assertEqual(showdown_name("absol-mega-z"), "absol-megaz")

    # Origin Formes keep their name.
    def test_name_origin(self):
        self.assertEqual(showdown_name("giratina-origin"), "giratina-origin")

    # A Mega's front sprite comes from Showdown.
    def test_mega_front(self):
        mega = mega_evolve(Species.objects.get(name="charizard"), "charizardite-y")
        self.assertEqual(sprite(mega)["still"], f"{SHOWDOWN}/charizard-megay.png")

    # A Mega's back sprite comes from Showdown's back sprites.
    def test_mega_back(self):
        mega = mega_evolve(Species.objects.get(name="charizard"), "charizardite-y")
        self.assertEqual(sprite(mega, back=True)["still"], f"{SHOWDOWN}-back/charizard-megay.png")

    # Form sprites don't animate.
    def test_form_still(self):
        self.assertTrue(sprite(mega_evolve(Species.objects.get(name="gengar"), "gengarite"))["only_still"])

    # A missing form sprite falls back to the regular Gen 5 sprite.
    def test_form_fallback(self):
        context = sprite(mega_evolve(Species.objects.get(name="gengar"), "gengarite"), back=True)
        self.assertEqual(context["fallback"], "https://raw.githubusercontent.com/PokeAPI/sprites/master/sprites/pokemon/versions/generation-v/black-white/back/94.png")

    # The fallback for a form stays pixel art instead of turning into official artwork.
    def test_form_fallback_pixel(self):
        html = Template("{% load names %}{% sprite mega %}").render(Context({"mega": mega_evolve(Species.objects.get(name="gengar"), "gengarite")}))
        self.assertNotIn("classList.add('art')", html)
        self.assertIn(f"{SHOWDOWN}/gengar-mega.png", html)

    # A regular Pokémon keeps its animated PokeAPI sprite.
    def test_regular_sprite(self):
        context = sprite(Species.objects.get(name="charizard"))
        self.assertTrue(context["animated"].endswith("/animated/6.gif"))
        self.assertFalse(context["only_still"])

    # A Pokédex number still gives the regular sprite.
    def test_number_sprite(self):
        self.assertTrue(sprite(445)["still"].endswith("/445.png"))

    # Giratina with the Griseous Core shows Origin Forme but keeps its name for the calc.
    def test_held_form_griseous_core(self):
        form = held_form(Species.objects.get(name="giratina-altered"), "griseous-core")
        self.assertEqual((form.name, form.sprite_form), ("giratina-altered", "giratina-origin"))

    # The Red Orb shows Primal Groudon.
    def test_held_form_red_orb(self):
        self.assertEqual(held_form(Species.objects.get(name="groudon"), "red-orb").sprite_form, "groudon-primal")

    # The Blue Orb shows Primal Kyogre.
    def test_held_form_blue_orb(self):
        self.assertEqual(held_form(Species.objects.get(name="kyogre"), "blue-orb").sprite_form, "kyogre-primal")

    # The Adamant Crystal shows Origin Dialga.
    def test_held_form_adamant_crystal(self):
        self.assertEqual(held_form(Species.objects.get(name="dialga"), "adamant-crystal").sprite_form, "dialga-origin")

    # The Lustrous Globe shows Origin Palkia.
    def test_held_form_lustrous_globe(self):
        self.assertEqual(held_form(Species.objects.get(name="palkia"), "lustrous-globe").sprite_form, "palkia-origin")

    # Ogerpon's masks show the matching Ogerpon.
    def test_held_form_masks(self):
        ogerpon = Species.objects.get(name="ogerpon")
        forms = [held_form(ogerpon, mask).sprite_form for mask in ("wellspring-mask", "hearthflame-mask", "cornerstone-mask")]
        self.assertEqual(forms, ["ogerpon-wellspring", "ogerpon-hearthflame", "ogerpon-cornerstone"])

    # The Red Orb does nothing for Kyogre.
    def test_held_form_wrong_pokemon(self):
        kyogre = Species.objects.get(name="kyogre")
        self.assertIs(held_form(kyogre, "red-orb"), kyogre)

    # Other items leave the Pokémon alone.
    def test_held_form_other_item(self):
        charizard = Species.objects.get(name="charizard")
        self.assertIs(held_form(charizard, "leftovers"), charizard)

    # A Mega Stone still gives the Mega.
    def test_held_form_mega(self):
        self.assertEqual(held_form(Species.objects.get(name="charizard"), "charizardite-x").name, "charizard-mega-x")

    # The sprite tag shows the held item form.
    def test_sprite_held_form(self):
        form = held_form(Species.objects.get(name="giratina-altered"), "griseous-core")
        self.assertEqual(sprite(form)["still"], f"{SHOWDOWN}/giratina-origin.png")

    # Tagging the sprite doesn't change the damage.
    def test_held_form_same_damage(self):
        response = self.client.get(reverse("damage_calculator"), {"attacker_pokemon": "giratina-altered", "attacker_item": "griseous-core", "move": "shadow-ball", "defender_pokemon": "venusaur"})
        self.assertEqual(response.context["result"], make_calc("giratina-altered", "venusaur", "shadow-ball", attacker_item="griseous-core").calculate())

    # The singles calc shows Mega Charizard Y's back sprite.
    def test_calc_page_mega(self):
        response = self.client.get(reverse("damage_calculator"), {"attacker_pokemon": "charizard", "attacker_item": "charizardite-y", "move": "flamethrower", "defender_pokemon": "venusaur"})
        self.assertContains(response, f"{SHOWDOWN}-back/charizard-megay.png")

    # The singles calc shows Origin Giratina on the defender's side.
    def test_calc_page_origin(self):
        response = self.client.get(reverse("damage_calculator"), {"attacker_pokemon": "charizard", "move": "flamethrower", "defender_pokemon": "giratina-altered", "defender_item": "griseous-core"})
        self.assertContains(response, f"{SHOWDOWN}/giratina-origin.png")

    # Without its stone, Charizard shows its regular sprite.
    def test_calc_page_no_stone(self):
        response = self.client.get(reverse("damage_calculator"), {"attacker_pokemon": "charizard", "move": "flamethrower", "defender_pokemon": "venusaur"})
        self.assertNotContains(response, "pokemonshowdown.com")

    # The default team shows Mega Gengar and the enemy's Mega Manectric.
    def test_team_page(self):
        response = self.client.get(reverse("team_builder"))
        self.assertContains(response, f"{SHOWDOWN}-back/gengar-mega.png")
        self.assertContains(response, f"{SHOWDOWN}/manectric-mega.png")

    # The doubles calc shows the Mega's sprite.
    def test_doubles_page(self):
        response = self.client.get(reverse("doubles_calculator"), {"pokemon_1": "charizard", "item_1": "charizardite-y", "move1_1": "heat-wave", "pokemon_e1": "venusaur", "pokemon_e2": "snorlax"})
        self.assertContains(response, f"{SHOWDOWN}-back/charizard-megay.png")

    # Two Giratina still count as the same Pokémon when one holds the Griseous Core.
    def test_team_duplicate(self):
        errors = self.client.get(reverse("team_builder"), {"pokemon_1": "giratina-altered", "item_1": "griseous-core", "pokemon_2": "giratina-altered"}).context["slots"][1]["errors"]
        self.assertIn("Giratina Altered is already on your team.", errors)


class HpBoxTests(TestCase):
    fixtures = ["pokedata"]

    # The singles calc with Garchomp's Earthquake on Snorlax.
    def calc(self, **values):
        return self.client.get(reverse("damage_calculator"), {"attacker_pokemon": "garchomp", "move": "earthquake", "defender_pokemon": "snorlax", **values})

    # The doubles calc with Garchomp's Earthquake on Dragonite and Heatran.
    def doubles(self, **values):
        return self.client.get(reverse("doubles_calculator"), {"pokemon_1": "garchomp", "move1_1": "earthquake", "pokemon_e1": "dragonite", "pokemon_e2": "heatran", **values})

    # Garchomp's Earthquake on the enemy slot, from the doubles results.
    def doubles_hit(self, response, target):
        attacker = response.context["results"]["attackers"][0]
        column = [t["slot"] for t in attacker["targets"]].index(target)
        return attacker["moves"][0]["cells"][column]["result"]

    # Both boxes blank means full HP.
    def test_current_hp_full(self):
        self.assertEqual(current_hp(235, None, None), 235)

    # The HP box wins over the HP % box.
    def test_current_hp_number_wins(self):
        self.assertEqual(current_hp(235, 100, 10), 100)

    # HP above the max is cut down to the max.
    def test_current_hp_over_max(self):
        self.assertEqual(current_hp(235, 999, None), 235)

    # HP % rounds down, like the games.
    def test_current_hp_percent(self):
        self.assertEqual(current_hp(235, None, 50), 117)

    # 1% of a small HP stat is still at least 1 HP.
    def test_current_hp_at_least_one(self):
        self.assertEqual(current_hp(60, None, 1), 1)

    # The HP box sets the defender's HP.
    def test_singles_defender_hp(self):
        self.assertEqual(self.calc(defender_hp=100).context["result"]["defender_hp"], 100)

    # The HP box wins over HP % on the page too.
    def test_singles_number_wins(self):
        self.assertEqual(self.calc(defender_hp=100, defender_hp_percent=10).context["result"]["defender_hp"], 100)

    # Old links with only HP % still work.
    def test_singles_old_link(self):
        self.assertEqual(self.calc(defender_hp_percent=50).context["result"]["defender_hp"], 117)

    # Low HP sets off Blaze, so Charizard hits harder.
    def test_singles_attacker_hp_blaze(self):
        values = {"attacker_pokemon": "charizard", "attacker_ability": "blaze", "move": "flamethrower", "defender_pokemon": "venusaur"}
        full = self.calc(**values).context["result"]["max_damage"]
        low = self.calc(**values, attacker_hp=1).context["result"]["max_damage"]
        self.assertGreater(low, full)

    # Multiscale only works at full HP.
    def test_singles_multiscale(self):
        values = {"move": "dragon-claw", "defender_pokemon": "dragonite", "defender_ability": "multiscale"}
        full = self.calc(**values).context["result"]["max_damage"]
        hurt = self.calc(**values, defender_hp_percent=99).context["result"]["max_damage"]
        self.assertGreater(hurt, full)

    # A 0 in the HP box is an error.
    def test_singles_zero_hp(self):
        self.assertIn("Defender HP: Ensure this value is greater than or equal to 1.", self.calc(defender_hp=0).context["form"].error_list())

    # HP % can't go over 100.
    def test_singles_percent_over_100(self):
        self.assertIn("Attacker HP %: Ensure this value is less than or equal to 100.", self.calc(attacker_hp_percent=101).context["form"].error_list())

    # The side shows its max HP, current HP and %.
    def test_singles_side_hp(self):
        hp = self.calc(defender_hp_percent=50).context["defender"]["hp"]
        self.assertEqual((hp["max"], hp["current"], hp["percent"]), (235, 117, 49.8))

    # The HP box shows the max HP next to the number.
    def test_singles_max_shown(self):
        self.assertContains(self.calc(), '<span class="hp-max" id="defender-max-hp" data-live data-max-hp>/ 235</span>', html=False)

    # The HP bar fills to the HP left.
    def test_singles_bar_width(self):
        self.assertContains(self.calc(defender_hp_percent=50), '<div class="hp-fill yellow" style="width: 49.8%"></div>')

    # A blank HP box says it means full HP.
    def test_singles_placeholder(self):
        self.assertContains(self.calc(), 'placeholder="Full"')

    # The result line shows the defender's current HP.
    def test_singles_result_line(self):
        self.assertContains(self.calc(defender_hp=100), "100 / 235 HP")

    # A blank calc shows the boxes but no bar.
    def test_singles_blank(self):
        response = self.client.get(reverse("damage_calculator"), {"empty": "1"})
        self.assertIsNone(response.context["defender"]["hp"])
        self.assertNotContains(response, 'class="hp-bar" role="img"')

    # The bar is green above half, yellow above a fifth and red below that.
    def test_hp_color(self):
        self.assertEqual([hp_color(percent) for percent in (100, 51, 50, 21, 20, 1)], ["green", "green", "yellow", "yellow", "red", "red"])

    # hp_details is None until the stats are known.
    def test_hp_details_no_stats(self):
        self.assertIsNone(hp_details({}, None, None))

    # Both calcs load the script that keeps the two boxes in step.
    def test_script(self):
        self.assertContains(self.calc(), "window.syncHpBoxes")
        self.assertContains(self.doubles(), "window.syncHpBoxes")

    # Each Pokémon in doubles gets its own HP box.
    def test_doubles_boxes(self):
        self.assertContains(self.doubles(), 'class="hp-box"', count=3)

    # The team builder doesn't have HP boxes.
    def test_team_builder_no_boxes(self):
        self.assertNotContains(self.client.get(reverse("team_builder")), 'class="hp-box"')

    # A doubles Pokémon starts at full HP.
    def test_doubles_full_by_default(self):
        hp = self.doubles().context["enemy_slots"][0]["hp"]
        self.assertEqual((hp["current"], hp["percent"], hp["color"]), (hp["max"], 100.0, "green"))

    # The HP box sets a doubles target's HP.
    def test_doubles_defender_hp(self):
        self.assertEqual(self.doubles_hit(self.doubles(hp_e2=50), "e2")["defender_hp"], 50)

    # HP % works in doubles too.
    def test_doubles_percent(self):
        result = self.doubles_hit(self.doubles(hp_percent_e2=50), "e2")
        self.assertEqual(result["defender_hp"], result["defender_max_hp"] // 2)

    # Low HP sets off Blaze in doubles.
    def test_doubles_attacker_hp(self):
        values = {"pokemon_1": "charizard", "ability_1": "blaze", "move1_1": "heat-wave", "pokemon_e1": "venusaur", "pokemon_e2": "snorlax"}
        full = self.doubles_hit(self.client.get(reverse("doubles_calculator"), values), "e1")["max_damage"]
        low = self.doubles_hit(self.client.get(reverse("doubles_calculator"), {**values, "hp_1": 1}), "e1")["max_damage"]
        self.assertGreater(low, full)

    # The slot card has the HP details for its bar.
    def test_doubles_slot_hp(self):
        slot = self.doubles(hp_e2=50).context["enemy_slots"][1]
        self.assertEqual((slot["hp"]["current"], slot["hp"]["color"]), (50, "yellow"))

    # A 0 in a doubles HP box is an error, and that Pokémon is left out of the results.
    def test_doubles_zero_hp(self):
        response = self.doubles(hp_e2=0)
        self.assertIn("HP: Ensure this value is greater than or equal to 1.", response.context["enemy_slots"][1]["errors"])
        self.assertNotIn("e2", [t["slot"] for t in response.context["results"]["attackers"][0]["targets"]])

    # The % box is left out of links at its default of 100.
    def test_percent_default(self):
        self.assertContains(self.doubles(), 'data-default="100"')


GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"


class QuickCalcGroqTests(TestCase):
    fixtures = ["pokedata"]
    TEXT = "Garchomp Earthquake on Kingambit"
    REPLY = battle([said("Garchomp")], [said("Kingambit")], "Garchomp", "Earthquake")

    # Reads the text with the given keys and a faked requests.post.
    def read(self, keys, post):
        with override_settings(QUICK_CALC_KEYS=keys), patch("pokedata.quick_calc.requests.post", **post) as fake:
            return read_battle(self.TEXT), fake

    # Reads the text with only a Groq key and Groq's reply.
    def groq(self, reply=None):
        return self.read({"groq": "q-key"}, {"return_value": fake_post(reply=reply or openai_reply(json.dumps(self.REPLY)))})

    # The text with only a Groq key, expecting an error.
    def groq_error(self, post):
        with self.assertRaises(QuickCalcError) as caught:
            self.read({"groq": "q-key"}, post)
        return str(caught.exception)

    # Groq is posted to its OpenAI-style address.
    def test_url(self):
        _, post = self.groq()
        self.assertEqual(post.call_args.args[0], GROQ_URL)

    # Groq gets a bearer key.
    def test_key(self):
        _, post = self.groq()
        self.assertEqual(post.call_args.kwargs["headers"], {"Authorization": "Bearer q-key"})

    # Groq runs the free gpt-oss 120B model.
    def test_model(self):
        _, post = self.groq()
        self.assertEqual(post.call_args.kwargs["json"]["model"], GROQ_MODEL)
        self.assertEqual(GROQ_MODEL, "openai/gpt-oss-120b")

    # Groq gets the system prompt first.
    def test_system_prompt(self):
        _, post = self.groq()
        self.assertEqual(post.call_args.kwargs["json"]["messages"][0], {"role": "system", "content": SYSTEM})

    # Groq gets the typed text as the user's message.
    def test_user_text(self):
        _, post = self.groq()
        self.assertEqual(post.call_args.kwargs["json"]["messages"][1], {"role": "user", "content": self.TEXT})

    # Groq gets the strict JSON schema.
    def test_strict_schema(self):
        _, post = self.groq()
        schema = post.call_args.kwargs["json"]["response_format"]["json_schema"]
        self.assertTrue(schema["strict"])
        self.assertEqual(schema["schema"]["required"], ["format", "yours", "enemy", "attacker", "move", "target", "weather", "terrain"])

    # Groq thinks briefly, to stay fast.
    def test_reasoning_effort(self):
        _, post = self.groq()
        self.assertEqual(post.call_args.kwargs["json"]["reasoning_effort"], "low")

    # Groq's call has a timeout.
    def test_timeout(self):
        _, post = self.groq()
        self.assertEqual(post.call_args.kwargs["timeout"], 30)

    # Groq's JSON comes back as a dict.
    def test_reply(self):
        result, _ = self.groq()
        self.assertEqual(result, self.REPLY)

    # A reply cut off by length is an error.
    def test_cut_off(self):
        self.assertEqual(self.groq_error({"return_value": fake_post(reply=openai_reply("{", "length"))}), UNREADABLE)

    # A refusal is an error.
    def test_refusal(self):
        self.assertEqual(self.groq_error({"return_value": fake_post(reply=openai_reply(None, refusal="No."))}), UNREADABLE)

    # Broken JSON is an error the user can read.
    def test_bad_json(self):
        self.assertEqual(self.groq_error({"return_value": fake_post(reply=openai_reply("not json"))}), UNREADABLE)

    # Groq's rate limit means busy.
    def test_rate_limit(self):
        self.assertEqual(self.groq_error({"return_value": fake_post(429)}), BUSY)

    # A Groq server error means down.
    def test_server_error(self):
        self.assertEqual(self.groq_error({"return_value": fake_post(503)}), DOWN)

    # A bad Groq key means down.
    def test_bad_key(self):
        self.assertEqual(self.groq_error({"return_value": fake_post(401)}), DOWN)

    # No connection to Groq means down.
    def test_no_connection(self):
        self.assertEqual(self.groq_error({"side_effect": requests.ConnectionError()}), DOWN)

    # Groq is tried right after Gemini, before the paid AIs.
    def test_order(self):
        self.assertEqual(list(ASK), ["gemini", "groq", "open_router", "anthropic", "openai"])

    # When Gemini fails, Groq answers.
    def test_backs_up_gemini(self):
        replies = [fake_post(503), fake_post(reply=openai_reply(json.dumps(self.REPLY)))]
        result, post = self.read({"gemini": "g-key", "groq": "q-key"}, {"side_effect": replies})
        self.assertEqual((result, post.call_args.args[0]), (self.REPLY, GROQ_URL))

    # When Gemini is busy, Groq answers.
    def test_backs_up_busy_gemini(self):
        replies = [fake_post(429), fake_post(reply=openai_reply(json.dumps(self.REPLY)))]
        result, post = self.read({"gemini": "g-key", "groq": "q-key"}, {"side_effect": replies})
        self.assertEqual((result, post.call_count), (self.REPLY, 2))

    # When Gemini answers, Groq isn't called.
    def test_not_called_when_gemini_works(self):
        result, post = self.read({"gemini": "g-key", "groq": "q-key"}, {"return_value": fake_post(reply=gemini_reply(json.dumps(self.REPLY)))})
        self.assertEqual(post.call_count, 1)
        self.assertNotIn("groq", post.call_args.args[0])

    # When Groq fails too, OpenAI is next if it has a key.
    def test_openai_after_groq(self):
        replies = [fake_post(503), fake_post(503), fake_post(reply=openai_reply(json.dumps(self.REPLY)))]
        result, post = self.read({"gemini": "g-key", "groq": "q-key", "openai": "o-key"}, {"side_effect": replies})
        self.assertEqual((result, post.call_args.args[0]), (self.REPLY, "https://api.openai.com/v1/chat/completions"))

    # When every AI fails, the last error is shown.
    def test_all_fail(self):
        with self.assertRaises(QuickCalcError) as caught:
            self.read({"gemini": "g-key", "groq": "q-key"}, {"side_effect": [fake_post(503), fake_post(429)]})
        self.assertEqual(str(caught.exception), BUSY)

    # Without a Groq key, Groq is skipped.
    def test_skipped_without_key(self):
        _, post = self.read({"gemini": "g-key", "groq": ""}, {"return_value": fake_post(reply=gemini_reply(json.dumps(self.REPLY)))})
        self.assertEqual(post.call_count, 1)

    # OpenAI still uses its own address and model.
    def test_openai_unchanged(self):
        _, post = self.read({"openai": "o-key"}, {"return_value": fake_post(reply=openai_reply(json.dumps(self.REPLY)))})
        self.assertEqual((post.call_args.args[0], post.call_args.kwargs["json"]["model"]), ("https://api.openai.com/v1/chat/completions", OPENAI_MODEL))

    # Settings read GROQ_API_KEY.
    def test_settings_key(self):
        with patch.dict("os.environ", {"GROQ_API_KEY": "q-key"}):
            import config.settings
            self.assertEqual(importlib.reload(config.settings).QUICK_CALC_KEYS["groq"], "q-key")
        importlib.reload(config.settings)

    # A Groq key alone turns Quick calc on.
    def test_settings_turns_on(self):
        env = {"GROQ_API_KEY": "q-key", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": ""}
        with patch.dict("os.environ", env):
            import config.settings
            self.assertTrue(importlib.reload(config.settings).QUICK_CALC)
        importlib.reload(config.settings)

    # With only a Groq key, the calc page shows the Quick calc box.
    def test_page_box(self):
        with override_settings(QUICK_CALC=True, QUICK_CALC_KEYS={"groq": "q-key"}):
            self.assertContains(self.client.get(reverse("damage_calculator")), 'class="quick-calc"')

    # With only a Groq key, the endpoint turns the text into a calc link.
    def test_endpoint(self):
        with override_settings(QUICK_CALC=True, QUICK_CALC_KEYS={"groq": "q-key"}), \
             patch("pokedata.quick_calc.requests.post", return_value=fake_post(reply=openai_reply(json.dumps(self.REPLY)))):
            url = self.client.post(reverse("quick_calc"), {"text": self.TEXT}).json()["url"]
        params = dict(parse_qsl(urlsplit(url).query))
        self.assertEqual((params["attacker_pokemon"], params["defender_pokemon"], params["move"]), ("garchomp", "kingambit", "earthquake"))

    # Groq's errors reach the page as a message.
    def test_endpoint_error(self):
        with override_settings(QUICK_CALC=True, QUICK_CALC_KEYS={"groq": "q-key"}), patch("pokedata.quick_calc.requests.post", return_value=fake_post(429)):
            response = self.client.post(reverse("quick_calc"), {"text": self.TEXT})
        self.assertEqual((response.status_code, response.json()["error"]), (400, BUSY))

    # Groq's answer is checked like the others, so fake Pokémon get caught.
    def test_checked(self):
        reply = battle([said("Zzyzx Qwop")], [said("Kingambit")], "Zzyzx Qwop", "Earthquake")
        with override_settings(QUICK_CALC_KEYS={"groq": "q-key"}), patch("pokedata.quick_calc.requests.post", return_value=fake_post(reply=openai_reply(json.dumps(reply)))):
            with self.assertRaises(QuickCalcError):
                quick_link(self.TEXT)

    # Blank moves from the AI are skipped instead of failing.
    def test_blank_moves(self):
        path, params = link_parts(build_link(battle([said("Garchomp", moves=[""])], [said("Kingambit", moves=["", " "])], "Garchomp", "Earthquake")))
        self.assertEqual((params["attacker_pokemon"], params["move"]), ("garchomp", "earthquake"))

    # A blank Pokémon from the AI is skipped instead of failing.
    def test_blank_pokemon(self):
        path, params = link_parts(build_link(battle([said("Raging Bolt"), said("")], [said("Kyogre")], "Raging Bolt", "Thunderclap")))
        self.assertEqual((params["attacker_pokemon"], params["defender_pokemon"]), ("raging-bolt", "kyogre"))


OPEN_ROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


class QuickCalcOpenRouterTests(TestCase):
    fixtures = ["pokedata"]
    TEXT = "Ogerpon Ivy Cudgel on Groudon"
    REPLY = battle([said("Ogerpon", moves=["Ivy Cudgel"])], [said("Groudon")], "Ogerpon", "Ivy Cudgel", "Groudon")

    # Reads the text with the given keys and a faked requests.post.
    def read(self, keys, post):
        with override_settings(QUICK_CALC_KEYS=keys), patch("pokedata.quick_calc.requests.post", **post) as fake:
            return read_battle(self.TEXT), fake

    # Reads the text with only an OpenRouter key and its reply.
    def open_router(self, reply=None):
        return self.read({"open_router": "r-key"}, {"return_value": fake_post(reply=reply or openai_reply(json.dumps(self.REPLY)))})

    # The text with only an OpenRouter key, expecting an error.
    def open_router_error(self, post):
        with self.assertRaises(QuickCalcError) as caught:
            self.read({"open_router": "r-key"}, post)
        return str(caught.exception)

    # A good reply from the given AI.
    def ok(self, kind="openai"):
        return fake_post(reply=gemini_reply(json.dumps(self.REPLY)) if kind == "gemini" else openai_reply(json.dumps(self.REPLY)))

    # OpenRouter is posted to its OpenAI-style address.
    def test_url(self):
        _, post = self.open_router()
        self.assertEqual(post.call_args.args[0], OPEN_ROUTER_URL)

    # OpenRouter gets a bearer key.
    def test_key(self):
        _, post = self.open_router()
        self.assertEqual(post.call_args.kwargs["headers"], {"Authorization": "Bearer r-key"})

    # OpenRouter runs a free model.
    def test_free_model(self):
        _, post = self.open_router()
        self.assertEqual(post.call_args.kwargs["json"]["model"], OPEN_ROUTER_MODEL)
        self.assertTrue(OPEN_ROUTER_MODEL.endswith(":free"))

    # The free model is NVIDIA's Nemotron.
    def test_model_name(self):
        self.assertEqual(OPEN_ROUTER_MODEL, "nvidia/nemotron-3.5-super-vl:free")

    # OpenRouter gets the system prompt first.
    def test_system_prompt(self):
        _, post = self.open_router()
        self.assertEqual(post.call_args.kwargs["json"]["messages"][0], {"role": "system", "content": SYSTEM})

    # OpenRouter gets the typed text as the user's message.
    def test_user_text(self):
        _, post = self.open_router()
        self.assertEqual(post.call_args.kwargs["json"]["messages"][1], {"role": "user", "content": self.TEXT})

    # OpenRouter gets the strict JSON schema.
    def test_strict_schema(self):
        _, post = self.open_router()
        self.assertTrue(post.call_args.kwargs["json"]["response_format"]["json_schema"]["strict"])

    # OpenRouter's call has a timeout.
    def test_timeout(self):
        _, post = self.open_router()
        self.assertEqual(post.call_args.kwargs["timeout"], 30)

    # OpenRouter's JSON comes back as a dict.
    def test_reply(self):
        result, _ = self.open_router()
        self.assertEqual(result, self.REPLY)

    # A reply cut off by length is an error.
    def test_cut_off(self):
        self.assertEqual(self.open_router_error({"return_value": fake_post(reply=openai_reply("{", "length"))}), UNREADABLE)

    # A refusal is an error.
    def test_refusal(self):
        self.assertEqual(self.open_router_error({"return_value": fake_post(reply=openai_reply(None, refusal="No."))}), UNREADABLE)

    # Broken JSON is an error the user can read.
    def test_bad_json(self):
        self.assertEqual(self.open_router_error({"return_value": fake_post(reply=openai_reply("not json"))}), UNREADABLE)

    # A free model's rate limit means busy.
    def test_rate_limit(self):
        self.assertEqual(self.open_router_error({"return_value": fake_post(429)}), BUSY)

    # An OpenRouter server error means down.
    def test_server_error(self):
        self.assertEqual(self.open_router_error({"return_value": fake_post(502)}), DOWN)

    # A bad OpenRouter key means down.
    def test_bad_key(self):
        self.assertEqual(self.open_router_error({"return_value": fake_post(401)}), DOWN)

    # No connection to OpenRouter means down.
    def test_no_connection(self):
        self.assertEqual(self.open_router_error({"side_effect": requests.Timeout()}), DOWN)

    # OpenRouter comes after both other free AIs and before the paid ones.
    def test_order(self):
        order = list(ASK)
        self.assertEqual(order.index("open_router"), 2)
        self.assertLess(order.index("open_router"), order.index("anthropic"))

    # When Gemini and Groq both fail, OpenRouter answers.
    def test_backs_up_both(self):
        result, post = self.read({"gemini": "g-key", "groq": "q-key", "open_router": "r-key"}, {"side_effect": [fake_post(503), fake_post(429), self.ok()]})
        self.assertEqual((result, post.call_count, post.call_args.args[0]), (self.REPLY, 3, OPEN_ROUTER_URL))

    # When Groq answers, OpenRouter isn't called.
    def test_not_called_when_groq_works(self):
        _, post = self.read({"gemini": "g-key", "groq": "q-key", "open_router": "r-key"}, {"side_effect": [fake_post(503), self.ok()]})
        self.assertEqual(post.call_count, 2)
        self.assertNotIn("openrouter", post.call_args.args[0])

    # When Gemini answers, nothing else is called.
    def test_not_called_when_gemini_works(self):
        _, post = self.read({"gemini": "g-key", "groq": "q-key", "open_router": "r-key"}, {"return_value": self.ok("gemini")})
        self.assertEqual(post.call_count, 1)

    # Without a Groq key, OpenRouter backs up Gemini directly.
    def test_backs_up_gemini_without_groq(self):
        result, post = self.read({"gemini": "g-key", "groq": "", "open_router": "r-key"}, {"side_effect": [fake_post(503), self.ok()]})
        self.assertEqual((result, post.call_args.args[0]), (self.REPLY, OPEN_ROUTER_URL))

    # When OpenRouter fails too, OpenAI is next if it has a key.
    def test_openai_after(self):
        _, post = self.read({"open_router": "r-key", "openai": "o-key"}, {"side_effect": [fake_post(502), self.ok()]})
        self.assertEqual(post.call_args.args[0], "https://api.openai.com/v1/chat/completions")

    # When all three free AIs fail, the last error is shown.
    def test_all_fail(self):
        with self.assertRaises(QuickCalcError) as caught:
            self.read({"gemini": "g-key", "groq": "q-key", "open_router": "r-key"}, {"side_effect": [fake_post(503), fake_post(503), fake_post(429)]})
        self.assertEqual(str(caught.exception), BUSY)

    # Settings read OPEN_ROUTER_API_KEY.
    def test_settings_key(self):
        with patch.dict("os.environ", {"OPEN_ROUTER_API_KEY": "r-key"}):
            import config.settings
            self.assertEqual(importlib.reload(config.settings).QUICK_CALC_KEYS["open_router"], "r-key")
        importlib.reload(config.settings)

    # An OpenRouter key alone turns Quick calc on.
    def test_settings_turns_on(self):
        env = {"OPEN_ROUTER_API_KEY": "r-key", "GEMINI_API_KEY": "", "GROQ_API_KEY": "", "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": ""}
        with patch.dict("os.environ", env):
            import config.settings
            self.assertTrue(importlib.reload(config.settings).QUICK_CALC)
        importlib.reload(config.settings)

    # With only an OpenRouter key, the endpoint turns the text into a calc link.
    def test_endpoint(self):
        with override_settings(QUICK_CALC=True, QUICK_CALC_KEYS={"open_router": "r-key"}), patch("pokedata.quick_calc.requests.post", return_value=self.ok()):
            url = self.client.post(reverse("quick_calc"), {"text": self.TEXT}).json()["url"]
        params = dict(parse_qsl(urlsplit(url).query))
        self.assertEqual((params["attacker_pokemon"], params["defender_pokemon"], params["move"]), ("ogerpon", "groudon", "ivy-cudgel"))

    # OpenRouter's errors reach the page as a message.
    def test_endpoint_error(self):
        with override_settings(QUICK_CALC=True, QUICK_CALC_KEYS={"open_router": "r-key"}), patch("pokedata.quick_calc.requests.post", return_value=fake_post(429)):
            response = self.client.post(reverse("quick_calc"), {"text": self.TEXT})
        self.assertEqual((response.status_code, response.json()["error"]), (400, BUSY))

    # OpenRouter's answer is checked against the database like the others.
    def test_checked(self):
        reply = battle([said("Zzyzx Qwop")], [said("Groudon")], "Zzyzx Qwop", "Ivy Cudgel")
        with override_settings(QUICK_CALC_KEYS={"open_router": "r-key"}), patch("pokedata.quick_calc.requests.post", return_value=fake_post(reply=openai_reply(json.dumps(reply)))):
            with self.assertRaises(QuickCalcError):
                quick_link(self.TEXT)

    # Groq and the paid AIs still use their own addresses.
    def test_others_unchanged(self):
        _, post = self.read({"groq": "q-key"}, {"return_value": self.ok()})
        self.assertEqual(post.call_args.args[0], "https://api.groq.com/openai/v1/chat/completions")

    # OpenRouter's model thinks briefly, to stay fast.
    def test_reasoning_effort(self):
        _, post = self.open_router()
        self.assertEqual(post.call_args.kwargs["json"]["reasoning_effort"], "low")


# A fake PokeAPI form, like Raichu-Alola, with the species it's a form of.
def fake_form(pokedex_id, name, dex_number, **values):
    return {**fake_pokemon(pokedex_id, name, **values), "species": {"name": name.split("-")[0], "url": f"https://pokeapi.co/api/v2/pokemon-species/{dex_number}/"}}


class AlternateFormTests(TestCase):
    fixtures = ["pokedata"]

    # Runs import_species --forms-only with these forms. Returns the URLs it asked for.
    def import_forms(self, *forms):
        listing = fake_response({"results": [{"name": form["name"], "url": f"https://pokeapi.co/api/v2/pokemon/{form['id']}/"} for form in forms]})
        pages = {str(form["id"]): fake_response(form) for form in forms}
        with patch("pokedata.management.commands.import_species.requests.get") as get:
            get.side_effect = lambda url, timeout: listing if FORMS_LIST in url else pages[url.rstrip("/").split("/")[-1]]
            call_command("import_species", "--forms-only")
        return [call.args[0] for call in get.call_args_list]

    # The calc page with the given Pokémon and move.
    def calc(self, attacker, move, defender, **values):
        return self.client.get(reverse("damage_calculator"), {"attacker_pokemon": attacker, "move": move, "defender_pokemon": defender, **values})

    # Megas, Gigantamax and Totem forms are skipped. Megas come from Mega Stones.
    def test_skips_mega_gmax_totem(self):
        self.assertTrue(all(skipped(name) for name in ("charizard-mega-x", "charizard-gmax", "raticate-totem-alola", "groudon-primal")))

    # Forms a Pokémon only takes mid-battle are skipped.
    def test_skips_battle_only(self):
        self.assertTrue(all(skipped(name) for name in ("aegislash-blade", "darmanitan-galar-zen", "minior-red", "castform-sunny", "ogerpon-wellspring-mask")))

    # Pikachu in costumes and caps is skipped.
    def test_skips_pikachu(self):
        self.assertTrue(all(skipped(name) for name in ("pikachu-rock-star", "pikachu-alola-cap", "pikachu-starter")))

    # Regional and other forms are kept.
    def test_keeps_forms(self):
        self.assertFalse(any(skipped(name) for name in ("ninetales-alola", "ursaluna-bloodmoon", "rotom-wash", "landorus-therian", "tauros-paldea-aqua-breed")))

    # A form is saved with its National Pokédex number.
    def test_import_saves_form(self):
        self.import_forms(fake_form(20001, "eevee-test", 133, types=("electric", "fairy")))
        form = Species.objects.get(pokedex_id=20001)
        self.assertEqual((form.name, form.types, form.dex_number, form.number), ("eevee-test", ["electric", "fairy"], 133, 133))

    # A form that battles exactly like one already saved isn't saved again.
    def test_import_skips_look_alike(self):
        raichu = Species.objects.get(name="raichu")
        stats = tuple(raichu.stats[stat] for stat in STAT_NAMES)
        self.import_forms(fake_form(20002, "raichu-twin", 26, types=raichu.types, abilities=raichu.abilities, stats=stats))
        self.assertFalse(Species.objects.filter(pokedex_id=20002).exists())

    # Skipped forms aren't even fetched.
    def test_import_skips_requests(self):
        urls = self.import_forms(fake_form(20003, "garchomp-mega", 445))
        self.assertEqual(len(urls), 1)

    # --forms-only doesn't fetch the 1025 regular Pokémon.
    def test_import_forms_only(self):
        urls = self.import_forms(fake_form(20004, "snorlax-test", 143, types=("ice",)))
        self.assertEqual(urls, [f"https://pokeapi.co/api/v2/pokemon/{FORMS_LIST}", "https://pokeapi.co/api/v2/pokemon/20004/"])

    # A form without base experience still saves.
    def test_import_no_base_experience(self):
        self.import_forms({**fake_form(20005, "snorlax-test", 143, types=("ice",)), "base_experience": None})
        self.assertEqual(Species.objects.get(pokedex_id=20005).base_experience, 0)

    # import_learnset --forms-only only fetches the forms' moves.
    def test_learnset_forms_only(self):
        with patch("pokedata.management.commands.import_learnset.requests.get") as get:
            get.side_effect = lambda url, timeout: fake_response({}) if url.endswith(".json") else fake_response(fake_pokemon(url.rstrip("/").split("/")[-1]))
            call_command("import_learnset", "--forms-only")
        self.assertEqual(get.call_count, Species.objects.filter(dex_number__isnull=False).count() + 2)

    # The saved data has 109 forms, each with its own moves.
    def test_saved_forms(self):
        forms = Species.objects.filter(dex_number__isnull=False)
        self.assertEqual(forms.count(), 109)
        self.assertEqual(Learnset.objects.filter(species_id__in=forms.values("pokedex_id")).count(), 109)

    # Bloodmoon Ursaluna has its own types, ability, stats and moves.
    def test_bloodmoon_ursaluna(self):
        bloodmoon = Species.objects.get(name="ursaluna-bloodmoon")
        self.assertEqual((bloodmoon.types, bloodmoon.abilities, bloodmoon.number), (["ground", "normal"], ["minds-eye"], 901))
        self.assertTrue(learnable_moves(bloodmoon).filter(name="blood-moon").exists())

    # Regular Pokémon show their own number.
    def test_number_regular(self):
        self.assertEqual(Species.objects.get(name="ursaluna").number, 901)

    # Forms used in doubles have common sets from Smogon.
    def test_common_set(self):
        self.assertTrue(CommonSet.objects.filter(name="ursaluna-bloodmoon").exists())
        self.assertTrue(CommonSet.objects.filter(name="indeedee-female").exists())

    # The calc works on a form and shows its National Pokédex number.
    def test_calc_page(self):
        response = self.calc("ursaluna-bloodmoon", "blood-moon", "flutter-mane")
        self.assertEqual(response.context["result"], make_calc("ursaluna-bloodmoon", "flutter-mane", "blood-moon").calculate())
        self.assertContains(response, '<div class="dex-number">#901</div>')

    # Alolan Ninetales takes neutral Dragon damage.
    def test_calc_form_types(self):
        self.assertEqual(self.calc("garchomp", "dragon-claw", "ninetales-alola").context["result"]["effectiveness"], 0)

    # The Pokédex lists forms right after their regular form.
    def test_pokedex_order(self):
        names = [pokemon.name for pokemon in self.client.get(reverse("pokemon_table")).context["species_list"]]
        self.assertEqual(names.index("ursaluna-bloodmoon"), names.index("ursaluna") + 1)

    # A form and its regular form can't be on the same team.
    def test_team_same_pokemon(self):
        errors = self.client.get(reverse("team_builder"), {"pokemon_1": "raichu", "pokemon_2": "raichu-alola"}).context["slots"][1]["errors"]
        self.assertIn("Raichu Alola is already on your team.", errors)

    # A form can be on a team with other Pokémon.
    def test_team_form(self):
        slot = self.client.get(reverse("team_builder"), {"pokemon_1": "tauros-paldea-aqua-breed", "ability_1": "intimidate"}).context["slots"][0]
        self.assertEqual((slot["species"].name, slot["errors"]), ("tauros-paldea-aqua-breed", []))

    # The doubles calc labels a form by its name.
    def test_doubles_label(self):
        results = self.client.get(reverse("doubles_calculator"), {"pokemon_1": "raichu-alola", "move1_1": "expanding-force", "pokemon_e1": "snorlax"}).context["results"]
        self.assertIn("Your Raichu Alola", [attacker["label"] for attacker in results["attackers"]])

    # A form's sprite comes from Showdown's Gen 5 sprites.
    def test_sprite(self):
        self.assertEqual(sprite(Species.objects.get(name="ninetales-alola"))["still"], f"{SHOWDOWN}/ninetales-alola.png")

    # A missing form sprite falls back to the form's official artwork.
    def test_sprite_fallback(self):
        context = sprite(Species.objects.get(name="ursaluna-bloodmoon"), back=True)
        self.assertEqual((context["fallback"], context["pixel_fallback"]), ("https://raw.githubusercontent.com/PokeAPI/sprites/master/sprites/pokemon/other/official-artwork/10272.png", False))

    # Forms Showdown names its own way get the right sprite.
    def test_sprite_showdown_names(self):
        self.assertEqual([showdown_name(name) for name in ("indeedee-female", "tauros-paldea-aqua-breed", "necrozma-dusk")], ["indeedee-f", "tauros-paldeaaqua", "necrozma-duskmane"])

    # Showdown's names find the form, like Indeedee-F.
    def test_showdown_name_lookup(self):
        self.assertEqual(species_ids()["indeedeef"].name, "indeedee-female")

    # Quick calc reads a form's name.
    def test_quick_calc_form(self):
        path, params = link_parts(build_link(battle([said("Ursaluna-Bloodmoon")], [said("Flutter Mane")], "Ursaluna-Bloodmoon", "Blood Moon")))
        self.assertEqual((params["attacker_pokemon"], params["move"]), ("ursaluna-bloodmoon", "blood-moon"))

    # Quick calc reads Showdown's form names too.
    def test_quick_calc_showdown_name(self):
        path, params = link_parts(build_link(battle([said("Indeedee-F")], [said("Snorlax")], "Indeedee-F", "Psychic")))
        self.assertEqual(params["attacker_pokemon"], "indeedee-female")

    # Quick calc tells the AI how to name forms.
    def test_quick_calc_prompt(self):
        self.assertIn('"Ursaluna-Bloodmoon"', SYSTEM)

    # Thick Club doubles Alolan Marowak's Attack too.
    def test_thick_club_alolan_marowak(self):
        calc = make_calc("marowak-alola", "snorlax", "bonemerang", attacker_item="thick-club")
        self.assertEqual(calc.thick_club_item_attacker(), calc.attacker_stats["attack"] * 2)

    # Leek raises Galarian Farfetch'd's crit ratio too.
    def test_leek_galarian_farfetchd(self):
        self.assertEqual(make_calc("farfetchd-galar", "snorlax", "leaf-blade", attacker_item="leek").leek_item_attacker(), 2)

    # A regional form can't use its regular form's Mega Stone.
    def test_no_mega_for_forms(self):
        slowbro = Species.objects.get(name="slowbro-galar")
        self.assertIs(mega_evolve(slowbro, "slowbronite"), slowbro)


# Showdown's learnsets and Pokédex, cut down to what the tests need.
SD_LEARNSETS = {
    "rotom": {"learnset": {"thunderbolt": ["9M", "8M"], "voltswitch": ["9M"]}},
    "rotomwash": {"learnset": {"hydropump": ["9R"]}},
    "deoxys": {"learnset": {"psychoboost": ["9S0"], "calmmind": ["9M"]}},
    "castform": {"learnset": {"weatherball": ["7L1", "6L1"], "ember": ["7L10"], "tackle": ["3L1"]}},
    "indeedeef": {"learnset": {"psychic": ["9L1"], "expandingforce": ["8T"]}},
    "landorus": {"learnset": {"earthquake": ["9M"]}},
}
SD_POKEDEX = {
    "rotom": {"name": "Rotom"}, "rotomwash": {"name": "Rotom-Wash", "baseSpecies": "Rotom", "changesFrom": "Rotom"},
    "deoxys": {"name": "Deoxys"}, "deoxysattack": {"name": "Deoxys-Attack", "baseSpecies": "Deoxys", "changesFrom": "Deoxys"},
    "castform": {"name": "Castform"}, "indeedee": {"name": "Indeedee"}, "indeedeef": {"name": "Indeedee-F", "baseSpecies": "Indeedee"},
    "landorus": {"name": "Landorus"}, "meloettapirouette": {"name": "Meloetta-Pirouette", "baseSpecies": "Meloetta"},
    "meloetta": {"name": "Meloetta"},
}


class ShowdownMovesTests(TestCase):
    fixtures = ["pokedata"]

    # The moves Showdown gives a saved Pokémon, with the test data above.
    def moves_for(self, name):
        names = {to_id(move): move for move in Moves.objects.values_list("name", flat=True)}
        return showdown_moves(name, SD_LEARNSETS, SD_POKEDEX, names)

    # Runs import_learnset with these flags, PokeAPI giving only Tackle.
    def import_moves(self, *flags):
        def get(url, timeout):
            if url == SHOWDOWN_LEARNSETS:
                return fake_response(SD_LEARNSETS)
            if url == SHOWDOWN_POKEDEX:
                return fake_response(SD_POKEDEX)
            return fake_response(fake_pokemon(url.rstrip("/").split("/")[-1], moves=[("tackle", ["scarlet-violet"])]))
        with patch("pokedata.management.commands.import_learnset.requests.get", side_effect=get) as fake:
            call_command("import_learnset", *flags)
        return [call.args[0] for call in fake.call_args_list]

    # A saved Pokémon's moves.
    def saved(self, name):
        return set(Learnset.objects.get(species_id=Species.objects.get(name=name).pokedex_id).moves)

    # A Pokémon's own Showdown moves are read.
    def test_sources_own(self):
        self.assertEqual(showdown_sources("castform", SD_LEARNSETS, SD_POKEDEX)["weatherball"], ["7L1", "6L1"])

    # Forms like Rotom-Wash also get the base form's moves.
    def test_sources_changes_from(self):
        self.assertEqual(set(showdown_sources("rotomwash", SD_LEARNSETS, SD_POKEDEX)), {"hydropump", "thunderbolt", "voltswitch"})

    # A form with no list of its own uses its regular form's, like Deoxys-Attack.
    def test_sources_no_list(self):
        self.assertEqual(set(showdown_sources("deoxysattack", SD_LEARNSETS, SD_POKEDEX)), {"psychoboost", "calmmind"})

    # A form with its own list doesn't take its regular form's, like Indeedee-F.
    def test_sources_own_list_only(self):
        self.assertEqual(set(showdown_sources("indeedeef", SD_LEARNSETS, SD_POKEDEX)), {"psychic", "expandingforce"})

    # A Pokémon Showdown doesn't have gives nothing.
    def test_sources_unknown(self):
        self.assertEqual(showdown_sources("missingno", SD_LEARNSETS, SD_POKEDEX), {})

    # A Pokémon that's its own base species doesn't loop forever.
    def test_sources_no_loop(self):
        pokedex = {"castform": {"name": "Castform", "baseSpecies": "Castform"}}
        self.assertEqual(set(showdown_sources("castform", {}, pokedex)), set())

    # Only the newest generation counts, so Castform skips Gen 3's Tackle.
    def test_newest_generation(self):
        self.assertEqual(self.moves_for("castform"), {"weather-ball", "ember"})

    # Showdown's names become this database's names, like weatherball to weather-ball.
    def test_move_names(self):
        self.assertIn("weather-ball", self.moves_for("castform"))

    # Moves this database doesn't have are skipped.
    def test_unknown_moves(self):
        learnsets = {"castform": {"learnset": {"notamove": ["9M"], "ember": ["9M"]}}}
        names = {to_id(move): move for move in Moves.objects.values_list("name", flat=True)}
        self.assertEqual(showdown_moves("castform", learnsets, SD_POKEDEX, names), {"ember"})

    # Showdown's form names like Indeedee-F are found.
    def test_showdown_name(self):
        self.assertEqual(self.moves_for("indeedee-female"), {"psychic"})

    # Regular forms are found by the Pokémon's name, like Landorus for landorus-incarnate.
    def test_regular_form_name(self):
        self.assertEqual(self.moves_for("landorus-incarnate"), {"earthquake"})

    # A battle-only form with no list uses its regular form's, like Meloetta-Pirouette.
    def test_base_species_fallback(self):
        self.assertEqual(showdown_sources("meloettapirouette", {"meloetta": {"learnset": {"relicsong": ["9S"]}}}, SD_POKEDEX), {"relicsong": ["9S"]})

    # A Pokémon with no Showdown moves gets nothing extra.
    def test_no_moves(self):
        self.assertEqual(self.moves_for("snorlax"), set())

    # The import adds Showdown's moves to PokeAPI's.
    def test_import_adds(self):
        self.import_moves()
        self.assertEqual(self.saved("rotom-wash"), {"tackle", "hydro-pump", "thunderbolt", "volt-switch"})

    # The import keeps PokeAPI's moves that Showdown doesn't list.
    def test_import_keeps_pokeapi(self):
        self.import_moves()
        self.assertIn("tackle", self.saved("castform"))

    # The import gets Showdown's data once, with a 60 second timeout.
    def test_import_fetches_showdown_once(self):
        urls = self.import_moves("--forms-only")
        self.assertEqual((urls.count(SHOWDOWN_LEARNSETS), urls.count(SHOWDOWN_POKEDEX)), (1, 1))

    # --showdown-only doesn't ask PokeAPI again.
    def test_showdown_only_no_pokeapi(self):
        self.assertEqual(self.import_moves("--showdown-only"), [SHOWDOWN_LEARNSETS, SHOWDOWN_POKEDEX])

    # --showdown-only keeps the saved moves and adds Showdown's.
    def test_showdown_only_keeps_saved(self):
        before = self.saved("castform")
        self.import_moves("--showdown-only")
        self.assertEqual(self.saved("castform"), before | {"weather-ball", "ember"})

    # --showdown-only never takes a move away.
    def test_showdown_only_never_removes(self):
        before = {learnset.species_id: set(learnset.moves) for learnset in Learnset.objects.all()}
        self.import_moves("--showdown-only")
        self.assertTrue(all(before[learnset.species_id] <= set(learnset.moves) for learnset in Learnset.objects.all()))

    # Moves are saved in order.
    def test_sorted(self):
        self.import_moves("--showdown-only")
        moves = Learnset.objects.get(species_id=Species.objects.get(name="rotom-wash").pokedex_id).moves
        self.assertEqual(moves, sorted(moves))

    # If Showdown is down, the import stops before changing anything.
    def test_showdown_error(self):
        before = self.saved("castform")
        with patch("pokedata.management.commands.import_learnset.requests.get", return_value=fake_response({}, error=True)):
            with self.assertRaises(requests.HTTPError):
                call_command("import_learnset", "--showdown-only")
        self.assertEqual(self.saved("castform"), before)

    # The saved data now has the moves PokeAPI was missing, like Castform's Ember.
    def test_saved_castform(self):
        self.assertIn("ember", self.saved("castform"))

    # Kecleon can use Fire Punch.
    def test_saved_kecleon(self):
        self.assertIn("fire-punch", self.saved("kecleon"))

    # Spinda can use Helping Hand.
    def test_saved_spinda(self):
        self.assertIn("helping-hand", self.saved("spinda"))

    # Deoxys-Attack gets Deoxys's moves, like Calm Mind.
    def test_saved_deoxys_attack(self):
        self.assertIn("calm-mind", self.saved("deoxys-attack"))

    # Galarian Stunfisk can use Crunch.
    def test_saved_stunfisk_galar(self):
        self.assertIn("crunch", self.saved("stunfisk-galar"))

    # Indeedee-F still can't use Expanding Force, since it only learns it in Sword and Shield.
    def test_saved_indeedee_female(self):
        self.assertNotIn("expanding-force", self.saved("indeedee-female"))

    # A newly added move works in the team builder.
    def test_team_builder(self):
        slot = self.client.get(reverse("team_builder"), {"pokemon_1": "spinda", "move1_1": "helping-hand"}).context["slots"][0]
        self.assertEqual(slot["errors"], [])

    # A newly added move works in the calc.
    def test_calc_page(self):
        response = self.client.get(reverse("damage_calculator"), {"attacker_pokemon": "kecleon", "move": "fire-punch", "defender_pokemon": "snorlax"})
        self.assertEqual(response.context["result"], make_calc("kecleon", "snorlax", "fire-punch").calculate())

    # Quick calc accepts a newly added move.
    def test_quick_calc(self):
        path, params = link_parts(build_link(battle([said("Kecleon")], [said("Snorlax")], "Kecleon", "Fire Punch")))
        self.assertEqual(params["move"], "fire-punch")


class QuickCalcFormNameTests(TestCase):
    fixtures = ["pokedata"]

    def attacker(self, name, item=""):
        params = link_parts(build_link(battle([said(name, item=item)], [said("Snorlax")], name)))[1]
        return params["attacker_pokemon"], params["attacker_item"]

    # A Mega's name brings its stone, and still counts as the attacker.
    def test_mega_name(self):
        params = link_parts(build_link(battle([said("Venusaur"), said("Charizard-Mega-Y")], [said("Snorlax")], "Charizard-Mega-Y", "Heat Wave")))[1]
        self.assertEqual((params["pokemon_1"], params["item_1"]), ("charizard", "charizardite-y"))

    # "Mega Kangaskhan" works the other way round too.
    def test_mega_first(self):
        self.assertEqual(self.attacker("Mega Kangaskhan"), ("kangaskhan", "kangaskhanite"))

    # Dialga-Origin is Dialga with the Adamant Crystal, and the calc page takes it.
    def test_item_form(self):
        self.assertEqual(self.attacker("Dialga-Origin"), ("dialga", "adamant-crystal"))
        url = build_link(battle([said("Dialga-Origin")], [said("Snorlax")], "Dialga-Origin", "Roar of Time"))
        self.assertIsNotNone(self.client.get(url).context["result"])

    # "Alolan Ninetales" is the Alola form, not Kanto's.
    def test_regional_word(self):
        self.assertEqual(self.attacker("Alolan Ninetales")[0], "ninetales-alola")

    # The item the user said beats the one from the name.
    def test_said_item_wins(self):
        self.assertEqual(self.attacker("Charizard-Mega-Y", item="Leftovers"), ("charizard", "leftovers"))


class QuickCalcHpTests(TestCase):
    fixtures = ["pokedata"]

    # The singles link's params.
    def build(self, yours, enemy, attacker="Garchomp", move="Earthquake", target=""):
        return link_parts(build_link(battle(yours, enemy, attacker, move, target)))[1]

    # The doubles link's params.
    def doubles(self, yours, enemy, attacker="Garchomp", move="Earthquake"):
        return link_parts(build_link(battle(yours, enemy, attacker, move, format="doubles")))[1]

    # The link for a battle that Groq reads, with only a Groq key.
    def groq_link(self, reply):
        with override_settings(QUICK_CALC_KEYS={"groq": "q-key"}), patch("pokedata.quick_calc.requests.post", return_value=fake_post(reply=openai_reply(json.dumps(reply)))):
            return quick_link("Garchomp vs Steelix 50% hp")

    # The AI is asked for each Pokémon's HP.
    def test_schema_has_hp(self):
        self.assertIn("hp", POKEMON["properties"])
        self.assertIn("hp", POKEMON["required"])

    # HP comes back as a whole number.
    def test_schema_integer(self):
        self.assertEqual(POKEMON["properties"]["hp"], {"type": "integer"})

    # The prompt explains HP with an example.
    def test_prompt_mentions_hp(self):
        self.assertIn('50 for "50% hp"', SYSTEM)

    # The prompt says to use full HP when the user didn't say.
    def test_prompt_default_full(self):
        self.assertIn("Use 100 if the user didn't say", SYSTEM)

    # The defender's HP goes in its HP % box.
    def test_defender_hp(self):
        self.assertEqual(self.build([said("Garchomp")], [said("Steelix", hp=50)])["defender_hp_percent"], "50")

    # The attacker's HP goes in its HP % box.
    def test_attacker_hp(self):
        self.assertEqual(self.build([said("Garchomp", hp=30)], [said("Steelix")])["attacker_hp_percent"], "30")

    # Both sides can have their own HP.
    def test_both_sides(self):
        params = self.build([said("Garchomp", hp=30)], [said("Steelix", hp=75)])
        self.assertEqual((params["attacker_hp_percent"], params["defender_hp_percent"]), ("30", "75"))

    # Full HP is left out of the link.
    def test_full_left_out(self):
        params = self.build([said("Garchomp")], [said("Steelix")])
        self.assertNotIn("attacker_hp_percent", params)
        self.assertNotIn("defender_hp_percent", params)

    # An AI that doesn't send HP means full HP.
    def test_missing_hp(self):
        steelix = said("Steelix")
        del steelix["hp"]
        self.assertNotIn("defender_hp_percent", self.build([said("Garchomp")], [steelix]))

    # Over 100 is cut down to full HP.
    def test_over_100(self):
        self.assertNotIn("defender_hp_percent", self.build([said("Garchomp")], [said("Steelix", hp=150)]))

    # 0 means the AI didn't know, so full HP.
    def test_zero(self):
        self.assertNotIn("defender_hp_percent", self.build([said("Garchomp")], [said("Steelix", hp=0)]))

    # Negative HP is ignored.
    def test_negative(self):
        self.assertNotIn("defender_hp_percent", self.build([said("Garchomp")], [said("Steelix", hp=-20)]))

    # Text instead of a number is ignored.
    def test_text(self):
        self.assertNotIn("defender_hp_percent", self.build([said("Garchomp")], [said("Steelix", hp="half")]))

    # A blank HP is ignored.
    def test_none(self):
        self.assertNotIn("defender_hp_percent", self.build([said("Garchomp")], [said("Steelix", hp=None)]))

    # A decimal is rounded down to a whole percent.
    def test_decimal(self):
        self.assertEqual(self.build([said("Garchomp")], [said("Steelix", hp=33.7)])["defender_hp_percent"], "33")

    # 1% is the lowest.
    def test_one_percent(self):
        self.assertEqual(self.build([said("Garchomp")], [said("Steelix", hp=1)])["defender_hp_percent"], "1")

    # 99% still counts as hurt.
    def test_99(self):
        self.assertEqual(self.build([said("Garchomp")], [said("Steelix", hp=99)])["defender_hp_percent"], "99")

    # HP stays with its Pokémon when the sides get swapped.
    def test_follows_swap(self):
        params = self.build([said("Steelix", hp=50)], [said("Garchomp")])
        self.assertEqual((params["defender_pokemon"], params["defender_hp_percent"]), ("steelix", "50"))

    # HP goes with its enemy, not the first one.
    def test_follows_target(self):
        params = self.build([said("Garchomp")], [said("Kingambit"), said("Steelix", hp=40)], target="Steelix")
        self.assertEqual((params["pokemon_e2"], params["hp_percent_e2"]), ("steelix", "40"))
        self.assertNotIn("hp_percent_e1", params)

    # Doubles puts an enemy's HP in its slot.
    def test_doubles_enemy(self):
        params = self.doubles([said("Garchomp")], [said("Dragonite"), said("Heatran", hp=50)])
        self.assertEqual(params["hp_percent_e2"], "50")
        self.assertNotIn("hp_percent_e1", params)

    # Doubles puts your Pokémon's HP in its slot.
    def test_doubles_yours(self):
        self.assertEqual(self.doubles([said("Garchomp", hp=25)], [said("Dragonite")])["hp_percent_1"], "25")

    # The attacker moves to slot 1 with its HP.
    def test_doubles_attacker_slot(self):
        params = self.doubles([said("Incineroar"), said("Garchomp", hp=60)], [said("Dragonite")])
        self.assertEqual((params["pokemon_1"], params["hp_percent_1"]), ("garchomp", "60"))
        self.assertNotIn("hp_percent_2", params)

    # Full HP is left out in doubles too.
    def test_doubles_full_left_out(self):
        params = self.doubles([said("Garchomp")], [said("Dragonite")])
        self.assertFalse([key for key in params if key.startswith("hp_percent")])

    # The calc page opens with the defender at that HP.
    def test_singles_page(self):
        url = build_link(battle([said("Garchomp")], [said("Steelix", hp=50)], "Garchomp", "Earthquake"))
        result = self.client.get(url).context["result"]
        self.assertEqual(result["defender_hp"], result["defender_max_hp"] * 50 // 100)

    # Low attacker HP sets off Blaze on the calc page.
    def test_singles_page_blaze(self):
        full = build_link(battle([said("Charizard", ability="Blaze")], [said("Venusaur")], "Charizard", "Flamethrower"))
        low = build_link(battle([said("Charizard", ability="Blaze", hp=10)], [said("Venusaur")], "Charizard", "Flamethrower"))
        self.assertGreater(self.client.get(low).context["result"]["max_damage"], self.client.get(full).context["result"]["max_damage"])

    # The doubles page opens with the enemy at that HP.
    def test_doubles_page(self):
        def heatran_hp(hp):
            url = build_link(battle([said("Garchomp")], [said("Dragonite"), said("Heatran", hp=hp)], "Garchomp", "Earthquake", format="doubles"))
            attacker = self.client.get(url).context["results"]["attackers"][0]
            column = [target["slot"] for target in attacker["targets"]].index("e2")
            return attacker["moves"][0]["cells"][column]["result"]["defender_hp"]
        self.assertEqual(heatran_hp(50), heatran_hp(100) * 50 // 100)

    # Groq's HP makes it into the link.
    def test_groq(self):
        url = self.groq_link(battle([said("Garchomp")], [said("Steelix", hp=50)], "Garchomp", "Earthquake"))
        self.assertEqual(link_parts(url)[1]["defender_hp_percent"], "50")

    # The Quick calc box returns a link with the HP.
    @override_settings(QUICK_CALC=True, QUICK_CALC_KEYS={"groq": "q-key"})
    def test_endpoint(self):
        reply = openai_reply(json.dumps(battle([said("Garchomp")], [said("Steelix", hp=50)], "Garchomp", "Earthquake")))
        with patch("pokedata.quick_calc.requests.post", return_value=fake_post(reply=reply)):
            url = self.client.post(reverse("quick_calc"), {"text": "Garchomp Earthquake on Steelix at 50% hp"}).json()["url"]
        self.assertEqual(link_parts(url)[1]["defender_hp_percent"], "50")

    # "Garchomp vs Steelix 50% hp" with no move uses Garchomp's set and keeps the HP.
    def test_no_move(self):
        params = link_parts(self.groq_link(battle([said("Garchomp")], [said("Steelix", hp=50)], "Garchomp")))[1]
        self.assertEqual((params["defender_pokemon"], params["defender_hp_percent"]), ("steelix", "50"))
        self.assertTrue(params["move"])

    # HP doesn't change anything else in the link.
    def test_rest_unchanged(self):
        full = self.build([said("Garchomp")], [said("Steelix")])
        hurt = self.build([said("Garchomp")], [said("Steelix", hp=50)])
        del hurt["defender_hp_percent"]
        self.assertEqual(full, hurt)


class QuickCalcDoublesFixTests(TestCase):
    fixtures = ["pokedata"]
    NO_SET = ("beedrill", "bulbasaur", "seel")

    # Pokémon without a common set, so they need their own moves.
    @classmethod
    def setUpTestData(cls):
        CommonSet.objects.filter(name__in=cls.NO_SET).delete()

    # The link's page and params.
    def build(self, yours, enemy, attacker="Flutter Mane", move="", format="singles"):
        return link_parts(build_link(battle(yours, enemy, attacker, move, format=format)))

    # A slot's moves in a doubles link.
    def slot_moves(self, params, slot):
        return [params[f"move{number}_{slot}"] for number in range(1, 5) if f"move{number}_{slot}" in params]

    # The AI's reply for Groq, with only a Groq key.
    def groq(self, reply):
        return override_settings(QUICK_CALC=True, QUICK_CALC_KEYS={"groq": "q-key"}), patch("pokedata.quick_calc.requests.post", return_value=fake_post(reply=openai_reply(json.dumps(reply))))

    # Two of yours is doubles, even if the AI said singles.
    def test_two_yours(self):
        self.assertEqual(self.build([said("Flutter Mane"), said("Pikachu")], [said("Garchomp")])[0], reverse("doubles_calculator"))

    # Two enemies is doubles, even if the AI said singles.
    def test_two_enemies(self):
        self.assertEqual(self.build([said("Flutter Mane")], [said("Garchomp"), said("Kingambit")])[0], reverse("doubles_calculator"))

    # Two on each side is doubles.
    def test_two_each(self):
        self.assertEqual(self.build([said("Flutter Mane"), said("Pikachu")], [said("Garchomp"), said("Kingambit")])[0], reverse("doubles_calculator"))

    # One on each side stays singles.
    def test_one_each(self):
        self.assertEqual(self.build([said("Flutter Mane")], [said("Garchomp")], move="Moonblast")[0], reverse("damage_calculator"))

    # One on each side still goes to doubles when the user said doubles.
    def test_one_each_doubles(self):
        self.assertEqual(self.build([said("Flutter Mane")], [said("Garchomp")], format="doubles")[0], reverse("doubles_calculator"))

    # Blank Pokémon from the AI don't count as a second Pokémon.
    def test_blank_not_counted(self):
        self.assertEqual(self.build([said("Flutter Mane"), said("")], [said("Garchomp")], move="Moonblast")[0], reverse("damage_calculator"))

    # The attacker still goes in slot 1.
    def test_attacker_slot(self):
        params = self.build([said("Pikachu"), said("Flutter Mane")], [said("Garchomp")])[1]
        self.assertEqual((params["pokemon_1"], params["pokemon_2"]), ("flutter-mane", "pikachu"))

    # HP stays with its Pokémon.
    def test_hp_kept(self):
        params = self.build([said("Flutter Mane"), said("Pikachu")], [said("Garchomp", hp=50)])[1]
        self.assertEqual(params["hp_percent_e1"], "50")

    # Enemies with a common set get its moves.
    def test_enemy_common_moves(self):
        params = self.build([said("Flutter Mane"), said("Pikachu")], [said("Garchomp"), said("Kingambit")])[1]
        self.assertTrue(self.slot_moves(params, "e1") and self.slot_moves(params, "e2"))

    # Only two enemies fit.
    def test_two_slots_max(self):
        params = self.build([said("Flutter Mane"), said("Pikachu")], [said("Garchomp"), said("Kingambit"), said("Incineroar")])[1]
        self.assertNotIn("pokemon_e3", params)
        self.assertNotIn("incineroar", params.values())

    # Up to 4 strongest moves.
    def test_strongest_four(self):
        self.assertEqual(len(strongest_moves(Species.objects.get(name="beedrill"))), 4)

    # No status moves.
    def test_strongest_no_status(self):
        moves = Moves.objects.filter(name__in=strongest_moves(Species.objects.get(name="beedrill")))
        self.assertFalse(moves.filter(damage_class="status").exists())

    # No moves without power.
    def test_strongest_has_power(self):
        self.assertFalse(Moves.objects.filter(name__in=strongest_moves(Species.objects.get(name="seel")), power=None).exists())

    # Same-type moves come first.
    def test_strongest_same_type(self):
        seel = Species.objects.get(name="seel")
        first = Moves.objects.get(name=strongest_moves(seel)[0])
        self.assertIn(first.type, seel.types)

    # Stronger moves come first.
    def test_strongest_order(self):
        powers = [Moves.objects.get(name=name).power for name in strongest_moves(Species.objects.get(name="bulbasaur"))]
        self.assertEqual(powers, sorted(powers, reverse=True))

    # Only moves it can learn.
    def test_strongest_learnable(self):
        bulbasaur = Species.objects.get(name="bulbasaur")
        self.assertLessEqual(set(strongest_moves(bulbasaur)), set(learnable_moves(bulbasaur).values_list("name", flat=True)))

    # Always the same moves.
    def test_strongest_same_twice(self):
        beedrill = Species.objects.get(name="beedrill")
        self.assertEqual(strongest_moves(beedrill), strongest_moves(beedrill))

    # A Pokémon with no moves saved gets none.
    def test_strongest_no_learnset(self):
        species = Species.objects.create(pokedex_id=20010, name="nomoves-test", types=["normal"], height=1, weight=1, base_experience=0,
                                         abilities=["run-away"], stats={}, total_stats=0, sprite="")
        self.assertEqual(strongest_moves(species), [])

    # A common set's moves still win.
    def test_common_set_wins(self):
        garchomp = check_pokemon(said("Garchomp"), species_ids(), [])
        self.assertEqual(garchomp["moves"], CommonSet.objects.get(name="garchomp").moves)

    # No common set means the strongest moves.
    def test_no_set_strongest(self):
        beedrill = check_pokemon(said("Beedrill"), species_ids(), [])
        self.assertEqual(beedrill["moves"], strongest_moves(Species.objects.get(name="beedrill")))

    # Moves the user said come first.
    def test_said_moves_first(self):
        beedrill = check_pokemon(said("Beedrill", moves=["Poison Jab"]), species_ids(), [])
        self.assertEqual(beedrill["moves"][0], "poison-jab")
        self.assertIn(strongest_moves(Species.objects.get(name="beedrill"))[0], beedrill["moves"])

    # Saying only an ability keeps the strongest moves.
    def test_ability_only(self):
        beedrill = check_pokemon(said("Beedrill", ability="Sniper"), species_ids(), [])
        self.assertEqual((beedrill["ability"], beedrill["moves"]), ("sniper", strongest_moves(Species.objects.get(name="beedrill"))))

    # An enemy without a set gets moves in doubles.
    def test_enemy_no_set(self):
        params = self.build([said("Flutter Mane"), said("Pikachu")], [said("Garchomp"), said("Beedrill")])[1]
        self.assertEqual(self.slot_moves(params, "e2"), strongest_moves(Species.objects.get(name="beedrill")))

    # Your Pokémon without a set gets moves in doubles.
    def test_yours_no_set(self):
        params = self.build([said("Flutter Mane"), said("Bulbasaur")], [said("Garchomp")])[1]
        self.assertEqual(len(self.slot_moves(params, "2")), 4)

    # A singles attacker without a set or a move uses its strongest one.
    def test_singles_no_set(self):
        params = self.build([said("Seel")], [said("Garchomp")], attacker="Seel")[1]
        self.assertEqual(params["move"], strongest_moves(Species.objects.get(name="seel"))[0])

    # The doubles page shows the no-set enemy's hits.
    def test_doubles_page(self):
        path, params = self.build([said("Flutter Mane"), said("Pikachu")], [said("Garchomp"), said("Beedrill")])
        response = self.client.get(path, params)
        attackers = {attacker["slot"]: attacker for attacker in response.context["results"]["attackers"]}
        self.assertTrue(attackers["e2"]["moves"])

    # The no-set slot has no errors on the page.
    def test_doubles_page_no_errors(self):
        path, params = self.build([said("Flutter Mane"), said("Pikachu")], [said("Garchomp"), said("Beedrill")])
        self.assertFalse(self.client.get(path, params).context["form"].errors)

    # Through Groq, a 2v2 that the AI calls singles opens doubles.
    def test_groq_singles_reply(self):
        settings_patch, post_patch = self.groq(battle([said("Flutter Mane"), said("Pikachu")], [said("Garchomp"), said("Kingambit")], "Flutter Mane"))
        with settings_patch, post_patch:
            self.assertEqual(link_parts(quick_link("flutter mane pikachu vs garchomp kingambit"))[0], reverse("doubles_calculator"))

    # The Quick calc box gives the doubles link with every enemy's moves.
    def test_endpoint(self):
        settings_patch, post_patch = self.groq(battle([said("Flutter Mane"), said("Pikachu")], [said("Garchomp"), said("Beedrill")], "Flutter Mane"))
        with settings_patch, post_patch:
            url = self.client.post(reverse("quick_calc"), {"text": "flutter mane pikachu vs garchomp beedrill"}).json()["url"]
        path, params = link_parts(url)
        self.assertEqual(path, reverse("doubles_calculator"))
        self.assertTrue(self.slot_moves(params, "e1") and self.slot_moves(params, "e2"))

    # Three of yours keeps the attacker and the first ally.
    def test_three_yours(self):
        params = self.build([said("Pikachu"), said("Garchomp"), said("Flutter Mane")], [said("Kingambit")])[1]
        self.assertEqual((params["pokemon_1"], params["pokemon_2"]), ("flutter-mane", "pikachu"))
        self.assertNotIn("garchomp", params.values())


class QuickCalcTidyTests(TestCase):
    fixtures = ["pokedata"]
    GOOD = battle([said("Garchomp")], [said("Kingambit")], "Garchomp", "Earthquake")

    # The good battle with one key changed.
    def changed(self, key, value):
        return {**self.GOOD, key: value}

    # The good battle with one of Garchomp's keys changed.
    def garchomp(self, key, value):
        return {**self.GOOD, "yours": [{**said("Garchomp"), key: value}]}

    # Reads a battle from a faked Groq reply. Returns the link, or the message.
    def read(self, reply, keys=None):
        posts = [fake_post(reply=openai_reply(json.dumps(r))) for r in (reply if isinstance(reply, tuple) else (reply,))]
        with override_settings(QUICK_CALC_KEYS=keys or {"groq": "q-key"}), patch("pokedata.quick_calc.requests.post", side_effect=posts):
            try:
                return quick_link("Garchomp Earthquake on Kingambit")
            except QuickCalcError as error:
                return str(error)

    # Moves as one string are empty, not one move per letter.
    def test_moves_string(self):
        self.assertEqual(tidy(self.garchomp("moves", "Earthquake"))["yours"][0]["moves"], [])

    # A side that's null asks for one on each side.
    def test_read_null_side(self):
        self.assertEqual(self.read({**self.GOOD, "enemy": None}), "Name at least one Pokémon on each side.")

    # A reply that isn't a battle goes to the next AI.
    def test_next_ai(self):
        url = self.read(([self.GOOD], self.GOOD), keys={"groq": "q-key", "open_router": "o-key"})
        self.assertTrue(url.startswith(reverse("damage_calculator")))

    # HP of true isn't 1%.
    def test_hp_true(self):
        self.assertNotIn("hp_percent", self.read(self.changed("enemy", [said("Kingambit", hp=True)])))

    # The Quick calc box answers a bad reply with a message, not a crash.
    @override_settings(QUICK_CALC=True, QUICK_CALC_KEYS={"groq": "q-key"})
    def test_endpoint(self):
        with patch("pokedata.quick_calc.requests.post", return_value=fake_post(reply=openai_reply(json.dumps(["nope"])))):
            response = self.client.post(reverse("quick_calc"), {"text": "Garchomp Earthquake on Kingambit"})
        self.assertEqual((response.status_code, response.json()["error"]), (400, UNREADABLE))


class QuickCalcNoItemTests(TestCase):
    fixtures = ["pokedata"]

    # The link's params for a battle.
    def params(self, yours, enemy, format="singles"):
        return link_parts(build_link(battle(yours, enemy, format=format)))[1]

    # "none" clears the common set's item.
    def test_none(self):
        self.assertEqual(self.params([said("Garchomp", item="none")], [said("Kingambit")])["attacker_item"], "")

    # Other ways of saying it work too.
    def test_no_item(self):
        self.assertEqual(self.params([said("Garchomp", item="No Item")], [said("Kingambit")])["attacker_item"], "")

    # It works for the enemy in doubles.
    def test_doubles_enemy(self):
        params = self.params([said("Garchomp")], [said("Kingambit", item="nothing"), said("Rillaboom")], "doubles")
        self.assertEqual((params["item_e1"], params["item_e2"]), ("", "assault-vest"))

    # A blank item still uses the common set's.
    def test_blank_keeps_set(self):
        self.assertEqual(self.params([said("Garchomp")], [said("Kingambit")])["attacker_item"], "life-orb")

    # The AI is told to send "none" only when the user said so.
    def test_prompt(self):
        self.assertIn('Only use "none" when the user said the Pokémon holds nothing', SYSTEM)


class MirrorArmorTests(TestCase):
    fixtures = ["pokedata"]
    BATTLE = {"pokemon_1": "incineroar", "ability_1": "intimidate", "move1_1": "flare-blitz", "pokemon_2": "clefairy",
              "pokemon_e1": "corviknight", "ability_e1": "mirror-armor", "move1_e1": "brave-bird", "pokemon_e2": "heatran"}

    # The battle's effect lines and Atk stages, with some fields changed.
    def run_battle(self, **changes):
        form = form_from_query(QueryDict(urlencode({**self.BATTLE, **changes})), DoublesForm)
        on_field = dict(ready_slots(form, DoublesForm.YOUR_SLOTS, form.cleaned_data["team"]) + ready_slots(form, DoublesForm.ENEMY_SLOTS, form.cleaned_data["enemy_team"]))
        boosts, effects = intimidate(form.cleaned_data, on_field)
        return effects, {slot: stages["attack"] for slot, stages in boosts.items()}

    # Mirror Armor bounces the drop back onto the Intimidate user.
    def test_bounces(self):
        effects, attack = self.run_battle()
        self.assertIn("Your Incineroar's Intimidate bounces off enemy Corviknight's Mirror Armor and lowers your Incineroar's Atk by 1.", effects)
        self.assertEqual((attack["e1"], attack["1"]), (0, -1))

    # The other foe still loses Atk as usual.
    def test_other_foe(self):
        effects, attack = self.run_battle()
        self.assertIn("Your Incineroar's Intimidate lowers enemy Heatran's Atk by 1.", effects)
        self.assertEqual(attack["e2"], -1)

    # Two Intimidate users each get their own drop back, and Corviknight never loses Atk.
    def test_two_intimidates(self):
        attack = self.run_battle(pokemon_2="gyarados", ability_2="intimidate")[1]
        self.assertEqual((attack["1"], attack["2"], attack["e1"], attack["e2"]), (-1, -1, 0, -2))

    # Clear Amulet on the Intimidate user stops the bounced drop.
    def test_clear_amulet(self):
        effects, attack = self.run_battle(item_1="clear-amulet")
        self.assertIn("Your Incineroar's Intimidate bounces off enemy Corviknight's Mirror Armor and doesn't affect your Incineroar (Clear Amulet).", effects)
        self.assertEqual(attack["1"], 0)

    # The bounced drop weakens Incineroar's Flare Blitz on the page.
    def test_damage(self):
        def flare_blitz(ability):
            response = self.client.get(reverse("doubles_calculator"), {**self.BATTLE, "ability_e1": ability})
            attacker = next(attacker for attacker in response.context["results"]["attackers"] if attacker["slot"] == "1")
            return attacker["moves"][0]["cells"][0]["result"]["max_damage"]
        self.assertLess(flare_blitz("mirror-armor"), flare_blitz("pressure"))


@override_settings(QUICK_CALC=True, VOICE=True, QUICK_CALC_KEYS={"groq": "q-key"})
class QuickCalcVoiceTests(TestCase):
    fixtures = ["pokedata"]

    # Posts a recording to Quick calc with Groq's replies faked: what it heard, then the battle.
    def speak(self, heard, audio=b"voice"):
        replies = [fake_post(reply={"text": heard}), fake_post(reply=openai_reply(json.dumps(battle([said("Garchomp")], [said("Kingambit")], "Garchomp", "Earthquake"))))]
        with patch("pokedata.quick_calc.requests.post", side_effect=replies) as post:
            response = self.client.post(reverse("quick_calc"), {"text": "", "audio": SimpleUploadedFile("voice.webm", audio, content_type="audio/webm")})
        return response, post

    # A recording opens the calc and sends back what it heard for the box.
    def test_opens_calc(self):
        data = self.speak("Garchomp Earthquake on Kingambit")[0].json()
        self.assertEqual(data["text"], "Garchomp Earthquake on Kingambit")
        self.assertEqual(link_parts(data["url"])[1]["attacker_pokemon"], "garchomp")

    # The recording goes to Groq's speech-to-text model, then the text goes to the battle AI.
    def test_sends_to_groq(self):
        post = self.speak("Garchomp Earthquake on Kingambit")[1]
        speech, chat = post.call_args_list
        self.assertEqual((speech.args[0], speech.kwargs["data"]["model"]), ("https://api.groq.com/openai/v1/audio/transcriptions", VOICE_MODEL))
        self.assertEqual(chat.kwargs["json"]["messages"][1]["content"], "Garchomp Earthquake on Kingambit")

    # Silence asks the user to try again.
    def test_silence(self):
        response = self.speak("  ")[0]
        self.assertEqual((response.status_code, response.json()["error"]), (400, UNHEARD))

    # A recording over the limit is turned away without calling Groq.
    def test_too_long(self):
        response, post = self.speak("Garchomp", audio=b"x" * (MAX_AUDIO + 1))
        self.assertEqual(response.status_code, 400)
        post.assert_not_called()

    # The mic button only shows up with a Groq key.
    def test_mic_button(self):
        self.assertContains(self.client.get(reverse("damage_calculator")), 'id="quick-calc-mic"')
        with override_settings(VOICE=False):
            self.assertNotContains(self.client.get(reverse("damage_calculator")), 'id="quick-calc-mic"')

    # Groq's limit shows the busy message.
    def test_busy(self):
        with patch("pokedata.quick_calc.requests.post", return_value=fake_post(status=429)):
            response = self.client.post(reverse("quick_calc"), {"audio": SimpleUploadedFile("voice.webm", b"voice", content_type="audio/webm")})
        self.assertEqual(response.json()["error"], BUSY)

    # Groq being down shows the down message.
    def test_down(self):
        with patch("pokedata.quick_calc.requests.post", return_value=fake_post(status=500, reply={})):
            response = self.client.post(reverse("quick_calc"), {"audio": SimpleUploadedFile("voice.webm", b"voice", content_type="audio/webm")})
        self.assertEqual(response.json()["error"], DOWN)

    # A long recording's text is cut to the box's limit.
    def test_long_text_cut(self):
        self.assertEqual(len(self.speak("Garchomp " * 100)[0].json()["text"]), MAX_LENGTH)

    # When the battle can't be read, the box still shows what was heard so it can be fixed.
    def test_error_keeps_text(self):
        replies = [fake_post(reply={"text": "Garchomp versus"}), fake_post(reply=openai_reply(json.dumps(battle([said("Garchomp")], []))))]
        with patch("pokedata.quick_calc.requests.post", side_effect=replies):
            data = self.client.post(reverse("quick_calc"), {"audio": SimpleUploadedFile("voice.webm", b"voice", content_type="audio/webm")}).json()
        self.assertEqual((data["error"], data["text"]), ("Name at least one Pokémon on each side.", "Garchomp versus"))

    # Without a Groq key a recording is ignored and the typed text is used.
    def test_voice_off(self):
        reply = fake_post(reply=openai_reply(json.dumps(battle([said("Garchomp")], [said("Kingambit")], "Garchomp", "Earthquake"))))
        with override_settings(VOICE=False), patch("pokedata.quick_calc.requests.post", return_value=reply) as post:
            response = self.client.post(reverse("quick_calc"), {"text": "Garchomp Earthquake on Kingambit", "audio": SimpleUploadedFile("voice.webm", b"voice")})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("audio/transcriptions", post.call_args.args[0])

    # Whisper is told it's English and about Pokémon, with the recording attached.
    def test_whisper_request(self):
        speech = self.speak("Garchomp Earthquake on Kingambit")[1].call_args_list[0]
        self.assertEqual((speech.kwargs["data"]["language"], speech.kwargs["files"]["file"][:2]), ("en", ("voice.webm", b"voice")))
        self.assertIn("Pokémon", speech.kwargs["data"]["prompt"])

    # Typing still works and sends the text back too.
    def test_typed(self):
        reply = fake_post(reply=openai_reply(json.dumps(battle([said("Garchomp")], [said("Kingambit")], "Garchomp", "Earthquake"))))
        with patch("pokedata.quick_calc.requests.post", return_value=reply):
            data = self.client.post(reverse("quick_calc"), {"text": "Garchomp Earthquake on Kingambit"}).json()
        self.assertEqual((data["text"], link_parts(data["url"])[1]["move"]), ("Garchomp Earthquake on Kingambit", "earthquake"))


@override_settings(QUICK_CALC=True, VOICE=True, QUICK_CALC_KEYS={"groq": "q-key"})
class QuickCalcRejectedTests(TestCase):
    fixtures = ["pokedata"]
    GOOD = battle([said("Garchomp")], [said("Kingambit")], "Garchomp", "Earthquake")

    # Posts a recording with Groq turning it down.
    def speak(self, message):
        with patch("pokedata.quick_calc.requests.post", return_value=fake_post(status=400, reply={"error": {"message": message}})):
            return self.client.post(reverse("quick_calc"), {"audio": SimpleUploadedFile("voice.webm", b"", content_type="audio/webm")})

    # An empty recording asks the user to try again, not that Quick calc is down.
    def test_empty(self):
        response = self.speak("file is empty")
        self.assertEqual((response.status_code, response.json()["error"]), (400, UNHEARD))

    # A recording that's too short does the same.
    def test_too_short(self):
        self.assertEqual(self.speak("Audio file is too short.").json()["error"], UNHEARD)

    # A battle AI turning down the text still says Quick calc is down.
    def test_battle_ai_rejects(self):
        with patch("pokedata.quick_calc.requests.post", return_value=fake_post(status=400, reply={})):
            response = self.client.post(reverse("quick_calc"), {"text": "Garchomp Earthquake on Kingambit"})
        self.assertEqual(response.json()["error"], DOWN)

    # A battle AI turning down the text moves on to the next AI.
    @override_settings(QUICK_CALC_KEYS={"groq": "q-key", "open_router": "o-key"})
    def test_next_ai(self):
        replies = [fake_post(status=400, reply={}), fake_post(reply=openai_reply(json.dumps(self.GOOD)))]
        with patch("pokedata.quick_calc.requests.post", side_effect=replies):
            response = self.client.post(reverse("quick_calc"), {"text": "Garchomp Earthquake on Kingambit"})
        self.assertEqual(response.status_code, 200)

    # Pressing Quick calc while recording stops the recording instead of sending twice.
    def test_submit_stops_recording(self):
        page = self.client.get(reverse("damage_calculator")).content.decode()
        submit = page[page.index('form.addEventListener("submit"'):]
        self.assertLess(submit.index("recorder.stop()"), submit.index("send(new FormData(form))"))


class AbilityWeatherTests(TestCase):
    fixtures = ["pokedata"]

    # Weather and terrain the Pokémon set. Each is a name or (name, ability, item).
    def field(self, *pokemon):
        pokemon = [(said, None, None) if isinstance(said, str) else said for said in pokemon]
        return field_from_abilities([(Species.objects.get(name=name), ability, item, None) for name, ability, item in pokemon])

    # The slower Pokémon's weather stays, and terrain comes in too.
    def test_slower_weather_stays(self):
        self.assertEqual(self.field("kyogre", "tyranitar", ("rillaboom", "grassy-surge", None)), ("sandstorm", "grassy-terrain"))

    # Primal Kyogre's heavy rain can't be replaced by a slower Pokémon's Drizzle.
    def test_primal_weather_stays(self):
        self.assertEqual(self.field(("kyogre", None, "blue-orb"), "pelipper"), ("heavy-rain", None))

    # Rayquaza's Air Lock means no weather.
    def test_air_lock(self):
        self.assertEqual(self.field("kyogre", "groudon", "rayquaza"), (None, None))

    # Blank weather uses Kyogre's rain, but a picked weather wins.
    def test_calc_page(self):
        page = {"attacker_pokemon": "kyogre", "move": "surf", "defender_pokemon": "incineroar"}
        response = self.client.get(reverse("damage_calculator"), page)
        self.assertEqual(response.context["result"], make_calc("kyogre", "incineroar", "surf", weather="rain").calculate())
        self.assertIn("in Rain", response.context["description"])
        response = self.client.get(reverse("damage_calculator"), {**page, "weather": "sun"})
        self.assertEqual(response.context["result"], make_calc("kyogre", "incineroar", "surf", weather="sun").calculate())

    # Quick calc passes on weather and terrain, and drops unknown ones.
    def test_quick_calc_field(self):
        _, params = link_parts(build_link(battle([said("Rillaboom")], [said("Incineroar")], move="Grassy Glide", weather="rain", terrain="grassy-terrain")))
        self.assertEqual((params["weather"], params["terrain"]), ("rain", "grassy-terrain"))
        _, params = link_parts(build_link(battle([said("Rillaboom")], [said("Incineroar")], move="Grassy Glide", weather="acid-rain")))
        self.assertNotIn("weather", params)


class AbilityOrderTests(TestCase):
    fixtures = ["pokedata"]

    # Abilities are saved in slot order even if PokeAPI lists them out of order.
    def test_import_uses_slot_order(self):
        Species.objects.all().delete()
        charizard = fake_pokemon(6, "charizard", abilities=("blaze", "solar-power"))
        charizard["abilities"].reverse()
        run_import("import_species", fake_pokemon, {"6": fake_response(charizard), FORMS_LIST: fake_response({"results": []})})
        self.assertEqual(Species.objects.get(name="charizard").abilities, ["blaze", "solar-power"])

    # The saved data has each Pokémon's regular ability first and its hidden ability last.
    def test_regular_ability_first(self):
        abilities = {name: Species.objects.get(name=name).abilities for name in ("bulbasaur", "politoed", "tapu-koko", "tornadus-incarnate")}
        self.assertEqual(abilities, {"bulbasaur": ["overgrow", "chlorophyll"], "politoed": ["water-absorb", "damp", "drizzle"], "tapu-koko": ["electric-surge", "telepathy"],
                                     "tornadus-incarnate": ["prankster", "defiant"]})

    # Tapu Koko with no ability picked uses Electric Surge, so the calc is on Electric Terrain.
    def test_tapu_koko_terrain(self):
        response = self.client.get(reverse("damage_calculator"), {"attacker_pokemon": "tapu-koko", "move": "thunderbolt", "defender_pokemon": "incineroar"})
        self.assertIn("on Electric Terrain", response.context["description"])

    # Politoed only makes rain with Drizzle picked.
    def test_politoed_drizzle_picked(self):
        page = {"attacker_pokemon": "politoed", "move": "surf", "defender_pokemon": "incineroar"}
        self.assertNotIn("in Rain", self.client.get(reverse("damage_calculator"), page).context["description"])
        self.assertIn("in Rain", self.client.get(reverse("damage_calculator"), {**page, "attacker_ability": "drizzle"}).context["description"])

    # The team matchup grid uses Kyogre's rain, like the calc page its link opens.
    def test_grid_uses_rain(self):
        response = self.client.get(reverse("team_matchups"), {"pokemon_1": "kyogre", "move1_1": "surf", "pokemon_e1": "incineroar", "move1_e1": "flare-blitz"})
        hit = response.context["rows"][0]["cells"][0]["yours"]["result"]
        self.assertEqual(hit["max_damage"], make_calc("kyogre", "incineroar", "surf", weather="rain").calculate()["max_damage"])


class HelpingHandLineTests(TestCase):
    fixtures = ["pokedata"]
    get, results, attacker, cell = DoublesPageTests.get, DoublesPageTests.results, DoublesPageTests.attacker, DoublesPageTests.cell

    # Your Garchomp next to an Indeedee that knows Helping Hand, against Heatran and Incineroar.
    BATTLE = {"pokemon_1": "garchomp", "move1_1": "earthquake", "move2_1": "dragon-claw",
              "pokemon_2": "indeedee-female", "move1_2": "helping-hand", "move2_2": "psychic",
              "pokemon_e1": "heatran", "move1_e1": "heat-wave", "pokemon_e2": "incineroar", "move1_e2": "flare-blitz"}

    # The line under a hit for one support move, or None.
    def line(self, cell, move):
        return next((line for line in cell["support"] if line["move"] == move), None)

    # The HH line is the same damage as ticking Helping Hand for that slot.
    def test_matches_helping_hand_box(self):
        helped = self.line(self.cell(self.results(**self.BATTLE), "Your Garchomp", "Dragon Claw", "Enemy Heatran"), "Helping Hand")
        ticked = self.cell(self.results(**self.BATTLE, helping_hand_1="on"), "Your Garchomp", "Dragon Claw", "Enemy Heatran")
        self.assertEqual((helped["result"]["min_damage"], helped["result"]["max_damage"]), (ticked["result"]["min_damage"], ticked["result"]["max_damage"]))
        self.assertEqual((helped["short"], helped["by"]), ("HH", "Your Indeedee Female"))

    # No lines when the ally has no support moves picked.
    def test_ally_without_support_moves(self):
        results = self.results(**{**self.BATTLE, "move1_2": "psychic", "move2_2": ""})
        self.assertEqual(self.cell(results, "Your Garchomp", "Dragon Claw", "Enemy Heatran")["support"], [])

    # No HH line when the Helping Hand box is already ticked, since the damage already has it.
    def test_box_already_ticked(self):
        results = self.results(**self.BATTLE, helping_hand_1="on")
        self.assertIsNone(self.line(self.cell(results, "Your Garchomp", "Dragon Claw", "Enemy Heatran"), "Helping Hand"))

    # Earthquake on your own ally gets no lines, but it does on the foes.
    def test_not_on_ally_hits(self):
        results = self.results(**self.BATTLE)
        self.assertEqual(self.cell(results, "Your Garchomp", "Earthquake", "Your Indeedee Female")["support"], [])
        self.assertIsNotNone(self.line(self.cell(results, "Your Garchomp", "Earthquake", "Enemy Incineroar"), "Helping Hand"))

    # The page shows the HH tag and a note saying what the ally knows.
    def test_page_shows_line(self):
        response = self.get(**self.BATTLE)
        self.assertContains(response, 'class="helped-tag"')
        self.assertIn("Your Indeedee Female knows Helping Hand.", " ".join(response.context["results"]["effects"]))


class SupportMoveLineTests(TestCase):
    fixtures = ["pokedata"]
    get, results, attacker, cell = DoublesPageTests.get, DoublesPageTests.results, DoublesPageTests.attacker, DoublesPageTests.cell
    line = HelpingHandLineTests.line

    # Your Garchomp next to an Arcanine that knows Howl, against Heatran and Incineroar.
    BATTLE = {"pokemon_1": "garchomp", "move1_1": "dragon-claw", "move2_1": "draco-meteor",
              "pokemon_2": "arcanine", "move1_2": "howl", "move2_2": "flare-blitz",
              "pokemon_e1": "heatran", "move1_e1": "heat-wave", "pokemon_e2": "incineroar", "move1_e2": "flare-blitz"}

    # Howl's line is the damage at +1 Atk.
    def test_howl(self):
        howl = self.line(self.cell(self.results(**self.BATTLE), "Your Garchomp", "Dragon Claw", "Enemy Heatran"), "Howl")
        expected = make_calc("garchomp", "heatran", "dragon-claw").calculate(attacker_boosts={"attack": 1}, doubles=True)
        self.assertEqual((howl["result"]["min_damage"], howl["result"]["max_damage"], howl["guard"]), (expected["min_damage"], expected["max_damage"], False))

    # Howl doesn't change a special move, so Draco Meteor gets no line.
    def test_no_line_when_damage_is_the_same(self):
        self.assertEqual(self.cell(self.results(**self.BATTLE), "Your Garchomp", "Draco Meteor", "Enemy Heatran")["support"], [])

    # Aromatic Mist lowers special damage and shows as a guard line.
    def test_aromatic_mist(self):
        results = self.results(**{**self.BATTLE, "pokemon_e2": "ribombee", "move1_e2": "aromatic-mist"})
        cell = self.cell(results, "Your Garchomp", "Draco Meteor", "Enemy Heatran")
        mist = self.line(cell, "Aromatic Mist")
        self.assertLess(mist["result"]["max_damage"], cell["result"]["max_damage"])
        self.assertEqual((mist["guard"], mist["by"]), (True, "Enemy Ribombee"))

    # Gear Up only helps Plus and Minus.
    def test_gear_up_needs_plus_or_minus(self):
        battle = {**self.BATTLE, "pokemon_2": "klinklang", "move1_2": "gear-up", "move2_2": ""}
        self.assertEqual(self.cell(self.results(**battle), "Your Garchomp", "Dragon Claw", "Enemy Heatran")["support"], [])
        results = self.results(**{**battle, "pokemon_1": "plusle", "move1_1": "thunderbolt", "move2_1": ""})
        self.assertIsNotNone(self.line(self.cell(results, "Your Plusle", "Thunderbolt", "Enemy Heatran"), "Gear Up"))

    # Coaching boosts both ways. Lines and the note follow the move order.
    def test_coaching_both_ways(self):
        results = self.results(**{**self.BATTLE, "pokemon_2": "machamp", "move1_2": "coaching", "move2_2": "helping-hand"})
        self.assertEqual([line["move"] for line in self.cell(results, "Your Garchomp", "Dragon Claw", "Enemy Heatran")["support"]], ["Coaching", "Helping Hand"])
        self.assertTrue(self.line(self.cell(results, "Enemy Incineroar", "Flare Blitz", "Your Garchomp"), "Coaching")["guard"])
        self.assertIn("Your Machamp knows Coaching, Helping Hand.", " ".join(results["effects"]))


class BadFieldLinkTests(TestCase):
    fixtures = ["pokedata"]
    BATTLE = {"pokemon_1": "kyogre", "move1_1": "surf", "pokemon_e1": "incineroar", "pokemon_e2": "garchomp"}

    def get(self, **values):
        return self.client.get(reverse("doubles_calculator"), {**self.BATTLE, **values})

    # Used to 500 on a weather that isn't in the list.
    def test_bad_weather(self):
        self.assertEqual(self.get(weather="x").status_code, 200)

    # Same for terrain.
    def test_bad_terrain(self):
        self.assertEqual(self.get(terrain="lava").status_code, 200)

    # Bad weather still gets Kyogre's rain.
    def test_bad_weather_uses_ability(self):
        self.assertEqual(self.get(weather="x").context["results"], self.get(weather="rain").context["results"])

    # Bad terrain with no setter means no terrain.
    def test_bad_terrain_is_blank(self):
        self.assertEqual(self.get(terrain="lava").context["results"], self.get().context["results"])

    # Junk in both at once.
    def test_both_junk(self):
        self.assertEqual(self.get(weather="'; drop", terrain="%00").status_code, 200)


class OddAIReplyTests(TestCase):
    TEXT = "Garchomp Earthquake on Kingambit"
    REPLY = battle([said("Garchomp")], [said("Kingambit")], "Garchomp", "Earthquake")

    def read(self, keys, *replies):
        with override_settings(QUICK_CALC_KEYS=keys), patch("pokedata.quick_calc.requests.post", side_effect=[fake_post(reply=reply) for reply in replies]):
            return read_battle(self.TEXT)

    def assertUnreadable(self, keys, reply):
        with self.assertRaises(QuickCalcError) as caught:
            self.read(keys, reply)
        self.assertEqual(str(caught.exception), UNREADABLE)

    # Free models sometimes send null content.
    def test_null_content(self):
        self.assertUnreadable({"groq": "k"}, openai_reply(None))

    # OpenRouter can send an error body with a 200.
    def test_error_body(self):
        self.assertUnreadable({"open_router": "k"}, {"error": {"message": "upstream down"}})

    # An empty choices list.
    def test_no_choices(self):
        self.assertUnreadable({"groq": "k"}, {"choices": []})

    # Gemini with no parts.
    def test_gemini_no_parts(self):
        self.assertUnreadable({"gemini": "k"}, {"candidates": [{"finishReason": "STOP", "content": {}}]})

    # An odd reply moves on to the next AI.
    def test_next_ai(self):
        self.assertEqual(self.read({"gemini": "g", "groq": "k"}, {"candidates": [{"finishReason": "STOP"}]}, openai_reply(json.dumps(self.REPLY))), self.REPLY)


class ShowdownTests(TestCase):
    fixtures = ["pokedata"]
    PASTE = """Chompy (Garchomp) (M) @ Life Orb
Ability: Rough Skin
Level: 50
Tera Type: Steel
EVs: 4 HP / 252 Atk / 252 Spe
Jolly Nature
IVs: 0 SpA
- Earthquake
- Dragon Claw
- Protect
- Rock Slide

Charizard-Mega-Y @ Charizardite Y
Ability: Drought
Level: 100
Modest Nature
- Heat Wave

Landorus-Therian @ King's Rock
Ability: Intimidate
- Stomping Tantrum"""

    def post(self, **values):
        return self.client.post(reverse("showdown_import"), {"text": self.PASTE, "page": "doubles", "side": "enemy", **values})

    # Nickname, gender and Tera are skipped, the rest fills the slot.
    def test_parse_set(self):
        self.assertEqual(parse_team(self.PASTE)[0], {"pokemon": "garchomp", "item": "life-orb", "ability": "rough-skin", "level": 50, "ev_hp": 4, "ev_atk": 252, "ev_spe": 252,
                                                     "nature": "jolly", "iv_spa": 0, "move1": "earthquake", "move2": "dragon-claw", "move3": "protect", "move4": "rock-slide"})

    # A named Mega comes in as the base holding its stone, Level 100 drops to 50, and King's Rock matches.
    def test_parse_mega_and_names(self):
        charizard, landorus = parse_team(self.PASTE)[1:]
        self.assertEqual((charizard["pokemon"], charizard["item"], charizard["level"]), ("charizard", "charizardite-y", 50))
        self.assertEqual((landorus["pokemon"], landorus["item"]), ("landorus-therian", "kings-rock"))
        # Showdown calls Own Tempo Rockruff plain Rockruff.
        self.assertEqual(parse_team("Rockruff\nAbility: Own Tempo")[0]["pokemon"], "rockruff-own-tempo")
        # Item forms come in as the base, and the item brings the form back.
        self.assertEqual(parse_team("Dialga-Origin @ Adamant Crystal")[0], {"pokemon": "dialga", "item": "adamant-crystal"})
        # A mask form's own ability is left to the calc.
        self.assertEqual(parse_team("Ogerpon-Hearthflame @ Hearthflame Mask\nAbility: Mold Breaker")[0], {"pokemon": "ogerpon", "item": "hearthflame-mask"})

    # Doubles' enemy side takes the first two sets, and a blank paste is an error.
    def test_import_view(self):
        params = self.post().json()["params"]
        self.assertEqual({name.rsplit("_", 1)[1] for name in params}, {"e1", "e2"})
        self.assertEqual((params["pokemon_e1"], params["pokemon_e2"]), ("garchomp", "charizard"))
        self.assertEqual(self.post(text=" ").status_code, 400)
        self.assertEqual(self.post(side="both").status_code, 400)

    # The team builder's example team exports in Showdown's format, with default forms by the plain name.
    def test_export(self):
        text = self.client.get(reverse("team_builder")).context["showdown"]["yours"]
        self.assertTrue(text.startswith("Rayquaza\nAbility: Air Lock\nLevel: 50\nEVs: 4 HP / 252 Atk / 252 Spe\nJolly Nature\n- Dragon Ascent"))
        self.assertEqual([export_name(name) for name in ("landorus-incarnate", "urshifu-rapid-strike", "flutter-mane", "giratina-altered")], ["Landorus", "Urshifu-Rapid-Strike", "Flutter Mane", "Giratina"])
        # A Mega Stone holder keeps its own ability, so Showdown takes the set.
        megas = self.client.get(reverse("team_builder"), {"pokemon_1": "charizard", "item_1": "charizardite-y", "pokemon_2": "kangaskhan", "item_2": "kangaskhanite", "ability_2": "scrappy"})
        self.assertEqual(re.findall(r"Ability: (.+)", megas.context["showdown"]["yours"]), ["Blaze", "Scrappy"])

    # Exporting then importing a side gives back the same battle.
    def test_round_trip(self):
        page = self.client.get(reverse("doubles_calculator"))
        params = self.post(text=page.context["showdown"]["enemy"]).json()["params"]
        query = {name: value for name, value in page.context["form"].data.items() if not name.endswith(("_e1", "_e2"))} | params
        self.assertEqual(self.client.get(reverse("doubles_calculator"), query).context["results"], page.context["results"])


class TelepathyTests(TestCase):
    fixtures = ["pokedata"]
    BATTLE = {"pokemon_1": "garchomp", "move1_1": "earthquake", "pokemon_2": "oranguru", "ability_2": "telepathy", "pokemon_e1": "snorlax", "pokemon_e2": "amoonguss"}

    # Max damage from your slot 1's Earthquake on each target.
    def hits(self, **values):
        attacker = self.client.get(reverse("doubles_calculator"), {**self.BATTLE, **values}).context["results"]["attackers"][0]
        return {info["slot"]: cell["result"]["max_damage"] for info, cell in zip(attacker["targets"], attacker["moves"][0]["cells"])}

    # An ally with Telepathy dodges your Earthquake.
    def test_ally_dodges(self):
        self.assertEqual(self.hits()["2"], 0)
        self.assertGreater(self.hits(ability_2="inner-focus")["2"], 0)

    # A foe with Telepathy still gets hit.
    def test_foe_still_hit(self):
        self.assertGreater(self.hits(pokemon_e1="tapu-lele", ability_e1="telepathy")["e1"], 0)

    # Mold Breaker gets through Telepathy.
    def test_mold_breaker(self):
        self.assertGreater(self.hits(pokemon_1="excadrill", ability_1="mold-breaker")["2"], 0)

    # Neutralizing Gas turns Telepathy off.
    def test_neutralizing_gas(self):
        self.assertGreater(self.hits(pokemon_e1="weezing-galar", ability_e1="neutralizing-gas")["2"], 0)

    # The engine only blocks the hit when it's from the partner.
    def test_from_ally_option(self):
        calc = make_calc("garchomp", "oranguru", "earthquake", defender_ability="telepathy")
        self.assertEqual(calc.calculate(doubles=True, from_ally=True)["max_damage"], 0)
        self.assertGreater(calc.calculate(doubles=True)["max_damage"], 0)


class NeutralizingGasTests(TestCase):
    fixtures = ["pokedata"]
    BATTLE = {"pokemon_1": "garchomp", "move1_1": "fire-fang", "pokemon_2": "weezing-galar", "ability_2": "neutralizing-gas",
              "pokemon_e1": "incineroar", "ability_e1": "intimidate", "pokemon_e2": "kyogre", "ability_e2": "drizzle"}

    def page(self, **values):
        return self.client.get(reverse("doubles_calculator"), {**self.BATTLE, **values}).context

    def roll(self, context, target):
        attacker = context["results"]["attackers"][0]
        cells = attacker["moves"][0]["cells"]
        return next(cell for info, cell in zip(attacker["targets"], cells) if info["slot"] == target)["result"]["rolls"]

    # No Intimidate drops under the gas.
    def test_no_intimidate(self):
        effects = self.page()["results"]["effects"]
        self.assertEqual(effects[0], "Your Weezing Galar's Neutralizing Gas: other abilities don't work.")
        self.assertFalse(any("Intimidate" in line for line in effects))

    # Kyogre's Drizzle doesn't start rain.
    def test_no_weather(self):
        self.assertEqual(self.page()["form"].cleaned_data["weather"], "")
        self.assertEqual(self.page(ability_2="levitate")["form"].cleaned_data["weather"], "rain")

    # The enemy's gas turns off your ally's Friend Guard.
    def test_no_friend_guard(self):
        effects = self.page(pokemon_2="clefairy", ability_2="friend-guard", pokemon_e1="weezing-galar", ability_e1="neutralizing-gas")["results"]["effects"]
        self.assertFalse(any("Friend Guard" in line for line in effects))

    # An ally's gas turns off the target's Thick Fat, and a Mega's Parental Bond.
    def test_no_thick_fat(self):
        gas = self.page(pokemon_e2="snorlax", ability_e2="thick-fat")
        no_ability = self.page(pokemon_e2="snorlax", ability_e2="gluttony", ability_2="levitate", ability_e1="blaze")
        self.assertEqual(self.roll(gas, "e2"), self.roll(no_ability, "e2"))
        mega = {"pokemon_1": "kangaskhan", "item_1": "kangaskhanite", "move1_1": "double-edge", "ability_e1": "blaze"}
        self.assertLess(self.roll(self.page(**mega), "e1")[-1], self.roll(self.page(**mega, ability_2="levitate"), "e1")[-1])

    # Ability Shield keeps Intimidate working.
    def test_ability_shield(self):
        effects = self.page(item_e1="ability-shield")["results"]["effects"]
        self.assertIn("Enemy Incineroar's Intimidate lowers your Garchomp's Atk by 1.", effects)

import time
from urllib.parse import parse_qsl, urlsplit
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse
from pokedata.quick_calc import BUSY, DOWN, QuickCalcError, quick_link

SINGLES, DOUBLES = "damage_calculator", "doubles_calculator"


# A singles case: who attacks, who's hit, the move and any other values.
def singles(text, attacker, defender, move, **extra):
    return text, SINGLES, {"attacker_pokemon": attacker, "defender_pokemon": defender, "move": move, **extra}


# A doubles case: your side, their side, and any other values.
def doubles(text, yours, enemy, **extra):
    slots = dict(zip(("pokemon_1", "pokemon_2"), yours)) | dict(zip(("pokemon_e1", "pokemon_e2"), enemy))
    return text, DOUBLES, {**slots, **extra}


# Typed battles with the page and link values each should give.
CASES = [
    # Plain singles.
    singles("Garchomp Earthquake on Kingambit", "garchomp", "kingambit", "earthquake"),
    singles("Flutter Mane Moonblast vs Iron Hands", "flutter-mane", "iron-hands", "moonblast"),
    singles("Kingambit Kowtow Cleave into Flutter Mane", "kingambit", "flutter-mane", "kowtow-cleave"),
    singles("Iron Hands Drain Punch vs Kingambit", "iron-hands", "kingambit", "drain-punch"),
    singles("Chien-Pao Sacred Sword against Kingambit", "chien-pao", "kingambit", "sacred-sword"),
    singles("Gholdengo Make It Rain on Rillaboom", "gholdengo", "rillaboom", "make-it-rain"),
    singles("Urshifu Wicked Blow on Amoonguss", "urshifu-single-strike", "amoonguss", "wicked-blow"),
    singles("Rillaboom Wood Hammer vs Urshifu", "rillaboom", "urshifu-single-strike", "wood-hammer"),
    singles("Heatran Magma Storm on Amoonguss", "heatran", "amoonguss", "magma-storm"),
    singles("Raging Bolt Thunderclap on Kyogre", "raging-bolt", "kyogre", "thunderclap"),
    singles("Iron Bundle Freeze-Dry on Pelipper", "iron-bundle", "pelipper", "freeze-dry"),
    singles("Miraidon Electro Drift on Kyogre", "miraidon", "kyogre", "electro-drift"),
    singles("Koraidon Collision Course vs Kingambit", "koraidon", "kingambit", "collision-course"),
    singles("Annihilape Rage Fist on Gholdengo", "annihilape", "gholdengo", "rage-fist"),
    singles("Ursaluna Facade on Iron Hands", "ursaluna", "iron-hands", "facade"),
    singles("Torkoal Eruption on Rillaboom", "torkoal", "rillaboom", "eruption"),
    singles("Archaludon Electro Shot on Pelipper", "archaludon", "pelipper", "electro-shot"),
    singles("Pelipper Hurricane vs Rillaboom", "pelipper", "rillaboom", "hurricane"),
    singles("Glimmora Power Gem on Talonflame", "glimmora", "talonflame", "power-gem"),
    singles("Talonflame Brave Bird vs Rillaboom", "talonflame", "rillaboom", "brave-bird"),
    singles("Dondozo Wave Crash on Heatran", "dondozo", "heatran", "wave-crash"),
    singles("Gengar Shadow Ball on Hatterene", "gengar", "hatterene", "shadow-ball"),
    singles("Volcarona Fiery Dance vs Amoonguss", "volcarona", "amoonguss", "fiery-dance"),
    singles("Baxcalibur Glaive Rush on Garchomp", "baxcalibur", "garchomp", "glaive-rush"),
    singles("Iron Valiant Spirit Break vs Kingambit", "iron-valiant", "kingambit", "spirit-break"),
    singles("Roaring Moon Acrobatics on Rillaboom", "roaring-moon", "rillaboom", "acrobatics"),
    singles("Gouging Fire Heat Crash on Kingambit", "gouging-fire", "kingambit", "heat-crash"),
    singles("Kingdra Draco Meteor vs Garchomp", "kingdra", "garchomp", "draco-meteor"),
    singles("Whimsicott Moonblast on Urshifu", "whimsicott", "urshifu-single-strike", "moonblast"),
    singles("Ogerpon Ivy Cudgel on Groudon", "ogerpon", "groudon", "ivy-cudgel"),
    # Questions and other wordings.
    singles("how much does Incineroar Flare Blitz do to Rillaboom", "incineroar", "rillaboom", "flare-blitz"),
    singles("does Urshifu Close Combat OHKO Kingambit?", "urshifu-single-strike", "kingambit", "close-combat"),
    singles("can Dragapult Draco Meteor KO Garchomp", "dragapult", "garchomp", "draco-meteor"),
    singles("what does Lunala Moongeist Beam do to Gengar", "lunala", "gengar", "moongeist-beam"),
    singles("Charizard hits Amoonguss with Heat Wave", "charizard", "amoonguss", "heat-wave"),
    # The attacker named second.
    singles("Amoonguss takes a Flare Blitz from Incineroar", "incineroar", "amoonguss", "flare-blitz"),
    singles("Kingambit gets hit by Moonblast from Flutter Mane", "flutter-mane", "kingambit", "moonblast"),
    singles("Rillaboom vs Kyogre's Origin Pulse", "kyogre", "rillaboom", "origin-pulse"),
    singles("Heatran tanking an Earthquake from Garchomp", "garchomp", "heatran", "earthquake"),
    # Items, natures and abilities.
    singles("Choice Band Dragonite Extreme Speed on Flutter Mane", "dragonite", "flutter-mane", "extreme-speed", attacker_item="choice-band"),
    singles("Modest Kyogre Water Spout on Groudon", "kyogre", "groudon", "water-spout", attacker_nature="modest"),
    singles("Timid Choice Specs Flutter Mane Shadow Ball vs Gholdengo", "flutter-mane", "gholdengo", "shadow-ball", attacker_nature="timid", attacker_item="choice-specs"),
    singles("Life Orb Dragapult Shadow Ball on Gholdengo", "dragapult", "gholdengo", "shadow-ball", attacker_item="life-orb"),
    singles("Adamant Sneasler Dire Claw vs Flutter Mane", "sneasler", "flutter-mane", "dire-claw", attacker_nature="adamant"),
    singles("Jolly Weavile Triple Axel on Garchomp", "weavile", "garchomp", "triple-axel", attacker_nature="jolly"),
    singles("Assault Vest Rillaboom takes a Moonblast from Flutter Mane", "flutter-mane", "rillaboom", "moonblast", defender_item="assault-vest"),
    singles("Kingambit with Black Glasses Iron Head on Flutter Mane", "kingambit", "flutter-mane", "iron-head", attacker_item="black-glasses"),
    singles("Adaptability Porygon-Z Hyper Beam on Garchomp", "porygon-z", "garchomp", "hyper-beam", attacker_ability="adaptability"),
    singles("Huge Power Azumarill Play Rough on Garchomp", "azumarill", "garchomp", "play-rough", attacker_ability="huge-power"),
    singles("Urshifu Close Combat into Intimidate Incineroar", "urshifu-single-strike", "incineroar", "close-combat", defender_ability="intimidate"),
    singles("Mystic Water Palafin Jet Punch on Garchomp", "palafin-zero", "garchomp", "jet-punch", attacker_item="mystic-water"),
    singles("Bold Amoonguss holding Rocky Helmet gets hit by Garchomp Dragon Claw", "garchomp", "amoonguss", "dragon-claw", defender_nature="bold", defender_item="rocky-helmet"),
    # Lowercase, typos and shorthand.
    singles("dragapult shadow ball on gholdengo", "dragapult", "gholdengo", "shadow-ball"),
    singles("Garchmop Earthqauke on Kingambitt", "garchomp", "kingambit", "earthquake"),
    singles("Flutter Main Moonblast on Incinaroar", "flutter-mane", "incineroar", "moonblast"),
    singles("rilaboom grassy glide vs urshiffu", "rillaboom", "urshifu-single-strike", "grassy-glide"),
    singles("Garchomp EQ on Heatran", "garchomp", "heatran", "earthquake"),
    singles("Chien Pao icicle crash vs Garchomp", "chien-pao", "garchomp", "icicle-crash"),
    singles("ironhands wild charge on pelipper", "iron-hands", "pelipper", "wild-charge"),
    singles("Gyarados waterfall -> Incineroar", "gyarados", "incineroar", "waterfall"),

    # Plain doubles.
    doubles("Doubles: Flutter Mane and Chien-Pao vs Rillaboom and Kingambit", ["flutter-mane", "chien-pao"], ["rillaboom", "kingambit"]),
    doubles("doubles flutter mane + incineroar vs chien-pao + rillaboom", ["flutter-mane", "incineroar"], ["chien-pao", "rillaboom"]),
    doubles("Doubles, Annihilape and Amoonguss vs Gholdengo and Pelipper", ["annihilape", "amoonguss"], ["gholdengo", "pelipper"]),
    doubles("Doubles: Archaludon and Pelipper into Garchomp and Rillaboom", ["archaludon", "pelipper"], ["garchomp", "rillaboom"]),
    doubles("Doubles: my Incineroar and Flutter Mane vs their Chien-Pao and Kingambit", ["incineroar", "flutter-mane"], ["chien-pao", "kingambit"]),
    doubles("Doubles, Gyarados and Pelipper against Rillaboom and Garchomp", ["gyarados", "pelipper"], ["rillaboom", "garchomp"]),
    doubles("Doubles Dondozo and Amoonguss vs Kingambit and Rillaboom", ["dondozo", "amoonguss"], ["kingambit", "rillaboom"]),
    doubles("doubles Gengar and Torkoal vs Hatterene and Rillaboom", ["gengar", "torkoal"], ["hatterene", "rillaboom"]),
    doubles("Doubles, Enamorus and Landorus vs Chien-Pao and Urshifu", ["enamorus-incarnate", "landorus-incarnate"], ["chien-pao", "urshifu-single-strike"]),
    doubles("VGC: Ursaluna and Incineroar vs Rillaboom and Iron Hands", ["ursaluna", "incineroar"], ["rillaboom", "iron-hands"]),
    doubles("Doubles, Raging Bolt and Ogerpon against Weavile and Basculegion", ["raging-bolt", "ogerpon"], ["weavile", "basculegion-male"]),
    doubles("2v2 Miraidon and Whimsicott vs Koraidon and Torkoal", ["miraidon", "whimsicott"], ["koraidon", "torkoal"]),
    # Doubles with a named attacker and move.
    doubles("2v2: Kyogre and Tornadus vs Groudon and Amoonguss, Kyogre Water Spout", ["kyogre", "tornadus-incarnate"], ["groudon", "amoonguss"], move1_1="water-spout"),
    doubles("Doubles Heatran Heat Wave, partner Amoonguss, into Rillaboom and Iron Hands", ["heatran", "amoonguss"], ["rillaboom", "iron-hands"], move1_1="heat-wave"),
    doubles("Doubles: Pelipper and Archaludon vs Kingambit and Flutter Mane, Archaludon uses Electro Shot", ["archaludon", "pelipper"], ["kingambit", "flutter-mane"], move1_1="electro-shot"),
    doubles("Doubles. Rillaboom and Urshifu vs Incineroar and Amoonguss. Urshifu Wicked Blow.", ["urshifu-single-strike", "rillaboom"], ["incineroar", "amoonguss"], move1_1="wicked-blow"),
    doubles("Doubles: Iron Hands and Tornadus into Kyogre and Raging Bolt, Iron Hands Wild Charge", ["iron-hands", "tornadus-incarnate"], ["kyogre", "raging-bolt"], move1_1="wild-charge"),
    doubles("Doubles: Torkoal and Venusaur vs Rillaboom and Urshifu, Torkoal Eruption", ["torkoal", "venusaur"], ["rillaboom", "urshifu-single-strike"], move1_1="eruption"),
    doubles("doubles Dragonite Extreme Speed with Incineroar on Flutter Mane and Chien-Pao", ["dragonite", "incineroar"], ["flutter-mane", "chien-pao"], move1_1="extreme-speed"),
    doubles("Doubles: Miraidon and Iron Hands vs Koraidon and Flutter Mane, Miraidon Electro Drift", ["miraidon", "iron-hands"], ["koraidon", "flutter-mane"], move1_1="electro-drift"),
    doubles("In doubles, Garchomp Earthquake with Talonflame next to it vs Heatran and Incineroar", ["garchomp", "talonflame"], ["heatran", "incineroar"], move1_1="earthquake"),
    doubles("Doubles: Glimmora and Kingambit vs Talonflame and Ursaluna, Glimmora Sludge Bomb", ["glimmora", "kingambit"], ["talonflame", "ursaluna"], move1_1="sludge-bomb"),
    doubles("Doubles: Chien-Pao Icicle Crash with Dragonite into Garchomp and Talonflame", ["chien-pao", "dragonite"], ["garchomp", "talonflame"], move1_1="icicle-crash"),
    doubles("Doubles: Iron Bundle Icy Wind with Amoonguss vs Garchomp and Dragonite", ["iron-bundle", "amoonguss"], ["garchomp", "dragonite"], move1_1="icy-wind"),
    doubles("Doubles: Volcarona Heat Wave alongside Rillaboom against Amoonguss and Gholdengo", ["volcarona", "rillaboom"], ["amoonguss", "gholdengo"], move1_1="heat-wave"),
    doubles("Doubles: Charizard and Venusaur vs Kyogre and Rillaboom, Charizard Heat Wave", ["charizard", "venusaur"], ["kyogre", "rillaboom"], move1_1="heat-wave"),
    doubles("Doubles: Lunala and Incineroar vs Gengar and Amoonguss, Lunala Moongeist Beam", ["lunala", "incineroar"], ["gengar", "amoonguss"], move1_1="moongeist-beam"),
    doubles("Doubles: Koraidon Flare Blitz with Rillaboom vs Miraidon and Iron Hands", ["koraidon", "rillaboom"], ["miraidon", "iron-hands"], move1_1="flare-blitz"),
    doubles("Two on two: Kingdra Draco Meteor + Pelipper vs Garchomp + Rillaboom", ["kingdra", "pelipper"], ["garchomp", "rillaboom"], move1_1="draco-meteor"),
    doubles("Doubles: Weavile Ice Shard and Incineroar vs Garchomp and Dragonite", ["weavile", "incineroar"], ["garchomp", "dragonite"], move1_1="ice-shard"),
    doubles("Doubles: Iron Valiant and Amoonguss vs Kingambit and Incineroar, Iron Valiant Spirit Break", ["iron-valiant", "amoonguss"], ["kingambit", "incineroar"], move1_1="spirit-break"),
    doubles("Doubles: Rillaboom and Incineroar vs Flutter Mane and Kingambit, Incineroar Knock Off", ["incineroar", "rillaboom"], ["flutter-mane", "kingambit"], move1_1="knock-off"),
    doubles("Doubles: Hatterene Dazzling Gleam and Torkoal vs Urshifu and Chien-Pao", ["hatterene", "torkoal"], ["urshifu-single-strike", "chien-pao"], move1_1="dazzling-gleam"),
    # Doubles with items, natures and typos.
    doubles("Doubles, Life Orb Sneasler and Rillaboom vs Gholdengo and Garchomp", ["sneasler", "rillaboom"], ["gholdengo", "garchomp"], item_1="life-orb"),
    doubles("vgc doubles: Choice Specs Gholdengo and Incineroar against Urshifu and Rillaboom", ["gholdengo", "incineroar"], ["urshifu-single-strike", "rillaboom"], item_1="choice-specs"),
    doubles("Doubles Modest Kyogre Origin Pulse next to Incineroar vs Groudon and Rillaboom", ["kyogre", "incineroar"], ["groudon", "rillaboom"], nature_1="modest", move1_1="origin-pulse"),
    doubles("doubles Jolly Choice Band Urshifu Wicked Blow, partner Rillaboom, vs Flutter Mane and Amoonguss", ["urshifu-single-strike", "rillaboom"], ["flutter-mane", "amoonguss"], nature_1="jolly", item_1="choice-band", move1_1="wicked-blow"),
    doubles("Doubles: Flutter Main and Incinaroar vs Rilaboom and Kingambitt", ["flutter-mane", "incineroar"], ["rillaboom", "kingambit"]),
    doubles("doubles garchmop + talonflame vs heatrann + amoongus", ["garchomp", "talonflame"], ["heatran", "amoonguss"]),
    doubles("Doubles: Assault Vest Iron Hands and Tornadus vs Flutter Mane and Chien-Pao", ["iron-hands", "tornadus-incarnate"], ["flutter-mane", "chien-pao"], item_1="assault-vest"),
]


class Command(BaseCommand):
    help = "Runs real phrases through Quick calc and scores the links. Calls a real AI API, so it can cost a little each run."

    def handle(self, *args, **options):
        if not settings.QUICK_CALC:
            raise CommandError("Set GEMINI_API_KEY, GROQ_API_KEY, OPEN_ROUTER_API_KEY, ANTHROPIC_API_KEY or OPENAI_API_KEY first.")
        passed = 0
        for text, page, expected in CASES:
            try:
                parts = urlsplit(self.link(text))
            except QuickCalcError as error:
                self.stdout.write(f"FAIL  {text}\n      {error}")
                continue
            params = dict(parse_qsl(parts.query, keep_blank_values=True))
            wrong = {key: params.get(key) for key, value in expected.items() if params.get(key) != value}
            if parts.path == reverse(page) and not wrong:
                passed += 1
            else:
                self.stdout.write(f"FAIL  {text}\n      page {parts.path}, wrong {wrong}")
        self.stdout.write(f"{passed}/{len(CASES)} parsed correctly.")

    # Waits a minute and tries again when a free tier's rate limit is hit.
    def link(self, text, tries=3):
        for attempt in range(tries):
            try:
                return quick_link(text)
            except QuickCalcError as error:
                if str(error) not in (BUSY, DOWN) or attempt == tries - 1:
                    raise
                self.stdout.write("      busy, waiting a minute...")
                time.sleep(60)

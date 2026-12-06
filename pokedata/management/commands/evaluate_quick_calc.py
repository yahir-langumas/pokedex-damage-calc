import time
from urllib.parse import parse_qsl, urlsplit
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse
from pokedata.quick_calc import BUSY, DOWN, QuickCalcError, quick_link

SINGLES, DOUBLES = "damage_calculator", "doubles_calculator"

# Typed battles with the page and link values each should give.
CASES = [
    ("Garchomp Earthquake on Kingambit", SINGLES, {"attacker_pokemon": "garchomp", "defender_pokemon": "kingambit", "move": "earthquake"}),
    ("Flutter Mane uses Moonblast on Kingambit", SINGLES, {"attacker_pokemon": "flutter-mane", "defender_pokemon": "kingambit", "move": "moonblast"}),
    ("does choice specs flutter mane moonblast ohko chien-pao", SINGLES, {"attacker_pokemon": "flutter-mane", "attacker_item": "choice-specs", "defender_pokemon": "chien-pao", "move": "moonblast"}),
    ("Timid Flutter Mane Shadow Ball vs Gholdengo", SINGLES, {"attacker_nature": "timid", "move": "shadow-ball", "defender_pokemon": "gholdengo"}),
    ("chien pao sucker punch flutter mane", SINGLES, {"attacker_pokemon": "chien-pao", "defender_pokemon": "flutter-mane", "move": "sucker-punch"}),
    ("Kingambit Kowtow Cleave into Incineroar", SINGLES, {"attacker_pokemon": "kingambit", "defender_pokemon": "incineroar", "move": "kowtow-cleave"}),
    ("Rillaboom Wood Hammer on Urshifu", SINGLES, {"attacker_pokemon": "rillaboom", "defender_pokemon": "urshifu-single-strike", "move": "wood-hammer"}),
    ("Urshifu Wicked Blow vs Amoonguss", SINGLES, {"attacker_pokemon": "urshifu-single-strike", "defender_pokemon": "amoonguss", "move": "wicked-blow"}),
    ("Life Orb Garchomp Dragon Claw on Dragonite", SINGLES, {"attacker_item": "life-orb", "move": "dragon-claw", "defender_pokemon": "dragonite"}),
    ("Adamant Choice Band Dragonite Extreme Speed on Flutter Mane", SINGLES, {"attacker_nature": "adamant", "attacker_item": "choice-band", "move": "extreme-speed", "defender_pokemon": "flutter-mane"}),
    ("Iron Hands Drain Punch vs Kingambit", SINGLES, {"attacker_pokemon": "iron-hands", "move": "drain-punch", "defender_pokemon": "kingambit"}),
    ("how much does Incineroar Flare Blitz do to Rillaboom", SINGLES, {"attacker_pokemon": "incineroar", "move": "flare-blitz", "defender_pokemon": "rillaboom"}),
    ("Gholdengo Make It Rain on Amoonguss", SINGLES, {"attacker_pokemon": "gholdengo", "move": "make-it-rain", "defender_pokemon": "amoonguss"}),
    ("Assault Vest Rillaboom takes a Moonblast from Flutter Mane", SINGLES, {"attacker_pokemon": "flutter-mane", "defender_pokemon": "rillaboom", "defender_item": "assault-vest", "move": "moonblast"}),
    ("Sitrus Berry Incineroar vs Chien-Pao Icicle Crash", SINGLES, {"attacker_pokemon": "chien-pao", "defender_pokemon": "incineroar", "defender_item": "sitrus-berry", "move": "icicle-crash"}),
    ("Garchmop earthquake on Heatran", SINGLES, {"attacker_pokemon": "garchomp", "defender_pokemon": "heatran", "move": "earthquake"}),
    ("Heatran Heat Wave against Amoonguss", SINGLES, {"attacker_pokemon": "heatran", "move": "heat-wave", "defender_pokemon": "amoonguss"}),
    ("Tornadus Bleakwind Storm on Rillaboom", SINGLES, {"attacker_pokemon": "tornadus-incarnate", "move": "bleakwind-storm", "defender_pokemon": "rillaboom"}),
    ("Landorus Earth Power vs Gholdengo", SINGLES, {"attacker_pokemon": "landorus-incarnate", "move": "earth-power", "defender_pokemon": "gholdengo"}),
    ("Modest Choice Specs Gholdengo Shadow Ball on Flutter Mane", SINGLES, {"attacker_nature": "modest", "attacker_item": "choice-specs", "move": "shadow-ball", "defender_pokemon": "flutter-mane"}),
    ("Dragonite with Multiscale takes Ice Beam from Kyogre", SINGLES, {"attacker_pokemon": "kyogre", "defender_pokemon": "dragonite", "defender_ability": "multiscale", "move": "ice-beam"}),
    ("Kyogre Water Spout on Groudon", SINGLES, {"attacker_pokemon": "kyogre", "move": "water-spout", "defender_pokemon": "groudon"}),
    ("Groudon Precipice Blades vs Kyogre", SINGLES, {"attacker_pokemon": "groudon", "move": "precipice-blades", "defender_pokemon": "kyogre"}),
    ("Choice Scarf Iron Bundle Freeze-Dry on Pelipper", SINGLES, {"attacker_item": "choice-scarf", "move": "freeze-dry", "defender_pokemon": "pelipper"}),
    ("Pelipper Hurricane hits Amoonguss", SINGLES, {"attacker_pokemon": "pelipper", "move": "hurricane", "defender_pokemon": "amoonguss"}),
    ("Archaludon Electro Shot on Pelipper", SINGLES, {"attacker_pokemon": "archaludon", "move": "electro-shot", "defender_pokemon": "pelipper"}),
    ("Jolly Sneasler Close Combat into Kingambit", SINGLES, {"attacker_nature": "jolly", "attacker_pokemon": "sneasler", "move": "close-combat", "defender_pokemon": "kingambit"}),
    ("Basculegion Wave Crash vs Incineroar", SINGLES, {"attacker_pokemon": "basculegion-male", "move": "wave-crash", "defender_pokemon": "incineroar"}),
    ("Ogerpon Ivy Cudgel on Urshifu", SINGLES, {"attacker_pokemon": "ogerpon", "move": "ivy-cudgel", "defender_pokemon": "urshifu-single-strike"}),
    ("Ursaluna Facade vs Iron Hands", SINGLES, {"attacker_pokemon": "ursaluna", "move": "facade", "defender_pokemon": "iron-hands"}),
    ("Glimmora Power Gem on Talonflame", SINGLES, {"attacker_pokemon": "glimmora", "move": "power-gem", "defender_pokemon": "talonflame"}),
    ("Talonflame Brave Bird vs Rillaboom", SINGLES, {"attacker_pokemon": "talonflame", "move": "brave-bird", "defender_pokemon": "rillaboom"}),
    ("Annihilape Rage Fist on Gholdengo", SINGLES, {"attacker_pokemon": "annihilape", "move": "rage-fist", "defender_pokemon": "gholdengo"}),
    ("Weavile Triple Axel vs Garchomp", SINGLES, {"attacker_pokemon": "weavile", "move": "triple-axel", "defender_pokemon": "garchomp"}),
    ("Raging Bolt Thunderclap into Pelipper", SINGLES, {"attacker_pokemon": "raging-bolt", "move": "thunderclap", "defender_pokemon": "pelipper"}),
    ("Doubles, Flutter Mane and Chien-Pao versus Rillaboom and Kingambit, Flutter Mane uses Moonblast on Kingambit", DOUBLES,
     {"pokemon_1": "flutter-mane", "pokemon_2": "chien-pao", "pokemon_e1": "rillaboom", "pokemon_e2": "kingambit", "move1_1": "moonblast"}),
    ("doubles flutter mane + incineroar vs chien-pao + rillaboom", DOUBLES, {"pokemon_1": "flutter-mane", "pokemon_2": "incineroar", "pokemon_e1": "chien-pao", "pokemon_e2": "rillaboom"}),
    ("2v2: Kyogre and Tornadus vs Groudon and Amoonguss, Kyogre Water Spout", DOUBLES,
     {"pokemon_1": "kyogre", "pokemon_2": "tornadus-incarnate", "pokemon_e1": "groudon", "pokemon_e2": "amoonguss", "move1_1": "water-spout"}),
    ("In doubles, Garchomp Earthquake with Talonflame next to it vs Heatran and Incineroar", DOUBLES,
     {"pokemon_1": "garchomp", "pokemon_2": "talonflame", "pokemon_e1": "heatran", "pokemon_e2": "incineroar", "move1_1": "earthquake"}),
    ("Doubles Heatran Heat Wave, partner Amoonguss, into Rillaboom and Iron Hands", DOUBLES,
     {"pokemon_1": "heatran", "pokemon_2": "amoonguss", "pokemon_e1": "rillaboom", "pokemon_e2": "iron-hands", "move1_1": "heat-wave"}),
    ("vgc doubles: Choice Specs Gholdengo and Incineroar against Urshifu and Rillaboom", DOUBLES,
     {"pokemon_1": "gholdengo", "item_1": "choice-specs", "pokemon_2": "incineroar", "pokemon_e1": "urshifu-single-strike", "pokemon_e2": "rillaboom"}),
    ("Doubles: Pelipper and Archaludon vs Kingambit and Flutter Mane, Archaludon uses Electro Shot", DOUBLES,
     {"pokemon_1": "archaludon", "move1_1": "electro-shot", "pokemon_e1": "kingambit", "pokemon_e2": "flutter-mane"}),
    ("doubles Dragonite Extreme Speed with Incineroar on Flutter Mane and Chien-Pao", DOUBLES,
     {"pokemon_1": "dragonite", "move1_1": "extreme-speed", "pokemon_2": "incineroar", "pokemon_e1": "flutter-mane", "pokemon_e2": "chien-pao"}),
    ("Doubles. Rillaboom and Urshifu vs Incineroar and Amoonguss. Urshifu Wicked Blow.", DOUBLES,
     {"pokemon_1": "urshifu-single-strike", "move1_1": "wicked-blow", "pokemon_e1": "incineroar", "pokemon_e2": "amoonguss"}),
    ("Doubles, Life Orb Sneasler and Rillaboom vs Gholdengo and Garchomp", DOUBLES,
     {"pokemon_1": "sneasler", "item_1": "life-orb", "pokemon_2": "rillaboom", "pokemon_e1": "gholdengo", "pokemon_e2": "garchomp"}),
    ("Doubles: Iron Hands and Tornadus into Kyogre and Raging Bolt, Iron Hands Wild Charge", DOUBLES,
     {"pokemon_1": "iron-hands", "move1_1": "wild-charge", "pokemon_e1": "kyogre", "pokemon_e2": "raging-bolt"}),
    ("Doubles Modest Kyogre Origin Pulse next to Incineroar vs Groudon and Rillaboom", DOUBLES,
     {"pokemon_1": "kyogre", "nature_1": "modest", "move1_1": "origin-pulse", "pokemon_e1": "groudon", "pokemon_e2": "rillaboom"}),
    ("Doubles: Glimmora and Kingambit vs Talonflame and Ursaluna, Glimmora Sludge Bomb", DOUBLES,
     {"pokemon_1": "glimmora", "move1_1": "sludge-bomb", "pokemon_e1": "talonflame", "pokemon_e2": "ursaluna"}),
    ("Doubles, Annihilape and Amoonguss vs Gholdengo and Pelipper", DOUBLES,
     {"pokemon_1": "annihilape", "pokemon_2": "amoonguss", "pokemon_e1": "gholdengo", "pokemon_e2": "pelipper"}),
    ("Doubles: Chien-Pao Icicle Crash with Dragonite into Garchomp and Talonflame", DOUBLES,
     {"pokemon_1": "chien-pao", "move1_1": "icicle-crash", "pokemon_2": "dragonite", "pokemon_e1": "garchomp", "pokemon_e2": "talonflame"}),
    ("Doubles, Raging Bolt and Ogerpon against Weavile and Basculegion", DOUBLES,
     {"pokemon_1": "raging-bolt", "pokemon_2": "ogerpon", "pokemon_e1": "weavile", "pokemon_e2": "basculegion-male"}),
]


class Command(BaseCommand):
    help = "Runs real phrases through Quick calc and scores the links. Calls a real AI API, so it can cost a little each run."

    def handle(self, *args, **options):
        if not settings.QUICK_CALC:
            raise CommandError("Set GEMINI_API_KEY, ANTHROPIC_API_KEY or OPENAI_API_KEY first.")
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

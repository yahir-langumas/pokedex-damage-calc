import re
from django import forms
from .damage_calculator import MEGA_STONES, DamageCalculator, field_from_abilities, held_form
from .models import Learnset, Moves, Species
from .stats import DEFAULT_LEVEL, DEFAULT_NATURE, MAX_EV, MAX_IV, MAX_LEVEL, MIN_LEVEL, NATURES, make_build

# Forms Showdown names its own way.
SHOWDOWN_NAMES = {
    "meowstic-female": "meowstic-f", "indeedee-female": "indeedee-f", "basculegion-female": "basculegion-f", "oinkologne-female": "oinkologne-f",
    "tauros-paldea-combat-breed": "tauros-paldeacombat", "tauros-paldea-blaze-breed": "tauros-paldeablaze", "tauros-paldea-aqua-breed": "tauros-paldeaaqua",
    "mr-mime-galar": "mrmime-galar", "darmanitan-galar-standard": "darmanitan-galar", "necrozma-dusk": "necrozma-duskmane", "necrozma-dawn": "necrozma-dawnwings",
    "maushold-family-of-three": "maushold", "squawkabilly-yellow-plumage": "squawkabilly-yellow", "rockruff-own-tempo": "rockruff",
}


# Damage Calculator Form

SIDES = ("attacker", "defender")

# Short names for each stat. The form's field names use them (attacker_ev_atk, defender_iv_spe, etc.).
STAT_KEYS = {"hp": "hp", "atk": "attack", "def": "defense", "spa": "special-attack", "spd": "special-defense", "spe": "speed"}
STAT_LABELS = {"hp": "HP", "attack": "Atk", "defense": "Def", "special-attack": "SpA", "special-defense": "SpD", "speed": "Spe"}

# The 310 held items the damage calculator handles, Mega Stones included.
ITEMS = sorted([
    "ability-shield", "absorb-bulb", "adamant-crystal", "adamant-orb", "adrenaline-orb", "aguav-berry", "air-balloon", "apicot-berry", "aspear-berry",
    "assault-vest", "babiri-berry", "berry-juice", "big-root", "black-belt", "black-glasses", "black-sludge", "blue-orb", "booster-energy",
    "bright-powder", "bug-gem", "bug-memory", "burn-drive", "cell-battery", "charcoal", "charti-berry", "cheri-berry", "chesto-berry", "chilan-berry",
    "chill-drive", "choice-band", "choice-scarf", "choice-specs", "chople-berry", "clear-amulet", "coba-berry", "colbur-berry", "cornerstone-mask",
    "covert-cloak", "custap-berry", "dark-gem", "dark-memory", "deep-sea-scale", "deep-sea-tooth", "destiny-knot", "douse-drive", "draco-plate",
    "dragon-fang", "dragon-gem", "dragon-memory", "dread-plate", "earth-plate", "eject-button", "eject-pack", "electric-gem", "electric-memory",
    "electric-seed", "enigma-berry", "eviolite", "expert-belt", "fairy-feather", "fairy-gem", "fairy-memory", "fighting-gem", "fighting-memory",
    "figy-berry", "fire-gem", "fire-memory", "fist-plate", "flame-orb", "flame-plate", "float-stone", "flying-gem", "flying-memory", "focus-band",
    "focus-sash", "full-incense", "ganlon-berry", "ghost-gem", "ghost-memory", "grass-gem", "grass-memory", "grassy-seed", "griseous-core",
    "griseous-orb", "ground-gem", "ground-memory", "haban-berry", "hard-stone", "hearthflame-mask", "iapapa-berry", "ice-gem", "ice-memory",
    "icicle-plate", "insect-plate", "iron-ball", "iron-plate", "jaboca-berry", "kasib-berry", "kebia-berry", "kee-berry", "kings-rock", "lagging-tail",
    "lansat-berry", "lax-incense", "leek", "leftovers", "leppa-berry", "liechi-berry", "life-orb", "light-ball", "loaded-dice", "lucky-punch",
    "lum-berry", "luminous-moss", "lustrous-globe", "lustrous-orb", "macho-brace", "magnet", "mago-berry", "maranga-berry", "meadow-plate", "mental-herb",
    "metal-coat", "metal-powder", "metronome", "micle-berry", "mind-plate", "miracle-seed", "mirror-herb", "misty-seed", "muscle-band", "mystic-water",
    "never-melt-ice", "normal-gem", "occa-berry", "odd-incense", "oran-berry", "passho-berry", "payapa-berry", "pecha-berry", "persim-berry",
    "petaya-berry", "pixie-plate", "poison-barb", "poison-gem", "poison-memory", "power-anklet", "power-band", "power-belt", "power-bracer", "power-herb",
    "power-lens", "power-weight", "psychic-gem", "psychic-memory", "psychic-seed", "punching-glove", "quick-claw", "quick-powder", "rawst-berry",
    "razor-claw", "razor-fang", "red-card", "red-orb", "rindo-berry", "ring-target", "rock-gem", "rock-incense", "rock-memory", "rocky-helmet",
    "room-service", "rose-incense", "roseli-berry", "rowap-berry", "safety-goggles", "salac-berry", "scope-lens", "sea-incense", "sharp-beak",
    "shed-shell", "shell-bell", "shock-drive", "shuca-berry", "silk-scarf", "silver-powder", "sitrus-berry", "sky-plate", "snowball", "soft-sand",
    "soul-dew", "spell-tag", "splash-plate", "spooky-plate", "starf-berry", "steel-gem", "steel-memory", "sticky-barb", "stone-plate", "tanga-berry",
    "thick-club", "throat-spray", "toxic-orb", "toxic-plate", "twisted-spoon", "utility-umbrella", "wacan-berry", "water-gem", "water-memory",
    "wave-incense", "weakness-policy", "wellspring-mask", "white-herb", "wide-lens", "wiki-berry", "wise-glasses", "yache-berry", "zap-plate", "zoom-lens"
] + list(MEGA_STONES))

STATUS_CHOICES = [("", "Healthy"), ("burn", "Burned"), ("paralysis", "Paralyzed"), ("poison", "Poisoned"), ("badly-poison", "Badly poisoned"), ("sleep", "Asleep"), ("freeze", "Frozen")]
WEATHER_CHOICES = [("", "None"), ("sun", "Sun"), ("rain", "Rain"), ("sandstorm", "Sandstorm"), ("snow", "Snow"), ("extreme-sun", "Extreme sun"), ("heavy-rain", "Heavy rain"), ("strong-winds", "Strong winds")]
TERRAIN_CHOICES = [("", "None"), ("electric-terrain", "Electric"), ("grassy-terrain", "Grassy"), ("psychic-terrain", "Psychic"), ("misty-terrain", "Misty")]
BOOST_CHOICES = [(stage, f"{stage:+d}" if stage else "0") for stage in range(6, -7, -1)]

# The matchup the page shows before anything is picked.
DEFAULT_MATCHUP = {"attacker_pokemon": "garchomp", "defender_pokemon": "snorlax", "move": "earthquake"}

# The battle the doubles calc opens with: Groudon and Rayquaza against Bronzong and Kyogre, a classic restricted VGC matchup.
# Rayquaza's Air Lock cancels Groudon's Drought and Kyogre's Drizzle, so there's no weather. Bronzong's Levitate dodges Precipice Blades,
# and its 0 Speed IVs (for Trick Room) make Gyro Ball hit harder.
DEFAULT_BATTLE = {"pokemon_1": "groudon", "ability_1": "drought", "item_1": "clear-amulet", "nature_1": "adamant", "ev_hp_1": 252, "ev_atk_1": 252,
                  "move1_1": "precipice-blades", "move2_1": "rock-slide", "move3_1": "heat-crash", "move4_1": "protect",
                  "pokemon_2": "rayquaza", "ability_2": "air-lock", "item_2": "life-orb", "nature_2": "jolly", "ev_atk_2": 252, "ev_spe_2": 252,
                  "move1_2": "dragon-ascent", "move2_2": "extreme-speed", "move3_2": "dragon-claw", "move4_2": "protect",
                  "pokemon_e1": "bronzong", "ability_e1": "levitate", "item_e1": "leftovers", "nature_e1": "relaxed", "ev_hp_e1": 252, "ev_def_e1": 252, "iv_spe_e1": 0,
                  "move1_e1": "gyro-ball", "move2_e1": "body-press", "move3_e1": "trick-room", "move4_e1": "protect",
                  "pokemon_e2": "kyogre", "ability_e2": "drizzle", "item_e2": "mystic-water", "nature_e2": "modest", "ev_hp_e2": 252, "ev_spa_e2": 252,
                  "move1_e2": "origin-pulse", "move2_e2": "water-spout", "move3_e2": "ice-beam", "move4_e2": "protect"}


# Turns database names into names people read, like "choice-scarf" into "Choice Scarf".
def pretty(name):
    return name.replace("-", " ").title() if name else ""


# Turns names people type back into database names, like "Choice Scarf" into "choice-scarf".
def slug(name):
    return (name or "").strip().lower().replace(" ", "-")


# Names without spaces or dashes, like "chienpao" for "chien-pao".
def to_id(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


# Every Pokémon by its id. Plain names point at default forms, like "urshifu" at "urshifu-single-strike".
def species_ids():
    species = {to_id(pokemon.name): pokemon for pokemon in Species.objects.all()}
    for pokemon in list(species.values()):
        species.setdefault(to_id(pokemon.name.split("-")[0]), pokemon)
        # Showdown and Smogon's names for forms, like Indeedee-F.
        if pokemon.name in SHOWDOWN_NAMES:
            species.setdefault(to_id(SHOWDOWN_NAMES[pokemon.name]), pokemon)
    return species


# Labels a nature with the stats it raises and lowers, like "Adamant (+Atk, -SpA)".
def nature_label(nature):
    raised, lowered = NATURES[nature]
    if raised is None:
        return pretty(nature)
    return f"{pretty(nature)} (+{STAT_LABELS[raised]}, -{STAT_LABELS[lowered]})"


NATURE_CHOICES = [(nature, nature_label(nature)) for nature in sorted(NATURES)]


# Every input on the calc page. Each side gets a Pokémon, ability, item, level, nature, status, current HP and HP %, IVs, EVs and stat stages.
class DamageCalcForm(forms.Form):
    move = forms.CharField()
    weather = forms.ChoiceField(choices=WEATHER_CHOICES, required=False)
    terrain = forms.ChoiceField(choices=TERRAIN_CHOICES, required=False)
    critical_hit = forms.BooleanField(required=False)
    reflect = forms.BooleanField(required=False)
    light_screen = forms.BooleanField(required=False)
    aurora_veil = forms.BooleanField(required=False)

    # Adds the same fields for both sides.
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        number = {"class": "num", "inputmode": "numeric"}
        for side in SIDES:
            name = side.title()
            self.fields[f"{side}_pokemon"] = forms.CharField(label=f"{name} Pokémon", widget=forms.TextInput(attrs={"list": "pokemon-names", "autocomplete": "off", "spellcheck": "false", "data-slug": True}))
            self.fields[f"{side}_ability"] = forms.CharField(label=f"{name} ability", required=False)
            self.fields[f"{side}_item"] = forms.CharField(label=f"{name} item", required=False, widget=forms.TextInput(attrs={"list": "item-names", "autocomplete": "off", "spellcheck": "false", "placeholder": "No item", "data-slug": True}))
            self.fields[f"{side}_level"] = forms.IntegerField(label=f"{name} level", min_value=MIN_LEVEL, max_value=MAX_LEVEL, initial=DEFAULT_LEVEL, required=False, widget=forms.NumberInput(attrs=number))
            self.fields[f"{side}_nature"] = forms.ChoiceField(label=f"{name} nature", choices=NATURE_CHOICES, initial=DEFAULT_NATURE, required=False)
            self.fields[f"{side}_status"] = forms.ChoiceField(label=f"{name} status", choices=STATUS_CHOICES, required=False)
            self.fields[f"{side}_hp"] = hp_field(f"{name} HP")
            self.fields[f"{side}_hp_percent"] = hp_percent_field(f"{name} HP %")
            for key, stat in STAT_KEYS.items():
                label = f"{name} {STAT_LABELS[stat]}"
                self.fields[f"{side}_iv_{key}"] = forms.IntegerField(label=f"{label} IVs", min_value=0, max_value=MAX_IV, initial=MAX_IV, required=False, widget=forms.NumberInput(attrs=number))
                self.fields[f"{side}_ev_{key}"] = forms.IntegerField(label=f"{label} EVs", min_value=0, max_value=MAX_EV, initial=0, required=False, widget=forms.NumberInput(attrs=number))
                if key != "hp":
                    self.fields[f"{side}_boost_{key}"] = forms.TypedChoiceField(label=f"{label} stage", choices=BOOST_CHOICES, coerce=int, initial=0, empty_value=0, required=False)

    # The starting values for every field, with the default matchup filled in unless matchup=False (for a blank calc).
    @classmethod
    def default_data(cls, matchup=True):
        defaults = {name: field.initial for name, field in cls().fields.items() if field.initial is not None}
        return {**defaults, **DEFAULT_MATCHUP} if matchup else defaults

    # Checks the Pokémon, move, abilities, items and builds. Adds the Species, Moves and full builds to cleaned_data.
    def clean(self):
        data = super().clean()
        for side in SIDES:
            typed = (data.get(f"{side}_pokemon") or "").strip()
            species = Species.objects.filter(name=slug(typed)).first()
            if species is None:
                if typed:
                    self.add_error(f"{side}_pokemon", f"{typed} isn't a Pokémon.")
                continue
            typed_item = data.get(f"{side}_item") or ""
            item = slug(typed_item)
            if item and item not in ITEMS:
                self.add_error(f"{side}_item", f"{typed_item} isn't an item the calc knows.")
            data[f"{side}_item"] = item
            data[f"{side}_species"] = held_form(species, item)
            ability = data.get(f"{side}_ability")
            if ability and ability not in species.abilities + data[f"{side}_species"].abilities:
                self.add_error(f"{side}_ability", f"{pretty(species.name)} can't have {pretty(ability)}.")
            try:
                data[f"{side}_build"] = make_build(self.build(side, data))
            except ValueError as error:
                self.add_error(None, f"{side.title()}: {error}")
        typed_move = (data.get("move") or "").strip().lower()
        move = Moves.objects.filter(name=typed_move).first()
        if typed_move and (move is None or move.damage_class == "status"):
            self.add_error("move", "Pick a move that does damage.")
        else:
            data["move_data"] = move
        return data

    # Every error with the field it's for, like "Attacker Spe EVs: Ensure this value is less than or equal to 252."
    # A box that hasn't been filled in yet isn't a mistake, so "This field is required" is left out. The page asks for the missing picks instead.
    def error_list(self):
        messages = []
        for name, errors in self.errors.as_data().items():
            label = self.fields[name].label if name in self.fields else None
            for error in errors:
                if error.code != "required":
                    messages += [f"{label}: {message}" if label else message for message in error.messages]
        return messages

    # One side's level, nature, EVs and IVs, in the format make_build takes. Blank fields use the defaults.
    def build(self, side, data):
        evs = {stat: data.get(f"{side}_ev_{key}") or 0 for key, stat in STAT_KEYS.items()}
        ivs = {stat: MAX_IV if data.get(f"{side}_iv_{key}") is None else data[f"{side}_iv_{key}"] for key, stat in STAT_KEYS.items()}
        return {"level": data.get(f"{side}_level") or DEFAULT_LEVEL, "nature": data.get(f"{side}_nature") or DEFAULT_NATURE, "evs": evs, "ivs": ivs}

    # One side's stat stages, like {"attack": 2}. Only stages that aren't 0 are kept.
    def boosts(self, side):
        stages = {stat: self.cleaned_data.get(f"{side}_boost_{key}") or 0 for key, stat in STAT_KEYS.items() if key != "hp"}
        return {stat: stage for stat, stage in stages.items() if stage}

    # Builds the DamageCalculator from the form. Only call this after is_valid().
    def make_calculator(self):
        data = self.cleaned_data
        move = data["move_data"]
        # A blank weather or terrain box uses what the abilities set.
        weather, terrain = field_from_abilities([(data[f"{side}_species"], data[f"{side}_ability"], data[f"{side}_item"], data[f"{side}_build"]) for side in ("attacker", "defender")])
        data["weather"] = data["weather"] or weather or ""
        data["terrain"] = data["terrain"] or terrain or ""
        return DamageCalculator(data["attacker_species"], data["defender_species"], move.type, move.power, move.name,
                                data["attacker_status"] or None, data["defender_status"] or None, data["weather"] or None, data["terrain"] or None,
                                data["attacker_ability"] or None, data["defender_ability"] or None, data["attacker_item"] or None, data["defender_item"] or None,
                                data["attacker_build"], data["defender_build"])

    # The options calculate() takes: crit, stat stages, current HP and screens.
    def calc_options(self, calc):
        data = self.cleaned_data
        return {"critical_hit": data["critical_hit"], "attacker_boosts": self.boosts("attacker"), "defender_boosts": self.boosts("defender"),
                "attacker_hp": current_hp(calc.attacker_stats["hp"], data["attacker_hp"], data["attacker_hp_percent"]),
                "defender_hp": current_hp(calc.defender_stats["hp"], data["defender_hp"], data["defender_hp_percent"]),
                "reflect": data["reflect"], "light_screen": data["light_screen"], "aurora_veil": data["aurora_veil"]}


# A Pokémon's current HP. The HP box wins over the HP % box, and both blank means full HP. Always between 1 and its max HP.
def current_hp(max_hp, hp, percent):
    if hp is not None:
        return max(1, min(hp, max_hp))
    if percent is None:
        return max_hp
    return max(1, max_hp * percent // 100)


# The boxes for a Pokémon's current HP and HP %. The page's script keeps them in step.
def hp_field(label):
    return forms.IntegerField(label=label, min_value=1, required=False, widget=forms.NumberInput(attrs={"class": "num", "inputmode": "numeric", "placeholder": "Full", "data-hp": True}))


def hp_percent_field(label):
    return forms.IntegerField(label=label, min_value=1, max_value=100, initial=100, required=False,
                              widget=forms.NumberInput(attrs={"class": "num", "inputmode": "numeric", "data-hp-percent": True, "data-default": 100}))



# Team Builder Form

TEAM_SIZE = 6
MOVE_SLOTS = 4
ENEMY = "e"


# The slots for one team. Your team's slots are 1 to 6, and the enemy team's are e1 to e6.
def team_slots(prefix=""):
    return [f"{prefix}{number}" for number in range(1, TEAM_SIZE + 1)]


# Moves Smeargle's Sketch can't copy. Taken from Pokémon Showdown's move data.
NO_SKETCH_MOVES = {"blazing-torque", "combat-torque", "dark-void", "hyperspace-fury", "magical-torque", "noxious-torque", "revival-blessing", "struggle", "tera-starstorm", "wicked-torque"}


# Every move a Pokémon can learn. Smeargle can learn almost any move with Sketch. A Pokémon with no learnset can't learn anything.
def learnable_moves(species):
    learnset = Learnset.objects.filter(species_id=species.pokedex_id).first()
    if learnset is None:
        return Moves.objects.none()
    if "sketch" in learnset.moves:
        return Moves.objects.exclude(name__in=NO_SKETCH_MOVES)
    return Moves.objects.filter(name__in=learnset.moves)


# The teams the team builder opens with: the 2016 World Championships final. Your team is Wolfe Glick's (1st, limitlessvgc.com/teams/1)
# and the enemy team is Jonathan Evans' (2nd, limitlessvgc.com/teams/212).
# Wolfe's Gengar holds Gengarite and Evans' Manectric holds Manectite, so they battle as Megas.
# Blue Orb and Red Orb still make Kyogre and Groudon Primal. Left off for now: Rayquaza's Focus Sash, Raichu's Fake Out (a Pichu egg move)
# and Hidden Power Water on Evans' Gengar and Manectric (the learnsets are from games after Hidden Power was removed). Their Hidden Power IVs stay.
DEFAULT_TEAM = {"pokemon_1": "rayquaza", "ability_1": "air-lock", "nature_1": "jolly", "ev_hp_1": 4, "ev_atk_1": 252, "ev_spe_1": 252,
                "move1_1": "dragon-ascent", "move2_1": "protect", "move3_1": "swords-dance", "move4_1": "extreme-speed",
                "pokemon_2": "kyogre", "ability_2": "drizzle", "item_2": "blue-orb", "nature_2": "modest", "ev_hp_2": 204, "ev_def_2": 204, "ev_spa_2": 44, "ev_spd_2": 4, "ev_spe_2": 52,
                "move1_2": "origin-pulse", "move2_2": "ice-beam", "move3_2": "water-spout", "move4_2": "protect",
                "pokemon_3": "gengar", "ability_3": "cursed-body", "item_3": "gengarite", "nature_3": "timid", "ev_hp_3": 92, "ev_def_3": 20, "ev_spa_3": 172, "ev_spd_3": 4, "ev_spe_3": 220,
                "move1_3": "protect", "move2_3": "taunt", "move3_3": "sludge-bomb", "move4_3": "will-o-wisp",
                "pokemon_4": "hitmontop", "ability_4": "intimidate", "item_4": "eject-button", "nature_4": "adamant", "ev_hp_4": 252, "ev_atk_4": 132, "ev_def_4": 76, "ev_spd_4": 44, "ev_spe_4": 4,
                "move1_4": "wide-guard", "move2_4": "fake-out", "move3_4": "close-combat", "move4_4": "feint",
                "pokemon_5": "raichu", "ability_5": "lightning-rod", "item_5": "assault-vest", "nature_5": "timid", "ev_hp_5": 36, "ev_def_5": 204, "ev_spa_5": 20, "ev_spd_5": 68, "ev_spe_5": 180,
                "move1_5": "volt-switch", "move2_5": "endeavor", "move3_5": "nuzzle",
                "pokemon_6": "bronzong", "ability_6": "levitate", "item_6": "lum-berry", "nature_6": "sassy", "ev_hp_6": 252, "ev_def_6": 68, "ev_spd_6": 188,
                "move1_6": "safeguard", "move2_6": "gyro-ball", "move3_6": "skill-swap", "move4_6": "trick-room",
                "pokemon_e1": "gengar", "ability_e1": "cursed-body", "nature_e1": "timid", "ev_hp_e1": 76, "ev_def_e1": 240, "ev_spd_e1": 4, "ev_spe_e1": 188,
                "iv_atk_e1": 0, "iv_def_e1": 30, "iv_spa_e1": 30, "move1_e1": "sludge-bomb", "move2_e1": "will-o-wisp", "move3_e1": "protect",
                "pokemon_e2": "kyogre", "ability_e2": "drizzle", "item_e2": "blue-orb", "nature_e2": "modest", "ev_hp_e2": 252, "ev_def_e2": 252, "ev_spa_e2": 4,
                "iv_atk_e2": 0, "iv_spe_e2": 0, "move1_e2": "origin-pulse", "move2_e2": "ice-beam", "move3_e2": "thunder", "move4_e2": "protect",
                "pokemon_e3": "bronzong", "ability_e3": "levitate", "item_e3": "lum-berry", "nature_e3": "relaxed", "ev_hp_e3": 252, "ev_def_e3": 188, "ev_spd_e3": 68,
                "iv_spe_e3": 4, "move1_e3": "gyro-ball", "move2_e3": "trick-room", "move3_e3": "skill-swap", "move4_e3": "safeguard",
                "pokemon_e4": "groudon", "ability_e4": "drought", "item_e4": "red-orb", "nature_e4": "quiet", "ev_hp_e4": 188, "ev_atk_e4": 44, "ev_spa_e4": 156, "ev_spd_e4": 68, "ev_spe_e4": 52,
                "move1_e4": "eruption", "move2_e4": "precipice-blades", "move3_e4": "fire-punch", "move4_e4": "protect",
                "pokemon_e5": "manectric", "ability_e5": "lightning-rod", "item_e5": "manectite", "nature_e5": "timid", "ev_hp_e5": 36, "ev_def_e5": 80, "ev_spa_e5": 168, "ev_spd_e5": 4, "ev_spe_e5": 220,
                "iv_atk_e5": 0, "iv_def_e5": 30, "iv_spa_e5": 30, "move1_e5": "volt-switch", "move2_e5": "thunder", "move3_e5": "protect",
                "pokemon_e6": "talonflame", "ability_e6": "gale-wings", "item_e6": "chesto-berry", "nature_e6": "jolly", "ev_hp_e6": 252, "ev_atk_e6": 108, "ev_def_e6": 76, "ev_spd_e6": 20, "ev_spe_e6": 52,
                "move1_e6": "brave-bird", "move2_e6": "taunt", "move3_e6": "tailwind", "move4_e6": "will-o-wisp"}


# Your team's six slots and the enemy team's six slots. Each slot has a Pokémon, its ability, item, level, nature, EVs, IVs and moves.
class TeamForm(forms.Form):
    # Each side's slots and what errors call them. The doubles calc uses the same form with two slots a side.
    YOUR_SLOTS = team_slots()
    ENEMY_SLOTS = team_slots(ENEMY)
    YOUR_NAME = "your team"
    ENEMY_NAME = "the enemy team"
    # What the page opens with when the link is empty. ?empty=1 opens it blank instead.
    DEFAULT = DEFAULT_TEAM

    # Adds the same fields for each slot. Field names end with the slot, like ev_atk_3 for your team or ev_atk_e3 for the enemy team.
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        text = {"autocomplete": "off", "spellcheck": "false"}
        number = {"class": "num", "inputmode": "numeric"}
        for slot in self.YOUR_SLOTS + self.ENEMY_SLOTS:
            self.fields[f"pokemon_{slot}"] = forms.CharField(label="Pokémon", required=False, widget=forms.TextInput(attrs={**text, "list": "pokemon-names", "placeholder": "Pick a Pokémon", "data-slug": True}))
            self.fields[f"ability_{slot}"] = forms.CharField(label="Ability", required=False)
            self.fields[f"item_{slot}"] = forms.CharField(label="Item", required=False, widget=forms.TextInput(attrs={**text, "list": "item-names", "placeholder": "No item", "data-slug": True}))
            self.fields[f"level_{slot}"] = forms.IntegerField(label="Level", min_value=MIN_LEVEL, max_value=MAX_LEVEL, initial=DEFAULT_LEVEL, required=False, widget=forms.NumberInput(attrs={**number, "data-default": DEFAULT_LEVEL}))
            self.fields[f"nature_{slot}"] = forms.ChoiceField(label="Nature", choices=NATURE_CHOICES, initial=DEFAULT_NATURE, required=False, widget=forms.Select(attrs={"data-default": DEFAULT_NATURE}))
            for key, stat in STAT_KEYS.items():
                self.fields[f"iv_{key}_{slot}"] = forms.IntegerField(label=f"{STAT_LABELS[stat]} IVs", min_value=0, max_value=MAX_IV, initial=MAX_IV, required=False, widget=forms.NumberInput(attrs={**number, "data-default": MAX_IV, "aria-label": f"{STAT_LABELS[stat]} IVs"}))
                self.fields[f"ev_{key}_{slot}"] = forms.IntegerField(label=f"{STAT_LABELS[stat]} EVs", min_value=0, max_value=MAX_EV, initial=0, required=False, widget=forms.NumberInput(attrs={**number, "data-default": 0, "aria-label": f"{STAT_LABELS[stat]} EVs"}))
            for move in range(1, MOVE_SLOTS + 1):
                self.fields[f"move{move}_{slot}"] = forms.CharField(label=f"Move {move}", required=False, widget=forms.TextInput(attrs={**text, "list": f"moves-{slot}", "placeholder": "No move", "aria-label": f"Move {move}", "data-slug": True}))

    # The team's link only has the values that were changed, so this fills in the rest (level 50, neutral nature, 31 IVs, 0 EVs).
    @classmethod
    def with_defaults(cls, data):
        defaults = {name: field.initial for name, field in cls().fields.items() if field.initial is not None}
        return {**defaults, **data.dict()}

    # Checks both teams.
    def clean(self):
        data = super().clean()
        data["team"] = self.clean_team(data, self.YOUR_SLOTS, self.YOUR_NAME)
        data["enemy_team"] = self.clean_team(data, self.ENEMY_SLOTS, self.ENEMY_NAME)
        return data

    # Checks one team's slots. Like in real formats, a team can't have the same Pokémon twice, but the two teams can share Pokémon.
    def clean_team(self, data, slots, team_name):
        team = []
        for slot in slots:
            species = self.clean_pokemon(data, slot, team, team_name)
            if species is not None:
                species = self.clean_set(data, slot, species)
            team.append(species)
        return team

    # Looks up a slot's Pokémon. Returns None if the slot is empty, the name is wrong or the Pokémon (or another form of it) is already on the team.
    def clean_pokemon(self, data, slot, team, team_name):
        typed = (data.get(f"pokemon_{slot}") or "").strip()
        species = Species.objects.filter(name=slug(typed)).first() if typed else None
        if typed and species is None:
            self.add_error(f"pokemon_{slot}", f"{typed} isn't a Pokémon.")
        # Forms count as the same Pokémon, so Raichu and Raichu-Alola can't both be on a team.
        elif species is not None and species.number in [pokemon.number for pokemon in team if pokemon]:
            self.add_error(f"pokemon_{slot}", f"{pretty(species.name)} is already on {team_name}.")
            return None
        return species

    # Checks a slot's ability, item, moves, EVs and IVs. A Pokémon can't know the same move twice.
    # Keeps the slot's Pokémon, ability, item and moves in cleaned_data, so the matchups can use them. Returns its Mega form if it holds its Mega Stone.
    def clean_set(self, data, slot, species):
        typed_item = data.get(f"item_{slot}") or ""
        if slug(typed_item) and slug(typed_item) not in ITEMS:
            self.add_error(f"item_{slot}", f"{typed_item} isn't an item the calc knows.")
        mega = held_form(species, slug(typed_item))
        ability = data.get(f"ability_{slot}")
        if ability and ability not in species.abilities + mega.abilities:
            self.add_error(f"ability_{slot}", f"{pretty(species.name)} can't have {pretty(ability)}.")
        species = mega
        moves = learnable_moves(species)
        picked = []
        for move in range(1, MOVE_SLOTS + 1):
            name = slug(data.get(f"move{move}_{slot}"))
            if not name:
                continue
            learned = moves.filter(name=name).first()
            if learned is None:
                self.add_error(f"move{move}_{slot}", f"{pretty(species.name)} can't learn {pretty(name)}.")
            elif learned in picked:
                self.add_error(f"move{move}_{slot}", f"{pretty(name)} is already one of its moves.")
            else:
                picked.append(learned)
        data[f"species_{slot}"] = species
        data[f"ability_{slot}"] = ability if ability in species.abilities else species.abilities[0]
        data[f"item_{slot}"] = slug(typed_item) or None
        data[f"moves_{slot}"] = picked
        try:
            data[f"build_{slot}"] = make_build(self.build(slot, data))
        except ValueError as error:
            self.add_error(f"pokemon_{slot}", str(error))
        return species

    # One slot's level, nature, EVs and IVs, in the format make_build takes. Blank fields use the defaults.
    def build(self, slot, data):
        evs = {stat: data.get(f"ev_{key}_{slot}") or 0 for key, stat in STAT_KEYS.items()}
        ivs = {stat: MAX_IV if data.get(f"iv_{key}_{slot}") is None else data[f"iv_{key}_{slot}"] for key, stat in STAT_KEYS.items()}
        return {"level": data.get(f"level_{slot}") or DEFAULT_LEVEL, "nature": data.get(f"nature_{slot}") or DEFAULT_NATURE, "evs": evs, "ivs": ivs}

    # A slot's errors with the field they're for, like "Atk EVs: Ensure this value is less than or equal to 252." An empty slot only shows errors about its Pokémon.
    def slot_errors(self, slot, has_pokemon):
        messages = []
        for name, errors in self.errors.items():
            if name.endswith(f"_{slot}") and (has_pokemon or name.startswith("pokemon_")):
                label = None if name.startswith("pokemon_") else self.fields[name].label
                messages += [f"{label}: {error}" if label else error for error in errors]
        return messages



# Doubles Calculator Form

# The screens each side can have up.
SCREENS = ("reflect", "light_screen", "aurora_veil")


# The doubles calc page: two Pokémon a side with the same sets as the team builder, plus the field.
class DoublesForm(TeamForm):
    YOUR_SLOTS = ["1", "2"]
    ENEMY_SLOTS = [f"{ENEMY}1", f"{ENEMY}2"]
    YOUR_NAME = "your side"
    ENEMY_NAME = "the enemy side"
    DEFAULT = DEFAULT_BATTLE

    # Adds the weather, terrain, each side's screens, and Helping Hand and current HP for each Pokémon.
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["weather"] = forms.ChoiceField(choices=WEATHER_CHOICES, required=False)
        self.fields["terrain"] = forms.ChoiceField(choices=TERRAIN_CHOICES, required=False)
        for side in ("yours", "enemy"):
            for screen in SCREENS:
                self.fields[f"{screen}_{side}"] = forms.BooleanField(required=False)
        for slot in self.YOUR_SLOTS + self.ENEMY_SLOTS:
            self.fields[f"helping_hand_{slot}"] = forms.BooleanField(required=False)
            self.fields[f"hp_{slot}"] = hp_field("HP")
            self.fields[f"hp_percent_{slot}"] = hp_percent_field("HP %")
import re
from django.db.models import Q
from .forms import ITEMS, MOVE_SLOTS, SHOWDOWN_NAMES, STAT_KEYS, pretty, slug, species_ids, to_id
from .models import Moves, Species
from .quick_calc import FORM_ITEMS, closest, find_species
from .stats import DEFAULT_LEVEL, DEFAULT_NATURE, MAX_IV, MAX_LEVEL, MIN_LEVEL, NATURES

# Showdown's stat names, like "SpA".
LABELS = {"hp": "HP", "atk": "Atk", "def": "Def", "spa": "SpA", "spd": "SpD", "spe": "Spe"}


# Slot fields for each set in a Showdown paste, like {"pokemon": "garchomp", "ev_atk": 252}.
def parse_team(text):
    species, items, moves = species_ids(), {to_id(item): item for item in ITEMS}, None
    sets = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "").strip()):
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        name, _, item = lines[0].partition(" @ ")
        name = re.sub(r"\s*\((M|F)\)\s*$", "", name.strip())
        # A nickname puts the species in brackets, like "Chompy (Garchomp)".
        nicknamed = re.search(r"\(([^()]+)\)\s*$", name)
        name = nicknamed.group(1) if nicknamed else name
        # Item forms like Dialga-Origin come in as the base with their item.
        match, form_item = find_species(name, species)
        fields = {"pokemon": match.name if match else slug(name)}
        if item.strip() or form_item:
            fields["item"] = items.get(to_id(item)) or slug(item) if item.strip() else form_item
        picked = []
        for line in lines[1:]:
            key, _, value = line.partition(":")
            key, value = key.strip().lower(), value.strip()
            if line.startswith("-"):
                if moves is None:
                    moves = {to_id(move): move for move in Moves.objects.values_list("name", flat=True)}
                said = line.lstrip("- ").strip()
                picked.append(moves.get(to_id(said)) or closest(said, moves) or slug(said))
            elif line.lower().endswith(" nature") and slug(line.split()[0]) in NATURES:
                fields["nature"] = slug(line.split()[0])
            elif key == "ability":
                abilities = match.abilities if match else []
                fields["ability"] = next((ability for ability in abilities if to_id(ability) == to_id(value)), slug(value))
                # Showdown has no Own Tempo Rockruff, so a form with the ability wins.
                if match and fields["ability"] not in abilities:
                    form = next((form for form in Species.objects.filter(Q(pokedex_id=match.number) | Q(dex_number=match.number)).exclude(name__contains="-mega")
                                 if fields["ability"] in form.abilities), None)
                    fields["pokemon"] = form.name if form else fields["pokemon"]
                    # The calc gives item forms like Ogerpon-Hearthflame their own ability.
                    if not form and fields.get("item") in {item for _, item in FORM_ITEMS.values()}:
                        del fields["ability"]
            elif key == "level" and value.isdigit():
                # shortcut: the calc stops at its max level, so Level 100 teams come in at that level.
                fields["level"] = max(MIN_LEVEL, min(MAX_LEVEL, int(value)))
            elif key in ("evs", "ivs"):
                for part in value.split("/"):
                    number, _, stat = part.strip().partition(" ")
                    if number.isdigit() and stat.lower() in STAT_KEYS:
                        fields[f"{key[:2]}_{stat.lower()}"] = int(number)
        fields.update({f"move{number}": move for number, move in enumerate(list(dict.fromkeys(picked))[:MOVE_SLOTS], 1)})
        sets.append(fields)
    return sets


# Link fields for a side, like pokemon_1 or ev_atk_e2. Extra sets are dropped.
def team_params(sets, slots):
    return {f"{name}_{slot}": value for slot, fields in zip(slots, sets) for name, value in fields.items()}


# Showdown's name for a Pokémon, like "Landorus" for landorus-incarnate or "Urshifu-Rapid-Strike".
def export_name(name):
    if name in EXPORT_NAMES:
        return EXPORT_NAMES[name]
    species = Species.objects.filter(name=name).first()
    if species is None:
        return pretty(name)
    forms = [form.split("-") for form in Species.objects.filter(Q(pokedex_id=species.number) | Q(dex_number=species.number)).values_list("name", flat=True)]
    shared = 0
    while all(len(form) > shared and form[shared] == forms[0][shared] for form in forms):
        shared += 1
    base, form = name.split("-")[:shared], name.split("-")[shared:]
    # The default form goes by the plain name.
    if species.dex_number is None or not form:
        return pretty("-".join(base))
    return pretty("-".join(base)) + "-" + "-".join(part.title() for part in form)


# Forms Showdown names its own way, the other way round.
EXPORT_NAMES = {name: "-".join(part.title() for part in showdown.split("-")) for name, showdown in SHOWDOWN_NAMES.items()} | {"maushold-family-of-four": "Maushold-Four"}
# Default forms Showdown calls by the plain name. The calc has just the one form, so the shared-prefix check can't spot them.
PLAIN_NAMES = ("giratina-altered", "frillish-male", "jellicent-male", "keldeo-ordinary", "pyroar-male", "aegislash-shield", "wishiwashi-solo",
               "minior-red-meteor", "mimikyu-disguised", "eiscue-ice", "morpeko-full-belly", "palafin-zero", "dudunsparce-two-segment")
EXPORT_NAMES |= {name: pretty(name.split("-")[0]) for name in PLAIN_NAMES}


# A side in Showdown's format, from the checked form.
def export_team(form, slots):
    data = form.cleaned_data
    sets = []
    for slot in slots:
        name = slug(data.get(f"pokemon_{slot}"))
        if data.get(f"species_{slot}") is None or not name:
            continue
        lines = [export_name(name) + (f" @ {pretty(data[f'item_{slot}'])}" if data.get(f"item_{slot}") else "")]
        # A Mega Stone holder keeps its own ability. The Mega's only comes in after it Mega Evolves.
        abilities = Species.objects.get(name=name).abilities
        picked = slug(form.data.get(f"ability_{slot}"))
        ability = picked if picked in abilities else data[f"ability_{slot}"] if data[f"ability_{slot}"] in abilities else abilities[0]
        lines.append(f"Ability: {pretty(ability)}")
        lines.append(f"Level: {data.get(f'level_{slot}') or DEFAULT_LEVEL}")
        evs = [f"{data[f'ev_{key}_{slot}']} {LABELS[key]}" for key in STAT_KEYS if data.get(f"ev_{key}_{slot}")]
        if evs:
            lines.append("EVs: " + " / ".join(evs))
        lines.append(f"{pretty(data.get(f'nature_{slot}') or DEFAULT_NATURE)} Nature")
        ivs = [f"{data[f'iv_{key}_{slot}']} {LABELS[key]}" for key in STAT_KEYS if data.get(f"iv_{key}_{slot}") not in (None, MAX_IV)]
        if ivs:
            lines.append("IVs: " + " / ".join(ivs))
        lines += [f"- {pretty(move.name)}" for move in data.get(f"moves_{slot}", [])]
        sets.append("\n".join(lines))
    return "\n\n".join(sets)

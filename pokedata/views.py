from urllib.parse import urlencode
from django.conf import settings
from django.db.models.functions import Coalesce
from django.http import Http404, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_POST
from .damage_calculator import ALL_SPREAD_MOVES, FOE_SPREAD_MOVES, PHYSICAL_DEFENSE_SPECIAL_MOVES, DamageCalculator, field_from_abilities
from .forms import ENEMY, ITEMS, MOVE_SLOTS, SCREENS, STAT_KEYS, STAT_LABELS, TEAM_SIZE, DamageCalcForm, DoublesForm, TeamForm, current_hp, learnable_moves, pretty, slug, team_slots
from .models import CommonSet, Moves, Species
from .quick_calc import MAX_AUDIO, MAX_LENGTH, QuickCalcError, quick_link, transcribe
from .stats import DEFAULT_LEVEL, DEFAULT_NATURE, MAX_IV, NATURES, calculate_stats


# Shows names the way people read them, like "Choice Scarf" instead of "choice-scarf". The forms turn them back into database names.
def display_names(data, fields):
    return {name: pretty(slug(value)) if name in fields else value for name, value in data.items()}


# Every Pokémon's name for the name boxes, like "Iron Valiant".
def species_names():
    return [pretty(name) for name in Species.objects.order_by("name").values_list("name", flat=True)]


def home(request):
    counts = {"species_count": Species.objects.count(), "moves_count": Moves.objects.count(), "items_count": len(ITEMS)}
    context = {name: f"{count:,}" for name, count in counts.items()}
    context["battle"] = example_battle()
    return render(request, "home.html", context)


# The doubles battle on the home page: Choice Specs Flutter Mane's Dazzling Gleam hitting both foes, next to an Intimidate Incineroar.
EXAMPLE_BATTLE = {"pokemon_1": "flutter-mane", "item_1": "choice-specs", "nature_1": "timid", "ev_spa_1": 252, "move1_1": "dazzling-gleam",
                  "pokemon_2": "incineroar", "ability_2": "intimidate", "move1_2": "flare-blitz",
                  "pokemon_e1": "chien-pao", "ev_hp_e1": 4, "pokemon_e2": "rillaboom", "ev_hp_e2": 252}


# Runs the home page's battle through the doubles calc, so its numbers are real. None if the Pokémon or moves aren't in the database.
def example_battle():
    form = form_from_query(QueryDict(urlencode(EXAMPLE_BATTLE)), DoublesForm)
    attackers = doubles_results(form)["attackers"]
    if len(attackers) != 4 or not attackers[0]["moves"]:
        return None
    data = form.cleaned_data
    gleam = attackers[0]["moves"][0]
    hits = [{"species": data[f"species_{target['slot']}"], "name": pretty(data[f"species_{target['slot']}"].name), **cell}
            for target, cell in zip(attackers[0]["targets"], gleam["cells"]) if cell]
    return {"yours": [data["species_1"], data["species_2"]], "attacker": pretty(data["species_1"].name), "move": gleam["name"], "spread": gleam["spread"],
            "hits": hits, "link": f"{reverse('doubles_calculator')}?{urlencode(EXAMPLE_BATTLE)}"}


def pokemon_table(request):
    # Alternate forms go right after their regular form, like Ursaluna-Bloodmoon after Ursaluna.
    species_list = Species.objects.all().order_by(Coalesce("dex_number", "pokedex_id"), "pokedex_id")
    return render(request, "pokemon_table.html", {"species_list": species_list})


# The team builder page. Pick up to six Pokémon for your team and six for the enemy team, and set each one's ability, item, nature, EVs, IVs and moves.
# The URL saves both teams so they can be shared.
def team_builder(request):
    query = team_query(request, TeamForm)
    form = form_from_query(query, TeamForm)
    team, enemy_team = form.cleaned_data["team"], form.cleaned_data["enemy_team"]
    context = {
        "slots": [team_slot(form, slot, species) for slot, species in zip(team_slots(), team)],
        "enemy_slots": [team_slot(form, slot, species) for slot, species in zip(team_slots(ENEMY), enemy_team)],
        "team_count": sum(species is not None for species in team),
        "enemy_count": sum(species is not None for species in enemy_team),
        "clear_team_link": team_link(query, keep_enemy=True),
        "clear_enemy_link": team_link(query, keep_enemy=False),
        "team_size": TEAM_SIZE,
        "species_names": species_names(),
        "items": [pretty(item) for item in ITEMS],
    }
    return render(request, "team_builder.html", context)


# Both teams from the URL, checked. The team builder page, the matchup grid and the doubles calc use this.
def team_form(request, form_class=TeamForm):
    return form_from_query(team_query(request, form_class), form_class)


# The page's query. With nothing in the link it's the form's example (Wolfe's 2016 team, or the doubles battle). Reset and clearing everything send ?empty=1 for a blank page.
def team_query(request, form_class):
    return request.GET or QueryDict(urlencode(form_class.DEFAULT))


# The same form from any query, like the home page's example battle.
def form_from_query(query, form_class):
    names = [f"{field}_{slot}" for slot in form_class.YOUR_SLOTS + form_class.ENEMY_SLOTS for field in ("pokemon", "item", *[f"move{move}" for move in range(1, MOVE_SLOTS + 1)])]
    data = form_class.with_defaults(query)
    # fill=<slot> fills that slot with its common set.
    fill = query.get("fill")
    if fill in form_class.YOUR_SLOTS + form_class.ENEMY_SLOTS:
        data.update(common_set_fields(data.get(f"pokemon_{fill}"), fill))
    form = form_class(display_names(data, names))
    form.is_valid()
    return form


# A Pokémon's common set as one slot's form fields.
def common_set_fields(name, slot):
    common = CommonSet.objects.filter(name=slug(name)).first()
    if common is None:
        return {}
    fields = {f"ability_{slot}": common.ability, f"item_{slot}": common.item, f"nature_{slot}": common.nature}
    fields.update({f"ev_{key}_{slot}": common.evs[key] for key in STAT_KEYS})
    fields.update({f"move{number}_{slot}": move for number, move in enumerate(common.moves, 1)})
    return fields


# The matchup grid for the team builder. It loads on its own after the page, since it runs a damage calc for every pair of Pokémon.
def team_matchups(request):
    form = team_form(request)
    return render(request, "team_matchups.html", matchup_grid(form))


# Your team against the enemy team: for each pair, your best hit on the enemy and its best hit on you. Slots with errors are left out.
def matchup_grid(form):
    data = form.cleaned_data
    yours = ready_slots(form, team_slots(), data["team"])
    enemies = ready_slots(form, team_slots(ENEMY), data["enemy_team"])
    rows = []
    for slot, species in yours:
        cells = [{"yours": best_hit(data, slot, enemy), "theirs": best_hit(data, enemy, slot)} for enemy, enemy_species in enemies]
        rows.append({"slot": slot, "species": species, "name": pretty(species.name), "cells": cells})
    return {"rows": rows, "enemies": [{"slot": slot, "species": species, "name": pretty(species.name)} for slot, species in enemies],
            "team_count": len(yours), "enemy_count": len(enemies)}


# One team's slots that have a Pokémon and no mistakes in its set.
def ready_slots(form, slots, team):
    return [(slot, species) for slot, species in zip(slots, team) if species is not None and not form.slot_errors(slot, True)]


# The attacker's strongest move on the defender, at full HP with no boosts or screens. None if it has no damaging moves picked.
# Weather and terrain come from the two Pokémon's abilities, like on the damage calculator page its link opens.
def best_hit(data, attacker, defender):
    best = None
    weather, terrain = field_from_abilities([(data[f"species_{slot}"], data[f"ability_{slot}"], data[f"item_{slot}"], data[f"build_{slot}"]) for slot in (attacker, defender)])
    for move in data[f"moves_{attacker}"]:
        if move.damage_class == "status":
            continue
        calc = DamageCalculator(data[f"species_{attacker}"], data[f"species_{defender}"], move.type, move.power, move.name, None, None, weather, terrain,
                                data[f"ability_{attacker}"], data[f"ability_{defender}"], data[f"item_{attacker}"], data[f"item_{defender}"],
                                data[f"build_{attacker}"], data[f"build_{defender}"])
        result = calc.calculate()
        if best is None or (result["max_damage"], result["min_damage"]) > (best["result"]["max_damage"], best["result"]["min_damage"]):
            best = {"move": pretty(move.name), "result": result, "link": calc_link(data, attacker, defender, move)}
    if best is not None:
        best["ko"] = ko_class(best["result"]["ko_chance"])
        best["bar"] = hp_bar_widths(best["result"])
    return best


# A link that opens the same calc on the damage calculator page. Only values that aren't the defaults go in the link.
def calc_link(data, attacker, defender, move):
    params = {"move": move.name}
    for side, slot in (("attacker", attacker), ("defender", defender)):
        build = data[f"build_{slot}"]
        params[f"{side}_pokemon"] = data[f"species_{slot}"].name
        params[f"{side}_ability"] = data[f"ability_{slot}"]
        if data[f"item_{slot}"]:
            params[f"{side}_item"] = data[f"item_{slot}"]
        if build["level"] != DEFAULT_LEVEL:
            params[f"{side}_level"] = build["level"]
        if build["nature"] != DEFAULT_NATURE:
            params[f"{side}_nature"] = build["nature"]
        for key, stat in STAT_KEYS.items():
            if build["ivs"][stat] != MAX_IV:
                params[f"{side}_iv_{key}"] = build["ivs"][stat]
            if build["evs"][stat]:
                params[f"{side}_ev_{key}"] = build["evs"][stat]
    return f"{reverse('damage_calculator')}?{urlencode(params)}"


# How strong a hit is, for coloring it: "ko-1" if it can KO in one hit, "ko-2" if it can KO in two.
def ko_class(ko_chance):
    if "OHKO" in ko_chance:
        return "ko-1"
    if "2HKO" in ko_chance:
        return "ko-2"
    return ""


# A link to the team builder that keeps only one team, for the Clear buttons. Clearing the last team gives ?empty=1, so the example team doesn't come back.
def team_link(query, keep_enemy):
    kept = {name: value for name, value in query.items() if "_" in name and name.rsplit("_", 1)[-1].startswith(ENEMY) == keep_enemy}
    return f"{reverse('team_builder')}?{urlencode(kept) if kept else 'empty=1'}"


# Everything one team slot shows: the Pokémon, its fields, its real stats and its errors.
def team_slot(form, number, species):
    build = form.cleaned_data.get(f"build_{number}")
    stats = calculate_stats(species.stats, build, species.pokedex_id) if species and build else {}
    raised, lowered = NATURES[build["nature"]] if build else (None, None)
    rows = []
    for key, stat in STAT_KEYS.items():
        rows.append({"label": STAT_LABELS[stat], "base": species.stats[stat] if species else "", "stat": stats.get(stat, ""),
                     "nature": "+" if stat == raised else "-" if stat == lowered else "",
                     "iv": form[f"iv_{key}_{number}"], "ev": form[f"ev_{key}_{number}"]})
    abilities = species.abilities if species else []
    picked = form.data.get(f"ability_{number}")
    return {"number": number, "title": f"Slot {number.removeprefix(ENEMY)}", "enemy": number.startswith(ENEMY), "species": species, "name": pretty(species.name) if species else "", "field": form[f"pokemon_{number}"],
            "fields": {name: form[f"{name}_{number}"] for name in ("item", "level", "nature")},
            "abilities": [(ability, pretty(ability)) for ability in abilities], "ability": picked if picked in abilities else (abilities[0] if abilities else ""),
            "moves": [form[f"move{move}_{number}"] for move in range(1, MOVE_SLOTS + 1)],
            "move_options": [pretty(move.name) for move in learnable_moves(species).order_by("name")] if species else [],
            "rows": rows, "ev_total": sum(form.cleaned_data.get(f"ev_{key}_{number}") or 0 for key in STAT_KEYS),
            "errors": form.slot_errors(number, species is not None), **slot_hp(form, number, stats)}


# A doubles slot's HP boxes and bar. The team builder doesn't have them.
def slot_hp(form, number, stats):
    if f"hp_{number}" not in form.fields:
        return {}
    return {"hp_fields": (form[f"hp_{number}"], form[f"hp_percent_{number}"]),
            "hp": hp_details(stats, form.cleaned_data.get(f"hp_{number}"), form.cleaned_data.get(f"hp_percent_{number}"))}


# The doubles calc page. Two Pokémon a side with full sets, and every hit each one can make with doubles rules.
# With nothing in the link it opens on DEFAULT_BATTLE to show how it works. Reset and clearing every slot go to ?empty=1 for a blank battle.
def doubles_calculator(request):
    form = team_form(request, DoublesForm)
    data = form.cleaned_data
    context = {
        "form": form,
        "your_slots": [team_slot(form, slot, species) for slot, species in zip(DoublesForm.YOUR_SLOTS, data["team"])],
        "enemy_slots": [team_slot(form, slot, species) for slot, species in zip(DoublesForm.ENEMY_SLOTS, data["enemy_team"])],
        "results": doubles_results(form),
        "species_names": species_names(),
        "items": [pretty(item) for item in ITEMS],
        "quick_calc": settings.QUICK_CALC,
        "voice": settings.VOICE,
    }
    return render(request, "doubles_calculator.html", context)


# Every hit each Pokémon on the field can make, with spread moves, Intimidate, Helping Hand, doubles screens and the allies' abilities. Slots with errors are left out.
def doubles_results(form):
    data = form.cleaned_data
    on_field = dict(ready_slots(form, DoublesForm.YOUR_SLOTS, data["team"]) + ready_slots(form, DoublesForm.ENEMY_SLOTS, data["enemy_team"]))
    # A blank weather or terrain box uses what the abilities on the field set.
    weather, terrain = field_from_abilities([(data[f"species_{slot}"], data[f"ability_{slot}"], data[f"item_{slot}"], data[f"build_{slot}"]) for slot in on_field])
    data["weather"] = data["weather"] or weather or ""
    data["terrain"] = data["terrain"] or terrain or ""
    boosts, effects = intimidate(data, on_field)
    effects += doubles_effects(data, on_field)
    return {"attackers": [doubles_attacker(data, slot, on_field, boosts) for slot in on_field], "effects": effects}


# The other slot on the same side, like "2" for "1" or "e1" for "e2".
def ally_slot(slot):
    number = "2" if slot.endswith("1") else "1"
    return f"{ENEMY}{number}" if slot.startswith(ENEMY) else number


# The two slots on the other side.
def foe_slots(slot):
    return DoublesForm.YOUR_SLOTS if slot.startswith(ENEMY) else DoublesForm.ENEMY_SLOTS


# A slot's Pokémon for the page, like "Your Garchomp" or "Enemy Heatran". lower=True for the middle of a sentence.
def slot_label(data, slot, lower=False):
    label = f"{'Enemy' if slot.startswith(ENEMY) else 'Your'} {pretty(data[f'species_{slot}'].name)}"
    return label[0].lower() + label[1:] if lower else label


# The ability of a slot's ally, or None if its ally isn't on the field.
def ally_ability(data, slot, on_field):
    ally = ally_slot(slot)
    return data[f"ability_{ally}"] if ally in on_field else None


# Abilities that stop Intimidate, and the ones that raise Attack instead. Same as Smogon's calc.
INTIMIDATE_BLOCKERS = {"clear-body", "white-smoke", "hyper-cutter", "full-metal-body", "inner-focus", "own-tempo", "oblivious", "scrappy"}
INTIMIDATE_RAISERS = {"contrary", "defiant", "guard-dog"}


# Each Pokémon's stat stages after every Intimidate on the other side, and a line saying what each one did.
def intimidate(data, on_field):
    boosts = {slot: {"attack": 0, "special-attack": 0} for slot in on_field}
    effects = []
    for source in on_field:
        if data[f"ability_{source}"] != "intimidate":
            continue
        for target in foe_slots(source):
            if target not in on_field:
                continue
            # Mirror Armor bounces the drop back onto the Intimidate user.
            if data[f"ability_{target}"] == "mirror-armor":
                text = f"bounces off {slot_label(data, target, lower=True)}'s Mirror Armor and {intimidated(data, boosts, source)}"
            else:
                text = intimidated(data, boosts, target)
            effects.append(f"{slot_label(data, source)}'s Intimidate {text}.")
    return boosts, effects


# What Intimidate does to one Pokémon, with its stat stages changed in boosts. Returns the end of the line, like "lowers enemy Garchomp's Atk by 1".
def intimidated(data, boosts, slot):
    ability, name = data[f"ability_{slot}"], slot_label(data, slot, lower=True)
    if ability in INTIMIDATE_BLOCKERS or data[f"item_{slot}"] == "clear-amulet":
        return f"doesn't affect {name} ({pretty(ability) if ability in INTIMIDATE_BLOCKERS else 'Clear Amulet'})"
    change = 1 if ability in INTIMIDATE_RAISERS else -2 if ability == "simple" else -1
    boosts[slot]["attack"] = max(-6, min(6, boosts[slot]["attack"] + change))
    text = f"{'raises' if change > 0 else 'lowers'} {name}'s Atk by {abs(change)}"
    if ability == "competitive":
        boosts[slot]["special-attack"] = min(6, boosts[slot]["special-attack"] + 2)
        text += " and raises its SpA by 2"
    if ability in INTIMIDATE_RAISERS or ability in ("simple", "competitive"):
        text += f" ({pretty(ability)})"
    return text


# What each ally ability does to its partner, for the lines above the damage.
ALLY_EFFECTS = {
    "friend-guard": "{ally}'s Friend Guard: {pokemon} takes 25% less damage.",
    "battery": "{ally}'s Battery: {pokemon}'s special moves do 30% more damage.",
    "power-spot": "{ally}'s Power Spot: {pokemon}'s moves do 30% more damage.",
    "steely-spirit": "{ally}'s Steely Spirit: {pokemon}'s Steel moves do 50% more damage.",
    "flower-gift": "{ally}'s Flower Gift: {pokemon}'s Atk and SpD go up by 50% in the sun.",
}


# Lines for the allies' abilities, Helping Hand and screens, so it's clear what changed the damage.
def doubles_effects(data, on_field):
    effects = []
    for slot in on_field:
        ally = ally_slot(slot)
        ability = data[f"ability_{ally}"] if ally in on_field else None
        if ability in ALLY_EFFECTS and (ability != "flower-gift" or data["weather"] in ("sun", "extreme-sun")):
            effects.append(ALLY_EFFECTS[ability].format(ally=slot_label(data, ally), pokemon=slot_label(data, slot, lower=True)))
        if data[f"helping_hand_{slot}"]:
            effects.append(f"Helping Hand: {slot_label(data, slot, lower=True)}'s moves do 50% more damage.")
        known = [pretty(name) for name in dict.fromkeys(ally_support(data, slot, on_field, ATTACK_SUPPORT) + ally_support(data, slot, on_field, DEFENSE_SUPPORT))
                 if name != "helping-hand" or not data[f"helping_hand_{slot}"]]
        if known:
            effects.append(f"{slot_label(data, ally)} knows {', '.join(known)}. Tagged lines show the damage if it helps {slot_label(data, slot, lower=True)}.")
    for side, name in (("yours", "your side"), ("enemy", "the enemy side")):
        for screen in SCREENS:
            if data[f"{screen}_{side}"]:
                effects.append(f"{pretty(screen.replace('_', '-'))} is up on {name}. In doubles it cuts the damage by about a third instead of half.")
    return effects


# One Pokémon's damaging moves and what each does to every Pokémon it can hit. Single-target moves show on each foe, and moves like Earthquake hit the ally too.
def doubles_attacker(data, slot, on_field, boosts):
    ally = ally_slot(slot)
    foes = [foe for foe in foe_slots(slot) if foe in on_field]
    moves = [move for move in data[f"moves_{slot}"] if move.damage_class != "status"]
    hits_ally = ally in on_field and any(move.name in ALL_SPREAD_MOVES for move in moves)
    targets = foes + ([ally] if hits_ally else [])
    rows = []
    for move in moves:
        hit = foes + ([ally] if move.name in ALL_SPREAD_MOVES and ally in on_field else [])
        cells = [doubles_hit(data, slot, target, move, hit, boosts, on_field) if target in hit else None for target in targets]
        rows.append({"name": pretty(move.name), "spread": any(cell and cell["spread"] for cell in cells), "cells": cells})
    return {"slot": slot, "label": slot_label(data, slot), "species": data[f"species_{slot}"], "enemy": slot.startswith(ENEMY),
            "targets": [{"slot": target, "label": slot_label(data, target), "ally": target == ally} for target in targets], "moves": rows}


# One hit in doubles. A spread move only does 75% when it has more than one target. Expanding Force spreads in Psychic Terrain if the user is on the ground.
def doubles_hit(data, attacker, defender, move, targets, boosts, on_field):
    side = "enemy" if defender.startswith(ENEMY) else "yours"
    calc = DamageCalculator(data[f"species_{attacker}"], data[f"species_{defender}"], move.type, move.power, move.name, None, None, data["weather"] or None, data["terrain"] or None,
                            data[f"ability_{attacker}"], data[f"ability_{defender}"], data[f"item_{attacker}"], data[f"item_{defender}"], data[f"build_{attacker}"], data[f"build_{defender}"])
    spreads = move.name in FOE_SPREAD_MOVES or move.name in ALL_SPREAD_MOVES or (move.name == "expanding-force" and data["terrain"] == "psychic-terrain" and calc.grounded_attacker())
    spread = spreads and len(targets) > 1
    options = {"attacker_boosts": boosts[attacker], "defender_boosts": boosts[defender],
               "attacker_hp": current_hp(calc.attacker_stats["hp"], data[f"hp_{attacker}"], data[f"hp_percent_{attacker}"]),
               "defender_hp": current_hp(calc.defender_stats["hp"], data[f"hp_{defender}"], data[f"hp_percent_{defender}"]),
               "reflect": data[f"reflect_{side}"], "light_screen": data[f"light_screen_{side}"], "aurora_veil": data[f"aurora_veil_{side}"],
               "doubles": True, "spread": spread, "helping_hand": data[f"helping_hand_{attacker}"],
               "attacker_ally_ability": ally_ability(data, attacker, on_field), "defender_ally_ability": ally_ability(data, defender, on_field)}
    result = calc.calculate(**options)
    kind = "ally" if side == ("enemy" if attacker.startswith(ENEMY) else "yours") else "theirs" if attacker.startswith(ENEMY) else "yours"
    support = [] if kind == "ally" else support_lines(data, calc, attacker, defender, options, result, on_field)
    return {"result": result, "ko": ko_class(result["ko_chance"]), "spread": spread, "kind": kind, "bar": hp_bar_widths(result), "support": support}


# Ally moves that raise the attacker's damage, and the stat stages they give. Helping Hand boosts power instead.
# Gear Up only helps Plus and Minus, and Rototiller only helps grounded Grass types.
ATTACK_SUPPORT = {"helping-hand": None, "howl": {"attack": 1}, "coaching": {"attack": 1}, "decorate": {"attack": 2, "special-attack": 2},
                  "gear-up": {"attack": 1, "special-attack": 1}, "rototiller": {"attack": 1, "special-attack": 1}}
# Ally moves that lower the damage the target takes. Flower Shield only helps Grass types, and Magnetic Flux only helps Plus and Minus.
DEFENSE_SUPPORT = {"coaching": {"defense": 1}, "aromatic-mist": {"special-defense": 1}, "flower-shield": {"defense": 1}, "magnetic-flux": {"defense": 1, "special-defense": 1}}
PLUS_MINUS = ("plus", "minus")
# Short tags for the long names, so a line fits in a narrow cell.
SUPPORT_TAGS = {"helping-hand": "HH", "aromatic-mist": "A. Mist", "flower-shield": "F. Shield", "magnetic-flux": "M. Flux"}


# The support moves a slot's ally has picked, in move order. None if the ally isn't on the field.
def ally_support(data, slot, on_field, table):
    ally = ally_slot(slot)
    return [move.name for move in data[f"moves_{ally}"] if move.name in table] if ally in on_field else []


# Stat stages with a support move's stages added, kept between -6 and +6.
def with_stages(boosts, stages):
    return {**boosts, **{stat: max(-6, min(6, boosts.get(stat, 0) + stage)) for stat, stage in stages.items()}}


# The extra lines under a hit: the damage if an ally uses a support move. Only moves the ally has picked that change this hit's damage.
def support_lines(data, calc, attacker, defender, options, result, on_field):
    tries = []
    for name in ally_support(data, attacker, on_field, ATTACK_SUPPORT):
        if name == "helping-hand":
            if not options["helping_hand"]:
                tries.append((name, attacker, {"helping_hand": True}))
        elif (name != "gear-up" or data[f"ability_{attacker}"] in PLUS_MINUS) and (name != "rototiller" or ("grass" in calc.attacker.types and calc.grounded_attacker())):
            tries.append((name, attacker, {"attacker_boosts": with_stages(options["attacker_boosts"], ATTACK_SUPPORT[name])}))
    for name in ally_support(data, defender, on_field, DEFENSE_SUPPORT):
        if (name != "flower-shield" or "grass" in calc.defender.types) and (name != "magnetic-flux" or data[f"ability_{defender}"] in PLUS_MINUS):
            tries.append((name, defender, {"defender_boosts": with_stages(options["defender_boosts"], DEFENSE_SUPPORT[name])}))
    lines = []
    for name, helped, change in tries:
        boosted = calc.calculate(**{**options, **change})
        if (boosted["min_damage"], boosted["max_damage"]) != (result["min_damage"], result["max_damage"]):
            # The KO only gets its own line when it's a 2HKO or OHKO that changed. The rest is in the hover text.
            lines.append({"move": pretty(name), "short": SUPPORT_TAGS.get(name, pretty(name)), "by": slot_label(data, ally_slot(helped)), "result": boosted,
                          "new_ko": boosted["ko_chance"] != result["ko_chance"] and bool(ko_class(boosted["ko_chance"])), "guard": helped == defender})
    return lines


def moves(request):
    moves_list = Moves.objects.all().order_by("id")
    return render(request, "moves.html", {"moves_list": moves_list})


# The damage calculator page. Reads the form from the URL, runs calculate() and shows the dmg rolls, % and KO chance.
def damage_calculator(request):
    data = DamageCalcForm.default_data(matchup="empty" not in request.GET)
    data.update(request.GET.dict())
    form = DamageCalcForm(display_names(data, [f"{side}_{field}" for side in ("attacker", "defender") for field in ("pokemon", "item")]))
    result = description = hp_bar = None
    if form.is_valid():
        calc = form.make_calculator()
        result = calc.calculate(**form.calc_options(calc))
        description = describe_calc(form.cleaned_data, result)
        hp_bar = hp_bar_widths(result)
    attacker = form.cleaned_data.get("attacker_species")
    context = {
        "form": form,
        "result": result,
        "description": description,
        "hp_bar": hp_bar,
        "attacker": side_details(form, "attacker"),
        "defender": side_details(form, "defender"),
        "moves": move_choices(attacker, form.cleaned_data.get("move_data")) if attacker else [],
        "selected_move": form.data.get("move"),
        "species_names": species_names(),
        "items": [pretty(item) for item in ITEMS],
        "effectiveness": effectiveness_text(result["effectiveness"]) if result else None,
        "quick_calc": settings.QUICK_CALC,
        "voice": settings.VOICE,
    }
    return render(request, "damage_calculator.html", context)


# Turns a typed or spoken battle into a calc link. Sends back the text too, so the box shows what the mic heard. 404 without an API key.
@require_POST
def quick_calc(request):
    if not settings.QUICK_CALC:
        raise Http404
    text = request.POST.get("text", "").strip()
    audio = request.FILES.get("audio")
    try:
        if audio and settings.VOICE:
            if audio.size > MAX_AUDIO:
                raise QuickCalcError("That recording is too long. Keep it under a minute.")
            text = transcribe(audio)
        if not text or len(text) > MAX_LENGTH:
            raise QuickCalcError(f"Describe a battle in {MAX_LENGTH} characters or less.")
        return JsonResponse({"url": quick_link(text), "text": text})
    except QuickCalcError as error:
        return JsonResponse({"error": str(error), "text": text}, status=400)


# A Pokémon's abilities, damaging moves and common set for the calc page.
def pokemon_options(request, name):
    species = get_object_or_404(Species, name=name.strip().lower())
    abilities = [{"name": ability, "label": pretty(ability)} for ability in species.abilities]
    moves = [{"name": move.name, "label": pretty(move.name)} for move in damaging_moves(species)]
    common = CommonSet.objects.filter(name=species.name).first()
    common_set = {"ability": common.ability, "item": common.item, "nature": common.nature, "evs": common.evs, "moves": common.moves} if common else None
    return JsonResponse({"name": species.name, "abilities": abilities, "moves": moves, "set": common_set})


# The damaging moves a Pokémon can learn, sorted by name. Falls back to every damaging move if it has none, like Ditto, which copies the foe's moves.
def damaging_moves(species):
    moves = Moves.objects.exclude(damage_class="status").order_by("name")
    learned = learnable_moves(species).exclude(damage_class="status").order_by("name")
    return learned if learned.exists() else moves


# The attacker's move dropdown. A move it can't learn still shows up if it was picked (from a shared link, for example).
def move_choices(species, picked_move):
    choices = [(move.name, pretty(move.name)) for move in damaging_moves(species)]
    if picked_move and picked_move.name not in [name for name, label in choices]:
        choices.insert(0, (picked_move.name, pretty(picked_move.name)))
    return choices


# One side's Pokémon, ability dropdown and stat table (base stat, IVs, EVs, stat stage and real stat).
def side_details(form, side):
    species = form.cleaned_data.get(f"{side}_species")
    build = form.cleaned_data.get(f"{side}_build")
    stats = calculate_stats(species.stats, build, species.pokedex_id) if species and build else {}
    raised, lowered = NATURES[build["nature"]] if build else (None, None)
    rows = []
    for key, stat in STAT_KEYS.items():
        rows.append({"label": STAT_LABELS[stat], "base": species.stats[stat] if species else "", "stat": stats.get(stat, ""),
                     "nature": "+" if stat == raised else "-" if stat == lowered else "",
                     "iv": form[f"{side}_iv_{key}"], "ev": form[f"{side}_ev_{key}"], "boost": form[f"{side}_boost_{key}"] if key != "hp" else None})
    abilities = species.abilities if species else []
    picked = form.data.get(f"{side}_ability")
    fields = {name: form[f"{side}_{name}"] for name in ("pokemon", "item", "level", "nature", "status", "hp", "hp_percent")}
    hp = hp_details(stats, form.cleaned_data.get(f"{side}_hp"), form.cleaned_data.get(f"{side}_hp_percent"))
    return {"species": species, "hp": hp, "name": pretty(species.name) if species else "", "rows": rows, "fields": fields, "ev_total": sum(form.cleaned_data.get(f"{side}_ev_{key}") or 0 for key in STAT_KEYS),
            "abilities": [(ability, pretty(ability)) for ability in abilities], "ability": picked if picked in abilities else (abilities[0] if abilities else "")}


# A one-line summary of the calc like Smogon's, such as "252+ Atk Choice Band Garchomp Earthquake vs. 252 HP / 0 Def Snorlax: 100-118 (42.5 - 50.2%) -- Possible 2HKO".
def describe_calc(data, result):
    move = data["move_data"]
    physical = result["category"] == "physical"
    attack_stat = None if move.name == "foul-play" else "defense" if move.name == "body-press" else "attack" if physical else "special-attack"
    defense_stat = "defense" if physical or move.name in PHYSICAL_DEFENSE_SPECIAL_MOVES else "special-defense"
    attacker = [boost_text(data, "attacker", attack_stat), ev_text(data["attacker_build"], attack_stat), level_text(data["attacker_build"]),
                pretty(data["attacker_item"]), pretty(data["attacker_species"].name), pretty(move.name)]
    defender = [boost_text(data, "defender", defense_stat), f"{data['defender_build']['evs']['hp']} HP /", ev_text(data["defender_build"], defense_stat),
                level_text(data["defender_build"]), pretty(data["defender_item"]), pretty(data["defender_species"].name)]
    extras = []
    if data["weather"]:
        extras.append(f"in {pretty(data['weather'])}")
    if data["terrain"]:
        extras.append(f"on {pretty(data['terrain'])}")
    if data["aurora_veil"] or (data["reflect"] and physical) or (data["light_screen"] and not physical):
        extras.append("through " + ("Aurora Veil" if data["aurora_veil"] else "Reflect" if physical else "Light Screen"))
    if result["critical_hit"]:
        extras.append("on a critical hit")
    summary = " ".join(part for part in attacker + ["vs."] + defender + extras if part)
    return f"{summary}: {result['min_damage']}-{result['max_damage']} ({result['min_percent']:g} - {result['max_percent']:g}%) -- {result['ko_chance']}"


# The EVs in a stat with a + or - for the nature, like "252+ Atk".
def ev_text(build, stat):
    if stat is None:
        return ""
    raised, lowered = NATURES[build["nature"]]
    sign = "+" if stat == raised else "-" if stat == lowered else ""
    return f"{build['evs'][stat]}{sign} {STAT_LABELS[stat]}"


# A side's stat stage in a stat, like "+2". Blank if it's 0.
def boost_text(data, side, stat):
    key = next((key for key, name in STAT_KEYS.items() if name == stat), None)
    if key is None:
        return ""
    stage = data.get(f"{side}_boost_{key}") or 0
    return f"{stage:+d}" if stage else ""


# "Lvl 30" for any level that isn't the default 50.
def level_text(build):
    return "" if build["level"] == DEFAULT_LEVEL else f"Lvl {build['level']}"


# How much of the defender's HP bar is left after the lowest and highest rolls, as % widths for the HP bar.
def hp_bar_widths(result):
    current = result["defender_hp"] * 100 / result["defender_max_hp"]
    after_min = max(0.0, current - result["min_percent"])
    after_max = max(0.0, current - result["max_percent"])
    return {"current": round(current, 1), "after_min": round(after_min, 1), "after_max": round(after_max, 1), "range": round(after_min - after_max, 1), "color": hp_color(after_min)}


# The HP bar's color, like in the games: green above half, yellow above a fifth, red below that.
def hp_color(percent):
    return "green" if percent > 50 else "yellow" if percent > 20 else "red"


# A Pokémon's HP box: its max HP, current HP, the % left and the bar's color. None until its stats are known.
def hp_details(stats, hp, percent):
    if not stats:
        return None
    current = current_hp(stats["hp"], hp, percent)
    left = current * 100 / stats["hp"]
    return {"max": stats["hp"], "current": current, "percent": round(left, 1), "color": hp_color(left)}


# "Neutral" for 1x, otherwise the multiplier, like "2x effective".
def effectiveness_text(effectiveness):
    return "Neutral" if effectiveness == 1 else f"{effectiveness:g}x effective"
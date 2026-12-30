import json
import logging
from difflib import get_close_matches
from urllib.parse import urlencode
import anthropic
import requests
from django.conf import settings
from django.urls import reverse
from .damage_calculator import MEGA_STONES, SPRITE_FORM_ITEMS, mega_evolve
from .forms import ITEMS, MOVE_SLOTS, STAT_KEYS, TERRAIN_CHOICES, WEATHER_CHOICES, learnable_moves, pretty, species_ids, to_id
from .models import CommonSet, Moves, Species
from .stats import DEFAULT_NATURE, NATURES

CLAUDE_MODEL = "claude-haiku-5-5"
GEMINI_MODEL = "gemini-flash-lite-latest"
OPENAI_MODEL = "gpt-5-mini"
GROQ_MODEL = "openai/gpt-oss-120b"
# shortcut: free OpenRouter models come and go, swap this if it disappears.
OPEN_ROUTER_MODEL = "nvidia/nemotron-3.5-super-vl:free"
BUSY = "Quick calc is busy. Try again in a minute."
DOWN = "Quick calc isn't working right now. Try again later."
UNREADABLE = "Couldn't read that. Try rewording it."
MAX_LENGTH = 300
# Groq's free speech-to-text model, and the biggest recording (about a minute).
VOICE_MODEL = "whisper-large-v3-turbo"
MAX_AUDIO = 1_000_000
UNHEARD = "Couldn't hear that. Try again."
# Logs why an AI call failed.
log = logging.getLogger(__name__)
# Ways the AI says a Pokémon holds nothing.
NO_ITEM = {"none", "noitem", "nothing"}
# The calc's weather and terrain values. "" means none.
WEATHERS = [value for value, _ in WEATHER_CHOICES]
TERRAINS = [value for value, _ in TERRAIN_CHOICES]

SYSTEM = """You read a Pokémon battle description and fill in a damage calculator. You never calculate damage.
- format: "doubles" if it says doubles or puts two Pokémon on a side, otherwise "singles".
- yours: the attacker's side. enemy: the other side. Use each Pokémon's English name, like "Flutter Mane".
- For a Mega, use the regular Pokémon with its Mega Stone as the item, like "Charizard" holding "Charizardite Y".
- For a regional or other form, put the form after the name, like "Ninetales-Alola", "Slowking-Galar", "Ursaluna-Bloodmoon" or "Rotom-Wash".
- For each Pokémon, only fill in the item, ability, nature and moves the user said. Use "" and [] for the rest. Never guess a set.
- item: "" if the user didn't name an item. Only use "none" when the user said the Pokémon holds nothing, like "no item" or "holding nothing".
- hp: the percent of HP the Pokémon has left, like 50 for "50% hp", "half health" or "at half". Use 100 if the user didn't say.
- attacker, move, target: who attacks, with what, and who it hits. Use "" for any the user didn't say.
- weather: the weather the user said, like "rain" for "in rain". terrain: the terrain the user said, like "grassy-terrain". Use "" if they didn't say."""

POKEMON = {
    "type": "object",
    "properties": {"name": {"type": "string"}, "item": {"type": "string"}, "ability": {"type": "string"}, "nature": {"type": "string"},
                   "moves": {"type": "array", "items": {"type": "string"}}, "hp": {"type": "integer"}},
    "required": ["name", "item", "ability", "nature", "moves", "hp"],
    "additionalProperties": False,
}
SCHEMA = {
    "type": "object",
    "properties": {"format": {"type": "string", "enum": ["singles", "doubles"]}, "yours": {"type": "array", "items": POKEMON},
                   "enemy": {"type": "array", "items": POKEMON}, "attacker": {"type": "string"}, "move": {"type": "string"}, "target": {"type": "string"},
                   "weather": {"type": "string", "enum": WEATHERS}, "terrain": {"type": "string", "enum": TERRAINS}},
    "required": ["format", "yours", "enemy", "attacker", "move", "target", "weather", "terrain"],
    "additionalProperties": False,
}


# A message shown in the Quick calc box.
class QuickCalcError(Exception):
    pass


# Calc link for a typed battle.
def quick_link(text):
    return build_link(read_battle(text))


# Tries each AI in order until one answers.
def read_battle(text):
    error = QuickCalcError(DOWN)
    for provider, key in settings.QUICK_CALC_KEYS.items():
        if not key:
            continue
        try:
            return tidy(json.loads(ASK[provider](text, key)))
        # A reply in an odd shape, like null content or no choices, counts as unreadable.
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, StopIteration) as failed:
            log.warning("Quick calc: %s sent an odd reply: %r", provider, failed)
            error = QuickCalcError(UNREADABLE)
        except QuickCalcError as failed:
            error = failed
    raise error


# Free models don't always follow the schema, so bad values become blank.
# Raises ValueError if it's not a battle at all, so the next AI gets a try.
def tidy(battle):
    if not isinstance(battle, dict):
        raise ValueError("not a battle")

    def text(value):
        return value if isinstance(value, str) else ""

    def texts(value):
        return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []

    def team(value):
        pokemon = [said for said in value if isinstance(said, dict)] if isinstance(value, list) else []
        return [{**{key: text(said.get(key)) for key in ("name", "item", "ability", "nature")}, "moves": texts(said.get("moves")), "hp": said.get("hp")} for said in pokemon]

    return {**{key: text(battle.get(key)) for key in ("format", "attacker", "move", "target", "weather", "terrain")}, "yours": team(battle.get("yours")), "enemy": team(battle.get("enemy"))}


# Claude's JSON for the text.
def ask_claude(text, key):
    try:
        response = anthropic.Anthropic(api_key=key).messages.create(
            model=CLAUDE_MODEL, max_tokens=4000, system=SYSTEM, messages=[{"role": "user", "content": text}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}})
    except anthropic.RateLimitError:
        raise QuickCalcError(BUSY)
    except (anthropic.APIStatusError, anthropic.APIConnectionError) as failure:
        log.warning("Quick calc: Claude failed: %s", failure)
        raise QuickCalcError(DOWN)
    if response.stop_reason != "end_turn":
        raise QuickCalcError(UNREADABLE)
    return next(block.text for block in response.content if block.type == "text")


# Gemini's JSON for the text.
def ask_gemini(text, key):
    reply = post_json(f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent", {"x-goog-api-key": key}, {
        "systemInstruction": {"parts": [{"text": SYSTEM}]}, "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": SCHEMA}})
    candidate = (reply.get("candidates") or [{}])[0]
    if candidate.get("finishReason") != "STOP":
        raise QuickCalcError(UNREADABLE)
    return "".join(part.get("text", "") for part in candidate["content"]["parts"])


# OpenAI's JSON for the text.
def ask_openai(text, key):
    return ask_chat("https://api.openai.com/v1/chat/completions", OPENAI_MODEL, text, key)


# Groq's JSON for the text. Same API as OpenAI, free tier.
def ask_groq(text, key):
    return ask_chat("https://api.groq.com/openai/v1/chat/completions", GROQ_MODEL, text, key)


# OpenRouter's JSON for the text, from a free model.
def ask_open_router(text, key):
    return ask_chat("https://openrouter.ai/api/v1/chat/completions", OPEN_ROUTER_MODEL, text, key)


# For APIs that copy OpenAI's chat completions.
def ask_chat(url, model, text, key):
    reply = post_json(url, {"Authorization": f"Bearer {key}"}, {
        "model": model, "reasoning_effort": "low", "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "battle", "strict": True, "schema": SCHEMA}}})
    choice = reply["choices"][0]
    if choice["finish_reason"] != "stop" or choice["message"].get("refusal"):
        raise QuickCalcError(UNREADABLE)
    return choice["message"]["content"]


# Speech to text with Groq. The prompt helps it spell Pokémon names.
def transcribe(audio):
    reply = post_json("https://api.groq.com/openai/v1/audio/transcriptions", {"Authorization": f"Bearer {settings.QUICK_CALC_KEYS['groq']}"}, rejected=UNHEARD,
                      data={"model": VOICE_MODEL, "language": "en", "prompt": "A Pokémon battle, like Garchomp Earthquake on Kingambit at 50% hp."},
                      files={"file": (audio.name, audio.read(), audio.content_type)})
    text = reply.get("text", "").strip() if isinstance(reply, dict) else ""
    if not text:
        raise QuickCalcError(UNHEARD)
    return text[:MAX_LENGTH]


# Posts to an AI and returns the JSON. rejected is the message for a 400, like an empty recording.
def post_json(url, headers, body=None, rejected=DOWN, **upload):
    try:
        response = requests.post(url, headers=headers, json=body, timeout=30, **upload)
    except requests.RequestException as failure:
        log.warning("Quick calc: %s failed: %s", url, failure)
        raise QuickCalcError(DOWN)
    if response.status_code == 429:
        raise QuickCalcError(BUSY)
    if not response.ok:
        log.warning("Quick calc: %s returned %s: %.300s", url, response.status_code, response.text)
        raise QuickCalcError(rejected if response.status_code == 400 else DOWN)
    return response.json()


ASK = {"gemini": ask_gemini, "groq": ask_groq, "open_router": ask_open_router, "anthropic": ask_claude, "openai": ask_openai}


# The closest match to a typed name, or None.
def closest(name, options):
    match = get_close_matches(to_id(name), options, n=1, cutoff=0.7)
    return options[match[0]] if match else None


# Forms the calc makes from an item, like "charizardmegay" -> (6, "charizardite-y").
FORM_ITEMS = {to_id(mega["name"]): (mega["pokedex_id"], stone) for stone, mega in MEGA_STONES.items()} | {to_id(name): (number, item) for item, (number, name) in SPRITE_FORM_ITEMS.items()}
REGIONS = {"alolan": "alola", "galarian": "galar", "hisuian": "hisui", "paldean": "paldea"}


# A Pokémon and the item its form needs ("" if none), or (None, "").
def find_species(name, species):
    words = name.replace("-", " ").split()
    # "Mega Charizard Y" -> "Charizard Mega Y", "Alolan Ninetales" -> "Ninetales Alola".
    swapped = words[1:2] + [REGIONS.get(words[0].lower(), words[0])] + words[2:] if len(words) > 1 else words
    for key in (to_id(name), to_id(" ".join(swapped))):
        if key in species:
            return species[key], ""
        if key in FORM_ITEMS:
            number, item = FORM_ITEMS[key]
            return Species.objects.filter(pokedex_id=number).first(), item
    # Forms the calc doesn't have, like Tatsugiri-Stretchy, fall back to the base.
    parts = name.split("-")
    shorter = (species.get(to_id("-".join(parts[:size]))) for size in range(len(parts) - 1, 0, -1))
    return next((form for form in shorter if form), None) or closest(name, species), ""


# Checks the AI's answer against the database and builds the link.
def build_link(battle):
    species, problems = species_ids(), []
    # Some AIs send blank Pokémon, so skip those.
    yours = [pokemon for pokemon in (check_pokemon(said, species, problems) for said in battle["yours"] if said["name"].strip()) if pokemon]
    enemy = [pokemon for pokemon in (check_pokemon(said, species, problems) for said in battle["enemy"] if said["name"].strip()) if pokemon]
    attacker = find_species(battle["attacker"], species)[0] if battle["attacker"] else None
    # AIs sometimes put the attacker on the wrong side.
    if attacker and attacker.name in names(enemy) and attacker.name not in names(yours):
        yours, enemy = enemy, yours
    if not problems and (not yours or not enemy):
        problems.append("Name at least one Pokémon on each side.")
    if problems:
        raise QuickCalcError(" ".join(problems))
    # Drop weather or terrain the calc doesn't know.
    field = {key: battle.get(key) for key, options in (("weather", WEATHERS), ("terrain", TERRAINS)) if battle.get(key) and battle.get(key) in options}
    user = next((pokemon for pokemon in yours if attacker and pokemon["species"] == attacker), yours[0])
    move = check_move(battle["move"], user) if battle["move"] else None
    if move:
        user["moves"] = [move] + [name for name in user["moves"] if name != move]
    # Two Pokémon on a side is doubles, even if the AI said singles.
    if battle["format"] == "doubles" or len(yours) > 1 or len(enemy) > 1:
        # The attacker goes in slot 1.
        return doubles_link(([user] + [pokemon for pokemon in yours if pokemon is not user])[:2], enemy[:2], field)
    target = find_species(battle["target"], species)[0] if battle["target"] else None
    defender = next((pokemon for pokemon in enemy if target and pokemon["species"] == target), enemy[0])
    return singles_link(user, defender, move, field)


# The species names in a list of checked Pokémon.
def names(team):
    return [pokemon["species"].name for pokemon in team]


# The common set with what the user said on top.
def check_pokemon(said, species, problems):
    match, form_item = find_species(said["name"], species)
    if match is None:
        problems.append(f"Couldn't find a Pokémon called \"{said['name']}\".")
        return None
    common = CommonSet.objects.filter(name=match.name).first()
    pokemon = {"species": match, "ability": common.ability if common else match.abilities[0], "item": common.item if common else "",
               "nature": common.nature if common else DEFAULT_NATURE, "evs": common.evs if common else {}, "moves": list(common.moves) if common else strongest_moves(match)}
    # HP percent from 1 to 100. Full if the AI didn't send one.
    hp = said.get("hp")
    pokemon["hp"] = min(100, int(hp)) if isinstance(hp, (int, float)) and not isinstance(hp, bool) and 1 <= hp < float("inf") else 100
    name = pretty(match.name)
    # A name like Charizard-Mega-Y brings its stone.
    pokemon["item"] = form_item or pokemon["item"]
    if to_id(said["item"]) in NO_ITEM:
        pokemon["item"] = ""
    elif said["item"]:
        pokemon["item"] = closest(said["item"], {to_id(item): item for item in ITEMS}) or problems.append(f"Couldn't find an item called \"{said['item']}\".")
    if said["ability"]:
        abilities = match.abilities + mega_evolve(match, pokemon["item"]).abilities
        pokemon["ability"] = closest(said["ability"], {to_id(ability): ability for ability in abilities}) or problems.append(f"{name} can't have {said['ability']}.")
    if said["nature"]:
        pokemon["nature"] = closest(said["nature"], {nature: nature for nature in NATURES}) or problems.append(f"\"{said['nature']}\" isn't a nature.")
    moves = [check_move(move, pokemon, problems) for move in said["moves"] if move.strip()]
    # Said moves first, then the common set. The same move twice would break the doubles page.
    pokemon["moves"] = list(dict.fromkeys([move for move in moves if move] + pokemon["moves"]))
    return pokemon


# Strongest attacks, STAB first, for Pokémon without a common set.
# shortcut: picks by power alone, so it can grab Explosion. Use real sets if Smogon has more.
def strongest_moves(species):
    attacks = learnable_moves(species).exclude(damage_class="status").exclude(power=None)
    return [move.name for move in sorted(attacks, key=lambda move: (move.type in species.types, move.power, move.name), reverse=True)[:MOVE_SLOTS]]


# A move it can learn, or None with a problem added.
def check_move(said, pokemon, problems=None):
    learnable = learnable_moves(pokemon["species"])
    options = learnable if learnable.exists() else Moves.objects.all()
    move = closest(said, {to_id(name): name for name in options.values_list("name", flat=True)})
    if move is None:
        message = f"{pretty(pokemon['species'].name)} can't learn {said}."
        if problems is None:
            raise QuickCalcError(message)
        problems.append(message)
    return move


# The damage calculator link.
def singles_link(attacker, defender, move, field=None):
    move = move or Moves.objects.filter(name__in=attacker["moves"]).exclude(damage_class="status").values_list("name", flat=True).first()
    if move is None:
        raise QuickCalcError(f"Which move does {pretty(attacker['species'].name)} use?")
    params = {"move": move, **(field or {})}
    for side, pokemon in (("attacker", attacker), ("defender", defender)):
        params.update({f"{side}_pokemon": pokemon["species"].name, f"{side}_ability": pokemon["ability"], f"{side}_item": pokemon["item"], f"{side}_nature": pokemon["nature"]})
        params.update({f"{side}_ev_{key}": pokemon["evs"][key] for key in STAT_KEYS if pokemon["evs"].get(key)})
        if pokemon["hp"] < 100:
            params[f"{side}_hp_percent"] = pokemon["hp"]
    return f"{reverse('damage_calculator')}?{urlencode(params)}"


# The doubles calc link.
def doubles_link(yours, enemy, field=None):
    params = dict(field or {})
    for slot, pokemon in list(zip(("1", "2"), yours)) + list(zip(("e1", "e2"), enemy)):
        params.update({f"pokemon_{slot}": pokemon["species"].name, f"ability_{slot}": pokemon["ability"], f"item_{slot}": pokemon["item"], f"nature_{slot}": pokemon["nature"]})
        params.update({f"ev_{key}_{slot}": pokemon["evs"][key] for key in STAT_KEYS if pokemon["evs"].get(key)})
        params.update({f"move{number}_{slot}": move for number, move in enumerate(pokemon["moves"][:MOVE_SLOTS], 1)})
        if pokemon["hp"] < 100:
            params[f"hp_percent_{slot}"] = pokemon["hp"]
    return f"{reverse('doubles_calculator')}?{urlencode(params)}"
from django import template
from pokedata.forms import pretty

register = template.Library()

# Gen 5 (Black and White) sprites from PokeAPI. 
GEN5_SPRITES = "https://raw.githubusercontent.com/PokeAPI/sprites/master/sprites/pokemon/versions/generation-v/black-white"
OFFICIAL_ARTWORK = "https://raw.githubusercontent.com/PokeAPI/sprites/master/sprites/pokemon/other/official-artwork/{}.png"
# Gen 5 style sprites for Megas and other held item forms, which PokeAPI's Gen 5 set doesn't have.
SHOWDOWN_SPRITES = "https://play.pokemonshowdown.com/sprites"
FORM_WORDS = ("-mega", "-origin", "-primal", "-wellspring", "-hearthflame", "-cornerstone")


# Lets templates show database names the way people read them, like {{ move.name|pretty }} for "Close Combat".
@register.filter(name="pretty")
def pretty_filter(name):
    return pretty(name)


# Showdown's file name for a form, like charizard-mega-y -> charizard-megay.
def showdown_name(form):
    base, _, forme = form.replace("-male-mega", "-m-mega").partition("-")
    return f"{base}-{forme.replace('-', '')}"


@register.inclusion_tag("sprite.html")
def sprite(species, back=False, alt="", still=False):
    view = "back/" if back else ""
    number = species if isinstance(species, int) else species.pokedex_id
    form = "" if isinstance(species, int) else getattr(species, "sprite_form", species.name)
    if any(word in form for word in FORM_WORDS):
        # Falls back to the base sprite for the Legends: Z-A Megas Showdown doesn't have yet.
        return {"still": f"{SHOWDOWN_SPRITES}/gen5{'-back' if back else ''}/{showdown_name(form)}.png",
                "fallback": f"{GEN5_SPRITES}/{view}{number}.png", "alt": alt, "only_still": True, "pixel_fallback": True}
    fallback = OFFICIAL_ARTWORK.format(number) if isinstance(species, int) else species.sprite
    return {"animated": f"{GEN5_SPRITES}/animated/{view}{number}.gif", "still": f"{GEN5_SPRITES}/{view}{number}.png",
            "fallback": fallback, "alt": alt, "only_still": still}

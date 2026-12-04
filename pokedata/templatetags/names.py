from django import template
from pokedata.forms import pretty

register = template.Library()

# Gen 5 (Black and White) sprites from PokeAPI. 
GEN5_SPRITES = "https://raw.githubusercontent.com/PokeAPI/sprites/master/sprites/pokemon/versions/generation-v/black-white"
OFFICIAL_ARTWORK = "https://raw.githubusercontent.com/PokeAPI/sprites/master/sprites/pokemon/other/official-artwork/{}.png"


# Lets templates show database names the way people read them, like {{ move.name|pretty }} for "Close Combat".
@register.filter(name="pretty")
def pretty_filter(name):
    return pretty(name)



@register.inclusion_tag("sprite.html")
def sprite(species, back=False, alt="", still=False):
    view = "back/" if back else ""
    number = species if isinstance(species, int) else species.pokedex_id
    fallback = OFFICIAL_ARTWORK.format(number) if isinstance(species, int) else species.sprite
    return {"animated": f"{GEN5_SPRITES}/animated/{view}{number}.gif", "still": f"{GEN5_SPRITES}/{view}{number}.png",
            "fallback": fallback, "alt": alt, "only_still": still}

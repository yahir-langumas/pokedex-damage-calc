from django.db import models

# Creation of database models for the Pokemon data.

class Species(models.Model): 
    name = models.CharField(max_length=100)
    pokedex_id = models.IntegerField(unique=True)
    height = models.IntegerField()
    weight = models.IntegerField()
    base_experience = models.IntegerField()
    types = models.JSONField()
    abilities = models.JSONField()
    stats = models.JSONField()
    total_stats = models.IntegerField()
    sprite = models.URLField()
    # The National Pokédex number for alternate forms like Ursaluna-Bloodmoon, whose pokedex_id is PokeAPI's form number. None for regular Pokémon.
    dex_number = models.IntegerField(null=True, blank=True)
    def __str__(self):
        return self.name

    # The National Pokédex number to show, like 901 for both Ursaluna and Ursaluna-Bloodmoon.
    @property
    def number(self):
        return self.dex_number or self.pokedex_id

class Moves(models.Model): 
    name = models.CharField(max_length=100)
    move_id = models.IntegerField(unique = True)
    power = models.IntegerField(null=True)
    accuracy = models.IntegerField(null=True)
    effect_chance = models.IntegerField(null=True)
    pp = models.IntegerField()
    meta = models.JSONField(null = True)
    stat_changes = models.JSONField(null=True)
    # Meta refers to the metadata of the move, so attributes like move effect such as "has a 30% chance to paralyze the target"
    #  or "increases the user's speed by 1 stage" would be stored in this field.
    priority = models.IntegerField()
    type = models.CharField(max_length=100)
    damage_class = models.CharField(max_length=100)
    def __str__(self):
        return self.name
    
class Learnset(models.Model): 
    name = models.CharField(max_length=100)
    moves = models.JSONField()
    species_id = models.IntegerField(unique=True)
    def __str__(self):
        return self.name

class Type(models.Model):
    name = models.CharField(max_length=100, unique=True)
    type_data = models.JSONField()
    def __str__(self):
        return self.name

# A Pokémon's most used set, from Smogon's usage stats.
class CommonSet(models.Model):
    name = models.CharField(max_length=100, unique=True)
    ability = models.CharField(max_length=100)
    item = models.CharField(max_length=100, blank=True)
    nature = models.CharField(max_length=20)
    evs = models.JSONField()
    moves = models.JSONField()
    def __str__(self):
        return self.name

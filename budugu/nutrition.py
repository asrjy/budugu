import math
from fractions import Fraction
from functools import lru_cache
from sys import float_info

import requests

from .clients import RemoteError


NUTRIENTS = ('kcal','protein','carbs','fat')
USDA_SEARCH = 'https://api.nal.usda.gov/fdc/v1/foods/search'
USDA_TYPES = ('Foundation','SR Legacy')
USDA_NUTRIENTS = {'kcal':(1008,2048,2047),'protein':(1003,),'carbs':(1005,),'fat':(1004,)}
MASS_VOLUME_UNITS = {'g':('mass',1),'kg':('mass',1000),'ml':('volume',1),'l':('volume',1000)}


def usda_source(food_id):
    return f'https://fdc.nal.usda.gov/food-details/{food_id}/nutrients'


def lookup_food_nutrition(food, *, cached=True):
    if not isinstance(food,str) or not 2<=len(food.strip())<=160:
        raise ValueError('Provide a food name between 2 and 160 characters.')
    name=' '.join(food.lower().split())
    return lookup_usda(name) if cached else lookup_usda.__wrapped__(name)


@lru_cache(maxsize=128)
def lookup_usda(food):
    try:
        response = requests.get(USDA_SEARCH,params=[
            ('api_key','DEMO_KEY'),('query',food),('pageSize',6),
            *(('dataType',kind) for kind in USDA_TYPES),
        ],timeout=(4,8))
        if response.status_code==429:
            raise RemoteError('USDA lookup is temporarily rate limited. Try web search for a nutrition source.')
        response.raise_for_status()
        foods = response.json()['foods']
        matches = [usda_reference(item) for item in foods if item.get('dataType') in USDA_TYPES]
    except (requests.RequestException,KeyError,ValueError,TypeError,AttributeError) as exc:
        raise RemoteError('USDA lookup is temporarily unavailable. Try web search for a nutrition source.') from exc
    matches = [match for match in matches if match is not None]
    if not matches:
        raise RemoteError('USDA returned no food matches with all four nutrition values.')
    return {'matches':matches}


def usda_reference(item):
    food_id = item.get('fdcId')
    description = item.get('description')
    if type(food_id) is not int or not description:
        return None
    nutrients = {(entry.get('nutrientId'),entry.get('unitName','').upper()):entry.get('value')
                 for entry in item.get('foodNutrients',[])}
    values = {}
    for field,ids in USDA_NUTRIENTS.items():
        unit = 'KCAL' if field=='kcal' else 'G'
        for nutrient_id in ids:
            value = nutrients.get((nutrient_id,unit))
            if type(value) in (int,float) and math.isfinite(value) and value>=0:
                values[field] = value
                break
        if field not in values:
            return None
    fiber = nutrients.get((1079,'G'))
    if type(fiber) in (int,float) and math.isfinite(fiber) and fiber>=0:
        values['fiber'] = fiber
    return {'food':description,'reference_amount':100,'unit':'g',**values,
            'source':usda_source(food_id),
            'dataset':item['dataType']}


def number(item, field):
    value = item.get(field)
    if type(value) not in (int,float) or not 0<=value<=float_info.max:
        raise ValueError(f'{field} must be a finite non-negative number.')
    return value


def validate_items(items):
    if not isinstance(items,list) or not 1<=len(items)<=20:
        raise ValueError('Provide one to twenty ingredients or products.')
    if any(not isinstance(item,dict) for item in items):
        raise ValueError('Each ingredient must be an object.')


def unit_ratio(unit, reference_unit):
    if any(not isinstance(value,str) or not value.strip() for value in (unit,reference_unit)):
        raise ValueError('Provide both the portion and reference units.')
    unit, reference_unit = unit.strip().casefold(), reference_unit.strip().casefold()
    if unit==reference_unit:
        return Fraction(1)
    portion = MASS_VOLUME_UNITS.get(unit)
    reference = MASS_VOLUME_UNITS.get(reference_unit)
    if not portion or not reference or portion[0]!=reference[0]:
        raise ValueError(f'Cannot scale {reference_unit} to {unit}. Use a measured or sourced conversion.')
    return Fraction(portion[1],reference[1])


def rounded_nutrients(values, places):
    try:
        return {key:float(round(value,places)) for key,value in values.items()}
    except OverflowError as exc:
        raise ValueError('Nutrition totals are outside the supported range.') from exc


def calculate_portions(items, *, places=2):
    validate_items(items)
    totals = dict.fromkeys((*NUTRIENTS,'fiber'),Fraction(0))
    fiber_complete = True
    portions = []
    for item in items:
        food = item.get('food')
        unit = item.get('unit')
        if not isinstance(food,str) or not food.strip():
            raise ValueError('Each ingredient needs a food name.')
        if 'reference_unit' not in item and unit not in ('g','ml','serving','piece'):
            raise ValueError('Provide a unit of g, ml, serving, or piece, or an explicit reference unit.')
        ratio = unit_ratio(unit,item.get('reference_unit',unit))
        amount = number(item,'amount')
        reference = number(item,'reference_amount')
        if reference==0:
            raise ValueError('A reference amount must be greater than zero.')
        scale = Fraction(str(amount))*ratio/Fraction(str(reference))
        values = {key:Fraction(str(number(item,key)))*scale for key in NUTRIENTS}
        if item.get('fiber') is not None:
            values['fiber'] = Fraction(str(number(item,'fiber')))*scale
        elif amount:
            fiber_complete = False
        for key,value in values.items():
            totals[key] += value
        portions.append({'food':food.strip()[:120],'amount':amount,'unit':unit,
                         **rounded_nutrients(values,places)})
    if not fiber_complete:
        del totals['fiber']
    return {'portions':portions,'totals':rounded_nutrients(totals,places)}


def reference_totals(ingredients):
    items = []
    for ingredient in ingredients:
        reference = ingredient['reference']
        items.append({**reference,'food':ingredient['food'],'amount':ingredient['amount'],
                      'unit':ingredient['unit'],'reference_amount':reference['amount'],
                      'reference_unit':reference['unit']})
    return calculate_portions(items,places=1)['totals']


def meal_from_references(items, saved_food, usda_food):
    validate_items(items)
    ingredients = []
    sources = []
    for item in items:
        kinds = item.keys() & {'food_version_id','fdc_id','reference'}
        if len(kinds)!=1:
            raise ValueError('Choose one saved food, USDA match or label reference per ingredient.')
        kind, = kinds
        if kind=='food_version_id':
            identity = item[kind]
            if not isinstance(identity,str) or not identity:
                raise ValueError('Provide a saved food version ID.')
            saved = saved_food(identity)
            if saved['kind']!='food':
                raise ValueError('Choose a saved food or recipe.')
            food, reference = saved['title'], saved['body']
            item_sources = reference.get('sources') or reference.get('source') or []
            if not isinstance(item_sources,list):
                item_sources = [item_sources]
        elif kind=='fdc_id':
            identity = item[kind]
            if type(identity) is not int or identity<=0:
                raise ValueError('Provide a USDA food ID from a lookup.')
            match = usda_food(usda_source(identity))
            food, reference = match['food'], {**match,'amount':match['reference_amount']}
            item_sources = [{'name':'USDA FoodData Central','url':match['source']}]
        else:
            food, reference = item.get('food'), item[kind]
            source = item.get('source')
            if not isinstance(reference,dict) or not isinstance(source,dict) or not any(
                isinstance(source.get(key),str) and source[key].strip() for key in ('name','title','url')
            ):
                raise ValueError('Provide the reference values and identify the label or source.')
            item_sources = [source]
        if not isinstance(food,str) or not food.strip():
            raise ValueError('Each ingredient needs a food name.')
        portion = {'food':food.strip()[:240],'amount':number(item,'amount'),'unit':item.get('unit'),
                   'reference':{key:reference.get(key) for key in ('amount','unit',*NUTRIENTS,'fiber')}}
        if kind!='reference':
            portion[kind] = identity
        for source in item_sources:
            if isinstance(source,str) and source.strip():
                source = {'url':source} if source.startswith(('https://','http://')) else {'name':source}
            if isinstance(source,dict):
                portion.setdefault('sources',[]).append(source)
                if source not in sources:
                    sources.append(source)
        ingredients.append(portion)
    totals = reference_totals(ingredients)
    return {**totals,'fiber':totals.get('fiber'),'ingredients':ingredients,'sources':sources,
            'food_version_id':ingredients[0].get('food_version_id') if len(ingredients)==1 else None}

import math
from functools import lru_cache

import requests

from .clients import RemoteError


NUTRIENTS = ('kcal','protein','carbs','fat')
USDA_SEARCH = 'https://api.nal.usda.gov/fdc/v1/foods/search'
USDA_TYPES = ('Foundation','SR Legacy')
USDA_NUTRIENTS = {'kcal':(1008,2048,2047),'protein':(1003,),'carbs':(1005,),'fat':(1004,)}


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
            'source':f'https://fdc.nal.usda.gov/food-details/{food_id}/nutrients',
            'dataset':item['dataType']}


def number(item, field):
    value = item.get(field)
    if type(value) not in (int,float) or not math.isfinite(value) or value<0:
        raise ValueError(f'{field} must be a finite non-negative number.')
    return value


def calculate_portions(items):
    if not isinstance(items,list) or not 1<=len(items)<=20:
        raise ValueError('Provide one to twenty ingredients or products.')
    totals = dict.fromkeys(NUTRIENTS,0.0)
    fiber_total = 0.0
    fiber_complete = True
    portions = []
    for item in items:
        if not isinstance(item,dict):
            raise ValueError('Each ingredient must be an object.')
        food = item.get('food')
        unit = item.get('unit')
        if not isinstance(food,str) or not food.strip() or unit not in ('g','ml','serving','piece'):
            raise ValueError('Each ingredient needs a food name and a unit of g, ml, serving, or piece.')
        amount = number(item,'amount')
        reference = number(item,'reference_amount')
        if reference==0:
            raise ValueError('A reference amount must be greater than zero.')
        scale = amount/reference
        values = {key:number(item,key)*scale for key in NUTRIENTS}
        if item.get('fiber') is not None:
            values['fiber'] = number(item,'fiber')*scale
            fiber_total += values['fiber']
        else:
            fiber_complete = False
        if not all(math.isfinite(value) for value in values.values()):
            raise ValueError('An ingredient total is outside the supported range.')
        for key,value in values.items():
            if key=='fiber':
                continue
            totals[key] += value
        portions.append({'food':food.strip()[:120],'amount':amount,'unit':unit,
                         **{key:round(value,2) for key,value in values.items()}})
    if not all(math.isfinite(value) for value in totals.values()):
        raise ValueError('A meal total is outside the supported range.')
    if fiber_complete:
        if not math.isfinite(fiber_total):
            raise ValueError('A meal total is outside the supported range.')
        totals['fiber'] = fiber_total
    return {'portions':portions,'totals':{key:round(value,2) for key,value in totals.items()}}

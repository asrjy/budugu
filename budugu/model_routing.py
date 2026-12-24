"""Conservative eligibility checks for optional model routing.

The normal agent always uses its configured primary model. A lower-cost
candidate must first meet this price filter, then pass a task-specific quality
evaluation before it is allowed to replace any narrow model-backed operation.
"""
from decimal import Decimal, InvalidOperation


def price(model):
    try:
        values=tuple(Decimal(model['pricing'][k]) for k in ('prompt','completion'))
    except (KeyError,TypeError,InvalidOperation) as exc:
        raise ValueError('Model pricing is incomplete.') from exc
    if not all(value.is_finite() and value>0 for value in values):
        raise ValueError('Model pricing is unavailable or unreliable.')
    return values


def candidates(catalog, primary):
    baseline=next((row for row in catalog if row.get('id')==primary),None)
    if baseline is None:
        raise ValueError('Configured primary model is absent from the catalog.')
    costs=price(baseline)
    results=[]
    for model in catalog:
        if model.get('id')==primary or 'response_format' not in model.get('supported_parameters',[]):
            continue
        if 'text' not in model.get('architecture',{}).get('output_modalities',[]):
            continue
        try:
            comparison=price(model)
        except ValueError:
            continue
        if all(x<=y for x,y in zip(comparison,costs)) and comparison!=costs:
            results.append({'id':model['id'],'prompt_per_million':float(comparison[0]*1_000_000),
                            'completion_per_million':float(comparison[1]*1_000_000)})
    return {'primary':primary,'primary_prompt_per_million':float(costs[0]*1_000_000),
            'primary_completion_per_million':float(costs[1]*1_000_000),'eligible_candidates':results,
            'active_alternate':None}


def quality_passed(baseline, candidate):
    """A candidate must be correct on every representative case and cheaper."""
    if not baseline or len(candidate)!=len(baseline):
        return False
    return (all(row.get('correct') is True and row.get('schema_valid') is True for row in candidate)
            and all(type(row.get('cost')) in (int,float) and row['cost']>=0 for row in [*baseline,*candidate])
            and sum(row['cost'] for row in candidate)<sum(row['cost'] for row in baseline))

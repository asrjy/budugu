"""Local deterministic budget forecast and deduplicated alerts."""
import calendar


def forecast(model,now):
    cap=getattr(model,'limit',getattr(model,'LIMIT',8_000_000))
    used=model.used(now.strftime('%Y-%m'))
    elapsed=now.day-1+(now.hour+now.minute/60)/24
    days=calendar.monthrange(now.year,now.month)[1]
    projected=used/elapsed*days if elapsed>=3 else None
    return {'used':used/1_000_000,'cap':cap/1_000_000,'remaining':max(0,cap-used)/1_000_000,
            'fraction':used/cap,'projected':round(projected/1_000_000,4) if projected is not None else None}


def check(store,model,now):
    result=forecast(model,now)
    key='budget-alerts:'+now.strftime('%Y-%m')
    seen=set(store.get(key,[]))
    new=set()
    for fraction in (.75,.90):
        if result['fraction']>=fraction:
            new.add(f'{fraction:.2f}')
    if result['projected'] is not None and result['projected']>result['cap']:
        new.add('forecast')
    if new-seen:
        lines=[f"AI budget: ${result['used']:.4f} / ${result['cap']:g} used."]
        if 'forecast' in new:
            lines.append(f"Projected this month: ${result['projected']:.2f}.")
        lines.append(f"Remaining allowance: ${result['remaining']:.4f}.")
        store.say(' '.join(lines))
        store.set(key,sorted(seen|new))

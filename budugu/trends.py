"""Conservative, source-coverage-aware comparisons for requested health trends."""
from datetime import date,timedelta
import math

from .personal import metric


THRESHOLDS = {'calories':(150,.10),'protein':(10,.10),'fiber':(3,.10),'steps':(1000,.10),
              'sleep_minutes':(30,.08),'sleep_score':(5,.08),'hrv':(5,.10),'resting_hr':(3,.05)}


def compare(store, start, end, metrics=None):
    first,last=date.fromisoformat(start),date.fromisoformat(end)
    length=(last-first).days+1
    if not 3<=length<=366:
        raise ValueError('Choose between 3 and 366 consecutive dates.')
    current=[first+timedelta(days=i) for i in range(length)]
    prior=[day-timedelta(days=length) for day in current]
    findings=[]
    coverage={}
    minimum=max(3,math.ceil(length*.6))
    for name in metrics or THRESHOLDS:
        if name not in THRESHOLDS:
            raise ValueError('Unsupported trend measure.')
        recent,previous=metric(store,name,current),metric(store,name,prior)
        coverage[name]={'current':recent['available'],'previous':previous['available'],'days':length}
        if min(recent['available'],previous['available'])<minimum:
            continue
        change=recent['value']-previous['value']
        absolute,relative=THRESHOLDS[name]
        if abs(change)>=max(absolute,abs(previous['value'])*relative):
            findings.append({'metric':name,'current':recent['value'],'previous':previous['value'],
                             'change':round(change,2),'coverage':coverage[name]})
    return {'period':{'start':start,'end':end},'meaningful_changes':findings,'coverage':coverage,
            'note':'Only changes exceeding conservative absolute and relative thresholds with sufficient coverage are shown.'}

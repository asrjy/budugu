"""Read provider-reported, key-scoped spending without exposing credentials."""

import math
from datetime import datetime, timezone

import requests

from .clients import RemoteError


def openrouter_key_usage(api_key):
    try:
        response = requests.get(
            'https://openrouter.ai/api/v1/key',
            headers={'Authorization': 'Bearer '+api_key},
            timeout=(5,10),
        )
        response.raise_for_status()
        data = response.json()['data']
        if not isinstance(data,dict):
            raise ValueError()
        usage = {}
        for field in ('usage_daily','usage_weekly','usage_monthly','usage','limit','limit_remaining'):
            value = data.get(field)
            if value is None and field in ('limit','limit_remaining'):
                usage[field] = None
            elif type(value) in (float,int) and math.isfinite(value) and value>=0:
                usage[field] = value
            else:
                raise ValueError()
        usage['limit_reset'] = data.get('limit_reset') if data.get('limit_reset') in ('daily','weekly','monthly') else None
    except (requests.RequestException,ValueError,KeyError,TypeError,OverflowError) as exc:
        raise RemoteError('OpenRouter key spending is currently unavailable.') from exc
    return {
        **usage,
        'currency':'USD',
        'period_timezone':'UTC',
        'as_of':datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }

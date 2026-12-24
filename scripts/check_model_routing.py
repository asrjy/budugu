"""Read current OpenRouter catalog pricing without paid inference."""
import json
import requests
from budugu.clients import OpenRouter
from budugu.model_routing import candidates

response=requests.get('https://openrouter.ai/api/v1/models',timeout=15)
response.raise_for_status()
print(json.dumps(candidates(response.json()['data'],OpenRouter.MODEL),indent=2))

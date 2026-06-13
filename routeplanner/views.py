from __future__ import annotations

"""
views.py - The API Entry Point

This file handles the HTTP POST requests from Postman or the frontend.
It is kept "thin" intentionally: it parses the JSON request, validates the input 
(checking for start_location and finish_location), and hands the heavy lifting 
over to the business logic in planner.py. If any errors occur, it returns clean 
HTTP error responses.
"""
import json

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .planner import plan_route


@csrf_exempt
@require_POST
def route_plan_view(request):
	try:
		payload = json.loads(request.body.decode('utf-8') or '{}')
	except json.JSONDecodeError:
		return JsonResponse({'error': 'Request body must be valid JSON.'}, status=400)

	start_location = payload.get('start_location') or payload.get('start')
	finish_location = payload.get('finish_location') or payload.get('finish')

	if not start_location or not finish_location:
		return JsonResponse(
			{'error': 'Both start_location and finish_location are required.'},
			status=400,
		)

	try:
		result = plan_route(str(start_location), str(finish_location))
	except ValueError as exc:
		return JsonResponse({'error': str(exc)}, status=400)
	except RuntimeError as exc:
		return JsonResponse({'error': str(exc)}, status=502)

	return JsonResponse(result, json_dumps_params={'ensure_ascii': False})

# Create your views here.

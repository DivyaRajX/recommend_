# test_client.py
import requests, json
URL = "http://localhost:8000/recommend"  # change to your deployed URL
payload = {
    "username": "Code-With-Ashhar",
    "question": "Summarise my problems and give pros/cons and next suggested questions",
    "sub_limit": 200
}
r = requests.post(URL, json=payload, timeout=300)
print("status:", r.status_code)
try:
    print(json.dumps(r.json(), indent=2))
except Exception:
    print(r.text)

# recommend_kimi_api_async.py
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from typing import Optional, Dict, Any
import os, json, re, asyncio, time
import httpx

os.environ['HF_TOKEN'] = 'hf_dgTrUsVTijkAVBsjwREMPCuKzZBFHmOma'  


ALFA_BASE = os.environ.get("ALFA_BASE", "https://alfa-leetcode-api.onrender.com")
HF_TOKEN = os.environ.get("HF_TOKEN")
# HF_TOKEN = os.environ("HF_TOKEN")
# print("HF_TOKEN:", HF_TOKEN)
MODEL_NAME = os.environ.get("MODEL_NAME", "moonshotai/Kimi-K2-Thinking")
SUB_LIMIT_MAX = 1000
ALFA_CACHE_TTL = int(os.environ.get("ALFA_CACHE_TTL", "300"))  # seconds

if HF_TOKEN is None:
    raise RuntimeError("HF_TOKEN environment variable is required.")

app = FastAPI(title="Kimi-K2 Recommender API (async)")

from fastapi.middleware.cors import CORSMiddleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # change to your frontend origin in production
    allow_methods=["POST", "GET", "OPTIONS"],
    allow_headers=["*"],
)

# Simple async-friendly in-memory TTL cache for ALFA responses
_alfa_cache = {}  # username -> (timestamp, data)

def _cache_get(key: str):
    item = _alfa_cache.get(key)
    if not item:
        return None
    ts, data = item
    if time.time() - ts > ALFA_CACHE_TTL:
        try:
            del _alfa_cache[key]
        except KeyError:
            pass
        return None
    return data

def _cache_set(key: str, data: Any):
    _alfa_cache[key] = (time.time(), data)

class RecommendRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=80)
    question: Optional[str] = Field(
        "Summarise my all problems solved and give me my pros and cons also provide some quesions to solve",
        max_length=2000
    )
    sub_limit: Optional[int] = Field(500, ge=1, le=SUB_LIMIT_MAX)

class RecommendResponse(BaseModel):
    username: str
    leetcode_stats: Dict[str, Any]
    model_raw: str
    model_json: Dict[str, Any]

async def _aget(url: str, client: httpx.AsyncClient, timeout: int = 15):
    try:
        r = await client.get(url, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        # Don't raise; return None for caller to handle
        print(f"[GET ERROR async] {url} -> {e}")
        return None

async def debug_user(username: str, sub_limit: int = 500):
    out = {}
    # try cache first for profile+solved+submissions combined key
    cache_key = f"{username}:{sub_limit}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    async with httpx.AsyncClient() as client:
        profile = await _aget(f"{ALFA_BASE}/{username}", client)
        out['profile'] = profile

        solved = await _aget(f"{ALFA_BASE}/{username}/solved", client)
        out['solved'] = solved

        submissions = await _aget(f"{ALFA_BASE}/{username}/submission?limit={sub_limit}", client)
        out['submissions_raw'] = submissions

    # normalize submissions similar to sync version
    submissions_list = []
    if isinstance(submissions, dict):
        for k in ('submissions', 'data', 'submissionList', 'submissions_dump', 'subs'):
            v = submissions.get(k)
            if isinstance(v, list):
                submissions_list = v
                break
        if not submissions_list:
            for k,v in submissions.items():
                if isinstance(v, list):
                    submissions_list = v
                    break
    elif isinstance(submissions, list):
        submissions_list = submissions

    norm_list = []
    for s in (submissions_list or []):
        if not isinstance(s, dict):
            continue
        status = s.get("status") or s.get("verdict") or s.get("result") or s.get("statusDisplay")
        title = s.get("title") or s.get("questionTitle") or s.get("question") or s.get("name")
        slug = s.get("titleSlug") or s.get("slug") or s.get("questionSlug")
        difficulty = s.get("difficulty") or s.get("level")
        ts = s.get("timestamp") or s.get("time") or s.get("submitTime")
        norm_list.append({
            "raw": s,
            "status": status,
            "title": title,
            "slug": slug,
            "difficulty": difficulty,
            "timestamp": ts
        })
    out['submissions_list'] = norm_list

    # set cache
    _cache_set(cache_key, out)
    return out

def build_leetcode_stats_from_alfa(debug_data):
    solved = debug_data.get("solved") or {}
    solved_easy = solved.get("easy") or solved.get("Easy") or solved.get("solved_easy") or 0
    solved_medium = solved.get("medium") or solved.get("Medium") or solved.get("solved_medium") or 0
    solved_hard = solved.get("hard") or solved.get("Hard") or solved.get("solved_hard") or 0

    if isinstance(solved, dict) and not any((solved_easy, solved_medium, solved_hard)):
        for k,v in solved.items():
            if isinstance(v, dict) and 'difficulty' in v and 'count' in v:
                d = v.get('difficulty'); c = v.get('count',0)
                if str(d).lower().startswith('e'): solved_easy = c
                elif str(d).lower().startswith('m'): solved_medium = c
                elif str(d).lower().startswith('h'): solved_hard = c

    subs = debug_data.get("submissions_list") or []
    recent_submissions = []
    solved_slugs = set()
    failed_slugs = []

    def is_accepted(s):
        if s is None: return False
        if isinstance(s, bool): return bool(s)
        st = str(s).lower()
        return st.startswith("accept") or st in ("ac", "ok", "accepted", "true", "passed")

    for s in subs:
        slug = s.get("slug") or None
        title = s.get("title") or None
        status = s.get("status")
        difficulty = s.get("difficulty") or None
        recent_submissions.append({
            "slug": slug,
            "title": title,
            "verdict": status,
            "difficulty": difficulty
        })
        if is_accepted(status):
            if slug: solved_slugs.add(slug)
        else:
            if slug: failed_slugs.append(slug)

    topics_solved = {}
    for s in recent_submissions:
        if s['verdict'] and is_accepted(s['verdict']) and s['title']:
            words = re.findall(r"[A-Za-z0-9]+", s['title'].lower())
            for w in words:
                if len(w) >= 4 and w not in ("problem","leetcode","array","the","and","with","from"):
                    topics_solved[w] = topics_solved.get(w, 0) + 1

    leetcode_stats = {
        "solved_easy": int(solved_easy or 0),
        "solved_medium": int(solved_medium or 0),
        "solved_hard": int(solved_hard or 0),
        "topics_solved": topics_solved,
        "recent_failed_topics": list(dict.fromkeys(failed_slugs))[:10],
        "recent_submissions": recent_submissions[:200]
    }
    return leetcode_stats

SYSTEM_PROMPT = (
    "You are a specialist assistant that ONLY answers questions about Data Structures"
    " and Algorithms (DSA). If a user asks anything outside of DSA, reply exactly: "
    "\"I only provide information related to Data Structures & Algorithms. If you have a DSA question, please ask it.\""
    " Be concise. Use examples and code snippets only if the question is DSA-related.\n\n"
    "RESPONSE FORMAT RULES (must follow exactly):\n"
    "1) First, a brief human-readable answer (1-4 short paragraphs).\n"
    "2) Then on a NEW LINE, output ONLY a single valid JSON object with exactly these keys:\n"
    "   - \"summary\": string (1-2 sentence summary)\n"
    "   - \"que\": array of 3-7 problem objects {\"title\":string, \"slug\":string, \"difficulty\":\"Easy\"|\"Medium\"|\"Hard\"}\n"
    "If you cannot produce valid JSON, respond with: {\"error\":\"could not produce json\"}\n"
)

from openai import OpenAI
client = OpenAI(base_url="https://router.huggingface.co/v1", api_key=HF_TOKEN)

async def ask_kimi_and_parse(question_text, leetcode_stats, model_name=MODEL_NAME):
    user_payload = json.dumps({"question": question_text, "leetcode_stats": leetcode_stats})
    loop = asyncio.get_event_loop()

    def _call():
        # blocking call to the OpenAI client (HF router)
        return client.chat.completions.create(
            model=model_name,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_payload},
            ],
            temperature=0.0,
            max_tokens=700,
        )

    # run in executor to avoid blocking event loop
    try:
        completion = await loop.run_in_executor(None, _call)
    except Exception as e:
        import traceback
        traceback.print_exc()
        return {"raw": "", "json": {"error": f"model_call_exception: {str(e)}"}}

    # Debug: print repr and attempt to dump as JSON (truncated)
    print("\n=== MODEL COMPLETION REPR ===")
    try:
        print(repr(completion)[:4000])
    except Exception:
        print("<could not repr completion>")

    try:
        # attempt to dump to JSON-like (best-effort)
        try:
            print("=== completion as json (truncated) ===")
            print(json.dumps(completion, default=str)[:4000])
        except Exception:
            pass
    except Exception:
        pass

    # Try multiple extraction paths for the text
    raw = ""
    errors = []

    # Path 1: chat style
    try:
        raw = completion.choices[0].message.content
        if raw:
            print("Extracted using: choices[0].message.content")
    except Exception as e:
        errors.append(f"message.content error: {e}")

    # Path 2: older 'text'
    if not raw:
        try:
            raw = completion.choices[0].text
            if raw:
                print("Extracted using: choices[0].text")
        except Exception as e:
            errors.append(f"choices[0].text error: {e}")

    # Path 3: nested 'output' arrays (some HF models)
    if not raw:
        try:
            raw = completion.output[0].content[0].text
            if raw:
                print("Extracted using: output[0].content[0].text")
        except Exception as e:
            errors.append(f"output... error: {e}")

    # Path 4: sometimes 'result' or other field
    if not raw:
        try:
            raw = getattr(completion, "result", "") or ""
            if raw:
                print("Extracted using: completion.result")
        except Exception as e:
            errors.append(f"result error: {e}")

    # If still empty, try to find any text-like field by walking the dict
    if not raw:
        try:
            def _find_text_like(obj, depth=0):
                if depth > 4 or obj is None:
                    return None
                if isinstance(obj, str) and len(obj.strip()) > 0:
                    return obj
                if isinstance(obj, dict):
                    for k, v in obj.items():
                        if k.lower() in ("content","text","message","output"):
                            if isinstance(v, str) and v.strip():
                                return v
                            res = _find_text_like(v, depth+1)
                            if res:
                                return res
                    # fallback deeper
                    for v in obj.values():
                        res = _find_text_like(v, depth+1)
                        if res: return res
                if isinstance(obj, list):
                    for item in obj:
                        res = _find_text_like(item, depth+1)
                        if res: return res
                return None

            cand = _find_text_like(completion if isinstance(completion, (dict, list)) else getattr(completion, "__dict__", None))
            if isinstance(cand, str):
                raw = cand
                print("Extracted using: deep search heuristic")
        except Exception as e:
            errors.append(f"deep search error: {e}")

    if not raw:
        # Return helpful debug info in the JSON so you can see what's inside the completion
        dbg = {}
        try:
            dbg = completion if isinstance(completion, (dict, list)) else getattr(completion, "__dict__", {})
        except Exception:
            dbg = {"repr": repr(completion)[:1000]}
        return {"raw": "", "json": {"error": "no content returned by model", "extraction_attempts": errors, "completion_snapshot": str(dbg)[:3000]}}

    # Normal parsing flow: find trailing JSON object
    print("\n=== RAW MODEL OUTPUT ===\n")
    print(raw[:4000])
    parsed = None
    try:
        m = re.search(r'(\{(?:[^{}]|(?R))*\})\s*$', raw, flags=re.DOTALL)
    except re.error:
        m = None

    candidate = None
    if m:
        candidate = m.group(1)
    else:
        lb = raw.rfind('{')
        if lb != -1:
            candidate = raw[lb:]
        else:
            candidate = None

    if candidate:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            # try matching braces
            s = candidate
            depth = 0
            end_idx = None
            for i, ch in enumerate(s):
                if ch == '{':
                    depth += 1
                elif ch == '}':
                    depth -= 1
                    if depth == 0:
                        end_idx = i + 1
                        break
            if end_idx:
                try:
                    parsed = json.loads(s[:end_idx])
                except Exception:
                    parsed = {"error": "could not parse JSON candidate"}
            else:
                parsed = {"error": "could not find matching braces in candidate"}
    else:
        parsed = {"error": "no json candidate found in model output"}

    return {"raw": raw, "json": parsed}

@app.post("/recommend", response_model=RecommendResponse)
async def recommend(req: RecommendRequest):
    username = req.username.strip()
    if not username:
        raise HTTPException(status_code=400, detail="username required")

    sub_limit = max(1, min(req.sub_limit or 500, SUB_LIMIT_MAX))

    debug_data = await debug_user(username, sub_limit=sub_limit)
    if debug_data.get('submissions_raw') is None and debug_data.get('profile') is None:
        raise HTTPException(status_code=404, detail="No data found for given username on ALFA")

    stats = build_leetcode_stats_from_alfa(debug_data)

    try:
        model_res = await ask_kimi_and_parse(req.question, stats)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Model call failed: {e}")

    return RecommendResponse(
        username=username,
        leetcode_stats=stats,
        model_raw=model_res.get("raw", ""),
        model_json=model_res.get("json", {"error": "no json"})
    )

@app.get("/debug/hf_test")
def debug_hf_test():
    t = os.environ.get("HF_TOKEN")
    if not t:
        return {"error":"no HF_TOKEN set"}
    url = "https://router.huggingface.co/v1/chat/completions"
    payload = {"model": MODEL_NAME, "messages": [{"role":"user","content":"Hello — test output please"}]}
    headers = {"Authorization": f"Bearer {t}", "Content-Type": "application/json"}
    try:
        r = requests.post(url, json=payload, headers=headers, timeout=30)
        try:
            return {"status": r.status_code, "hf_resp": r.json()}
        except Exception:
            return {"status": r.status_code, "text": r.text}
    except Exception as e:
        return {"error": str(e)}

@app.get("/health")
async def health():
    return {"status": "ok"}

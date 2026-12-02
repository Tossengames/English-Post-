#!/usr/bin/env python3
"""Pick a hot tech/gaming story -> write a social-style script -> voice -> render video (robot + captions + topic images) -> post to Facebook."""
import os, sys, json, re, math, time, random, subprocess, base64, asyncio, hashlib, tempfile, glob
import html as htmllib, array, wave
import datetime as dt
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse, urljoin
import xml.etree.ElementTree as ET
import requests

# ============================ CONFIG ============================
FPS = 24
HTML_FILE = "news.html"
POSTED_FILE = Path("posted.json")
OUT_DIR = Path("out"); OUT_DIR.mkdir(exist_ok=True)
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}

GEMINI_KEY = os.environ.get("GEMINI_API_KEY")
FB_TOKEN = os.environ.get("FB_PAGE_TOKEN")
FB_PAGE_ID = os.environ.get("FB_PAGE_ID")
FB_VER = os.environ.get("FB_API_VERSION", "v24.0")
DRY = os.environ.get("DRY_RUN", "false").lower() == "true"
USE_IMAGES = os.environ.get("USE_IMAGES", "true").lower() == "true"   # topic images from the article; set false to always use generated backgrounds

# Voice: Kokoro first, then Edge, then Piper. Each personality has its own voices; set KOKORO_VOICE / EDGE_VOICE to force one voice for everything.
TTS_ORDER = os.environ.get("TTS_ORDER", "kokoro,edge,piper").split(",")
EDGE_RATE = os.environ.get("EDGE_RATE", "+8%")
KOKORO_DIR = Path.home() / ".cache/kokoro"
CUR = {"kokoro": os.environ.get("KOKORO_VOICE") or "am_fenrir", "edge": os.environ.get("EDGE_VOICE") or "en-US-AndrewMultilingualNeural"}
PERSONA_PICK = os.environ.get("PERSONA", "auto").lower()
FORMAT_PICK = os.environ.get("FORMAT", "auto").lower()
PIPER_BIN = str(Path.home() / ".cache/piper/piper")
PIPER_VOICE = str(Path.home() / ".cache/piper/en_US-jenny_dioco-medium.onnx")
MUSIC_EXT = ["mp3", "wav", "m4a", "aac", "ogg", "flac", "opus"]
MUSIC_VOLUME = float(os.environ.get("MUSIC_VOLUME", "0.06"))

FEEDS = [
    ("The Verge", "https://www.theverge.com/rss/index.xml"),
    ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index"),
    ("Tom's Hardware", "https://www.tomshardware.com/feeds/all"),
    ("VideoCardz", "https://videocardz.com/feed"),
    ("PC Gamer", "https://www.pcgamer.com/rss/"),
    ("Eurogamer", "https://www.eurogamer.net/feed"),
    ("IGN", "https://feeds.feedburner.com/ign/all"),
    ("Engadget", "https://www.engadget.com/rss.xml"),
    ("TechCrunch", "https://techcrunch.com/category/artificial-intelligence/feed/"),
    ("GamesIndustry.biz", "https://www.gamesindustry.biz/feed"),
]
SUBREDDITS = ["hardware", "pcgaming", "nvidia", "Amd", "Games", "singularity", "PS5", "xbox"]

KW = re.compile(r"\b(gpu|gpus|nvidia|geforce|rtx|radeon|amd|ryzen|intel|cpu|cpus|chip|chips|semiconductor|tsmc|ddr5|ssd|nand|"
                r"ps5|ps6|playstation|xbox|nintendo|switch 2|steam|valve|steam deck|gaming|game|games|gta|openai|chatgpt|gemini|"
                r"claude|anthropic|llm|ai|gpt|deepseek|qualcomm|snapdragon|handheld|console|consoles|dlss|fsr|benchmark|"
                r"laptop|monitor|microsoft|sony|meta|google|apple|tesla|robot)\b", re.I)
STOP = set("this that with from have will about their they what when your into over more than been were after which would could "
           "says said just also new now first year years week next make made like your".split())

# ---- topic filter: TOPIC = all | tech | games | hardware | ai | consoles (or a comma list like "games,consoles") ----
_HW = r"gpu|gpus|nvidia|geforce|rtx|radeon|amd|ryzen|intel|cpu|cpus|chip|chips|semiconductor|tsmc|ddr5|ssd|nand|motherboard|laptop|monitor|benchmark|handheld|snapdragon|qualcomm|dlss|fsr"
_GAMES = r"game|games|gaming|gamer|steam|valve|xbox|playstation|ps5|ps6|nintendo|switch 2|gta|esports|dlc|patch|rpg|fps|indie|ubisoft|activision|blizzard|epic games|capcom|sega|bethesda|minecraft|fortnite"
_CONSOLES = r"playstation|ps5|ps6|xbox|nintendo|switch 2|steam deck|handheld|console|consoles|rog ally|legion go"
_AI = r"ai|openai|chatgpt|gemini|claude|anthropic|llm|gpt|deepseek|copilot|robot|robots|machine learning|neural|midjourney|sora"
_GENERAL = r"apple|iphone|android|samsung|google|microsoft|meta|tesla|windows|linux|smartphone|software|startup|spacex"
TOPIC_PATTERNS = {"hardware": _HW, "games": _GAMES, "consoles": _CONSOLES, "ai": _AI, "tech": "|".join([_HW, _AI, _GENERAL])}
TOPIC = os.environ.get("TOPIC", "all")

def topic_regex(spec):
    names = [x.strip() for x in (spec or "all").lower().split(",") if x.strip()]
    pats = [TOPIC_PATTERNS[n] for n in names if n in TOPIC_PATTERNS]
    if not names or "all" in names or not pats: return KW
    return re.compile(r"\b(" + "|".join(pats) + r")\b", re.I)
TOPIC_RE = topic_regex(TOPIC)

# ============================ HELPERS ============================
def load_hist():
    if POSTED_FILE.exists():
        try: return json.loads(POSTED_FILE.read_text()).get("posted", [])
        except Exception: return []
    return []

def save_hist(h):
    POSTED_FILE.write_text(json.dumps({"posted": h[-300:]}, indent=2) + "\n")

def tokens(t):
    return {w for w in re.findall(r"[a-z0-9]+", t.lower()) if len(w) > 3 and w not in STOP}

def overlap(a, b):
    if not a or not b: return 0.0
    return len(a & b) / min(len(a), len(b))

def domain(u):
    try: return urlparse(u).netloc.replace("www.", "")
    except Exception: return ""

def clean(s):
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()

def txt(el):
    return clean(el.text) if el is not None and el.text else ""

def parse_date(s):
    if not s: return None
    try: return parsedate_to_datetime(s).timestamp()
    except Exception: pass
    try: return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception: return None

def run(cmd): return subprocess.run(cmd, capture_output=True)

# ============================ SOURCES ============================
def fetch_rss(name, url):
    out = []
    try:
        r = requests.get(url, headers=UA, timeout=20); r.raise_for_status()
        root = ET.fromstring(r.content)
    except Exception as e:
        print(f"  feed failed: {name}: {e}"); return out
    for el in root.iter():
        if el.tag.split("}")[-1] not in ("item", "entry"): continue
        d = {}
        for ch in el: d.setdefault(ch.tag.split("}")[-1], ch)
        title = txt(d.get("title"))
        link = ""
        if "link" in d: link = d["link"].get("href") or txt(d["link"])
        summ = txt(d.get("description")) or txt(d.get("summary")) or txt(d.get("content"))
        ts = parse_date(txt(d.get("pubDate")) or txt(d.get("published")) or txt(d.get("updated")))
        if title and link: out.append({"title": title, "url": link.strip(), "src": name, "summary": summ, "ts": ts, "pop": 0.1})
    print(f"  {name}: {len(out)}")
    return out

def fetch_hn():
    out = []
    try:
        r = requests.get("https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=80", timeout=20); r.raise_for_status()
        for h in r.json().get("hits", []):
            if h.get("url") and h.get("title"):
                out.append({"title": h["title"], "url": h["url"], "src": domain(h["url"]) or "Hacker News", "summary": "",
                            "ts": h.get("created_at_i"), "pop": min(1.0, (h.get("points") or 0) / 400)})
    except Exception as e: print(f"  HN failed: {e}")
    print(f"  Hacker News: {len(out)}"); return out

def fetch_reddit():
    out = []
    for sub in SUBREDDITS:
        try:
            r = requests.get(f"https://www.reddit.com/r/{sub}/hot.json?limit=20", headers=UA, timeout=15)
            if r.status_code != 200: print(f"  reddit r/{sub}: HTTP {r.status_code}"); continue
            for ch in r.json()["data"]["children"]:
                p = ch["data"]
                if p.get("stickied") or p.get("is_self") or "reddit.com" in (p.get("url") or ""): continue
                out.append({"title": clean(p["title"]), "url": p["url"], "src": domain(p["url"]) or f"r/{sub}", "summary": "",
                            "ts": p.get("created_utc"), "pop": min(1.0, (p.get("score") or 0) / 6000)})
        except Exception as e: print(f"  reddit r/{sub} failed: {e}")
    print(f"  Reddit: {len(out)}"); return out

def is_dupe(it, hist):
    for h in hist:
        if h.get("uid") == it["uid"]: return True
        if overlap(it["tok"], tokens(h.get("title", ""))) >= 0.6: return True
    return False

def gather(hist, rx):
    print("Fetching sources...")
    items = []
    for n, u in FEEDS: items += fetch_rss(n, u)
    items += fetch_hn(); items += fetch_reddit()
    now = time.time(); seen = set(); cands = []
    for it in items:
        uid = hashlib.md5(it["url"].split("?")[0].encode()).hexdigest()[:16]
        if uid in seen: continue
        seen.add(uid); it["uid"] = uid
        if not rx.search(it["title"] + " " + it["summary"][:300]): continue
        age = (now - it["ts"]) / 3600 if it["ts"] else 12
        if age > 48 or age < -1: continue
        it["tok"] = tokens(it["title"]); it["age"] = max(0, age)
        if is_dupe(it, hist): continue
        cands.append(it)
    for it in cands:
        others = {o["src"] for o in cands if o is not it and o["src"] != it["src"] and len(it["tok"] & o["tok"]) >= 3}
        it["score"] = (0.5 * max(0, 1 - it["age"] / 36) + 0.9 * it["pop"] + 0.35 * min(len(others), 3)
                       + (0.25 if rx.search(it["title"]) else 0) + random.random() * 0.05)
    cands.sort(key=lambda x: -x["score"])
    print(f"{len(cands)} candidates. Top 5:")
    for c in cands[:5]: print(f"  {c['score']:.2f} | {c['src']} | {c['title'][:80]}")
    return cands

# ============================ ARTICLE TEXT + IMAGES ============================
def fetch_page(url):
    try:
        r = requests.get(url, headers=UA, timeout=15)
        if r.status_code != 200 or "html" not in r.headers.get("content-type", ""): return ""
        return r.text
    except Exception: return ""

def article_text(page):
    t = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header|form|aside)[^>]*>.*?</\1>", " ", page)
    paras = [clean(p) for p in re.findall(r"(?is)<p[^>]*>(.*?)</p>", t)]
    return " ".join(p for p in paras if len(p) > 60)[:3500]

BAD_IMG = re.compile(r"(logo|icon|avatar|sprite|pixel|tracking|placeholder|default|favicon|badge|banner-ad|\.svg|\.gif|gravatar|author)", re.I)
def extract_images(page, base):
    urls = []
    for pat in (r'<meta[^>]+(?:property|name)=["\'](?:og:image(?::secure_url)?|twitter:image)["\'][^>]*content=["\']([^"\']+)',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\']'):
        urls += re.findall(pat, page, re.I)
    body = re.sub(r"(?is)<(script|style|nav|footer|header|aside)[^>]*>.*?</\1>", " ", page)
    for m in re.findall(r'<img[^>]+(?:data-src|src)=["\']([^"\']+)["\']', body, re.I)[:30]: urls.append(m)
    out, seen = [], set()
    for u in urls:
        u = urljoin(base, htmllib.unescape(u.strip()))
        if not u.startswith("http") or BAD_IMG.search(u) or u in seen: continue
        seen.add(u); out.append(u)
    return out

def prepare_images(urls, tmp, maxn=3):
    """Download, sanity-check and shrink article images, return data URLs for the page."""
    got, hashes = [], set()
    for i, u in enumerate(urls[:10]):
        if len(got) >= maxn: break
        try:
            r = requests.get(u, headers=UA, timeout=15, stream=True)
            if r.status_code != 200 or "image" not in r.headers.get("content-type", ""): continue
            data = r.raw.read(8_000_000, decode_content=True)
            h = hashlib.md5(data).hexdigest()
            if h in hashes or len(data) < 15_000: continue
            raw, jpg = os.path.join(tmp, f"img{i}.bin"), os.path.join(tmp, f"img{i}.jpg")
            open(raw, "wb").write(data)
            pr = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", raw], capture_output=True, text=True)
            w, hh = [int(x) for x in pr.stdout.strip().split(",")[:2]]
            if w < 600 or hh < 340 or not 0.55 < w / hh < 2.6: continue
            if run(["ffmpeg", "-y", "-i", raw, "-frames:v", "1", "-vf", "scale='min(1080,iw)':-2", "-q:v", "3", jpg]).returncode != 0: continue
            hashes.add(h); got.append("data:image/jpeg;base64," + base64.b64encode(open(jpg, "rb").read()).decode())
            print(f"  image ok: {w}x{hh} {u[:80]}")
        except Exception as e: print(f"  image skipped: {e}")
    return got

def build_facts(c):
    parts = [f"Headline: {c['title']}", f"Source: {c['src']}"]
    if c["summary"]: parts.append("Summary: " + c["summary"][:800])
    page = fetch_page(c["url"])
    if page:
        art = article_text(page)
        if art: parts.append("Article text: " + art)
    return "\n".join(parts), (extract_images(page, c["url"]) if page else [])

# ============================ SCRIPT WRITING ============================
INTRO = "You write the voiceover for a fast tech and gaming Shorts channel. The narrator has the personality below and stays in character the whole time."

PERSONAS = {
    "deadpan": {"kokoro": "am_fenrir", "edge": "en-US-AndrewMultilingualNeural", "shell": "#EEF2FF", "desc": """- A sharp, dry-witted PC builder and gamer talking straight to the viewer, like a friend who just saw something and has to tell you.
- Plain words, contractions, short punchy sentences, mild deadpan, a little attitude.
- Gives exact figures when the source has them and says plainly when something is a rumor.
- Has opinions about value and hype, always fair."""},
    "hype": {"kokoro": "am_puck", "edge": "en-US-GuyNeural", "shell": "#FFE6CF", "desc": """- A high-energy gamer hype man who is genuinely excited about hardware and games.
- Fast, upbeat, punchy, with "wait" and "oh" moments, rhetorical questions and big reactions. Excited but never fake: only hype what the facts support.
- Short exclamations are fine. Still exact with numbers.
- Treats the viewer like a buddy who has to hear this."""},
    "skeptic": {"kokoro": "bm_george", "edge": "en-GB-RyanNeural", "shell": "#DDF3E6", "desc": """- A dry, skeptical consumer advocate who has seen too many overpromised launches.
- Questions the marketing, follows the money, asks what it costs and what you actually get. Calm, wry, slightly British.
- Always separates what is confirmed from what is only claimed.
- Fair: gives credit when something is genuinely good."""},
    "explainer": {"kokoro": "bm_fable", "edge": "en-GB-ThomasNeural", "shell": "#E2EAFF", "desc": """- A friendly, nerdy explainer who makes complicated tech click in one line.
- May use one quick everyday comparison ("think of it like...") at most. Warm, patient, curious, never condescending.
- Focuses on why it matters for the viewer's wallet, games or setup.
- Exact with numbers and honest about what is unknown."""},
}

FORMATS = {
    "breakdown": {"layout": "panel", "min_beats": 5, "max_beats": 6, "words": (40, 80), "structure": """FORMAT: BREAKDOWN (a social media short, NOT a news report)
- Beat 1 is the HOOK, 6 to 12 words: open mid-action with the most surprising fact, tension or stake, aimed at the viewer. It must name the real subject. Never use news phrasing like "reports say", "according to", "here's the latest".
- Beat 2: one quick fact of context.
- Beats 3 and 4: the reveal, with the most specific number or detail, plus the narrator's take.
- Last beat: the so-what for the viewer, ending with a short question that invites comments, 4 to 9 words.
- 5 or 6 beats, each 5 to 12 spoken words, 45 to 75 spoken words in total."""},
    "hot_take": {"layout": "full", "min_beats": 4, "max_beats": 5, "words": (35, 70), "structure": """FORMAT: HOT TAKE
- Beat 1 opens with a bold opinion about this news, 6 to 12 words, that makes people want to reply. It must name the real subject.
- Beat 2: the fact the opinion is based on.
- Beats 3 and 4: two short reasons, each with a specific detail from the source.
- Last beat: the verdict, then ask the viewer whether they agree, 4 to 9 words.
- 5 beats, each 5 to 12 spoken words, 40 to 65 spoken words in total."""},
    "three_things": {"layout": "tv", "min_beats": 5, "max_beats": 5, "words": (35, 80), "structure": """FORMAT: THREE THINGS
- Beat 1 is the hook: name the subject and promise three things worth knowing, 6 to 12 words.
- Beats 2, 3 and 4 are the three things. Begin them with "One,", "Two," and "Three," and give one specific fact each, 6 to 14 words, ideally with a number.
- Beat 5: your verdict plus a short question for the comments, 4 to 9 words.
- Exactly 5 beats, 40 to 70 spoken words in total."""},
    "quick_hit": {"layout": "kinetic", "min_beats": 4, "max_beats": 5, "words": (22, 58), "structure": """FORMAT: QUICK HIT
- Very fast and punchy: 4 or 5 beats of 4 to 9 spoken words each, 28 to 50 spoken words in total.
- Beat 1 is the hook and names the subject. Then the key fact, the number, and the so-what.
- The last beat is a very short question for the comments."""},
}

COMMON_RULES = """HARD RULES:
1. No greeting, no intro, no "so", no "breaking", no "today", no "guys".
2. Use ONLY facts found in SOURCE MATERIAL. Never invent numbers, dates, prices, names or quotes. If unconfirmed, say so ("reportedly", "rumor", "not confirmed") and set label to RUMOR or LEAK. Paraphrase, never copy sentences.
3. WRITE FOR THE EAR so a text-to-speech voice reads it naturally:
   - Punctuate every beat for speech: a comma at each natural breath, a period after each short sentence, a question mark on questions, at most one ellipsis in the whole script.
   - Spell numbers as words: "five hundred ninety nine dollars", "twenty twenty six", "thirty two gigabytes", "twenty percent".
   - Say model names the way people say them: "RTX 5090" becomes "R T X fifty ninety", "RX 9070" becomes "R X ninety seventy", "PS5" becomes "PlayStation five".
   - No parentheses, slashes, hyphenated words, symbols (%, $, &) or abbreviations (write "versus", "gigabytes", "percent").
4. At most ONE short quip in the whole script. No hype words (insane, crazy, mind-blowing, game-changer, revolutionary), no emoji or hashtags inside "say".
5. Never mention that the content is AI-written, scripts, automation, this channel, subscribing, following, or liking.
6. Each beat has "mood" (neutral, excited, smug, shock or think) matching what the narrator feels, and optionally one "emoji" that fits the beat (empty string if none). Vary the moods.
7. Cards: beat 1 card is type "headline" and big = an on-screen hook of max 8 words (punchy, not identical to the spoken line). Later beats use "stat" (big = one figure from the source like "$599" or "32GB", small = what it is), "vs" (a/av and b/bv, only if both values are in the source), or "text" (big = max 4 words). Vary the card types; use null on beats that do not need a card."""

SCHEMA = """Return ONLY JSON:
{"label":"NEWS|RUMOR|LEAK|OFFICIAL|DEAL","headline":"...","beats":[{"say":"...","mood":"neutral","emoji":"","card":{"type":"headline|stat|text|vs","big":"","small":"","a":"","av":"","b":"","bv":""}}],
"caption":"1-2 sentence Facebook caption in the narrator's voice, no emoji","hashtags":["#tag","#tag","#tag","#tag","#tag"]}"""

BAD_START = re.compile(r"^(hey|hi|hello|so|ok|okay|yo|welcome|breaking|guys|today|alright|listen|well)\b", re.I)
BAD_ANY = re.compile(r"\b(as an ai|language model|this video|this channel|subscribe|follow (us|me|for)|like and share|smash|let that sink in|"
                     r"game[- ]changer|you won'?t believe|insane|mind[- ]blowing|revolutionary|reports say|according to|here'?s the latest)\b", re.I)

def ask_gemini(prompt):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_KEY}"
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.85, "topP": 0.95, "maxOutputTokens": 4096, "responseMimeType": "application/json",
                                 "thinkingConfig": {"thinkingBudget": 0}}}
    try:
        r = requests.post(url, json=body, timeout=90); r.raise_for_status()
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as e:
        print(f"  Gemini error: {e}"); return None

def validate(s, fmt):
    try:
        f = FORMATS[fmt]; beats = s["beats"]
        if not f["min_beats"] <= len(beats) <= f["max_beats"]: return f"need {f['min_beats']} to {f['max_beats']} beats"
        words = sum(len(b["say"].split()) for b in beats); lo, hi = f["words"]
        if not lo <= words <= hi: return f"spoken words must be {lo} to {hi} (got {words})"
        if BAD_START.search(beats[0]["say"].strip()): return "first beat starts with a greeting or filler"
        if any(BAD_ANY.search(b["say"]) for b in beats): return "contains a banned phrase or hype/news phrasing"
        if not beats[0].get("card") or beats[0]["card"].get("type") != "headline": return "beat 1 card must be headline"
        if not s.get("headline") or len(s["headline"].split()) > 11: return "headline missing or too long"
        if not any(re.search(r"[,.!?]", b["say"]) for b in beats): return "no punctuation in the script"
        if fmt == "three_things" and not all(re.match(r"\s*(one|two|three)\b", beats[i]["say"], re.I) for i in (1, 2, 3)): return 'beats 2 to 4 must start with "One,", "Two," and "Three,"'
        return None
    except Exception as e: return f"bad structure: {e}"

def make_script(cand, facts, persona, fmt):
    feedback = ""
    for attempt in range(3):
        prompt = (f"{INTRO}\n\nNARRATOR PERSONALITY:\n{PERSONAS[persona]['desc']}\n\n{FORMATS[fmt]['structure']}\n\n{COMMON_RULES}\n\n{SCHEMA}\n\n"
                  f"SOURCE MATERIAL:\n{facts}\n{feedback}")
        raw = ask_gemini(prompt)
        if not raw: continue
        try: s = json.loads(re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M).strip())
        except Exception: feedback = "\nYour last answer was not valid JSON. Return only the JSON object."; continue
        err = validate(s, fmt)
        if err: print(f"  script rejected: {err}"); feedback = f"\nYour last answer was rejected: {err}. Fix it."; continue
        s["source"] = cand["src"]; return s
    return None

# ============================ VOICE ============================
PRON = [(r"\bGPUs\b", "G P Us"), (r"\bGPU\b", "G P U"), (r"\bCPUs\b", "C P Us"), (r"\bCPU\b", "C P U"), (r"\bRTX\b", "R T X"), (r"\bGTX\b", "G T X"),
        (r"\bAMD\b", "A M D"), (r"\bSSD\b", "S S D"), (r"\bNVMe\b", "N V M E"), (r"\bVRAM\b", "V ram"), (r"\bDLSS\b", "D L S S"), (r"\bFSR\b", "F S R"),
        (r"\bOLED\b", "oh led"), (r"\bHDR\b", "H D R"), (r"\bUSB\b", "U S B"), (r"\bLLMs?\b", "L L M"), (r"\bPS5\b", "PlayStation five"),
        (r"\bPS6\b", "PlayStation six"), (r"\bTSMC\b", "T S M C"), (r"\bGB\b", "gigabytes"), (r"\bTB\b", "terabytes"), (r"\bFPS\b", "F P S"),
        (r"\bvs\.?(?=\s)", "versus"), (r"\bAI\b", "A I"), (r"\b4K\b", "four K"), (r"\b8K\b", "eight K")]

def clean_tts(t):
    t = t.replace("\u2014", ", ").replace("\u2013", ", ").replace("%", " percent").replace("&", " and ")
    t = re.sub(r"\$\s?(\d[\d,\.]*)", r"\1 dollars", t)
    t = re.sub(r"(?<=\d)\s?GB\b", " gigabytes", t); t = re.sub(r"(?<=\d)\s?TB\b", " terabytes", t)
    t = re.sub(r"(?<=\d)\s?(?:fps|FPS)\b", " F P S", t); t = re.sub(r"(?<=\d)\s?[Hh]z\b", " hertz", t)
    t = re.sub(r"[*#_()\[\]/\\]", " ", t)
    t = re.sub(r"(?<=[A-Za-z])-(?=[A-Za-z])", " ", t)
    for pat, rep_ in PRON: t = re.sub(pat, rep_, t)
    t = re.sub(r"\s+", " ", t).strip()
    if t and t[-1] not in ".!?": t += "."
    return t

_kokoro = None
def kokoro_speak(text, out):
    global _kokoro
    if _kokoro is False: return False
    try:
        if _kokoro is None:
            m, v = KOKORO_DIR / "kokoro-v1.0.onnx", KOKORO_DIR / "voices-v1.0.bin"
            if not (m.exists() and v.exists()): _kokoro = False; return False
            from kokoro_onnx import Kokoro
            _kokoro = Kokoro(str(m), str(v))
        import soundfile as sf
        samples, sr = _kokoro.create(text, voice=CUR["kokoro"], speed=1.05, lang="en-us")
        sf.write(out, samples, sr)
        return Path(out).exists() and Path(out).stat().st_size > 100
    except Exception as e:
        print(f"  Kokoro error: {e}"); _kokoro = False; return False

async def _edge(text, mp3):
    import edge_tts
    await edge_tts.Communicate(text, CUR["edge"], rate=EDGE_RATE).save(mp3)

def edge_speak(text, out):
    mp3 = out + ".mp3"
    try:
        asyncio.run(_edge(text, mp3))
        r = run(["ffmpeg", "-y", "-i", mp3, "-ar", "24000", "-ac", "1", out])
        return r.returncode == 0 and Path(out).stat().st_size > 100
    except Exception as e:
        print(f"  Edge error: {e}"); return False

def piper_speak(text, out):
    if not (Path(PIPER_BIN).exists() and Path(PIPER_VOICE).exists()): return False
    try:
        env = os.environ.copy(); env["LD_LIBRARY_PATH"] = str(Path.home() / ".cache/piper") + ":" + env.get("LD_LIBRARY_PATH", "")
        r = subprocess.run([PIPER_BIN, "--model", PIPER_VOICE, "--output_file", out], input=text.encode(), capture_output=True, timeout=60, env=env)
        return r.returncode == 0 and Path(out).stat().st_size > 100
    except Exception as e:
        print(f"  Piper error: {e}"); return False

ENGINE_FUNCS = {"kokoro": kokoro_speak, "edge": edge_speak, "piper": piper_speak}

def norm_wav(src, dst):  # 24 kHz mono, leading/trailing silence trimmed
    af = ("silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.02,areverse,"
          "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.02,areverse")
    r = run(["ffmpeg", "-y", "-i", src, "-af", af, "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", dst])
    return r.returncode == 0 and Path(dst).exists() and Path(dst).stat().st_size > 400

def duration_of(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p], capture_output=True, text=True)
    try: return float(r.stdout.strip())
    except Exception: return 0.0

def synth_all(lines, tmp):
    """One engine for the whole video so the voice stays consistent; if it fails on any line, move to the next engine."""
    for name in TTS_ORDER:
        fn = ENGINE_FUNCS.get(name.strip())
        if not fn: continue
        print(f"Voice engine: {name}")
        segs = []
        for i, line in enumerate(lines):
            raw, wav = os.path.join(tmp, f"{name}_raw{i}.wav"), os.path.join(tmp, f"{name}_seg{i}.wav")
            if fn(clean_tts(line), raw) and norm_wav(raw, wav) and duration_of(wav) > 0.3: segs.append(wav)
            else: print(f"  line {i} failed on {name}"); break
        if len(segs) == len(lines): return segs
    return None

def concat_wavs(parts, out):
    lst = out + ".txt"
    with open(lst, "w") as f:
        for p in parts: f.write(f"file '{p}'\n")
    return run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c:a", "pcm_s16le", out]).returncode == 0

def silence(d, out):
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", f"{d:.3f}", "-c:a", "pcm_s16le", out])

def compute_env(wav, total):
    nf = int(math.ceil(total * FPS))
    if not wav: return [0.0] * nf
    with wave.open(wav, "rb") as w: sr = w.getframerate(); raw = w.readframes(w.getnframes())
    a = array.array("h"); a.frombytes(raw)
    win = int(sr / FPS); vals = []
    for i in range(nf):
        c = int(i / FPS * sr); seg = a[max(0, c - win // 2): min(len(a), c + win // 2)]
        vals.append(math.sqrt(sum(x * x for x in seg) / len(seg)) if seg else 0.0)
    ref = sorted(vals)[int(len(vals) * 0.92)] or 1.0
    return [round(min(1.0, v / ref) ** 0.8, 3) for v in vals]

def pick_music():
    found = []
    for e in os.scandir("."):
        if e.is_dir() and e.name.lower().startswith("bgmusic"):
            for x in MUSIC_EXT: found += glob.glob(os.path.join(e.path, f"*.{x}")) + glob.glob(os.path.join(e.path, f"*.{x.upper()}"))
    return random.choice(found) if found else None

# ============================ RENDER ============================
def render_video(story, img_urls):
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    opts = Options()
    for a in ["--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--window-size=1280,900", "--force-device-scale-factor=1",
              "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist", "--enable-webgl",
              "--autoplay-policy=no-user-gesture-required", "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
              "--disable-backgrounding-occluded-windows", "--no-first-run", "--allow-file-access-from-files"]:
        opts.add_argument(a)
    driver = webdriver.Chrome(options=opts); driver.set_script_timeout(600)
    driver.get("file://" + os.path.abspath(HTML_FILE))
    for _ in range(120):
        if driver.execute_script("return window._ready === true;"): break
        time.sleep(1)
    else:
        driver.quit(); raise RuntimeError("Page never became ready")
    mp4 = str(OUT_DIR / "reel.mp4"); used_images = 0
    try:
        print("3D robot (WebGL):", driver.execute_script("return window._webgl === true;"))
        page = {"label": story["label"], "headline": story["headline"], "source": story["source"], "beats": story["beats"], "seed": random.randint(1, 10**9), "layout": story["layout"], "shell": story["shell"]}
        lines = driver.execute_script("return window.setStory(arguments[0]).lines;", page)
        with tempfile.TemporaryDirectory() as tmp:
            if USE_IMAGES and img_urls:
                imgs = prepare_images(img_urls, tmp)
                if imgs:
                    used_images = driver.execute_async_script("var cb=arguments[arguments.length-1]; window.setImages(arguments[0]).then(cb).catch(function(){cb(0);});", imgs)
            print(f"Topic images in video: {used_images}")
            segs = synth_all(lines, tmp)
            if not segs: raise RuntimeError("All voice engines failed")
            durs = [duration_of(s) for s in segs]
            print("Voice durations:", [round(d, 2) for d in durs])
            tl = driver.execute_script("return window.setVoice(arguments[0]);", durs)
            starts, total = tl["starts"], float(tl["total"])
            print(f"Video length: {total:.1f}s")
            parts, cursor, n = [], 0.0, 0
            for i, w in enumerate(segs):
                gap = max(0.0, starts[i] - cursor)
                if gap > 0.005: s = os.path.join(tmp, f"gap{n}.wav"); silence(gap, s); parts.append(s); n += 1
                parts.append(w); cursor = starts[i] + durs[i]
            voice_wav = os.path.join(tmp, "voice.wav")
            if not concat_wavs(parts, voice_wav): raise RuntimeError("Voice concat failed")
            driver.execute_script("window.setEnv(arguments[0]);", compute_env(voice_wav, total))
            music = pick_music(); print("Music:", music)
            cmd = ["ffmpeg", "-y", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "mjpeg", "-i", "-", "-i", voice_wav]
            af = [f"[1:a]aresample=48000,aformat=channel_layouts=stereo,apad=whole_dur={total:.3f}[voice]"]; mix = ["[voice]"]
            if music:
                d = duration_of(music); ss = random.uniform(0, max(0, d - total - 2)) if d > total + 4 else 0
                cmd += ["-stream_loop", "-1", "-ss", f"{ss:.2f}", "-t", f"{total:.3f}", "-i", music]
                af.append(f"[2:a]aresample=48000,aformat=channel_layouts=stereo,volume={MUSIC_VOLUME},afade=t=in:st=0:d=1,afade=t=out:st={max(0, total - 1.2):.2f}:d=1.2,apad=whole_dur={total:.3f}[music]"); mix.append("[music]")
            af.append("".join(mix) + f"amix=inputs={len(mix)}:duration=longest:dropout_transition=0,volume={len(mix)},alimiter=limit=0.95[a]")
            vf = "[0:v]scale=1080:1920:flags=lanczos,format=yuv420p[v]"
            cmd += ["-filter_complex", vf + ";" + ";".join(af), "-map", "[v]", "-map", "[a]", "-t", f"{total:.3f}", "-r", str(FPS),
                    "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", mp4]
            log = open(OUT_DIR / "ffmpeg.log", "wb"); proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=log)
            nframes = int(math.ceil(total * FPS)); print(f"Capturing {nframes} frames...")
            try:
                for i in range(nframes):
                    proc.stdin.write(base64.b64decode(driver.execute_script("return window.frameJPEG(arguments[0]);", i / FPS)))
                    if i % 100 == 0: print(f"  frame {i}/{nframes}")
                proc.stdin.close()
            except BrokenPipeError: print("ffmpeg closed the pipe early")
            proc.wait(); log.close()
    finally:
        driver.quit()
    if proc.returncode != 0 or not os.path.exists(mp4) or os.path.getsize(mp4) < 10000:
        print(open(OUT_DIR / "ffmpeg.log", errors="ignore").read()[-1500:]); raise RuntimeError("Encoding failed")
    print(f"Video: {os.path.getsize(mp4)/1024/1024:.1f} MB, {total:.1f}s")
    return mp4, bool(used_images)

# ============================ PUBLISH ============================
def post_facebook(mp4, desc):
    with open(mp4, "rb") as f:
        r = requests.post(f"https://graph-video.facebook.com/{FB_VER}/{FB_PAGE_ID}/videos", data={"description": desc, "access_token": FB_TOKEN},
                          files={"source": ("reel.mp4", f, "video/mp4")}, timeout=900)
    print("Facebook response:", r.status_code, r.text[:300])
    if r.status_code != 200: raise RuntimeError(f"Post failed: {r.text}")
    return r.json().get("id")

# ============================ EMBEDDED RENDERER PAGE ============================
HTML_SRC = r'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tech and Gaming Shorts renderer</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Montserrat:wght@700;800;900&display=block">
<script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>
<style>
  html,body{margin:0;height:100%;background:#0a0818;color:#ece9ff;font:14px system-ui,sans-serif}
  #app{display:flex;flex-direction:column;height:100%}
  canvas#c{flex:1;min-height:0;width:100%;object-fit:contain;background:#0a0818}
  #bar{display:flex;gap:10px;align-items:center;padding:8px 12px;background:#15112f}
  #bar button{background:#2a2160;color:#ece9ff;border:1px solid #4b3fa0;border-radius:6px;padding:6px 14px;font:inherit;cursor:pointer}
  #bar button:focus-visible,#seek:focus-visible{outline:2px solid #ffc93c;outline-offset:2px}
  #seek{flex:1;accent-color:#ffc93c}
</style>
</head>
<body>
<div id="app">
  <canvas id="c" width="720" height="1280"></canvas>
  <div id="bar"><button id="play">Play</button><input id="seek" type="range" min="0" max="30" step="0.01" value="0" aria-label="Scrub"><span id="time">0.0</span></div>
</div>

<script>
// =====================================================================
//  Tech and gaming Shorts renderer (portrait 720x1280)
//  Python calls: setStory -> setImages -> setVoice -> setEnv -> frameJPEG
//  Browser preview: news.html?demo
// =====================================================================
const CW = 720, CH = 1280, FPS = 24, TAU = Math.PI * 2;
const cl = (v, a = 0, b = 1) => Math.max(a, Math.min(b, v));
const lerp = (a, b, t) => a + (b - a) * t;
const easeOut = (t) => 1 - Math.pow(1 - t, 3);
const easeBack = (t) => { const c = 1.70158; return 1 + (c + 1) * Math.pow(t - 1, 3) + c * Math.pow(t - 1, 2); };
const easeInOut = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
const hexA = (h, a) => { const n = parseInt(h.slice(1), 16); return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`; };
const FONT = '"Montserrat", "Arial Black", Impact, sans-serif';
const EMOJI = '"Noto Color Emoji", "Apple Color Emoji", "Segoe UI Emoji", sans-serif';
const LABELS = { NEWS: '#9B7BFF', RUMOR: '#FFC93C', LEAK: '#FF6B57', OFFICIAL: '#35E0FF', DEAL: '#4ADE80' };
const MOODS = ['neutral', 'excited', 'smug', 'shock', 'think'];
const PALS = [
  { bg: ['#0C0A1E', '#1B1445'], acc: ['#35E0FF', '#9B7BFF', '#FFC93C', '#FF6B57'], hi: '#FFE14D' },
  { bg: ['#06131F', '#0B2E3F'], acc: ['#4ADE80', '#35E0FF', '#FFD166', '#FF6B6B'], hi: '#7CFF6B' },
  { bg: ['#1A0B14', '#3E1033'], acc: ['#FF4D8D', '#FFB84D', '#8B5CFF', '#35E0FF'], hi: '#FFD84D' },
  { bg: ['#0E0E10', '#2A2A2E'], acc: ['#FF5A36', '#FFC93C', '#35E0FF', '#9B7BFF'], hi: '#FF9F1C' },
  { bg: ['#071A12', '#10402B'], acc: ['#4ADE80', '#FFE14D', '#35E0FF', '#FF6B57'], hi: '#C6FF3D' },
];
const LEAD = 0.15, GAP = 0.12, TAIL = 0.7;
const LAYOUTS = {
  panel:   { cap: 715, botS: 1.0,  botY: 700, botX: 1,   hook: [522, 64, 570], banner: 575, emoji: [625, 178] },
  full:    { cap: 790, botS: 0.78, botY: 790, botX: 0.8, hook: [350, 64, 590], banner: 400, emoji: [620, 235] },
  tv:      { cap: 670, botS: 1.0,  botY: 700, botX: 1,   hook: [430, 92, 500], banner: 520, emoji: [640, 150] },
  kinetic: { cap: 700, botS: 1.15, botY: 586, botX: 0.7, hook: [0, 0, 0],      banner: 0,   emoji: [625, 178] },
};

let STORY = null, BEATS = [], TL = null, ENV = null, DURS = [], IMGS = [], BGBLUR = null;
let PAL = PALS[0], ACC = PAL.acc, HI = PAL.hi, PATTERN = 0, LAYOUT_REQ = 'panel', SHELL = '#EEF2FF';
const cv = document.getElementById('c');
const ctx = cv.getContext('2d');
function rr(c, x, y, w, h, r) { c.beginPath(); c.roundRect(x, y, w, h, r); }
function seeded(seed) { let a = (seed >>> 0) || 1; return () => { a = (a + 0x6d2b79f5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; }

// ---------- story setup ----------
const CARD_TYPES = ['headline', 'stat', 'text', 'vs'];
function normCard(c) {
  if (!c) return null;
  let type = CARD_TYPES.includes(c.type) ? c.type : 'text';
  const o = { type, big: String(c.big || '').trim(), small: String(c.small || '').trim(), a: String(c.a || ''), av: String(c.av || ''), b: String(c.b || ''), bv: String(c.bv || '') };
  if (type === 'vs' && !(o.a && o.av && o.b && o.bv)) o.type = type = 'text';
  if (type !== 'vs' && !o.big) return null;
  return o;
}
function makeChunks(words) {
  const ch = []; let a = 0, len = 0;
  for (let j = 0; j < words.length; j++) {
    len += words[j].txt.length + 1;
    const end = /[.,!?;:]$/.test(words[j].raw) || (j - a + 1) >= 3 || len > 18;
    if (end || j === words.length - 1) { ch.push({ a, b: j }); a = j + 1; len = 0; }
  }
  return ch;
}
const DEFAULT_MOODS = ['shock', 'neutral', 'excited', 'smug', 'neutral', 'think', 'smug'];
window.setStory = function (s) {
  const rnd = seeded(s.seed || Math.floor(Math.random() * 1e9));
  PAL = PALS[Math.floor(rnd() * PALS.length)]; PATTERN = Math.floor(rnd() * 5); ACC = PAL.acc; HI = PAL.hi;
  LAYOUT_REQ = LAYOUTS[s.layout] ? s.layout : 'panel'; SHELL = /^#[0-9a-f]{6}$/i.test(s.shell || '') ? s.shell : '#EEF2FF'; if (R3) R3.shell.color.set(SHELL);
  const label = String(s.label || 'NEWS').toUpperCase();
  STORY = { label: LABELS[label] ? label : 'NEWS', headline: String(s.headline || ''), source: String(s.source || '').slice(0, 26) };
  let prev = null;
  BEATS = (s.beats || []).map((b, i) => {
    const say = String(b.say || '').trim();
    const own = i === 0 ? null : normCard(b.card);
    let card = i === 0 ? { type: 'headline', big: String((b.card && b.card.big) || STORY.headline), small: '', a: '', av: '', b: '', bv: '' } : own;
    if (!card) card = prev; prev = card;
    const mood = MOODS.includes(b.mood) ? b.mood : DEFAULT_MOODS[i % DEFAULT_MOODS.length];
    const emoji = Array.from(String(b.emoji || '').trim())[0] || '';
    const words = say.split(/\s+/).filter(Boolean).map((r) => ({
      raw: r, txt: r.replace(/^["\u201C'\u2018]+|["\u201D\u2019']+$/g, '').replace(/[.,;:]+$/, '').toUpperCase(), t0: 0, t1: 0 }));
    return { say, card, own: !!own || i === 0, mood, emoji, words, chunks: makeChunks(words) };
  });
  return { lines: BEATS.map((b) => b.say) };
};
function coverDraw(c, img, x, y, w, h, zoom, px, py) {
  const s = Math.max(w / img.width, h / img.height) * zoom, dw = img.width * s, dh = img.height * s;
  c.drawImage(img, x + (w - dw) / 2 + px, y + (h - dh) / 2 + py, dw, dh);
}
window.setImages = async function (urls) {
  IMGS = []; BGBLUR = null;
  const got = await Promise.all((urls || []).map((u) => new Promise((res) => { const im = new Image(); im.onload = () => res(im); im.onerror = () => res(null); im.src = u; })));
  IMGS = got.filter(Boolean);
  if (IMGS.length) {
    BGBLUR = document.createElement('canvas'); BGBLUR.width = CW; BGBLUR.height = CH;
    const b = BGBLUR.getContext('2d'); b.filter = 'blur(26px) brightness(0.65) saturate(1.2)';
    coverDraw(b, IMGS[0], 0, 0, CW, CH, 1.3, 0, 0); b.filter = 'none'; b.fillStyle = 'rgba(8,6,24,0.5)'; b.fillRect(0, 0, CW, CH);
  }
  return IMGS.length;
};
window.setVoice = function (durs) {
  DURS = BEATS.map((b, i) => (durs[i] > 0 ? durs[i] : Math.max(1.0, b.words.length * 0.32)));
  const starts = [], E = []; let t = LEAD;
  BEATS.forEach((b, i) => {
    starts.push(t); E.push(i === 0 ? 0 : t - GAP / 2);
    const wt = b.words.map((w) => w.txt.length + 1 + (/[.!?]$/.test(w.raw) ? 3.5 : /[,;:]$/.test(w.raw) ? 2 : 0));
    const sum = wt.reduce((x, y) => x + y, 0) || 1; let acc = 0;
    b.words.forEach((w, j) => { w.t0 = t + DURS[i] * acc / sum; acc += wt[j]; w.t1 = t + DURS[i] * acc / sum; });
    t += DURS[i] + GAP;
  });
  TL = { E, starts, total: t - GAP + TAIL };
  return { starts, total: TL.total };
};
window.setEnv = function (arr) { ENV = arr && arr.length ? arr : null; };
Object.defineProperty(window, 'DURATION', { get: () => (TL ? TL.total : 0) });

// ---------- helpers ----------
function wrapText(c, text, maxW) {
  const words = text.split(/\s+/), lines = []; let cur = '';
  for (const w of words) { const t = cur ? cur + ' ' + w : w; if (c.measureText(t).width > maxW && cur) { lines.push(cur); cur = w; } else cur = t; }
  if (cur) lines.push(cur);
  return lines;
}
function fitWrap(c, text, maxW, maxH, start, min, lh = 1.08, weight = 900) {
  let s = start;
  for (;;) { c.font = `${weight} ${s}px ${FONT}`; const L = wrapText(c, text, maxW); if (L.length * s * lh <= maxH || s <= min) return { size: s, lines: L, lh }; s -= 3; }
}
function fit1(c, text, maxW, start, min, weight = 900) {
  let s = start;
  for (;;) { c.font = `${weight} ${s}px ${FONT}`; if (c.measureText(text).width <= maxW || s <= min) return s; s -= 3; }
}
function blob(c, x, y, r, col, a) {
  if (a <= 0.001) return;
  const g = c.createRadialGradient(x, y, 0, x, y, r); g.addColorStop(0, hexA(col, a)); g.addColorStop(1, hexA(col, 0));
  c.fillStyle = g; c.fillRect(x - r, y - r, r * 2, r * 2);
}
function countUp(big, lt) {
  const m = /^([^0-9-]*)(-?[\d,]*\.?\d+)(.*)$/.exec(big);
  if (!m) return big;
  const num = parseFloat(m[2].replace(/,/g, '')), dec = (m[2].split('.')[1] || '').length, k = easeOut(cl(lt / 0.9)), v = num * k;
  const s = dec ? v.toFixed(dec) : (m[2].includes(',') ? Math.round(v).toLocaleString('en-US') : String(Math.round(v)));
  return m[1] + s + m[3];
}
function mouthAt(T) {
  if (ENV) {
    const i = Math.round(T * FPS), g = (k) => ENV[Math.min(ENV.length - 1, Math.max(0, k))] || 0;
    return cl(((g(i - 1) + 2 * g(i) + g(i + 1)) / 4 - 0.1) / 0.8);
  }
  for (let i = 0; i < BEATS.length; i++) if (TL && T >= TL.starts[i] && T <= TL.starts[i] + DURS[i]) return 0.2 + 0.6 * Math.abs(Math.sin(T * 13)) * Math.abs(Math.sin(T * 5.3));
  return 0;
}

// ---------- background (random palette + pattern each run) ----------
function drawPattern(c, T, k, a) {
  c.save(); c.strokeStyle = `rgba(255,255,255,${0.05 * a})`; c.fillStyle = `rgba(255,255,255,${0.07 * a})`; c.lineWidth = 2;
  if (k === 0) { const off = (T * 12) % 60; for (let x = 0; x <= CW; x += 60) { c.beginPath(); c.moveTo(x, 0); c.lineTo(x, CH); c.stroke(); } for (let y = -60; y <= CH; y += 60) { c.beginPath(); c.moveTo(0, y + off); c.lineTo(CW, y + off); c.stroke(); } }
  else if (k === 1) { const off = (T * 10) % 48; for (let x = 0; x <= CW + 48; x += 48) for (let y = -48; y <= CH; y += 48) { c.beginPath(); c.arc(x - off, y + off, 3, 0, TAU); c.fill(); } }
  else if (k === 2) { c.lineWidth = 16; const off = (T * 24) % 80; for (let i = -CH; i < CW + 80; i += 80) { c.beginPath(); c.moveTo(i + off, 0); c.lineTo(i + off + CH * 0.6, CH); c.stroke(); } }
  else if (k === 3) { for (let i = 0; i < 9; i++) { c.beginPath(); c.arc(360, 640, ((T * 40) % 100) + i * 100, 0, TAU); c.stroke(); } }
  else { c.fillStyle = `rgba(255,255,255,${0.035 * a})`; for (let y = 0; y < CH; y += 8) c.fillRect(0, y, CW, 2); }
  c.restore();
}
function drawBG(c, T, bi) {
  if (BGBLUR) { c.drawImage(BGBLUR, 0, 0); drawPattern(c, T, PATTERN, 0.6); return; }
  const g = c.createLinearGradient(0, 0, 0, CH); g.addColorStop(0, PAL.bg[0]); g.addColorStop(1, PAL.bg[1]); c.fillStyle = g; c.fillRect(0, 0, CW, CH);
  const k = easeOut(cl((T - TL.E[bi]) / 0.5)), x1 = 140 + Math.sin(T * 0.5) * 90, y1 = 300 + Math.cos(T * 0.4) * 70;
  blob(c, x1, y1, 430, ACC[bi % 4], 0.24 * k); blob(c, x1, y1, 430, ACC[(bi + 3) % 4], 0.24 * (1 - k));
  blob(c, 600 + Math.cos(T * 0.45) * 80, 780 + Math.sin(T * 0.35) * 90, 470, ACC[(bi + 1) % 4], 0.16);
  blob(c, 360, 1200, 400, ACC[2], 0.14);
  drawPattern(c, T, PATTERN, 1);
}
function drawTop(c, T) {
  c.save(); c.textBaseline = 'alphabetic';
  c.font = `800 28px ${FONT}`; const lw = c.measureText(STORY.label).width + 44;
  c.fillStyle = LABELS[STORY.label]; rr(c, 36, 58, lw, 52, 26); c.fill();
  c.fillStyle = '#120E2B'; c.textAlign = 'left'; c.fillText(STORY.label, 58, 94);
  if (STORY.source) { c.font = `700 24px ${FONT}`; c.textAlign = 'right'; c.fillStyle = 'rgba(255,255,255,0.78)'; c.fillText('via ' + STORY.source, CW - 36, 94); }
  c.fillStyle = HI; c.fillRect(0, 0, CW * cl(T / TL.total), 8);
  c.restore();
}

// ---------- image mode ----------
const PX = 40, PY = 120, PW = 640, PH = 430;
function drawPanel(c, T, bi, lt, dur) {
  const im = IMGS[bi % IMGS.length], k = cl(lt / dur), dir = bi % 2 ? 1 : -1;
  const sc = 0.94 + 0.06 * easeBack(cl(lt / 0.35)), rot = (bi % 2 ? 1 : -1) * 0.014 * (1 - easeOut(cl(lt / 0.5)));
  c.save(); c.translate(PX + PW / 2, PY + PH / 2); c.rotate(rot); c.scale(sc, sc);
  c.shadowColor = 'rgba(0,0,0,0.55)'; c.shadowBlur = 30; c.shadowOffsetY = 10; c.fillStyle = '#000'; rr(c, -PW / 2, -PH / 2, PW, PH, 34); c.fill(); c.shadowColor = 'transparent';
  c.save(); rr(c, -PW / 2, -PH / 2, PW, PH, 34); c.clip();
  coverDraw(c, im, -PW / 2, -PH / 2, PW, PH, 1.1 + 0.12 * k, dir * (-20 + 40 * k), -10 + 20 * k);
  const g = c.createLinearGradient(0, PH / 2 - 230, 0, PH / 2); g.addColorStop(0, 'rgba(0,0,0,0)'); g.addColorStop(1, 'rgba(0,0,0,0.7)'); c.fillStyle = g; c.fillRect(-PW / 2, PH / 2 - 230, PW, 230);
  c.restore();
  c.lineWidth = 6; c.strokeStyle = '#fff'; rr(c, -PW / 2, -PH / 2, PW, PH, 34); c.stroke();
  c.restore();
}
function drawHook(c, text, lt, yb = 522, x0 = 64, maxW = 570) {
  c.save(); c.textBaseline = 'alphabetic'; c.textAlign = 'left';
  const f = fitWrap(c, text.toUpperCase(), maxW, 190, 62, 30, 1.18, 900); c.font = `900 ${f.size}px ${FONT}`;
  const lh = f.size * f.lh, y0 = yb - (f.lines.length - 1) * lh;
  f.lines.forEach((l, i) => {
    const q = easeOut(cl((lt - 0.05 - i * 0.12) / 0.3)); if (q <= 0) return;
    const w = c.measureText(l).width, x = x0 - (1 - q) * 70; c.globalAlpha = q;
    c.fillStyle = HI; rr(c, x - 14, y0 + i * lh - f.size * 0.86, w + 28, f.size * 1.1, 12); c.fill();
    c.fillStyle = '#0E0B24'; c.fillText(l, x, y0 + i * lh);
  });
  c.restore();
}
function drawBanner(c, card, lt, acc, by = 575) {
  const p = easeBack(cl(lt / 0.35)); if (p <= 0) return;
  c.save(); c.translate(360, by); c.scale(0.7 + 0.3 * p, 0.7 + 0.3 * p); c.globalAlpha = cl(lt / 0.15);
  c.shadowColor = 'rgba(0,0,0,0.5)'; c.shadowBlur = 24; c.shadowOffsetY = 8; c.fillStyle = acc; rr(c, -300, -58, 600, 116, 30); c.fill(); c.shadowColor = 'transparent';
  c.fillStyle = '#0E0B24'; c.textAlign = 'center'; c.textBaseline = 'alphabetic';
  if (card.type === 'stat') {
    const s = fit1(c, card.big, 330, 84, 34); c.font = `900 ${s}px ${FONT}`; c.fillText(countUp(card.big, lt), -135, s * 0.36);
    if (card.small) { const f = fitWrap(c, card.small.toUpperCase(), 250, 84, 30, 18, 1.1, 800); c.font = `800 ${f.size}px ${FONT}`; const y0 = -((f.lines.length - 1) * f.size * f.lh) / 2 + f.size * 0.34; f.lines.forEach((l, i) => c.fillText(l, 150, y0 + i * f.size * f.lh)); }
  } else if (card.type === 'vs') {
    [[-150, card.a, card.av], [150, card.b, card.bv]].forEach(([x, n, v]) => {
      c.font = `800 22px ${FONT}`; c.fillText(n.toUpperCase().slice(0, 16), x, -18); const s = fit1(c, v, 230, 54, 26); c.font = `900 ${s}px ${FONT}`; c.fillText(v, x, 36);
    });
    c.fillStyle = '#0E0B24'; c.beginPath(); c.arc(0, 0, 25, 0, TAU); c.fill(); c.fillStyle = acc; c.font = `900 20px ${FONT}`; c.fillText('VS', 0, 7);
  } else {
    const s = fit1(c, card.big.toUpperCase(), 540, 66, 28); c.font = `900 ${s}px ${FONT}`; c.fillText(card.big.toUpperCase(), 0, s * 0.35);
  }
  c.restore();
}
function drawEmoji(c, e, lt, x, y) {
  if (!e) return; const p = easeBack(cl((lt - 0.15) / 0.35)); if (p <= 0) return;
  c.save(); c.translate(x, y); c.rotate(0.22 * (1 - 0.3 * p)); c.scale(p, p); c.font = `96px ${EMOJI}`; c.textAlign = 'center'; c.textBaseline = 'middle';
  c.shadowColor = 'rgba(0,0,0,0.45)'; c.shadowBlur = 18; c.fillText(e, 0, 0); c.restore();
}

function kb(c, im, x, y, w, h, k, dir) { coverDraw(c, im, x, y, w, h, 1.1 + 0.12 * k, dir * (-20 + 40 * k), -10 + 20 * k); }
function drawFull(c, T, bi, lt, dur) {
  const im = IMGS[bi % IMGS.length], k = cl(lt / dur), dir = bi % 2 ? 1 : -1, pop = 1.06 - 0.06 * easeOut(cl(lt / 0.3));
  c.save(); c.translate(CW / 2, CH / 2); c.scale(pop, pop); c.translate(-CW / 2, -CH / 2); kb(c, im, 0, 0, CW, CH, k, dir); c.restore();
  let g = c.createLinearGradient(0, 0, 0, 380); g.addColorStop(0, 'rgba(0,0,0,0.65)'); g.addColorStop(1, 'rgba(0,0,0,0)'); c.fillStyle = g; c.fillRect(0, 0, CW, 380);
  g = c.createLinearGradient(0, 620, 0, CH); g.addColorStop(0, 'rgba(0,0,0,0)'); g.addColorStop(1, 'rgba(0,0,0,0.8)'); c.fillStyle = g; c.fillRect(0, 620, CW, CH - 620);
}
function drawTV(c, T, bi, lt, dur) {
  const im = IMGS[bi % IMGS.length], k = cl(lt / dur), dir = bi % 2 ? 1 : -1, x = 60, y = 125, w = 600, h = 340;
  c.save(); const sc = 0.95 + 0.05 * easeBack(cl(lt / 0.35)); c.translate(360, y + h / 2); c.scale(sc, sc); c.translate(-360, -(y + h / 2));
  c.shadowColor = 'rgba(0,0,0,0.55)'; c.shadowBlur = 30; c.shadowOffsetY = 10; c.fillStyle = '#12102A'; rr(c, x, y, w, h, 30); c.fill(); c.shadowColor = 'transparent';
  c.strokeStyle = '#2E2A70'; c.lineWidth = 8; rr(c, x, y, w, h, 30); c.stroke();
  c.save(); rr(c, x + 18, y + 18, w - 36, h - 36, 16); c.clip(); kb(c, im, x + 18, y + 18, w - 36, h - 36, k, dir);
  c.fillStyle = 'rgba(0,0,0,0.12)'; for (let yy = y + 18; yy < y + h - 18; yy += 4) c.fillRect(x + 18, yy, w - 36, 1.5);
  const g = c.createLinearGradient(0, y + h - 150, 0, y + h - 18); g.addColorStop(0, 'rgba(0,0,0,0)'); g.addColorStop(1, 'rgba(0,0,0,0.7)'); c.fillStyle = g; c.fillRect(x + 18, y + h - 150, w - 36, 132);
  c.restore();
  c.fillStyle = '#FF3B4E'; rr(c, x + 34, y + 32, 138, 34, 17); c.fill();
  if (Math.floor(T * 2) % 2 === 0) { c.fillStyle = '#fff'; c.beginPath(); c.arc(x + 54, y + 49, 6, 0, TAU); c.fill(); }
  c.fillStyle = '#fff'; c.font = `900 18px ${FONT}`; c.textAlign = 'left'; c.textBaseline = 'alphabetic'; c.fillText('TRENDING', x + 68, y + 56);
  c.restore();
  c.fillStyle = '#1B1850'; c.beginPath(); c.moveTo(300, y + h); c.lineTo(420, y + h); c.lineTo(440, y + h + 22); c.lineTo(280, y + h + 22); c.closePath(); c.fill();
}

// ---------- card mode (used when no topic image was found) ----------
function drawCard(c, card, lt, acc, alpha, dy, sc) {
  c.save(); c.translate(360, 385 + dy); c.scale(sc, sc); c.globalAlpha = alpha;
  c.shadowColor = hexA(acc, 0.55); c.shadowBlur = 36; c.fillStyle = 'rgba(16,12,40,0.84)'; rr(c, -320, -235, 640, 470, 38); c.fill();
  c.shadowBlur = 0; c.lineWidth = 4; c.strokeStyle = hexA(acc, 0.9); rr(c, -320, -235, 640, 470, 38); c.stroke();
  c.textAlign = 'center'; c.textBaseline = 'alphabetic';
  if (card.type === 'headline') {
    const f = fitWrap(c, card.big.toUpperCase(), 560, 380, 92, 40, 1.12); c.font = `900 ${f.size}px ${FONT}`;
    const th = f.lines.length * f.size * f.lh, y0 = -th / 2 + f.size * 0.85 - 12;
    c.fillStyle = '#fff'; f.lines.forEach((l, i) => c.fillText(l, 0, y0 + i * f.size * f.lh));
    const bw = 280 * easeOut(cl(lt / 0.6)); c.fillStyle = HI; c.fillRect(-bw / 2, y0 + (f.lines.length - 1) * f.size * f.lh + 26, bw, 10);
  } else if (card.type === 'stat') {
    const s = fit1(c, card.big, 580, 190, 60); c.font = `900 ${s}px ${FONT}`; c.fillStyle = acc; c.fillText(countUp(card.big, lt), 0, card.small ? 10 : s * 0.35);
    if (card.small) { const f = fitWrap(c, card.small.toUpperCase(), 540, 130, 40, 26, 1.12, 800); c.font = `800 ${f.size}px ${FONT}`; c.fillStyle = 'rgba(255,255,255,0.9)'; f.lines.forEach((l, i) => c.fillText(l, 0, 85 + i * f.size * f.lh)); }
  } else if (card.type === 'text') {
    const hasS = !!card.small, f = fitWrap(c, card.big.toUpperCase(), 570, hasS ? 240 : 360, 104, 44, 1.1);
    c.font = `900 ${f.size}px ${FONT}`; const th = f.lines.length * f.size * f.lh, y0 = (hasS ? -40 : 0) - th / 2 + f.size * 0.85;
    c.fillStyle = '#fff'; f.lines.forEach((l, i) => c.fillText(l, 0, y0 + i * f.size * f.lh));
    if (hasS) { const g = fitWrap(c, card.small, 540, 110, 40, 26, 1.1, 700); c.font = `700 ${g.size}px ${FONT}`; c.fillStyle = acc; const sy = Math.min(185, y0 + (f.lines.length - 1) * f.size * f.lh + 70); g.lines.forEach((l, i) => c.fillText(l, 0, sy + i * g.size * g.lh)); }
  } else if (card.type === 'vs') {
    c.font = `800 34px ${FONT}`; c.fillStyle = 'rgba(255,255,255,0.7)'; c.fillText(card.a.toUpperCase(), 0, -155);
    let s = fit1(c, card.av, 560, 100, 44); c.font = `900 ${s}px ${FONT}`; c.fillStyle = '#fff'; c.fillText(card.av, 0, -70);
    c.fillStyle = acc; c.beginPath(); c.arc(0, 0, 30, 0, TAU); c.fill(); c.fillStyle = '#120E2B'; c.font = `900 24px ${FONT}`; c.fillText('VS', 0, 9);
    c.font = `800 34px ${FONT}`; c.fillStyle = 'rgba(255,255,255,0.7)'; c.fillText(card.b.toUpperCase(), 0, 100);
    s = fit1(c, card.bv, 560, 100, 44); c.font = `900 ${s}px ${FONT}`; c.fillStyle = '#fff'; c.fillText(card.bv, 0, 195);
  }
  c.restore();
}
function drawCards(c, T, bi) {
  const B = BEATS[bi], lt = T - TL.E[bi], end = bi + 1 < BEATS.length ? TL.E[bi + 1] : TL.total, dur = Math.max(0.5, end - TL.E[bi]);
  const acc = ACC[bi % 4], p = cl(lt / 0.4), same = bi > 0 && BEATS[bi - 1].card === B.card;
  if (bi > 0 && !same && lt < 0.25) { const q = lt / 0.25; drawCard(c, BEATS[bi - 1].card, 9, ACC[(bi + 3) % 4], 1 - q, -q * 70, 1); }
  if (same) { drawCard(c, B.card, lt + 5, acc, 1, 0, 1 + 0.03 * cl(lt / dur)); return; }
  drawCard(c, B.card, lt, acc, cl(lt / 0.2), (1 - easeOut(p)) * 60, (0.85 + 0.15 * easeBack(p)) * (1 + 0.03 * cl(lt / dur)));
}

// ---------- social-style captions ----------
function drawCaptions(c, T, bi) {
  const B = BEATS[bi]; if (!B.words.length) return;
  const capY = LY().cap;
  let wj = 0; for (let j = 0; j < B.words.length; j++) if (B.words[j].t0 <= T) wj = j;
  const ch = B.chunks.find((x) => wj >= x.a && wj <= x.b) || B.chunks[0];
  c.save(); let size = 84; c.font = `900 ${size}px ${FONT}`; c.textBaseline = 'alphabetic'; c.textAlign = 'left';
  let mw = 0; for (let i = ch.a; i <= ch.b; i++) mw = Math.max(mw, c.measureText(B.words[i].txt).width);
  if (mw > 640) { size = Math.floor(size * 640 / mw); c.font = `900 ${size}px ${FONT}`; }
  const sp = c.measureText(' ').width, items = [];
  for (let i = ch.a; i <= ch.b; i++) items.push({ i, w: B.words[i].txt, wd: c.measureText(B.words[i].txt).width });
  const lines = []; let cur = [], cw = 0;
  for (const it of items) { const add = (cur.length ? sp : 0) + it.wd; if (cw + add > 650 && cur.length) { lines.push({ it: cur, w: cw }); cur = [it]; cw = it.wd; } else { cur.push(it); cw += add; } }
  if (cur.length) lines.push({ it: cur, w: cw });
  const lh = size * 1.08, y0 = capY - ((lines.length - 1) * lh) / 2 + size * 0.34;
  const csc = 0.88 + 0.12 * easeBack(cl((T - B.words[ch.a].t0) / 0.16));
  c.translate(360, capY); c.scale(csc, csc); c.translate(-360, -capY);
  lines.forEach((ln, li) => {
    let x = 360 - ln.w / 2; const y = y0 + li * lh;
    ln.it.forEach((it) => {
      const active = it.i === wj, pop = active ? 1 + 0.16 * easeOut(cl((T - B.words[it.i].t0) / 0.1)) : 1;
      c.save(); const cx = x + it.wd / 2, cy = y - size * 0.33; c.translate(cx, cy); c.scale(pop, pop); c.translate(-cx, -cy);
      c.lineJoin = 'round'; c.lineWidth = size * 0.2; c.strokeStyle = '#000'; c.shadowColor = 'rgba(0,0,0,0.6)'; c.shadowBlur = 14; c.shadowOffsetY = 6; c.strokeText(it.w, x, y); c.shadowColor = 'transparent';
      c.fillStyle = active ? HI : '#FFFFFF'; c.fillText(it.w, x, y);
      c.restore(); x += it.wd + sp;
    });
  });
  c.restore();
}

// ---------- 3D robot (three.js) with 2D fallback ----------
const FACE = document.createElement('canvas'); FACE.width = 512; FACE.height = 320; const fc = FACE.getContext('2d');
function drawFace(mood, m, T, acc) {
  fc.fillStyle = '#0A0920'; fc.fillRect(0, 0, 512, 320);
  const g = fc.createRadialGradient(256, 160, 20, 256, 160, 300); g.addColorStop(0, 'rgba(46,40,120,0.6)'); g.addColorStop(1, 'rgba(10,9,32,0)'); fc.fillStyle = g; fc.fillRect(0, 0, 512, 320);
  const ph = (T + 0.4) % 3.1, blink = ph < 0.13 ? Math.sin(ph / 0.13 * Math.PI) : 0;
  fc.fillStyle = acc; fc.strokeStyle = acc; fc.lineCap = 'round'; fc.lineWidth = 16;
  const ex = [150, 362], ey = 135, bg = '#0A0920';
  const look = Math.sin(T * 0.8) * 6;
  ex.forEach((x, k) => {
    if (mood === 'excited') { fc.beginPath(); fc.arc(x, ey + 22, 40, Math.PI * 1.1, Math.PI * 1.9); fc.stroke(); }
    else if (mood === 'shock') { fc.beginPath(); fc.arc(x, ey, 46 * (1 - blink * 0.8), 0, TAU); fc.fill(); fc.fillStyle = bg; fc.beginPath(); fc.arc(x + look, ey, 13, 0, TAU); fc.fill(); fc.fillStyle = acc; }
    else if (mood === 'smug') { fc.beginPath(); fc.ellipse(x, ey, 36, 42 * (1 - blink * 0.9), 0, 0, TAU); fc.fill(); fc.fillStyle = bg; fc.fillRect(x - 44, ey - 46, 88, 46 * 0.95); fc.fillStyle = acc; fc.lineWidth = 12; fc.beginPath(); fc.moveTo(x - 40, ey - 4); fc.lineTo(x + 40, ey - 4); fc.stroke(); fc.lineWidth = 16; }
    else if (mood === 'think') { const r = k ? 30 : 38; fc.beginPath(); fc.ellipse(x, ey - 4, r * 0.9, r * 1.1 * (1 - blink * 0.9), 0, 0, TAU); fc.fill(); fc.fillStyle = bg; fc.beginPath(); fc.arc(x + 14, ey - 16, 9, 0, TAU); fc.fill(); fc.fillStyle = acc; }
    else { fc.beginPath(); fc.ellipse(x + look * 0.4, ey, 34, 44 * (1 - blink * 0.92), 0, 0, TAU); fc.fill(); }
  });
  fc.lineWidth = 12;
  const brow = (x1, y1, x2, y2) => { fc.beginPath(); fc.moveTo(x1, y1); fc.lineTo(x2, y2); fc.stroke(); };
  if (mood === 'excited') { brow(110, 58, 190, 52); brow(322, 52, 402, 58); }
  else if (mood === 'shock') { brow(104, 46, 192, 36); brow(320, 36, 408, 46); }
  else if (mood === 'smug') { brow(106, 70, 194, 52); brow(322, 38, 410, 46); }
  else if (mood === 'think') { brow(110, 66, 190, 66); brow(322, 38, 404, 30); }
  else if (m > 0.4) { brow(112, 62, 188, 58); brow(324, 58, 400, 62); }
  fc.lineWidth = 14; fc.fillStyle = acc; fc.strokeStyle = acc;
  const my = 240;
  if (m > 0.12) { const w = 44 + m * 34, h = 8 + m * 62; fc.beginPath(); fc.ellipse(256, my, w, h / 2, 0, 0, TAU); fc.fill(); if (m > 0.4) { fc.fillStyle = '#0A0920'; fc.beginPath(); fc.ellipse(256, my + h * 0.18, w * 0.5, h * 0.2, 0, 0, TAU); fc.fill(); } }
  else if (mood === 'excited') { fc.beginPath(); fc.arc(256, my - 24, 60, 0.15 * Math.PI, 0.85 * Math.PI); fc.stroke(); }
  else if (mood === 'smug') { fc.beginPath(); fc.moveTo(210, my + 6); fc.quadraticCurveTo(270, my + 30, 316, my - 14); fc.stroke(); }
  else if (mood === 'shock') { fc.beginPath(); fc.ellipse(256, my, 20, 26, 0, 0, TAU); fc.fill(); }
  else { fc.beginPath(); fc.moveTo(214, my + 4); fc.quadraticCurveTo(256, my + 18, 298, my + 4); fc.stroke(); }
  if (mood === 'excited' || mood === 'smug') { fc.fillStyle = 'rgba(255,110,150,0.28)'; [[84, 228], [428, 228]].forEach(([x, y]) => { fc.beginPath(); fc.ellipse(x, y, 30, 18, 0, 0, TAU); fc.fill(); }); }
  fc.fillStyle = 'rgba(0,0,0,0.13)'; for (let y = 0; y < 320; y += 4) fc.fillRect(0, y, 512, 1);
  fc.strokeStyle = '#2C2878'; fc.lineWidth = 14; fc.strokeRect(7, 7, 498, 306);
}
let R3 = null;
function initBot() {
  try {
    if (typeof THREE === 'undefined') throw new Error('three.js not loaded');
    const T3 = THREE;
    const rd = new T3.WebGLRenderer({ alpha: true, antialias: true, preserveDrawingBuffer: true });
    rd.setPixelRatio(1); rd.setSize(640, 640, false); rd.setClearColor(0x000000, 0); rd.outputEncoding = T3.sRGBEncoding;
    const scene = new T3.Scene(), cam = new T3.PerspectiveCamera(32, 1, 0.1, 50); cam.position.set(0, -0.25, 6); cam.lookAt(0, -0.25, 0);
    scene.add(new T3.AmbientLight(0xffffff, 0.62));
    const key = new T3.DirectionalLight(0xffffff, 0.95); key.position.set(2.5, 3, 4); scene.add(key);
    const rim = new T3.PointLight(0x35e0ff, 1.6, 12); rim.position.set(-3, 1.5, -2); scene.add(rim);
    const glow = new T3.PointLight(0xff8a2a, 1.4, 4); glow.position.set(0, -1.1, -0.4); scene.add(glow);
    const shell = new T3.MeshStandardMaterial({ color: 0xeef2ff, roughness: 0.28, metalness: 0.25 });
    const dark = new T3.MeshStandardMaterial({ color: 0x1a1740, roughness: 0.5, metalness: 0.6 });
    const accM = new T3.MeshStandardMaterial({ color: 0x35e0ff, emissive: 0x35e0ff, emissiveIntensity: 0.9, roughness: 0.4 });
    const mesh = (g, m, x = 0, y = 0, z = 0) => { const o = new T3.Mesh(g, m); o.position.set(x, y, z); return o; };
    const bot = new T3.Group(); scene.add(bot);
    const body = mesh(new T3.SphereGeometry(0.55, 32, 24), shell, 0, -0.45, 0); body.scale.set(1, 1.1, 0.9); bot.add(body);
    bot.add(mesh(new T3.BoxGeometry(0.42, 0.2, 0.06), dark, 0, -0.42, 0.49));
    bot.add(mesh(new T3.BoxGeometry(0.3, 0.05, 0.07), accM, 0, -0.42, 0.51));
    const head = new T3.Group(); head.position.set(0, 0.55, 0); bot.add(head);
    const skull = mesh(new T3.SphereGeometry(0.62, 40, 28), shell); skull.scale.set(1.15, 0.95, 1); head.add(skull);
    const tex = new T3.CanvasTexture(FACE); tex.encoding = T3.sRGBEncoding;
    const visor = mesh(new T3.SphereGeometry(0.632, 48, 32, Math.PI / 2 - 0.78, 1.56, Math.PI / 2 - 0.52, 1.04), new T3.MeshBasicMaterial({ map: tex }));
    visor.scale.set(1.15, 0.95, 1); head.add(visor);
    [-1, 1].forEach((s) => {
      const ear = mesh(new T3.CylinderGeometry(0.17, 0.17, 0.14, 24), dark, s * 0.74, 0, 0); ear.rotation.z = Math.PI / 2; head.add(ear);
      const ring = mesh(new T3.CylinderGeometry(0.1, 0.1, 0.16, 24), accM, s * 0.74, 0, 0); ring.rotation.z = Math.PI / 2; head.add(ring);
    });
    const ant = new T3.Group(); ant.position.set(0, 0.58, 0); head.add(ant);
    ant.add(mesh(new T3.CylinderGeometry(0.02, 0.02, 0.3, 8), dark, 0, 0.15, 0)); ant.add(mesh(new T3.SphereGeometry(0.07, 16, 12), accM, 0, 0.33, 0));
    const mkArm = (s) => {
      const sh = new T3.Group(); sh.position.set(s * 0.6, -0.2, 0); bot.add(sh);
      sh.add(mesh(new T3.SphereGeometry(0.1, 16, 12), dark)); sh.add(mesh(new T3.CylinderGeometry(0.075, 0.065, 0.38, 16), shell, 0, -0.19, 0));
      const el = new T3.Group(); el.position.set(0, -0.38, 0); sh.add(el);
      el.add(mesh(new T3.SphereGeometry(0.08, 16, 12), dark)); el.add(mesh(new T3.CylinderGeometry(0.065, 0.06, 0.34, 16), shell, 0, -0.17, 0));
      const hand = mesh(new T3.SphereGeometry(0.13, 20, 16), accM, 0, -0.4, 0); hand.scale.set(1, 0.9, 0.8); el.add(hand);
      el.add(mesh(new T3.SphereGeometry(0.06, 12, 10), accM, s * 0.1, -0.37, 0.07));
      return { sh, el };
    };
    const armR = mkArm(1), armL = mkArm(-1);
    bot.add(mesh(new T3.BoxGeometry(0.62, 0.8, 0.3), dark, 0, -0.35, -0.55)); bot.add(mesh(new T3.BoxGeometry(0.4, 0.05, 0.04), accM, 0, -0.1, -0.71));
    const flames = [];
    [-1, 1].forEach((s) => {
      bot.add(mesh(new T3.CylinderGeometry(0.1, 0.13, 0.18, 20), dark, s * 0.17, -0.82, -0.55));
      const g = new T3.Group(); g.position.set(s * 0.17, -0.91, -0.55); bot.add(g);
      const fm = (col, op) => new T3.MeshBasicMaterial({ color: col, transparent: true, opacity: op, blending: T3.AdditiveBlending, depthWrite: false, side: T3.DoubleSide });
      const outer = mesh(new T3.ConeGeometry(0.12, 0.75, 16, 1, true), fm(0xff6a1a, 0.85), 0, -0.375, 0); outer.rotation.x = Math.PI; g.add(outer);
      const inner = mesh(new T3.ConeGeometry(0.06, 0.5, 12, 1, true), fm(0xffe27a, 0.95), 0, -0.25, 0); inner.rotation.x = Math.PI; g.add(inner);
      flames.push(g);
    });
    const sparks = [];
    for (let i = 0; i < 18; i++) {
      const sm = new T3.MeshBasicMaterial({ color: 0xffc04a, transparent: true, blending: T3.AdditiveBlending, depthWrite: false });
      const sp = mesh(new T3.SphereGeometry(0.03, 6, 6), sm); bot.add(sp); sparks.push({ m: sp, s: i % 2 ? 1 : -1, ph: i / 18, ox: (((i * 37) % 10) / 10 - 0.5) * 0.1, oz: (((i * 13) % 7) / 7 - 0.5) * 0.1 });
    }
    R3 = { rd, scene, cam, bot, head, ant, armR, armL, flames, sparks, glow, rim, accM, tex, shell };
    window._webgl = true;
  } catch (e) { console.log('3D robot unavailable: ' + e); R3 = null; window._webgl = false; }
}
function poseFor(mood, t, m) {
  let R, L;
  if (mood === 'excited') { R = { z: 2.5 + 0.25 * Math.sin(t * 9), x: -0.1, e: -0.3 }; L = { z: -2.5 - 0.25 * Math.sin(t * 9 + 1), x: -0.1, e: -0.3 }; }
  else if (mood === 'shock') { R = { z: 1.25, x: -0.5, e: -0.7 }; L = { z: -1.25, x: -0.5, e: -0.7 }; }
  else if (mood === 'smug') { R = { z: 0.45 + 0.1 * Math.sin(t * 2), x: -0.25, e: -0.45 }; L = { z: -0.85, x: -0.1, e: -1.9 }; }
  else if (mood === 'think') { R = { z: 0.3, x: -1.3, e: -2.1 }; L = { z: -0.3, x: -0.3, e: -0.4 }; }
  else { R = { z: 0.7 + 0.45 * Math.sin(t * 3.1) + m * 0.4, x: -0.5 + 0.2 * Math.sin(t * 4), e: -0.8 - 0.4 * m }; L = { z: -0.35 - 0.2 * m, x: -0.15, e: -0.35 }; }
  return { R, L };
}
function mixPose(a, b, k) { const f = (p, q) => ({ z: lerp(p.z, q.z, k), x: lerp(p.x, q.x, k), e: lerp(p.e, q.e, k) }); return { R: f(a.R, b.R), L: f(a.L, b.L) }; }
function updateBot(T, bi, lt, m, tilt) {
  const r = R3, B = BEATS[bi], mood = B.mood, acc = ACC[bi % 4], col = new THREE.Color(acc);
  r.accM.color.copy(col); r.accM.emissive.copy(col); r.rim.color.copy(col);
  const cur = poseFor(mood, lt, m), prev = bi > 0 ? poseFor(BEATS[bi - 1].mood, lt + (TL.E[bi] - TL.E[bi - 1]), m) : cur;
  const p = mixPose(prev, cur, easeOut(cl(lt / 0.35)));
  r.armR.sh.rotation.set(p.R.x, 0, p.R.z); r.armR.el.rotation.set(p.R.e, 0, 0);
  r.armL.sh.rotation.set(p.L.x, 0, p.L.z); r.armL.el.rotation.set(p.L.e, 0, 0);
  r.bot.position.y = Math.sin(T * 2.2) * 0.07; r.bot.rotation.y = Math.sin(T * 0.9) * 0.28; r.bot.rotation.z = Math.sin(T * 0.7) * 0.05 + tilt;
  r.head.rotation.x = -m * 0.07 + Math.sin(T * 1.7) * 0.03; r.head.rotation.z = Math.sin(T * 1.1) * 0.05 + (mood === 'think' ? 0.12 : mood === 'smug' ? -0.08 : 0);
  r.ant.rotation.z = Math.sin(T * 3) * 0.12;
  const th = 0.8 + 0.2 * Math.sin(T * 41) + 0.12 * Math.sin(T * 27 + 1) + 0.1 * m;
  r.flames.forEach((f, i) => f.scale.set(1 + 0.1 * Math.sin(T * 33 + i), th * (1 + 0.1 * Math.sin(T * 19 + i)), 1));
  r.sparks.forEach((s) => { const u = (T * 1.6 + s.ph) % 1; s.m.position.set(s.s * 0.17 + s.ox * (1 + u * 3), -0.95 - u * 1.1, -0.55 + s.oz); s.m.scale.setScalar(1 - u * 0.7); s.m.material.opacity = 1 - u; });
  r.glow.intensity = 1.1 + 0.5 * Math.sin(T * 37);
  drawFace(mood, m, T, acc); r.tex.needsUpdate = true;
  r.rd.render(r.scene, r.cam);
}
function drawAvatar2D(c, T, bi, m) {
  const acc = ACC[bi % 4], bob = Math.sin(T * 2.1) * 3 + m * 4;
  blob(c, 360, 1010, 380, acc, 0.22);
  c.save(); c.translate(360, 1290); c.scale(0.8, 0.8); c.translate(-360, -1290);
  c.fillStyle = '#2C3080'; c.beginPath(); c.moveTo(60, 1300); c.bezierCurveTo(70, 1140, 210, 1085, 360, 1085); c.bezierCurveTo(510, 1085, 650, 1140, 660, 1300); c.closePath(); c.fill();
  c.save(); c.translate(360, 1060 + bob); c.translate(-360, -1060);
  c.fillStyle = '#EEF2FF'; c.beginPath(); c.ellipse(360, 915, 150, 140, 0, 0, TAU); c.fill();
  c.fillStyle = '#0A0920'; rr(c, 235, 840, 250, 150, 50); c.fill();
  c.fillStyle = acc; [310, 410].forEach((x) => { c.beginPath(); c.ellipse(x, 905, 16, 22, 0, 0, TAU); c.fill(); });
  const h = 6 + m * 40; c.beginPath(); c.ellipse(360, 960, 30 + m * 10, h / 2, 0, 0, TAU); c.fill();
  c.restore(); c.restore();
}
const TARG = [0, -110, 100, -60, 90, 0, -90];
function LY() { return LAYOUTS[IMGS.length ? LAYOUT_REQ : 'kinetic']; }
function drawBot(c, T, bi) {
  const lt = T - TL.E[bi], m = mouthAt(T);
  const tx = TARG[bi % 7], px = bi > 0 ? TARG[(bi - 1) % 7] : 0, mv = cl(lt / 0.7);
  const ox = lerp(px, tx, easeInOut(mv)) + Math.sin(T * 1.3) * 18, tilt = -(tx - px) * 0.0014 * Math.sin(Math.PI * mv);
  const Y_ = LY(), sc = (1 + 0.05 * Math.sin(T * 0.6)) * Y_.botS, oy = Math.sin(T * 1.8) * 10;
  if (R3) {
    updateBot(T, bi, lt, m, tilt);
    const s = 640 * sc; c.drawImage(R3.rd.domElement, 360 + ox * Y_.botX - s / 2, Y_.botY + oy - (s - 640 * Y_.botS) / 2, s, s);
  } else drawAvatar2D(c, T, bi, m);
}

// ---------- main render ----------
function beatAt(T) { let b = 0; for (let i = 0; i < TL.E.length; i++) if (TL.E[i] <= T) b = i; return b; }
function render(T) {
  if (!STORY || !TL || !BEATS.length) { ctx.fillStyle = '#0C0A1E'; ctx.fillRect(0, 0, CW, CH); return; }
  T = cl(T, 0, TL.total); const bi = beatAt(T), B = BEATS[bi], lt = T - TL.E[bi];
  const end = bi + 1 < BEATS.length ? TL.E[bi + 1] : TL.total, dur = Math.max(0.5, end - TL.E[bi]);
  drawBG(ctx, T, bi); drawTop(ctx, T);
  const L = IMGS.length ? LAYOUT_REQ : 'kinetic', Y_ = LAYOUTS[L];
  if (L === 'panel') drawPanel(ctx, T, bi, lt, dur); else if (L === 'full') drawFull(ctx, T, bi, lt, dur); else if (L === 'tv') drawTV(ctx, T, bi, lt, dur); else drawCards(ctx, T, bi);
  if (L !== 'kinetic') { if (bi === 0) drawHook(ctx, B.card.big, lt, ...Y_.hook); else if (B.own) drawBanner(ctx, B.card, lt, ACC[bi % 4], Y_.banner); }
  drawEmoji(ctx, B.emoji, lt, Y_.emoji[0], Y_.emoji[1]);
  drawBot(ctx, T, bi);
  drawCaptions(ctx, T, bi);
}
window.frameJPEG = (T) => { render(T); return cv.toDataURL('image/jpeg', 0.92).split(',')[1]; };

// ---------- boot + browser preview (?demo) ----------
(async function () {
  try { await Promise.all(['900 60px "Montserrat"', '800 60px "Montserrat"', '700 60px "Montserrat"'].map((f) => document.fonts.load(f, 'AaZz09$%'))); await document.fonts.ready; } catch (e) {}
  await new Promise((r) => setTimeout(r, 30));
  initBot();
  const playBtn = document.getElementById('play'), seek = document.getElementById('seek'), timeEl = document.getElementById('time');
  if (new URLSearchParams(location.search).has('demo')) {
    window.setStory({ label: 'RUMOR', headline: 'New 24 gig GPU leaks', source: 'Example Source', beats: [
      { say: 'Your next graphics card might get way cheaper.', mood: 'shock', emoji: '\uD83D\uDE2E', card: { type: 'headline', big: 'New 24GB GPU leaks' } },
      { say: 'A fresh leak shows a new twenty four gigabyte card.', mood: 'neutral', emoji: '\uD83D\uDC40', card: { type: 'text', big: '24GB card', small: 'leaked listing' } },
      { say: 'The listed price, nine ninety nine dollars.', mood: 'excited', emoji: '\uD83D\uDCB8', card: { type: 'stat', big: '$999', small: 'leaked price' } },
      { say: 'That is two hundred less than last year.', mood: 'smug', card: { type: 'vs', a: 'New', av: '$999', b: 'Last year', bv: '$1,199' } },
      { say: 'Still a rumor though. Would you buy it?', mood: 'think', emoji: '\uD83E\uDD14', card: { type: 'text', big: 'Not confirmed' } } ] });
    window.setVoice(BEATS.map((b) => b.words.length * 0.34));
  }
  let cur = 0, playing = false, tPrev = 0;
  function draw() { if (TL) { seek.max = TL.total; seek.value = cur; timeEl.textContent = cur.toFixed(1) + ' / ' + TL.total.toFixed(1); } render(cur); }
  function tick(now) { if (!playing) return; cur += (now - tPrev) / 1000; tPrev = now; if (TL && cur >= TL.total) cur = 0; draw(); requestAnimationFrame(tick); }
  playBtn.onclick = () => { playing = !playing; playBtn.textContent = playing ? 'Pause' : 'Play'; if (playing) { tPrev = performance.now(); requestAnimationFrame(tick); } };
  seek.oninput = () => { cur = parseFloat(seek.value); draw(); };
  draw();
  window._ready = true;
})();
</script>
</body>
</html>
'''

# ============================ MAIN ============================
def main():
    Path(HTML_FILE).write_text(HTML_SRC, encoding="utf-8")
    if not GEMINI_KEY: raise RuntimeError("GEMINI_API_KEY missing")
    if not DRY and not (FB_TOKEN and FB_PAGE_ID): raise RuntimeError("FB_PAGE_TOKEN or FB_PAGE_ID missing")
    hist = load_hist(); last = hist[-1] if hist else {}
    persona = PERSONA_PICK if PERSONA_PICK in PERSONAS else random.choice([k for k in PERSONAS if k != last.get("persona")] or list(PERSONAS))
    fmt = FORMAT_PICK if FORMAT_PICK in FORMATS else random.choice([k for k in FORMATS if k != last.get("format")] or list(FORMATS))
    print(f"Topic filter: {TOPIC} | Personality: {persona} | Format: {fmt}")
    p = PERSONAS[persona]
    CUR["kokoro"] = os.environ.get("KOKORO_VOICE") or p["kokoro"]; CUR["edge"] = os.environ.get("EDGE_VOICE") or p["edge"]
    cands = gather(hist, TOPIC_RE)
    if not cands and TOPIC_RE is not KW:
        print("No fresh stories for this topic, falling back to all topics."); cands = gather(hist, KW)
    story = chosen = img_urls = None
    for cand in cands[:8]:
        print(f"\nTrying: {cand['title']}")
        facts, urls = build_facts(cand)
        if len(facts) < 250: print("  not enough facts, skipping"); continue
        story = make_script(cand, facts, persona, fmt)
        if story: chosen, img_urls = cand, urls; break
    if not story: raise RuntimeError("No usable story found")
    story["layout"] = FORMATS[fmt]["layout"]; story["shell"] = p["shell"]
    print("\nScript:\n" + json.dumps(story, indent=2, ensure_ascii=False))
    mp4, used_img = render_video(story, img_urls)
    if DRY: print("Dry run: not posting."); return
    tags = " ".join(t if t.startswith("#") else "#" + t for t in story.get("hashtags", [])[:6])
    credit = f"Source: {chosen['src']}" + (f"\nImage: {chosen['src']}" if used_img else "")
    desc = f"{story['headline']}\n\n{story.get('caption', '')}\n\n{credit}\n\n{tags}".strip()
    fb_id = post_facebook(mp4, desc)
    hist.append({"uid": chosen["uid"], "title": chosen["title"], "url": chosen["url"], "source": chosen["src"], "persona": persona, "format": fmt,
                 "topic": TOPIC, "date": dt.datetime.utcnow().strftime("%Y-%m-%d"), "fb_id": fb_id})
    save_hist(hist); print("Saved to posted.json. Done.")

if __name__ == "__main__":
    main()

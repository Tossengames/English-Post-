#!/usr/bin/env python3
"""Pick a hot tech/gaming story -> write a short script -> voice -> render video -> schedule on Facebook."""
import os, sys, json, re, math, time, random, subprocess, base64, asyncio, hashlib, tempfile, glob
import html as htmllib, array, wave
import datetime as dt
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse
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
PUBLISH_HOURS_UTC = [int(x) for x in os.environ.get("PUBLISH_HOURS_UTC", "14,20").split(",")]
DRY = os.environ.get("DRY_RUN", "false").lower() == "true"
PUBLISH_NOW = os.environ.get("PUBLISH_NOW", "false").lower() == "true"

KOKORO_DIR = Path.home() / ".cache/kokoro"
KOKORO_VOICE = os.environ.get("KOKORO_VOICE", "am_michael")
EDGE_VOICE = os.environ.get("EDGE_VOICE", "en-US-AndrewNeural")
EDGE_RATE = os.environ.get("EDGE_RATE", "+6%")
PIPER_BIN = str(Path.home() / ".cache/piper/piper")
PIPER_VOICE = str(Path.home() / ".cache/piper/en_US-jenny_dioco-medium.onnx")
MUSIC_EXT = ["mp3", "wav", "m4a", "aac", "ogg", "flac", "opus"]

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

def gather(hist):
    print("Fetching sources...")
    items = []
    for n, u in FEEDS: items += fetch_rss(n, u)
    items += fetch_hn(); items += fetch_reddit()
    now = time.time(); seen = set(); cands = []
    for it in items:
        uid = hashlib.md5(it["url"].split("?")[0].encode()).hexdigest()[:16]
        if uid in seen: continue
        seen.add(uid); it["uid"] = uid
        if not KW.search(it["title"] + " " + it["summary"][:300]): continue
        age = (now - it["ts"]) / 3600 if it["ts"] else 12
        if age > 48 or age < -1: continue
        it["tok"] = tokens(it["title"]); it["age"] = max(0, age)
        if is_dupe(it, hist): continue
        cands.append(it)
    for it in cands:
        others = {o["src"] for o in cands if o is not it and o["src"] != it["src"] and len(it["tok"] & o["tok"]) >= 3}
        it["score"] = (0.5 * max(0, 1 - it["age"] / 36) + 0.9 * it["pop"] + 0.35 * min(len(others), 3)
                       + (0.25 if KW.search(it["title"]) else 0) + random.random() * 0.05)
    cands.sort(key=lambda x: -x["score"])
    print(f"{len(cands)} candidates. Top 5:")
    for c in cands[:5]: print(f"  {c['score']:.2f} | {c['src']} | {c['title'][:80]}")
    return cands

def fetch_article(url):
    try:
        r = requests.get(url, headers=UA, timeout=15)
        if r.status_code != 200 or "html" not in r.headers.get("content-type", ""): return ""
        t = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header|form|aside)[^>]*>.*?</\1>", " ", r.text)
        paras = [clean(p) for p in re.findall(r"(?is)<p[^>]*>(.*?)</p>", t)]
        return " ".join(p for p in paras if len(p) > 60)[:3500]
    except Exception: return ""

def build_facts(c):
    parts = [f"Headline: {c['title']}", f"Source: {c['src']}"]
    if c["summary"]: parts.append("Summary: " + c["summary"][:800])
    art = fetch_article(c["url"])
    if art: parts.append("Article text: " + art)
    return "\n".join(parts)

# ============================ SCRIPT WRITING ============================
PERSONA = """You write the voiceover for a fast tech and gaming news Shorts channel. One narrator, always the same character:
- A sharp, dry-witted PC builder and gamer who already read every release note, so the viewer does not have to.
- Talks like a friend texting you the one thing you need to know. Plain words, contractions, short punchy sentences, mild deadpan.
- Always gives exact figures (price, specs, dates, percentages) when the source has them. Says plainly when something is a rumor.
- Has opinions about value ("that price is steep") but stays fair. Never insults people or companies."""

RULES = """HARD RULES:
1. The first spoken words are the news itself: the main subject plus the main fact. No greeting, no intro, no "so", no "breaking", no "today".
2. Use ONLY facts found in SOURCE MATERIAL. Never invent numbers, dates, prices, names or quotes. If it is unconfirmed, say so ("reportedly", "rumor", "not confirmed") and set label to RUMOR or LEAK.
3. Write for the ear: short sentences, say "percent" not "%", spell out anything awkward to read aloud. Do not copy sentences from the source.
4. 3 to 5 beats. Each beat is 8 to 18 spoken words. Total 40 to 65 spoken words.
5. At most ONE short dry quip in the whole script. No hype words (insane, crazy, mind-blowing, game-changer, revolutionary), no emoji, no hashtags in "say".
6. Never mention AI-written content, scripts, automation, this channel, subscribing, following, or liking.
7. The last beat is the so-what for the viewer (price, date, what to do, or what it means). Do not end with a question.
8. Card rules: beat 1 card is type "headline" and big = the on-screen headline (max 9 words, same news as the first spoken line).
   Later beats use "stat" (big = one figure from the source like "$599" or "32GB", small = what it is), "vs" (a/av = first name/value, b/bv = second name/value, only if both values are in the source), or "text" (big = max 4 words, small = short detail). Vary the card types."""

SCHEMA = """Return ONLY JSON:
{"label":"NEWS|RUMOR|LEAK|OFFICIAL|DEAL","headline":"...","beats":[{"say":"...","card":{"type":"headline|stat|text|vs","big":"","small":"","a":"","av":"","b":"","bv":""}}],
"caption":"1-2 sentence Facebook caption, plain, no emoji","hashtags":["#tag","#tag","#tag","#tag","#tag"]}"""

BAD_START = re.compile(r"^(hey|hi|hello|so|ok|okay|yo|welcome|breaking|guys|today|alright|listen|well)\b", re.I)
BAD_ANY = re.compile(r"\b(as an ai|language model|this video|this channel|subscribe|follow (us|me|for)|like and share|smash|let that sink in|"
                     r"game[- ]changer|you won'?t believe|insane|mind[- ]blowing|revolutionary)\b", re.I)

def ask_gemini(prompt):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_KEY}"
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.8, "topP": 0.95, "maxOutputTokens": 4096, "responseMimeType": "application/json",
                                 "thinkingConfig": {"thinkingBudget": 0}}}
    try:
        r = requests.post(url, json=body, timeout=90); r.raise_for_status()
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as e:
        print(f"  Gemini error: {e}"); return None

def validate(s):
    try:
        beats = s["beats"]
        if not 3 <= len(beats) <= 6: return "need 3 to 5 beats"
        words = sum(len(b["say"].split()) for b in beats)
        if not 30 <= words <= 80: return f"spoken words must be 40 to 65 (got {words})"
        if BAD_START.search(beats[0]["say"].strip()): return "first beat starts with a greeting or filler"
        if any(BAD_ANY.search(b["say"]) for b in beats): return "contains a banned phrase or hype word"
        if beats[0]["card"].get("type") != "headline": return "beat 1 card must be headline"
        if not s.get("headline") or len(s["headline"].split()) > 11: return "headline missing or too long"
        return None
    except Exception as e: return f"bad structure: {e}"

def make_script(cand, facts):
    feedback = ""
    for attempt in range(3):
        prompt = f"{PERSONA}\n\n{RULES}\n\n{SCHEMA}\n\nSOURCE MATERIAL:\n{facts}\n{feedback}"
        raw = ask_gemini(prompt)
        if not raw: continue
        try: s = json.loads(re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M).strip())
        except Exception: feedback = "\nYour last answer was not valid JSON. Return only the JSON object."; continue
        err = validate(s)
        if err: print(f"  script rejected: {err}"); feedback = f"\nYour last answer was rejected: {err}. Fix it."; continue
        s["source"] = cand["src"]; return s
    return None

# ============================ VOICE ============================
def clean_tts(t):
    t = t.replace("\u2014", ", ").replace("\u2013", ", ").replace("%", " percent").replace("&", " and ")
    t = t.replace("*", "").replace("#", "").replace("_", "")
    return re.sub(r"\s+", " ", t).strip()

def run(cmd): return subprocess.run(cmd, capture_output=True)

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
        samples, sr = _kokoro.create(text, voice=KOKORO_VOICE, speed=1.05, lang="en-us")
        sf.write(out, samples, sr)
        return Path(out).exists() and Path(out).stat().st_size > 100
    except Exception as e:
        print(f"  Kokoro error: {e}"); _kokoro = False; return False

async def _edge(text, mp3):
    import edge_tts
    await edge_tts.Communicate(text, EDGE_VOICE, rate=EDGE_RATE).save(mp3)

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

ENGINES = [("Kokoro", kokoro_speak), ("Edge", edge_speak), ("Piper", piper_speak)]

def norm_wav(src, dst):  # 24 kHz mono, leading/trailing silence trimmed so captions line up
    af = ("silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.02,areverse,"
          "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.02,areverse")
    r = run(["ffmpeg", "-y", "-i", src, "-af", af, "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", dst])
    return r.returncode == 0 and Path(dst).exists() and Path(dst).stat().st_size > 400

def duration_of(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p], capture_output=True, text=True)
    try: return float(r.stdout.strip())
    except Exception: return 0.0

def synth_all(lines, tmp):
    """One engine for the whole video so the voice stays consistent. If it fails on any line, try the next engine."""
    for name, fn in ENGINES:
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
def render_video(story):
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    opts = Options()
    for a in ["--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--window-size=1280,900",
              "--force-device-scale-factor=1", "--autoplay-policy=no-user-gesture-required", "--disable-background-timer-throttling",
              "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows", "--no-first-run", "--allow-file-access-from-files"]:
        opts.add_argument(a)
    driver = webdriver.Chrome(options=opts); driver.set_script_timeout(600)
    driver.get("file://" + os.path.abspath(HTML_FILE))
    for _ in range(120):
        if driver.execute_script("return window._ready === true;"): break
        time.sleep(1)
    else:
        driver.quit(); raise RuntimeError("Page never became ready")
    try:
        page = {"label": story["label"], "headline": story["headline"], "source": story["source"], "beats": story["beats"]}
        lines = driver.execute_script("return window.setStory(arguments[0]).lines;", page)
        with tempfile.TemporaryDirectory() as tmp:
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
            print("Rendering sound effects...")
            b64a = driver.execute_async_script("var done=arguments[arguments.length-1]; window.renderAudioBase64().then(done).catch(function(){done(null);});")
            sfx = str(OUT_DIR / "sfx.raw")
            if b64a: open(sfx, "wb").write(base64.b64decode(b64a))
            else: run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{total:.3f}", "-f", "s16le", sfx])
            music = pick_music(); print("Music:", music)
            cmd = ["ffmpeg", "-y", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "mjpeg", "-i", "-", "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", sfx,
                   "-i", voice_wav]
            mi = None
            if music:
                d = duration_of(music); ss = random.uniform(0, max(0, d - total - 2)) if d > total + 4 else 0
                cmd += ["-stream_loop", "-1", "-ss", f"{ss:.2f}", "-t", f"{total:.3f}", "-i", music]; mi = 3
            af = [f"[1:a]volume=0.7,apad=whole_dur={total:.3f}[sfx]",
                  f"[2:a]aresample=48000,aformat=channel_layouts=stereo,apad=whole_dur={total:.3f}[voice]"]
            mix = ["[sfx]", "[voice]"]
            if mi:
                af.append(f"[{mi}:a]aresample=48000,aformat=channel_layouts=stereo,volume=0.10,afade=t=in:st=0:d=1,afade=t=out:st={max(0, total - 1.2):.2f}:d=1.2,apad=whole_dur={total:.3f}[music]"); mix.append("[music]")
            af.append("".join(mix) + f"amix=inputs={len(mix)}:duration=longest:dropout_transition=0,volume={len(mix)},alimiter=limit=0.95[a]")
            vf = "[0:v]scale=1080:1920:flags=lanczos,format=yuv420p[v]"
            mp4 = str(OUT_DIR / "reel.mp4")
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
    for j in ["sfx.raw"]:
        try: os.remove(OUT_DIR / j)
        except Exception: pass
    if proc.returncode != 0 or not os.path.exists(mp4) or os.path.getsize(mp4) < 10000:
        print(open(OUT_DIR / "ffmpeg.log", errors="ignore").read()[-1500:]); raise RuntimeError("Encoding failed")
    print(f"Video: {os.path.getsize(mp4)/1024/1024:.1f} MB, {total:.1f}s")
    return mp4

# ============================ PUBLISH ============================
def pick_publish_ts():
    """Return a unix time to schedule at (exact on-time publishing), or None to publish immediately."""
    if PUBLISH_NOW: return None
    now = dt.datetime.now(dt.timezone.utc); slots = []
    for d in (0, 1):
        day = (now + dt.timedelta(days=d)).date()
        for h in PUBLISH_HOURS_UTC: slots.append(dt.datetime.combine(day, dt.time(h, 0), tzinfo=dt.timezone.utc))
    for s in sorted(slots):
        delta = (s - now).total_seconds()
        if 12 * 60 <= delta <= 100 * 60: return int(s.timestamp())   # Facebook needs at least 10 minutes lead time
    return None

def post_facebook(mp4, desc, ts):
    data = {"description": desc, "access_token": FB_TOKEN}
    if ts: data.update({"published": "false", "scheduled_publish_time": str(ts)})
    with open(mp4, "rb") as f:
        r = requests.post(f"https://graph-video.facebook.com/{FB_VER}/{FB_PAGE_ID}/videos", data=data, files={"source": ("reel.mp4", f, "video/mp4")}, timeout=900)
    print("Facebook response:", r.status_code, r.text[:300])
    if r.status_code != 200: raise RuntimeError(f"Post failed: {r.text}")
    return r.json().get("id")

# ============================ MAIN ============================
def main():
    if not GEMINI_KEY: raise RuntimeError("GEMINI_API_KEY missing")
    if not DRY and not (FB_TOKEN and FB_PAGE_ID): raise RuntimeError("FB_PAGE_TOKEN or FB_PAGE_ID missing")
    hist = load_hist()
    story = chosen = None
    for cand in gather(hist)[:8]:
        print(f"\nTrying: {cand['title']}")
        facts = build_facts(cand)
        if len(facts) < 250: print("  not enough facts, skipping"); continue
        story = make_script(cand, facts)
        if story: chosen = cand; break
    if not story: raise RuntimeError("No usable story found")
    print("\nScript:\n" + json.dumps(story, indent=2, ensure_ascii=False))
    mp4 = render_video(story)
    if DRY: print("Dry run: not posting."); return
    ts = pick_publish_ts()
    print("Scheduling for", dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat() if ts else "immediate publish")
    tags = " ".join(t if t.startswith("#") else "#" + t for t in story.get("hashtags", [])[:6])
    desc = f"{story['headline']}\n\n{story.get('caption', '')}\n\nSource: {chosen['src']}\n\n{tags}".strip()
    fb_id = post_facebook(mp4, desc, ts)
    hist.append({"uid": chosen["uid"], "title": chosen["title"], "url": chosen["url"], "source": chosen["src"],
                 "date": dt.datetime.utcnow().strftime("%Y-%m-%d"), "fb_id": fb_id, "publish_ts": ts})
    save_hist(hist); print("Saved to posted.json. Done.")

if __name__ == "__main__":
    main()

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
            af = [f"[1:a]volume=0.3,apad=whole_dur={total:.3f}[sfx]",
                  f"[2:a]aresample=48000,aformat=channel_layouts=stereo,apad=whole_dur={total:.3f}[voice]"]
            mix = ["[sfx]", "[voice]"]
            if mi:
                af.append(f"[{mi}:a]aresample=48000,aformat=channel_layouts=stereo,volume=0.05,afade=t=in:st=0:d=1,afade=t=out:st={max(0, total - 1.2):.2f}:d=1.2,apad=whole_dur={total:.3f}[music]"); mix.append("[music]")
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

# ============================ EMBEDDED RENDERER PAGE ============================
HTML_SRC = r'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tech and Gaming Shorts renderer</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,700;12..96,800&display=block">
<style>
  html,body{margin:0;height:100%;background:#0a0818;color:#ece9ff;font:14px system-ui,sans-serif}
  #app{display:flex;flex-direction:column;height:100%}
  canvas{flex:1;min-height:0;width:100%;object-fit:contain;background:#0a0818}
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
//  Python calls: setStory -> setVoice -> setEnv -> frameJPEG / renderAudioBase64
//  Preview in a browser with:  news.html?demo
// =====================================================================
const CW = 720, CH = 1280, FPS = 24;
const cl = (v, a = 0, b = 1) => Math.max(a, Math.min(b, v));
const lerp = (a, b, t) => a + (b - a) * t;
const easeOut = (t) => 1 - Math.pow(1 - t, 3);
const easeBack = (t) => { const c = 1.70158; return 1 + (c + 1) * Math.pow(t - 1, 3) + c * Math.pow(t - 1, 2); };
const hexA = (h, a) => { const n = parseInt(h.slice(1), 16); return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`; };
const FONT = '"Bricolage Grotesque", "Arial Black", Impact, sans-serif';
const ACC = ['#35E0FF', '#9B7BFF', '#FFC93C', '#FF6B57'];
const LABELS = { NEWS: '#9B7BFF', RUMOR: '#FFC93C', LEAK: '#FF6B57', OFFICIAL: '#35E0FF', DEAL: '#4ADE80' };
const LEAD = 0.15, GAP = 0.12, TAIL = 0.7;
const CAP_Y = 735;

let STORY = null, BEATS = [], TL = null, ENV = null, DURS = [];
const cv = document.getElementById('c');
const ctx = cv.getContext('2d');

function rr(c, x, y, w, h, r) { c.beginPath(); c.roundRect(x, y, w, h, r); }

// ---------- story setup ----------
const CARD_TYPES = ['headline', 'stat', 'text', 'vs'];
function normCard(c) {
  if (!c) return null;
  let type = CARD_TYPES.includes(c.type) ? c.type : 'text';
  const big = String(c.big || '').trim();
  const o = { type, big, small: String(c.small || '').trim(), a: String(c.a || ''), av: String(c.av || ''), b: String(c.b || ''), bv: String(c.bv || '') };
  if (type === 'vs' && !(o.a && o.av && o.b && o.bv)) o.type = type = 'text';
  if (type !== 'vs' && !big) return null;
  return o;
}
function makeChunks(words) {
  const ch = []; let a = 0, len = 0;
  for (let j = 0; j < words.length; j++) {
    len += words[j].txt.length + 1;
    const end = /[.,!?;:]$/.test(words[j].raw) || (j - a + 1) >= 3 || len > 20;
    if (end || j === words.length - 1) { ch.push({ a, b: j }); a = j + 1; len = 0; }
  }
  return ch;
}
window.setStory = function (s) {
  const label = String(s.label || 'NEWS').toUpperCase();
  STORY = { label: LABELS[label] ? label : 'NEWS', headline: String(s.headline || ''), source: String(s.source || '').slice(0, 26) };
  let prev = null;
  BEATS = (s.beats || []).map((b, i) => {
    const say = String(b.say || '').trim();
    let card = i === 0 ? { type: 'headline', big: STORY.headline, small: '', a: '', av: '', b: '', bv: '' } : normCard(b.card);
    if (!card) card = prev;
    prev = card;
    const words = say.split(/\s+/).filter(Boolean).map((r) => ({
      raw: r, txt: r.replace(/^["\u201C'\u2018]+|["\u201D\u2019']+$/g, '').replace(/[.,;:]+$/, '').toUpperCase(), t0: 0, t1: 0 }));
    return { say, card, words, chunks: makeChunks(words) };
  });
  return { lines: BEATS.map((b) => b.say) };
};
window.setVoice = function (durs) {
  DURS = BEATS.map((b, i) => (durs[i] > 0 ? durs[i] : Math.max(1.2, b.words.length * 0.34)));
  const starts = [], E = []; let t = LEAD;
  BEATS.forEach((b, i) => {
    starts.push(t); E.push(i === 0 ? 0 : t - GAP / 2);
    const wt = b.words.map((w) => w.txt.length + 1 + (/[.,!?;:]$/.test(w.raw) ? 2.5 : 0));
    const sum = wt.reduce((x, y) => x + y, 0) || 1; let acc = 0;
    b.words.forEach((w, j) => { w.t0 = t + DURS[i] * acc / sum; acc += wt[j]; w.t1 = t + DURS[i] * acc / sum; });
    t += DURS[i] + GAP;
  });
  TL = { E, starts, total: t - GAP + TAIL };
  return { starts, total: TL.total };
};
window.setEnv = function (arr) { ENV = arr && arr.length ? arr : null; };
Object.defineProperty(window, 'DURATION', { get: () => (TL ? TL.total : 0) });

// ---------- drawing helpers ----------
function wrapText(c, text, maxW) {
  const words = text.split(/\s+/), lines = []; let cur = '';
  for (const w of words) { const t = cur ? cur + ' ' + w : w; if (c.measureText(t).width > maxW && cur) { lines.push(cur); cur = w; } else cur = t; }
  if (cur) lines.push(cur);
  return lines;
}
function fitWrap(c, text, maxW, maxH, start, min, lh = 1.08, weight = 800) {
  let s = start;
  for (;;) { c.font = `${weight} ${s}px ${FONT}`; const L = wrapText(c, text, maxW); if (L.length * s * lh <= maxH || s <= min) return { size: s, lines: L, lh }; s -= 4; }
}
function fit1(c, text, maxW, start, min, weight = 800) {
  let s = start;
  for (;;) { c.font = `${weight} ${s}px ${FONT}`; if (c.measureText(text).width <= maxW || s <= min) return s; s -= 4; }
}
function blob(c, x, y, r, col, a) {
  if (a <= 0.001) return;
  const g = c.createRadialGradient(x, y, 0, x, y, r);
  g.addColorStop(0, hexA(col, a)); g.addColorStop(1, hexA(col, 0));
  c.fillStyle = g; c.fillRect(x - r, y - r, r * 2, r * 2);
}
function countUp(big, lt) {
  const m = /^([^0-9-]*)(-?[\d,]*\.?\d+)(.*)$/.exec(big);
  if (!m) return big;
  const num = parseFloat(m[2].replace(/,/g, '')), dec = (m[2].split('.')[1] || '').length, k = easeOut(cl(lt / 0.9));
  const v = num * k;
  const s = dec ? v.toFixed(dec) : (m[2].includes(',') ? Math.round(v).toLocaleString('en-US') : String(Math.round(v)));
  return m[1] + s + m[3];
}

// ---------- background ----------
function drawBG(c, T, bi) {
  const a = ACC[bi % 4], prev = ACC[(bi + 3) % 4];
  const lt = T - TL.E[bi], k = easeOut(cl(lt / 0.5));
  c.fillStyle = '#0C0A1E'; c.fillRect(0, 0, CW, CH);
  const x1 = 140 + Math.sin(T * 0.5) * 90, y1 = 300 + Math.cos(T * 0.4) * 70;
  blob(c, x1, y1, 430, a, 0.22 * k); blob(c, x1, y1, 430, prev, 0.22 * (1 - k));
  blob(c, 600 + Math.cos(T * 0.45) * 80, 780 + Math.sin(T * 0.35) * 90, 470, ACC[(bi + 1) % 4], 0.14);
  blob(c, 360, 1200, 400, '#9B7BFF', 0.2);
  c.save(); c.strokeStyle = 'rgba(255,255,255,0.045)'; c.lineWidth = 2;
  const off = (T * 12) % 60;
  for (let x = 0; x <= CW; x += 60) { c.beginPath(); c.moveTo(x, 0); c.lineTo(x, CH); c.stroke(); }
  for (let y = -60; y <= CH; y += 60) { c.beginPath(); c.moveTo(0, y + off); c.lineTo(CW, y + off); c.stroke(); }
  c.restore();
}

// ---------- top bar ----------
function drawTop(c, T) {
  c.save(); c.textBaseline = 'alphabetic';
  c.font = `800 30px ${FONT}`; const lw = c.measureText(STORY.label).width + 44;
  c.fillStyle = LABELS[STORY.label]; rr(c, 36, 62, lw, 54, 27); c.fill();
  c.fillStyle = '#120E2B'; c.textAlign = 'left'; c.fillText(STORY.label, 58, 99);
  if (STORY.source) { c.font = `700 28px ${FONT}`; c.textAlign = 'right'; c.fillStyle = 'rgba(236,233,255,0.75)'; c.fillText('via ' + STORY.source, CW - 36, 99); }
  c.fillStyle = ACC[2]; c.fillRect(0, 0, CW * cl(T / TL.total), 8);
  c.restore();
}

// ---------- cards ----------
function drawCard(c, card, lt, acc, alpha, dy, sc) {
  c.save(); c.translate(360, 385 + dy); c.scale(sc, sc); c.globalAlpha = alpha;
  c.shadowColor = hexA(acc, 0.55); c.shadowBlur = 36; c.fillStyle = 'rgba(16,12,40,0.84)'; rr(c, -320, -235, 640, 470, 38); c.fill();
  c.shadowBlur = 0; c.lineWidth = 4; c.strokeStyle = hexA(acc, 0.9); rr(c, -320, -235, 640, 470, 38); c.stroke();
  c.textAlign = 'center'; c.textBaseline = 'alphabetic';
  if (card.type === 'headline') {
    const f = fitWrap(c, card.big, 560, 380, 104, 48, 1.06); c.font = `800 ${f.size}px ${FONT}`;
    const th = f.lines.length * f.size * f.lh, y0 = -th / 2 + f.size * 0.85 - 12;
    c.fillStyle = '#fff'; f.lines.forEach((l, i) => c.fillText(l, 0, y0 + i * f.size * f.lh));
    const bw = 280 * easeOut(cl(lt / 0.6)); c.fillStyle = acc; c.fillRect(-bw / 2, y0 + (f.lines.length - 1) * f.size * f.lh + 26, bw, 10);
  } else if (card.type === 'stat') {
    const s = fit1(c, card.big, 580, 210, 70); c.font = `800 ${s}px ${FONT}`; c.fillStyle = acc;
    c.fillText(countUp(card.big, lt), 0, card.small ? 10 : s * 0.35);
    if (card.small) { const f = fitWrap(c, card.small, 540, 130, 46, 30, 1.12, 700); c.font = `700 ${f.size}px ${FONT}`; c.fillStyle = 'rgba(255,255,255,0.9)'; f.lines.forEach((l, i) => c.fillText(l, 0, 85 + i * f.size * f.lh)); }
  } else if (card.type === 'text') {
    const hasS = !!card.small, f = fitWrap(c, card.big, 570, hasS ? 240 : 360, 118, 50, 1.06);
    c.font = `800 ${f.size}px ${FONT}`; const th = f.lines.length * f.size * f.lh, y0 = (hasS ? -40 : 0) - th / 2 + f.size * 0.85;
    c.fillStyle = '#fff'; f.lines.forEach((l, i) => c.fillText(l, 0, y0 + i * f.size * f.lh));
    if (hasS) { const g = fitWrap(c, card.small, 540, 110, 46, 30, 1.1, 700); c.font = `700 ${g.size}px ${FONT}`; c.fillStyle = acc; const sy = Math.min(185, y0 + (f.lines.length - 1) * f.size * f.lh + 70); g.lines.forEach((l, i) => c.fillText(l, 0, sy + i * g.size * g.lh)); }
  } else if (card.type === 'vs') {
    c.font = `700 38px ${FONT}`; c.fillStyle = 'rgba(255,255,255,0.7)'; c.fillText(card.a, 0, -155);
    let s = fit1(c, card.av, 560, 110, 50); c.font = `800 ${s}px ${FONT}`; c.fillStyle = '#fff'; c.fillText(card.av, 0, -70);
    c.fillStyle = acc; c.beginPath(); c.arc(0, 0, 30, 0, Math.PI * 2); c.fill(); c.fillStyle = '#120E2B'; c.font = `800 28px ${FONT}`; c.fillText('VS', 0, 10);
    c.font = `700 38px ${FONT}`; c.fillStyle = 'rgba(255,255,255,0.7)'; c.fillText(card.b, 0, 100);
    s = fit1(c, card.bv, 560, 110, 50); c.font = `800 ${s}px ${FONT}`; c.fillStyle = '#fff'; c.fillText(card.bv, 0, 195);
  }
  c.restore();
}
function drawCards(c, T, bi) {
  const B = BEATS[bi], lt = T - TL.E[bi], end = bi + 1 < BEATS.length ? TL.E[bi + 1] : TL.total, dur = Math.max(0.5, end - TL.E[bi]);
  const acc = ACC[bi % 4], p = cl(lt / 0.4);
  const same = bi > 0 && BEATS[bi - 1].card === B.card;
  if (bi > 0 && !same && lt < 0.25) { const q = lt / 0.25; drawCard(c, BEATS[bi - 1].card, 9, ACC[(bi + 3) % 4], 1 - q, -q * 70, 1); }
  if (same) { drawCard(c, B.card, lt + 5, acc, 1, 0, 1 + 0.03 * cl(lt / dur)); return; }
  drawCard(c, B.card, lt, acc, cl(lt / 0.2), (1 - easeOut(p)) * 60, (0.85 + 0.15 * easeBack(p)) * (1 + 0.03 * cl(lt / dur)));
}

// ---------- karaoke captions ----------
function drawCaptions(c, T, bi) {
  const B = BEATS[bi]; if (!B.words.length) return;
  let wj = 0; for (let j = 0; j < B.words.length; j++) if (B.words[j].t0 <= T) wj = j;
  const ch = B.chunks.find((x) => wj >= x.a && wj <= x.b) || B.chunks[0];
  const size = 90; c.save(); c.font = `800 ${size}px ${FONT}`; c.textBaseline = 'alphabetic'; c.textAlign = 'left';
  const sp = c.measureText(' ').width, items = [];
  for (let i = ch.a; i <= ch.b; i++) items.push({ i, w: B.words[i].txt, wd: c.measureText(B.words[i].txt).width });
  const lines = []; let cur = [], cw = 0;
  for (const it of items) { const add = (cur.length ? sp : 0) + it.wd; if (cw + add > 650 && cur.length) { lines.push({ it: cur, w: cw }); cur = [it]; cw = it.wd; } else { cur.push(it); cw += add; } }
  if (cur.length) lines.push({ it: cur, w: cw });
  const lh = size * 1.06, y0 = CAP_Y - ((lines.length - 1) * lh) / 2 + size * 0.34;
  const csc = 0.9 + 0.1 * easeBack(cl((T - B.words[ch.a].t0) / 0.18));
  c.translate(360, CAP_Y); c.scale(csc, csc); c.translate(-360, -CAP_Y);
  lines.forEach((ln, li) => {
    let x = 360 - ln.w / 2; const y = y0 + li * lh;
    ln.it.forEach((it) => {
      const active = it.i === wj, done = it.i < wj;
      const pop = active ? 1 + 0.14 * easeOut(cl((T - B.words[it.i].t0) / 0.12)) : 1;
      c.save(); const cx = x + it.wd / 2, cy = y - size * 0.3; c.translate(cx, cy); c.scale(pop, pop); c.translate(-cx, -cy);
      c.lineJoin = 'round'; c.lineWidth = size * 0.17; c.strokeStyle = '#0C0A1E'; c.strokeText(it.w, x, y);
      c.fillStyle = active ? '#FFC93C' : done ? '#FFFFFF' : 'rgba(255,255,255,0.62)'; c.fillText(it.w, x, y);
      c.restore(); x += it.wd + sp;
    });
  });
  c.restore();
}

// ---------- avatar ----------
function mouthAt(T) {
  if (ENV) {
    const i = Math.round(T * FPS), g = (k) => ENV[Math.min(ENV.length - 1, Math.max(0, k))] || 0;
    return cl(((g(i - 1) + 2 * g(i) + g(i + 1)) / 4 - 0.1) / 0.8);
  }
  for (let i = 0; i < BEATS.length; i++) if (TL && T >= TL.starts[i] && T <= TL.starts[i] + DURS[i]) return 0.15 + 0.6 * Math.abs(Math.sin(T * 13)) * Math.abs(Math.sin(T * 5.3));
  return 0;
}
function drawAvatar(c, T, bi) {
  const m = mouthAt(T), acc = ACC[bi % 4], lt = T - TL.E[bi];
  const bob = Math.sin(T * 2.1) * 3 + m * 4, tilt = Math.sin(T * 1.3) * 0.025 + Math.sin(T * 9) * m * 0.012;
  const ph = (T + 0.7) % 3.4, blink = ph < 0.14 ? Math.sin((ph / 0.14) * Math.PI) : 0;
  const eb = cl(1 - lt / 0.5) * 0.8 + m * 0.35, look = Math.sin(T * 0.7) * 4;
  blob(c, 360, 1010, 380, acc, 0.22);
  c.save(); c.translate(360, 1290); c.scale(0.8, 0.8); c.translate(-360, -1290);
  // body
  c.save(); c.translate(360, 1290); c.scale(1, 1 + Math.sin(T * 1.6) * 0.006); c.translate(-360, -1290);
  let g = c.createLinearGradient(0, 1085, 0, 1290); g.addColorStop(0, '#3A3F8F'); g.addColorStop(1, '#232662');
  c.fillStyle = g; c.beginPath(); c.moveTo(60, 1300); c.bezierCurveTo(70, 1140, 210, 1085, 360, 1085); c.bezierCurveTo(510, 1085, 650, 1140, 660, 1300); c.closePath(); c.fill();
  c.fillStyle = '#1B1E52'; c.beginPath(); c.ellipse(360, 1092, 120, 38, 0, 0, Math.PI * 2); c.fill();
  c.strokeStyle = '#E9E6FF'; c.lineWidth = 7; c.lineCap = 'round';
  [[322, 1112, 318, 1195], [398, 1112, 402, 1195]].forEach(([a, b, x, y]) => { c.beginPath(); c.moveTo(a, b); c.lineTo(x, y); c.stroke(); });
  c.restore();
  // neck
  c.fillStyle = '#C98F67'; rr(c, 322, 1015, 76, 90, 20); c.fill();
  // head
  c.save(); c.translate(360, 1060 + bob); c.rotate(tilt); c.translate(-360, -1060);
  c.fillStyle = '#D79C74'; [226, 494].forEach((x) => { c.beginPath(); c.ellipse(x, 925, 20, 30, 0, 0, Math.PI * 2); c.fill(); });
  g = c.createLinearGradient(0, 765, 0, 1065); g.addColorStop(0, '#F2C29D'); g.addColorStop(1, '#E0A57D');
  c.fillStyle = g; c.beginPath(); c.ellipse(360, 915, 136, 150, 0, 0, Math.PI * 2); c.fill();
  // beanie
  c.fillStyle = '#FF6B57'; c.beginPath(); c.moveTo(222, 862); c.bezierCurveTo(214, 760, 290, 722, 360, 722); c.bezierCurveTo(430, 722, 506, 760, 498, 862); c.closePath(); c.fill();
  c.fillStyle = '#E4513E'; rr(c, 216, 832, 288, 52, 24); c.fill();
  // headphones
  c.strokeStyle = '#1A1740'; c.lineWidth = 18; c.lineCap = 'round'; c.beginPath(); c.arc(360, 925, 158, Math.PI * 1.04, Math.PI * 1.96); c.stroke();
  [192, 478].forEach((x) => { c.fillStyle = '#1A1740'; rr(c, x, 875, 50, 110, 22); c.fill(); c.save(); c.shadowColor = acc; c.shadowBlur = 14; c.strokeStyle = acc; c.lineWidth = 6; rr(c, x + 9, 892, 32, 76, 14); c.stroke(); c.restore(); });
  // cheeks, nose
  c.fillStyle = 'rgba(255,120,110,0.18)'; [[292, 992], [428, 992]].forEach(([x, y]) => { c.beginPath(); c.ellipse(x, y, 26, 16, 0, 0, Math.PI * 2); c.fill(); });
  c.strokeStyle = 'rgba(150,90,60,0.85)'; c.lineWidth = 5; c.beginPath(); c.moveTo(360, 938); c.quadraticCurveTo(374, 968, 354, 972); c.stroke();
  // eyes
  c.fillStyle = '#1A1535';
  [314, 406].forEach((x) => { const ry = 14 * (1 - blink * 0.92); c.beginPath(); c.ellipse(x + look * 0.5, 930, 11, Math.max(1.2, ry), 0, 0, Math.PI * 2); c.fill(); });
  if (blink < 0.3) { c.fillStyle = '#fff'; [314, 406].forEach((x) => { c.beginPath(); c.arc(x + look * 0.5 + 3.5, 925, 3.5, 0, Math.PI * 2); c.fill(); }); }
  // glasses
  c.fillStyle = 'rgba(53,224,255,0.10)'; c.strokeStyle = '#16133A'; c.lineWidth = 7;
  [272, 364].forEach((x) => { rr(c, x, 898, 84, 64, 18); c.fill(); c.stroke(); });
  c.beginPath(); c.moveTo(356, 924); c.lineTo(364, 924); c.stroke();
  // brows
  c.strokeStyle = '#3A2418'; c.lineWidth = 9; c.lineCap = 'round';
  c.beginPath(); c.moveTo(282, 883 - eb * 10); c.lineTo(344, 877 - eb * 14); c.stroke();
  c.beginPath(); c.moveTo(376, 877 - eb * 14); c.lineTo(438, 883 - eb * 10); c.stroke();
  // mouth
  const w = 34 + m * 8, h = 3 + m * 32;
  if (h < 6) { c.strokeStyle = '#7A3A2E'; c.lineWidth = 6; c.beginPath(); c.moveTo(330, 1004); c.quadraticCurveTo(362, 1022, 392, 1002); c.stroke(); }
  else {
    c.save(); c.beginPath(); c.ellipse(360, 1010, w, h / 2, 0, 0, Math.PI * 2); c.clip();
    c.fillStyle = '#4A1424'; c.fillRect(300, 980, 120, 70);
    c.fillStyle = '#E0626F'; c.beginPath(); c.ellipse(360, 1010 + h * 0.22, w * 0.55, h * 0.28, 0, 0, Math.PI * 2); c.fill();
    c.fillStyle = '#fff'; c.fillRect(300, 1010 - h / 2, 120, Math.min(11, h * 0.35));
    c.restore();
    c.strokeStyle = '#7A3A2E'; c.lineWidth = 4; c.beginPath(); c.ellipse(360, 1010, w, h / 2, 0, 0, Math.PI * 2); c.stroke();
  }
  c.restore(); c.restore();
}

// ---------- main render ----------
function beatAt(T) { let b = 0; for (let i = 0; i < TL.E.length; i++) if (TL.E[i] <= T) b = i; return b; }
function render(T) {
  if (!STORY || !TL || !BEATS.length) { ctx.fillStyle = '#0C0A1E'; ctx.fillRect(0, 0, CW, CH); return; }
  T = cl(T, 0, TL.total); const bi = beatAt(T);
  drawBG(ctx, T, bi); drawTop(ctx, T); drawCards(ctx, T, bi); drawCaptions(ctx, T, bi); drawAvatar(ctx, T, bi);
}
window.frameJPEG = (T) => { render(T); return cv.toDataURL('image/jpeg', 0.92).split(',')[1]; };

// ---------- sound effects (rendered offline) ----------
window.renderAudioBase64 = async function () {
  const sr = 48000, len = Math.ceil(TL.total * sr), oc = new OfflineAudioContext(2, len, sr);
  const nb = oc.createBuffer(1, sr, sr), d = nb.getChannelData(0); for (let i = 0; i < sr; i++) d[i] = Math.random() * 2 - 1;
  const master = oc.createGain(); master.gain.value = 0.9; master.connect(oc.destination);
  const out = (node, pan) => { const p = oc.createStereoPanner(); p.pan.value = pan; node.connect(p); p.connect(master); };
  function whoosh(t, pan) {
    const s = oc.createBufferSource(); s.buffer = nb; s.loop = true;
    const f = oc.createBiquadFilter(); f.type = 'bandpass'; f.Q.value = 0.9; f.frequency.setValueAtTime(400, t); f.frequency.exponentialRampToValueAtTime(3200, t + 0.28);
    const g = oc.createGain(); g.gain.setValueAtTime(0.0001, t); g.gain.linearRampToValueAtTime(0.22, t + 0.06); g.gain.exponentialRampToValueAtTime(0.0001, t + 0.32);
    s.connect(f); f.connect(g); out(g, pan); s.start(t); s.stop(t + 0.35);
  }
  function tone(t, f0, f1, dur, gain, type = 'sine') {
    const o = oc.createOscillator(); o.type = type; o.frequency.setValueAtTime(f0, t); o.frequency.exponentialRampToValueAtTime(f1, t + dur);
    const g = oc.createGain(); g.gain.setValueAtTime(gain, t); g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    o.connect(g); out(g, 0); o.start(t); o.stop(t + dur + 0.02);
  }
  TL.E.forEach((e, i) => {
    const t = Math.max(0.01, e);
    whoosh(t, i % 2 ? 0.3 : -0.3); tone(t + 0.06, 520, 220, 0.1, 0.25);
    if (BEATS[i].card.type === 'stat') { tone(t + 0.45, 1318, 1318, 0.7, 0.1); tone(t + 0.45, 1975, 1975, 0.5, 0.04); }
    if (BEATS[i].card.type === 'vs') tone(t + 0.3, 330, 330, 0.25, 0.12, 'triangle');
  });
  const dr = oc.createOscillator(); dr.type = 'sawtooth'; dr.frequency.value = 55;
  const lp = oc.createBiquadFilter(); lp.type = 'lowpass'; lp.frequency.value = 180;
  const dg = oc.createGain(); dg.gain.setValueAtTime(0.0001, 0); dg.gain.linearRampToValueAtTime(0.015, 1); dg.gain.setValueAtTime(0.015, Math.max(1, TL.total - 1)); dg.gain.linearRampToValueAtTime(0.0001, TL.total);
  dr.connect(lp); lp.connect(dg); out(dg, 0); dr.start(0); dr.stop(TL.total);
  const buf = await oc.startRendering(), L = buf.getChannelData(0), R = buf.getChannelData(1), i16 = new Int16Array(len * 2);
  for (let i = 0; i < len; i++) { i16[2 * i] = Math.max(-1, Math.min(1, L[i])) * 32767; i16[2 * i + 1] = Math.max(-1, Math.min(1, R[i])) * 32767; }
  const u8 = new Uint8Array(i16.buffer); let s = ''; const CH_ = 0x8000;
  for (let i = 0; i < u8.length; i += CH_) s += String.fromCharCode.apply(null, u8.subarray(i, i + CH_));
  return btoa(s);
};

// ---------- boot + browser preview (?demo) ----------
(async function () {
  try { await Promise.all(['800 60px "Bricolage Grotesque"', '700 60px "Bricolage Grotesque"'].map((f) => document.fonts.load(f, 'AaZz09$%'))); await document.fonts.ready; } catch (e) {}
  await new Promise((r) => setTimeout(r, 30));
  const playBtn = document.getElementById('play'), seek = document.getElementById('seek'), timeEl = document.getElementById('time');
  if (new URLSearchParams(location.search).has('demo')) {
    window.setStory({ label: 'RUMOR', headline: 'Demo: new 24GB graphics card leaks', source: 'Example Source', beats: [
      { say: 'Demo: a new twenty four gig graphics card just leaked.' },
      { say: 'The listing shows a price of nine ninety nine dollars.', card: { type: 'stat', big: '$999', small: 'leaked price' } },
      { say: 'That would undercut last year by two hundred dollars.', card: { type: 'vs', a: 'New card', av: '$999', b: 'Last year', bv: '$1,199' } },
      { say: 'Treat it as a rumor until the company confirms.', card: { type: 'text', big: 'Not confirmed', small: 'wait for the official launch' } } ] });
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
    ts = None  # always publish immediately
    print("Scheduling for", dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat() if ts else "immediate publish")
    tags = " ".join(t if t.startswith("#") else "#" + t for t in story.get("hashtags", [])[:6])
    desc = f"{story['headline']}\n\n{story.get('caption', '')}\n\nSource: {chosen['src']}\n\n{tags}".strip()
    fb_id = post_facebook(mp4, desc, ts)
    hist.append({"uid": chosen["uid"], "title": chosen["title"], "url": chosen["url"], "source": chosen["src"],
                 "date": dt.datetime.utcnow().strftime("%Y-%m-%d"), "fb_id": fb_id, "publish_ts": ts})
    save_hist(hist); print("Saved to posted.json. Done.")

if __name__ == "__main__":
    main()

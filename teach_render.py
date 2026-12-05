# Renders the English-teacher short (Arabic + English voice), then posts it to Facebook.
# Whole script is budgeted to finish inside ~3 minutes.
import os, sys, json, math, time, random, subprocess, base64, datetime, asyncio, wave, array, threading
from pathlib import Path
import requests
from selenium import webdriver
from selenium.webdriver.chrome.options import Options

T_START   = time.time()
BUDGET    = 165                 # seconds for this whole script
OUT_W, OUT_H = 540, 960         # final video size: small but decent
TARGET_MB = 3.0
LIMIT_MB  = 6
AUDIO_RATE = 24000
MUSIC_LEN = 20.5
SPEECH_MAX = 17.0               # spoken part must fit in this many seconds (video max is 20 s)
HTML_FILE   = "teach.html"
POSTED_FILE = Path("posted_teach.json")
OUT_DIR     = Path("out"); OUT_DIR.mkdir(exist_ok=True)
OUTFITS = ["cream_stone", "navy_grey", "burgundy_charcoal", "sage_cream", "sky_white",
           "mustard_brown", "blush_grey", "black_beige", "teal_charcoal", "lilac_ivory"]
VOICE_AR = os.environ.get("VOICE_AR") or "ar-SA-ZariNeural"
VOICE_EN = os.environ.get("VOICE_EN") or "en-US-JennyNeural"

def left(): return BUDGET - (time.time() - T_START)
def log(*a): print(f"[{time.time()-T_START:5.0f}s]", *a, flush=True)
def size_mb(p): return os.path.getsize(p) / 1048576
def env_choice(name, neutral=("", "random", "auto")):
  v = os.environ.get(name, "").strip()
  return "" if v in neutral else v

def load_hist():
  if POSTED_FILE.exists():
    try: return json.loads(POSTED_FILE.read_text()).get("posted", [])
    except Exception: return []
  return []

def pick_topic(ids, hist):
  used = []
  for rec in reversed(hist):                 # go through every lesson before anything repeats
    if rec.get("id") not in ids: continue
    if rec.get("id") in used: break
    used.append(rec.get("id"))
  if len(set(used)) >= len(ids): used = []
  remaining = [i for i in ids if i not in used] or ids
  last_id = hist[-1].get("id") if hist else None
  remaining = [i for i in remaining if i != last_id] or remaining
  return random.choice(remaining)

# ---------------- speech (Arabic + English voices) ----------------
def make_clips(utter, rate):
  """one wav per (item, part); returns list of dicts with path + duration, or None on total failure"""
  jobs = []
  for it in utter:
    for pi, (lang, text) in enumerate(it["parts"]):
      jobs.append({"item": it["idx"], "part": pi, "lang": lang, "text": text,
                   "mp3": str(OUT_DIR / f"s_{it['idx']}_{pi}.mp3"), "wav": str(OUT_DIR / f"s_{it['idx']}_{pi}.wav")})
  async def one(j):
    voice = VOICE_AR if j["lang"] == "ar" else VOICE_EN
    for attempt in range(2):
      try:
        import edge_tts
        await edge_tts.Communicate(j["text"], voice, rate=f"{rate:+d}%").save(j["mp3"])
        if os.path.getsize(j["mp3"]) > 500: return True
      except Exception as e:
        log("edge-tts failed:", str(e)[:120])
    try:                                           # fallback voice
      from gtts import gTTS
      gTTS(j["text"], lang="ar" if j["lang"] == "ar" else "en").save(j["mp3"])
      return os.path.getsize(j["mp3"]) > 500
    except Exception as e:
      log("gTTS failed:", str(e)[:120]); return False
  async def run():
    return await asyncio.gather(*[one(j) for j in jobs])
  oks = asyncio.run(run())
  for j, ok in zip(jobs, oks):
    if not ok: return None
    # trim the silence at both ends and convert to a small wav
    af = "silenceremove=start_periods=1:start_threshold=-45dB,areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse"
    subprocess.run(["ffmpeg", "-y", "-i", j["mp3"], "-af", af, "-ar", str(AUDIO_RATE), "-ac", "1", j["wav"]], capture_output=True)
    try:
      with wave.open(j["wav"], "rb") as w: j["dur"] = w.getnframes() / w.getframerate()
    except Exception:
      return None
    if j["dur"] < .05: return None
  return jobs

# ---------------- start ----------------
today = datetime.datetime.utcnow().strftime("%Y-%m-%d")
dry   = os.environ.get("DRY_RUN", "false").lower() == "true"
hist  = load_hist()
fb_token   = os.environ.get("FB_PAGE_TOKEN")
fb_page_id = os.environ.get("FB_PAGE_ID")
if not dry and (not fb_token or not fb_page_id):
  raise RuntimeError("FB_PAGE_TOKEN or FB_PAGE_ID secret is missing")

opts = Options()
for a in ["--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--window-size=1280,900",
          "--force-device-scale-factor=1", "--autoplay-policy=no-user-gesture-required",
          "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
          "--ignore-gpu-blocklist", "--enable-webgl",
          "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
          "--disable-backgrounding-occluded-windows", "--no-first-run", "--allow-file-access-from-files"]:
  opts.add_argument(a)
log("Starting Chrome...")
driver = webdriver.Chrome(options=opts)
driver.set_script_timeout(120)
driver.get("file://" + os.path.abspath(HTML_FILE))
for _ in range(70):
  if driver.execute_script("return window._ready === true;"): break
  err = driver.execute_script("var e=document.getElementById('err');return e&&e.style.display==='block'?e.textContent:'';")
  if err:
    print("Page error:", err[:1500]); driver.quit(); raise RuntimeError("Page failed to start")
  if driver.execute_script("return !!window._error;"):
    print("Model error:", driver.execute_script("return window._error;")); driver.quit()
    raise RuntimeError("The teacher model was not found in the 3d folder")
  time.sleep(1)
else:
  driver.quit(); raise RuntimeError("Page never became ready")
log("Page ready")

ids = driver.execute_script("return window.TOPIC_IDS;")
forced = env_choice("FORCE_TOPIC")
topic_id = forced if forced in ids else pick_topic(ids, hist)
seed_txt = os.environ.get("FORCE_SEED", "").strip()
seed = int(seed_txt) if seed_txt.isdigit() else random.randint(1, 2000000000)
print(f"Seed: {seed}  (paste this into the 'seed' box to replay)")
action = env_choice("FORCE_ACTION")
outfit_name = env_choice("FORCE_OUTFIT")
outfit_idx = OUTFITS.index(outfit_name) if outfit_name in OUTFITS else -1
info = driver.execute_script("return window.loadTopic(arguments[0], arguments[1], arguments[2]);",
                             topic_id, seed, {"action": action, "outfit": outfit_idx})
log(f"Lesson: {info['id']} | {info['title']} | {info['variant']}")

audio_mode = os.environ.get("AUDIO_MODE", "music").strip() or "music"
silent = audio_mode == "silent"
speech_on = os.environ.get("SPEECH", "on").strip() != "off"

# music + ambience renders inside the page while the voices are made in Python
music_raw = str(OUT_DIR / "music.raw")
if not silent:
  driver.execute_script("""
    window.__adone = false; window.__a = null;
    window.renderAudioBase64(arguments[0], arguments[1]).then(function(v){ window.__a = v; window.__adone = true; })
      .catch(function(e){ window.__a = null; window.__adone = true; });
  """, "ambient" if audio_mode == "no_music" else "music", MUSIC_LEN)
  log("Music render started")

clips = None
if speech_on and not silent:
  res = {}
  def work():
    c = make_clips(info["utter"], 0)
    if c:
      tot = sum(j["dur"] for j in c) + .12 * len(c) + .45 * len(info["utter"])
      if tot > SPEECH_MAX:                                   # too long for 20 s: talk a little faster
        rate = min(35, int((tot / SPEECH_MAX - 1) * 100) + 4)
        log(f"Speech is {tot:.1f}s, re-making {rate}% faster")
        c2 = make_clips(info["utter"], rate)
        if c2: c = c2
    res["c"] = c
  th = threading.Thread(target=work); th.start(); th.join(timeout=70)
  clips = res.get("c")
  log("Voices ready" if clips else "No voice audio (captions only)")

# build the timeline from the real speech lengths
item_dur = []
for it in info["utter"]:
  if clips:
    ds = [j["dur"] for j in clips if j["item"] == it["idx"]]
    item_dur.append(sum(ds) + .12 * max(0, len(ds) - 1) + .45)
  else:
    item_dur.append(None)
if clips:
  tl = driver.execute_script("return window.setSpeech(arguments[0]);", item_dur)
  sched = {int(k): v for k, v in tl["sched"].items()}
  cursor = 0.0; last_end = 0.0
  for it in info["utter"]:
    start = max(sched.get(it["idx"], cursor) + .15, cursor)
    for j in [c for c in clips if c["item"] == it["idx"]]:
      j["start"] = start; start += j["dur"] + .12; last_end = start
    cursor = start
  total = min(20.0, max(float(tl["total"]), last_end + .8))
else:
  total = float(info["total"])
total = max(8.0, total)
driver.execute_script("return window.setTotal(arguments[0]);", total)
log(f"Video length {total:.1f}s")

# speech track + mouth movement taken from the real audio
speech_wav = None
if clips:
  inp = []; flt = []
  for k, j in enumerate(clips):
    inp += ["-i", j["wav"]]
    ms = int(j["start"] * 1000)
    flt.append(f"[{k}:a]adelay={ms}|{ms}[a{k}]")
  mix = "".join(f"[a{k}]" for k in range(len(clips)))
  flt.append(f"{mix}amix=inputs={len(clips)}:normalize=0:dropout_transition=0,apad=whole_dur={total:.3f}[out]")
  speech_wav = str(OUT_DIR / "speech.wav")
  r = subprocess.run(["ffmpeg", "-y"] + inp + ["-filter_complex", ";".join(flt), "-map", "[out]", "-t", f"{total:.3f}",
                      "-ar", str(AUDIO_RATE), "-ac", "1", speech_wav], capture_output=True)
  if r.returncode != 0 or not os.path.exists(speech_wav):
    log("speech mix failed:", r.stderr.decode(errors="ignore")[-300:]); speech_wav = None
if speech_wav:
  with wave.open(speech_wav, "rb") as w:
    sr = w.getframerate(); raw = w.readframes(w.getnframes())
  smp = array.array("h"); smp.frombytes(raw)
  win = int(sr * 0.02); rms = []
  for i in range(0, len(smp) - win, win):
    seg = smp[i:i + win]; rms.append(math.sqrt(sum(x * x for x in seg) / win))
  srt = sorted(rms); p95 = srt[int(len(srt) * .95)] if srt else 1
  env = []; prev = 0.0
  for v in rms:
    x = min(1.0, v / (p95 + 1e-6)); x = x if x > .08 else 0.0
    prev = max(x, prev * .55); env.append(round(prev, 2))
  driver.execute_script("return window.setLip(arguments[0]);", env)

# the render machine is a slow software renderer: measure and pick fps + picture size to stay inside the time budget
driver.execute_script("window.setQuality(540);")
driver.execute_script("return window.frameJPEG(0.2);")         # warm-up (compiles shaders)
tb = time.time()
for k in range(3):
  driver.execute_script("return window.frameJPEG(arguments[0]);", 0.5 + k * 0.05)
avg = (time.time() - tb) / 3
reserve = 38                                                   # encode tail + upload
avail = max(20, left() - reserve)
plan = None
for fps, w in [(20, 540), (15, 540), (15, 432), (12, 432), (12, 360), (10, 324)]:
  est = avg * (w / 540.0) ** 2 * total * fps
  plan = (fps, w)
  if est <= avail: break
FPS, RW = plan
log(f"Benchmark {avg:.2f}s/frame at 540 -> {FPS} fps, render width {RW} (about {avg*(RW/540.0)**2*total*FPS:.0f}s of {avail:.0f}s available)")
driver.execute_script("window.setQuality(arguments[0]);", RW)

# music result
music_ok = False
if not silent:
  t_wait = time.time()
  while time.time() - t_wait < max(0, min(25, left() - 90)):
    if driver.execute_script("return window.__adone === true;"): break
    time.sleep(.5)
  b64a = driver.execute_script("return window.__a;") if driver.execute_script("return window.__adone === true;") else None
  if b64a:
    with open(music_raw, "wb") as f: f.write(base64.b64decode(b64a))
    music_ok = True
  log("Music ready" if music_ok else "No music (not finished in time)")

# encode: video frames come from the page, sound = voices + soft music
final_mp4 = str(OUT_DIR / "reel.mp4")
abps = 96000 if (speech_wav or music_ok) else 0
vbr = int(max(400000, min(2600000, (TARGET_MB * 8 * 1048576) / total - abps)))
vf = f"scale={OUT_W}:{OUT_H}:flags=bicubic,format=yuv420p"
venc = ["-c:v", "libx264", "-preset", "veryfast", "-b:v", str(vbr), "-maxrate", str(int(vbr * 1.3)), "-bufsize", str(vbr * 2), "-pix_fmt", "yuv420p"]
cmd = ["ffmpeg", "-y", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "mjpeg", "-i", "-"]
parts = []; n = 1
if speech_wav:
  cmd += ["-i", speech_wav]; parts.append(f"[{n}:a]volume=1.4[sp]"); n += 1
if music_ok:
  cmd += ["-f", "s16le", "-ar", str(AUDIO_RATE), "-ac", "2", "-i", music_raw]
  parts.append(f"[{n}:a]volume={0.22 if speech_wav else 0.8},afade=t=out:st={max(0,total-1.0):.2f}:d=1.0[mu]"); n += 1
if speech_wav and music_ok:
  parts.append(f"[sp][mu]amix=inputs=2:normalize=0:duration=first:dropout_transition=0,alimiter=limit=0.95,apad=whole_dur={total:.3f}[a]")
elif speech_wav:
  parts.append(f"[sp]alimiter=limit=0.95,apad=whole_dur={total:.3f}[a]")
elif music_ok:
  parts.append(f"[mu]alimiter=limit=0.95,apad=whole_dur={total:.3f}[a]")
if parts:
  cmd += ["-filter_complex", f"[0:v]{vf}[v];" + ";".join(parts), "-map", "[v]", "-map", "[a]",
          "-t", f"{total:.3f}", "-r", str(FPS)] + venc + ["-c:a", "aac", "-b:a", "96k", "-ar", "44100", "-movflags", "+faststart", final_mp4]
else:
  cmd += ["-vf", vf, "-t", f"{total:.3f}", "-r", str(FPS)] + venc + ["-an", "-movflags", "+faststart", final_mp4]
flog = open(OUT_DIR / "ffmpeg.log", "wb")
proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=flog)
nframes = int(math.ceil(total * FPS))
log(f"Capturing {nframes} frames...")
t0 = time.time()
try:
  for i in range(nframes):
    b64 = driver.execute_script("return window.frameJPEG(arguments[0]);", i / FPS)
    proc.stdin.write(base64.b64decode(b64))
    if i % 20 == 0: log(f"  frame {i}/{nframes}")
    if left() < 14: raise RuntimeError("Out of time budget while rendering, stopping")
  proc.stdin.close()
except BrokenPipeError:
  print("ffmpeg closed the pipe early")
proc.wait(); driver.quit(); flog.close()
if proc.returncode != 0 or not os.path.exists(final_mp4) or os.path.getsize(final_mp4) < 10000:
  print(open(OUT_DIR / "ffmpeg.log", errors="ignore").read()[-1500:])
  raise RuntimeError("Encoding failed")
log(f"Reel: {size_mb(final_mp4):.1f} MB")
if size_mb(final_mp4) > LIMIT_MB:
  raise RuntimeError(f"Reel is {size_mb(final_mp4):.1f} MB, refusing to post")

if dry:
  log("Dry run: not posting."); sys.exit(0)

description = f"{info['caption']}\n\n{info['tags']}"
log("Posting to Facebook...")
with open(final_mp4, "rb") as f:
  response = requests.post(f"https://graph-video.facebook.com/v18.0/{fb_page_id}/videos",
                           data={"description": description, "access_token": fb_token},
                           files={"source": ("reel.mp4", f, "video/mp4")}, timeout=90)
print(f"Response: {response.status_code}")
if response.status_code != 200:
  raise RuntimeError(f"Post failed: {response.text}")
fb_id = response.json().get("id")
print(f"Posted! ID: {fb_id}")
hist.append({"id": info["id"], "kind": info["kind"], "date": today, "fb_id": fb_id, "variant": info.get("variant"), "seed": seed})
POSTED_FILE.write_text(json.dumps({"posted": hist}, indent=2) + "\n")
log("Remembered lesson in posted_teach.json. Done!")

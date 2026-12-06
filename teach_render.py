# Renders the English-teacher short (English voice, Arabic = on-screen text), then posts it to Facebook.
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
MUSIC_LEN = 30.5
SPEECH_MAX = 25.5               # spoken part must fit in this many seconds (video max is 30 s)
VIDEO_MAX = 30.0
HTML_FILE   = "teach.html"
POSTED_FILE = Path("posted_teach.json")
OUT_DIR     = Path("out"); OUT_DIR.mkdir(exist_ok=True)
OUTFITS = ["cream_stone", "navy_grey", "burgundy_charcoal", "sage_cream", "sky_white",
           "mustard_brown", "blush_grey", "black_beige", "teal_charcoal", "lilac_ivory"]
VOICE      = os.environ.get("VOICE") or "en-US-AvaNeural"   # Edge neural voice (en-*), or a Kokoro voice (af_*, bf_*)
EDGE_BASE  = 0.96     # a touch slower than normal: natural but clear for learners
KOKORO_BASE = 0.92
SLOW       = 0.93     # the sentence to learn is spoken a little slower than the lead-in
K_MODEL    = os.environ.get("KOKORO_MODEL", "kokoro/kokoro-v1.0.int8.onnx")
K_VOICES   = os.environ.get("KOKORO_VOICES", "kokoro/voices-v1.0.bin")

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

# ---------------- speech (English only, Kokoro female voice) ----------------
_kokoro = {}
def get_kokoro():
  if "k" in _kokoro: return _kokoro["k"]
  k = None
  try:
    if os.path.exists(K_MODEL) and os.path.exists(K_VOICES):
      from kokoro_onnx import Kokoro
      k = Kokoro(K_MODEL, K_VOICES)
      log("Kokoro loaded")
    else:
      log("Kokoro model files not found, will use the Edge voice instead")
  except Exception as e:
    log("Kokoro failed to load:", str(e)[:200])
  _kokoro["k"] = k
  return k

def make_clips(utter, mult):
  """one wav per English part (Arabic parts are only shown as text); returns list of dicts or None"""
  import numpy as np
  jobs = []
  for it in utter:
    ps = it["parts"]
    for pi, p in enumerate(ps):
      if p[0] != "en": continue
      jobs.append({"item": it["idx"], "part": pi, "text": p[1], "slow": bool(len(p) > 2 and p[2]),
                   "raw": str(OUT_DIR / f"s_{it['idx']}_{pi}_raw.wav"), "wav": str(OUT_DIR / f"s_{it['idx']}_{pi}.wav")})
  # gap after each clip: a little longer before the sentence that is being taught
  for k, j in enumerate(jobs):
    nxt = jobs[k + 1] if k + 1 < len(jobs) and jobs[k + 1]["item"] == j["item"] else None
    j["gap"] = (0.32 if nxt["slow"] else 0.14) if nxt else 0.0

  def kokoro():
    K = get_kokoro()
    if K is None: return False
    v = VOICE if VOICE[:3] in ("af_", "bf_") else "af_heart"
    try:
      for j in jobs:
        sp = max(0.6, min(1.35, KOKORO_BASE * mult * (SLOW if j["slow"] else 1)))
        samples, sr = K.create(j["text"], voice=v, speed=sp, lang="en-us")
        pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
        with wave.open(j["raw"], "wb") as w:
          w.setnchannels(1); w.setsampwidth(2); w.setframerate(int(sr)); w.writeframes(pcm.tobytes())
      return True
    except Exception as e:
      log("Kokoro synthesis failed:", str(e)[:200]); return False

  def edge():
    try: import edge_tts
    except Exception as e:
      log("edge-tts missing:", e); return False
    voice = VOICE if VOICE[:3] in ("en-",) else "en-US-AvaNeural"
    async def one(j):
      mp3 = j["raw"].replace(".wav", ".mp3")
      rate = int(round((EDGE_BASE * mult * (SLOW if j["slow"] else 1) - 1) * 100))
      for attempt in range(3):
        try:
          await edge_tts.Communicate(j["text"], voice, rate=f"{rate:+d}%").save(mp3)
          if os.path.getsize(mp3) > 500:
            subprocess.run(["ffmpeg", "-y", "-i", mp3, j["raw"]], capture_output=True); return True
        except Exception as e:
          log("edge-tts failed:", str(e)[:140])
      return False
    async def run(): return await asyncio.gather(*[one(j) for j in jobs])
    return all(asyncio.run(run()))

  order = [kokoro, edge] if VOICE[:3] in ("af_", "bf_") else [edge, kokoro]
  if not any(f() for f in order): return None
  for j in jobs:
    af = "silenceremove=start_periods=1:start_threshold=-45dB,areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse"
    subprocess.run(["ffmpeg", "-y", "-i", j["raw"], "-af", af, "-ar", str(AUDIO_RATE), "-ac", "1", j["wav"]], capture_output=True)
    try:
      with wave.open(j["wav"], "rb") as w: j["dur"] = w.getnframes() / w.getframerate()
    except Exception:
      return None
    if j["dur"] < .05: return None
  return jobs

def speech_len(c, utter):
  return sum(j["dur"] + j["gap"] for j in c) + sum(.45 + it.get("pause", 0) for it in utter)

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
    c = make_clips(info["utter"], 1.0)
    if c:
      tot = speech_len(c, info["utter"])
      if tot > SPEECH_MAX:                                   # too long for 30 s: talk a little faster
        m = min(1.25, tot / SPEECH_MAX + .02)
        log(f"Speech is {tot:.1f}s, re-making {int((m-1)*100)}% faster")
        c2 = make_clips(info["utter"], m)
        if c2: c = c2
      log(f"Speech length {speech_len(c, info['utter']):.1f}s")
    res["c"] = c
  th = threading.Thread(target=work); th.start(); th.join(timeout=60)
  clips = res.get("c")
  log("Voices ready" if clips else "No voice audio (captions only)")

# build the timeline from the real speech lengths
item_dur = []
for it in info["utter"]:
  if clips:
    ds = [j["dur"] for j in clips if j["item"] == it["idx"]]
    cs = [j for j in clips if j["item"] == it["idx"]]
    item_dur.append(sum(j["dur"] + j["gap"] for j in cs) + .45 + it.get("pause", 0))
  else:
    item_dur.append(None)
if clips:
  tl = driver.execute_script("return window.setSpeech(arguments[0]);", item_dur)
  sched = {int(k): v for k, v in tl["sched"].items()}
  cursor = 0.0; last_end = 0.0
  for it in info["utter"]:
    start = max(sched.get(it["idx"], cursor) + .15, cursor)
    for j in [c for c in clips if c["item"] == it["idx"]]:
      j["start"] = start; start += j["dur"]; last_end = start; start += j["gap"]
    cursor = start
  total = min(VIDEO_MAX, max(float(tl["total"]), last_end + 1.0))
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
for fps, w in [(15, 540), (12, 540), (12, 432), (10, 432), (10, 360), (8, 324)]:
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
          "-t", f"{total:.3f}", "-r", "24"] + venc + ["-c:a", "aac", "-b:a", "96k", "-ar", "44100", "-movflags", "+faststart", final_mp4]
else:
  cmd += ["-vf", vf, "-t", f"{total:.3f}", "-r", "24"] + venc + ["-an", "-movflags", "+faststart", final_mp4]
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

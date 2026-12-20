"""Voice + final video.
  1) python make_video.py voices                 list your ElevenLabs voices (name -> id)
  2) python make_video.py voice "<voice name>"   make en + te narration per scene with that voice
  3) python record.py en ; python record.py te   render scenes to the narration lengths
  4) python make_video.py join                   mux -> ../Momemtum-Hunt-explainer-EN.mp4 / -TE.mp4
The API key is read from the ELEVENLABS_API_KEY environment variable (never stored in these files)."""
import json, os, re, subprocess, sys, pathlib, urllib.request

HERE = pathlib.Path(__file__).parent
SCRIPT = HERE.parent / "script.md"
API = "https://api.elevenlabs.io/v1"
MODELS = {"en": ["eleven_multilingual_v2"], "te": ["eleven_v3", "eleven_multilingual_v2"]}   # te = Tenglish
ORDER = [1, 2, 4, 5, 6, 8, 7]   # scene 3 removed on request;   # scene 8 (how to start) plays before the closing scene 7
PAD = 0.9                     # seconds of quiet after each scene's narration


def key():
    k = os.environ.get("ELEVENLABS_API_KEY")
    if not k and os.name == "nt":                       # set with [Environment]::SetEnvironmentVariable(...,'User')
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as h:
                k = winreg.QueryValueEx(h, "ELEVENLABS_API_KEY")[0]
        except OSError:
            k = None
    if not k:
        sys.exit("ELEVENLABS_API_KEY is not set")
    return k


def call(path, body=None):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode() if body else None,
                                 headers={"xi-api-key": key(), "Content-Type": "application/json", "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.read()


def scenes():
    txt = SCRIPT.read_text(encoding="utf-8")
    out = {}
    for m in re.finditer(r"## Scene (\d+).*?\*\*English:\*\*\s*(.+?)\s*\*\*Tenglish:\*\*\s*(.+?)\s*(?=\n---|\Z)", txt, re.S):
        en = " ".join(m.group(2).split()).replace("momemtumhunt.com", "Momentum Hunt dot com").replace("Momemtum", "Momentum")
        te = " ".join(m.group(3).split()).replace("momemtumhunt.com", "Momentum Hunt dot com").replace("Momemtum", "Momentum")
        out[int(m.group(1))] = {"en": en, "te": te}
    return out


def dur(f):
    return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)]))


def voices():
    for v in json.loads(call("/voices"))["voices"]:
        print(f'{v["name"]!r:40} {v["voice_id"]}  ({v.get("category")})')


def voice(name):
    vs = json.loads(call("/voices"))["voices"]
    v = next((x for x in vs if x["name"].lower() == name.lower()), None) or next((x for x in vs if name.lower() in x["name"].lower()), None)
    if not v:
        sys.exit(f"voice {name!r} not found - run: python make_video.py voices")
    print("voice:", v["name"])
    S = scenes()
    for lang in ("en", "te"):
        od = HERE / "out" / lang; od.mkdir(parents=True, exist_ok=True)
        durs = {}
        for n, t in sorted(S.items()):
            f = od / f"vo{n}.mp3"
            if not f.exists():
                last = None
                for model in MODELS[lang]:
                    try:
                        body = {"text": t[lang], "model_id": model,
                                "voice_settings": {"stability": 0.5, "similarity_boost": 0.85, "style": 0.15, "use_speaker_boost": True}}
                        if model != "eleven_v3":
                            body["previous_text"] = S.get(n - 1, {}).get(lang, "")
                        f.write_bytes(call(f"/text-to-speech/{v['voice_id']}?output_format=mp3_44100_192", body))
                        break
                    except Exception as ex:
                        last = ex
                        print(f"  {lang} scene {n}: {model} failed ({ex}), trying next")
                else:
                    sys.exit(f"{lang} scene {n}: no model worked ({last})")
            durs[n] = round(dur(f) + PAD + (0.6 if n == 1 else 0), 2)
            print(f"  {lang} scene {n}: {durs[n]}s")
        json.dump(durs, open(od / "durations.json", "w"), indent=1)


def join():
    for lang, tag in (("en", "EN"), ("te", "TE")):
        od = HERE / "out" / lang
        if not (od / "durations.json").exists():
            continue
        D = {int(k): v for k, v in json.load(open(od / "durations.json")).items()}
        parts = []
        for n in [x for x in ORDER if x in D]:
            a = od / f"a{n}.wav"     # narration delayed 0.6 s on the first scene, padded with silence to the scene length
            delay = 600 if n == 1 else 150
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(od / f"vo{n}.mp3"), "-af",
                            f"adelay={delay}|{delay},apad,atrim=0:{D[n]},afade=t=out:st={D[n]-0.25}:d=0.25", "-ar", "48000", "-ac", "2", str(a)], check=True)
            parts.append((od / f"scene{n}.mp4", a))
        lst = od / "join.txt"
        lst.write_text("".join(f"file '{v.name}'\n" for v, _ in parts))
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(od / "video.mp4")], check=True)
        alst = od / "ajoin.txt"
        alst.write_text("".join(f"file '{a.name}'\n" for _, a in parts))
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(alst), "-c", "copy", str(od / "voice.wav")], check=True)
        out = HERE.parent / f"Momemtum-Hunt-explainer-{tag}.mp4"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(od / "video.mp4"), "-i", str(od / "voice.wav"), "-map", "0:v", "-map", "1:a",
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-shortest", "-movflags", "+faststart", str(out)], check=True)
        print(out.name, f"{dur(out):.1f}s")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "voices":
        voices()
    elif cmd == "voice":
        voice(sys.argv[2])
    elif cmd == "join":
        join()
    elif cmd == "check":
        for n, t in scenes().items():
            print(n, len(t["en"].split()), "words |", t["en"][:60], "|", t["te"][:40])
    else:
        print(__doc__)

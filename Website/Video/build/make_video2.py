"""Explainer video, v2: one continuous narration per language with word timings ->
scene lengths cut in the natural pauses, animation cues on the spoken words, subtitles, smooth joins.
  python make_video2.py voice en|te     narration + plan (out2/<lang>/plan.json)
  python record.py <lang> --plan        render scenes (25 fps) from the plan
  python make_video2.py join en|te      fades, subtitles, final mp4s
API key: ELEVENLABS_API_KEY (Windows user environment)."""
import base64, json, re, subprocess, sys, pathlib
import make_video as M          # key(), call(), SCRIPT

HERE = pathlib.Path(__file__).parent
ORDER = [1, 2, 4, 5, 6, 8, 7]
LEAD = 0.7                                   # quiet before the first word
HOLD = {1: 0.4, 2: 0.3, 4: 0.3, 5: 0.3, 6: 0.8, 8: 0.8, 7: 2.2}   # extra quiet at the end of a scene (seconds)
TE_TEMPO = 0.90                              # Tenglish voice slowed gently (pitch kept)
VOICE = "Sunil Voice"
SETTINGS = {"en": ("eleven_multilingual_v2", {"stability": 0.6, "similarity_boost": 0.85, "style": 0.0, "use_speaker_boost": True, "speed": 0.92}),
            "te": ("eleven_v3", {"stability": 0.5, "similarity_boost": 0.85})}
# spoken phrase that triggers each animation (searched inside that scene's narration, case-insensitive)
CUES = {
    1: {"algo": ["algo trading"], "dash": ["dashboard"]},
    2: {"p": ["before the market", "entry ఎప్పుడు"], "rules": ["already decided", "decide"], "order": ["places the order", "order place"],
        "fear": ["no fear"], "greed": ["no greed"], "late": ["no late"]},
    4: {"sl": ["stop-loss fixed", "stop-loss fix"], "entry": ["before it ever enters", "enter అవ్వకముందే"], "trail": ["trailing exit"]},
    5: {"app": ["app"], "login": ["tap login", "login tap"], "user": ["username"], "pass": ["password"], "change": ["change"]},
    6: {"kpi": ["total profit"], "pos": ["every position", "ప్రతి position"], "month": ["month by month"], "market": ["nifty"],
        "movers": ["top gainers"], "events": ["holidays"], "news": ["news"]},
    8: {"s1": [r"\bone\b"], "s2": [r"\btwo\b"], "s3": [r"\bthree\b"], "s4": [r"\bfour\b"]},
    7: {"logo": ["that's momentum hunt", "ఇదే momentum hunt"], "c1": ["clear rules"], "c2": ["your own account"], "c3": ["transparency"], "url": ["website"]},
}


def ff(*a):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *a], check=True)


def dur(f):
    return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)]))


def voice(lang):
    S = M.scenes()
    od = HERE / "out2" / lang; od.mkdir(parents=True, exist_ok=True)
    texts = [S[n][lang] for n in ORDER]
    joiner = ' <break time="1.0s" /> ' if lang == "en" else "\n\n"
    full = joiner.join(texts)
    raw, rj = od / "voice_raw.mp3", od / "voice_raw.json"
    if "--reuse" in sys.argv and rj.exists():           # re-cut the saved take, no new API call
        r = json.loads(rj.read_text(encoding="utf-8"))
    else:
        vs = json.loads(M.call("/voices"))["voices"]
        vid = next(v["voice_id"] for v in vs if v["name"].strip().lower() == VOICE.lower())
        model, st = SETTINGS[lang]
        r = json.loads(M.call(f"/text-to-speech/{vid}/with-timestamps?output_format=mp3_44100_192",
                              {"text": full, "model_id": model, "voice_settings": st}))
        raw.write_bytes(base64.b64decode(r["audio_base64"]))
        rj.write_text(json.dumps({"alignment": r["alignment"]}), encoding="utf-8")
    al = r["alignment"]                         # follows the input text exactly
    chars, t0, t1 = al["characters"], al["character_start_times_seconds"], al["character_end_times_seconds"]
    tempo = TE_TEMPO if lang == "te" else 1.0
    if tempo != 1.0:
        ff("-i", str(raw), "-af", f"atempo={tempo}", "-ar", "44100", str(od / "voice_slow.mp3"))
        t0 = [x / tempo for x in t0]; t1 = [x / tempo for x in t1]
        src = od / "voice_slow.mp3"
    else:
        src = raw
    A = "".join(chars)
    # locate each scene's narration in the aligned text
    spans, cur = [], 0
    for n, t in zip(ORDER, texts):
        head = t[:18]; i = A.find(head, cur)
        if i < 0:
            i = A.lower().find(head.lower(), cur)
        if i < 0:
            sys.exit(f"scene {n}: narration not found in alignment")
        j = i + len(t)
        spans.append((n, i, min(j, len(A)) - 1)); cur = j
    total = dur(src)
    starts = [t0[i] for _, i, _ in spans]; ends = [t1[j] for _, _, j in spans]
    cuts = [0.0] + [(ends[k] + starts[k + 1]) / 2 for k in range(len(spans) - 1)] + [min(total, ends[-1] + 0.6)]
    plan, segs = {"order": ORDER, "scenes": {}}, []
    for k, (n, i, j) in enumerate(spans):
        # cut in the middle of the pause between scenes, but never keep more than 0.8 s of it on either side
        a = cuts[k] if k == 0 else max(cuts[k], starts[k] - 0.8)
        b = min(cuts[k + 1], ends[k] + 0.8)
        extra = HOLD.get(n, 0.3) + (LEAD if k == 0 else 0)
        D = round(b - a + extra, 3)
        off = (LEAD if k == 0 else 0) - a              # scene-relative time = audio time + off
        seg = od / f"seg{n}.wav"
        pre = f"adelay={int(LEAD*1000)}|{int(LEAD*1000)}," if k == 0 else ""
        ff("-i", str(src), "-af", f"atrim={a}:{b},asetpts=PTS-STARTPTS,{pre}apad,atrim=0:{D}", "-ar", "48000", "-ac", "2", str(seg))
        segs.append(seg)
        sc = A[i:j + 1].lower(); cues = {}
        for name, pats in CUES.get(n, {}).items():
            for pat in pats:
                m = re.search(pat if pat.startswith("\\b") else re.escape(pat), sc)
                if m:
                    cues[name] = round(max(0.1, t0[i + m.start()] + off - 0.25), 2); break
        # subtitles: chunks of up to ~7 words, broken at punctuation
        words = [(mm.start() + i, mm.end() + i - 1) for mm in re.finditer(r"\S+", A[i:j + 1])]
        subs, chunk = [], []
        for w in words:
            chunk.append(w)
            txt = A[chunk[0][0]:w[1] + 1]
            if len(chunk) >= 7 or re.search(r"[.!?:,;–]$|\.\.\.$", txt) and len(chunk) >= 3:
                subs.append((t0[chunk[0][0]] + off, t1[w[1]] + off, txt)); chunk = []
        if chunk:
            subs.append((t0[chunk[0][0]] + off, t1[chunk[-1][1]] + off, A[chunk[0][0]:chunk[-1][1] + 1]))
        plan["scenes"][str(n)] = {"d": D, "cues": cues, "subs": subs}
        print(f"  scene {n}: {D:5.1f}s  cues {cues}")
    (od / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    (od / "seglist.txt").write_text("".join(f"file '{s.name}'\n" for s in segs))
    ff("-f", "concat", "-safe", "0", "-i", str(od / "seglist.txt"), "-c", "copy", str(od / "voice.wav"))
    print(lang, "narration", round(dur(od / "voice.wav"), 1), "s")


def ass_time(t):
    t = max(0, t); h = int(t // 3600); m = int(t % 3600 // 60); s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def join(lang):
    od = HERE / "out2" / lang
    plan = json.loads((od / "plan.json").read_text(encoding="utf-8"))
    font = "Segoe UI Semibold" if lang == "en" else "Nirmala UI"
    lines, T = [], 0.0
    parts = []
    for n in plan["order"]:
        s = plan["scenes"][str(n)]; D = s["d"]
        clip = od / f"f{n}.mp4"
        ff("-i", str(od / f"scene{n}.mp4"), "-vf", f"fade=t=in:st=0:d=0.35,fade=t=out:st={D-0.35:.2f}:d=0.35,trim=0:{D},setpts=PTS-STARTPTS",
           "-r", "25", "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p", str(clip))
        parts.append(clip)
        sb = s["subs"]
        for k, (a, b, txt) in enumerate(sb):
            txt = txt.replace("Momentum Hunt dot com", "momemtumhunt.com").replace("Momentum", "Momemtum")
            nxt = sb[k + 1][0] - 0.04 if k + 1 < len(sb) else D - 0.05      # never two lines at once
            lines.append(f"Dialogue: 0,{ass_time(T+a)},{ass_time(T+max(a+0.3, min(b+0.35, nxt)))},Cap,,0,0,0,,{txt}")
        T += D
    (od / "vlist.txt").write_text("".join(f"file '{p.name}'\n" for p in parts))
    ff("-f", "concat", "-safe", "0", "-i", str(od / "vlist.txt"), "-c", "copy", str(od / "video.mp4"))
    ass = od / "subs.ass"
    ass.write_text("[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\nWrapStyle: 0\n\n[V4+ Styles]\n"
                   "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                   f"Style: Cap,{font},46,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,0,0,3,14,0,2,160,160,34,1\n\n"
                   "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n" + "\n".join(lines) + "\n", encoding="utf-8")
    tag = {"en": "EN", "te": "TENGLISH"}[lang]
    out = HERE.parent / f"Momemtum-Hunt-explainer-{tag}.mp4"
    # run inside the folder: the path has an apostrophe ("Sunny's"), which ffmpeg's subtitles filter can't take
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", "video.mp4", "-i", "voice.wav", "-map", "0:v", "-map", "1:a",
       "-vf", "subtitles=subs.ass", "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-pix_fmt", "yuv420p", "-r", "25",
       "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest", "-movflags", "+faststart", str(out)],
       check=True, cwd=od)
    small = HERE.parent / f"Momemtum-Hunt-explainer-{tag}-whatsapp.mp4"
    ff("-i", str(out), "-vf", "scale=1280:-2", "-c:v", "libx264", "-preset", "slow", "-crf", "21", "-maxrate", "2500k", "-bufsize", "5000k",
       "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(small))
    print(out.name, round(dur(out), 1), "s |", small.name, round(small.stat().st_size / 1e6, 1), "MB")


if __name__ == "__main__":
    cmd, lang = (sys.argv[1:] + ["", "en"])[:2]
    {"voice": voice, "join": join}.get(cmd, lambda l: print(__doc__))(lang)

"""Render the explainer scenes to MP4 clips, frame by frame on Playwright's fake clock (smooth 30 fps, sharp text).
usage: python record.py <lang> [scene numbers...]      durations come from out/<lang>/durations.json (seconds per scene),
                                                       or the defaults below when there is no voice yet."""
import json, os, subprocess, sys, pathlib, urllib.parse, datetime as dt
from playwright.sync_api import sync_playwright

HERE = pathlib.Path(__file__).parent
FPS = 25            # = the background animation's 40 ms step, so every frame moves (30 fps made it judder)
DEFAULT = {1: 14, 2: 28, 3: 24, 4: 22, 5: 16, 6: 40, 7: 26, 8: 22}
M = dict(login=[305.9 / 388, 34 / 858], user=[194 / 388, 257 / 858, 72 / 388], pass_=[194 / 388, 311 / 858, 72 / 388], btn=[194 / 388, 396 / 858])
M["pass"] = M.pop("pass_")

# dashboard scene: hide capital / lots, then walk an orange highlight over the parts the voice talks about
DASH_PREP = r"""
(()=>{const fix=()=>{document.querySelectorAll('.ccard .mut').forEach(e=>{if(/Capital/.test(e.textContent))e.textContent='Trading with us since 1 Sep 2026'});
  document.querySelectorAll('.card').forEach(c=>{const k=c.querySelector('.k');if(k&&/Return on capital/i.test(k.textContent))c.style.display='none'});
  const g=document.querySelector('#me .grid');if(g)g.style.gridTemplateColumns='repeat(4,1fr)'};
  fix();new MutationObserver(fix).observe(document.body,{childList:true,subtree:true});
  const hl=document.createElement('div');hl.style.cssText='position:fixed;z-index:99;border:4px solid #ff8a3d;border-radius:20px;pointer-events:none;box-shadow:0 0 0 9999px rgba(0,0,0,.45),0 0 40px rgba(255,91,31,.7);opacity:0';
  const lb=document.createElement('div');lb.style.cssText='position:fixed;z-index:100;font:800 26px Segoe UI;color:#fff;background:linear-gradient(135deg,#ff5b1f,#ff9f43);padding:10px 22px;border-radius:14px;box-shadow:0 10px 30px rgba(255,91,31,.5);opacity:0;white-space:nowrap';
  document.body.append(hl,lb);
  const box=f=>{const els=f();if(!els.length)return null;let r=null;for(const e of els){const b=e.getBoundingClientRect();r=r?{l:Math.min(r.l,b.left),t:Math.min(r.t,b.top),r:Math.max(r.r,b.right),b:Math.max(r.b,b.bottom)}:{l:b.left,t:b.top,r:b.right,b:b.bottom}}return r};
  const q=s=>[...document.querySelectorAll(s)], card=t=>q('.card').filter(c=>{const k=c.querySelector('.k');return k&&k.textContent.trim().startsWith(t)});
  const D=window.__D, C=window.__C||{}, cu=(n,f)=>(C[n]!=null?C[n]:f*D)/D;
  const STEPS=[[0.00,0,null,''],[cu('kpi',.06),0,()=>[document.querySelector('#me .grid')],'Today · this month · since start'],
    [cu('pos',.26),0,()=>card('Open positions').concat(card('Closed')),'Open & closed trades - live'],
    [cu('month',.44),520,()=>card('Daily P&L').concat(card('Month by month'),card('Recent trades')),'Month by month & recent trades'],
    [cu('market',.60),520,()=>card('Market').slice(0,1),'NIFTY, SENSEX & more'],[cu('movers',.70),520,()=>card('Top movers'),'Top gainers & losers'],
    [cu('events',.80),520,()=>card('Market events'),'Holidays & expiry days'],[cu('news',.90),520,()=>card('Market news'),'Latest market news']];
  const T0=performance.now();let cur={l:0,t:0,r:0,b:0},sy=0;
  function tick(){const f=(window.__REC?window.__T:(performance.now()-T0)/1000)/D;let s=STEPS[0];for(const x of STEPS)if(f>=x[0])s=x;
    const ty=s[1];sy+=(ty-sy)*.10;scrollTo(0,sy);
    const r=s[2]&&box(s[2]);if(r){const P=10;for(const k of ['l','t','r','b'])cur[k]+=((k==='l'||k==='t'?r[k]-P:r[k]+P)-cur[k])*(cur.r?0.14:1);
      hl.style.left=cur.l+'px';hl.style.top=cur.t+'px';hl.style.width=(cur.r-cur.l)+'px';hl.style.height=(cur.b-cur.t)+'px';
      hl.style.opacity=Math.min(1,+hl.style.opacity+.08);lb.textContent=s[3];lb.style.opacity=hl.style.opacity;
      const lt=cur.b+16<1030?cur.b+16:cur.t-62;lb.style.left=Math.max(10,Math.min(1900-lb.offsetWidth,cur.l))+'px';lb.style.top=lt+'px'}
    else{hl.style.opacity=Math.max(0,+hl.style.opacity-.08);lb.style.opacity=hl.style.opacity}
    if(!window.__REC)requestAnimationFrame(tick)}window.__hlTick=tick;tick()})();
"""


def render(page, url, seconds, out, prep=None, cues=None):
    page.goto(url)
    page.wait_for_timeout(50)
    page.clock.run_for(2500)                      # let fetches / first paint settle (frozen fake time otherwise)
    if prep:
        page.evaluate(f"window.__D={seconds};window.__C={json.dumps(cues or {})}")
        page.evaluate(prep)
    page.evaluate("document.fonts.ready")
    n = int(round(seconds * FPS))
    ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "mjpeg", "-i", "-",
                           "-c:v", "libx264", "-preset", "medium", "-crf", "15", "-pix_fmt", "yuv420p", "-r", str(FPS), str(out)],
                          stdin=subprocess.PIPE)
    for i in range(n):
        page.clock.run_for(int(1000 / FPS))
        # every animation gets the exact time of this video frame (no browser-clock drift)
        page.evaluate(f"window.__T={i / FPS:.4f};window.__bgfxTick&&__bgfxTick();window.__tick&&__tick();window.__hlTick&&__hlTick()")
        ff.stdin.write(page.screenshot(type="jpeg", quality=92))
    ff.stdin.close(); ff.wait()
    print(f"  {out.name}: {seconds:.1f}s, {n} frames")


def main():
    lang = sys.argv[1] if len(sys.argv) > 1 else "en"
    only = [int(x) for x in sys.argv[2:] if x.isdigit()]
    od = HERE / "out2" / lang; od.mkdir(parents=True, exist_ok=True)
    plan = json.load(open(od / "plan.json", encoding="utf-8"))["scenes"]
    dur = {int(k): v["d"] for k, v in plan.items()}
    CUE = {int(k): v["cues"] for k, v in plan.items()}
    base = (HERE / "scenes.html").as_uri()
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", args=["--force-color-profile=srgb"])
        for s in sorted(dur):
            if only and s not in only:
                continue
            ctx = b.new_context(viewport=dict(width=1920, height=1080), device_scale_factor=1)
            ctx.add_init_script("window.__REC=true")
            pg = ctx.new_page()
            pg.clock.install(time=dt.datetime(2026, 12, 18, 14, 5, 12, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30))))
            out = od / f"scene{s}.mp4"
            if s == 6:
                render(pg, "http://localhost:8799/dashboard", dur[s], out, DASH_PREP, CUE[s])
            else:
                q = f"?s={s}&d={dur[s]}&c={urllib.parse.quote(json.dumps(CUE[s]))}" + (f"&m={urllib.parse.quote(json.dumps(M))}" if s == 5 else "")
                render(pg, base + q, dur[s], out)
            ctx.close()
        b.close()


if __name__ == "__main__":
    main()

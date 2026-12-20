import json, subprocess, sys
from PIL import Image, ImageDraw
lang,tag=sys.argv[1],sys.argv[2]
plan=json.load(open(f'out2/{lang}/plan.json',encoding='utf-8')); T=0; start={}
for n in plan['order']: start[n]=T; T+=plan['scenes'][str(n)]['d']
picks=[(1,'dash',1.0),(2,'order',1.5),(2,'late',0.9),(4,'entry',1.0),(4,'trail',2.0),(5,'login',1.0),(5,'pass',1.2),(6,'kpi',1.0),(6,'month',1.2),(6,'movers',1.0),(6,'news',1.0),(8,'s2',1.0),(8,'s4',1.2),(7,'paper',0),(7,'url',1.0)]
ims=[]
for n,c,dl in picks:
    t=start[n]+(plan['scenes'][str(n)]['cues'].get(c,2)+dl if c!='paper' else 3)
    f=f'chk.jpg'
    subprocess.run(['ffmpeg','-y','-loglevel','error','-ss',f'{t:.2f}','-i',f'../Momemtum-Hunt-explainer-{tag}.mp4','-frames:v','1','-vf','scale=640:-1',f],check=True)
    im=Image.open(f).copy(); ImageDraw.Draw(im).text((8,8),f'scene {n} @ {c} {t:.1f}s',fill=(255,255,0)); ims.append(im)
sheet=Image.new('RGB',(1920,360*5))
for i,im in enumerate(ims): sheet.paste(im,((i%3)*640,(i//3)*360))
sheet.save(f'chk_{lang}.jpg',quality=85)

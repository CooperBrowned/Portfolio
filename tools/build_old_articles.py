import re, os, sys, html
from PIL import Image
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
SRC=r'C:/Users/coope/Desktop/Archive/Portfolio/src/pages/'
ASSETS=r'C:/Users/coope/Desktop/Archive/Portfolio/src/assets/'
SITE=r'C:/Users/coope/Desktop/cooperbrown.org/site/'
MAP=[ # old page, section, slug, title on new site
 ("Aerodynamic Guided Parachute","projects","guided-payload","Guided payload"),
 ("Invincible Aerostructures","notes","carbon-over-printed-cores","Carbon fiber over 3D-printed cores"),
 ("Autonomous Drone Software","projects","flying-wing","Autonomous flying wing"),
 ("L1 High Power Rocket","projects","mach-burrito","Mach Burrito"),
 ("Highest Performing Truss","projects","truss","ENES102 truss"),
 ("OTV Robot Finalist","projects","otv","ENES100 OTV"),
]
# Sentences cut from the old articles: progress/status talk that no longer applies.
CUT=[
 " My next steps will be to use a stabilizer in the carbon fiber so I can cut it to shape while it is still a fabric, and the use of a completely smooth peel ply to achieve a good surface finish with no post processing (no sanding or clear coat).",
 " It is current awaiting flight trials.",
 ", so far in flight tests we have been unable to demonstrate control. I am currently switching the system to a brushless motor system to improve response time and create better control.",
]
# Captions for figures that had none in the old site
CAPTIONS = {('notes/carbon-over-printed-cores', 1): 'Vacuum bagging a layup', ('notes/carbon-over-printed-cores', 4): 'A flat carbon fiber test panel', ('notes/carbon-over-printed-cores', 7): 'Printed cores wrapped in carbon', ('projects/flying-wing', 3): 'The wing in Fusion 360', ('projects/guided-payload', 1): 'Concept of operations', ('projects/otv', 1): 'CAD model with every part labelled', ('projects/truss', 1): 'Early design drawing', ('projects/truss', 2): 'Members laid out before glue-up', ('projects/truss', 3): 'Clamped for glue-up', ('projects/truss', 4): 'Load against displacement from the test', ('projects/truss', 5): 'Final design. The boxed gusset plate is where it failed', ('projects/truss', 6): 'The split gusset plate'}

def cut(p):
    for c in CUT:
        p=p.replace(c, '.' if c.startswith(',') else '')
    return p
OLDLINK={old:f'/{sec}/{slug}/' for old,sec,slug,_ in MAP}
def iso(d):
    m,dd,y=d.split('-'); return f'{y}-{int(m):02d}-{int(dd):02d}'
def parse(name):
    s=open(SRC+name+'.astro',encoding='utf-8').read()
    front=s.split('---')[1]
    imports=dict(re.findall(r'import\s+(\w+)\s+from\s+"\.\./assets/([^"]+)"',front))
    main=s[s.index('<main'):s.index('</main>')]
    toks=[]
    for m in re.finditer(r'<Textbox\s+headertext="(.*?)"\s+datetext="(.*?)"',main,re.S): toks.append((m.start(),'h',m.group(1),m.group(2)))
    for m in re.finditer(r'<div class="textbox-header">(.*?)</div>\s*<div class="textbox-date">(.*?)</div>',main,re.S): toks.append((m.start(),'h',m.group(1).strip(),m.group(2).strip()))
    for m in re.finditer(r'<(section|div) class="(body-text|beside-image-text)"[^>]*>(.*?)</\1>',main,re.S):
        if '<Image' not in m.group(3): toks.append((m.start(),'p',' '.join(m.group(3).split())))
    for m in re.finditer(r'<Image[^>]*src=\{(\w+)\}[^>]*/>(.*?)</div>',main,re.S):
        before=main[:m.start()]
        below=before.rfind('class="text-below-image"'); beside=before.rfind('class="text-beside-image"')
        cap=' '.join(re.sub(r'<[^>]+>','',m.group(2)).split()) if below>beside else ''
        toks.append((m.start(),'img',imports[m.group(1)],cap))
    toks.sort()
    return [t[1:] for t in toks]
def fixlinks(p):
    def r(m):
        href=m.group(2)
        for old,new in OLDLINK.items():
            if href==('/'+old): href=new
        return f'<a href="{href}">'
    return re.sub(r"<a href=(['\"])(.*?)\1>",r,p)
def img_out(src,slug,k):
    im=Image.open(ASSETS+src)
    if im.mode in ('RGBA','LA','P'):
        im=im.convert('RGBA'); bg=Image.new('RGB',im.size,'white'); bg.paste(im,mask=im.split()[3]); im=bg
    im=im.convert('RGB'); im.thumbnail((1400,1400),Image.LANCZOS)
    name=f'{k:02d}.jpg'; im.save(f'{SITE}{slug}/{name}',quality=80,optimize=True,progressive=True)
    return name, im.size
HEAD='''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title} · Cooper Brown</title>
  <link rel="icon" href="/favicon.png">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500&family=IBM+Plex+Sans:wght@400;500;600&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="/style.css">
</head>
<body>
<div class="sheet">

  <header class="top">
    <a class="name" href="/">Cooper Brown</a>
    <nav>
      <a href="{back}">← All {section}</a>
    </nav>
  </header>

  <article class="article">
    <h1>{title}</h1>
'''
for n,(old,section,slug0,title) in enumerate(MAP,1):
    slug=f'{section}/{slug0}'
    os.makedirs(f'{SITE}{slug}',exist_ok=True)
    toks=parse(old); body=[]; fig=0; k=0; i=0; first_date=None; last_date=None
    while i<len(toks):
        t=toks[i]
        if t[0]=='h':
            d=iso(t[2]); first_date=first_date or d; last_date=d
            body.append(f'    <h2><span>{html.escape(t[1].title() if t[1].isupper() else t[1])}</span><time datetime="{d}">{d}</time></h2>')
            i+=1
        elif t[0]=='p':
            body.append(f'    <p>{fixlinks(cut(t[1]))}</p>'); i+=1
        else:
            row=[]
            while i<len(toks) and toks[i][0]=='img' and len(row)<2: row.append(toks[i]); i+=1
            figs=[]
            for _,src,cap in row:
                k+=1; fig+=1; name,(w,h)=img_out(src,slug,k)
                cap = cap or CAPTIONS.get((slug.strip('/'), fig), '')
                c=f'<figcaption>Fig. {fig}{" — "+html.escape(cap) if cap else ""}</figcaption>'
                figs.append(f'<figure><img src="{name}" alt="{html.escape(cap)}" width="{w}" height="{h}" loading="lazy">{c}</figure>')
            body.append(f'    <div class="figrow n{len(figs)}">'+''.join(figs)+'</div>')
    meta=''
    out=HEAD.format(title=html.escape(title),back=f'/{section}/',section=section)+meta+'\n'+'\n'.join(body)+f'''
  </article>

  <footer class="titleblock">
    <div class="tb-cell tb-wide"><span>Title</span>{html.escape(title)}</div>
    <div class="tb-cell"><span>Drawn</span>C. Brown</div>
    <div class="tb-cell"><span>Back</span><a href="/">cooperbrown.org</a></div>
    <div class="tb-cell"><span>Contact</span><a href="mailto:cooper@cooperbrown.org">cooper@cooperbrown.org</a></div>
    <div class="tb-cell"><span>Rev</span>{last_date[:7]}</div>
    <div class="tb-cell"><span>Section</span><a href="/{section}/">{section.title()}</a></div>
  </footer>

</div>
</body>
</html>
'''
    open(f'{SITE}{slug}/index.html','w',encoding='utf-8',newline='\n').write(out)
    print(slug, fig,'figs')

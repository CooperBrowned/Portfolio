import re, json, sys, os
SRC=r'C:/Users/coope/Desktop/Archive/Portfolio/src/pages/'
PAGES=["Aerodynamic Guided Parachute","Autonomous Drone Software","Highest Performing Truss","Invincible Aerostructures","L1 High Power Rocket","OTV Robot Finalist"]
def parse(name):
    s=open(SRC+name+'.astro',encoding='utf-8').read()
    front=s.split('---')[1]
    imports=dict(re.findall(r'import\s+(\w+)\s+from\s+"\.\./assets/([^"]+)"',front))
    title=re.search(r'<div class="text-container">\s*(.*?)\s*</div>',s,re.S).group(1).strip()
    cover=re.search(r'url\("\.\./assets/([^"]+)"\)',s); cover=cover and cover.group(1)
    main=s[s.index('<main'):s.index('</main>')]
    toks=[]
    for m in re.finditer(r'<Textbox\s+headertext="(.*?)"\s+datetext="(.*?)"',main,re.S): toks.append((m.start(),'h',m.group(1),m.group(2)))
    for m in re.finditer(r'<div class="textbox-header">(.*?)</div>\s*<div class="textbox-date">(.*?)</div>',main,re.S): toks.append((m.start(),'h',m.group(1).strip(),m.group(2).strip()))
    for m in re.finditer(r'<(section|div) class="(body-text|beside-image-text)"[^>]*>(.*?)</\1>',main,re.S): toks.append((m.start(),'p',m.group(3).strip()))
    for m in re.finditer(r'<Image[^>]*src=\{(\w+)\}[^>]*/>(.*?)</div>',main,re.S):
        cap=re.sub(r'<[^>]+>','',m.group(2)).strip()
        toks.append((m.start(),'img',imports[m.group(1)],cap))
    toks.sort()
    # drop paragraphs that are containers of others (nested match) -- keep innermost
    out=[]
    for t in toks:
        if t[1]=='p' and '<Image' in t[2]: continue
        out.append(t[1:])
    return dict(name=name,title=title,cover=cover,tokens=out)
if __name__=='__main__':
    for n in PAGES:
        d=parse(n); print('=====',n,'|',d['title'],'|',d['cover'])
        for t in d['tokens']:
            print(' ',t[0], ' | '.join(x[:110].replace('\n',' ') for x in t[1:]))

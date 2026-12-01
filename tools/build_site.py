"""Fill in the generated parts of the site from content/site.json.

    python -I tools/build_site.py

The pages themselves are ordinary hand-edited HTML. This script only rewrites the regions
between <!-- build:NAME --> and <!-- /build:NAME --> markers, and writes sitemap.xml and robots.txt:

  index.html            featured (project cards), recent-notes, project-count
  projects/index.html   all-projects
  notes/index.html      all-notes
  every page            head (description, canonical, Open Graph, JSON-LD), inserted after <title> if missing
  project pages         project-notes (notes that list the project in "related"), before </article>
  note pages            note-context (date + related projects), after </h1>
"""
import html, json, os, re

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
SITE = os.path.join(ROOT, 'site')
DATA = json.load(open(os.path.join(ROOT, 'content', 'site.json'), encoding='utf-8'))
BASE = DATA['site']
PROJECTS = sorted(DATA['projects'], key=lambda p: p['sort'], reverse=True)
NOTES = sorted(DATA['notes'], key=lambda n: n['date'], reverse=True)
BY_SLUG = {p['slug']: p for p in PROJECTS}
HOME_NOTES = 5
HOME_DESCRIPTION = ("Cooper Brown, aerospace engineering student at the University of Maryland. "
                    "Rockets, sUAS, flight hardware, and notes on how they were built.")


def text(s):
    """HTML snippet -> plain text for meta tags."""
    return html.unescape(re.sub(r'<[^>]+>', '', s)).replace('\xa0', ' ')


def card(p):
    m = p['media']
    if 'video' in m:
        media = (f'<video src="{m["video"]}" poster="{m["poster"]}" width="800" height="600" autoplay muted loop '
                 f'playsinline preload="metadata" aria-label="{html.escape(m["alt"])}"></video>')
    else:
        media = f'<img src="{m["img"]}" alt="{html.escape(m["alt"])}" width="800" height="600" loading="lazy">'
    links = []
    if p.get('page'):
        links.append(f'<a class="more" href="/projects/{p["slug"]}/">Read more →</a>')
    links += [f'<a class="more" href="{l["href"]}">{l["label"]}</a>' for l in p.get('links', [])]
    return ('      <li>\n'
            f'        {media}\n'
            f'        <div class="meta"><span>{p["year"]}</span><h3>{p["title"]}</h3></div>\n'
            f'        <p>{p["summary"]}</p>\n'
            + (f'        <div class="links">{"".join(links)}</div>\n' if links else '')
            + '      </li>')


def note_row(n):
    return ('      <li>\n'
            f'        <time datetime="{n["date"]}">{n["date"]}</time>\n'
            f'        <div><h3><a href="/notes/{n["slug"]}/">{n["title"]}</a></h3><p>{n["summary"]}</p></div>\n'
            '      </li>')


def fill(page, name, body):
    pat = re.compile(rf'(<!-- build:{name} -->).*?(<!-- /build:{name} -->)', re.S)
    if not pat.search(page):
        raise SystemExit(f'missing <!-- build:{name} --> marker')
    return pat.sub(lambda m: m.group(1) + '\n' + body + '\n' + m.group(2), page)


def put(page, name, body, after=None, before=None):
    """Fill a region, creating it next to `after`/`before` (a literal string) if it isn't there yet."""
    if f'<!-- build:{name} -->' not in page:
        block = f'<!-- build:{name} --><!-- /build:{name} -->'
        if after:
            i = page.index(after) + len(after)
            page = page[:i] + '\n  ' + block + page[i:]
        else:
            i = page.index(before)
            page = page[:i] + block + '\n' + page[i:]
    return fill(page, name, body)


def first_image(page, url_path):
    m = re.search(r'<article.*?(?:poster|src)="([^"]+\.(?:jpg|png))"', page, re.S)
    if not m:
        return f'{BASE}/img/portrait.jpg'
    src = m.group(1)
    return BASE + (src if src.startswith('/') else url_path + src)


def head(title, desc, url_path, image, kind, date=None):
    url = BASE + url_path
    tags = [
        f'<meta name="description" content="{html.escape(desc)}">',
        f'<link rel="canonical" href="{url}">',
        f'<meta property="og:type" content="{kind}">',
        f'<meta property="og:title" content="{html.escape(title)}">',
        f'<meta property="og:description" content="{html.escape(desc)}">',
        f'<meta property="og:url" content="{url}">',
        f'<meta property="og:image" content="{image}">',
        '<meta name="twitter:card" content="summary_large_image">',
        '<script src="/zoom.js" defer></script>',
    ]
    if kind == 'article':
        ld = {'@context': 'https://schema.org', '@type': 'TechArticle', 'headline': title.split(' · ')[0], 'description': desc,
              'image': image, 'url': url, 'author': {'@type': 'Person', 'name': 'Cooper Brown', 'url': BASE + '/'}}
        if date:
            ld['datePublished'] = date
        tags.append('<script type="application/ld+json">' + json.dumps(ld, ensure_ascii=False) + '</script>')
    return '\n'.join('  ' + t for t in tags)


def edit(rel, fn):
    path = os.path.join(SITE, rel)
    page = open(path, encoding='utf-8').read()
    new = fn(page)
    if new != page:
        open(path, 'w', encoding='utf-8', newline='\n').write(new)
    print('ok ', rel)


urls = []

# Home
def home(page):
    feat = sorted([p for p in PROJECTS if p.get('featured')], key=lambda p: p['featured'])
    page = fill(page, 'featured', '\n'.join(card(p) for p in feat))
    page = fill(page, 'recent-notes', '\n'.join(note_row(n) for n in NOTES[:HOME_NOTES]))
    page = fill(page, 'project-count', f'All {len(PROJECTS)} projects →')
    page = fill(page, 'note-count', f'All {len(NOTES)} notes →')
    return put(page, 'head', head('Cooper Brown', HOME_DESCRIPTION, '/', f'{BASE}/img/portrait.jpg', 'website'),
               after='</title>')
edit('index.html', home)
urls.append('/')

# Index pages
edit('projects/index.html', lambda page: put(fill(page, 'all-projects', '\n'.join(card(p) for p in PROJECTS)), 'head',
     head('Projects · Cooper Brown', 'Every project by Cooper Brown: rockets, sUAS, machines and tools, newest first.',
          '/projects/', f'{BASE}{PROJECTS[0]["media"].get("poster") or PROJECTS[0]["media"]["img"]}', 'website'),
     after='</title>'))
edit('notes/index.html', lambda page: put(fill(page, 'all-notes', '\n'.join(note_row(n) for n in NOTES)), 'head',
     head('Notes · Cooper Brown', 'Techniques, tests and how-tos from Cooper Brown\'s projects, with the settings that worked.',
          '/notes/', f'{BASE}/img/portrait.jpg', 'website'), after='</title>'))
urls += ['/projects/', '/notes/']

# Project pages
for p in PROJECTS:
    if not p.get('page'):
        continue
    path = f'/projects/{p["slug"]}/'
    mine = [n for n in NOTES if p['slug'] in n.get('related', [])]
    body = ''
    if mine:
        body = ('    <h2><span>Notes from this project</span></h2>\n    <ul class="notes-list">\n'
                + '\n'.join(note_row(n) for n in mine) + '\n    </ul>')
    def proj(page, p=p, path=path, body=body):
        page = put(page, 'project-notes', body, before='  </article>')
        return put(page, 'head', head(f'{text(p["title"])} · Cooper Brown', p['description'], path,
                                      first_image(page, path), 'article'), after='</title>')
    edit(f'projects/{p["slug"]}/index.html', proj)
    urls.append(path)

# Note pages
for n in NOTES:
    path = f'/notes/{n["slug"]}/'
    rel = [BY_SLUG[s] for s in n.get('related', [])]
    ctx = f'<span>Note</span><time datetime="{n["date"]}">{n["date"]}</time>'
    for r in rel:
        href = f'/projects/{r["slug"]}/' if r.get('page') else '/projects/'
        ctx += f'<span>Part of <a href="{href}">{r["title"]}</a></span>'
    def note(page, n=n, path=path, ctx=ctx):
        page = put(page, 'note-context', f'    <p class="context">{ctx}</p>', after='</h1>')
        return put(page, 'head', head(f'{text(n["title"])} · Cooper Brown', n['description'], path,
                                      first_image(page, path), 'article', n['date']), after='</title>')
    edit(f'notes/{n["slug"]}/index.html', note)
    urls.append(path)

open(os.path.join(SITE, 'sitemap.xml'), 'w', encoding='utf-8', newline='\n').write(
    '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
    + ''.join(f'  <url><loc>{BASE}{u}</loc></url>\n' for u in urls) + '</urlset>\n')
open(os.path.join(SITE, 'robots.txt'), 'w', encoding='utf-8', newline='\n').write(
    f'User-agent: *\nAllow: /\n\nSitemap: {BASE}/sitemap.xml\n')
print(len(urls), 'urls in sitemap.xml')

# cooperbrown.org

Plain HTML + CSS, no framework, no build step. Everything that gets deployed is in `site/`.

```
site/
  index.html     the whole site
  style.css
  img/           downscaled photos (keep each under ~300 KB); project images in img/p/ at 800x600
  media/         muted looping MP4s (H.264, 800x600, ~10 s, a few MB at most) + poster JPGs
  favicon.png
  _redirects     old 2024 Astro URLs -> new project pages (Cloudflare reads this)
  projects/      one folder per article page (index.html + its images/clips)
  docs/          PDFs linked from the site (each under 25 MB, Cloudflare's per-file limit)
  _headers       basic security headers
```

## Projects and notes
- **Project:** a thing built (a rocket, a machine). Card on `/projects/`, optional page at `/projects/<slug>/`.
- **Note:** a technique, test or how-to someone else could reuse. Listed on `/notes/`, page at `/notes/<slug>/`. A note can belong to several projects (`related`).
- `content/site.json` lists every project and note once. `featured` (1–6) puts a project on the home page in that order; everything else only shows on `/projects/`.
- After any change, run `python -I tools/build_site.py`. It rewrites the card and note lists, each page's `<head>` tags (description, canonical, Open Graph, JSON-LD), the "Notes from this project" block on project pages, `sitemap.xml` and `robots.txt`. It only touches the regions between `<!-- build:… -->` markers, so the rest of each page is safe to hand-edit.
- **New note:** copy `site/notes/uv-laser-cutting-carbon-fiber/` to `site/notes/<slug>/`, rewrite it, add an entry under `notes` in `site.json`, run the build. Give it a title and slug that match what someone would search for.
- `tools/build_old_articles.py` regenerates the pages converted from the 2024 site. Run `build_site.py` after it.
- Media helpers: `tools/make_loop.py` (muted MP4 loop + poster), `tools/make_cnc_media.py`.

## Preview locally
```
cd site
python -m http.server 8787
```
Open http://localhost:8787

## Résumé
- `site/resume.pdf` is a copy of `G:\My Drive\Resume_CooperBrown.docx` with the phone number removed. Re-export it when the résumé changes.
- `photos-unused/` holds photos taken off the site (L2 shots, old figure strip). It isn't deployed. Project thumbnails are in `site/img/p/` (800×600).

## Deploy
Cloudflare Pages builds from the GitHub repo `CooperBrowned/Portfolio` (public). Pushing to `main` deploys. Pages settings: framework preset None, build command empty, output directory `site`.

1. `python -I tools/build_site.py`
2. Commit and push. Everything committed is public; `source-media/`, `photos-unused/` and `NOTES.md` are gitignored.

A failed build leaves the previous deploy live.

## After deploying
Add the site in Google Search Console (Domain property, verified with a DNS TXT record in Cloudflare) and submit `https://cooperbrown.org/sitemap.xml`. That's what gets new notes indexed quickly.

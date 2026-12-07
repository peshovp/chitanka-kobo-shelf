import os, io, json, re, time, shutil, zipfile, threading, requests
from flask import Flask, request, jsonify, render_template_string, send_file, redirect
from bs4 import BeautifulSoup
from xml.sax.saxutils import escape

app = Flask(__name__)
BOOKS_DIR, QUEUE_FILE, INDEX_CACHE, GENRES_CACHE = "/books/e-books", "/app/kobo_queue.json", [], []
S = requests.Session()
S.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Firefox/128.0", "Referer": "https://chitanka.info"})
ST = {"run": False, "stop": False, "cur": 0, "tot": 0, "cov": 0, "skp": 0, "logs": []}

def log(m):
    ST["logs"].append(m)
    if len(ST["logs"]) > 200: ST["logs"].pop(0)

def clean(s): return re.sub(r'[<>:"/\\|?*]', '', s).strip().rstrip('.') or "Book"

def scan_books():
    global INDEX_CACHE, GENRES_CACHE
    items, gset = [], set()
    if not os.path.exists(BOOKS_DIR): return
    for root, _, files in os.walk(BOOKS_DIR):
        for f in files:
            if f.lower().endswith(".epub"):
                fp = os.path.join(root, f)
                rp = os.path.relpath(fp, BOOKS_DIR)
                pts = rp.split(os.sep)
                author = pts[0] if len(pts) > 1 else "Неизвестен автор"
                raw_t = parts[-2] if (parts := pts) and len(parts) > 2 else os.path.splitext(f)[0]
                title = re.sub(r"^\(неизвестен автор\)\s*-\s*", "", raw_t, flags=re.IGNORECASE)
                has_cov = os.path.exists(os.path.join(root, "cover.jpg"))
                genres = []
                opf_p = os.path.join(root, "metadata.opf")
                if os.path.exists(opf_p):
                    try:
                        txt = open(opf_p, "r", encoding="utf-8", errors="ignore").read()
                        tm = re.search(r"<dc:title>([\s\S]*?)</dc:title>", txt)
                        am = re.search(r"<dc:creator[^>]*>([\s\S]*?)</dc:creator>", txt)
                        if tm and tm.group(1).strip(): title = tm.group(1).strip()
                        if am and am.group(1).strip(): author = am.group(1).strip()
                        genres = re.findall(r"<dc:subject>(.*?)</dc:subject>", txt)
                        for g in genres: gset.add(g)
                    except Exception: pass
                items.append({"id": rp, "author": author, "title": title, "cov": has_cov, "gen": genres})
    items.sort(key=lambda x: (x["author"].lower(), x["title"].lower()))
    INDEX_CACHE = items
    GENRES_CACHE = sorted(list(gset))
def load_q():
    if os.path.exists(QUEUE_FILE):
        try: return json.load(open(QUEUE_FILE, "r", encoding="utf-8"))
        except Exception: pass
    return []

def save_q(q): json.dump(q, open(QUEUE_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

def pack_epub(ep):
    fld = os.path.dirname(ep)
    cov, opf = os.path.join(fld, "cover.jpg"), os.path.join(fld, "metadata.opf")
    if not os.path.exists(cov) and not os.path.exists(opf): return ep
    mem = io.BytesIO()
    with zipfile.ZipFile(ep, "r") as zin, zipfile.ZipFile(mem, "w", zipfile.ZIP_DEFLATED) as zout:
        oname = next((n for n in zin.namelist() if n.endswith(".opf")), None)
        odir = os.path.dirname(oname) if oname else ""
        for it in zin.infolist():
            if it.filename == "mimetype":
                zout.writestr(it, zin.read(it.filename), compress_type=zipfile.ZIP_STORED)
            elif it.filename == oname:
                raw_opf = zin.read(oname).decode("utf-8", "ignore")
                if os.path.exists(cov) and "kobo-cover-img" not in raw_opf:
                    raw_opf = raw_opf.replace("</metadata>", '  <meta name="cover" content="kobo-cover-img"/>\n  </metadata>')
                    raw_opf = raw_opf.replace("</manifest>", '  <item id="kobo-cover-img" href="kobo_cover.jpg" media-type="image/jpeg" properties="cover-image"/>\n  </manifest>')
                if os.path.exists(opf):
                    ext = open(opf, "r", encoding="utf-8", errors="ignore").read()
                    for tag in ("dc:title", "dc:creator", "dc:description", "dc:date"):
                        m = re.search(rf"<{tag}[^>]*>([\s\S]*?)</{tag}>", ext)
                        if m and m.group(1).strip():
                            if re.search(rf"<{tag}[^>]*>[\s\S]*?</{tag}>", raw_opf):
                                raw_opf = re.sub(rf"<{tag}[^>]*>[\s\S]*?</{tag}>", f"<{tag}>{m.group(1)}</{tag}>", raw_opf, count=1)
                            else:
                                raw_opf = raw_opf.replace("</metadata>", f"  <{tag}>{m.group(1)}</{tag}>\n  </metadata>")
                    for subj in re.findall(r"<dc:subject>(.*?)</dc:subject>", ext):
                        if subj not in raw_opf:
                            raw_opf = raw_opf.replace("</metadata>", f"  <dc:subject>{subj}</dc:subject>\n  </metadata>")
                    for meta_tag in re.findall(r'<meta name="calibre:series[^"]*" content="[^"]*"/>', ext):
                        if meta_tag not in raw_opf:
                            raw_opf = raw_opf.replace("</metadata>", f"  {meta_tag}\n  </metadata>")
                zout.writestr(it.filename, raw_opf.encode("utf-8"))
            else:
                zout.writestr(it, zin.read(it.filename))
        if os.path.exists(cov):
            zout.writestr(f"{odir}/kobo_cover.jpg" if odir else "kobo_cover.jpg", open(cov, "rb").read())
    mem.seek(0)
    return mem
def epub_info(p):
    r = {"url": None, "title": "", "author": ""}
    try:
        with zipfile.ZipFile(p, "r") as z:
            opfs = [f for f in z.namelist() if f.endswith(".opf")]
            if not opfs: return r
            soup = BeautifulSoup(z.read(opfs[0]).decode("utf-8", "ignore"), "html.parser")
            for i in soup.find_all("dc:identifier"):
                m = re.search(r"chitanka\.info/[^0-9]*(\d+)", i.get_text(strip=True))
                if m: r["url"] = "https:" + chr(47)*2 + "chitanka.info" + chr(47) + "text" + chr(47) + m.group(1); break
            if soup.find("dc:title"): r["title"] = soup.find("dc:title").get_text(strip=True)
            if soup.find("dc:creator"): r["author"] = soup.find("dc:creator").get_text(strip=True)
    except Exception: pass
    return r

def web_meta(info):
    m = {"cov": None, "desc": "", "ser": "", "idx": "", "gen": [], "yr": ""}
    try:
        r = S.get(info["url"], timeout=15)
        while r.status_code == 429:
            log("   ⏳ Ограничение 429 – изчакване 15 сек...")
            time.sleep(15)
            if ST["stop"]: return m
            r = S.get(info["url"], timeout=15)
        if r.status_code != 200: log(f"   ⚠ Код {r.status_code}"); return m
        soup = BeautifulSoup(r.text, "html.parser")
        for img in soup.find_all("img"):
            src = img.get("src", "")
            if "book-cover" in src:
                src = ("https:" + src) if src.startswith("//") else (("https://chitanka.info" + src) if src.startswith("/") else src)
                m["cov"] = re.sub(r"\.\d+\.(jpg|png|jpeg)$", lambda x: ".250." + x.group(1), src); break
        if not m["cov"]: log("   ℹ Няма качена корица.")
        sh = soup.find(string=re.compile(r"Серия"))
        if sh and sh.find_parent() and sh.find_parent().find_next_sibling():
            nxt = sh.find_parent().find_next_sibling()
            if nxt.find("a"): m["ser"] = nxt.find("a").get_text(strip=True)
            nm = re.search(r"№\s*(\d+)", nxt.get_text(" ", strip=True))
            if nm: m["idx"] = nm.group(1)
        for a in soup.find_all("a"):
            if "label" in a.get("href", ""):
                g = a.get_text(strip=True)
                if g and g not in ("Жанр", "Характеристика", "Няма") and g not in m["gen"]: m["gen"].append(g)
        ann = soup.find("div", class_=re.compile(r"annotation|book-info"))
        if ann: m["desc"] = ann.get_text("\n", strip=True)
        inf = soup.find(id="info")
        if inf:
            ym = re.search(r"(\d{4})\s*г\.", inf.get_text(" ", strip=True))
            if ym: m["yr"] = ym.group(1)
    except Exception as e: log(f"   ⚠ Грешка: {e}")
    return m

def save_opf(fld, info, m):
    gx = "\n".join([f"    <dc:subject>{escape(g)}</dc:subject>" for g in m["gen"]])
    sx = f'    <meta name="calibre:series" content="{escape(m["ser"])}"/>\n' if m["ser"] else ""
    if m["idx"]: sx += f'    <meta name="calibre:series_index" content="{escape(m["idx"])}"/>\n'
    dx = f"    <dc:date>{escape(m['yr'])}</dc:date>\n" if m["yr"] else ""
    dsx = f"    <dc:description>{escape(m['desc'])}</dc:description>\n" if m["desc"] else ""
    xml = f'<?xml version="1.0" encoding="utf-8"?>\n<package xmlns="http://idpf.org" unique-identifier="uuid_id" version="2.0">\n  <metadata xmlns:dc="http://purl.org" xmlns:opf="http://idpf.org">\n    <dc:title>{escape(info["title"])}</dc:title>\n    <dc:creator opf:role="aut">{escape(info["author"])}</dc:creator>\n    <dc:language>bg</dc:language>\n{dx}{dsx}{gx}\n{sx}  </metadata>\n</package>'
    with open(os.path.join(fld, "metadata.opf"), "w", encoding="utf-8") as f: f.write(xml)

def work(tgt, sub, frc, dly):
    ST.update({"run": True, "stop": False, "cur": 0, "tot": 0, "cov": 0, "skp": 0, "logs": []})
    log(f"🚀 Сканиране на: {tgt}")
    epubs = [(r, f, len([x for x in fs if x.lower().endswith(".epub")])) for r, _, fs in os.walk(tgt) for f in fs if f.lower().endswith(".epub")]
    ST["tot"] = len(epubs); log(f"📚 Намерени {ST['tot']} книги.\n")
    for i, (fld, fn, cnt) in enumerate(epubs, 1):
        if ST["stop"]: log("⏹ Спряно."); break
        ST["cur"] = i; ep = os.path.join(fld, fn)
        if not os.path.exists(ep): continue
        info = epub_info(ep)
        if not info["url"]: ST["skp"] += 1; continue
        wf = fld
        if cnt > 1 and sub and os.path.basename(fld).lower() != clean(info["title"] or os.path.splitext(fn)[0]).lower():
            wf = os.path.join(fld, clean(info["title"] or os.path.splitext(fn)[0]))
            os.makedirs(wf, exist_ok=True)
            try: shutil.move(ep, os.path.join(wf, fn))
            except Exception: continue
        cp, op = os.path.join(wf, "cover.jpg"), os.path.join(wf, "metadata.opf")
        if os.path.exists(cp) and (os.path.exists(op) and not frc): ST["skp"] += 1; continue
        log(f"[{i}/{ST['tot']}] {info['author']} - {info['title']}")
        m = web_meta(info)
        if m["cov"] and not os.path.exists(cp):
            try:
                ir = S.get(m["cov"], timeout=15)
                if ir.status_code == 200 and len(ir.content) > 1000:
                    with open(cp, "wb") as f: f.write(ir.content)
                    ST["cov"] += 1; log("   ✔ Корица изтеглена")
            except Exception as e: log(f"   ⚠ Грешка: {e}")
        save_opf(wf, info, m); time.sleep(dly)
    log(f"\n🏁 ГОТОВО! Корици: {ST['cov']} | Пропуснати: {ST['skp']}"); ST["run"] = False
HTML_MAIN = '''<!doctype html><html lang="bg"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Библиотека & Kobo</title>
<style>
  body{font-family:sans-serif;background:#121212;color:#e0e0e0;margin:0;padding:14px}.w{max-width:1100px;margin:auto}
  .nav{display:flex;gap:10px;margin-bottom:14px}.tab{padding:10px 16px;background:#1e1e1e;border:1px solid #333;border-radius:6px;cursor:pointer;font-weight:bold;color:#aaa}.tab.act{background:#2e7d32;color:#fff;border-color:#2e7d32}
  .box{background:#1e1e1e;padding:15px;border-radius:8px;display:none}.box.act{display:block}.r{margin-bottom:11px;display:flex;flex-wrap:wrap;gap:9px;align-items:center}
  input[type=text],input[type=number],select{background:#2c2c2c;color:#fff;border:1px solid #444;padding:8px;border-radius:5px}
  button{padding:8px 13px;border:0;border-radius:5px;cursor:pointer;font-weight:bold;color:#fff}button:disabled{background:#444}
  .abc{display:flex;flex-wrap:wrap;gap:4px;margin-bottom:12px}.abc span{background:#2a2a2a;padding:5px 9px;border-radius:4px;cursor:pointer;font-size:13px;font-weight:bold}.abc span:hover{background:#2e7d32;color:#fff}
  .g{display:grid;grid-template-columns:1.5fr 1fr;gap:14px}@media(max-width:850px){.g{grid-template-columns:1fr}}
  .p{background:#161616;padding:12px;border-radius:6px;max-height:70vh;overflow-y:auto}
  .bgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:12px}
  .card{background:#1e1e1e;border:1px solid #2e2e2e;border-radius:7px;padding:8px;display:flex;flex-direction:column;justify-content:space-between;text-align:center}.card:hover{border-color:#81c784}
  .cwrap{width:100%;height:175px;background:#262626;border-radius:4px;overflow:hidden;margin-bottom:6px;display:flex;align-items:center;justify-content:center}.cwrap img{width:100%;height:100%;object-fit:cover}
  .nocov{padding:6px;font-size:11px;color:#bbb;font-weight:bold;line-height:1.3}
  .ctitle{font-size:12px;font-weight:bold;color:#fff;margin-bottom:3px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
  .cauth{font-size:11px;color:#81c784;cursor:pointer;margin-bottom:6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .it{display:flex;gap:10px;align-items:center;padding:7px 0;border-bottom:1px solid #262626}.it img{width:42px;height:62px;object-fit:cover;border-radius:3px;background:#222}.m{flex:1;font-size:14px}
  .auth-pill{display:inline-block;background:#252525;padding:6px 10px;margin:4px;border-radius:5px;cursor:pointer;font-size:13px}.auth-pill:hover{background:#2e7d32;color:#fff}
  .stat{background:#262626;padding:10px;border-radius:5px;display:flex;justify-content:space-between;margin-bottom:10px;font-weight:bold}
  #l{background:#0d0d0d;font-family:monospace;font-size:13px;height:380px;overflow-y:auto;padding:10px;border-radius:5px;white-space:pre-wrap;border:1px solid #333}
</style></head><body><div class="w">
<div class="nav"><div class="tab act" id="t1" onclick="sw(1)">📖 Kobo Книжарница</div><div class="tab" id="t2" onclick="sw(2)">🔄 Читанка Метаданни</div><div class="tab" id="t3" onclick="sw(3)">🧹 Дубликати</div></div>
<div class="box act" id="v1">
  <div class="r"><input type="text" id="q" placeholder="Търси заглавие или автор..." oninput="browse(false)" style="flex:1;min-width:180px"><select id="gen" onchange="browse(false)"><option value="">Всички жанрове</option></select><label style="font-size:13px"><input type="checkbox" id="ocov" onchange="browse(false)"> Само с корици</label><button style="background:#1565c0" onclick="rsc()">🔄 Индекс</button></div>
  <div class="abc" id="abc"></div>
  <div class="g"><div class="p"><h4 style="margin-top:0" id="rtitle">📚 Каталог</h4><div id="res">Зареждане...</div></div><div class="p"><h4 style="margin-top:0;color:#81c784">📥 Избрани за Kobo (<span id="qc">0</span>) <small style="color:#aaa;font-weight:normal">| Kobo URL: /kobo</small></h4><div id="que"></div></div></div>
</div>
<div class="box" id="v2">
  <div class="r"><select id="f"><option value="/books/e-books">/books/e-books</option><option value="/books/18+">/books/18+</option><option value="/books/audiobooks">/books/audiobooks</option></select><label>Пауза: <input type="number" id="d" value="2.0" step="0.5" min="0.5" style="width:60px"> сек.</label></div>
  <div class="r"><label><input type="checkbox" id="s" checked> Отделна папка за всяка книга</label><label><input type="checkbox" id="o"> Презапиши съществуващи</label></div>
  <div class="r"><button style="background:#2e7d32" id="b1" onclick="go()">▶ СТАРТ</button><button style="background:#c62828" id="b2" onclick="st()" disabled>⏹ СТОП</button></div>
  <div class="stat"><span id="p">0 / 0</span><span id="c" style="color:#81c784">Корици: 0</span><span id="k" style="color:#ffb74d">Пропуснати: 0</span></div>
  <div id="l">Готовност...</div>
</div>
<div class="box" id="v3">
  <div class="r"><button style="background:#1565c0" onclick="scanDups()">🔍 Сканирай за дубликати</button><button style="background:#ef6c00" onclick="flattenDirs()">📐 Изправи вложените папки</button><button style="background:#c62828;display:none" id="delAllBtn" onclick="delAllDups()">🗑️ Изтрий всички излишни копия (<span id="dupCnt">0</span>)</button><span id="dupStat" style="color:#aaa;font-size:14px"></span></div>
  <div id="dupList" style="max-height:65vh;overflow-y:auto">Натиснете „Сканирай за дубликати“, за да проверите библиотеката...</div>
</div></div><script>
const letters = "АБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЮЯABCDEFGHIJKLMNOPQRSTUVWXYZ".split("");
document.getElementById('abc').innerHTML = letters.map(l=>`<span onclick="pickLet('${l}')">${l}</span>`).join('');
let curOff = 0, curAuth = '', DUP_EXTRA_IDS = [];
function sw(n){for(let i=1;i<=3;i++){document.getElementById('t'+i).className='tab'+(n==i?' act':'');document.getElementById('v'+i).className='box'+(n==i?' act':'');}}
async function loadGen(){const r=await fetch('/api/genres'),d=await r.json();document.getElementById('gen').innerHTML='<option value="">Всички жанрове ('+d.length+')</option>'+d.map(g=>`<option value="${g}">${g}</option>`).join('');}
async function pickLet(l){curAuth='';document.getElementById('q').value='';document.getElementById('gen').value='';document.getElementById('rtitle').innerText='✍️ Автори с буква „'+l+'“';const r=await fetch('/api/authors?l='+encodeURIComponent(l)),d=await r.json();document.getElementById('res').innerHTML=d.length?d.map(a=>`<span class="auth-pill" onclick="pickAuth('${encodeURIComponent(a.name)}')">${a.name} (${a.cnt})</span>`).join(''):'Няма автори с тази буква.';}
async function pickAuth(enc){curAuth=decodeURIComponent(enc);curOff=0;document.getElementById('rtitle').innerText='📚 Книги от '+curAuth;const r=await fetch('/api/browse?author='+enc+'&off=0'),d=await r.json();renderBooks(d.items,false,d.total);}
async function browse(more){if(!more){curOff=0;curAuth='';}const q=document.getElementById('q').value.trim(),g=document.getElementById('gen').value,c=document.getElementById('ocov').checked?'1':'0';const url=curAuth?`/api/browse?author=${encodeURIComponent(curAuth)}&off=${curOff}`:`/api/browse?q=${encodeURIComponent(q)}&g=${encodeURIComponent(g)}&cov=${c}&off=${curOff}`;const r=await fetch(url),d=await r.json();if(!curAuth)document.getElementById('rtitle').innerText=(q||g||c=='1')?`🔍 Намерени (${d.total})`:`📚 Всички книги (${d.total})`;renderBooks(d.items,more,d.total);}
function renderBooks(items,append,total){const el=document.getElementById('res');if(!append)el.innerHTML=items.length?'<div class="bgrid" id="bgrid"></div>':'Няма намерени книги.';const grid=document.getElementById('bgrid');if(grid){const html=items.map(b=>{const escT=b.title.replace(/"/g,'&quot;');const imgTag=b.cov?`<img src="/cov?id=${encodeURIComponent(b.id)}" loading="lazy" onerror="this.outerHTML='<div class=nocov>${escT}</div>'">`:`<div class="nocov">${escT}</div>`;return `<div class="card"><div><div class="cwrap">${imgTag}</div><div class="ctitle" title="${escT}">${b.title}</div><div class="cauth" onclick="pickAuth('${encodeURIComponent(b.author)}')" title="${b.author}">${b.author}</div></div><button style="background:#2e7d32;width:100%;padding:6px;font-size:12px" onclick="add('${encodeURIComponent(b.id)}')">➕ Добави</button></div>`;}).join('');grid.insertAdjacentHTML('beforeend',html);}const ob=document.getElementById('mBtn');if(ob)ob.remove();curOff+=items.length;if(total>curOff)el.insertAdjacentHTML('beforeend',`<div id="mBtn" style="padding:12px 0"><button style="background:#1565c0;width:100%" onclick="browse(true)">⬇️ Зареди още (${curOff} от ${total})</button></div>`);}
async function lq(){const r=await fetch('/api/q'),d=await r.json();document.getElementById('qc').innerText=d.length;document.getElementById('que').innerHTML=d.map(b=>`<div class="it"><img src="/cov?id=${encodeURIComponent(b.id)}" onerror="this.style.visibility='hidden'"><div class="m"><b>${b.title}</b><br><small>${b.author}</small></div><a href="/dl?id=${encodeURIComponent(b.id)}" style="background:#1565c0;color:#fff;padding:7px 10px;border-radius:5px;text-decoration:none;font-weight:bold;font-size:13px;margin-right:5px">Свали</a><button style="background:#c62828" onclick="rem('${encodeURIComponent(b.id)}')">✖</button></div>`).join('');}
async function add(id){await fetch('/api/q',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:decodeURIComponent(id)})});lq();}
async function rem(id){await fetch('/api/q',{method:'DELETE',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:decodeURIComponent(id)})});lq();}
async function rsc(){await fetch('/api/r',{method:'POST'});loadGen();browse(false);alert('Индексът е обновен!');}
async function go(){await fetch('/go',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({f:document.getElementById('f').value,s:document.getElementById('s').checked,o:document.getElementById('o').checked,d:parseFloat(document.getElementById('d').value)||2.0})});p();}
async function st(){await fetch('/st',{method:'POST'});}
async function p(){const r=await fetch('/st_info'),d=await r.json();document.getElementById('b1').disabled=d.run;document.getElementById('b2').disabled=!d.run;document.getElementById('p').innerText=`Прогрес: ${d.cur} / ${d.tot}`;document.getElementById('c').innerText=`Корици: ${d.cov}`;document.getElementById('k').innerText=`Пропуснати: ${d.skp}`;const el=document.getElementById('l'),b=el.scrollHeight-el.scrollTop<=el.clientHeight+40;el.innerText=d.logs.join(String.fromCharCode(10))||'Готовност...';if(b)el.scrollTop=el.scrollHeight;}
async function flattenDirs(){
  document.getElementById('dupStat').innerText = '⏳ Подреждане на вложените папки...';
  const r = await fetch('/api/flatten', {method:'POST'}), d = await r.json();
  alert(`Изправени са ${d.fixed} вложени папки!`);
  scanDups();
}
async function scanDups(){document.getElementById('dupStat').innerText='⏳ Сканиране...';const r=await fetch('/api/dups'),d=await r.json();DUP_EXTRA_IDS=[];let html='';d.forEach(g=>{html+=`<div style="background:#161616;padding:10px;border-radius:6px;margin-bottom:10px;border:1px solid #333"><b>${g.title}</b> <small style="color:#81c784">(${g.author})</small>`;g.items.forEach(it=>{if(!it.keep)DUP_EXTRA_IDS.push(it.id);const badge=it.keep?'<span style="color:#81c784;font-weight:bold">[ЗАПАЗИ]</span>':'<span style="color:#ef5350;font-weight:bold">[ДУБЛИКАТ]</span>';html+=`<div style="display:flex;justify-content:space-between;align-items:center;padding:5px 0;border-top:1px solid #252525;font-size:13px"><span>${badge} ${it.id} (${it.size_kb} KB) ${it.cov?'🖼️':''}</span>${!it.keep?`<button style="background:#c62828;padding:4px 9px;font-size:12px" onclick="delOne('${encodeURIComponent(it.id)}',this)">Изтрий</button>`:''}</div>`;});html+='</div>';});document.getElementById('dupList').innerHTML=html||'🎉 Няма дубликати!';document.getElementById('dupCnt').innerText=DUP_EXTRA_IDS.length;document.getElementById('delAllBtn').style.display=DUP_EXTRA_IDS.length?'inline-block':'none';document.getElementById('dupStat').innerText=`Намерени ${d.length} групи с ${DUP_EXTRA_IDS.length} излишни копия.`;}
async function delOne(encId,btn){await fetch('/api/del_books',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ids:[decodeURIComponent(encId)]})});btn.parentElement.remove();}
async function delAllDups(){if(!confirm(`Изтриване на ${DUP_EXTRA_IDS.length} дубликата?`))return;const r=await fetch('/api/del_books',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ids:DUP_EXTRA_IDS})}),d=await r.json();alert(`Изтрити ${d.deleted} файла!`);scanDups();}
setInterval(p,1500);p();lq();loadGen();browse(false);
</script></body></html>'''
HTML_K = '''<!doctype html><html><head><meta charset="utf-8"><title>Kobo</title>
<style>body{font-family:sans-serif;background:#fff;color:#000;padding:15px}.b{border:2px solid #000;padding:12px;margin-bottom:12px;display:flex;gap:14px;align-items:center}.b img{width:70px;height:105px;object-fit:cover;border:1px solid #000}.btn{display:inline-block;border:3px solid #000;background:#fff;color:#000;text-decoration:none;padding:9px 16px;font-size:18px;font-weight:bold;margin-right:10px}</style></head>
<body><h2>Kobo Библиотека ({{ books|length }})</h2><p><a href="/kobo" class="btn" style="font-size:15px;padding:6px 12px">Обнови списъка</a></p>
{% if not books %}<p style="font-size:18px">Списъкът е празен.</p>{% endif %}
{% for b in books %}<div class="b">{% if b.cov %}<img src="/cov?id={{ b.id|urlencode }}">{% endif %}<div><div style="font-size:20px;font-weight:bold">{{ b.title }}</div><div style="font-size:16px;margin-bottom:10px">{{ b.author }}</div><a href="/dl?id={{ b.id|urlencode }}" class="btn">[ СВАЛИ ]</a><a href="/rm?id={{ b.id|urlencode }}" class="btn" style="border-width:1px;font-size:15px">Премахни</a></div></div>{% endfor %}</body></html>'''
@app.route("/")
def h(): return render_template_string(HTML_MAIN)
@app.route("/kobo")
def kv(): return render_template_string(HTML_K, books=load_q())
@app.route("/rm")
def rm(): save_q([x for x in load_q() if x["id"] != request.args.get("id","")]); return redirect("/kobo")
@app.route("/api/genres")
def apg():
    if not INDEX_CACHE: scan_books()
    return jsonify(GENRES_CACHE)
@app.route("/api/authors")
def apa():
    l = request.args.get("l","").upper()
    if not INDEX_CACHE: scan_books()
    counts = {}
    for b in INDEX_CACHE:
        if b["author"].upper().startswith(l): counts[b["author"]] = counts.get(b["author"], 0) + 1
    return jsonify([{"name": k, "cnt": counts[k]} for k in sorted(counts.keys(), key=str.lower)])
@app.route("/api/browse")
def apb():
    q, g, cov, auth = request.args.get("q","").lower(), request.args.get("g",""), request.args.get("cov","0"), request.args.get("author","")
    if not INDEX_CACHE: scan_books()
    res = INDEX_CACHE
    if auth: res = [b for b in res if b["author"] == auth]
    if g: res = [b for b in res if g in b["gen"]]
    if cov == "1": res = [b for b in res if b["cov"]]
    if q: res = [b for b in res if q in b["title"].lower() or q in b["author"].lower()]
    offset = int(request.args.get("off", "0")); return jsonify({"items": res[offset:offset+60], "total": len(res)})
@app.route("/api/q", methods=["GET","POST","DELETE"])
def apq():
    q = load_q()
    if request.method == "GET": return jsonify(q)
    bid = request.json.get("id","")
    if request.method == "POST" and not any(x["id"]==bid for x in q):
        f = next((x for x in INDEX_CACHE if x["id"]==bid), None)
        if f: q.append(f); save_q(q)
    elif request.method == "DELETE": q = [x for x in q if x["id"]!=bid]; save_q(q)
    return jsonify(q)
@app.route("/api/r", methods=["POST"])
def apr(): scan_books(); return jsonify(ok=True)
@app.route("/cov")
def cov():
    full = os.path.normpath(os.path.join(BOOKS_DIR, request.args.get("id","")))
    c = os.path.join(os.path.dirname(full), "cover.jpg")
    return send_file(c, mimetype="image/jpeg") if full.startswith(BOOKS_DIR) and os.path.exists(c) else ("", 404)
@app.route("/dl")
def dl():
    bid = request.args.get("id", "")
    full = os.path.normpath(os.path.join(BOOKS_DIR, bid))
    if not (full.startswith(BOOKS_DIR) and os.path.exists(full)):
        fname = os.path.basename(bid)
        found = next((os.path.join(BOOKS_DIR, x["id"]) for x in INDEX_CACHE if os.path.basename(x["id"]) == fname), None)
        if not found:
            for r, _, fs in os.walk(BOOKS_DIR):
                if fname in fs: found = os.path.join(r, fname); break
        full = found if found else ""
    if full and os.path.exists(full):
        return send_file(pack_epub(full), mimetype="application/epub+zip", as_attachment=True, download_name=f"{os.path.splitext(os.path.basename(full))[0]}.kepub.epub")
    return "Not found", 404
@app.route("/go", methods=["POST"])
def r_go():
    if not ST["run"]: d = request.json; threading.Thread(target=work, args=(d["f"], d["s"], d["o"], d["d"]), daemon=True).start()
    return jsonify(ok=True)
@app.route("/st", methods=["POST"])
def r_st(): ST["stop"] = True; ST["run"] = False; return jsonify(ok=True)
@app.route("/st_info")
def r_inf(): return jsonify(ST)

def find_duplicates():
    groups = {}
    for root, _, files in os.walk(BOOKS_DIR):
        has_cov = "cover.jpg" in files
        has_opf = "metadata.opf" in files
        opf_key = ""
        title, author = "", ""
        if has_opf:
            try:
                txt = open(os.path.join(root, "metadata.opf"), "r", encoding="utf-8", errors="ignore").read()
                tm = re.search(r"<dc:title>([\s\S]*?)</dc:title>", txt)
                am = re.search(r"<dc:creator[^>]*>([\s\S]*?)</dc:creator>", txt)
                if tm: title = tm.group(1).strip()
                if am: author = am.group(1).strip()
            except Exception: pass
        for f in files:
            if f.lower().endswith(".epub"):
                fp = os.path.join(root, f)
                rp = os.path.relpath(fp, BOOKS_DIR)
                t_clean = re.sub(r"\s*\(\d+\)$", "", (title or os.path.splitext(f)[0]).lower().strip())
                a_clean = author.lower().strip()
                key = f"{a_clean}|{t_clean}" if a_clean else t_clean
                if not key: continue
                sz = os.path.getsize(fp)
                score = (10 if has_cov else 0) + (5 if has_opf else 0) + (sz / 1000000.0)
                groups.setdefault(key, []).append({
                    "id": rp, "title": title or f, "author": author or "Неизвестен",
                    "cov": has_cov, "size_kb": round(sz / 1024), "score": score
                })
    dups = []
    for k, items in groups.items():
        if len(items) > 1:
            items.sort(key=lambda x: x["score"], reverse=True)
            for idx, it in enumerate(items): it["keep"] = (idx == 0)
            dups.append({"key": k, "title": items[0]["title"], "author": items[0]["author"], "items": items})
    return dups

@app.route("/api/dups")
def api_dups():
    return jsonify(find_duplicates())
@app.route("/api/del_books", methods=["POST"])
def api_del_books():
    ids = request.json.get("ids", [])
    deleted = 0
    for bid in ids:
        full = os.path.normpath(os.path.join(BOOKS_DIR, bid))
        if full.startswith(BOOKS_DIR) and os.path.exists(full):
            fld = os.path.dirname(full)
            try:
                os.remove(full)
                deleted += 1
                # Ако в папката са останали само cover.jpg / metadata.opf (няма други книги), чистим и нея
                rem = [x for x in os.listdir(fld) if x.lower().endswith((".epub", ".pdf", ".fb2", ".mobi"))]
                if not rem and fld != BOOKS_DIR:
                    shutil.rmtree(fld, ignore_errors=True)
            except Exception: pass
    if deleted > 0:
        threading.Thread(target=scan_books, daemon=True).start()
    return jsonify({"deleted": deleted})

@app.route("/api/flatten", methods=["POST"])
def api_flatten():
    fixed = 0
    for root, dirs, files in os.walk(BOOKS_DIR, topdown=False):
        epubs = [f for f in files if f.lower().endswith(".epub")]
        if len(epubs) == 1:
            rel = os.path.relpath(root, BOOKS_DIR)
            pts = rel.split(os.sep)
            # Ако има повтарящи се имена на папки по пътя (напр. Агата Кристи/SOS/SOS/SOS)
            clean_pts = []
            for pt in pts:
                if not clean_pts or clean_pts[-1].lower() != pt.lower():
                    clean_pts.append(pt)
            if len(clean_pts) < len(pts):
                target_dir = os.path.join(BOOKS_DIR, *clean_pts)
                os.makedirs(target_dir, exist_ok=True)
                for item in os.listdir(root):
                    src = os.path.join(root, item)
                    dst = os.path.join(target_dir, item)
                    if not os.path.exists(dst):
                        shutil.move(src, dst)
                fixed += 1
        # Трием останали празни папки
        if root != BOOKS_DIR and not os.listdir(root):
            try: os.rmdir(root)
            except Exception: pass
    if fixed > 0:
        threading.Thread(target=scan_books, daemon=True).start()
    return jsonify({"fixed": fixed})

if __name__ == "__main__":
    threading.Thread(target=scan_books, daemon=True).start()
    app.run(host="0.0.0.0", port=8686)














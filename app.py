import os, re, json, time, shutil, zipfile, threading, requests
from bs4 import BeautifulSoup
from flask import Flask, request, jsonify, render_template_string, send_file

app = Flask(__name__)
BOOKS_DIR = "/books/e-books"
QUEUE_FILE = "/app/kobo_queue.json"
PROG_FILE = "/app/progress.json"
HDR = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0"}

ST = {"run": False, "stop": False, "cur": 0, "tot": 0, "cov": 0, "skp": 0, "logs": []}
CATALOG = []

def log(m):
    ST["logs"].append(m)
    if len(ST["logs"]) > 250: ST["logs"].pop(0)

def load_prog():
    if os.path.exists(PROG_FILE):
        try: return json.load(open(PROG_FILE, "r")).get("last", 1)
        except Exception: pass
    return 1

def save_prog(num):
    try: json.dump({"last": num}, open(PROG_FILE, "w"))
    except Exception: pass

def clean(s):
    return re.sub(r'[<>:"/\\|?*]', '', s).strip().rstrip('.') or "Unknown"

def get_tid(epub_path):
    try:
        with zipfile.ZipFile(epub_path, "r") as z:
            for name in z.namelist():
                if name.endswith((".opf", ".ncx", ".xhtml", ".html")):
                    txt = z.read(name).decode("utf-8", errors="ignore")
                    m = re.search(r"chitanka\.info/text/(\d+)", txt)
                    if m: return m.group(1)
    except Exception: pass
    return None

def fetch_chitanka(tid):
    url = "https:" + chr(47)*2 + "chitanka.info" + chr(47) + "text" + chr(47) + str(tid)
    for attempt in range(3):
        r = requests.get(url, headers=HDR, timeout=12)
        if r.status_code == 429:
            time.sleep(15 * (attempt + 1))
            continue
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        title_el = soup.select_one("h1")
        title = title_el.get_text(strip=True) if title_el else ""
        author_el = soup.select_one(".book-author a, .text-author a")
        author = author_el.get_text(strip=True) if author_el else ""
        cov_el = soup.select_one(".book-cover img, .cover img")
        cov_url = ""
        if cov_el and cov_el.get("src"):
            src = cov_el["src"]
            cov_url = src if src.startswith("http") else "https:" + src if src.startswith("//") else "https://chitanka.info" + src
        genres = [a.get_text(strip=True) for a in soup.select(".book-categories a, .categories a")]
        return {"title": title, "author": author, "cov": cov_url, "genres": genres}
    raise Exception("HTTP 429 Too Many Requests")
def write_opf(folder, info):
    t = info["title"] or "Unknown"
    a = info["author"] or "Unknown"
    g_xml = "\n".join(f"    <dc:subject>{g}</dc:subject>" for g in info.get("genres", []))
    opf = f'''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://idpf.org" version="2.0" unique-identifier="uuid_id">
  <metadata xmlns:dc="http://purl.org" xmlns:opf="http://idpf.org">
    <dc:title>{t}</dc:title>
    <dc:creator opf:role="aut">{a}</dc:creator>
{g_xml}
  </metadata>
</package>'''
    with open(os.path.join(folder, "metadata.opf"), "w", encoding="utf-8") as f:
        f.write(opf)

def work(folder, sub, ow, delay, start_from=1):
    ST.update({"run": True, "stop": False, "cur": 0, "tot": 0, "cov": 0, "skp": 0, "logs": []})
    log("🚀 Сканиране на библиотеката...")
    books = []
    for r, _, fs in os.walk(folder):
        for f in sorted(fs):
            if f.lower().endswith(".epub"):
                books.append((r, f))
    books.sort()
    ST["tot"] = len(books)
    s_idx = max(0, int(start_from) - 1)
    books = books[s_idx:]
    ST["cur"] = s_idx
    fail_streak = 0
    log(f"📚 Намерени {ST['tot']} книги. Старт от № {s_idx + 1}\n")

    for offset, (fld, fn) in enumerate(books, 1):
        if ST["stop"]:
            log("⏹ Спряно от потребителя.")
            break
        i = s_idx + offset
        ST["cur"] = i
        opf_p = os.path.join(fld, "metadata.opf")
        cov_p = os.path.join(fld, "cover.jpg")
        if os.path.exists(opf_p) and not ow:
            ST["skp"] += 1
            fail_streak = 0
            save_prog(i)
            continue

        fp = os.path.join(fld, fn)
        tid = get_tid(fp)
        if not tid:
            ST["skp"] += 1
            fail_streak = 0
            save_prog(i)
            continue

        log(f"[{i}/{ST['tot']}] {fn} (ID: {tid})")
        try:
            info = fetch_chitanka(tid)
            target_dir = fld
            if sub and os.path.basename(fld).lower() != clean(info["title"] or os.path.splitext(fn)[0]).lower():
                cnt = sum(1 for x in os.listdir(fld) if x.lower().endswith(".epub"))
                if cnt > 1:
                    target_dir = os.path.join(fld, clean(info["title"] or os.path.splitext(fn)[0]))
                    os.makedirs(target_dir, exist_ok=True)
                    shutil.move(fp, os.path.join(target_dir, fn))
            write_opf(target_dir, info); log(f"   📄 Метаданни: {info['author']} - {info['title']}")
            if info["cov"]:
                cr = requests.get(info["cov"], headers=HDR, timeout=12)
                if cr.status_code == 200:
                    with open(os.path.join(target_dir, "cover.jpg"), "wb") as cf:
                        cf.write(cr.content)
                    ST["cov"] += 1
                    log(f"   ✔ Корица и метаданни: {info['author']} - {info['title']}")
            fail_streak = 0
            save_prog(i)
        except Exception as e:
            fail_streak += 1
            log(f"   ⚠ Грешка ({fail_streak}/5): {e}")
            if fail_streak >= 5:
                log("🛑 Спряно автоматично: 5 поредни отказа от сървъра! Чекпоинтът остава на последната успешна книга.")
                break
        time.sleep(delay)

    log(f"\n🏁 Приключи! Нови корици: {ST['cov']} | Пропуснати: {ST['skp']}")
    ST["run"] = False
def scan_books():
    global CATALOG
    items = []
    for r, _, fs in os.walk(BOOKS_DIR):
        has_cov = "cover.jpg" in fs
        opf_p = os.path.join(r, "metadata.opf")
        t, a, g = "", "", []
        if os.path.exists(opf_p):
            try:
                txt = open(opf_p, "r", encoding="utf-8", errors="ignore").read()
                tm = re.search(r"<dc:title>([\s\S]*?)</dc:title>", txt)
                am = re.search(r"<dc:creator[^>]*>([\s\S]*?)</dc:creator>", txt)
                if tm: t = tm.group(1).strip()
                if am: a = am.group(1).strip()
                g = [x.strip() for x in re.findall(r"<dc:subject>([\s\S]*?)</dc:subject>", txt)]
            except Exception: pass
        for f in fs:
            if f.lower().endswith(".epub"):
                rel = os.path.relpath(os.path.join(r, f), BOOKS_DIR)
                items.append({"id": rel, "title": t or os.path.splitext(f)[0], "author": a or "Неизвестен", "genres": g, "cov": has_cov})
    items.sort(key=lambda x: x["title"].lower())
    CATALOG = items

def load_q():
    if os.path.exists(QUEUE_FILE):
        try: return json.load(open(QUEUE_FILE, "r", encoding="utf-8"))
        except Exception: pass
    return []

def save_q(q): json.dump(q, open(QUEUE_FILE, "w", encoding="utf-8"), ensure_ascii=False)

def find_missing_worker(folder):
    ST.update({"run": True, "stop": False, "cur": 0, "tot": 0, "logs": ["🔍 Търсене на първата книга без корица..."]})
    books = []
    for r, _, fs in os.walk(folder):
        if ST["stop"]: break
        for f in sorted(fs):
            if f.lower().endswith(".epub"):
                books.append((r, f))
    books.sort()
    ST["tot"] = len(books)
    found_pos = len(books)
    for idx, (fld, fn) in enumerate(books, 1):
        if ST["stop"]: break
        ST["cur"] = idx
        if not os.path.exists(os.path.join(fld, "metadata.opf")):
            found_pos = idx
            save_prog(idx)
            log(f"🎯 Намерена първа недовършена книга: № {idx} от {len(books)} -> {fn}")
            ST["run"] = False
            return
    log("✅ Всички книги в тази папка вече имат корици!")
    ST["run"] = False

@app.route("/api/first_missing", methods=["POST"])
def api_first_missing():
    if not ST["run"]:
        threading.Thread(target=find_missing_worker, args=(request.json.get("f", "/books/e-books"),), daemon=True).start()
    return jsonify(ok=True)

@app.route("/api/genres")
def api_genres():
    gs = sorted({g for b in CATALOG for g in b["genres"] if g})
    return jsonify(gs)

@app.route("/api/authors")
def api_authors():
    let = request.args.get("l", "").upper()
    cnts = {}
    for b in CATALOG:
        au = b["author"]
        if au.upper().startswith(let): cnts[au] = cnts.get(au, 0) + 1
    return jsonify([{"name": k, "cnt": v} for k, v in sorted(cnts.items())])

@app.route("/api/browse")
def api_browse():
    q = request.args.get("q", "").lower().strip()
    g = request.args.get("g", "").strip()
    au = request.args.get("author", "").strip()
    cov = request.args.get("cov", "0") == "1"
    off = int(request.args.get("off", "0"))
    res = CATALOG
    if cov: res = [b for b in res if b["cov"]]
    if au: res = [b for b in res if b["author"] == au]
    if g: res = [b for b in res if g in b["genres"]]
    if q: res = [b for b in res if q in b["title"].lower() or q in b["author"].lower()]
    return jsonify({"items": res[off:off+48], "total": len(res)})

@app.route("/cov")
def cov():
    fp = os.path.normpath(os.path.join(BOOKS_DIR, request.args.get("id", "")))
    cp = os.path.join(os.path.dirname(fp), "cover.jpg")
    return send_file(cp) if cp.startswith(BOOKS_DIR) and os.path.exists(cp) else ("", 404)

@app.route("/dl")
def dl():
    fp = os.path.normpath(os.path.join(BOOKS_DIR, request.args.get("id", "")))
    if not (fp.startswith(BOOKS_DIR) and os.path.exists(fp)): return "", 404
    base = os.path.splitext(os.path.basename(fp))[0]
    return send_file(fp, as_attachment=True, download_name=base + ".kepub.epub")

@app.route("/api/q", methods=["GET", "POST", "DELETE"])
def api_q():
    q = load_q()
    if request.method == "POST":
        bid = request.json.get("id")
        if bid and bid not in q: q.append(bid); save_q(q)
    elif request.method == "DELETE":
        bid = request.json.get("id")
        if bid in q: q.remove(bid); save_q(q)
    by_id = {b["id"]: b for b in CATALOG}
    return jsonify([by_id[i] for i in q if i in by_id])

@app.route("/api/dups")
def api_dups():
    groups = {}
    for root, _, files in os.walk(BOOKS_DIR):
        has_cov = "cover.jpg" in files
        has_opf = "metadata.opf" in files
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
                tc = re.sub(r"\s*\(\d+\)$", "", (title or os.path.splitext(f)[0]).lower().strip())
                ac = author.lower().strip()
                key = f"{ac}|{tc}" if ac else tc
                if not key: continue
                sz = os.path.getsize(fp)
                groups.setdefault(key, []).append({"id": rp, "title": title or f, "author": author or "Неизвестен", "cov": has_cov, "size_kb": round(sz/1024), "score": (10 if has_cov else 0) + (5 if has_opf else 0) + sz/1e6})
    dups = []
    for k, items in groups.items():
        if len(items) > 1:
            items.sort(key=lambda x: x["score"], reverse=True)
            for idx, it in enumerate(items): it["keep"] = (idx == 0)
            dups.append({"title": items[0]["title"], "author": items[0]["author"], "items": items})
    return jsonify(dups)

@app.route("/api/del_books", methods=["POST"])
def api_del_books():
    deleted = 0
    for bid in request.json.get("ids", []):
        fp = os.path.normpath(os.path.join(BOOKS_DIR, bid))
        if fp.startswith(BOOKS_DIR) and os.path.exists(fp):
            try:
                fld = os.path.dirname(fp)
                os.remove(fp)
                deleted += 1
                if fld != BOOKS_DIR and not any(x.lower().endswith(".epub") for x in os.listdir(fld)):
                    shutil.rmtree(fld, ignore_errors=True)
            except Exception: pass
    if deleted > 0: threading.Thread(target=scan_books, daemon=True).start()
    return jsonify({"deleted": deleted})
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
  .card{background:#1e1e1e;border:1px solid #2e2e2e;border-radius:7px;padding:8px;display:flex;flex-direction:column;justify-content:space-between;text-align:center}
  .cwrap{width:100%;height:175px;background:#262626;border-radius:4px;overflow:hidden;margin-bottom:6px;display:flex;align-items:center;justify-content:center}.cwrap img{width:100%;height:100%;object-fit:cover}
  .nocov{padding:6px;font-size:11px;color:#bbb;font-weight:bold}.ctitle{font-size:12px;font-weight:bold;color:#fff;margin-bottom:3px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
  .cauth{font-size:11px;color:#81c784;cursor:pointer;margin-bottom:6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .it{display:flex;gap:10px;align-items:center;padding:7px 0;border-bottom:1px solid #262626}.it img{width:42px;height:62px;object-fit:cover;border-radius:3px}.m{flex:1;font-size:14px}
  .auth-pill{display:inline-block;background:#252525;padding:6px 10px;margin:4px;border-radius:5px;cursor:pointer;font-size:13px}
  .stat{background:#262626;padding:10px;border-radius:5px;display:flex;justify-content:space-between;margin-bottom:10px;font-weight:bold}
  #l{background:#0d0d0d;font-family:monospace;font-size:13px;height:380px;overflow-y:auto;padding:10px;border-radius:5px;white-space:pre-wrap;border:1px solid #333}
</style></head><body><div class="w">
<div class="nav"><div class="tab act" id="t1" onclick="sw(1)">📖 Kobo Книжарница</div><div class="tab" id="t2" onclick="sw(2)">🔄 Читанка Метаданни</div><div class="tab" id="t3" onclick="sw(3)">🧹 Дубликати</div></div>
<div class="box act" id="v1">
  <div class="r"><input type="text" id="q" placeholder="Търси заглавие или автор..." oninput="browse(false)" style="flex:1;min-width:180px"><select id="gen" onchange="browse(false)"><option value="">Всички жанрове</option></select><label style="font-size:13px"><input type="checkbox" id="ocov" onchange="browse(false)"> Само с корици</label><button style="background:#1565c0" onclick="rsc()">🔄 Индекс</button></div>
  <div class="abc" id="abc"></div>
  <div class="g"><div class="p"><h4 style="margin-top:0" id="rtitle">📚 Каталог</h4><div id="res">Зареждане...</div></div><div class="p"><h4 style="margin-top:0;color:#81c784">📥 Избрани за Kobo (<span id="qc">0</span>) <small style="color:#aaa;font-weight:normal">| /kobo</small></h4><div id="que"></div></div></div>
</div>
<div class="box" id="v2">
  <div class="r"><select id="f"><option value="/books/e-books">/books/e-books</option><option value="/books/18+">/books/18+</option><option value="/books/audiobooks">/books/audiobooks</option></select><label>Пауза: <input type="number" id="d" value="2.0" step="0.5" min="0.5" style="width:55px"> сек.</label><label>Започни от №: <input type="number" id="st_num" value="1" min="1" style="width:75px"></label><button style="background:#37474f;padding:7px 10px;font-size:12px" id="findMissBtn" onclick="findMissing()">🔍 Намери първата без корица</button></div>
  <div class="r"><label><input type="checkbox" id="s" checked> Отделна папка</label><label><input type="checkbox" id="o"> Презапиши съществуващи</label><button style="background:#2e7d32" id="b1" onclick="go()">▶ СТАРТ</button><button style="background:#c62828" id="b2" onclick="st()" disabled>⏹ СТОП</button></div>
  <div class="stat"><span id="p">0 / 0</span><span id="c" style="color:#81c784">Корици: 0</span><span id="k" style="color:#ffb74d">Пропуснати: 0</span></div>
  <div id="l">Готовност...</div>
</div>
<div class="box" id="v3">
  <div class="r"><button style="background:#1565c0" onclick="scanDups()">🔍 Сканирай за дубликати</button><button style="background:#c62828;display:none" id="delAllBtn" onclick="delAllDups()">🗑️ Изтрий всички (<span id="dupCnt">0</span>)</button><span id="dupStat" style="color:#aaa;font-size:14px"></span></div>
  <div id="dupList" style="max-height:65vh;overflow-y:auto">Натиснете „Сканирай за дубликати“...</div>
</div></div><script>
const letters = "АБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЮЯABCDEFGHIJKLMNOPQRSTUVWXYZ".split("");
document.getElementById('abc').innerHTML = letters.map(l=>`<span onclick="pickLet('${l}')">${l}</span>`).join('');
let curOff = 0, curAuth = '', DUP_EXTRA_IDS = [];
function sw(n){for(let i=1;i<=3;i++){document.getElementById('t'+i).className='tab'+(n==i?' act':'');document.getElementById('v'+i).className='box'+(n==i?' act':'');}}
async function loadGen(){const r=await fetch('/api/genres'),d=await r.json();document.getElementById('gen').innerHTML='<option value="">Всички жанрове ('+d.length+')</option>'+d.map(g=>`<option value="${g}">${g}</option>`).join('');}
async function pickLet(l){curAuth='';document.getElementById('q').value='';document.getElementById('gen').value='';document.getElementById('rtitle').innerText='✍️ Автори с буква „'+l+'“';const r=await fetch('/api/authors?l='+encodeURIComponent(l)),d=await r.json();document.getElementById('res').innerHTML=d.length?d.map(a=>`<span class="auth-pill" onclick="pickAuth('${encodeURIComponent(a.name)}')">${a.name} (${a.cnt})</span>`).join(''):'Няма автори.';}
async function pickAuth(enc){curAuth=decodeURIComponent(enc);curOff=0;document.getElementById('rtitle').innerText='📚 Книги от '+curAuth;const r=await fetch('/api/browse?author='+enc+'&off=0'),d=await r.json();renderBooks(d.items,false,d.total);}
async function browse(more){if(!more){curOff=0;curAuth='';}const q=document.getElementById('q').value.trim(),g=document.getElementById('gen').value,c=document.getElementById('ocov').checked?'1':'0';const url=curAuth?`/api/browse?author=${encodeURIComponent(curAuth)}&off=${curOff}`:`/api/browse?q=${encodeURIComponent(q)}&g=${encodeURIComponent(g)}&cov=${c}&off=${curOff}`;const r=await fetch(url),d=await r.json();if(!curAuth)document.getElementById('rtitle').innerText=(q||g||c=='1')?`🔍 Намерени (${d.total})`:`📚 Всички книги (${d.total})`;renderBooks(d.items,more,d.total);}
function renderBooks(items,append,total){const el=document.getElementById('res');if(!append)el.innerHTML=items.length?'<div class="bgrid" id="bgrid"></div>':'Няма намерени книги.';const grid=document.getElementById('bgrid');if(grid){const html=items.map(b=>{const escT=b.title.replace(/"/g,'&quot;');const imgTag=b.cov?`<img src="/cov?id=${encodeURIComponent(b.id)}" loading="lazy" onerror="this.outerHTML='<div class=nocov>${escT}</div>'">`:`<div class="nocov">${escT}</div>`;return `<div class="card"><div><div class="cwrap">${imgTag}</div><div class="ctitle" title="${escT}">${b.title}</div><div class="cauth" onclick="pickAuth('${encodeURIComponent(b.author)}')">${b.author}</div></div><button style="background:#2e7d32;width:100%;padding:6px;font-size:12px" onclick="add('${encodeURIComponent(b.id)}')">➕ Добави</button></div>`;}).join('');grid.insertAdjacentHTML('beforeend',html);}const ob=document.getElementById('mBtn');if(ob)ob.remove();curOff+=items.length;if(total>curOff)el.insertAdjacentHTML('beforeend',`<div id="mBtn" style="padding:12px 0"><button style="background:#1565c0;width:100%" onclick="browse(true)">⬇️ Зареди още (${curOff} от ${total})</button></div>`);}
async function lq(){const r=await fetch('/api/q'),d=await r.json();document.getElementById('qc').innerText=d.length;document.getElementById('que').innerHTML=d.map(b=>`<div class="it"><img src="/cov?id=${encodeURIComponent(b.id)}" onerror="this.style.visibility='hidden'"><div class="m"><b>${b.title}</b><br><small>${b.author}</small></div><a href="/dl?id=${encodeURIComponent(b.id)}" style="background:#1565c0;color:#fff;padding:7px 10px;border-radius:5px;text-decoration:none;font-weight:bold;font-size:13px;margin-right:5px">Свали</a><button style="background:#c62828" onclick="rem('${encodeURIComponent(b.id)}')">✖</button></div>`).join('');}
async function add(id){await fetch('/api/q',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:decodeURIComponent(id)})});lq();}
async function rem(id){await fetch('/api/q',{method:'DELETE',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:decodeURIComponent(id)})});lq();}
async function rsc(){await fetch('/api/r',{method:'POST'});loadGen();browse(false);alert('Индексът е обновен!');}
async function findMissing(){
  document.getElementById('st_num').value = "1";
  await fetch('/api/first_missing',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({f:document.getElementById('f').value})});
  p();
}
async function go(){await fetch('/go',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({f:document.getElementById('f').value,s:document.getElementById('s').checked,o:document.getElementById('o').checked,d:parseFloat(document.getElementById('d').value)||2.0,start:parseInt(document.getElementById('st_num').value)||1})});p();}
async function st(){await fetch('/st',{method:'POST'});}
async function p(){const r=await fetch('/st_info'),d=await r.json();document.getElementById('b1').disabled=d.run;document.getElementById('b2').disabled=!d.run;document.getElementById('p').innerText=`Прогрес: ${d.cur} / ${d.tot}`;document.getElementById('c').innerText=`Корици: ${d.cov}`;document.getElementById('k').innerText=`Пропуснати: ${d.skp}`;if(!d.run&&d.last_pos>1&&document.getElementById('st_num').value=="1")document.getElementById('st_num').value=d.last_pos;const el=document.getElementById('l'),b=el.scrollHeight-el.scrollTop<=el.clientHeight+40;el.innerText=d.logs.join(String.fromCharCode(10))||'Готовност...';if(b)el.scrollTop=el.scrollHeight;}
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
def idx(): return render_template_string(HTML_MAIN)

@app.route("/kobo")
def kobo():
    by_id = {b["id"]: b for b in CATALOG}
    return render_template_string(HTML_K, books=[by_id[i] for i in load_q() if i in by_id])

@app.route("/rm")
def rm_kobo():
    bid = request.args.get("id")
    q = load_q()
    if bid in q: q.remove(bid); save_q(q)
    return kobo()

@app.route("/api/r", methods=["POST"])
def api_r(): scan_books(); return jsonify(ok=True)

@app.route("/go", methods=["POST"])
def go():
    if not ST["run"]:
        d = request.json
        threading.Thread(target=work, args=(d["f"], d["s"], d["o"], d["d"], d.get("start", 1)), daemon=True).start()
    return jsonify(ok=True)

@app.route("/st", methods=["POST"])
def st(): ST["stop"] = True; ST["run"] = False; return jsonify(ok=True)

@app.route("/st_info")
def st_info(): d = dict(ST); d["last_pos"] = load_prog(); return jsonify(d)

if __name__ == "__main__":
    threading.Thread(target=scan_books, daemon=True).start()
    app.run(host="0.0.0.0", port=8686)





"""사전예약 달력 (12/03): 쌀먹닷컴 · 인벤 Pick 사전예약 → data/prereg.json (대시보드 사전예약 달력)
- 쌀먹닷컴: game-event 사이트맵 → 게임 페이지의 검색엔진용 정보(JSON-LD)만 읽음. 사이트맵 수정일(lastmod)이 바뀐 페이지만 다시 읽음
  (쌀먹 화면이 쓰는 DB 키는 쓰지 않음). 사전예약 = offers.availability 가 PreOrder. 신서버 · 업데이트 사전예약은 뺌 (신작만)
- 인벤 Pick: 첫 화면 목록(진행 중 캠페인) + 캠페인 상세 1쪽씩 (회사 · 출시 문구 · 플랫폼)
- 목표는 '어떤 게임이 사전예약 중인가' (12/03 수정): 보상은 모으지 않음 (인벤 보상은 이미지라 글로 못 읽음)
- 아이콘: 스토어 앱 아이콘 — 사전예약 주소가 구글 플레이면 그 앱, 아니면 구글 플레이 검색 → 앱스토어 검색에서 이름이 맞는 앱만.
  찾은 앱은 data/prereg/apps.json 에 남겨 다시 찾지 않음 (못 찾은 게임만 하루 한 번 다시)
- 두 곳에 같은 게임이 있으면 한 줄로 합침: ① 한글 이름 정규화가 같음 ② 영문명 ~ 인벤 주소가 앞부분까지 같음 ③ ALIAS 표
- 설명 문단은 저장하지 않음. 한 번 들어온 게임은 출시 뒤에도 남김 (지난 달 달력용) · 출처에서 빠지면 gone 날짜만 적음"""
import html, json, os, re, sys, time, urllib.parse, urllib.request
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, 'data', 'prereg.json')
CACHE = os.path.join(ROOT, 'data', 'prereg', 'ss_pages.json')   # 쌀먹 게임 페이지별 {lm, pre, rec}
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36'
SS = 'https://ssalmuk.com'
IV = 'https://pick.inven.co.kr'
# 이름 · 주소로 못 잇는 짝: 인벤 주소 끝 → 쌀먹 slug
ALIAS = {}
# 이름이 스토어와 달라 못 잇는 아이콘: 게임 id → 'gp:패키지' 또는 'as:앱 번호'
APP_ALIAS = {'ss:solo-leveling-karma-2026': 'gp:com.netmarble.karma'}
APPS = os.path.join(ROOT, 'data', 'prereg', 'apps.json')
# 신서버 · 업데이트 · 시즌 같은 기존 게임 사전예약 (신작 아님)
NOT_NEW = re.compile(r'서버|업데이트|시즌|신규 클래스|신규 영지|대규모|오픈$|이전$', re.I)
NOT_NEW_SLUG = re.compile(r'-(server|update|season|class|zone|region|merge|transfer)(-|$)')


def get(url):
    err = None
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'ko'}), timeout=25) as r:
                return r.read().decode('utf-8', 'replace')
        except Exception as e:
            err = e; time.sleep(3 * (i + 1))
    raise err


def today():
    sys.path.insert(0, ROOT); import runlog
    return runlog.now().date()


def norm(s):
    s = re.sub(r'\(출시일 미정\)|\((글로벌|global)\)', '', s or '', flags=re.I)
    s = re.sub(r'[【\[].*?[】\]]', '', s) if re.sub(r'[【\[].*?[】\]]', '', s).strip() else s
    return re.sub(r'[^0-9a-z가-힣]', '', s.lower())


def clean_name(s):
    return re.sub(r'\s*\(출시일 미정\)\s*', '', html.unescape(s or '')).strip()


def plat(xs):
    out = set()
    for x in xs:
        x = x.lower()
        if x in ('android', 'ios', 'and', 'mobile') or '모바일' in x: out.add('mobile')
        elif x.startswith('pc') or 'steam' in x or '스팀' in x: out.add('pc')
        elif any(k in x for k in ('ps', 'xbox', 'switch', '스위치', 'console')): out.add('console')
    return [p for p in ('mobile', 'pc', 'console') if p in out]


# ---------------- 쌀먹닷컴 ----------------
def ss_collect(t):
    cache = json.load(open(CACHE, encoding='utf-8')) if os.path.exists(CACHE) else {}
    sm = get(SS + '/game-event/sitemap.xml')
    pages = re.findall(r'<loc>https://ssalmuk\.com/game-event/game/([^<]+)</loc>(?:<lastmod>([^<]+)</lastmod>)?', sm)
    old_cut = (t - timedelta(days=30)).strftime('%Y%m%d')
    fetched = 0
    for slug, lm in pages:
        m = re.search(r'-(\d{8})$', slug)
        if m and m.group(1) < old_cut and slug not in cache:
            continue   # 날짜가 붙은 지난 행사 페이지는 처음부터 건너뜀
        c = cache.get(slug)
        if c and c.get('lm') == lm and lm:
            continue
        try:
            h = get(f'{SS}/game-event/game/{slug}')
        except Exception as e:
            print('쌀먹 페이지 실패', slug, e); continue
        fetched += 1
        rec = None
        for blk in re.findall(r'<script type="application/ld\+json">(.*?)</script>', h, re.S):
            try:
                d = json.loads(blk)
            except Exception:
                continue
            if d.get('@type') != 'VideoGame':
                continue
            o = d.get('offers') or {}
            if 'PreOrder' not in (o.get('availability') or ''):
                break
            rec = {'n': clean_name(d.get('name')), 'en': html.unescape(d.get('alternateName') or ''),
                   'plat': plat(d.get('gamePlatform') or []), 'genre': ', '.join(d.get('genre') or []),
                   'pub': ((d.get('publisher') or {}).get('name') or ''), 'dev': ((d.get('author') or {}).get('name') or ''),
                   'rd': d.get('datePublished') or '', 'ps': o.get('validFrom') or '', 'url': o.get('url') or '',
                   'img': d.get('image') or ''}
            break
        cache[slug] = {'lm': lm, 'pre': bool(rec), 'rec': rec}
        time.sleep(0.6)
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    json.dump(cache, open(CACHE, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    live = {s for s, _ in pages}
    out = []
    for slug, c in cache.items():
        r = c.get('rec')
        if not r or slug not in live:
            continue
        if NOT_NEW.search(r['n'].split(':', 1)[-1] if ':' in r['n'] else '') or NOT_NEW_SLUG.search(slug):
            continue
        out.append(dict(r, ss=slug))
    return out, fetched, len(pages)


# ---------------- 인벤 Pick ----------------
def iv_date(txt, t):
    m = re.search(r'(?:(\d{4})[.년]\s*)?(\d{1,2})[월.]\s*(\d{1,2})일?', txt or '')
    if not m:
        return ''
    y = int(m.group(1)) if m.group(1) else t.year
    d = date(y, int(m.group(2)), int(m.group(3)))
    if not m.group(1) and d < t - timedelta(days=120):
        d = date(y + 1, d.month, d.day)   # 연도 없는 날짜가 한참 지났으면 내년
    return d.isoformat()


def iv_collect(t):
    h = get(IV + '/')
    lst = h.split('id="pick-list-home"', 1)[-1]
    out = []
    for blk in re.split(r'<li class="item"', lst)[1:]:
        a = re.search(r'href="(/campaign/(\d+)/([^"]+))"', blk)
        if not a:
            continue
        nm = re.search(r'<p class="name[^"]*">(.*?)</p>', blk, re.S)
        r = {'n': clean_name(re.sub(r'<[^>]+>', '', nm.group(1)).strip() if nm else ''), 'iv': a.group(1),
             'ivslug': a.group(3), 'plat': [], 'pub': '', 'rd': '', 'rdt': ''}
        try:
            d = get(IV + a.group(1))
            co = re.search(r'<p class="company">(.*?)<span class="subdesc">(.*?)</span>', d, re.S)
            if co:
                r['pub'] = html.unescape(co.group(1)).strip()
                r['rdt'] = html.unescape(co.group(2)).split('|')[0].strip()
                r['rd'] = iv_date(r['rdt'], t)
            r['plat'] = plat(re.findall(r'name="platform" value="([A-Z]+)"', d)) or ['mobile']
        except Exception as e:
            print('인벤 상세 실패', a.group(1), e)
        out.append(r)
        time.sleep(1)
    return out


# ---------------- 아이콘 (스토어 앱) ----------------
def gp_app(pkg):
    h = get(f'https://play.google.com/store/apps/details?id={pkg}&hl=ko&gl=kr')
    t = re.search(r'<meta property="og:title" content="([^"]+)"', h)
    im = re.search(r'<meta property="og:image" content="([^"]+)"', h)
    if not (t and im):
        return None
    return {'app': 'gp:' + pkg, 't': re.sub(r'\s*-\s*Google Play.*$', '', html.unescape(t.group(1))).strip(), 'ic': html.unescape(im.group(1))}


def name_ok(title, it):
    a, cands = norm(title), [norm(it['n']), norm(it.get('en'))]
    return any(b and (a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a)))) for b in cands)


def find_app(it):
    al = APP_ALIAS.get(it['id'])
    if al and al.startswith('gp:'):
        return gp_app(al[3:])
    m = re.search(r'play\.google\.com/store/apps/details\?id=([\w.]+)', it.get('url') or '')
    if m:
        return gp_app(m.group(1))
    q = urllib.parse.urlencode({'q': it['n'], 'c': 'apps', 'hl': 'ko', 'gl': 'kr'})
    ids = list(dict.fromkeys(re.findall(r'/store/apps/details\?id=([\w.]+)', get('https://play.google.com/store/search?' + q))))[:3]
    for pkg in ids:
        time.sleep(1)
        a = gp_app(pkg)
        if a and name_ok(a['t'], it):
            return a
    time.sleep(1)
    j = json.loads(get('https://itunes.apple.com/search?' + urllib.parse.urlencode({'term': it['n'], 'country': 'kr', 'entity': 'software', 'limit': 5})))
    for r in j.get('results', []):
        if name_ok(r.get('trackName', ''), it) and r.get('artworkUrl100'):
            return {'app': f"as:{r['trackId']}", 't': r['trackName'], 'ic': r['artworkUrl100']}
    return None


def add_icons(items, t):
    apps = json.load(open(APPS, encoding='utf-8')) if os.path.exists(APPS) else {}
    ts, found = t.isoformat(), 0
    for it in items:
        a = apps.get(it['id'])
        if not (a and a.get('ic')) and not (a and a.get('tried') == ts) and (it.get('plat') or ['mobile']).count('mobile'):
            try:
                a = find_app(it) or {'tried': ts}
            except Exception as e:
                print('아이콘 찾기 실패', it['n'], e); a = {'tried': ts}
            apps[it['id']] = a
            time.sleep(1)
        if a and a.get('ic'):
            it['ic'] = a['ic']; it['app'] = a['app']; found += 1
    os.makedirs(os.path.dirname(APPS), exist_ok=True)
    json.dump(apps, open(APPS, 'w', encoding='utf-8'), ensure_ascii=False, indent=0)
    return found


# ---------------- 합치기 ----------------
def same(s, v):
    if norm(s['n']) == norm(v['n']):
        return True
    if ALIAS.get(v['ivslug'].lower()) == s['ss']:
        return True
    a, b = norm(s.get('en')), norm(v['ivslug'])
    return len(a) >= 6 and len(b) >= 6 and (a.startswith(b) or b.startswith(a))


def merge(ss, iv):
    items, used = [], set()
    for s in ss:
        it = {'id': 'ss:' + s['ss'], 'n': s['n'], 'en': s['en'], 'plat': s['plat'], 'genre': s['genre'], 'pub': s['pub'],
              'ps': s['ps'], 'rd': s['rd'], 'ra': not s['rd'], 'url': s['url'], 'src': ['ss'], 'ss': s['ss']}
        for j, v in enumerate(iv):
            if j not in used and same(s, v):
                used.add(j)
                it['src'].append('iv'); it['iv'] = v['iv']
                if v['rd'] and it['ra']:
                    it['rd'] = v['rd']; it['ra'] = False   # 확정 날짜가 대략 날짜보다 우선
                if not it['plat']:
                    it['plat'] = v['plat']
                break
        items.append(it)
    for j, v in enumerate(iv):
        if j in used:
            continue
        items.append({'id': 'iv:' + v['iv'].split('/')[2], 'n': v['n'], 'en': '', 'plat': v['plat'], 'genre': '', 'pub': v['pub'],
                      'ps': '', 'rd': v['rd'], 'ra': not v['rd'], 'rdt': v['rdt'], 'url': IV + v['iv'], 'src': ['iv'],
                      'iv': v['iv']})
    return items


def main():
    t = today()
    ss, fetched, total = ss_collect(t)
    iv = iv_collect(t)
    if not ss and not iv:
        raise RuntimeError('두 출처 모두 0건 (화면 구조 바뀜?)')
    cur = merge(ss, iv)
    icons = add_icons(cur, t)
    old = json.load(open(OUT, encoding='utf-8')) if os.path.exists(OUT) else {'items': []}
    prev = {x['id']: x for x in old['items']}
    ts = t.isoformat()
    now_ids = set()
    for it in cur:
        p = prev.get(it['id'])
        # 인벤에만 있다가 쌀먹에 생긴 경우: 예전 iv:줄을 지우고 합친 줄로
        if not p and it.get('iv'):
            k = 'iv:' + it['iv'].split('/')[2]
            if k in prev and k != it['id']:
                p = prev.pop(k)
        it['seen'] = (p or {}).get('seen') or ts
        it['last'] = ts
        prev[it['id']] = it
        now_ids.add(it['id'])
    for k, x in prev.items():
        if k not in now_ids and not x.get('gone'):
            x['gone'] = ts   # 출처에서 빠짐 (출시 · 마감 · 삭제)
    items = sorted(prev.values(), key=lambda x: (x.get('rd') or '9999', x['n']))
    body = {'updated': ts, 'items': items}
    if body['items'] != old.get('items'):
        json.dump(body, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    both = sum(1 for x in cur if len(x['src']) == 2)
    return len(ss), len(iv), both, len(cur), fetched, total, icons


def run():
    sys.path.insert(0, ROOT); import runlog
    start = runlog.now()
    try:
        s, v, both, n, fetched, total, icons = main()
    except Exception as e:
        runlog.add('prereg', '09:30', start, False, [['x', f'사전예약 수집 실패: {str(e)[:120]}']]); sys.exit(1)
    runlog.add('prereg', '09:30', start, True, [['o', f'진행 중 {n}개 (쌀먹 {s} · 인벤 {v} · 겹침 {both})'], ['m', f'아이콘 {icons}/{n} · 쌀먹 페이지 {fetched}/{total} 새로 읽음']])


if __name__ == '__main__':
    run()

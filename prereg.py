"""사전예약 달력 (12/03): 쌀먹닷컴 · 인벤 Pick 사전예약 · 신서버 → data/prereg.json (대시보드 사전예약 달력)
- 쌀먹닷컴: game-event 사이트맵 → 게임 페이지의 검색엔진용 정보(JSON-LD · 설명 메타)만 읽음. 사이트맵 수정일(lastmod)이 바뀐 페이지만 다시 읽음
  (쌀먹 화면이 쓰는 DB 키는 쓰지 않음). 페이지 종류는 설명 메타 머리: '사전예약 정보' = 사전예약 · '오픈일은' = 신서버 · 그 밖(시작일 · 출시일)은 뺌
  구분 k: new = 신작 사전예약 · server = 신서버 (사전예약 포함) · 기존 게임 업데이트 사전예약은 뺌 (12/04: 사전예약 · 신서버만)
- 인벤 Pick: 첫 화면 목록(진행 중 캠페인) + 캠페인 상세 1쪽씩 (회사 · 출시 문구 · 플랫폼) — 모두 신작 사전예약
- 목표는 '어떤 게임이 사전예약 중인가' (12/03 수정): 보상은 모으지 않음 (인벤 보상은 이미지라 글로 못 읽음)
- 아이콘: 인벤 목록 아이콘 → 쌀먹 이미지 순. 96px webp 로 줄여 data/prereg/icons 에 저장 (원본 주소가 바뀔 때만 다시 받음, 여백은 손대지 않음)
- 두 곳에 같은 게임이 있으면 한 줄로 합침: ① 한글 이름 정규화가 같음 ② 영문명 ~ 인벤 주소가 앞부분까지 같음 ③ ALIAS 표
- 설명 문단은 저장하지 않음. 한 번 들어온 게임은 출시 뒤에도 남김 (지난 달 달력용) · 출처에서 빠지면 gone 날짜만 적음"""
import html, json, os, re, sys, time, urllib.request
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, 'data', 'prereg.json')
CACHE = os.path.join(ROOT, 'data', 'prereg', 'ss_pages.json')   # 쌀먹 게임 페이지별 {lm, pre, rec}
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36'
SS = 'https://ssalmuk.com'
IV = 'https://pick.inven.co.kr'
# 이름 · 주소로 못 잇는 짝: 인벤 주소 끝 → 쌀먹 slug
ALIAS = {}
ICONS = os.path.join(ROOT, 'data', 'prereg', 'icons')
ICON_MAP = os.path.join(ROOT, 'data', 'prereg', 'icons.json')   # 게임 id → 받은 원본 주소
CACHE_V = 2   # 12/03: 신서버 페이지도 읽음 → 예전 캐시는 한 번 다시 읽음
SERVER = re.compile(r'서버')
UPDATE = re.compile(r'업데이트|시즌|신규 클래스|신규 영지|대규모|이전$')
SERVER_SLUG = re.compile(r'-server(-|$)')
UPDATE_SLUG = re.compile(r'-(update|season|class|zone|region|merge|transfer)(-|$)')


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
        if c and c.get('lm') == lm and lm and c.get('v') == CACHE_V:
            continue
        try:
            h = get(f'{SS}/game-event/game/{slug}')
        except Exception as e:
            print('쌀먹 페이지 실패', slug, e); continue
        fetched += 1
        rec = None
        md = re.search(r'<meta name="description" content="([^"]*)"', h)
        md = html.unescape(md.group(1)) if md else ''
        kind = 'pre' if '사전예약 정보' in md else 'open' if '오픈일은' in md else ''
        for blk in re.findall(r'<script type="application/ld\+json">(.*?)</script>', h, re.S):
            try:
                d = json.loads(blk)
            except Exception:
                continue
            if d.get('@type') != 'VideoGame':
                continue
            o = d.get('offers') or {}
            if 'PreOrder' in (o.get('availability') or ''):
                kind = 'pre'
            if not kind:
                break
            od = re.search(r'오픈일은 (\d{4}-\d\d-\d\d)', md)
            rec = {'n': clean_name(d.get('name')), 'en': html.unescape(d.get('alternateName') or ''),
                   'plat': plat(d.get('gamePlatform') or []), 'genre': ', '.join(d.get('genre') or []),
                   'pub': ((d.get('publisher') or {}).get('name') or ''), 'dev': ((d.get('author') or {}).get('name') or ''),
                   'rd': d.get('datePublished') or (od.group(1) if od else ''), 'ps': o.get('validFrom') or '', 'url': o.get('url') or '',
                   'img': d.get('image') or '', 'kind': kind}
            break
        cache[slug] = {'lm': lm, 'v': CACHE_V, 'rec': rec}
        time.sleep(0.6)
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    json.dump(cache, open(CACHE, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    live = {s for s, _ in pages}
    out = []
    for slug, c in cache.items():
        r = c.get('rec')
        if not r or slug not in live:
            continue
        sub = r['n'].split(':', 1)[-1] if ':' in r['n'] else ''
        if r.get('kind') == 'open' or SERVER.search(sub) or SERVER_SLUG.search(slug) or '신규 서버' in r['genre']:
            k = 'server'
        elif UPDATE.search(sub) or UPDATE_SLUG.search(slug):
            continue   # 12/04: 업데이트 사전예약은 받지 않음
        else:
            k = 'new'
        out.append(dict(r, ss=slug, k=k))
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
    elif not m.group(1) and d > t + timedelta(days=245):
        d = date(y - 1, d.month, d.day)   # 1월에 "12월 14일"이면 지난달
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
        im = re.search(r'<img src="(https://[^"]+)"', blk)
        r = {'n': clean_name(re.sub(r'<[^>]+>', '', nm.group(1)).strip() if nm else ''), 'iv': a.group(1),
             'ivslug': a.group(3), 'plat': [], 'pub': '', 'rd': '', 'rdt': '', 'img': html.unescape(im.group(1)) if im else ''}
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


# ---------------- 아이콘 ----------------
def add_icons(items):
    """인벤 → 쌀먹 원본을 96px webp 로 줄여 저장. it['ic'] = data 기준 상대 경로"""
    import io
    from PIL import Image
    m = json.load(open(ICON_MAP, encoding='utf-8')) if os.path.exists(ICON_MAP) else {}
    os.makedirs(ICONS, exist_ok=True)
    found = 0
    for it in items:
        src = it.pop('_iv_img', '') or it.pop('_ss_img', '')
        it.pop('_ss_img', None)
        if not src:
            continue
        fn = re.sub(r'[^\w.-]', '_', it['id']) + '.webp'
        fp = os.path.join(ICONS, fn)
        if m.get(it['id']) != src or not os.path.exists(fp):
            try:
                req = urllib.request.Request(src, headers={'User-Agent': UA, 'Referer': IV + '/' if 'inven' in src else SS + '/'})
                with urllib.request.urlopen(req, timeout=25) as r:
                    im = Image.open(io.BytesIO(r.read())).convert('RGBA')
                im = im.resize((96, 96), Image.LANCZOS) if im.size[0] == im.size[1] else im.resize((96, round(96 * im.size[1] / im.size[0])), Image.LANCZOS)
                im.save(fp, 'WEBP', quality=82)
                m[it['id']] = src
                time.sleep(0.5)
            except Exception as e:
                print('아이콘 실패', it['n'], e); continue
        it['ic'] = 'prereg/icons/' + fn
        found += 1
    json.dump(m, open(ICON_MAP, 'w', encoding='utf-8'), ensure_ascii=False, indent=0)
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
        it = {'id': 'ss:' + s['ss'], 'k': s['k'], 'n': s['n'], 'en': s['en'], 'plat': s['plat'], 'genre': s['genre'], 'pub': s['pub'],
              'ps': s['ps'], 'rd': s['rd'], 'ra': not s['rd'], 'url': s['url'], 'src': ['ss'], 'ss': s['ss'], '_ss_img': s.get('img', '')}
        for j, v in enumerate(iv):
            if j not in used and same(s, v):
                used.add(j)
                it['src'].append('iv'); it['iv'] = v['iv']; it['_iv_img'] = v.get('img', '')
                if v['rd'] and it['ra']:
                    it['rd'] = v['rd']; it['ra'] = False   # 확정 날짜가 대략 날짜보다 우선
                if not it['plat']:
                    it['plat'] = v['plat']
                break
        items.append(it)
    for j, v in enumerate(iv):
        if j in used:
            continue
        items.append({'id': 'iv:' + v['iv'].split('/')[2], 'k': 'new', '_iv_img': v.get('img', ''), 'n': v['n'], 'en': '', 'plat': v['plat'], 'genre': '', 'pub': v['pub'],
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
    icons = add_icons(cur)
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
    items = sorted((x for x in prev.values() if x.get('k') != 'update'), key=lambda x: (x.get('rd') or '9999', x['n']))   # 12/04: 예전 업데이트 줄도 지움
    # 어느 줄에도 안 쓰는 아이콘 파일 · 주소 기록 지움 (빠진 업데이트 등)
    used = {x['ic'].rsplit('/', 1)[-1] for x in items if x.get('ic')}
    if os.path.isdir(ICONS):
        for f in os.listdir(ICONS):
            if f.endswith('.webp') and f not in used:
                os.remove(os.path.join(ICONS, f))
    if os.path.exists(ICON_MAP):
        m = json.load(open(ICON_MAP, encoding='utf-8'))
        keep = {k: v for k, v in m.items() if re.sub(r'[^\w.-]', '_', k) + '.webp' in used}
        if keep != m:
            json.dump(keep, open(ICON_MAP, 'w', encoding='utf-8'), ensure_ascii=False, indent=0)
    body = {'updated': ts, 'items': items}
    if body['items'] != old.get('items'):
        json.dump(body, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    if any(x['seen'] == ts for x in cur):   # 12/04: 새 게임이 들어오면 사이트 '사전 예약' 메뉴에 초록 NEW 띠 (changed/prereg.json)
        sys.path.insert(0, ROOT); import changed; changed.mark('prereg')
    both = sum(1 for x in cur if len(x['src']) == 2)
    return len(ss), len(iv), both, len(cur), fetched, total, icons, sum(1 for x in cur if x['k'] == 'server')


def run():
    sys.path.insert(0, ROOT); import runlog
    start = runlog.now()
    try:
        s, v, both, n, fetched, total, icons, srv = main()
    except Exception as e:
        runlog.add('prereg', '09:30', start, False, [['x', f'사전예약 수집 실패: {str(e)[:120]}']]); sys.exit(1)
    runlog.add('prereg', '09:30', start, True, [['o', f'{n}개 (쌀먹 {s} · 인벤 {v} · 겹침 {both}) · 신서버 {srv}'], ['m', f'아이콘 {icons}/{n} · 쌀먹 페이지 {fetched}/{total} 새로 읽음']])


if __name__ == '__main__':
    run()

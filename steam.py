"""스팀 차트 수집 (12/01): 스팀 API → data/steam/ (대시보드 '스팀 차트' 메뉴가 읽음). 모바일 순위 · 시트와 무관.

하루 1번(09:30 KST, 신작 정기 호출이 부름). 키 없음 · 호출마다 0.35초 쉼.
  sales.json          주간 매출 (29개국 + 글로벌, 100위) — 새 주차일 때만
  weeks/날짜.json     주차별 순위 원본 {차트: [앱ID 순위순]} — 주차마다 한 번 쓰고 다시 쓰지 않음 (과거 11주는 처음 1번, 6개 차트만)
  daily.json          동접 TOP100 · 인기 찜 · 인기 신작
  games.json          차트에 오른 게임의 정보 · 가격 · 전체 평가 · 스팀 미제공 국가
  tagseen.json        태그별 처음 본 날 — 새 태그가 생기면 로그에 이름을 남김
  wtags.json          지난 주차에만 있던 게임의 태그 {앱ID: {t: [태그], f: 무료} | 0(게임 아님)} — 태그 분석 13주 추이용 (12/02)
  reviews.json        언어별 평가 상위 5개 — 3일에 1번
  ccu/YYYY-MM.json    일 최고 동접 {날짜: {앱ID: 값}} — 날짜는 UTC 하루 (KST 09:00 ~ 다음 날 09:00)
  ccu_base.json       시작일 TOP100 의 과거 동접 (SteamCharts, 처음 1번만) d = 일 최고 · m = 월 최고
항목별로 검사를 통과한 것만 저장하고, 실패한 항목은 이전 파일을 그대로 둔다. 실패가 남으면 10분 · 30분 뒤 그 항목만 다시."""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

import runlog

ROOT = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(ROOT, 'data', 'steam')
API = 'https://api.steampowered.com/'
MAIN = ['KR', 'US', 'JP', 'TW', 'CN']
INFO = MAIN + ['SG', 'HK', 'DE', 'BR', 'RU', 'TH', 'TR', 'GB']   # 한 나라에 없는 게임의 정보를 다른 나라에서 채움
WEEK = 604800
LANGS = {'english': '영어', 'koreana': '한국어', 'japanese': '일본어', 'schinese': '중국어 간체', 'tchinese': '중국어 번체', 'russian': '러시아어',
         'german': '독일어', 'french': '프랑스어', 'spanish': '스페인어', 'latam': '스페인어(중남미)', 'brazilian': '포르투갈어(브라질)', 'portuguese': '포르투갈어',
         'italian': '이탈리아어', 'polish': '폴란드어', 'turkish': '튀르키예어', 'thai': '태국어', 'vietnamese': '베트남어', 'indonesian': '인도네시아어',
         'ukrainian': '우크라이나어', 'czech': '체코어', 'hungarian': '헝가리어', 'dutch': '네덜란드어', 'swedish': '스웨덴어', 'norwegian': '노르웨이어',
         'danish': '덴마크어', 'finnish': '핀란드어', 'romanian': '루마니아어', 'greek': '그리스어', 'bulgarian': '불가리아어', 'arabic': '아랍어', 'malay': '말레이어'}
calls = 0


class Bad(Exception):
    """받은 값이 기준에 못 미침 → 저장하지 않음"""


class Blocked(Bad):
    """403 · 429: 더 두드리지 않고 이번 시도를 끝냄"""


def get(url):
    global calls
    err = None
    for i in range(3):
        time.sleep(.35 if i == 0 else 4 * i)
        calls += 1
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=30) as r:
                return r.read().decode('utf-8', 'replace')
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                raise Blocked(f'HTTP {e.code} 차단')
            err = f'HTTP {e.code}'
        except Exception as e:
            err = f'{type(e).__name__} {str(e)[:60]}'
    raise Bad(err)


def api(path, o=None):
    b = get(API + path + ('?input_json=' + urllib.parse.quote(json.dumps(o)) if o else ''))
    try:
        return json.loads(b)['response']
    except Exception:
        raise Bad('JSON 아님 (응답 형식 바뀜?)')


def path(*p):
    return os.path.join(DIR, *p)


def load(*p):
    try:
        return json.load(open(path(*p), encoding='utf-8'))
    except FileNotFoundError:
        return None


def save(obj, *p):
    os.makedirs(os.path.dirname(path(*p)), exist_ok=True)
    t = path(*p) + '.tmp'
    with open(t, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(t, path(*p))


def stamp():
    return runlog.now().isoformat(timespec='minutes')


# ── 주간 매출 ──
def week(cc, start=None):
    o = {"context": {"language": "koreana", "country_code": cc or 'US'}, "page_start": 0, "page_count": 100}
    if cc:
        o['country_code'] = cc
    if start:
        o['start_date'] = start
    r = api('IStoreTopSellersService/GetWeeklyTopSellers/v1/', o)
    L = [[x['rank'], x['appid'], x.get('last_week_rank', -1), x.get('consecutive_weeks', 0)] for x in r.get('ranks', [])]
    if len(L) < 90:
        raise Bad(f'{cc or "글로벌"} {len(L)}위까지만 옴')
    if start and r.get('start_date') != start:
        raise Bad(f'{cc or "글로벌"} 다른 주차가 옴')
    return r['start_date'], L


def wday(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%d')


def step_sales():
    old = load('sales.json')
    start, gl = week('')
    note = []
    if old and start < old['start']:
        raise Bad(f'이전 주차가 옴 ({wday(start)})')
    if not old or start > old['start']:
        cl = api('IStoreTopSellersService/GetCountryList/v1/?language=koreana').get('countries', [])
        if len(cl) < 25 or not set(MAIN) <= {c['country_code'] for c in cl}:
            raise Bad(f'국가 목록 {len(cl)}개국')
        S = {'GL': gl}
        for c in cl:
            s, S[c['country_code']] = week(c['country_code'])
            if s != start:
                raise Bad('수집 중 주차가 바뀜')
        save({c: [r[1] for r in sorted(L)] for c, L in S.items()}, 'weeks', wday(start) + '.json')
        save({'updated': stamp(), 'start': start, 'countries': [[c['country_code'], c['name']] for c in cl], 'sales': S}, 'sales.json')
        note.append(f'새 주차 {wday(start)} · {len(S)}개 차트')
    else:
        note.append(f'주간 매출 {wday(start)} 주 그대로')
    # 과거 11주: 없는 주만 (처음 1번). 순위 그래프용 6개 차트
    miss = [start - i * WEEK for i in range(1, 12) if not os.path.exists(path('weeks', wday(start - i * WEEK) + '.json'))]
    for t in miss:
        save({c: [r[1] for r in sorted(week('' if c == 'GL' else c, t)[1])] for c in ['GL'] + MAIN}, 'weeks', wday(t) + '.json')
    if miss:
        note.append(f'과거 {len(miss)}주 채움')
    save_index()
    return ' · '.join(note)


def save_index():
    ls = lambda d: sorted(f[:-5] for f in (os.listdir(path(d)) if os.path.isdir(path(d)) else []) if f.endswith('.json'))
    new = {'weeks': ls('weeks'), 'ccu': ls('ccu')}
    if load('index.json') != new:
        save(new, 'index.json')


# ── 동접 · 찜 · 신작 ──
def search(q, nm):
    b = get('https://store.steampowered.com/search/results/?query&start=0&count=100&infinite=1&cc=kr&l=koreana&category1=998&' + q)
    try:
        h = json.loads(b)['results_html']
    except Exception:
        raise Bad(f'{nm} JSON 아님')
    L = list(dict.fromkeys(int(x) for x in re.findall(r'data-ds-appid="(\d+)"', h)))
    if len(L) < 90:
        raise Bad(f'{nm} {len(L)}개만 옴')
    return L


def step_daily():
    r = api('ISteamChartsService/GetGamesByConcurrentPlayers/v1/').get('ranks', [])
    ccu = [[x['rank'], x['appid'], x['concurrent_in_game'], x['peak_in_game']] for x in r if x.get('peak_in_game')]
    if len(ccu) < 90:
        raise Bad(f'동접 {len(ccu)}개만 옴')
    now = runlog.now()
    wish, new = search('filter=popularwishlist', '인기 찜'), search('filter=popularnew&sort_by=Released_DESC', '인기 신작')
    save({'updated': now.isoformat(timespec='minutes'), 'ccu': ccu, 'wish': wish, 'new': new}, 'daily.json')
    note = f'동접 {len(ccu)} · 찜 {len(wish)} · 신작 {len(new)}'
    # 일 최고 동접: 24시간 최고가 UTC 하루와 거의 겹치는 KST 09~12시에 받은 것만 그 전날(UTC) 값으로 남김. 이미 있으면 처음 값 유지
    if 9 <= now.hour < 12:
        d = (now.astimezone(timezone.utc).date() - timedelta(days=1)).isoformat()
        m = load('ccu', d[:7] + '.json') or {}
        if d not in m:
            m[d] = {str(x[1]): x[3] for x in ccu}
            save(m, 'ccu', d[:7] + '.json')
            note += f' · {d} 일 최고 기록'
    else:
        note += f' · {now:%H:%M} 이라 일 최고는 기록 안 함'
    save_index()
    return note


# ── 과거 동접 (SteamCharts, 처음 1번만) ──
def fold(P, today):
    """그래프 점 → 일 최고(최근 92일) · 월 최고. 앞부분은 월 · 일 단위 점, 최근 30일은 시간 단위 점. 0 과 아직 안 끝난 오늘(UTC)은 뺌"""
    H, day, mon = 3600000, {}, {}
    lo = (today - timedelta(days=92)).isoformat()
    for i, (t, v) in enumerate(P):
        dt = datetime.fromtimestamp(t / 1000, timezone.utc)
        d = dt.date().isoformat()
        if not v or d >= today.isoformat():
            continue
        gap = P[i + 1][0] - t if i + 1 < len(P) else 0
        mon[d[:7]] = max(mon.get(d[:7], 0), v)
        if d >= lo and gap <= 50 * H:
            day[d] = max(day.get(d, 0), v)
    return {'d': sorted(map(list, day.items())), 'm': sorted(map(list, mon.items()))}


def step_base():
    if load('ccu_base.json'):
        return ''
    dl = load('daily.json')
    if not dl:
        raise Bad('동접 목록이 없어 과거 기록을 못 받음')
    today, G, none = datetime.now(timezone.utc).date(), {}, 0
    for x in dl['ccu']:
        try:
            P = json.loads(get(f'https://steamcharts.com/app/{x[1]}/chart-data.json'))
        except Blocked:
            raise
        except Bad as e:
            if 'HTTP 404' in str(e) or 'HTTP 500' in str(e):
                P = []
            else:
                raise
        except ValueError:
            raise Bad('SteamCharts JSON 아님')
        f = fold(sorted(p for p in P if p and p[1] is not None), today)
        if f['m']:
            G[str(x[1])] = f
        else:
            none += 1
        time.sleep(1.5)
    if len(G) < len(dl['ccu']) * .7:
        raise Bad(f'과거 동접 {len(G)}개만 받음')
    save({'updated': stamp(), 'source': 'SteamCharts', 'until': (today - timedelta(days=1)).isoformat(), 'games': G}, 'ccu_base.json')
    return f'과거 동접 {len(G)}개 받음 (기록 없음 {none})'


# ── 게임 정보 ──
def items(cc, lang, req, pool):
    got = {}
    for i in range(0, len(pool), 100):
        r = api('IStoreBrowseService/GetItems/v1/', {"ids": [{"appid": a} for a in pool[i:i + 100]], "context": {"language": lang, "country_code": cc}, "data_request": req})
        for x in r.get('store_items', []):
            got[x['id']] = x
    if len(got) < len(pool) * .95:
        raise Bad(f'{cc} 게임 정보 {len(got)}/{len(pool)}')
    return got


def tag_list():
    tags = {t['tagid']: t['name'] for t in api('IStoreService/GetTagList/v1/?language=koreana').get('tags', [])}
    if len(tags) < 300:
        raise Bad(f'태그 목록 {len(tags)}개')
    return tags


def step_games():
    S, dl, old = load('sales.json'), load('daily.json'), load('games.json')
    if not S or not dl:
        raise Bad('차트가 없어 게임 정보를 못 받음')
    ids = [r[1] for L in S['sales'].values() for r in L] + [x[1] for x in dl['ccu']] + dl['wish'] + dl['new']
    ids = list(dict.fromkeys(ids))
    CC = [c[0] for c in S['countries']]
    tags = tag_list()
    full = {"include_release": True, "include_all_purchase_options": True, "include_tag_count": 12, "include_reviews": True, "include_basic_info": True,
            "include_supported_languages": True, "include_assets": True}
    info = {c: items(c, 'koreana', full, ids) for c in INFO}
    en = items('US', 'english', {}, ids)
    vis = {}
    for c in CC:
        vis[c] = {k for k, x in (info[c] if c in info else items(c, 'koreana', {}, ids)).items() if x.get('visible')}
        if old and len(vis[c]) < len(ids) * .4:
            raise Bad(f'{c} 제공 게임 {len(vis[c])}개뿐')
    G = {}
    for a in ids:
        v = [info[c][a] for c in INFO if info[c].get(a, {}).get('visible')]
        if not v or v[0].get('type') != 0:   # 0 = 게임 (DLC · 기기 · 데모 제외)
            continue
        x, bi, pr = v[0], v[0].get('basic_info', {}), {}
        for c in MAIN:
            y = info[c].get(a, {})
            b = y.get('best_purchase_option') or {}
            if y.get('visible') and b.get('formatted_final_price'):
                pr[c] = [b['formatted_final_price'], b.get('discount_pct', 0)]
        rv = x.get('reviews', {})
        rv = rv.get('summary_unfiltered') or rv.get('summary_filtered') or {}
        tg = [tags[t] for t in x.get('tagids', []) if t in tags]
        A = x.get('assets', {})
        f = A.get('small_capsule') or A.get('header')
        G[str(a)] = {'n': x['name'], 'e': en.get(a, {}).get('name') or '', 'd': [z['name'] for z in bi.get('developers', [])], 'p': [z['name'] for z in bi.get('publishers', [])],
                     'r': x.get('release', {}).get('steam_release_date') or 0, 't': tg, 'f': bool(x.get('is_free')), 'ea': bool(x.get('is_early_access')),
                     'ko': any(z.get('elanguage') == 4 and z.get('supported') for z in x.get('supported_languages', [])),
                     'rv': [rv.get('review_count', 0), rv.get('percent_positive', 0)], 'pr': pr, 'no': [c for c in CC if a not in vis[c]],
                     'img': A['asset_url_format'].replace('${FILENAME}', f) if f and A.get('asset_url_format') else '', 'ad': '헨타이' in tg}
    if len(G) < len(ids) * .85:
        raise Bad(f'게임 {len(G)}/{len(ids)}개만 판정됨')
    if old and len(G) < len(old['games']) * .7:
        raise Bad(f'게임 수 급감 {len(old["games"])} → {len(G)}')
    for nm, n in (('태그', sum(bool(g['t']) for g in G.values())), ('개발사', sum(bool(g['d']) for g in G.values())), ('평가', sum(g['rv'][0] > 0 for g in G.values()))):
        if n < len(G) * (.5 if nm == '평가' else .9):
            raise Bad(f'{nm} 있는 게임 {n}/{len(G)} (응답 형식 바뀜?)')
    save({'updated': stamp(), 'games': G}, 'games.json')
    # 처음 보는 태그 (12/02): 사이트 태그 분석의 기능성 · 테마 분류에 없을 수 있어 로그(/admin)에 남김
    seen = load('tagseen.json') or {}
    new = sorted({t for g in G.values() for t in g['t']} - set(seen))
    if new:
        save({**seen, **{t: stamp()[:10] for t in new}}, 'tagseen.json')
    return f'게임 {len(G)}개 (전체 {len(ids)}) · 한국 제공 {sum("KR" not in g["no"] for g in G.values())}' + (f' · 새 태그 {len(new)}개: {", ".join(new[:6])}' if new and seen else '')


# ── 주차 태그 (12/02): weeks/ 에 있지만 지금 차트(games.json)에 없는 게임의 태그만. 한 번 받은 게임은 다시 받지 않음 ──
def step_wtags():
    G = (load('games.json') or {}).get('games')
    if not G:
        raise Bad('게임 정보가 없어 건너뜀')
    ids = []
    for f in sorted(os.listdir(path('weeks'))):
        if f.endswith('.json'):
            for L in load('weeks', f).values():
                ids += L
    ids = [str(a) for a in dict.fromkeys(ids)]
    old = (load('wtags.json') or {}).get('games', {})
    T = {a: v for a, v in old.items() if a not in G and a in ids}
    need = [a for a in ids if a not in G and a not in T]
    if not need:
        if T != old:
            save({'updated': stamp(), 'games': T}, 'wtags.json')
        return ''
    tags = tag_list()
    for c in ('US', 'KR', 'CN', 'JP', 'DE', 'RU'):   # 한 나라에서 안 보이는 게임은 다음 나라에서
        left = [a for a in need if a not in T]
        for i in range(0, len(left), 100):
            r = api('IStoreBrowseService/GetItems/v1/', {"ids": [{"appid": int(a)} for a in left[i:i + 100]], "context": {"language": "koreana", "country_code": c}, "data_request": {"include_tag_count": 12}})
            for x in r.get('store_items', []):
                if x.get('visible'):
                    T[str(x['id'])] = {'t': [tags[t] for t in x.get('tagids', []) if t in tags], 'f': bool(x.get('is_free'))} if x.get('type') == 0 else 0
    got = sum(a in T for a in need)
    if got < len(need) * .5:
        raise Bad(f'주차 태그 {got}/{len(need)}개만 옴')
    save({'updated': stamp(), 'games': T}, 'wtags.json')
    return f'주차 태그 새로 {got}/{len(need)}개 · 보관 {len(T)}개'


# ── 언어별 평가 (3일에 1번) ──
def step_reviews():
    old, gm = load('reviews.json'), load('games.json')
    today = runlog.now().date()
    if old and (today - date.fromisoformat(old['updated'][:10])).days < 3:
        return ''
    if not gm or not gm['games']:
        raise Bad('게임 정보가 없어 평가를 못 받음')
    G = gm['games']
    L = {k: [] for k in G}
    for la, nm in LANGS.items():
        pool = list(G)
        for cc in ('US', 'KR', 'JP', 'TW', 'CN', 'DE'):   # 미국에 없는 게임은 다른 나라 스토어로
            sel = [int(k) for k in pool if cc not in G[k]['no']]
            pool = [k for k in pool if cc in G[k]['no']]
            if sel:
                for a, x in items(cc, la, {"include_reviews": True}, sel).items():
                    s = x.get('reviews', {}).get('summary_language_specific') or {}
                    if s.get('review_count') and str(a) in L:
                        L[str(a)].append([nm, s['review_count'], s.get('percent_positive', 0)])
            if not pool:
                break
    R = {k: sorted(v, key=lambda x: -x[1])[:5] for k, v in L.items() if v}
    if len(R) < len(G) * .4:
        raise Bad(f'언어별 평가 {len(R)}/{len(G)}개만 옴')
    save({'updated': stamp(), 'games': R}, 'reviews.json')
    return f'언어별 평가 {len(R)}개 게임'


STEPS = [('주간 매출', step_sales), ('동접 · 찜 · 신작', step_daily), ('과거 동접', step_base), ('게임 정보', step_games), ('주차 태그', step_wtags), ('언어별 평가', step_reviews)]


def attempt(todo):
    """todo 의 항목을 차례로. 돌려주는 값: (로그 줄, 실패한 항목)"""
    msgs, left, blocked = [], [], ''
    for nm, fn in todo:
        host = 'sc' if fn is step_base else 'st'
        if blocked == 'st' and host == 'st':   # 스팀이 막았으면 나머지도 두드리지 않음 (SteamCharts 는 다른 사이트)
            left.append((nm, fn)); msgs.append(['x', f'{nm}: 차단으로 건너뜀']); continue
        t = time.time()
        try:
            r = fn()
            if r:
                msgs.append(['o', r])
            print(f'OK   {nm}: {r or "할 일 없음"} ({time.time() - t:.0f}초)', flush=True)
        except Blocked as e:
            blocked = host if host == 'st' else blocked
            left.append((nm, fn)); msgs.append(['x', f'{nm}: {e}'])
        except Exception as e:
            left.append((nm, fn)); msgs.append(['x', f'{nm}: {str(e)[:110] if isinstance(e, Bad) else type(e).__name__ + " " + str(e)[:90]}'])
        if left and left[-1][0] == nm:
            print(f'FAIL {nm}: {msgs[-1][1]}', flush=True)
    return msgs, left


def run(waits=(600, 1800)):
    global calls
    todo, tries = STEPS, 0
    while True:
        start, calls = runlog.now(), 0
        msgs, left = attempt(todo)
        msgs.append(['m', f'호출 {calls}회' + (' · 실패한 항목은 이전 데이터 유지' if left else '')])
        runlog.add('steam', '09:30', start, not left, msgs)
        if not left:
            return 0
        if tries >= len(waits):
            return 1
        print(f'{waits[tries] // 60}분 뒤 실패한 {len(left)}개 항목만 다시', flush=True)
        time.sleep(waits[tries]); tries += 1
        todo = left


if __name__ == '__main__':
    sys.exit(run())

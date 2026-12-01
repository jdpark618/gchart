"""스팀 API 가 GitHub 서버에서 막히지 않는지 보는 시험 (수동 실행 · 저장 없음).
시안 v6 과 같은 범위(매출 29개국+글로벌 · 동접 · 찜 · 신작 전체 게임, 31개 언어)를 불러 항목별 성공·응답·시간을 표로 남긴다. 핵심 항목이 하나라도 실패하면 실패로 끝난다."""
import collections
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = 'https://api.steampowered.com/'
STORE = 'https://store.steampowered.com/'
MAIN = ['KR', 'US', 'JP', 'TW', 'CN']
INFO = MAIN + ['SG', 'HK', 'DE', 'BR', 'RU', 'TH', 'TR', 'GB']   # 한 나라에 없는 게임의 정보를 다른 나라에서 채움
LANGS = ('english koreana japanese schinese tchinese russian german french spanish latam brazilian portuguese italian polish turkish thai '
         'vietnamese indonesian ukrainian czech hungarian dutch swedish norwegian danish finnish romanian greek bulgarian arabic malay').split()
rows, codes = [], collections.Counter()


def get(url):
    """(본문, 오류). 일시 오류는 1번 더, 429·403 은 막힌 것이므로 바로 돌려준다."""
    err = ''
    for i in range(2):
        time.sleep(.35)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=30) as r:
                codes[str(r.status)] += 1
                return r.read().decode('utf8', 'replace'), ''
        except urllib.error.HTTPError as e:
            codes[str(e.code)] += 1
            err = f'HTTP {e.code}'
            if e.code in (403, 429):
                break
        except Exception as e:
            codes[type(e).__name__] += 1
            err = f'{type(e).__name__}: {str(e)[:60]}'
        if i == 0:
            time.sleep(4)
    return '', err


def api(path, o=None):
    b, err = get(API + path + ('?input_json=' + urllib.parse.quote(json.dumps(o)) if o else ''))
    if err:
        return {}, err
    try:
        return json.loads(b)['response'], ''
    except Exception:
        return {}, 'JSON 아님: ' + b[:40].replace('\n', ' ')


def step(name, core, fn):
    t = time.time()
    try:
        ok, note = fn()
    except Exception as e:
        ok, note = False, f'{type(e).__name__}: {str(e)[:80]}'
    rows.append((name, core, ok, note, time.time() - t))
    print(('OK  ' if ok else 'FAIL'), name, '|', note, f'| {time.time() - t:.1f}초', flush=True)


countries, ids, kr_ids, games, seen = [], [], [], [], {}   # games = 종류가 게임인 것 · seen = 나라별 제공 게임


def t_countries():
    r, e = api('IStoreTopSellersService/GetCountryList/v1/')
    countries.extend(c['country_code'] for c in r.get('countries', []))
    return len(countries) >= 25, e or f'{len(countries)}개국'


def t_weekly():
    bad, n, start = [], 0, set()
    for cc in countries + ['']:
        o = {"context": {"language": "koreana", "country_code": cc or 'US'}, "page_start": 0, "page_count": 100}
        if cc:
            o['country_code'] = cc
        r, e = api('IStoreTopSellersService/GetWeeklyTopSellers/v1/', o)
        a = [x['appid'] for x in r.get('ranks', [])]
        if len(a) < 100:
            bad.append(f'{cc or "글로벌"} {e or len(a)}')
            if '403' in e or '429' in e:
                break
        else:
            n += 1
        ids.extend(a)
        if cc == 'KR':
            kr_ids.extend(a)
        if r.get('start_date'):
            start.add(time.strftime('%m/%d', time.gmtime(r['start_date'])))
    u = list(dict.fromkeys(ids))
    ids[:] = u
    return not bad and n == len(countries) + 1, f'{n}/{len(countries) + 1} 차트 · 게임 {len(u)}개 · 주차 {sorted(start)} · 한국 TOP5 {kr_ids[:5]}' + (f' · 실패 {bad[:4]}' if bad else '')


def t_ccu():
    r, e = api('ISteamChartsService/GetGamesByConcurrentPlayers/v1/')
    k = r.get('ranks', [])
    ids.extend(x['appid'] for x in k)
    return len(k) == 100 and all('concurrent_in_game' in x and 'peak_in_game' in x for x in k), e or f'{len(k)}개 · TOP3 {[x["appid"] for x in k[:3]]}'


def t_search(q):
    def f():
        b, e = get(STORE + 'search/results/?query&start=0&count=100&infinite=1&cc=kr&l=koreana&category1=998&' + q)
        if e:
            return False, e
        try:
            h = json.loads(b)['results_html']
        except Exception:
            return False, 'JSON 아님: ' + b[:40].replace('\n', ' ')
        a = re.findall(r'data-ds-appid="(\d+)"', h)
        ids.extend(int(x) for x in a)
        return len(a) >= 90, f'{len(a)}개 · TOP5 {a[:5]} · 한글 {"예" if re.search("[가-힣]", h) else "아니오"}'
    return f


def items(cc, lang, req, pool=None):
    got, errs, pool = {}, [], ids if pool is None else pool
    for i in range(0, len(pool), 100):
        r, e = api('IStoreBrowseService/GetItems/v1/', {"ids": [{"appid": a} for a in pool[i:i + 100]], "context": {"language": lang, "country_code": cc}, "data_request": req})
        if e:
            errs.append(e)
            if '403' in e or '429' in e:
                break
        for x in r.get('store_items', []):
            got[x['id']] = x
    return got, errs


def t_detail():
    ids[:] = list(dict.fromkeys(ids))
    out, ok, kind = [], bool(ids), {}
    for cc in INFO:
        g, e = items(cc, 'koreana', {"include_release": True, "include_all_purchase_options": True, "include_tag_count": 12, "include_reviews": True, "include_basic_info": True, "include_supported_languages": True, "include_assets": True})
        v = [x for x in g.values() if x.get('visible')]
        seen[cc] = {x['id'] for x in v}
        for x in v:
            kind.setdefault(x['id'], x.get('type'))
        if cc in MAIN:
            pr = next((x['best_purchase_option']['formatted_final_price'] for x in v if x.get('best_purchase_option', {}).get('formatted_final_price')), '-')
            out.append((cc, pr))
        ok = ok and not e and len(g) >= len(ids) * .95
        if e:
            out.append((cc, str(e[:2])))
            if '403' in e[0] or '429' in e[0]:
                break
    games.extend(a for a in ids if kind.get(a) == 0)
    ok = ok and len(games) >= len(ids) * .85
    return ok, f'전체 {len(ids)}개 중 게임 {len(games)}개 · ' + ' · '.join(f'{c} {len(seen.get(c, set()) & set(games))}개({p})' for c, p in out)


def t_avail():
    bad = []
    for cc in countries:
        if cc in seen:
            continue
        g, e = items(cc, 'koreana', {})
        if e or len(g) < len(ids) * .95:
            bad.append(f'{cc} {e[:1] or len(g)}')
            if e and ('403' in e[0] or '429' in e[0]):
                break
        seen[cc] = {x['id'] for x in g.values() if x.get('visible')}
    G = set(games)
    n = {c: len(seen[c] & G) for c in seen}
    full = sum(all(a in seen[c] for c in seen) for a in games)
    return len(n) == len(countries) and not bad, f'{len(n)}개국 · 29개국 모두 {full}개 · 나라별 ' + ' '.join(f'{c}{n[c]}' for c in sorted(n)) + (f' · 실패 {bad[:4]}' if bad else '')


def t_langs():
    n, bad, per = {}, [], collections.Counter()
    for la in LANGS:
        pool, n[la] = list(games), 0
        for cc in ('US', 'KR', 'JP', 'TW', 'CN', 'DE'):   # 미국에 없는 게임은 다른 나라 스토어로
            sel = [a for a in pool if a in seen.get(cc, ())]
            pool = [a for a in pool if a not in seen.get(cc, ())]
            g, e = items(cc, la, {"include_reviews": True}, sel)
            if e:
                bad.append(f'{la}/{cc} {e[0]}')
            for x in g.values():
                if x.get('reviews', {}).get('summary_language_specific', {}).get('review_count'):
                    n[la] += 1
                    per[x['id']] += 1
            if not pool or (e and ('403' in e[0] or '429' in e[0])):
                break
        if bad and ('403' in bad[-1] or '429' in bad[-1]):
            break
    c = collections.Counter(min(per[a], 5) for a in games)
    return not bad and sum(v > 0 for v in n.values()) >= 25, f'{len(n)}개 언어 · 5개 이상 {c[5]} / 1~4개 {sum(c[k] for k in range(1, 5))} / 없음 {c[0]}' + (f' · 실패 {bad[:3]}' if bad else '')


def t_image():
    r, e = api('IStoreBrowseService/GetItems/v1/', {"ids": [{"appid": 730}], "context": {"language": "english", "country_code": "US"}, "data_request": {"include_assets": True}})
    a = r['store_items'][0]['assets']
    u = 'https://shared.akamai.steamstatic.com/store_item_assets/' + a['asset_url_format'].replace('${FILENAME}', a['small_capsule'])
    with urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'}), timeout=30) as q:
        b = q.read()
    return len(b) > 1000, f'{q.status} · {len(b):,}바이트'


def t_steamcharts():
    out = []
    for a in (730, 578080, 1245620):
        b, e = get(f'https://steamcharts.com/app/{a}/chart-data.json')
        out.append(e or f'{len(json.loads(b))}점')
        if e:
            break
        time.sleep(1.5)
    return len(out) == 3 and all(x.endswith('점') for x in out), ' · '.join(out)


t0 = time.time()
step('국가 목록', True, t_countries)
step('주간 매출 (전 국가 + 글로벌)', True, t_weekly)
step('동시접속 TOP100', True, t_ccu)
step('인기 찜', True, t_search('filter=popularwishlist'))
step('인기 신작', True, t_search('filter=popularnew&sort_by=Released_DESC'))
step('게임 정보 (13개국)', True, t_detail)
step('출시국가 (나머지 국가)', True, t_avail)
step('언어별 평가 (31개 언어)', True, t_langs)
step('썸네일', False, t_image)
step('SteamCharts 과거 동접 (3개 게임)', False, t_steamcharts)

core_bad = [r[0] for r in rows if r[1] and not r[2]]
L = [f'## 스팀 호출 시험: {"통과" if not core_bad else "실패"}', '', f'호출 {sum(codes.values())}회 · {time.time() - t0:.0f}초 · 응답 {dict(codes)}', '', '| 항목 | 결과 | 내용 | 시간 |', '|---|---|---|---|']
L += [f'| {n}{"" if c else " (선택)"} | {"OK" if ok else "실패"} | {note.replace("|", "/")} | {s:.1f}초 |' for n, c, ok, note, s in rows]
txt = '\n'.join(L)
print('\n' + txt)
if os.environ.get('GITHUB_STEP_SUMMARY'):
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf8') as f:
        f.write(txt + '\n')
sys.exit(1 if core_bad else 0)

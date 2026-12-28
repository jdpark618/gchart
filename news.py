"""게임 뉴스 수집: 게임메카 플랫폼별 뉴스 목록 → data/news/YYYY-MM.json (대시보드 '게임 뉴스' 메뉴가 읽음)
12/28: 루리웹(11/20~12/24)이 GitHub 같은 대형 클라우드 서버의 접속을 막아 게임메카로 바꿈. 예전 루리웹 기사는 그대로 둠 (새 기사에는 s:'gm')
분류는 게임메카 편집부가 나눈 목록을 그대로 씀 (모바일 M · 온라인 O + PC P · 비디오 V). 키워드로 분류하지 않음.
- 목록은 한 쪽 15건. 이미 받은 기사가 나올 때까지 다음 쪽을 읽음 → 몇 번 실패해도 다음 실행이 빈 곳을 채움 (분류마다 최대 MAX_PAGES 쪽)
- robots.txt 의 Crawl-delay 30초를 지킴 (요청 사이 30초)
- 같은 기사가 여러 목록에 있으면 기사 번호로 하나로 묶고 플랫폼을 더함
- 본문은 저장하지 않음: 번호 · 제목 · 목록 요약 앞부분 · 시각 · 플랫폼 · 썸네일 주소
- 바뀐 달 파일만 다시 씀 → 워크플로는 바뀐 경우에만 커밋"""
import html, json, os, re, sys, time, urllib.request
from datetime import datetime, timedelta, timezone

SECTIONS = [('m', 'M'), ('pc', 'O'), ('pc', 'P'), ('cs', 'V')]   # 모바일 · 온라인 · PC · 비디오(콘솔)
MAX_PAGES = int(os.environ.get('NEWS_PAGES', '6'))
DELAY = 30             # 초, robots.txt Crawl-delay
SINCE = '2026-12-24 09:38'   # 루리웹 마지막 기사 다음부터
DESC = 90              # 요약은 앞부분만
BASE = 'https://www.gamemeca.com'
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36'
ROOT = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(ROOT, 'data', 'news')
KST = timezone(timedelta(hours=9))
last = 0.0


def get(url):
    global last
    for i in range(2):
        time.sleep(max(0, last + DELAY - time.time()))
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'ko'}), timeout=20) as r:
                return r.read().decode('utf-8', 'replace')
        except Exception as e:
            err = e
        finally:
            last = time.time()
    raise err


class SiteDown(Exception):
    """첫 요청부터 접속이 안 됨. run() 이 잠시 뒤 한 번 더 시도"""


def txt(s):
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '', s))).strip()


def parse_list(h, sec):
    """list_news 의 기사들: 번호 · 썸네일 · 제목 · 요약 · 시각 (광고 칸은 건너뜀)"""
    i = h.find('class="list_news"')
    if i < 0:
        return []
    out = []
    for blk in re.split(r'<li[ >]', h[i:h.find('</ul>', i)])[1:]:
        t = re.search(r'class="tit_thumb">\s*<a href="[^"]*gid=(\d+)[^"]*">(.*?)</a>', blk, re.S)
        tm = re.search(r'day_news">\s*(\d{4})\.(\d\d)\.(\d\d) (\d\d:\d\d)', blk)
        if not (t and tm):
            continue
        th = re.search(r'<img src="(https://cdn\.gamemeca\.com/[^"]+)"', blk)
        d = re.search(r'class="desc_thumb">(.*?)</div>', blk, re.S)
        d = txt(d.group(1)) if d else ''
        out.append({'id': int(t.group(1)), 's': 'gm', 't': txt(t.group(2)), 'd': d[:DESC].rstrip() + '...' if len(d) > DESC else d,
                    'ts': f'{tm.group(1)}-{tm.group(2)}-{tm.group(3)} {tm.group(4)}', 'p': [sec], 'th': th.group(1) if th else ''})
    return out


def stored(now):
    """이미 받은 게임메카 기사 번호 (이번 달 · 지난달)"""
    ids = set()
    for ym in {now.strftime('%Y-%m'), (now.replace(day=1) - timedelta(days=1)).strftime('%Y-%m')}:
        p = os.path.join(DIR, f'{ym}.json')
        if os.path.exists(p):
            ids |= {x['id'] for x in json.load(open(p, encoding='utf-8'))['items'] if x.get('s') == 'gm'}
    return ids


def main():
    os.makedirs(DIR, exist_ok=True)
    got, fails, secn, added = {}, [], {'m': 0, 'pc': 0, 'cs': 0}, {'m': 0, 'pc': 0, 'cs': 0}
    have, reached = stored(datetime.now(KST)), False
    order = ['m', 'pc', 'cs'].index
    for sec, ca in SECTIONS:
        sec_items, ok = [], True   # 도중에 실패한 목록은 버림 → 다음 실행이 처음부터 다시 읽어 빈 곳이 남지 않음
        for pg in range(1, MAX_PAGES + 1):
            try:
                items = parse_list(get(f'{BASE}/news.php?ca={ca}' + (f'&p={pg}' if pg > 1 else '')), sec)
            except Exception as e:
                if not reached:   # 아직 아무것도 못 받음 = 사이트 접속 자체가 안 됨 → 나머지 목록도 기다리지 않고 바로 중단
                    raise SiteDown(f'{ca}:{pg} {e}')
                fails.append(f'{ca}:{pg} 접속 실패 ({e})'); ok = False; break
            reached = True
            if not items:   # 받긴 했는데 0건 = 화면 구조를 의심
                fails.append(f'{ca}:{pg} 0건 (화면 구조 바뀜?)'); ok = False; break
            sec_items += items
            if items[-1]['id'] in have or items[-1]['ts'] < SINCE:   # 이 쪽 끝이 이미 받은 기사 = 빈 곳 없음
                break
        print(f'{ca}: {len(sec_items)}건'); secn[sec] += len(sec_items)
        for it in sec_items if ok else []:
            if it['ts'] < SINCE:
                continue
            if it['id'] in got:
                got[it['id']]['p'] = sorted(set(got[it['id']]['p'] + [sec]), key=order)
            else:
                got[it['id']] = it
    # 달 파일에 합치기
    months = {}
    for it in got.values():
        months.setdefault(it['ts'][:7], []).append(it)
    for ym, items in months.items():
        path = os.path.join(DIR, f'{ym}.json')
        old = json.load(open(path, encoding='utf-8')) if os.path.exists(path) else {'items': []}
        cur = {x['id']: x for x in old['items']}
        before = json.dumps(old['items'], ensure_ascii=False, sort_keys=True)
        for it in items:
            o = cur.get(it['id'])
            if o:   # 이미 있는 기사: 플랫폼만 더함
                o['p'] = sorted(set(o['p'] + it['p']), key=order)
            else:
                cur[it['id']] = it
                for p in it['p']: added[p] += 1
        new = sorted(cur.values(), key=lambda x: (x['ts'], x['id']), reverse=True)
        if json.dumps(new, ensure_ascii=False, sort_keys=True) != before:
            json.dump({'items': new, 'updated': datetime.now(KST).strftime('%Y-%m-%dT%H:%M')}, open(path, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
            print(f'{ym}: {len(new)}건 저장')
    # 달 목록 (사이트가 어떤 달 파일이 있는지 앎)
    idx = sorted(f[:7] for f in os.listdir(DIR) if re.match(r'\d{4}-\d\d\.json$', f))
    ip = os.path.join(DIR, 'index.json')
    if not os.path.exists(ip) or json.load(open(ip, encoding='utf-8')).get('months') != idx:
        json.dump({'months': idx}, open(ip, 'w', encoding='utf-8'))
    if fails:
        print('실패:', '; '.join(fails))
    return fails, secn, added


def run():
    """수집 로그 (11/25): /admin 뉴스 줄. 3시간마다 도는 실행이 하루 파일의 attempts 에 차례로 쌓임"""
    sys.path.insert(0, ROOT); import runlog
    start = runlog.now()
    retried = ''
    for attempt in (1, 2):
        try:
            fails, secn, added = main(); break
        except SiteDown as e:
            if attempt == 1:
                retried = str(e); print('게임메카 접속 실패 → 2분 30초 뒤 다시 시도:', e); time.sleep(150); continue
            runlog.add('news', '3시간마다', start, False, [['x', f'게임메카 접속 실패 (2번 시도): {str(e)[:100]}']]); sys.exit(1)
        except Exception as e:
            runlog.add('news', '3시간마다', start, False, [['x', f'수집 중단: {str(e)[:120]}']]); raise
    nm = {'m': '모바일', 'pc': 'PC', 'cs': '콘솔'}
    new = sum(added.values())
    msgs = [['o' if not fails else 'x', f'새 기사 {new}건' + (' (' + ' · '.join(f'{nm[k]} {v}' for k, v in added.items() if v) + ')' if new else '')]]
    msgs += [['x', f] for f in fails]
    if retried:
        msgs.append(['m', '첫 접속 실패 → 다시 시도해 성공'])
    msgs.append(['m', '목록 ' + ' · '.join(f'{nm[k]} {secn.get(k, 0)}' for k in nm)])
    runlog.add('news', '3시간마다', start, not fails, msgs)
    if fails: sys.exit(1)


if __name__ == '__main__':
    run()

"""업계 뉴스 수집 (12/02): MTN 서정근 기자 기사 목록 → data/news/mtn.json (대시보드 게임 뉴스 > 업계 뉴스 탭)
- 하루 한 번: 3시간마다 도는 뉴스 실행 중 09시(KST) 이후 첫 실행에서만. 그날 성공했으면 건너뜀, 실패하면 다음 실행이 다시 시도
- 기자 페이지 1쪽(12건)만 읽음. 파일이 없을 때만 MTN_PAGES 쪽까지 (처음 채우기)
- 본문 · 요약은 저장하지 않음: 기사 번호 · 주소 종류(u) · 제목 · 시각 · 썸네일"""
import html, json, os, re, sys, time, urllib.parse, urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(ROOT, 'data', 'news', 'mtn.json')
REPORTER = '서정근'
URL = 'https://news.mtn.co.kr/reporter/' + urllib.parse.quote(REPORTER)
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36'


def get(url):
    err = None
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'ko'}), timeout=20) as r:
                return r.read().decode('utf-8', 'replace')
        except Exception as e:
            err = e; time.sleep(3 * (i + 1))
    raise err


def parse(h):
    out = []
    for blk in re.split(r'<li ', h)[1:]:
        a = re.search(r'href="/(article|news-detail)/(\d+)"', blk)   # 10월 하순 이전 기사는 옛 주소 news-detail
        t = re.search(r'<h2[^>]*>(.*?)</h2>', blk, re.S)
        d = re.search(r'<time[^>]*>\s*(\d{4}-\d\d-\d\d \d\d:\d\d)', blk)
        if not (a and t and d):
            continue
        th = re.search(r'<img[^>]+src="(https://[^"]+)"', blk)
        out.append({'id': a.group(2), 'u': a.group(1), 't': re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '', t.group(1)))).strip(), 'ts': d.group(1), 'th': html.unescape(th.group(1)) if th else ''})
    return out


def main():
    old = json.load(open(PATH, encoding='utf-8')) if os.path.exists(PATH) else None
    pages = 1 if old else int(os.environ.get('MTN_PAGES', '5'))
    got = {}
    for pg in range(1, pages + 1):
        L = parse(get(URL + (f'?page={pg}' if pg > 1 else '')))
        if not L:
            if pg == 1:
                raise RuntimeError('기사 0건 (화면 구조 바뀜?)')
            break
        for x in L:
            got.setdefault(x['id'], x)
        time.sleep(1.5)
    cur = {x['id']: x for x in (old or {}).get('items', [])}
    new = [k for k in got if k not in cur]
    cur.update(got)   # 이미 있는 기사도 제목 · 썸네일이 바뀌었으면 새 값으로
    items = sorted(cur.values(), key=lambda x: (x['ts'], x['id']), reverse=True)
    if not old or items != old['items']:
        sys.path.insert(0, ROOT); import runlog
        json.dump({'updated': runlog.now().strftime('%Y-%m-%dT%H:%M'), 'reporter': REPORTER, 'items': items}, open(PATH, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    return len(got), len(new), len(items)


def run():
    sys.path.insert(0, ROOT); import runlog
    start = runlog.now()
    if start.hour < 9 and not os.environ.get('MTN_FORCE'):
        print('업계 뉴스: 09시 전이라 건너뜀'); return
    p = os.path.join(ROOT, 'data', 'runlog', start.strftime('%Y-%m-%d'), 'mtn.json')
    try:
        done = any(a.get('ok') for a in json.load(open(p, encoding='utf-8'))['attempts'])
    except Exception:
        done = False
    if done and not os.environ.get('MTN_FORCE'):
        print('업계 뉴스: 오늘 이미 받음'); return
    try:
        n, new, total = main()
    except Exception as e:
        runlog.add('mtn', '09:40', start, False, [['x', f'MTN 수집 실패: {str(e)[:120]}']]); sys.exit(1)
    runlog.add('mtn', '09:40', start, True, [['o', f'새 기사 {new}건'], ['m', f'목록 {n} · 보관 {total}']])


if __name__ == '__main__':
    run()

"""Google 소재 진단 (12/02, 로그만 · 저장 없음): 보충 추적이 '미리보기 0건'만 반복하는 게임의 소재 형태를 본다.
FC 모바일(Nexon Korea 계정): 최근 소재 300건을 매번 처리했다고 나오는데 연 것도 실패도 0 → 미리보기 주소(c[3][1][4])가 없는 것으로 추정.
여기서는 광고주 소재 목록만 받고(최대 12페이지 = 요청 12번) 미리보기는 열지 않는다. 보충 추적과 같은 조건(최근 30일 · 이미 확인한 소재 제외)으로 거른 뒤
- 주소 있음 / 없음 개수, 형식(c[4])별 개수, 주소 없는 소재 예시 3개의 구조를 출력.
사용: python tracker/diag_google.py <패키지> <광고주 ID AR...>"""
import asyncio, collections, json, os, sys, time
from playwright.async_api import async_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG, ADV = sys.argv[1], sys.argv[2]
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36'
load = lambda p, d: json.load(open(p, encoding='utf-8')) if os.path.exists(p) else d
prev = load(os.path.join(ROOT, 'data', 'ads', f'{PKG}.json'), {})
ck = load(os.path.join(ROOT, 'data', 'ads', 'checked', f'{PKG}.json'), {})
known = [x['id'] for x in prev.get('google', {}).get('ads', []) if x.get('yt') or x.get('img')]
other = ck.get('ids', [])
since = int(time.time()) - 30 * 86400

JS = r"""
async ([advId]) => {
  const rpc = async (name, req) => {
    const r = await fetch(`/anji/_/rpc/${name}?authuser=`, { method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded' }, body: 'f.req=' + encodeURIComponent(JSON.stringify(req)) });
    const t = await r.text(); if (!r.ok || /^\s*</.test(t)) throw new Error('HTML 응답 ' + r.status); return JSON.parse(t);
  };
  let all = [], tok = null, pages = 0;
  for (let p = 0; p < 12; p++) {
    const req = { 2: 100, 3: { 12: { 1: '', 2: true }, 13: { 1: [advId] }, 8: [2410] }, 7: { 1: 1, 2: 0, 3: 2410 } };
    if (tok) req[4] = tok;
    const j = await rpc('SearchService/SearchCreatives', req); pages++; all = all.concat(j[1] || []); tok = j[2]; if (!tok) break;
  }
  return { pages, all };
}
"""


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        ctx = await b.new_context(locale='ko-KR', user_agent=UA, viewport={'width': 1366, 'height': 900})
        pg = await ctx.new_page()
        await pg.goto('https://adstransparency.google.com/?region=KR&hl=ko', wait_until='domcontentloaded', timeout=60000)
        await pg.wait_for_timeout(2500)
        r = await pg.evaluate(JS, [ADV])
        await b.close()
    A = r['all']
    def g(x, *ks):   # 응답 항목은 키가 '1','2'… 인 객체 (배열처럼 보였던 c[7] 은 c['7'])
        for k in ks:
            if isinstance(x, dict): x = x.get(str(k))
            elif isinstance(x, list) and isinstance(k, int) and k < len(x): x = x[k]
            else: return None
        return x
    url = lambda c: g(c, 3, 1, 4)
    last = lambda c: int(g(c, 7, 1) or 0)
    cid = lambda c: g(c, 2)
    shape = lambda v: (type(v).__name__ + ':' + ','.join(sorted(map(str, v.keys())))) if isinstance(v, dict) else type(v).__name__
    print(f'요청 {r["pages"]}번 · 소재 {len(A)}건 · 이미 확인 {len(known)} · 다른 게임으로 기억 {len(other)}')
    print('항목 모양 예시:', shape(A[0]) if A else '-')
    K, O = set(known), set(other)
    rec = [c for c in A if last(c) >= since]
    fresh = sorted([c for c in rec if cid(c) not in K and cid(c) not in O], key=lambda c: -last(c))
    top = fresh[:300]
    print(f'최근 30일 {len(rec)}건 → 처음 보는 소재 {len(fresh)}건 → 이번에 볼 300건')
    for nm, L in (('전체', A), ('이번 300건', top)):
        has = [c for c in L if url(c)]; no = [c for c in L if not url(c)]
        print(f'\n[{nm}] 미리보기 주소 있음 {len(has)} · 없음 {len(no)}')
        print('  형식(c[4]) 주소 있음:', dict(collections.Counter(str(g(c, 4)) for c in has)))
        print('  형식(c[4]) 주소 없음:', dict(collections.Counter(str(g(c, 4)) for c in no)))
        print('  c[3] 모양 (주소 없음):', dict(collections.Counter(shape(g(c, 3)) + ' / c[3][1]=' + shape(g(c, 3, 1)) for c in no).most_common(5)))
        print('  c[3] 모양 (주소 있음):', dict(collections.Counter(shape(g(c, 3)) + ' / c[3][1]=' + shape(g(c, 3, 1)) for c in has).most_common(3)))
    no = [c for c in top if not url(c)]
    for c in no[:3]:
        print('\n--- 주소 없는 예시', cid(c), '형식', g(c, 4), '마지막 노출', time.strftime('%Y-%m-%d', time.gmtime(last(c))))
        print('  c[3] =', json.dumps(g(c, 3), ensure_ascii=False)[:700])
        print('  나머지 칸:', json.dumps({k: v for k, v in c.items() if k != '3'}, ensure_ascii=False)[:400])
    has = [c for c in top if url(c)]
    if has: print('\n--- 비교: 주소 있는 예시 c[3] =', json.dumps(g(has[0], 3), ensure_ascii=False)[:400])

asyncio.run(main())

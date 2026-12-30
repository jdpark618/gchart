"""사이트용 순위 파일 (12/30): 시트 기록 전체를 data/rk/ 에 나눠 저장 → 사이트는 구글 시트 대신 이 파일을 읽음 (사내 공유 때 시트 조회 제한 대비).

순위 수집이 끝난 뒤 한 번 실행 (schedule.yml). 시트 18개 + 앱정보 9개를 gviz 로 한 번씩 읽음.
  m/<시트번호>/<YYYY-MM>.json   날짜로 볼 때 (첫 화면 · 날짜별 · 월간). {a: [[이름, 패키지, 장르, 퍼블리셔, 아이콘]], d: {일: [[순위, 증감, a번호, 증감수치, 평점]]}}
  g/<p|c>/<묶음>.json           게임 하나를 볼 때. p = 지난달까지 · c = 이번 달. {s: {시트번호: {패키지: {a: [[이름, 장르, 퍼블리셔, 아이콘]], r: [[YYYYMMDD, 순위, 증감, a번호, 증감수치, 평점]]}}}, i: {시트번호: {패키지: [갱신일, 앱정보 지문]}} (c 만)}
  a/<p|c>.json                  게임별 집계 (검색 · 첫 등장일). {s: {시트번호: [[이름, 패키지, 퍼블리셔, 아이콘 최댓값, 첫날, 마지막 날, 일수]]}}
  i/<패키지>.json (대문자는 ~소문자)   앱 정보. {s: {시트번호: [이름, 설명, 스크린샷]}} (갱신일은 매일 바뀌어 g/c 에 따로 · 설명이 바뀐 게임만 다시 올라감)
  index.json                    {v: version.json 과 같은 값, 시트 목록, 날짜, 파일별 지문}
매일 바뀌는 건 이번 달 파일뿐이라 저장소가 천천히 늘어남. 지난 기록의 장르가 보정되면 그 파일만 다시 올라감.
안전장치: 저장하기 전에 만든 파일을 다시 풀어 시트와 한 칸씩 대조하고, 줄 수 · 오늘 날짜를 확인. 하나라도 어긋나면 아무것도 바꾸지 않고 끝냄
  → index.json 의 v 가 version.json 과 달라 사이트는 예전처럼 시트에서 읽음."""
import collections, glob, hashlib, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__)); DATA = os.path.join(ROOT, 'data'); OUT = os.path.join(DATA, 'rk')
SHEET = '1CW7Xr3eWBUKBPC0DXRDsqqrx2itUlzZfXPVF2hUoMAw'
SFX = ['', '_US', '_JP', '_TW', '_iOS', '_iOS_US', '_iOS_JP', '_iOS_TW', '_iOS_CN']
RANK = [b + s for s in SFX for b in ('DB_매출순위', 'DB_인기순위')]; INFO = ['DB_앱정보' + s for s in SFX]   # 번호 = 이 순서 (바꾸지 말 것 · 새 시트는 뒤에)
NB = 64   # 게임 묶음 수
dumps = lambda o: json.dumps(o, ensure_ascii=False, separators=(',', ':'))
num = lambda v: int(v) if isinstance(v, float) and v == int(v) else v


def bucket(s):   # 사이트(index.html rkfBucket)와 같은 계산
    h = 0
    for ch in s: h = (h * 31 + ord(ch)) & 0x7fffffff
    return h % NB


def safe(p):   # 패키지 → 파일 이름: 대문자는 ~소문자 (대소문자를 가리지 않는 PC 에서 두 게임이 한 파일이 되지 않게). 사이트 rkfSafe 와 같음
    return re.sub(r'[A-Z]', lambda m: '~' + m[0].lower(), p)


def fetch(sheet):
    u = f'https://docs.google.com/spreadsheets/d/{SHEET}/gviz/tq?' + urllib.parse.urlencode({'tqx': 'out:json;headers:1', 'sheet': sheet, 'tq': 'select *'})
    for wait in (0, 20, 60):
        time.sleep(wait or 1)
        try: t = urllib.request.urlopen(u, timeout=90).read().decode('utf-8'); break
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e: err = e; print(f'  {sheet}: {e}', flush=True)
    else: raise RuntimeError(f'{sheet} 읽기 실패: {err}')
    return t


def table(sheet, get):
    t = get(sheet); j = json.loads(t[t.find('{'):t.rfind('}') + 1])
    if j.get('status') != 'ok': raise RuntimeError(f'{sheet}: {str(j.get("errors"))[:120]}')
    return j['table']


# ── 칸 ↔ 값. 형식이 예상과 다르면 바로 오류 (조용히 틀린 값을 만들지 않게)
def val(c):
    if c is None or c.get('v') is None: return None
    v = c['v']
    if isinstance(v, str) and 'f' in c:
        m = re.fullmatch(r'Date\((\d+),(\d+),(\d+)\)', v); d = '%s-%02d-%02d' % (m[1], int(m[2]) + 1, int(m[3])); assert d == c['f'], c; return d
    if isinstance(v, str): return v
    v = num(v); assert c.get('f') == (str(v) if isinstance(v, int) else repr(v)), c; return v


def cell(i, v):
    """값 → gviz 칸 (사이트 rkfCell 과 같은 규칙)"""
    if v is None: return {'v': None} if i == 9 else None
    if i == 0: y, m, d = v.split('-'); return {'v': f'Date({y},{int(m) - 1},{int(d)})', 'f': v}
    if isinstance(v, (int, float)): return {'v': float(v), 'f': str(v)}
    return {'v': v}


def build(ver, get):
    T = {s: table(s, get) for s in RANK + INFO}
    R = {s: [[val(c) for c in r['c']] for r in T[s]['rows']] for s in RANK}
    today = max(r[0] for s in RANK for r in R[s]); cur = today[:7]; F = {}
    dates = sorted({r[0] for s in RANK for r in R[s]}); at = {d: i for i, d in enumerate(dates)}
    months, gp, agg, info = {}, {k: [{'s': {}} for _ in range(NB)] for k in 'pc'}, {'p': {}, 'c': {}}, {}
    for b in gp['c']: b['i'] = {}
    idx = {'v': ver['v'], 'cur': cur, 'nb': NB, 'dates': dates, 'rank': [], 'info': [], 'g': {}, 'a': {}}
    for n, s in enumerate(RANK):
        rows = R[s]; assert rows == sorted(rows, key=lambda r: r[0]), f'{s}: 날짜 순서'
        M, G = {}, {'p': {}, 'c': {}}
        for r in rows:
            d, rank, chg, name, pkg, genre, pub, delta, rate, icon = r; w = 'c' if d[:7] >= cur else 'p'
            m = M.setdefault(d[:7], {'a': [], 'd': {}, 'k': {}}); k = (name, pkg, genre, pub, icon)
            if k not in m['k']: m['k'][k] = len(m['a']); m['a'].append(list(k))
            m['d'].setdefault(d[8:], []).append([rank, chg, m['k'][k], delta, rate])
            if pkg:
                g = gp[w][bucket(pkg)]['s'].setdefault(str(n), {}).setdefault(pkg, {'a': [], 'r': []}); a = [name, genre, pub, icon]
                if a not in g['a']: g['a'].append(a)
                g['r'].append([int(d.replace('-', '')), rank, chg, g['a'].index(a), delta, rate])
            x = G[w].setdefault((name, pkg, pub), [name, pkg, pub, None, d, d, 0])
            if icon is not None and (x[3] is None or icon > x[3]): x[3] = icon
            x[5] = d; x[6] += 1
        for m, o in M.items(): F[f'm/{n}/{m}.json'] = {'a': o['a'], 'd': o['d']}
        for w in 'pc': agg[w][str(n)] = list(G[w].values())
        have = {r[0] for r in rows}; first = at[rows[0][0]]
        idx['rank'].append({'n': s, 'c': T[s]['cols'], 'ph': T[s].get('parsedNumHeaders', 0), 'rows': len(rows), 'last': rows[-1][0], 'tail': sum(r[0] == rows[-1][0] for r in rows), 'd0': first, 'miss': [i for i in range(first, len(dates)) if dates[i] not in have], 'm': {}})
    for n, s in enumerate(INFO):
        for r in T[s]['rows']:
            p, name, desc, shots, day = [val(c) for c in r['c']]; assert re.fullmatch(r'[\w.\-]+', p), f'{s}: 파일 이름으로 못 쓰는 패키지 {p}'
            o = info.setdefault(p, {'s': {}})['s']; assert str(n) not in o, f'{s} 중복 {p}'
            o[str(n)] = [name, desc, shots]; gp['c'][bucket(p)]['i'].setdefault(str(n), {})[p] = day
        idx['info'].append({'n': s, 'c': T[s]['cols'], 'ph': T[s].get('parsedNumHeaders', 0), 'rows': len(T[s]['rows'])})
    for w in 'pc':
        for b in range(NB): F[f'g/{w}/{b}.json'] = gp[w][b]
        F[f'a/{w}.json'] = {'s': agg[w]}
    text, ih = {}, {}
    fp = lambda o: hashlib.sha256(dumps(o).encode()).hexdigest()[:10]
    for p, o in info.items(): ih[p] = fp(o); text[f'i/{safe(p)}.json'] = f'{{"h":"{ih[p]}",\n"s":' + '{' + ',\n'.join(f'"{n}":{dumps(v)}' for n, v in o['s'].items()) + '}}\n'
    for b in gp['c']: b['i'] = {n: {p: [d, ih[p]] for p, d in x.items()} for n, x in b['i'].items()}
    for p, o in F.items():   # 지문 h = 본문 해시 앞 10자. 한 줄에 하루/게임씩 나눠 깃이 바뀐 줄만 저장하게
        h = fp(o); q = p.split('/')
        if q[0] == 'm': body = '"a":[' + ',\n'.join(map(dumps, o['a'])) + '],\n"d":{' + ',\n'.join(f'"{k}":{dumps(v)}' for k, v in o['d'].items()) + '}'; idx['rank'][int(q[1])]['m'][q[2][:-5]] = h
        else:
            body = ',\n'.join(f'"{k}":{{' + ',\n'.join(f'"{n}":' + (('{' + ',\n'.join(dumps(p2) + ':' + dumps(v2) for p2, v2 in v.items()) + '}') if isinstance(v, dict) else '[' + ',\n'.join(map(dumps, v)) + ']') for n, v in sec.items()) + '}' for k, sec in o.items())
            if q[0] == 'g': idx['g'].setdefault(q[1], []).append(h)
            else: idx['a'][q[1][0]] = h
        text[p] = f'{{"h":"{h}",\n{body}}}\n'
    text['index.json'] = dumps(idx) + '\n'
    return idx, text, T


def verify(idx, text, T):
    """만든 글자를 다시 읽어 시트 응답과 한 칸씩 대조"""
    P = {p: json.loads(t) for p, t in text.items()}; n_cell = 0
    for n, s in enumerate(RANK):
        src = [r['c'] for r in T[s]['rows']]; got = []
        for m in sorted(idx['rank'][n]['m']):
            o = P[f'm/{n}/{m}.json']; assert o['h'] == idx['rank'][n]['m'][m]
            for d in sorted(o['d']):
                for rank, chg, a, delta, rate in o['d'][d]:
                    name, pkg, genre, pub, icon = o['a'][a]; got.append([cell(i, v) for i, v in enumerate([f'{m}-{d}', rank, chg, name, pkg, genre, pub, delta, rate, icon])])
        assert got == src, f'{s}: 날짜 파일이 시트와 다름'; n_cell += len(src) * 10
        want = collections.defaultdict(list)
        for r in src:
            if r[4]: want[r[4]['v']].append(r)
        have = collections.defaultdict(list)
        for w in 'pc':
            for b in range(NB):
                for pkg, g in P[f'g/{w}/{b}.json']['s'].get(str(n), {}).items():
                    assert bucket(pkg) == b
                    for d, rank, chg, a, delta, rate in g['r']:
                        name, genre, pub, icon = g['a'][a]; d = str(d); have[pkg].append([cell(i, v) for i, v in enumerate([f'{d[:4]}-{d[4:6]}-{d[6:]}', rank, chg, name, pkg, genre, pub, delta, rate, icon])])
        assert have == want, f'{s}: 게임 파일이 시트와 다름'
        assert sum(x[6] for w in 'pc' for x in P[f'a/{w}.json']['s'][str(n)]) == len(src), f'{s}: 집계 줄 수'
    for n, s in enumerate(INFO):
        for r in T[s]['rows']:
            p = r['c'][0]['v']; o = P[f'i/{safe(p)}.json']; day, h = P[f'g/c/{bucket(p)}.json']['i'][str(n)][p]
            assert o['h'] == h and [cell(1, v) for v in [p, *o['s'][str(n)], day]] == r['c'], f'{s}: {p}'; n_cell += 5
    return n_cell


def sane(idx, snap):
    """읽은 시트가 다 온 것인지: 스냅샷의 최신 차트와 날짜 · 줄 수가 같고, 지난번보다 줄지 않았는지"""
    for n, s in enumerate(RANK):
        st = 'ios' if '_iOS' in s else 'gp'; cc = {'US': 'us', 'JP': 'jp', 'TW': 'tw', 'CN': 'cn'}.get(s.rsplit('_', 1)[-1], 'kr'); x = idx['rank'][n]
        c = snap['charts'].get(st, {}).get(cc, {}).get('sales' if '매출' in s else 'popular')
        if c and (x['last'], x['tail']) != (c['date'], len(c['rows'])): raise RuntimeError(f"{s}: 시트 응답이 {x['last']} {x['tail']}줄 (수집 {c['date']} {len(c['rows'])}줄)")
    try: old = json.load(open(os.path.join(OUT, 'index.json'), encoding='utf-8'))
    except (OSError, ValueError): return
    for k in ('rank', 'info'):
        for a, b in zip(old[k], idx[k]):
            if b['rows'] < a['rows'] * (1 if k == 'rank' else .9): raise RuntimeError(f"{b['n']}: 줄 수가 줄었음 {a['rows']} → {b['rows']}")


def save(text):
    keep = set(); n = 0
    for p, t in sorted(text.items(), key=lambda x: x[0] == 'index.json'):   # index 는 맨 마지막
        f = os.path.join(OUT, *p.split('/')); keep.add(os.path.normpath(f)); os.makedirs(os.path.dirname(f), exist_ok=True)
        try: same = open(f, encoding='utf-8', newline='').read() == t
        except OSError: same = False
        if not same: open(f, 'w', encoding='utf-8', newline='').write(t); n += 1
    for f in glob.glob(os.path.join(OUT, '**', '*.json'), recursive=True):
        if os.path.normpath(f) not in keep: os.remove(f)
    return n


def warn(msg):
    """/admin 수집 로그의 오늘 매출 기록에 경고 한 줄 (실패로 치지 않음 — 사이트는 시트에서 읽음)"""
    try:
        day = json.load(open(os.path.join(DATA, 'version.json'), encoding='utf-8'))['today']; p = os.path.join(DATA, 'runlog', day, 'sales.json')
        rec = json.load(open(p, encoding='utf-8')); rec['attempts'][-1]['msgs'].append(['w', f'사이트용 순위 파일 실패 → 시트에서 읽음 ({msg[:80]})'])
        json.dump(rec, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    except Exception as e: print('로그 기록 실패:', e)


def main(get=fetch):
    ver = json.load(open(os.path.join(DATA, 'version.json'), encoding='utf-8')); snap = json.load(open(os.path.join(DATA, 'snapshot.json'), encoding='utf-8'))
    for a in range(3):   # 방금 쓴 시트가 응답에 늦게 반영되면 잠시 뒤 다시
        try: idx, text, T = build(ver, get); sane(idx, snap); break
        except RuntimeError as e:
            if a == 2: raise
            print(f'  {e} — 45초 뒤 다시', flush=True); time.sleep(45)
    n = verify(idx, text, T); w = save(text)
    print(f"순위 파일 {len(text)}개 · {sum(len(t.encode()) for t in text.values()) / 1e6:.1f}MB · 시트와 {n:,}칸 모두 일치 · 새로 쓴 파일 {w}개", flush=True)


if __name__ == '__main__':
    try: main()
    except Exception as e:
        print(f'::warning::사이트용 순위 파일을 만들지 못함: {type(e).__name__} {e}', flush=True); warn(f'{type(e).__name__} {e}'); sys.exit(0)

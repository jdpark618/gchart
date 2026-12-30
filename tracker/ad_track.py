"""마케팅 추적 수집기 (11/06, 2단계 ①).
게임 하나의 KR 광고를 Meta 광고 라이브러리 · Google 광고 투명성 센터에서 모아 data/ads/ 에 저장 (사이트가 Pages 로 읽음).

방식: 패키지명 검색은 두 매체 모두 안 되므로 '패키지로 걸러 광고 계정을 찾고 → 그 계정으로 수집'
  · Meta  : 게임명 키워드 검색 → 연결 링크에 패키지가 들어간 광고의 '페이지' → 그 페이지 광고 전체 (페이지 ID 를 주면 바로)
  · Google: 광고주 이름 검색 → 후보 계정의 KR 소재 미리보기에 패키지가 든 것만 (광고주 ID 를 주면 그 계정만)
저장: data/ads/<pkg>.json (최신 1회분만, 덮어씀) · data/ads/img/<pkg>/*.webp (320px · 11/18 이전 소재는 .jpg 그대로) · data/ads/index.json (추적한 앱 목록)
실행: python tracker/ad_track.py --name 탕탕에이스 --pkg com.survivor.ace [--google-adv Habby] [--meta-page 123] [--google-adv-id AR...]"""
import argparse, asyncio, calendar, hashlib, io, json, os, re, shutil, time, urllib.request
from urllib.parse import quote
from PIL import Image
from playwright.async_api import async_playwright
from ad_terms import MATCH_VER, game_keys, nzk

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36'
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
clean = lambda v: re.sub(r"^[\s'\"`]+|[\s'\"`]+$", '', v or '')   # 입력값 앞뒤 따옴표·공백 제거

def cut_json(html, anchor):
    i = html.find(anchor)
    if i < 0: return None
    k = html.find('{"count"', i)
    if k < 0: return None
    d = 0
    for j in range(k, len(html)):
        if html[j] == '{': d += 1
        elif html[j] == '}':
            d -= 1
            if d == 0: return json.loads(html[k:j + 1])
    return None

async def meta_query(pg, qs):
    """광고 라이브러리 한 번 조회 → (전체 건수, 광고 목록). 첫 응답이 403(보안 확인)이어도 풀릴 때까지 기다림"""
    url = f'https://www.facebook.com/ads/library/?active_status=all&ad_type=all&country=KR&is_targeted_country=false&media_type=all{qs}'
    await pg.goto(url, wait_until='domcontentloaded', timeout=60000)
    err = None
    for _ in range(15):
        # 보안 확인이 풀리며 페이지가 넘어가는 순간에 읽으면 오류가 남 (12/30 Tidy House) → 기다렸다 다시 읽음 · 끝까지 못 읽으면 오류로 올림
        try: html, err = await pg.content(), None
        except Exception as e: html, err = '', e
        conn = cut_json(html, 'search_results_connection')
        if conn: return conn['count'], [a for e in conn['edges'] for a in e['node']['collated_results']]
        await pg.wait_for_timeout(1500)
    if err: raise err
    return None, []

def meta_norm(a):
    s = a['snapshot']; card = (s.get('cards') or [{}])[0] if s.get('cards') else {}
    v = (s.get('videos') or [{}])[0] if s.get('videos') else {}
    img = (s.get('images') or [{}])[0] if s.get('images') else {}
    link = s.get('link_url') or card.get('link_url') or ''
    return {'id': a['ad_archive_id'], 'page': s.get('page_name'), 'page_id': a.get('page_id'), 'start': a.get('start_date'), 'end': a.get('end_date'),
            'active': a.get('is_active'), 'plat': [p[:2] for p in (a.get('publisher_platform') or [])], 'fmt': s.get('display_format'),
            'body': ((s.get('body') or {}).get('text') or card.get('body') or '')[:300], 'title': (s.get('title') or card.get('title') or '')[:150],
            'store': 'iOS' if 'apple.com' in link else 'Play' if 'play.google' in link else '기타', 'link': (link.split('?')[0] + (('?id=' + re.search(r'[?&]id=([\w.]+)', link).group(1)) if 'play.google' in link and re.search(r'[?&]id=([\w.]+)', link) else ''))[:200],   # Play 는 ?id=패키지 를 남김 (11/25: 나중에도 어느 게임 링크인지 판정)
            'variants': a.get('collation_count') or 1,
            'thumb': v.get('video_preview_image_url') or img.get('resized_image_url') or img.get('original_image_url') or card.get('resized_image_url')
                     or card.get('video_preview_image_url') or card.get('original_image_url')   # 동적 소재(DCO)는 이미지가 카드·추가 소재 칸에 있음
                     or ((s.get('extra_videos') or [{}])[0] or {}).get('video_preview_image_url') or ((s.get('extra_images') or [{}])[0] or {}).get('resized_image_url') or '',
            # 크게 보기용 원본 주소 (11/09): Meta 주소는 며칠 뒤 만료되지만 매일 다시 받으니 집행 중 소재는 늘 새 주소 · 파일은 저장하지 않음
            'vsrc': (v.get('video_hd_url') or v.get('video_sd_url') or card.get('video_hd_url') or card.get('video_sd_url') or '')[:1500],   # 고화질 우선 (11/09)
            'isrc': (img.get('original_image_url') or card.get('original_image_url') or v.get('video_preview_image_url') or card.get('video_preview_image_url') or '')[:1500]}

async def meta(ctx, keys, pkg, page_id, ios=''):
    pg = await ctx.new_page(); out = {'query': ', '.join(keys), 'pages': [], 'count': 0, 'ads': [], 'log': []}
    pages = {}
    if page_id:
        for pid in page_id.split(','): pages[pid.strip()] = ''   # 매칭에서 찾은 페이지 ID (쉼표로 여러 개)
    else:
        # 1) 게임명 키워드(쉼표로 여러 개 · 각각 콜론 앞/뒤 · 콜론 뺀 형태) → 패키지가 링크에 든 광고의 페이지
        ads, seen = [], []
        names = list(dict.fromkeys(v for k in keys for v in [k, k.split(':')[0].strip(), k.split(':')[-1].strip(), k.replace(':', ' ')]))
        for q in names:
            if len(q) < 2: continue
            cnt, ads = await meta_query(pg, f'&q={quote(q)}&search_type=keyword_unordered')
            seen += ads
            hit = [a for a in ads if pkg in json.dumps(a['snapshot'], ensure_ascii=False)]
            out['log'].append({'keyword': q, 'count': cnt, 'got': len(ads), 'pkg_hit': len(hit)})
            for a in hit: pages[a.get('page_id')] = a['snapshot'].get('page_name')
            if pages: break
            await pg.wait_for_timeout(1200)
        # 패키지가 걸린 광고가 없으면(전부 iOS 링크 등) 페이지 이름이 게임명과 같은 페이지로
        if not pages and seen:
            nks = {re.sub(r'\W', '', k).lower() for k in keys}
            for a in seen:
                if re.sub(r'\W', '', a['snapshot'].get('page_name') or '').lower() in nks: pages[a.get('page_id')] = a['snapshot'].get('page_name')
            if pages: out['log'].append({'fallback': 'page_name'})
    # 2) 페이지의 한국어 광고 (비로그인 1회 30개 → 정렬·형식·상태를 바꿔 여러 번)
    #    국가 KR 조건은 '한국에 한 번이라도 노출된 광고'라 글로벌 공용(영어 등) 소재가 상위를 덮음 → 광고 언어 한국어로 한정 (11/06)
    ads = {}
    for pid in list(pages)[:3]:
        # 11/10: 30개 한도 안에서 '많이 미는 소재'가 빠지지 않게 — 기본(최신 순, 신규 소재 확보) + 집행 중 노출순(전체 · 영상 · 이미지) + 집행 중 + 종료
        #        노출 순위는 저장하지 않음 (모으는 범위만 바꿈). 노출순은 누적 기준이라 종료 소재가 상위를 덮지 않게 집행 중으로 한정
        IMP = '&active_status=active&sort_data[mode]=total_impressions&sort_data[direction]=desc'
        for v in ['', IMP, '&media_type=video' + IMP, '&media_type=image' + IMP, '&active_status=active', '&active_status=inactive']:
            cnt, got = await meta_query(pg, f'&search_type=page&view_all_page_id={pid}&content_languages[0]=ko{v}')
            if v == '' and cnt: out['count'] += cnt
            for a in got: ads[a['ad_archive_id']] = a
            await pg.wait_for_timeout(1000)
        out['pages'].append({'id': pid, 'name': pages[pid] or next((a['snapshot'].get('page_name') for a in ads.values() if a.get('page_id') == pid), '')})
    # own (11/24): 소재 원본(링크 · 카드)에 이 게임 패키지나 App Store ID 가 있는지 — 퍼블리셔 공용 페이지에서 다른 게임 소재를 거를 때 씀 (meta_filter)
    out['ads'] = sorted(({**meta_norm(a), 'own': (lambda r: pkg in r or bool(ios and ios in r))(json.dumps(a['snapshot'], ensure_ascii=False))} for a in ads.values()), key=lambda x: -(x['start'] or 0))
    out['lang'] = 'ko'
    return out

GOOGLE_JS = r"""
async ([q, advId, pkg, ios, since, known, other, cap, budget]) => {
  /* 한도 (11/19): 게임 하나에 새 미리보기 cap 건 · 이번 실행에 남은 예산 budget 건까지 (최근 노출 소재부터). 못 연 것은 다음 수집에서 이어서 확인
     막힘 감지: 최근 20건 중 절반 이상 실패하면 2분 쉬고, 다시 그러면 이 게임의 Google 미리보기를 멈춤 (blocked → 오후 예비 실행에서 다른 서버로 재시도) */
  let quota = Math.max(0, Math.min(cap ?? 300, budget ?? 800)), blocked = false;
  const otherSet = new Set(other || []);   // 다른 게임 소재로 이미 확인한 ID (11/18) → 다시 열지 않음
  const knownSet = new Set(known || []);   // 이미 저장된 소재 ID → 미리보기 없이 날짜만 갱신
  const ids = [pkg].concat(ios ? ['id' + ios] : []);   // Play 패키지 또는 iOS 앱 ID 가 든 소재
  /* 차단 대응 (11/26): 구글이 JSON 대신 HTML 페이지(차단 화면)를 주면 20초 · 60초 쉬고 다시. 그래도면 'Google 차단' 오류 → 이 게임은 보충 추적으로 넘어감 */
  const rpc = async (name, req) => {
    for (const w of [0, 20000, 60000]) {
      if (w) await new Promise(r => setTimeout(r, w));
      const r = await fetch(`/anji/_/rpc/${name}?authuser=`, { method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded' }, body: 'f.req=' + encodeURIComponent(JSON.stringify(req)) });
      const t = await r.text();
      if (r.ok && !/^\s*</.test(t)) return JSON.parse(t);
      var last = r.status;
    }
    throw new Error(`Google 차단 (HTML 응답 ${last}, 3번 시도)`);
  };
  let advs = advId ? advId.split(',').map(x => { const [id, name] = x.split('|'); return { id: id.trim(), name: (name || '').trim() }; }) : [];   // 'AR...|광고주명' 쉼표로 여러 개
  if (!advId && q) { const sg = await rpc('SearchService/SearchSuggestions', { 1: q, 2: 10, 3: 10 }); advs = (sg[1] || []).filter(x => x[1]).map(x => ({ id: x[1][2], name: (x[1][1] || '').trim(), region: x[1][3] })).slice(0, 5); }
  const res = { candidates: [], ads: [], seen: [], other: [] };
  for (const a of advs) {
    let all = [], tok = null;
    for (let p = 0; p < 12; p++) {
      const req = { 2: 100, 3: { 12: { 1: '', 2: true }, 13: { 1: [a.id] }, 8: [2410] }, 7: { 1: 1, 2: 0, 3: 2410 } };
      if (tok) req[4] = tok;
      const j = await rpc('SearchService/SearchCreatives', req); all = all.concat(j[1] || []); tok = j[2]; if (!tok) break;
    }
    const total = all.length;
    all.filter(c => otherSet.has(c[2])).forEach(c => res.other.push(c[2]));   // 목록에 남아 있는 것만 계속 기억
    all = all.filter(c => +(c[7]?.[1] || 0) >= since);   // 최근 N일(기본 30일) 안에 노출된 소재만
    all.filter(c => knownSet.has(c[2])).forEach(c => res.seen.push({ id: c[2], first: +c[6]?.[1], last: +c[7]?.[1], days: c[13] }));
    all = all.filter(c => !knownSet.has(c[2]) && !otherSet.has(c[2]));   // 처음 보는 소재만 미리보기
    /* 미리보기 없는 이미지 배너 (12/02): 미리보기 주소 대신 그림 주소만 와서 열 것도, 게임을 가려낼 글자도 없음 → 처음 볼 때 '확인 끝'으로 기억해 다시 보지 않음
       (전엔 한도 300건 안에서 그냥 넘기고 기억하지 않아, 최근 300건이 모두 배너인 계정은 매일 같은 300건만 보고 뒤 소재는 영영 못 봄 — FC 모바일 · Nexon Korea 84%) */
    const noPv = all.filter(c => !c[3]?.[1]?.[4]); noPv.forEach(c => res.other.push(c[2])); all = all.filter(c => c[3]?.[1]?.[4]);
    all.sort((x, y) => (+y[7]?.[1] || 0) - (+x[7]?.[1] || 0));   // 최근 노출 소재부터
    const fresh = all.length, take = blocked ? [] : all.slice(0, quota); quota -= take.length;
    let opened = 0;
    const pk = {}, codes = {}; let hit = 0;
    const wait = ms => new Promise(r => setTimeout(r, ms)), miss = k => { codes[k] = (codes[k] || 0) + 1; return false; };
    /* 미리보기 요청이 너무 많으면 구글이 막으므로 10건씩 간격을 두고, 계정당 1200건까지 */
    const one = async c => {   // true = 확인 끝 · false = 미리보기 실패 (응답 코드를 세어 둠)
        const u = c[3]?.[1]?.[4]; if (!u) return true;
        opened++;
        let t = ''; try { const r = await fetch(u); if (!r.ok) return miss(r.status); t = await r.text(); } catch (e) { return miss('net'); }
        new Set((t.match(/(?:com|jp|kr|net|io|co)\.[a-z0-9_]+\.[a-z0-9_.]+/gi) || []).map(x => x.replace(/\.+$/, '')).filter(x => !/^com\.(google|android)\./i.test(x))).forEach(x => { pk[x] = (pk[x] || 0) + 1; });
        if (!ids.some(x => t.includes(x))) { if (t.length >= 200) res.other.push(c[2]); return true; }   // 내용이 온전할 때만 '다른 게임 소재'로 기억
        hit++;
        // 유튜브 영상 ID: 썸네일 주소(ytimg.com/vi/ID) 또는 앱 광고 영상 설정값(video_videoId: 'ID') — 후자는 영상형 앱 광고에서만 보임 (11/06)
        const yt = (t.match(/ytimg\.com\/vi\/([\w-]+)/) || t.match(/videoId(?:\\x27|\\x22|['":\s=])+([\w-]{11})/) || [])[1] || '';
        // 이미지: 배너(simgad) → 없으면 스토어 기반 앱 광고의 대표 이미지(coverImage) · 첫 스크린샷 (11/06: 영상 ID 도 배너도 없는 앱 광고 보완)
        const asset = k => { const m = t.match(new RegExp(k + '(?:\\\\x27|\\\\x22|[\'":\\s=])+((?:https:)?//lh3\\.googleusercontent\\.com/[\\w-]+)')); return m ? (m[1].startsWith('//') ? 'https:' + m[1] : m[1]) : ''; };
        const img = ((t.match(/https:\\?\/\\?\/tpc\.googlesyndication\.com\\?\/(?:archive\\?\/)?simgad[^"'\\\s)]+/) || [])[0] || '').replace(/\\\//g, '/') || (yt ? '' : asset('coverImage') || asset('screenshot1'));
        const lines = [...new Set((t.match(/[가-힣A-Za-z0-9][^"\\<>{}]{3,80}/g) || []).map(s => s.replace(/^x(27|3e)/, '').trim()).filter(s => /[가-힣]/.test(s) && !/광고|의견|사용자|검토|종료|감사|설치|계속|문제|다운로드 수|카테고리|앱 관련|신규 앱|평점|건너뛰기|초 후|이 광고|닫기|스폰서|개발자|받기|앱 열기/.test(s)))].slice(0, 4);
        res.ads.push({ id: c[2], adv: a.id, fmt: c[4], first: +c[6]?.[1], last: +c[7]?.[1], days: c[13], yt, img, lines });
        return true;
    };
    let bad = [], win = [], paused = false, stopAt = take.length;
    /* 1차 확인 (11/19 속도 낮춤): 5건씩 · 0.3초 간격 — 10건씩 · 0.12초일 때 순간 초당 15~20회라 429(요청 과다)가 많았음 */
    for (let i = 0; i < take.length; i += 5) {
      await wait(300);
      const part = take.slice(i, i + 5), ok = await Promise.all(part.map(one));
      part.forEach((c, k) => { if (!ok[k]) bad.push(c); });
      win = win.concat(ok).slice(-20);
      if (win.length >= 20 && win.filter(x => !x).length >= 10){
        if (!paused){ paused = true; win = []; await wait(120000); }
        else { blocked = true; stopAt = i + 5; break; }
      }
    }
    /* 실패분 재시도 (11/18): 15초 쉬고 3건씩 천천히 · 계정당 300건까지 · 처음 30건이 하나도 안 열리면 아직 막힌 것으로 보고 멈춤 (다음 날 다시 조회) */
    const failedFirst = bad.length;
    if (bad.length && !blocked) {
      await wait(15000);
      const left = []; let tried = 0, back = 0, i = 0;
      for (; i < Math.min(bad.length, 300); i += 3) {
        if (tried >= 30 && !back) break;
        await wait(700);
        const part = bad.slice(i, i + 3), ok = await Promise.all(part.map(one));
        part.forEach((c, k) => { tried++; if (ok[k]) back++; else left.push(c); });
      }
      bad = left.concat(bad.slice(i));
    }
    res.candidates.push({ ...a, creativesKR: total, newRecent: fresh, remembered: otherSet.size, opened, deferred: fresh - stopAt, noPreview: noPv.length, blocked, paused, matched: hit, failed: bad.length, failedFirst, codes, topPkgs: Object.entries(pk).sort((x, y) => y[1] - x[1]).slice(0, 5) });
  }
  return res;
}
"""

async def google(ctx, adv_q, adv_id, pkg, ios='', since=0, known=(), other=(), cap=300, budget=800):
    pg = await ctx.new_page(); out = {'query': adv_q, 'advertisers': [], 'candidates': [], 'ads': []}
    await pg.goto('https://adstransparency.google.com/?region=KR&hl=ko', wait_until='domcontentloaded', timeout=60000)
    await pg.wait_for_timeout(2500)
    r = await pg.evaluate(GOOGLE_JS, [adv_q, adv_id, pkg, ios, since, list(known), list(other), cap, budget])
    out['candidates'] = r['candidates']; out['ads'] = sorted(r['ads'], key=lambda x: -(x['last'] or 0)); out['seen'] = r.get('seen', []); out['other'] = r.get('other', [])
    out['advertisers'] = [{'id': c['id'], 'name': c['name']} for c in r['candidates'] if c['matched'] or adv_id]
    return out

def save_thumb(url, d):
    if not url: return ''
    key = hashlib.md5(url.split('?')[0].encode()).hexdigest()[:12]; path = os.path.join(d, key + '.webp')
    if os.path.exists(os.path.join(d, key + '.jpg')): return key + '.jpg'   # 이미 받은 JPG 는 그대로 (11/18 WebP 전환 · 바꾸면 git 이력만 늘어남)
    if not os.path.exists(path):
        try:
            b = urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA}), timeout=30).read()
            im = Image.open(io.BytesIO(b)).convert('RGB'); im.thumbnail((320, 320)); im.save(path, 'WEBP', quality=70, method=6)
        except Exception as e:
            print('thumb fail', url[:70], e); return ''
    return key + '.webp'

nz = lambda v: re.sub(r'[\s:：·\-]', '', v or '').lower()   # 이름 비교용: 띄어쓰기·콜론 무시
STORE_LB = re.compile(r'^(출시 예정|속도감 있는 게임|등록|사전 등록|지금 예약|예약하기|설치|받기|열기|앱 열기|개발자)$')

async def play_title(ctx, pkg):
    """Google Play 정식 이름 (문구에서 게임 이름 줄을 거르는 데 씀)"""
    pg = await ctx.new_page()
    await pg.goto(f'https://play.google.com/store/apps/details?id={pkg}&hl=ko&gl=KR', wait_until='domcontentloaded', timeout=45000)
    t = await pg.title()
    return re.sub(r'\s*-\s*Google Play.*$', '', t).strip()

async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--name', required=True); ap.add_argument('--pkg', required=True)
    ap.add_argument('--google-adv', default=''); ap.add_argument('--meta-page', default=''); ap.add_argument('--google-adv-id', default=''); ap.add_argument('--ios', default='')
    ap.add_argument('--publisher', default=''); ap.add_argument('--rematch', action='store_true')
    ap.add_argument('--google-later', action='store_true')   # 차단 (11/26): 앞 게임들이 Google 에 막혀 이 게임은 Google 을 건드리지 않고 보충 추적으로 넘김
    ap.add_argument('--google-only', action='store_true')   # 보충 추적 (11/19): Meta · 매칭 · 순위는 그대로 두고 Google 소재만 이어서 받음
    ap.add_argument('--g-cap', type=int, default=300); ap.add_argument('--g-budget', type=int, default=800)   # Google 미리보기 한도 (11/19): 게임당 · 이번 실행에 남은 예산
    ap.add_argument('--pool', default=''); ap.add_argument('--no-rematch', action='store_true')   # 순번 교체(11/18): 어느 차트에서 뽑혔는지 · 오늘 재매칭 한도를 다 썼으면 건너뜀
    ap.add_argument('--ranks', default=''); ap.add_argument('--rank-date', default='')   # 'popular:2,sales:3' — 매일 TOP5 추적(daily_top5.py)에서 넘김
    a = ap.parse_args(); pkg = clean(a.pkg)
    keys = [clean(k) for k in a.name.split(',') if clean(k)]; name = keys[0]   # '먼작귀 포켓, 먼작귀' → 검색어 여러 개, 첫 값이 표시 이름
    t0 = time.time(); now = int(time.time()); res = {'name': name, 'pkg': pkg, 'country': 'KR', 'tracked_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    # 계정 목록(data/ads/accounts.json): 매칭된 게임은 저장된 계정으로 · 처음이면(또는 --rematch) 매칭 전체(최근 90일 기준)
    ACC = os.path.join(ROOT, 'data', 'ads', 'accounts.json')
    accounts = json.load(open(ACC, encoding='utf-8')) if os.path.exists(ACC) else {}
    acc = None if a.rematch else accounts.get(pkg)
    prev_p = os.path.join(ROOT, 'data', 'ads', f'{pkg}.json')
    prev = json.load(open(prev_p, encoding='utf-8')) if os.path.exists(prev_p) and acc else {}   # 처음 매칭이면 이전 결과는 버리고 새로
    if a.google_only:
        if not prev or not (acc or {}).get('google'): print('보충 추적: 저장된 결과 · Google 계정이 없어 건너뜀'); return
        res['tracked_at'] = prev.get('tracked_at', res['tracked_at']); res['google_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())   # 추적일(조회 순번 기준)은 그대로
    async with async_playwright() as p:
        b = await p.chromium.launch()
        ctx = await b.new_context(locale='ko-KR', user_agent=UA, viewport={'width': 1366, 'height': 900})
        async def do_match(want=('meta', 'google')):
            from ad_match import match_game
            mpg = await ctx.new_page(); gpg = await ctx.new_page()
            if 'google' in want:
                # 다시 찾기가 한 실행에 몰려도 광고 투명성 센터가 막지 않게, Google 을 뒤지기 전에 쉼 (게임마다 따로 실행되므로 게임 사이 간격이 됨)
                if acc: await asyncio.sleep(40)
                await gpg.goto('https://adstransparency.google.com/?region=KR&hl=ko', wait_until='domcontentloaded', timeout=60000); await gpg.wait_for_timeout(2500)
            pub = clean(a.publisher) or next((r[6] for c in ('sales', 'popular') for r in json.load(open(os.path.join(ROOT, 'data', 'snapshot.json'), encoding='utf-8'))['charts']['gp']['kr'][c]['rows'] if r[4] == pkg), '')
            return await match_game(ctx, mpg, gpg, {'name': name, 'pkg': pkg, 'publisher': pub}, days=90, want=want)
        # 재매칭 (11/09): 처음 매칭에서 못 찾은 매체(Meta 페이지 또는 Google 광고주)는 7일마다 다시 찾음 — 출시 직후엔 광고가 없다가 나중에 시작하는 게임 대비
        # 찾는 방법이 바뀌면(MATCH_VER, 11/13) 예전 방법으로 찾은 게임은 다시 찾음 — 이미 찾은 Google 계정에 새로 찾은 계정을 더함 (한 회사가 계정 여러 개로 나눠 광고).
        # Google 계정이나 Meta 페이지가 없는 게임은 바로, 둘 다 있는 게임은 마지막으로 찾은 지 7일이 지나면 (하루에 몰리면 광고 투명성 센터가 막으므로 나눠서)
        stale = bool(acc) and acc.get('ver') != MATCH_VER
        if acc and not a.google_only and not a.no_rematch and not (a.meta_page or a.google_adv_id) and (stale or not acc.get('meta_pages') or not acc.get('google')):
            last = acc.get('rematched_at') or acc.get('matched_at') or ''
            try: due = (stale and (not acc.get('google') or not acc.get('meta_pages'))) or time.time() - calendar.timegm(time.strptime(last[:19], '%Y-%m-%dT%H:%M:%S')) >= 7 * 86400
            except Exception: due = True
            if due:
                # 빠진 쪽만 다시 찾음 (Meta 만 없으면 Meta 만). 둘 다 있으면(7일마다) Google 만 — 한 회사가 계정을 나눠 쓰는 경우의 새 계정
                want = [k for k, has in (('meta', acc.get('meta_pages')), ('google', acc.get('google'))) if not has] or ['google']
                m = await do_match(want); got = []
                if not acc.get('meta_pages') and m['meta'].get('pages'): acc['meta_pages'] = [x['id'] for x in m['meta']['pages']]; acc['meta_by'] = m['meta'].get('by', ''); got.append('meta')
                have = {g['id'] for g in acc.get('google', [])}; new = [g for g in m['google'].get('matched', []) if g['id'] not in have]
                if new: acc['google'] = acc.get('google', []) + new; got.append('google')
                if not acc.get('ios') and m['appstore'].get('ios_id'): acc['ios'] = m['appstore']['ios_id']
                if not any(m[k].get('error') for k in ('meta', 'google')): acc['ver'] = MATCH_VER   # 조회가 실패했으면 다음 추적 때 다시
                acc['rematched_at'] = res['tracked_at']; acc['google_log'] = match_log(m); accounts[pkg] = acc; res['rematch'] = got
        if not acc and not (a.meta_page or a.google_adv_id):
            m = await do_match()
            acc = {'meta_pages': [x['id'] for x in m['meta'].get('pages', [])], 'google': m['google'].get('matched', []), 'ios': m['appstore'].get('ios_id', ''),
                   'meta_by': m['meta'].get('by', ''), 'matched_at': res['tracked_at'], 'google_log': match_log(m)}
            if not m['google'].get('error'): acc['ver'] = MATCH_VER
            accounts[pkg] = acc; res['match'] = {'meta_by': acc['meta_by'], 'google_by': [g['by'] for g in acc['google']]}
        elif not acc:
            acc = {'meta_pages': [x for x in clean(a.meta_page).split(',') if x], 'google': [{'id': x.split('|')[0], 'name': (x.split('|') + [''])[1]} for x in clean(a.google_adv_id).split(',') if x],
                   'ios': clean(a.ios), 'matched_at': res['tracked_at']}
            accounts[pkg] = acc
        meta_page = ','.join(acc.get('meta_pages', []))
        gadv = ','.join(f"{g['id']}|{g.get('name', '')}" for g in acc.get('google', []))
        if a.google_only: res['meta'] = prev.get('meta') or {'ads': []}
        else:
            try: res['meta'] = await meta(ctx, keys, pkg, meta_page, acc.get('ios', '')) if meta_page else {'pages': [], 'count': 0, 'ads': [], 'log': [{'skip': 'Meta 계정 없음'}]}
            except Exception as e: res['meta'] = {'error': str(e)[:300], 'ads': []}
        # 재시도 (11/06): 이전엔 광고가 있었는데 이번 조회가 비거나, 조회가 오류로 끝나면(12/30) 일시 차단일 수 있어 30초 쉬고 한 번 더
        m_err = res['meta'].get('error')
        if not a.google_only and meta_page and (m_err or (not res['meta'].get('ads') and prev.get('meta', {}).get('ads'))):
            await asyncio.sleep(30)
            try: res['meta'] = await meta(ctx, keys, pkg, meta_page, acc.get('ios', '')); res['meta'].setdefault('log', []).append({'retry': True, 'got': len(res['meta'].get('ads', [])), **({'was': m_err} if m_err else {})})   # got = 재시도에서 실제로 받은 수 (병합 전)
            except Exception as e: res['meta'] = {'error': str(e)[:300], 'ads': []}
        # 다른 게임 소재로 확인된 ID (11/18): data/ads/checked/<pkg>.json · 사이트가 읽는 파일이 커지지 않게 따로 둠 · iOS ID 가 새로 잡히면 기준이 달라지므로 처음부터 다시 확인
        ck_p, ios_now = os.path.join(ROOT, 'data', 'ads', 'checked', f'{pkg}.json'), acc.get('ios', '') or clean(a.ios)
        ck = json.load(open(ck_p, encoding='utf-8')) if os.path.exists(ck_p) else {}
        other = ck.get('ids', []) if ck.get('ios', '') == ios_now else []
        known = [x['id'] for x in prev.get('google', {}).get('ads', []) if x.get('yt') or x.get('img')]   # 썸네일 없는 소재는 다시 미리보기 (영상 ID 추출 보완분 반영)
        if gadv and a.google_later: res['google'] = {'error': 'Google 차단으로 보충 추적에 넘김', 'blocked_skip': True, 'ads': []}
        else:
            try: res['google'] = await google(ctx, '', gadv, pkg, acc.get('ios', '') or clean(a.ios), now - (30 if prev else 90) * 86400, known, other, a.g_cap, a.g_budget) if gadv else {'advertisers': [], 'candidates': [], 'ads': []}
            except Exception as e: res['google'] = {'error': str(e)[:300], 'ads': []}
        # 재시도: 광고주 조회가 전부 0건(또는 오류)이면 일시 차단일 수 있어 30초 쉬고 한 번 더 (11/06 WOS 0건 사례) · 차단 화면이면 rpc 가 이미 3번 해 봤으므로 다시 안 함
        if gadv and not a.google_later and 'Google 차단' not in str(res['google'].get('error', '')) and (res['google'].get('error') or not any(c.get('creativesKR') for c in res['google'].get('candidates', []))):
            await asyncio.sleep(30)
            try: res['google'] = await google(ctx, '', gadv, pkg, acc.get('ios', '') or clean(a.ios), now - (30 if prev else 90) * 86400, known, other, a.g_cap, a.g_budget); res['google']['retry'] = True
            except Exception as e: res['google'] = {'error': str(e)[:300], 'ads': []}
        try: res['title'] = prev.get('title', '') if a.google_only else await play_title(ctx, pkg)
        except Exception: res['title'] = ''
        await b.close()
    # Google 문구 정리: 게임 이름(검색어·Play 정식 이름)과 그 조각 · 스토어 카드 라벨 · 깨진 따옴표(x22 등) 제거 → 실제 광고 문구만
    names = [nz(v) for v in keys + [res['title']] if nz(v)]
    for x in res['google'].get('ads', []):
        x['lines'] = [l for l in (re.sub(r'^x(22|27|3e)', '', s).strip() for s in x.get('lines', []))
                      if nz(l) and not STORE_LB.match(l) and not any(nz(l) in n for n in names)]
    # 썸네일: 새 소재만 받음 (이미 받은 파일은 그대로 · 같은 소재면 같은 파일 이름)
    d = os.path.join(ROOT, 'data', 'ads', 'img', pkg)
    if not prev: shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d, exist_ok=True)
    if not a.google_only:   # 보충 추적은 Meta 를 다시 받지 않음 (저장된 썸네일 파일 이름 그대로)
        for x in res['meta'].get('ads', []): x['thumb'] = save_thumb(x.pop('thumb', ''), d)
    for x in res['google'].get('ads', []): x['thumb'] = save_thumb(f"https://i.ytimg.com/vi/{x['yt']}/hqdefault.jpg" if x.get('yt') else x.get('img'), d)
    # 이전 결과와 병합: Meta 는 ID 기준 최신 값으로, Google 은 저장된 소재의 날짜를 목록 값으로 갱신 + 새 소재 추가
    # Meta 마지막 확인 시각: 비로그인 30개 한도로 그날 안 걸린 소재는 예전 '집행 중' 상태가 남으므로, 화면은 이 값이 마지막 추적일과 같을 때만 집행 중으로 봄
    if not a.google_only:
        for x in res['meta'].get('ads', []): x['seen'] = now
    if prev:
        # 오류로 끝나면 이전 표시(한국어 조회 · 페이지 · 건수)를 이어받음 (12/30): lang 이 빠지면 다음 추적에서 저장된 소재를 옛 형식으로 보고 버림
        if res['meta'].get('error'): res['meta'].update({k: prev['meta'][k] for k in ('lang', 'pages', 'count') if k in prev.get('meta', {})})
        mm = {x['id']: x for x in prev.get('meta', {}).get('ads', [])} if prev.get('meta', {}).get('lang') == 'ko' else {}   # 한국어 조회 이전(전체 언어) 결과는 버림
        mm.update({x['id']: x for x in res['meta'].get('ads', [])})
        res['meta']['ads'] = sorted(mm.values(), key=lambda x: -(x.get('start') or 0))
        gm = {x['id']: x for x in prev.get('google', {}).get('ads', [])}
        for s in res['google'].get('seen', []):
            if s['id'] in gm: gm[s['id']].update(s)
        gm.update({x['id']: x for x in res['google'].get('ads', [])})
        res['google']['ads'] = sorted(gm.values(), key=lambda x: -(x.get('last') or 0))
        res['google'].pop('seen', None)
    res['meta']['ads'], res['meta']['dropped'], res['meta']['page_class'] = meta_filter(res['meta'].get('ads', []), game_keys(keys + [res.get('title', '')]), acc.get('ios', '') or clean(a.ios))
    res['meta']['ads'], res['meta']['dup'], res['meta']['shared_with'] = cross_guard(pkg, res['meta']['ads'], acc, accounts)
    res['meta']['dropped'] += res['meta']['dup']
    if res['meta']['dropped']: res['meta']['count'] = len(res['meta']['ads'])   # 공용 페이지면 페이지 전체 건수 대신 이 게임 소재 수
    oth = res['google'].pop('other', None)
    if oth is not None:   # 조회가 오류로 끝났으면 기존 기록 유지
        os.makedirs(os.path.dirname(ck_p), exist_ok=True)
        json.dump({'ios': ios_now, 'ids': sorted(set(oth))}, open(ck_p, 'w', encoding='utf-8'))
    # 더 이상 쓰지 않는 썸네일 파일 정리 (예: 한국어 조회로 바뀌며 빠진 소재)
    used = {x.get('thumb') for k in ('meta', 'google') for x in res[k].get('ads', [])}
    for f in os.listdir(d):
        if f not in used: os.remove(os.path.join(d, f))
    res['google']['advertisers'] = res['google'].get('advertisers') or [{'id': g['id'], 'name': g.get('name', '')} for g in acc.get('google', [])]
    json.dump(accounts, open(ACC, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    res['sec'] = round(time.time() - t0, 1)
    os.makedirs(os.path.join(ROOT, 'data', 'ads'), exist_ok=True)
    # 보충 대상 표시 (11/26): Google 조회가 오류로 끝나면 pending → 보충 추적(catchup.py)이 다른 서버에서 다시. 성공하면 지워짐
    if gadv and res['google'].get('error'): res['google']['pending'] = True
    json.dump(res, open(os.path.join(ROOT, 'data', 'ads', f'{pkg}.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    ip = os.path.join(ROOT, 'data', 'ads', 'index.json')
    idx = json.load(open(ip, encoding='utf-8')) if os.path.exists(ip) else []
    # 개발사명 (사이트 목록 검색용, 11/06): 입력값 → 순위 스냅샷(Play KR 매출·인기) → 이전 목록 값 → Google 광고주명
    try: snap_pub = next((r[6] for c in ('sales', 'popular') for r in json.load(open(os.path.join(ROOT, 'data', 'snapshot.json'), encoding='utf-8'))['charts']['gp']['kr'][c]['rows'] if r[4] == pkg), '')
    except Exception: snap_pub = ''
    publisher = clean(a.publisher) or snap_pub or next((x.get('publisher', '') for x in idx if x['pkg'] == pkg), '') or ', '.join(g['name'] for g in res['google'].get('advertisers', []) if g.get('name'))
    # 순위 추적 구분 (11/09): 이번에 받은 순위가 있으면 그것, 없으면(수동 실행) 이전 목록 값 유지 → 사이트가 인기/매출 순위 추적으로 나눔
    prev_ent = next((x for x in idx if x['pkg'] == pkg), {})
    ranks = {k: int(v) for k, v in (kv.split(':') for kv in clean(a.ranks).split(',') if ':' in kv) if v.strip().isdigit()}
    charts, rank_date = (ranks, clean(a.rank_date)) if ranks else (prev_ent.get('charts', {}), prev_ent.get('rank_date', ''))
    # TOP5 에 든 날 수 (11/12): 순위일이 새 날짜로 바뀔 때만 하루 더함 (수동 실행 · 같은 날 재실행은 그대로)
    days = prev_ent.get('days', 0) + (1 if ranks and rank_date != prev_ent.get('rank_date') else 0)
    idx = [x for x in idx if x['pkg'] != pkg] + [{'pkg': pkg, 'name': name, 'publisher': publisher, 'charts': charts, 'rank_date': rank_date, 'pool': sorted(set(prev_ent.get('pool', [])) | ({clean(a.pool)} if clean(a.pool) else set())),
           'aliases': sorted({g['name'] for g in res['google'].get('advertisers', []) if g.get('name')} | {p['name'] for p in res['meta'].get('pages', []) if p.get('name')}),   # 광고주 법인명(한글 포함) · Meta 페이지명 → 검색용
           'tracked_at': res['tracked_at'], 'days': days, **live_stats(res, now),
           'meta': len(res['meta'].get('ads', [])), 'meta_total': res['meta'].get('count', 0), 'google': len(res['google'].get('ads', []))}]
    json.dump(sorted(idx, key=lambda x: x['tracked_at'], reverse=True), open(ip, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    summary = {'name': name, 'pkg': pkg, 'sec': res['sec'],
               'meta': {k: res['meta'].get(k) for k in ('pages', 'count', 'log', 'error')} | {'ads': len(res['meta'].get('ads', []))},
               'google': {'advertisers': res['google'].get('advertisers'), 'candidates': res['google'].get('candidates'), 'ads': len(res['google'].get('ads', [])), 'error': res['google'].get('error')}}
    print(json.dumps(summary, ensure_ascii=False, indent=1))

def meta_filter(ads, gk, ios=''):
    """다른 게임 소재 거르기 (11/24 · 11/25 보강). 돌려줌: (남긴 소재, 뺀 개수, 페이지별 판정)
    ① 스토어 링크가 다른 앱: 새 소재(own 있음)가 Play(· iOS ID 를 알면 App Store)로 가는데 이 게임 ID 가 없으면 어느 페이지든 뺌
    ② 페이지 판정: 이름이 게임과 겹치면 '이름' → 전부 남김
       새 소재 5건 이상이면 이 게임 소재 비율로 — 80% 이상 '전용'(전부 남김) · 미만 '공용'(이 게임 소재만, 예전 소재는 게임 이름이 있거나 같은 페이지 새 소재와 제목이 같을 때만)
       새 소재가 모자라면 '보류' → 예전 규칙(절반 이상이 이 게임 소재면 전부, 아니면 이 게임 소재만 · 예전 소재는 스토어 링크면 이 게임으로 봄)"""
    named_txt = lambda x: any(k in nzk((x.get('title') or '') + (x.get('body') or '') + (x.get('link') or '')) for k in gk)
    def mine(x):
        if x.get('own') or named_txt(x): return True
        return False if 'own' in x else x.get('store') in ('Play', 'iOS')
    wrong = lambda x: x.get('own') is False and (x.get('store') == 'Play' or (ios and x.get('store') == 'iOS'))
    by = {}
    for x in ads: by.setdefault(x.get('page_id'), []).append(x)
    keep, cls = [], {}
    for pid, xs in by.items():
        p, fresh = nzk(xs[0].get('page') or ''), [x for x in xs if 'own' in x]
        xs = [x for x in xs if not wrong(x)]
        ratio = sum(bool(x.get('own') or named_txt(x)) for x in fresh) / len(fresh) if fresh else 0
        if not p or any(len(p) >= 2 and (k in p or p in k) for k in gk): c, kept = '이름', xs
        elif len(fresh) >= 5 and ratio >= 0.8: c, kept = '전용', xs
        elif len(fresh) >= 5:
            tl = {nzk(x.get('title') or '') for x in fresh if x.get('own')} - {''}
            c, kept = '공용', [x for x in xs if x.get('own') or named_txt(x) or ('own' not in x and nzk(x.get('title') or '') in tl)]
        else: c, kept = '보류', xs if sum(map(mine, xs)) * 2 >= len(xs) else [x for x in xs if mine(x)]
        keep += kept
        cls[pid or ''] = {'name': xs[0].get('page') if xs else '', 'class': c, 'fresh': len(fresh), 'ratio': round(ratio, 2)}
    keep.sort(key=lambda x: -(x.get('start') or 0))
    return keep, len(ads) - len(keep), cls

def cross_guard(pkg, ads, acc, accounts):
    """게임 사이 중복 (11/25): 다른 게임 파일에 이 게임 패키지 근거(own)로 저장된 같은 Meta 소재 ID 는 여기서 뺌 (여기도 own 이면 남김)
    · 같은 Meta 페이지가 다른 게임에도 매칭돼 있으면 그 게임 목록을 돌려줌 (수집 로그 경고용). 돌려줌: (남긴 소재, 뺀 개수, 페이지 공유 게임)"""
    owned = set()
    for f in os.listdir(os.path.join(ROOT, 'data', 'ads')):
        if not f.endswith('.json') or f in ('accounts.json', 'index.json', 'rotation.json') or f == f'{pkg}.json': continue
        try: d = json.load(open(os.path.join(ROOT, 'data', 'ads', f), encoding='utf-8'))
        except Exception: continue
        if isinstance(d, dict): owned |= {x['id'] for x in (d.get('meta') or {}).get('ads', []) if x.get('own')}
    kept = [x for x in ads if x.get('own') or x['id'] not in owned]
    mine = set(acc.get('meta_pages') or [])
    shared = sorted(k for k, v in accounts.items() if k != pkg and isinstance(v, dict) and mine & set(v.get('meta_pages') or []))
    return kept, len(ads) - len(kept), shared

def match_log(m):
    """Meta 검색어(검색어:광고 수) · Google 광고주를 무엇으로 찾아봤는지 요약 (accounts.json 에 남김 → '왜 못 찾았나'를 나중에 확인)"""
    g = m.get('google', {})
    return {'meta': [f"{t.get('q')}:{t.get('count')}" for t in m.get('meta', {}).get('tried', [])][:12], 'names': g.get('names', []), 'domains': [d.get('d') for d in g.get('domainLog', []) if d.get('creatives')], 'candidates': g.get('candidates', 0), **({'error': g['error']} if g.get('error') else {}),
            'previews': g.get('previews'), 'failed': g.get('failed'), 'checked': [{'name': c.get('name'), 'region': c.get('region'), 'from': c.get('from'), 'recent': c.get('recent'), 'previews': c.get('previews'), 'failed': c.get('failed'), 'hit': c.get('hit')} for c in g.get('checked', []) if c.get('recent') or c.get('hit')][:16]}

def live_stats(res, now):
    """목록(index)에 넣는 오늘의 신호 (11/12): 집행 중 소재 수 · 최근 7일 안에 시작한 소재 수. 사이트의 집행 중 기준과 같음
    (Meta = 활성 + 최근 3일 안의 추적에서 확인 · Google = 최근 3일 안에 노출) · 날짜는 한국 시간"""
    day = lambda ts: int((ts or 0) + 9 * 3600) // 86400
    tk = day(now); m, g = res.get('meta', {}).get('ads', []), res.get('google', {}).get('ads', [])
    return {'meta_live': sum(1 for x in m if x.get('active') and day(x.get('seen') or now) >= tk - 2), 'google_live': sum(1 for x in g if day(x.get('last')) >= tk - 2),
            'meta_new7': sum(1 for x in m if day(x.get('start')) >= tk - 6), 'google_new7': sum(1 for x in g if day(x.get('first')) >= tk - 6)}

if __name__ == '__main__':   # ad_match.py 가 함수만 가져다 씀
    asyncio.run(main())

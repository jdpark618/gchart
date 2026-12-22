"""
wame.is 신작 캘린더 크롤러 → Google Sheets "월간신작DB" 적재

수정 사항 요약
  1. 타임존을 Asia/Seoul로 고정 (GitHub Actions는 UTC로 돌기 때문)
  2. clear() 후 append 하던 비원자적 쓰기를 update() 한 번으로 교체 + 백업 시트 생성
  3. get_all_values()로 읽어 gspread의 숫자 강제변환 제거 (has_changes 오탐 해소)
  4. 중복 판정 키를 게임ID 기준으로 변경, 레거시 중복은 자동 병합
  5. 캘린더에서 사라진 행 삭제 + 대량 삭제 방지 가드
  6. bare except 제거, 로깅 추가
  7. 상세정보 무한 재시도 방지 (상세확인일시 기반 백오프)
"""

import logging
import os
import json
import random
import re
import sys
import time
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import gspread
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

# ──────────────────────────────────────────────────────────────
# 설정
# ──────────────────────────────────────────────────────────────

KST = ZoneInfo("Asia/Seoul")

SHEET_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1CW7Xr3eWBUKBPC0DXRDsqqrx2itUlzZfXPVF2hUoMAw/edit"
)
DB_SHEET_NAME = "월간신작DB"
CONFIG_SHEET_NAME = "설정"
BACKUP_SHEET_NAME = "월간신작DB_백업"

HEADERS = [
    "출시일", "게임명", "플랫폼", "퍼블리셔", "출시유형",
    "게임ID", "아이콘", "한줄설명", "스크린샷",
    "최종확인일시", "상세확인일시",
]
LAST_COL = chr(ord("A") + len(HEADERS) - 1)  # "K"

# ── 설계 결정 1 ────────────────────────────────────────────────
# 같은 게임(게임ID)인데 출시유형만 다른 카드를 별개 행으로 둘지 여부.
#   True(기본) = 별개 행으로 유지.
#                wame는 한 게임을 "테스트 9/8", "정식 출시 9/21" 처럼
#                복수 일정으로 등재하므로 병합하면 한쪽이 유실된다.
#                유형이 제자리에서 바뀌는 경우(사전예약→정식출시)는
#                옛 행이 삭제 로직에 걸려 정리되므로 중복이 남지 않는다.
#   False      = 한 행으로 병합, 출시유형은 최신 관측값으로 덮어씀
INCLUDE_RELEASE_TYPE_IN_KEY = True

# ── 설계 결정 1-b ──────────────────────────────────────────────
# 플랫폼을 중복 판정 키에 포함할지 여부.
#   False(기본) = 키에서 제외하고 갱신 대상 속성으로 취급.
#                 wame는 "PC / 모바일" 처럼 결합 문자열로 표기하므로
#                 플랫폼은 행을 가르는 차원이 아니다. 키에 넣으면
#                 표기가 바뀔 때마다 삭제+신규로 churn이 발생한다.
#   True       = 플랫폼별 별개 행 (플랫폼이 안정적으로 분리될 때만)
INCLUDE_PLATFORM_IN_KEY = False

# ── 설계 결정 2 ────────────────────────────────────────────────
# 게임ID를 못 뽑은 행의 중복 판정을 정규화한 게임명+플랫폼으로 폴백할지 여부.
# False로 두면 ID 없는 행은 절대 병합되지 않습니다(안전하지만 중복이 남음).
USE_NAME_FALLBACK_KEY = True

# ── 설계 결정 3 ────────────────────────────────────────────────
# 레거시 중복 정리 범위. True면 매 실행마다 DB 전체를 게임ID 기준으로 병합합니다.
# (첫 실행에서 과거 중복이 한 번에 정리됩니다)
MERGE_LEGACY_DUPLICATES = True

# ── 안전 가드 ──────────────────────────────────────────────────
MIN_SCRAPE_RETENTION = 0.5   # 스캔 범위 내 기존 행 대비 수집량이 이 비율 미만이면 쓰기 중단
MAX_DELETE_RATIO = 0.30      # 삭제 대상이 스캔 범위 행의 이 비율을 넘으면 삭제만 건너뜀
MAX_DELETE_ABS = 20          # 위 비율 계산의 하한 (소규모일 때 과민반응 방지)
CREATE_BACKUP = True

# ── 크롤링 ────────────────────────────────────────────────────
CARD_SELECTOR = 'a.line-clamp-2[href*="/game/"]'   # 2026-11 개편 후 카드 제목 링크
# 개편 후 플랫폼·출시유형 표기를 기존 DB 표기로 맞춘다 (표기가 바뀌면 행이 churn 되므로)
PLATFORM_ALIAS = {"닌텐도": "NS", "닌텐도 스위치": "NS", "Switch": "NS", "플레이스테이션": "PS", "엑스박스": "Xbox", "XBOX": "Xbox"}
# 출시유형으로 보는 값 (가드 3) — wame 배지 표기. 새 유형이 몇 건 섞이는 건 괜찮고, 대량으로 처음 보는 값이면 중단
KNOWN_RELEASE_TYPES = {"정식 출시", "테스트", "얼리액세스", "소프트런칭", "데모", "팝업스토어", "이벤트", "사전예약", "베타", "CBT", "OBT", "업데이트"}
RELEASE_TYPE_ALIAS = {"얼리 액세스": "얼리액세스", "소프트 런칭": "소프트런칭"}
NAV_TIMEOUT_MS = 20000
CARD_WAIT_MS = 5000
NAV_RETRIES = 3
EMPTY_CONFIRM_ATTEMPTS = 2   # "그날 0건"으로 확정하기 전 재확인 횟수
DETAIL_RETRY_DAYS = 14       # 상세정보 수집 실패 후 재시도까지 대기일
MAX_DETAIL_FETCH = 250       # 1회 실행당 상세페이지 요청 상한
DETAIL_SLEEP = 0.3

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
# 러너가 UTC이므로 로그 접두 타임스탬프도 KST로 맞춘다
logging.Formatter.converter = lambda *args: datetime.now(ZoneInfo("Asia/Seoul")).timetuple()
log = logging.getLogger("wame")

# ── 수집 로그 (11/09): 대시보드 /admin 용. 경고·오류를 모아 끝에 data/runlog/<날짜>/new.json 으로 요약 ──
RUNLOG = {"warn": [], "err": [], "info": []}


class _RunlogHandler(logging.Handler):
    def emit(self, record):
        msg = record.getMessage()
        if record.levelno >= logging.ERROR:
            RUNLOG["err"].append(msg)
        elif record.levelno >= logging.WARNING:
            RUNLOG["warn"].append(msg)


log.addHandler(_RunlogHandler())


def now_kst():
    return datetime.now(KST)


def now_str():
    return now_kst().strftime("%Y-%m-%d %H:%M:%S")


# ──────────────────────────────────────────────────────────────
# 1. 날짜 계산
# ──────────────────────────────────────────────────────────────

def get_dates_in_month(year, month):
    start = datetime(year, month, 1)
    if month == 12:
        end = datetime(year + 1, 1, 1) - timedelta(days=1)
    else:
        end = datetime(year, month + 1, 1) - timedelta(days=1)

    dates = []
    cur = start
    while cur <= end:
        dates.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)
    return dates


# ──────────────────────────────────────────────────────────────
# 2. 캘린더 크롤링
# ──────────────────────────────────────────────────────────────

def extract_game_id(card):
    """카드 내/외부의 /game/{id} 링크에서 게임ID를 추출한다."""
    anchor = card.find_parent("a", href=True)
    if anchor:
        m = re.search(r"/game/(\d+)", anchor.get("href", ""))
        if m:
            return m.group(1)

    for a in card.find_all("a", href=True):
        m = re.search(r"/game/(\d+)", a["href"])
        if m:
            return m.group(1)

    for attr in ("data-game-id", "data-id", "data-gameid"):
        v = card.get(attr)
        if v and str(v).strip().isdigit():
            return str(v).strip()

    return ""


def card_dl(card, label):
    """2026-11-17 개편 카드의 '퍼블리셔 · 출시일 · 플랫폼' 표 (dl > div > dt + dd) 에서 한 칸 읽기. 없으면 None"""
    for row in card.select("dl > div"):
        dt = row.find("dt")
        if dt and dt.get_text(strip=True) == label:
            return " ".join(dd.get_text(" ", strip=True) for dd in row.find_all("dd")).strip()
    return None


def card_date_matches(card, date_str):
    """카드에 적힌 날짜("2026. 11. 3." · 기간이면 시작일)가 요청 날짜와 같은지. 날짜 표기가 없으면 통과.
    11-17 개편 후 날짜는 dl 의 '출시일' 칸 (예전 span.tabular 도 계속 읽음)"""
    txt = card_dl(card, "출시일")
    if txt is None:
        elem = card.find("span", class_=lambda c: c and "tabular" in c)
        txt = elem.text if elem else ""
    nums = re.findall(r"\d+", txt)
    if len(nums) < 3:
        return True
    return "%04d-%02d-%02d" % tuple(int(n) for n in nums[:3]) == date_str


def parse_cards(html, date_str):
    """(파싱된 항목 리스트, 발견된 카드 개수)를 반환한다.

    2026-11 개편 후 카드 = 게임 링크(a.line-clamp-2)를 감싼 div.relative 한 줄
      - 제목: a 텍스트 / 퍼블리셔: p 의 "퍼블리셔 · 지역 · 스토어" 첫 칸
      - 플랫폼: ul > li 들 (기존 DB 표기 "PC / NS / PS" 로 맞춤)
      - 출시유형: 오른쪽 배지 span
    """
    soup = BeautifulSoup(html, "html.parser")
    links = soup.find_all("a", href=re.compile(r"/game/\d+"),
                          class_=lambda c: c and "line-clamp-2" in c)
    cards = [a.find_parent("div", class_=lambda c: c and "relative" in c.split()) for a in links]
    cards = [c for c in cards if c and card_date_matches(c, date_str)]

    items = []
    for card in cards:
        try:
            title_elem = card.find("a", class_=lambda c: c and "line-clamp-2" in c)
            title = title_elem.text.strip() if title_elem else ""

            if not title or title == "N/A":
                log.warning("[%s] 게임명 파싱 실패 카드 1건 스킵", date_str)
                continue

            # 플랫폼 · 퍼블리셔: 11-17 개편 후 dl 표('플랫폼' = "PC · 모바일", '퍼블리셔'). 없으면 예전 구조(ul li · p)
            # 예전 ul li 는 이제 '한국어 ? / Deck ? / 시간 ?' 칩이라 dl 이 있으면 쓰지 않음. 표기는 기존 DB 처럼 "PC / 모바일"
            # 2026-12: 플랫폼 칸이 비고 ul[aria-label=플랫폼] 로 옮겨감. li 안에 보이는 글자(PC) + 화면낭독용(sr-only) 글자가 함께 있어
            # li.text 로 읽으면 'PCPC' 처럼 두 번 붙음 → 보이는 글자만 읽음
            plat_li = card.select('ul[aria-label="플랫폼"] li')
            plat_txt = card_dl(card, "플랫폼")
            if plat_li:
                plats = [(li.select_one("[aria-hidden=true]") or li).get_text(strip=True) for li in plat_li]
                plats = list(dict.fromkeys(t for t in plats if t))
            elif plat_txt is not None:
                plats = [t.strip() for t in re.split(r"\s*[·,/]\s*", plat_txt) if t.strip()]
            else:
                plats = [li.text.strip() for li in card.select("ul li") if li.text.strip()]
            platform = " / ".join(PLATFORM_ALIAS.get(t, t) for t in plats)

            pub_txt = card_dl(card, "퍼블리셔")
            if pub_txt is not None:
                publisher = pub_txt
            else:
                sub = card.find("p")
                publisher = sub.text.split("·")[0].strip() if sub else ""

            # 출시유형 배지 = 카드의 마지막 whitespace-nowrap span.
            # 2026-11-17 wame 가 같은 class 의 '한국어 ? / Deck ? / 시간 ?' 칩(기울어진 -rotate span)을 배지 앞에 추가 →
            # 첫 span 을 집으면 출시유형이 '한국어 ?' 가 되어 중복 판정 키가 바뀌고 모든 행이 새로 등록됨. 기울어진 칩은 빼고 마지막 것을 씀
            badges = [sp for sp in card.find_all("span", class_=lambda c: c and "whitespace-nowrap" in c)
                      if "rotate" not in " ".join(sp.get("class", []))]
            badge = badges[-1] if badges else None
            release_type = badge.text.strip() if badge else ""
            release_type = RELEASE_TYPE_ALIAS.get(release_type, release_type)

            items.append({
                "출시일": date_str,
                "게임명": title,
                "플랫폼": platform,
                "퍼블리셔": publisher,
                "출시유형": release_type,
                "게임ID": extract_game_id(card),
            })
        except Exception as e:
            log.warning("[%s] 카드 파싱 오류: %s", date_str, e)
            continue

    return items, len(cards)


_DIAG = {"n": 0}


def diag_empty(page, resp, date_str):
    """진단 (11/26): 게임 링크는 있는데 카드를 못 찾을 때(숨김 · 구조 변경) 받은 화면을 앞의 3번만 기록 — 차단 화면인지 · 빈 날인지 · 구조 변경인지 구분용"""
    if _DIAG["n"] >= 3:
        return
    n_game = len(re.findall(r'href="/[a-z-]*/?game/\d+', page.content()))
    if not n_game:   # 게임 링크가 하나도 없으면 정말 빈 날 → 기록 안 함 (11/26: 빈 날까지 경고로 떠서)
        return
    _DIAG["n"] += 1
    try:
        body = re.sub(r"\s+", " ", page.inner_text("body", timeout=3000))[:160]
    except Exception as e:
        body = f"(본문 못 읽음: {e})"[:160]
    try:
        cookies = ",".join(sorted(c["name"] for c in page.context.cookies()))[:120]
    except Exception:
        cookies = "?"
    msg = (f"카드 없음 진단 [{date_str}] 응답 {resp.status if resp else '?'} · 주소 {page.url[:80]} · "
           f"제목 '{page.title()[:40]}' · 게임 링크 {n_game}개 · 쿠키 {cookies} · 본문 '{body}'")
    log.warning(msg)


def scrape_one_date(page, date_str):
    """성공 시 리스트(0건 포함), 실패 시 None을 반환한다.

    None은 "확인 못 함"이고 [] 는 "확인 결과 0건"이다.
    [] 를 반환하면 그 날짜 행들이 삭제 대상이 되므로,
    카드가 안 보일 때는 EMPTY_CONFIRM_ATTEMPTS 회까지 다시 확인한다.
    """
    url = f"https://www.wame.is/ko/calendar?date={date_str}"

    for attempt in range(1, NAV_RETRIES + 1):
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        except Exception as e:
            log.warning("[%s] 페이지 로드 실패 (%d/%d): %s",
                        date_str, attempt, NAV_RETRIES, e)
            time.sleep(1.5 * attempt + random.random())
            continue

        try:
            # state="attached" (11/26): 와미 개편으로 데스크톱 화면에선 그날 목록 카드가 숨겨진 채 들어옴(달력 칸만 보임).
            # 기본값(visible)으로 기다리면 61일 전부 0건 → 카드가 페이지에 있기만 하면 읽음 (파싱은 page.content() 라 숨김과 무관)
            page.wait_for_selector(CARD_SELECTOR, timeout=CARD_WAIT_MS, state="attached")
        except PlaywrightTimeout:
            diag_empty(page, resp, date_str)
            # 응답이 느려서 못 본 것인지, 정말 0건인지 구분이 안 된다.
            # 확정 전에 한 번 더 확인한다 (오판하면 그날 행이 통째로 삭제됨).
            if attempt < EMPTY_CONFIRM_ATTEMPTS:
                time.sleep(1.0 + random.random())
                continue
            return []

        # 개편 후 배지·날짜는 제목보다 늦게 스트리밍되어 들어온다 → 문서 로드 완료까지 기다린다
        try:
            page.wait_for_load_state("load", timeout=NAV_TIMEOUT_MS)
        except PlaywrightTimeout:
            pass

        try:
            items, card_count = parse_cards(page.content(), date_str)
        except Exception as e:
            log.warning("[%s] 본문 파싱 실패 (%d/%d): %s",
                        date_str, attempt, NAV_RETRIES, e)
            time.sleep(1.5 * attempt)
            continue

        # 카드는 있는데 한 건도 못 뽑았다면 파싱이 깨진 것이다.
        # 0건으로 확정하면 삭제로 이어지므로 실패로 처리한다.
        if card_count > 0 and not items:
            log.warning("[%s] 카드 %d개를 찾았으나 파싱 결과 0건 (%d/%d)",
                        date_str, card_count, attempt, NAV_RETRIES)
            time.sleep(1.5 * attempt)
            continue

        # 출시유형은 중복 판정 키라 빈 값으로 저장되면 행이 갈린다 → 배지가 덜 들어왔으면 다시 읽는다
        if any(not it["출시유형"] for it in items) and attempt < NAV_RETRIES:
            log.warning("[%s] 출시유형 빈 카드가 있어 다시 읽음 (%d/%d)", date_str, attempt, NAV_RETRIES)
            time.sleep(1.5 * attempt)
            continue

        return items

    return None


def scrape_calendar(year_months):
    target_dates = []
    for year, month in year_months:
        target_dates.extend(get_dates_in_month(year, month))

    games, scanned_ok, failed = [], set(), set()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(user_agent=USER_AGENT, locale="ko-KR")
        page = ctx.new_page()
        page.set_default_timeout(NAV_TIMEOUT_MS)

        for date_str in target_dates:
            result = scrape_one_date(page, date_str)
            if result is None:
                failed.add(date_str)
                log.error("[%s] 수집 실패 — 이 날짜는 삭제 판정에서 제외", date_str)
            else:
                scanned_ok.add(date_str)
                games.extend(result)

        ctx.close()
        browser.close()

    return games, scanned_ok, failed


# ──────────────────────────────────────────────────────────────
# 3. 상세페이지 크롤링
# ──────────────────────────────────────────────────────────────

def scrape_game_detail(game_id, session):
    url = f"https://www.wame.is/ko/game/{game_id}"
    try:
        resp = session.get(url, timeout=10)
        resp.raise_for_status()
    except Exception as e:
        log.warning("  [상세정보 실패] gameId=%s: %s", game_id, e)
        return None

    soup = BeautifulSoup(resp.text, "html.parser")

    icon = ""
    og_image = soup.find("meta", attrs={"property": "og:image"})
    if og_image and og_image.get("content"):
        icon = og_image["content"].strip()

    summary = ""
    desc_meta = soup.find("meta", attrs={"name": "description"})
    if desc_meta and desc_meta.get("content"):
        summary = desc_meta["content"].strip()
    else:
        og_desc = soup.find("meta", attrs={"property": "og:description"})
        if og_desc and og_desc.get("content"):
            summary = og_desc["content"].strip()

    screenshots, seen = [], set()
    for img in soup.find_all("img"):
        alt = (img.get("alt") or "").lower()
        src = (img.get("src") or img.get("data-src") or "").strip()
        # 개편 후 일부 이미지는 /_next/image?url=<원본 인코딩> 형태 → 원본 주소로 되돌린다
        if src.startswith("/_next/image"):
            src = parse_qs(urlparse(src).query).get("url", [""])[0]
        if not src or src in seen:
            continue
        if "screenshot" in alt or "/screenshot/" in src:
            if src.startswith("/"):
                src = "https://www.wame.is" + src
            screenshots.append(src)
            seen.add(src)
        if len(screenshots) >= 4:
            break

    return {
        "아이콘": icon,
        "한줄설명": summary,
        "스크린샷": " | ".join(screenshots),
    }


# ──────────────────────────────────────────────────────────────
# 4. 중복 판정 및 병합 저장소
# ──────────────────────────────────────────────────────────────

# 이번 실행의 관측값으로 덮어쓸 필드.
# 키에 포함된 필드는 애초에 매칭 조건이므로 갱신 대상에서 제외한다.
CAL_FIELDS = ["출시일", "게임명", "퍼블리셔"]
if not INCLUDE_PLATFORM_IN_KEY:
    CAL_FIELDS.append("플랫폼")
if not INCLUDE_RELEASE_TYPE_IN_KEY:
    CAL_FIELDS.append("출시유형")

DETAIL_FIELDS = ["아이콘", "한줄설명", "스크린샷"]


def s(rec, field):
    return str(rec.get(field) or "").strip()


def norm_name(name):
    v = str(name or "").strip().lower()
    v = re.sub(r"[\s\u200b\u00a0]+", " ", v)
    v = re.sub(r"[^\w가-힣 ]+", "", v)
    return v.strip()


def key_suffix(rec):
    parts = []
    if INCLUDE_PLATFORM_IN_KEY:
        parts.append(s(rec, "플랫폼"))
    if INCLUDE_RELEASE_TYPE_IN_KEY:
        parts.append(s(rec, "출시유형"))
    return parts


def id_key(rec):
    gid = s(rec, "게임ID")
    if not gid:
        return None
    return "|".join([f"id:{gid}"] + key_suffix(rec))


def name_key(rec):
    if not USE_NAME_FALLBACK_KEY:
        return None
    nm = norm_name(rec.get("게임명"))
    if not nm or nm in ("na", "n a"):
        return None
    return "|".join([f"nm:{nm}"] + key_suffix(rec))


def completeness(rec):
    return sum(1 for h in HEADERS if s(rec, h))


def is_newer(a, b):
    """a가 b보다 최신 관측이면 True."""
    ka = (s(a, "최종확인일시"), s(a, "출시일"), completeness(a))
    kb = (s(b, "최종확인일시"), s(b, "출시일"), completeness(b))
    return ka > kb


class Store:
    """게임ID(폴백: 정규화 게임명)와 key_suffix() 기준으로 행을 유일하게 유지한다."""

    def __init__(self):
        self.records = {}     # seq -> record
        self.by_id = {}       # id_key -> seq
        self.by_name = {}     # name_key -> seq
        self._seq = 0
        self.changed = False
        self.merged_count = 0

    def _index(self, seq, rec):
        ik = id_key(rec)
        if ik:
            self.by_id[ik] = seq
        nk = name_key(rec)
        if nk:
            self.by_name[nk] = seq

    def _resolve(self, rec):
        ik = id_key(rec)
        if ik and ik in self.by_id:
            return self.by_id[ik]

        nk = name_key(rec)
        if nk and nk in self.by_name:
            seq = self.by_name[nk]
            cand_id = s(self.records[seq], "게임ID")
            rec_id = s(rec, "게임ID")
            # 양쪽 다 ID가 있는데 서로 다르면 동명이 다른 게임 → 병합하지 않음
            if not cand_id or not rec_id or cand_id == rec_id:
                return seq
        return None

    def _insert(self, rec):
        self._seq += 1
        seq = self._seq
        self.records[seq] = {h: s(rec, h) for h in HEADERS}
        self._index(seq, self.records[seq])
        return seq

    def load_db_row(self, rec):
        """시트에서 읽은 기존 행을 적재한다. 레거시 중복은 최신 관측을 택해 병합."""
        seq = self._resolve(rec) if MERGE_LEGACY_DUPLICATES else None
        if seq is None:
            return self._insert(rec)

        cur = self.records[seq]
        winner, loser = (rec, cur) if is_newer(rec, cur) else (cur, rec)
        merged = {h: s(loser, h) for h in HEADERS}
        for h in HEADERS:
            v = s(winner, h)
            if v:
                merged[h] = v

        self.records[seq] = merged
        self._index(seq, merged)
        self.merged_count += 1
        self.changed = True
        log.info("레거시 중복 병합: %s / %s (출시일 %s ← %s)",
                 merged.get("게임명"), merged.get("플랫폼"),
                 merged.get("출시일"), s(loser, "출시일"))
        return seq

    def apply_scrape(self, item):
        """이번 실행에서 관측한 값을 반영한다. 캘린더 필드는 항상 최신값이 이긴다."""
        seq = self._resolve(item)
        if seq is None:
            rec = {h: "" for h in HEADERS}
            rec.update({h: s(item, h) for h in
                        ["출시일", "게임명", "플랫폼", "퍼블리셔", "출시유형", "게임ID"]})
            rec["최종확인일시"] = now_str()
            seq = self._insert(rec)
            self.changed = True
            log.info("신규 등록: %s (%s, %s)",
                     rec["게임명"], rec["플랫폼"], rec["출시일"])
            return seq

        cur = self.records[seq]
        for f in CAL_FIELDS:
            v = s(item, f)
            if v and v != "N/A" and s(cur, f) != v:
                log.info("갱신: %s [%s] %s → %s",
                         cur.get("게임명"), f, s(cur, f) or "(빈값)", v)
                cur[f] = v
                self.changed = True

        gid = s(item, "게임ID")
        if gid and s(cur, "게임ID") != gid:
            cur["게임ID"] = gid
            self.changed = True

        cur["최종확인일시"] = now_str()
        self._index(seq, cur)
        return seq

    def rows(self):
        out = [[rec.get(h, "") for h in HEADERS] for rec in self.records.values()]
        out.sort(key=lambda r: (r[0], r[1]))
        return out


# ──────────────────────────────────────────────────────────────
# 5. Google Sheets I/O
# ──────────────────────────────────────────────────────────────

def with_retry(fn, *args, attempts=4, **kwargs):
    for i in range(1, attempts + 1):
        try:
            return fn(*args, **kwargs)
        except gspread.exceptions.APIError as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            if code in (429, 500, 502, 503, 504) and i < attempts:
                wait = 2 ** i + random.random()
                log.warning("Sheets API %s — %.1fs 후 재시도 (%d/%d)",
                            code, wait, i, attempts)
                time.sleep(wait)
                continue
            raise
    raise RuntimeError("with_retry: 재시도 소진")


def open_sheet():
    creds_json = os.environ.get("GCP_CREDENTIALS")
    if creds_json:
        client = gspread.service_account_from_dict(json.loads(creds_json))
    else:
        client = gspread.service_account(filename="credentials.json")
    return client.open_by_url(SHEET_URL)


def read_db(db_sheet):
    """get_all_values()로 읽어 모든 값을 문자열로 유지한다."""
    raw = with_retry(db_sheet.get_all_values)
    if not raw:
        return [], []

    header = [h.strip() for h in raw[0]]
    records = []
    for row in raw[1:]:
        if not any(str(c).strip() for c in row):
            continue
        rec = {}
        for i, h in enumerate(header):
            if h in HEADERS:
                rec[h] = str(row[i]).strip() if i < len(row) else ""
        for h in HEADERS:
            rec.setdefault(h, "")
        records.append(rec)
    return records, raw


def write_backup(sheet, raw):
    if not CREATE_BACKUP or not raw:
        return
    try:
        try:
            bak = sheet.worksheet(BACKUP_SHEET_NAME)
        except gspread.exceptions.WorksheetNotFound:
            bak = sheet.add_worksheet(
                title=BACKUP_SHEET_NAME,
                rows=max(len(raw) + 100, 1000),
                cols=len(HEADERS) + 2,
            )
        with_retry(bak.clear)
        with_retry(bak.update, range_name="A1", values=raw)
        log.info("백업 완료: %s (%d행)", BACKUP_SHEET_NAME, len(raw))
    except Exception as e:
        log.warning("백업 실패 (본 작업은 계속 진행): %s", e)


def write_db(db_sheet, rows, prev_row_count):
    """clear() 없이 덮어쓰고, 줄어든 만큼의 꼬리 행만 비운다."""
    values = [HEADERS] + rows
    needed = len(values) + 50
    if db_sheet.row_count < needed:
        with_retry(db_sheet.resize, rows=needed, cols=max(db_sheet.col_count, len(HEADERS)))

    with_retry(db_sheet.update, range_name=f"A1:{LAST_COL}{len(values)}", values=values)

    prev_total = prev_row_count + 1  # 헤더 포함
    if prev_total > len(values):
        tail = f"A{len(values) + 1}:{LAST_COL}{prev_total}"
        with_retry(db_sheet.batch_clear, [tail])
        log.info("잉여 행 정리: %s", tail)


# ──────────────────────────────────────────────────────────────
# 6. 메인 처리
# ──────────────────────────────────────────────────────────────

def run(scraped, scanned_ok, failed_dates):
    sheet = open_sheet()
    db_sheet = with_retry(sheet.worksheet, DB_SHEET_NAME)
    config_sheet = with_retry(sheet.worksheet, CONFIG_SHEET_NAME)

    existing, raw = read_db(db_sheet)
    db_empty = len(existing) == 0
    log.info("기존 DB %d행 로드", len(existing))

    # ── 가드 1: 수집 0건이면 아무것도 쓰지 않는다 ──
    if not scraped and not db_empty:
        log.error("수집 0건 — 셀렉터 파손 또는 네트워크 문제로 판단하여 쓰기를 중단합니다.")
        sys.exit(1)   # 쓰기 중단 = 실행 실패로 표시 (GitHub 실패 알림이 오도록)
    if not scanned_ok and not db_empty:
        log.error("성공적으로 스캔된 날짜가 없습니다 — 쓰기를 중단합니다.")
        sys.exit(1)   # 쓰기 중단 = 실행 실패로 표시 (GitHub 실패 알림이 오도록)

    # ── 가드 2: 스캔 범위 내 수집량이 급감하면 중단 ──
    in_range_existing = [r for r in existing if s(r, "출시일") in scanned_ok]
    if len(in_range_existing) >= 20:
        ratio = len(scraped) / len(in_range_existing)
        if ratio < MIN_SCRAPE_RETENTION:
            log.error(
                "수집량 급감 (기존 %d행 → 수집 %d건, %.0f%%) — 쓰기를 중단합니다.",
                len(in_range_existing), len(scraped), ratio * 100,
            )
            sys.exit(1)   # 쓰기 중단 = 실행 실패로 표시 (GitHub 실패 알림이 오도록)

    # ── 가드 3 (11/17): 출시유형이 처음 보는 값으로 대량으로 바뀌면 중단 ──
    # 출시유형은 중복 판정 키라 사이트 화면이 바뀌어 엉뚱한 값(예: '한국어 ?')을 읽으면 모든 게임이 새 행으로 다시 등록된다.
    # 아는 값 = 기본 목록 + 기존 DB 에 3번 이상 나온 값('?' 가 든 값은 제외). 모르는 값이 5건 이상이면서 30% 이상이면 쓰지 않음
    known = set(KNOWN_RELEASE_TYPES)
    seen = {}
    for r in existing:
        t = s(r, "출시유형")
        seen[t] = seen.get(t, 0) + 1
    known |= {t for t, n in seen.items() if n >= 3 and t and "?" not in t}
    odd = [s(it, "출시유형") for it in scraped if s(it, "출시유형") not in known]
    if len(odd) >= 5 and len(odd) >= len(scraped) * 0.3:
        top = sorted({t: odd.count(t) for t in set(odd)}.items(), key=lambda x: -x[1])[:3]
        log.error(
            "출시유형 이상 (%d건 중 %d건이 처음 보는 값: %s) — 사이트 화면 변경으로 보고 쓰기를 중단합니다.",
            len(scraped), len(odd), ", ".join(f"'{t}' {n}건" for t, n in top),
        )
        sys.exit(1)   # 쓰기 중단 = 실행 실패로 표시 (GitHub 실패 알림이 오도록)

    write_backup(sheet, raw)

    # ── 적재 및 병합 ──
    store = Store()
    for rec in existing:
        store.load_db_row(rec)
    if store.merged_count:
        log.info("레거시 중복 %d건 병합됨", store.merged_count)

    seen = set()
    for item in scraped:
        seen.add(store.apply_scrape(item))

    # ── 삭제: 정상 스캔된 날짜인데 이번에 안 보인 행 ──
    stale = [
        seq for seq, rec in store.records.items()
        if seq not in seen and s(rec, "출시일") in scanned_ok
    ]
    limit = max(MAX_DELETE_ABS, int(len(in_range_existing) * MAX_DELETE_RATIO))
    if len(stale) > limit:
        log.error(
            "삭제 대상 %d건이 임계치(%d)를 초과 — 삭제는 건너뛰고 갱신만 반영합니다.",
            len(stale), limit,
        )
    else:
        for seq in stale:
            rec = store.records.pop(seq)
            log.info("삭제: %s (%s, %s) — 캘린더에서 사라짐",
                     rec.get("게임명"), rec.get("플랫폼"), rec.get("출시일"))
            store.changed = True

    # ── 상세정보 보강 ──
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    today = now_kst()
    fetched = 0

    for rec in store.records.values():
        if fetched >= MAX_DETAIL_FETCH:
            log.info("상세정보 요청 상한(%d) 도달 — 나머지는 다음 실행으로 이월",
                     MAX_DETAIL_FETCH)
            break

        gid = s(rec, "게임ID")
        if not gid:
            continue
        if s(rec, "아이콘") and s(rec, "한줄설명"):
            continue

        last_try = s(rec, "상세확인일시")
        if last_try:
            try:
                prev = datetime.strptime(last_try[:10], "%Y-%m-%d").replace(tzinfo=KST)
                if (today - prev).days < DETAIL_RETRY_DAYS:
                    continue
            except ValueError:
                pass

        detail = scrape_game_detail(gid, session)
        rec["상세확인일시"] = now_str()
        fetched += 1
        if detail and (detail["아이콘"] or detail["한줄설명"]):
            rec.update(detail)
            store.changed = True
        time.sleep(DETAIL_SLEEP)

    log.info("상세정보 수집 시도: %d건", fetched)

    no_id = sum(1 for r in store.records.values() if not s(r, "게임ID"))
    no_detail = sum(1 for r in store.records.values()
                    if not s(r, "아이콘") or not s(r, "한줄설명"))
    log.info("건강 지표 — 게임ID 없음 %d행 / 상세정보 미보강 %d행 (전체 %d행)",
             no_id, no_detail, len(store.records))

    # ── 쓰기 ──
    rows = store.rows()
    log.info("최종 %d행 기록 (이전 %d행)", len(rows), len(existing))
    RUNLOG["info"].append(["o", f"시트 기록 {len(rows)}행 (이전 {len(existing)}행)"])
    # 꼬리 정리 기준은 파싱된 행 수가 아니라 시트의 실제 마지막 행이어야 한다
    # (중간에 빈 행이 있으면 len(existing)이 실제보다 작아 잔여 데이터가 남는다)
    write_db(db_sheet, rows, max(len(raw) - 1, 0))

    # ── 발송 트리거 ──
    is_month_start = now_kst().day == 1
    if db_empty or store.changed or is_month_start:
        with_retry(config_sheet.update_acell, "B1", "발송요청")
        log.info("트리거 발동 (변경=%s, 월초=%s, 최초=%s)",
                 store.changed, is_month_start, db_empty)
        RUNLOG["info"].append(["m", "변경 있음 → 알림 메일 발송 요청" if store.changed else "알림 메일 발송 요청 (월초·최초)"])
    else:
        log.info("트리거 미발동: 변경점이 없습니다.")
    # 사이트 메뉴의 UPDATE 띠 (11/12): 이전 수집과 달라졌으면 바뀐 시각을 남김 (최초 채우기는 제외)
    if store.changed and not db_empty:
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import changed
            changed.mark("new")
        except Exception as e:
            log.info("바뀐 시각 저장 실패: %s", e)


def write_runlog(start, ok):
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import runlog
        retry = [w for w in RUNLOG["warn"] if re.search(r"\(\d+/\d+\)|재시도|다시 읽음", w)]
        other = [w for w in RUNLOG["warn"] if w not in retry and not w.startswith("실패 날짜")]
        msgs = list(RUNLOG["info"])
        if retry:
            msgs.append(["r", f"실행 안 재시도 {len(retry)}회 (페이지 로드·파싱 등) · 예: {retry[0][:70]}"])
        msgs += [["x", e[:140]] for e in dict.fromkeys(RUNLOG["err"])][:4]
        msgs += [["w", w[:320] if w.startswith("카드 없음 진단") else w[:140]] for w in dict.fromkeys(other)][:3]   # 진단 줄은 길게 (11/26)
        runlog.add("new", "09:30", start, ok, msgs)
    except Exception as e:
        log.info("수집 로그 저장 실패: %s", e)


def main():
    now = now_kst()
    curr_year, curr_month = now.year, now.month
    if curr_month == 12:
        next_year, next_month = curr_year + 1, 1
    else:
        next_year, next_month = curr_year, curr_month + 1

    log.info("실행 시각(KST): %s", now.strftime("%Y-%m-%d %H:%M:%S"))
    log.info("%d년 %d월 및 %d년 %d월 크롤링 시작...",
             curr_year, curr_month, next_year, next_month)

    scraped_data, ok_dates, failed_dates = scrape_calendar(
        [(curr_year, curr_month), (next_year, next_month)]
    )

    log.info("수집 %d건 / 정상 스캔 %d일 / 실패 %d일",
             len(scraped_data), len(ok_dates), len(failed_dates))
    if failed_dates:
        log.warning("실패 날짜: %s", ", ".join(sorted(failed_dates)))

    RUNLOG["info"].insert(0, ["x" if not scraped_data else "w" if failed_dates else "o",
                              f"신작 일정 {len(scraped_data)}건 수집 · 정상 {len(ok_dates)}일 · 실패 {len(failed_dates)}일"])
    run(scraped_data, ok_dates, failed_dates)
    log.info("모든 작업 완료.")


if __name__ == "__main__":
    _start = now_kst()
    try:
        main()
    except SystemExit as e:
        write_runlog(_start, e.code in (0, None))
        raise
    except BaseException as e:
        RUNLOG["err"].append(f"실행 오류: {e}")
        write_runlog(_start, False)
        raise
    else:
        write_runlog(_start, True)

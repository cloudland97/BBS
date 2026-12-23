# BBS 공통 구현 패턴

신규 기능 작성 시 반드시 참조. 기존 패턴과 일치하지 않으면 중복 코드가 생김.

---

## 파일 구조

진입점 `bot.py`, 자동 루프 `loops/`(도메인별 파일, `context.py`가 LoopContext), 슬래시·패널 `commands_*.py`(`commands.py`의 `setup()`이 도메인 `setup_X()` 호출), 설정 `config.py`, 마이그레이션 `alembic/`, 런처 `run.bat`.

`utils/`는 파일 목록 대신 접미사 규칙으로 나눈다 — 새 도메인도 이 분할을 따른다(market이 가장 완전한 예):

| 접미사 | 역할 | 예 |
|---|---|---|
| `X_fetch.py` | 외부 API·스크래핑 (네트워크만, Discord 의존 없음) | `market_fetch`, `ark_fetch` |
| `X_format.py` | 순수 포맷 함수 (fetch 결과 → 문자열·카드) | `market_format`, `spurs_live_format` |
| `X_presenters.py` | fetch+format 조립 — 패널 버튼과 루프가 공유 | `market_presenters` |
| `X_views.py` | Discord View·버튼·모달 | `market_views`, `util_views` |
| `X.py` (얇은 파일) | 위 모듈들의 re-export 허브 | `treasury_sec` |

공통 인프라: `database`/`db_storage`(SQLite), `cache`(TTLCache·SingleFlight), `http_session`(공유 세션), `delivery`(DM 발송), `i18n`(문자열), `guardian`+`rate_guard`(남용 방어), `failure_alert`(운영자 텔레그램 알림), `tasks`(fire_and_forget), `loop_registry`(루프 등록·헬스).

---

## ARK Notes

- ARK card top list: `Combined Holdings Top 40` ordered by the combined-holdings rank (cathiesark table, arkfunds market-value fallback). stockcircle supplies average cost only.
- Average buy price: `stockcircle.com` (`utils/ark_stockcircle.py` — `_scrape_stockcircle_top`, 24h cache).
- Combined holdings rank/weight/market value: `cathiesark.com` (primary; was down 2026-08-21, back by 2026-12) → fallback `ark_fetch._combined_from_holdings` aggregates arkfunds.io per-ETF holdings.
- Trades: arkfunds.io per-ETF (primary) + `cathiesark.com/ark-funds-combined/trades` (`_fetch_cathiesark_trades`, Next.js RSC `"trades":[...]`) merged only for whole dates newer than arkfunds' newest (tickers differ: ETHQ.U vs ETHQ), skipping the page's oldest date (the ~100-row window cuts it short). arkfunds lags 1-2 days; cathiesark had the previous US session by KST noon. 2026-12-10~15: 42/42 rows identical.
- Stockcircle scraping merges inline HTML + `?page=2&format=json` + Next.js `_next/data` endpoint for maximum coverage.
- Ticker missing stockcircle avg price → show `🆕` instead of dropping.
- Trade prices (매매가): Yahoo Finance historical (`_fetch_trade_prices`, parallel).
- Korean company names: `utils/ark_names_ko.json` (`{ticker: name}`, read by `utils/ark_names.ark_name_ko`; the feed's `"ARCT UQ"` falls back to `ARCT`). Add a name by adding a key; an unlisted ticker shows as itself and the scheduled send tells the operator once (`ops` / `ark_name_missing:{ticker}`). The holdings table and ticker search stay on tickers (code-block alignment, ticker-keyed input).
- Playwright fallback removed — do not reintroduce.
- stockcircle `?page=2&format=json` returns an object with an `html` fragment plus `nextPage`, not a holdings array — the bot parses that fragment directly.
- When ARK output breaks, check in order: cathiesark page format, stockcircle page-2 JSON shape, the `html` fragment markup, then the regexes in `utils/ark_stockcircle.py`.

---

## 구독 데이터 저장

- All subscriber/settings data stored in SQLite (`data/bbs.db`) via `utils/database.py`
- Use `from utils.database import get_db` and `with get_db() as conn:` for all DB operations
- Schema changes: Alembic only (`alembic upgrade head`)
- 런타임 JSON 파일(`data/*.json`) 목록: `docs/SCHEMA.md` "Non-DB 파일"

## 슬래시 커맨드 등록

- `commands_util.py` → `setup_util(bot, ensure_server_channel_or_dm, reply_error)` 내부에 `@bot.tree.command`
- 관리자 전용: `commands_admin.py` → `@app_commands.default_permissions(administrator=True)`

## Discord UI (View + Modal)

- 베이스 클래스(`utils/ui_helpers.py`): V2 카드 View는 **`BotLayoutView`**, 레거시 View는 `BotView`, Modal은 `BotModal` — 셋 다 같은 guardian 게이트(계정 나이·락다운·글로벌 레이트)를 공유한다. `discord.ui.View`/`LayoutView`/`Modal`을 직접 상속하면 게이트가 빠진다(Modal의 `on_submit`은 View를 거치지 않는 별도 interaction).
- Modal: `on_submit`에서 `interaction.response`
- Persistent View: `timeout=None` + 고정 `custom_id` + `bot.add_view()` in `_startup()`
- 별도 파일 분리: `commands_subscribe.py`, `commands_morning.py`

```python
from utils.ui_helpers import BotLayoutView


class MyView(BotLayoutView):  # discord.ui.LayoutView 대신
    ...
```

## 모바일 출력 원칙

사용자는 대부분 모바일에서 본다. 새 커맨드 출력 설계 시 적용.

- 코드블록은 한 줄 32자 이내 — 넘으면 모바일에서 가로 스크롤이 생긴다
- 핵심 정보를 최상단에(`bbtt`는 다음 경기가 1순위), 부가 정보는 구분선(`── ── ── ──`) 아래로
- shortName 사용·연도 제거·라벨 축소로 텍스트를 줄인다
- 코드블록 헤더는 영문으로 통일 — 폭이 고정돼 정렬이 맞는다(ARK 테이블)

## 자동 루프 (`loops/` 패키지)

```python
# 1. utils/loop_registry.py — LoopDefinition 추가
LoopDefinition(
    id="my_loop",
    interval_sec=30,
    criticality="medium",
    description="...",
)


# 2. loops/xxx.py — 루프 함수 작성
@tasks.loop(seconds=30)
@loop_error_handler("my_loop")  # error handling + record_loop_run 자동 처리
async def my_loop():
    now = datetime.now(KST)
    alert_dt = now.replace(hour=H, minute=M, second=0, microsecond=0)
    if not within_window(now, alert_dt):
        return
    today = now.strftime("%Y-%m-%d")
    if not mark_notification_sent("category", today):
        return
    # ... 작업 ...


# 3. loops/xxx.py setup() — 등록
def setup(ctx: LoopContext) -> None:
    global _ctx
    _ctx = ctx
    from utils.loop_registry import register, get_definition

    register(my_loop, get_definition("my_loop"))
```

- 기존 모듈에 루프를 더하면 `bot.py`는 그대로(`get_all_loops()`로 자동 시작). 새 모듈이면 `bot.py`에 import와 `setup(ctx)` 호출 2줄을 추가
- 시간 체크: `within_window(now, alert_dt)` (loops/context.py)
- 중복 발송 방지: `mark_notification_sent(category, key)` → False면 이미 발송
- 에러/헬스: `@loop_error_handler` 가 try/except + `record_loop_run` 처리

## i18n

- `utils/i18n.json` 저장 형태: `"key": "한글 문자열"` — 언어는 한국어 하나뿐이다(2026-09-14 5단계).
- 코드에서 `from utils.i18n import t as _t` → `_t("key")`. 누락 키는 키 이름을 그대로 돌려주고 첫 호출에 WARNING을 남긴다.
- `_S` dict는 i18n.json을 로드한 변수 — 직접 수정하지 말 것

### i18n 키 추가 절차

1. `utils/i18n.json`에 `"key": "..."`를 추가한다. 파일은 UTF-8·LF, 손으로 고칠 때는 에디터 인코딩을 확인한다(깨졌을 때: [REGRESSION.md](REGRESSION.md#인코딩-손상-복구)).
2. 검수 포인트: `{name}` `{n}` 플레이스홀더가 호출부 `.format()`과 맞는지, 길이(버튼 80자, 커맨드 설명 100자)는 사람이 본다.
3. 테스트 가드는 없다(표시층, 2026-10-11 4라운드에서 `tests/test_i18n.py` 삭제). 키가 빠지면 `_t()`가 키 이름을 그대로 보여주고 WARNING을 남기니, 추가한 뒤 그 화면을 한 번 띄워 본다.

## 가격 조회 (Yahoo Finance)

- `utils/market_fetch.py`의 YF 조회 함수 — 여러 종목 병렬 조회
- 한국종목: `{종목코드}.KS` (KOSPI) / `.KQ` (KOSDAQ)

## 환율 캐시 (`utils/exchange.py`)

- KST 날짜 키로 캐시하되, **4개 통화(USD/JPY/EUR/CNH)가 모두 있는 날만 "완전한 날"로 채택**한다. smbs.biz는 자정 직후 새 날짜 행을 통화별로 순차 발행하므로(먼저 USD/CNH만), 완전성 체크 없이 캐시하면 그 부분 행이 하루 종일 고정된다. 완전한 날을 찾을 때까지 최대 7일 전까지 거슬러 올라가고, 그동안 부분/과거 대체 데이터는 30분만 캐시해 오늘 행이 채워지는 대로 재조회한다.

## 구독 종류 추가 (bbup 패널 버튼)

- `utils/subscriptions.py`의 `REGISTRY`에 `Subscription` 항목 하나를 넣는다(켜짐 판정·켜기·끄기·전체 해지용 remover·패널 버튼 `(emoji, label_key, row)`·환영 DM). 패널 버튼, 「전체 해지」, 🔕 1탭 해지, 환영 DM이 전부 이 목록을 읽는다. 패널은 섹션 4개에 행당 버튼 5칸이고 게임 행(row 3)은 만석이다 — 넘치면 `commands_subscribe._check_registry`가 import 때 터진다. 행을 늘리려면 `build_subscribe_panel_sections`에 섹션을 추가하고 `_PANEL_ROWS`를 올린다(UX 변경이라 먼저 묻는다).
- 환영 DM은 `utils/subscribe_presenters.py`에 `_welcome_<key>(user)`를 만들어 항목의 `welcome`에 건다. 없으면 환영 DM 없이 켜진다.
- 구독 코드 밖에서 여전히 필요한 것: 구독자 테이블(alembic + `database.SCHEMA`), 알림 루프(`loops/` + `loop_registry` + `bot.py` setup), i18n 버튼 라벨.
- 하위 패널은 콜백에서 View 클래스를 lazy import한다(예: `from commands_pubg import _PubgManageView`)

---

## BBSView 탭 UI 수정

`/bbs` 탭 구조를 변경할 때의 절차. 관련 파일: `utils/util_views.py`(뷰),
`utils/util_presenters.py`(본문). `/bbs`(`commands_util.py`)와 피드 「패널 열기」 버튼(`utils/feed.py`)은 `BBSView()`를 직접 만든다.

### 기본 탭 변경
- `BBSView.__init__` → `category: str = "<value>"` 수정 — `/bbs`·피드 버튼 공통. `build_bbs_content`는 `BBSView`가 항상 category를 넘겨 부르므로 기본값은 쓰이지 않는다

### 탭 순서/레이블 변경
1. `BBSView._build` Row 0 루프의 튜플 순서 수정 — **버튼 좌→우 표시 순서 결정**
2. `utils/i18n.json` → `bbs_cat_*` 키 존재 확인 — **레이블 문자열**

### 탭 추가
1. `_CATEGORY_CONTENT_KEYS` dict에 `"new_tab": ["i18n_key1", ...]` 추가 — **탭 콘텐츠 정의**
2. Row 0 루프에 `("new_tab", "emoji", "i18n_key")` 튜플 추가 — **버튼 등록**
3. `utils/i18n.json` → `"i18n_key": "..."` 추가

### 진단: 탭 클릭 후 내용 미변경
- 탭 버튼(`utils/util_views.py` `BBSButton.callback`)은 누를 때마다 `BBSView(category)`를 **새로 만들어** `edit_message`로 교체한다(같은 인스턴스를 고쳐 쓰지 않는다)
- `daily` 탭만 먼저 defer한 뒤 `edit_original_response` + `bbday` 실행 — 내용이 안 바뀌면 그 편집 실패 WARNING(`BBS tab edit failed`)부터 본다

---

시황 카드 섹션 순서·함수: `utils/market_format.py` `build_market_card`

## 시황 fetch 오케스트레이션 패턴

**공유 헬퍼 `market_presenters.fetch_market_extras()` 로 일원화됨** — MSTR 줄용 `treasury`(`fetch_treasury_data()`)를 best-effort로 반환(실패 시 `{}`):
- `/bbs` 시황 버튼 → `market_presenters.fetch_bbmk_content` = `fetch_market_data` ∥ `fetch_market_extras`
- 정시 알림 → `loops/market.py` `market_loop` = `data`(앞서 fetch) + `fetch_market_extras`
- 차트 버튼(`market_views`)과 마감 차트 DM(`market_loop`)은 `fetch_yf_history`를 따로 부른다 — 이 헬퍼와 무관.

## 외부 API 레이트리밋

- `utils/rate_limit.AsyncRateLimiter(rate, per)` — 토큰버킷. `await limiter.acquire()`로 시작 전 슬롯 확보. SEC EDGAR(5/1s)가 사용. football-data.org(9/60s)·PUBG(9/60s)는 `WindowRateLimiter`(고정 창). 동시성 제한(세마포어)과는 별개 — 세마포어는 "몇 개가 동시에 도는지", 토큰버킷은 "1분/1초에 몇 번 시작하는지"를 막는다.

## 알림 창 재시도 (`loops/context.py`)

- `alert_window_ok(now, hour, minute, category, key)` — 2분 창 안에서 dedup 키를 선점. 발송이 창 안에서 실패하면 `alert_window_release(category, key)`로 키를 되돌려 같은 창의 나머지 시간 동안 재시도 가능하게 함(market/morning 루프가 사용). 릴리스 없이 실패하면 dedup 키만 소비되고 그날 알림은 소실됨 — 신규 알림 루프 작성 시 실패 경로에 반드시 release 호출을 넣을 것.

## DM 발송 로그 (`utils/delivery.py`)

- `send_dms(bot, uids, msg, label)` — 발송 끝에 `"DM fan-out sent %d/%d (%s)"` INFO 로그 1줄(성공수/전체수/label). `label` 인자는 호출부마다 다른 문자열(예: `"market"`, `"morning"`)을 넘겨 로그에서 어느 알림인지 구분.
- 연속 Forbidden(403) 카운터: uid별 5회 연속 실패 시 이후 발송을 skip(`_is_dm_blocked`), DB `dm_failures` 테이블에 영속화. 구독 자체는 지우지 않고, 성공 DM 1회로 카운터 리셋.
- `send_dms`는 **실제 배달 인원(int)을 반환**한다 — per-user 실패(Forbidden, 죽은 채널, 그 외 예외)를 내부에서 삼키므로 "예외 없이 반환됨"이 "누군가 받았음"을 보장하지 않는다.

- 구독 알림 DM의 🔕 반응(1탭 해지): `send_dms(..., source=키)`를 받은 DM은 마지막 파트에 봇이 🔕를 달고 `dm_alert_messages`에 기록한다. 반응 핸들러(`utils/dm_mute.py`)가 `utils.subscriptions.turn_off_subscription`으로 그 구독만 끈다. **새 알림 루프는 `deliver_or_release(..., source=)`(또는 `ctx.send_dms(..., source=)`)에 `utils.subscriptions.REGISTRY`의 key(pubg 포함)를 넘겨야 🔕가 붙는다** — 환영·캐치업·도움말·운영 DM은 넘기지 않는다.

## claim → send → release → 0명 배달 정책 (`loops/context.py`)

- `deliver_or_release(ctx, *, category, key, uids, builder: () -> str, label, claim=True, counter_key=None) -> Delivery`(`status`, `delivered`) — "dedupe 키 선점 → 발송 → 예외 시 release → 0명 배달 시 release/give-up → 로그" 정책의 단일 구현. `claim=True`면 함수가 직접 `mark_notification_sent(category, key)`로 선점(이미 선점돼 있으면 `"duplicate"`); `claim=False`면 호출부가 이미 선점한 상태(또는 dedupe 키 자체가 없으면 `key=None`)를 가정하고, `"released"`/`"gave_up"` 상태를 반환만 할 뿐 실제 release/mark는 호출부 몫이다. 예외 발생 시 `"released"` — `send_dms`가 per-user 실패를 삼키므로 예외는 배달 0명일 때만 밖으로 나온다. 예외 없이 0명 배달이면 `note_zero_delivery`/`clear_zero_delivery`(기존과 동일한 give-up 로직)로 `"released"` 또는 `"gave_up"`을 반환.
- `key=None`인 자리는 dedupe 키 자체가 없다는 뜻이므로 마킹/릴리스를 절대 하지 않는다.
- `counter_key`(기본값 `key`) — 0명배달 연속 카운터(`note_zero_delivery`/`clear_zero_delivery`)만 분리하는 키. `key=None`인 호출부가 한 틱에 서로 무관한 항목을 여러 개 처리하면(booth의 소스 그룹 등) 기본 동작상 카운터가 카테고리 하나로 공유돼, 무관한 항목들의 0명배달이 우연히 겹치면 그중 하나가 자기 첫 시도인데도 give-up 문턱에 걸려 유실될 수 있다. 이런 자리는 항목별 실제 식별자를 `counter_key`로 넘겨 카운터를 분리할 것 — `loops/booth.py`가 `counter_key=group_key` 사용.
- 호출부 목록은 `grep -rn "deliver_or_release(" loops`로 본다(목록을 여기 적어두면 낡는다).
- `deliver_or_release`가 반환하는 `"gave_up"`은 이미 "재시도 포기, 키는 그대로 유지"라는 뜻이므로, 호출부가 이를 다시 실패로 취급해 자기 쪽 키(예: morning_loop의 day key)까지 release하면 안 된다 — release는 오직 `"released"` 상태에서만. `"gave_up"`을 실패로 잘못 취급하면 give-up이 상위 키 레벨에서 무력화돼 매 틱 release-and-retry가 영원히 반복된다.

## fetch 페이로드 타입 계약 (`utils/contracts.py`)

- Yahoo/KIS 시세(`MarketQuote`), CoinGecko(`CoinQuote`), smbs 환율(`ExrateData`), 기상/대기질(`MorningWeather`, `MorningAir`) 딕셔너리 반환 shape를 `TypedDict`로 선언. 런타임 동작은 바꾸지 않는다. 테스트 가드가 있는 계약은 현재 없고 전부 선언만 있다. 신규 fetch 함수를 추가하고 그 반환값을 다른 모듈이 소비하면, 계약 TypedDict도 함께 추가할 것.

## 숫자 표시 공통 헬퍼 (`utils/formatters.py`)

- `abbrev_count(n, prefix="")` — 1,500 같은 값을 K/M/B 단위로 반올림 표시(절삭 아님). ARK 매매 내역·피드가 모두 같은 규칙을 쓴다. 신규로 수량을 축약 표시할 때는 이 함수를 재사용할 것, 개별 절삭 로직 신설 금지.
- `as_number(value)` — 업스트림이 "-"(AQICN 무응답·센서 다운 관측소) 같은 플레이스홀더를 숫자 필드에 넣어 보내는 경우를 `None`으로 안전 변환. `int()`/`float()`을 직접 호출하면 이 값에서 예외가 나고, 그 예외가 `_safe` 래퍼 안에 있으면 필드 하나가 아니라 섹션 전체가 공백 처리된다 — 외부 소스의 숫자 필드를 읽을 때는 이 헬퍼를 거칠 것.

## 운영 헬스 체크 (`utils/ops_health.py`)

- 부팅 시 `check_restart_storm(log_path)` — 기준은 [OPS.md](OPS.md) "재시작 폭주 알림". `check_missed_windows(now)`는 시황/아침 브리핑 등 정시 알림 창을 놓친 게 있는지 확인한다.
- `scheduled_windows()`는 알림 시각·dedupe 키 포맷을 자체 선언하지 않고 `LOOP_REGISTRY`(`utils/loop_registry.py`)의 `LoopDefinition.alert_windows`에서 읽는다 — 루프의 실제 알림 시각과 ops_health의 판단 기준이 한 곳(레지스트리)에서만 갈라질 수 있다(C-01).
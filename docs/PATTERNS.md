# BBS 공통 구현 패턴

신규 기능은 여기와 같은 모양으로 만든다. 세부 시그니처는 각 함수를 본다.

## 파일 구조

진입점 `bot.py`, 자동 루프 `loops/`, 슬래시·패널 `commands_*.py`, 설정 `config.py`, 마이그레이션 `alembic/`, 런처 `run.bat`. `utils/`는 접미사로 나눈다(market이 가장 완전한 예):

| 접미사 | 역할 |
|---|---|
| `X_fetch.py` | 외부 API·스크래핑 (Discord 의존 없음) |
| `X_format.py` | 순수 포맷 (fetch 결과 → 문자열·카드) |
| `X_presenters.py` | fetch+format 조립 — 패널 버튼과 루프가 공유 |
| `X_views.py` | Discord View·버튼·모달 |

import는 그 이름을 정의한 모듈에서 직접, 파일 맨 위에서 한다(재수출 허브 없음). 함수 안 import는 순환을 끊을 때만 쓴다(그 밖은 플랫폼 전용 `msvcrt`/`fcntl`과 부팅 단계의 alembic뿐). 모듈은 import만으로 예외를 내면 안 된다(필수 설정이 없을 때 `config.py`가 멈추는 것만 예외) — 루프 모듈이 전부 맨 위에서 서로를 가져오므로 환경값 파싱 하나가 터지면 봇이 재시작 루프에 빠진다. 테스트가 원본 모듈에서 바꿔치는 이름(`failure_alert.record_failure`, `tg_notify._send` 등)은 `from utils import failure_alert`처럼 모듈째 가져와 `모듈.이름`으로 부른다 — `from … import 이름`으로 묶으면 테스트의 패치가 닿지 않는다.

공통 인프라: `database`/`db_storage`, `cache`, `http_session`, `rate_limit`, `delivery`, `cards`, `i18n`, `guardian`+`rate_guard`, `failure_alert`, `tasks`, `loop_registry`.

## 재사용할 것

- 캐시는 `cache.py`의 `TTLCache`/`TTLKeyCache`. 수동 `(data, ts)` 튜플 금지(키별로 묵은 값을 계속 내줘야 하는 `market_views._history_cache`·`spurs_presenters._fd_snapshot` 둘만 예외 — `TTLKeyCache`는 만료된 값을 못 준다).
- 외부 소스의 숫자는 `formatters.as_number`로 읽는다 — AQICN 등이 숫자 자리에 `"-"`를 보낸다. 축약 표시는 `abbrev_count`.
- View·Modal은 `ui_helpers`의 `BotLayoutView`/`BotView`/`BotModal`을 상속한다. `discord.ui`를 직접 상속하면 남용 방어 게이트가 빠진다.
- DB는 `with get_db() as conn:`, 스키마 변경은 Alembic과 `database.SCHEMA` 둘 다.

## 새 루프

1. `utils/loop_registry.py`에 `LoopDefinition` 추가.
2. `loops/xxx.py`에 `@tasks.loop` + `@loop_error_handler("id")` 함수, `setup(ctx)`에서 `register(...)`.
3. 새 모듈이면 `bot.py`에 import와 `setup(ctx)` 호출 추가.

## 발송 규칙 (`loops/context.py`)

- 발송은 `deliver_or_release`를 거친다. `send_dms`는 개별 실패를 삼키므로 "예외 없음"이 "받았음"이 아니다. 반환된 배달 인원을 본다.
- 키 해제는 `"released"`에서만 한다. `"gave_up"`까지 실패로 보고 풀면 매 틱 영원히 재시도한다.
- 한 틱에 무관한 항목 여러 개를 `key=None`으로 보내면 항목마다 다른 `counter_key`를 준다. 안 그러면 0명 배달 횟수가 섞여 첫 시도에 포기할 수 있다.
- 발송 표시는 `deliver_or_release(key=…)`에 맡긴다 — 자료를 다 받은 뒤, 보내기 직전에 한 번만 표시한다. 받기 전에 표시하면 그 사이 강제 종료에 알림이 조용히 사라지고, 보낸 뒤에만 표시하면 DB 오류 한 번에 전원에게 다시 간다(부스만 일부러 보낸 뒤 표시하고, 메모리 `_sent_keys`가 재발송을 막는다). `alert_window_ok`로 미리 선점했으면 실패 경로에서 `alert_window_release`를 부른다.
- 구독 알림에는 `source=`(`subscriptions.REGISTRY`의 key)를 넘겨야 🔕가 붙는다. 환영·운영 DM에는 넘기지 않는다.

## 구독 종류 추가 (bbup 패널 버튼)

`utils/subscriptions.py`의 `REGISTRY`에 항목 하나. 패널, 전체 해지, 🔕, 환영 DM이 모두 이 목록을 읽는다. 따로 필요한 것은 구독자 테이블, 알림 루프, i18n 라벨. 게임 행은 만석이라 넘치면 import 때 터진다 — 행 추가는 UX 변경이라 먼저 묻는다.

## 모바일 출력 원칙

- 코드블록은 한 줄 32자 이내. 넘으면 모바일에서 가로 스크롤이 생긴다. 헤더는 영문(정렬).
- 핵심을 최상단에, 부가 정보는 아래로. 짧은 팀명, 연도 생략.

## i18n 키 추가 절차

1. `utils/i18n.json`에 `"key": "한글"` 추가(UTF-8·LF). 코드는 `from utils.i18n import t as _t`.
2. `{name}` 플레이스홀더가 `.format()`과 맞는지, 길이(버튼 80자, 커맨드 설명 100자)를 본다.
3. 테스트 가드가 없다. 그 화면을 한 번 띄워 본다.

## ARK Notes

- 순위·보유 수량은 cathiesark, 죽으면 arkfunds 펀드별 보유 합산. cathiesark 가격은 1달러 단위로 반올림돼 있어(평가액 ÷ 가격은 싼 종목에서 30%까지 틀린다) arkfunds 합산이 그 반올림 범위 안이면 합산을 쓴다. arkfunds는 ARKW 보유 목록이 2026-10-06에 멈춰 있다(2026-12-23 확인). 평균매입가는 arkfunds 매매 이력(2020-09부터) × 종가의 이동평균(대조: arktradetiming.com/fund/combined). 이력 합계가 보유 수량보다 적으면(TSLA 등) stockcircle — 판 물량까지 평균에 넣고 분기마다 바뀐다.
- 매매는 arkfunds가 정본이고 1~2일 늦거나 하루를 통째로 빠뜨린다(2026-12-18). arkfunds에 없는 날짜만 cathiesark에서 통째로 더한다(두 곳의 티커 표기가 다르고, 페이지의 가장 오래된 날짜는 잘려 있다).
- stockcircle `?page=2&format=json`은 보유 배열이 아니라 `html` 조각과 `nextPage`를 준다.
- 한글 이름은 `utils/ark_names_ko.json`에 추가한다. 없는 티커는 텔레그램이 한 번 알려 준다.
- 출력이 깨지면 cathiesark 페이지 형식 → stockcircle 2페이지 JSON → `html` 조각 → `ark_stockcircle.py` 정규식 순으로 본다.

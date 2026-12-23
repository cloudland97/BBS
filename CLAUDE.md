# BBS Bot — Claude 작업 가이드

## 문서 지도

- 파일 구조·`utils/` 접미사 규칙 → [docs/PATTERNS.md](docs/PATTERNS.md) "파일 구조" | DB 복구·백업 → [docs/RECOVERY.md](docs/RECOVERY.md)
- 기능별 파일 맵, 자동 루프 → [docs/LOOPS.md](docs/LOOPS.md)
- 데이터 소스 → [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md)
- DB 스키마 → [docs/SCHEMA.md](docs/SCHEMA.md) | 설계 결정 → [docs/DECISIONS.md](docs/DECISIONS.md) | 구현 패턴 → [docs/PATTERNS.md](docs/PATTERNS.md)
- 운영 함정(런처·감시자·Discord 확인·값 함정·테스트 가드) → [docs/OPS.md](docs/OPS.md)
- 규모 확장 로드맵(미적용) → [docs/SCALING.md](docs/SCALING.md)
- 한글 문자열 깨짐 복구 → [docs/REGRESSION.md](docs/REGRESSION.md#인코딩-손상-복구)
- 폐기된 감사 주장·에이전트 보고 판정법 → [docs/REGRESSION.md](docs/REGRESSION.md#감사-보고-검증-기록)

## 작업 경계·품질 게이트

- `bb*` 슬래시 커맨드·구독 패널·스포츠/시황/ARK는 전부 이 repo다. `C:\DEV\BBS-SCV`는 `!` 커맨드 텔레그램 관리봇 — 텔레그램·봇 재시작·뉴스 발송이 명시적으로 아니면 이 repo 안에서 찾는다.
- 먼저 물어볼 것: 루프 추가/제거, DB 스키마 변경, 신규 외부 API 연동, 구독·View 동작 변경(UX), 레이트 리미터·delivery 전략 변경.
- 게이트: `.venv/Scripts/python.exe -m ruff check . --exclude=.venv` · `ruff format --check .` · `pytest tests/ -q`(pre-push 훅이 전체 pytest를 다시 돌린다).

## 반응성 우선

정시 알림·버튼 응답은 늦추지 않는다 — 데이터가 덜 맞으면 발송을 미루는 대신 미리 받아둔 값(DB 캐시)이나 같은 발송에서 이미 쓴 값으로 맞춘다(운영자 확정 2026-12-18: 몇 분 늦게 오는 봇은 쓸 이유가 없다). 예: 코스피·코스닥 차트의 오늘 값은 카드의 KIS 값으로 덮는다(`market_fetch.pin_history_to_quote` — 패널 버튼은 5분 이내 시황 캐시만 읽고 새로 받지 않는다).

## 한 곳만 고치면 되는 지점

시황 fetch는 공유 헬퍼 `market_presenters.fetch_market_extras()`로 일원화돼 있다. `/bbs` 패널의 시황 버튼과 정시 알림 루프가 같은 헬퍼를 쓰므로 MSTR 줄의 treasury fetch 로직은 **헬퍼 한 곳만** 고치면 양쪽에 반영된다.

슬래시 커맨드는 `/bbs` `/bbdm` `/bbset` `/bbsync` 넷뿐이다(2026-11-02 축소, `/bbup`→`/bbdm` 개명 2026-11-10 — 코드 안 패널·버튼 키는 여전히 `bbup`). 나머지 기능은 `/bbs` 패널 버튼이 공유 함수(`_fetch_bbtt_content` 등)를 호출한다. 신규 기능은 공유 함수를 먼저 만들고 패널 버튼으로 붙인다.

화면은 카드 디자인이다(`utils/cards.py`): 명령·패널 응답은 V2 카드(`card_layout`), 구독 DM은 요약 한 줄 + 임베드(`send_dms`에 `Card`) — V2 메시지는 휴대폰 푸시 미리보기가 빈칸이라서다(2026-11-02 실측).

## Coding Convention

- **주석·독스트링·logger 메시지는 영어로만 쓴다**(CP949 깨짐 사고). 가드: `scripts/hooks/block_korean_comments.py` — 문자열 리터럴은 통과.
- **주석은 코드가 말 못 하는 외부 사실·불변조건만 적는다. 공개 함수 독스트링 ≤3줄, private 헬퍼 ≤1줄 또는 생략.** 같은 근거는 정식 위치 한 곳에만 쓰고 나머지는 그 함수 이름을 가리키는 한 줄로.
  - 주석이 변경 이력이 되면 안 된다 — "예전엔 X였다", 사건 경위, 리뷰어 대화는 git blame과 docs가 갖고 있다. 반대로 **외부 사실로서의 날짜는 적는다**(상류 API가 바뀐 시점, 수치를 검증한 날, 테스트 픽스처 날짜). 감사 ID는 원 분석을 가리키는 괄호 앵커 한 개까지 허용.
  - Reason: 실제 구속력은 길이 상한이고, 금지 목록은 그 증상이다.
- **신규 사용자 노출 문자열은 `i18n.json`에 `"key": "한글"`로 추가하고 `_t()`로 표시.**
  - Reason: 한글이 소스 파일 밖 데이터 한 곳에 모여 있어야 CP949 사고 표면이 안 생긴다. `_t()`는 누락 시 키 이름을 반환하고 WARNING을 남긴다. 절차: [docs/PATTERNS.md](docs/PATTERNS.md) "i18n 키 추가 절차".
- **런타임은 Python 3.14**(`.venv`·CI, 2026-12-17 3.11에서 전환). 저장된 `.py`는 `scripts/hooks/check_py_syntax.py`(PostToolUse Edit|Write)가 `.venv` 인터프리터로 `compile`해 되돌려준다 — 파싱 안 되는 파일은 `run.bat` 아래서 무한 재시작이 된다.

## 제거 전 확인

- **외부 등록 상태에 의존하는 기능**: Discord slash command sync, persistent view registration, webhook·구독 등록처럼 외부에 상태가 따로 있는 동작은 대체 경로를 실제 대상 표면에서 실증한 뒤에 제거한다. 코드상 동작 확인만으로는 부족하다.
- **슬래시 커맨드를 바꿨으면 Discord 노출을 실제로 확인한다**: ①봇 재시작 또는 명시적 sync 실행 ②새 커맨드가 Discord에 뜨는지 확인 ③기존 자동 sync를 끄려면 운영자 확인을 받는다.
- **기존 정상 동작 제거 + 기능 손실 가능성** 조합이면 ask-first로 취급. 부팅 sync 경로는 `tests/test_startup_and_sync.py`가 지킨다.

## 기타

- 운영자가 알아야 할 일은 텔레그램(BBS-SCV 봇)으로 보낸다(운영자 확정 2026-12-18) — `failure_alert`·`tg_notify`, 또는 `logger.error`(`TelegramLogHandler`가 전달). Discord DM·로그 파일만으로는 운영자에게 안 닿는다. 봇이 죽은 동안은 SCV의 `BBS bot down` 감시가 대신한다.
- `bss.env`는 git 미포함 — 토큰은 파일을 직접 고친다.
- Claude Code 훅 3개(`scripts/hooks/`, user 설정에 등록)의 계약·오탐 처리 → [docs/OPS.md](docs/OPS.md) "Claude Code 훅".

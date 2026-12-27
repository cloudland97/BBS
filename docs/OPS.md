# 확인 절차·값 함정

코드로 못 막는 확인 요령만 모음. 코드 규칙은 [CLAUDE.md](../CLAUDE.md), 루프는 [LOOPS.md](LOOPS.md). 이 봇을 실제로 돌리는 PC의 런처·감시·재시작·DB 복구 절차는 비공개 관리봇 저장소(BBS-SCV)의 `docs/BBS-OPS.md`·`docs/BBS-RECOVERY.md`에 있다 — 그런 내용은 여기에 쓰지 않는다.

## 관리봇이 읽는 것

- 비공개 관리봇이 이 저장소의 로그 문구, `utils/loop_registry.py`의 `LoopDefinition(id=…, interval_sec=…)` 리터럴 형태, DB 테이블, `logs/`·`data/`의 파일 이름을 직접 읽는다. 어긋나면 조용히 틀어지는 것은 `tests/test_scv_contract.py`가 고정한다 — 그 테스트를 고쳐야 하는 변경은 관리봇도 같이 고친다(전체 목록은 `BBS-OPS.md`).
- 일일 DB 백업과 재시작 폭주 알림은 관리봇이 한다(2026-12-28 이전). 이 봇은 WAL 체크포인트·기록 정리·루프 태스크 점검·관리봇 생존 감시만 한다(`loops/maintenance.py`).

## Discord

- **`bot.py`의 `intents.members`·`intents.message_content`는 개발자 포털의 Server Members Intent·Message Content Intent가 켜져 있어야 한다**: 꺼지면 게이트웨이 연결이 거부돼(`PrivilegedIntentsRequired`) 재시작 루프가 된다.
- **슬래시 커맨드 설명 확인**: `GET /applications/{id}/commands`의 `description` 필드를 본다.
- **기동 시 `tree.sync`는 유지**(가드 `tests/test_startup_and_sync.py`). 정상 운전에서 하루 0~2회라 429 없음.
- **시황 카드(`/bbs` 시황 버튼) 표시를 바꿨으면 데스크톱과 모바일에서 한 번씩 연다**: 표시층은 테스트로 고정하지 않으므로 자산 목록과 `MSTR` 줄이 좁은 화면에서 접히는지는 사람이 본다.

## 데이터·값

- **금리 속보 결정일**: BOK 결정일은 차트 마지막 점(오늘)이 아니라 현재 금리 구간의 첫 점, Fed 결정일도 최신 성명일이 아니라 현재 금리를 처음 실은 성명일. 새 값이 마지막 기록 금리와 다른데 결정일이 30일 넘게 지났으면 잘못 읽은 행으로 보고 버린다(`market_rates._accept_rate`).
- **선수 한글 이름표**(`utils/pl_names_ko.json`, 토트넘 우선 `spurs_names_ko.json`): 기준은 ESPN 리그 등록 명단(25인 + U21 등록, 2026-12-20 618명). 여름·겨울 이적시장 마감 뒤 등록 기간이 끝나면 `scripts/pl_roster_new_names.py`로 빠진 선수를 뽑아 한국 통용 표기(성·이름 중 더 많이 불리는 쪽)로 추가한다. 등록 밖 아카데미 유스가 벤치에 들면 영어로 나오는 것은 의도다(운영자 확정 2026-12-20).
- **외부 데이터 장애는 재현하기 전에 `logs/upstream_samples/`부터 본다.** 장애 알림이 나가는 순간 직전 3분의 요청(주소·상태·본문 앞 64KB)이 파일 하나로 남는다(최근 30개, `utils/upstream_samples.py`). `body`가 `null`이면 코드가 본문을 끝까지 읽지 않은 것이다(200이 아닌 응답 대부분, 읽다가 난 타임아웃) — 빈 응답은 `""`로 남는다. 텔레그램 요청은 담지 않고 토큰 발급 응답 본문은 `<withheld>`다. PUBG 닉네임 같은 개인 정보가 들어갈 수 있으니 파일을 밖으로 옮기지 않는다.

## Claude Code 훅

`scripts/hooks/`의 셋은 user 설정(`~/.claude/settings.json`)에 절대 경로로 걸려 이 PC의 모든 세션에서 돈다. 다른 PC는 따로 등록해야 한다. **stdlib-only**이고 내부 오류는 통과시킨다(fail-open). 차단 기록은 `C:\DEV\.claude\guard_log.jsonl`.

- `block_shell_writes.py` — 셸로 `.md`·`.py`·`i18n.json`을 쓰는 명령 차단(heredoc이 이스케이프와 줄끝을 조용히 망가뜨린다).
- `block_korean_comments.py` — `.py`의 주석·독스트링·logger 한글 차단. 문자열은 통과.
- `check_py_syntax.py` — 저장된 `.py`를 가장 가까운 `.venv`로 컴파일해 오류를 돌려준다.
- 오탐이면 우회하지 말고 `tests/test_hooks.py`에 PASS 케이스를 추가한 뒤 정규식을 좁힌다.

## 테스트

- 테스트에서 실 DB는 `tests/conftest.py` autouse 가드가, `bss.env` 로드는 같은 파일의 dotenv 스텁이 막는다. 실제 텔레그램 토큰은 같은 파일이 `TG_ENV_PATH`를 빈 장치로 돌려 읽지 않고, 토큰이 들어오면 autouse 픽스처가 모든 테스트를 실패시킨다. 네트워크는 aiohttp 스텁이 막는다(`curl_cffi`를 쓰는 stockcircle fetch는 스텁이 없다 — 그 함수를 부르는 테스트를 쓰면 직접 막는다). `_startup`을 실행하는 테스트의 `tg_notify._send` 스텁은 이중 안전장치로 남겨 둔다.
- **실 DB는 `utils/database._guard_live_db`가 지킨다** — `bot.py` 외 프로세스의 접근을 거부한다(우회 `BBS_ALLOW_LIVE_DB=1`). 재현은 pytest 안에서, 또는 `DB_PATH`를 임시 파일로 돌려서.
- **DB 가드는 실패 알림을 못 막는다.** `logs/*.py` 같은 일회용 렌더·시뮬 스크립트는 `utils.failure_alert`의 `record_failure`·`record_success`·`_save_state`를 루프 모듈 import 전에 스텁한다 — 안 하면 실 `data/failure_alert_state.json`에 기록되고 운영자에게 가짜 실패·회복 알림이 나간다.
- **알림 카드를 보려면 스크립트를 새로 쓰지 말고 `scripts/preview_card.py <이름>`을 돌린다**(이름 없이 돌리면 목록, 위 스텁과 임시 DB가 들어 있다). 지금 데이터로 그 알림의 DM 카드를 만들어 글로 찍는다 — 보내지 않고 dedupe 키도 안 건드린다. 관리봇의 `!test 이름`은 같은 스크립트의 결과를 운영자 계정에 DM으로 보낸다. 실제 DM과 다른 점(빈 임시 DB라 수급 연속일 줄이 없다 등)은 스크립트 머리말에 있다. 도는 봇과 API 키·IP를 나눠 쓰므로 실제 알림이 나갈 시간대에는 스스로 거부한다(종료 코드 4): 토트넘 킥오프 45분 전~5시간 뒤의 `match`·`result`(football-data 분당 10회), 20~23시 정각 전후의 `ark`·`ark_weekly`(한 번에 요청 약 300건). 루프의 발송 시각·중복 판정은 이걸로 확인되지 않는다.

## 의존성

- `requirements.txt`는 직접 의존성을 고정하고(`>=` 줄 넷은 전이 의존성의 보안 하한), 전이 의존성까지 전부는 `requirements.lock`(pip freeze)이 `-c`로 묶는다(`run.bat`·`rebuild_venv.bat`). 패키지를 올리면 lock도 다시 뽑을 것. 갱신 점검은 10세션마다 규칙 점검이 같이 알린다. 올릴 때는 운영 venv가 아니라 임시 venv에서 전체 테스트를 먼저 돌리고, 봇을 멈춘 뒤 운영 venv에 설치한다(도는 중에는 `.pyd`가 잠겨 있다).

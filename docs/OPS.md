# 운영 함정·확인 절차 (BBS + BBS-SCV, 이 머신 기준)

코드로 못 막는 운영 지식만 모음. 코드 규칙은 [CLAUDE.md](../CLAUDE.md), 루프는 [LOOPS.md](LOOPS.md), DB 복구는 [RECOVERY.md](RECOVERY.md).

## 프로세스·런처

- **운영 호스트**: 두 봇은 이 PC에서 돈다. 다른 PC는 DR 대기(시작프로그램 없음, 토큰 `.home-disabled`). `start-bots.vbs`는 `data/bots_host.txt`(git 미포함) 첫 줄이 그 PC의 `COMPUTERNAME`과 같을 때만 봇을 띄운다 — 파일이 없거나 이름이 다르면 조용히 안 띄운다. 호스트를 옮길 땐 옛 PC의 파일을 먼저 지우고 새 PC에 만든다(둘 다 있으면 같은 토큰으로 봇이 두 벌 뜬다).

- **런처**: 시작프로그램 `BBS_Bots.lnk` → `C:\DEV\BBS\start-bots.vbs`(숨김) → `BBS\run.bat` + `BBS-SCV\start_bot.bat`. vbs/bat 모두 멱등 — 이미 도는 봇은 건너뜀. 둘 다 재시작 루프다 — `start_bot.bat`은 종료코드 3(다른 브리지가 단일 인스턴스 락 보유)이면 멈춘다. 예약 작업 `BBS_Bots_Watch`(2026-12-20)가 같은 vbs를 10분마다 다시 돌려 죽은 런처를 되살린다 — 봇을 일부러 세워 둘 땐 [RECOVERY.md](RECOVERY.md) 0단계대로 한다(이 작업만 끄면 SCV가 20분 뒤 BBS를 다시 띄운다). 살아 있지만 멈춘 봇은 이 작업이 못 보고, SCV가 20~25분 뒤 죽이고 다시 띄운다(2026-12-27 프로세스 일시정지로 실측: 23분 만에 재로그인). `run.bat`의 중복 감시자 판정(`*run.bat*`)은 일부러 경로를 가리지 않는다 — 다른 체크아웃(worktree)의 `run.bat`도 시작할 때 `bot.py`를 전부 죽이므로, 자기 폴더 것만 세면 그쪽이 물러나지 않는다.
- **멈춤 자동 복구**(2026-12-20): BBS 루프가 20분 멈추면 SCV가 `!re`와 같은 절차로 재시작(1시간 간격, 계속 실패하면 2·4·6시간), SCV 생존 신호가 60분 끊기면 BBS가 브리지 프로세스를 종료해 `start_bot.bat`이 다시 띄운다. 둘 다 텔레그램으로 알린다.
- **재부팅 = 자동 복귀**: 자동 로그인(AutoAdminLogon=1, 2026-12-19 레지스트리 확인)이 켜져 있어 재부팅 뒤 시작프로그램이 두 봇을 띄운다. 봇이 안 돌아오면 크롬 원격(서비스라 로그인 화면에서도 뜸)으로 들어가 로그인 상태부터 본다.
- **감시자 2개 = 크래시 루프**: `run.bat` 두 개가 뜨면 서로의 `bot.py`를 5분마다 죽인다. `logs/watchdog.lock` + 선행 감시자 카운트로 두 번째 인스턴스가 물러남. 진단: `logs/startup_error.txt` 꼬리 + `Get-CimInstance Win32_Process | ? CommandLine -like '*run.bat*'`.
- **venv `python.exe`는 런처 shim**: 봇마다 프로세스가 2개(shim + 베이스 인터프리터, 생성 시각 동일)로 보인다. 중복 인스턴스 아님.
- **`.bat` 편집 시 감시자 재기동**: cmd.exe는 배치 파일을 바이트 오프셋으로 읽으므로 실행 중 편집하면 다음 루프에서 깨진다. 편집 후 감시자 cmd + 봇을 죽이고 `run.bat`을 새로 띄울 것.
- **`requirements.txt` 핀과 `run.bat` 임포트 프로브(`"%VENV_PY%" -c "import ..."` 줄)는 같이 고친다**: 프로브에 있는 패키지를 핀에서만 지우면 매 기동이 "venv broken" 판정 → venv 재생성 → 그 패키지 없음 → 또 재생성으로 돈다.
- **에이전트 셸에서 봇을 직접 띄우지 말 것**: 자식 프로세스 트리라 세션이 끝날 때 같이 죽는다. 기동은 `Start-Process` detached 또는 운영자가 직접.
- **재시작 폭주 알림**: 부팅 시 `utils/ops_health`가 최근 1시간 재시작 4회 이상이면 텔레그램(폭주가 이어지면 시간당 1회). 놓친 정시 알림 통지(`check_missed_windows`)도 같은 모듈(`notification_state` `ops` 카테고리로 dedupe).
- **배포 재시작은 `logs/deploy.flag`를 먼저 터치**(`type nul > logs\deploy.flag`): 그 mtime 뒤 10분 안의 `bot start` 줄은 재시작 폭주 집계에서 빠진다. 텔레그램 `!re`는 스스로 터치한다 — 손으로 죽이고 띄울 때만 직접 한다. 토트넘·대표팀 경기 중에는 재시작하지 않는다 — 라이브 루프의 첫 틱이 무음 시드라 그 사이 골·카드가 빠진다.
- **배포로 봇을 죽이기 전에 `logs/fanout_inflight/`에 `*.json`이 없을 때까지 기다린다**(최대 60초): 파일 하나가 진행 중인 DM 팬아웃 하나다. 남은 채로 죽으면 다음 부팅 때 "DM 발송이 중간에 끊김 … `<label> <done>/<total>`명까지 보냄" 텔레그램 1회(`utils/delivery.report_interrupted_fanouts`).
- **BBS-SCV가 BBS 내부를 직접 읽는다 — 바꾸면 SCV가 조용히 틀린다**: ①`utils/loop_registry.py`를 AST로 읽어 `LoopDefinition(` 호출의 `id=`·`interval_sec=` **리터럴 키워드**만 본다(상수·위치 인자는 건너뛴다, SCV `tg_config._registry_intervals_sec`) ②로그: 문구 `upstream '…' failing`/`still failing`, `logged in:`, 루프 예외 줄 `loops.<id>: <id> error:`, 줄 머리의 시각과 `[ERROR]` 형식, 파일 이름 `bot.log`·`bot.log.YYYY-MM-DD`·`error.log*`·`bot_stderr.log`(`.prev.log`), `startup_error.txt`의 `bot start` 줄 ③`data/failure_alert_state.json`의 `alerted`와 `streaks.*.last_at`, 알림 소스 이름 `KIS/YF index divergence`·`Loop schedule drift` ④`logs/fanout_inflight/*.json`, `logs/deploy.flag`, `data/backups/bbs-*.db`, `data/bongnews_latest.txt`(SCV가 쓰고 BBS가 읽는다), `bss.env`의 `DISCORD_TOKEN=` 줄 ⑤테이블 `loop_health`·`loop_health_daily`·`dm_failures`·`user_quiet_hours`·`subscription_events`·구독자 테이블과 그 옵션 열(SCV는 `bongnews_subscribers`·`subscription_events`에 **쓰고**, `!sub add` 때 그 사용자의 `dm_failures` 행을 지운다 — 봉봉뉴스는 바로 풀리지만 BBS 자체 DM은 메모리의 `_forbidden_cache` 때문에 재시작이나 7일 경과 전까지 막힌 채다. SCV가 발송 403을 `dm_failures`에 **더하면 안 된다** — BBS는 이 표를 켜질 때 한 번만 읽어 SCV가 쓴 횟수를 성공해도 못 지우고, 재시작 뒤 그 사용자를 7일간 막는다), 그리고 `delivery.is_quiet`·403 5회 차단 규칙의 복제본(SCV `discord_helpers.py`) ⑥재시작은 명령줄에 `<BBS 루트>\run.bat`이 든 cmd와 `bot.py`가 든 python을 죽이고, 그중 명령줄이 `/c "<BBS 루트>\run.bat"`으로 끝나는 cmd만 감시자로 본다(run.bat에 인자·리다이렉트를 붙여 띄우면 자손인 `ping`이 살아남아 잠금을 쥔다) — 감시자의 자손을 부모 PID와 생성 시각으로 골라 죽인다.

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
- **알림 카드를 보려면 스크립트를 새로 쓰지 말고 `scripts/preview_card.py <이름>`을 돌린다**(이름 없이 돌리면 목록, 위 스텁과 임시 DB가 들어 있다). 지금 데이터로 그 알림의 DM 카드를 만들어 글로 찍는다 — 보내지 않고 dedupe 키도 안 건드린다. 텔레그램 `!test 이름`은 같은 스크립트의 결과를 운영자 계정 2개에 DM으로 보낸다. 실제 DM과 다른 점(빈 임시 DB라 수급 연속일 줄이 없다 등)은 스크립트 머리말에 있다. 도는 봇과 API 키·IP를 나눠 쓰므로 실제 알림이 나갈 시간대에는 스스로 거부한다(종료 코드 4): 토트넘 킥오프 45분 전~5시간 뒤의 `match`·`result`(football-data 분당 10회), 20~23시 정각 전후의 `ark`·`ark_weekly`(한 번에 요청 약 300건). 루프의 발송 시각·중복 판정은 이걸로 확인되지 않는다.

## 비밀

- 로컬 `backup/pre-squash-full-history` 브랜치(양 레포)와 `archive/full-history`(비공개 `archive` 원격에만 있음)는 공개 전 전체 이력 — **공개 저장소(`origin`)로 절대 push 금지**(제3자 PII·개인 수집기 포함). `git push --all` 쓰지 말 것.
- SCV 로깅 필터가 `bot<TOKEN>` 상시 마스킹.

## 의존성

- `requirements.txt`는 직접 의존성을 고정하고(`>=` 줄 넷은 전이 의존성의 보안 하한), 전이 의존성까지 전부는 `requirements.lock`(pip freeze)이 `-c`로 묶는다(`run.bat`·`rebuild_venv.bat`). 패키지를 올리면 lock도 다시 뽑을 것. 갱신 점검은 10세션마다 규칙 점검이 같이 알린다. 올릴 때는 운영 venv가 아니라 임시 venv에서 전체 테스트를 먼저 돌리고, 봇을 멈춘 뒤 운영 venv에 설치한다(도는 중에는 `.pyd`가 잠겨 있다).
